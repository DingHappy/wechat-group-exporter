"""Self-contained, escaped local HTML. No network resources or external scripts."""

from html import escape


def icon(name):
    paths = {
        "orders": '<rect x="5" y="4" width="14" height="17" rx="2"/><path d="M9 4V2h6v2M9 10h6m-6 4h6m-6 4h3"/>',
        "print": '<path d="M6 9V3h12v6M6 17H3V9h18v8h-3M6 14h12v7H6zM17 11h1"/>',
        "chat": '<path d="M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H9l-5 3v-3a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2zM7 9h10M7 13h6"/>',
        "check": '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
        "time": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l4 2"/>',
        "back": '<path d="m9 5-6 6 6 6M3 11h12a5 5 0 0 1 5 5v3"/>',
    }
    return ('<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" '
            'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
            'stroke-linejoin="round">' + paths[name] + '</svg>')


def render(result):
    messages = result["messages"]
    orders = result["orders"]
    name = escape(result["customer_name"])
    note = escape(result.get("source_note", "根据聊天记录生成，请对照原文核实。"))
    pieces = [HEAD, f"""<header><div class="wrap bar"><span class="app">{icon('orders')}工单预览</span>
    <div class="bar"><span class="quiet">仅供核对 · 未派单</span>
    <button id="print">{icon('print')}打印 / 存为 PDF</button></div></div></header>
    <main class="wrap"><section class="intro"><div class="eyebrow">客户 · 微信群名</div>
    <h1>{name}</h1><p>{escape(result['summary'])}</p></section>
    <div class="grid"><div><h2>{icon('orders')}工单记录 <small>{len(orders)}</small></h2>"""]
    if not orders:
        pieces.append('<article>本次没有识别到需要跟进的事项，请核对聊天记录。</article>')
    for order in orders:
        n = order["index"]
        sources = order["source_ids"]
        refs = sources + order["context_ids"]
        when = escape(order["time_mention"] or "时间未明确")
        quote = " · ".join(escape(messages[i-1]["text"]) for i in sources)
        ids = ",".join(str(i) for i in refs)
        follow = escape(order["follow_up"] or "核对原文和后续进展。")
        pieces.append(f"""<article id="o{n}" data-refs="{ids}">
        <div class="bar"><div class="type"><b>{n:02d}</b>{escape(order['service_type'])}
        <i></i>{escape(order['category'])}</div><span class="status">待核实</span></div>
        <h3>{escape(order['title'])}</h3>
        <div class="when">需求提出人　{escape(order.get('requester_name') or '待核实')}</div>
        <p>{escape(order['work_description'])}</p>
        <div class="when">{icon('time')}原话时间　{when}</div>
        <div class="follow">{icon('check')}<span><strong>跟进</strong>　{follow}</span></div>
        <a class="source" href="#m{sources[0]}">{icon('back')}<span>{quote}</span><b>查看原话 ↗</b></a>
        </article>""")
    pieces.append(f"""</div><aside><h2>{icon('chat')}群聊记录 <small>{len(messages)}</small></h2>
    <div class="log" id="log">""")
    for row in messages:
        i = row["id"]
        links = []
        for o in orders:
            n = o["index"]
            if i in o["source_ids"] or i in o["context_ids"]:
                prefix = "工单" if i in o["source_ids"] else "关联"
                links.append(f'<a href="#o{n}" data-order="{n}">{prefix} {n:02d}</a>')
        who = escape(row["sender"] or "消息")
        time = escape(row["time"])
        pieces.append(f"""<section class="msg" id="m{i}">
        <div class="meta"><b>{who}</b><span>{time}</span>{''.join(links)}</div>
        <div class="body">{escape(row['text'])}</div></section>""")
    pieces.append(f"""</div><footer>{note}</footer></aside></div></main>""")
    return "".join(pieces) + TAIL


HEAD = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>工单预览 · 群聊记录</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f5f7f7;color:#192f35;font:15px/1.68 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;overflow-wrap:anywhere}
.wrap{max-width:1190px;margin:auto;padding:0 32px}header{background:white;border-bottom:1px solid #dfe6e5}
header>.bar{min-height:70px}.bar,.app,.type,h2,.when,.source,.follow,.meta,button{display:flex;align-items:center;gap:10px}
.bar{justify-content:space-between}.app{font-weight:680;font-size:18px}.app svg{width:34px;height:34px;background:#087961;color:white;padding:6px;border-radius:9px}
.quiet,footer,.when,.meta,.eyebrow{color:#627478;font-size:13px}.quiet{margin-right:10px}
button{appearance:none;font:inherit;background:white;border:1px solid #d7e2df;padding:7px 14px;font-size:13px;border-radius:8px;cursor:pointer;color:#254c48}
button:hover,.source:hover{background:#eef8f5}.intro{padding:28px 0 24px;border-bottom:1px solid #dbe5e3}
.eyebrow{letter-spacing:1px;color:#177362;font-weight:600}h1{font-size:27px;line-height:1.4;margin:6px 0 10px;letter-spacing:.15px}
p{margin:0;color:#43565b}.intro p{max-width:1030px;line-height:1.85}
.grid{display:grid;grid-template-columns:minmax(0,1.55fr) minmax(315px,1fr);gap:28px;padding-bottom:38px}
h2{font-size:17px;margin:21px 0 14px;gap:8px}h2 svg,.follow svg,.source svg{color:#087961}
small{color:#57706e;background:#e7edec;font-size:12px;padding:0 8px;border-radius:6px;font-variant-numeric:tabular-nums}
article,.log{background:#fff;border:1px solid #dce6e4;border-radius:14px;box-shadow:0 3px 6px #15332c03}
article{padding:20px 23px 0;margin-bottom:16px;scroll-margin-top:24px}article:only-of-type:not([data-refs]){padding-bottom:20px}
.type{font-size:13px;color:#37635f;font-weight:500;gap:9px}.type b{font:600 13px ui-monospace,monospace;color:#06715e;border-right:1px solid #dbe5e3;padding-right:10px}
i{width:3px;height:3px;border-radius:50%;background:#9aafab}.status{font-size:12px;color:#895206;background:#fff2d9;border-radius:6px;padding:2px 9px;white-space:nowrap}
h3{margin:10px 0 3px;font-size:20px;line-height:1.5}.when{margin-top:10px;gap:6px}.when svg{width:15px}
.follow{margin:13px 0 16px;font-size:14px;align-items:flex-start;gap:7px}.follow strong{color:#106957;font-weight:600}
svg{flex-shrink:0}.follow svg{margin-top:3px}.source{border-top:1px solid #e9eeec;padding:12px 0;gap:8px;color:#5c7271;font-size:13px}
.source span{min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;flex:1}.source b{font-weight:500;white-space:nowrap;color:#00725e}
a{color:#087561;text-decoration:none}.log{padding:4px 17px;max-height:max(520px,70vh);overflow:auto}
.msg{padding:14px 10px;border-bottom:1px solid #edf1ef;scroll-margin-top:10px}.msg:last-child{border:none}
.msg.active,.msg:target{background:#ebf8f2;border-radius:8px}.meta{font-size:12px;gap:8px;flex-wrap:wrap}
.meta b{font-weight:600;color:#3c5c60}.meta a{font-weight:550;margin-left:auto}.meta a+a{margin-left:0}
.body{white-space:pre-wrap;font-size:14px;margin-top:5px;line-height:1.65}footer{margin:12px 2px 0;font-size:12px}
article:target,article.active{border-color:#3f9985;box-shadow:0 0 0 2px #dcf2eb}
@media(max-width:800px){.wrap{padding:0 16px}.grid{display:block}.quiet{display:none}h1{font-size:22px}article{padding:16px 15px 0}.log{max-height:none}.intro{padding:22px 0 18px}}
@media print{header{display:none}body{background:#fff}.log{max-height:none;overflow:visible}.grid{display:block}.msg,article{break-inside:avoid}.wrap{padding:0}.source b{display:none}a{text-decoration:none}}
</style></head><body>"""

TAIL = """<script>
document.querySelector('#print').onclick=()=>window.print();
document.querySelectorAll('a').forEach(a=>a.onclick=()=>{
 const card=a.closest('article')||document.querySelector(a.getAttribute('href'));
 document.querySelectorAll('.active').forEach(x=>x.classList.remove('active'));
 card.classList.add('active');
 card.dataset.refs.split(',').forEach(id=>document.getElementById('m'+id).classList.add('active'));
});
</script></body></html>"""
