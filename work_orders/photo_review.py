"""Read exporter-owned pictures locally and associate evidence with reviewed records."""
import hashlib
import io
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from PIL import Image, ImageOps

from day_filter import message_day
from local_ocr import LocalOCR
from work_orders import wasu_photos
from work_orders.meal_requests import menu_changes
from work_orders.menu import menu_entry
from work_orders.vitals import (
    draft, from_message, reading, update_summary, valid_heart_rate, valid_pressure,
)

PHOTO = re.compile(r"微信图片-[0-9]{4,9}\.(?:jpg|png|webp)")
DEVICES = {"血压计", "体温计", "心率计"}
KINDS = {"餐食", "待核对", "无法读取"} | DEVICES
MEASUREMENT_HINT = re.compile("血压|体温|测量|测温|高压|低压|测了|心率|脉搏|脉率|心跳")
MAX_BYTES = 32 * 1024 * 1024


def photo_path(folder, name):
    if not isinstance(name, str) or not PHOTO.fullmatch(name) or folder is None:
        return None
    album = Path(folder) / "图片" / "聊天图片"
    path = album / name
    if any(p.is_symlink() for p in (Path(folder), album.parent, album, path)):
        return None
    if path.is_file() and 0 < path.stat().st_size <= MAX_BYTES:
        return path
    return None


def image_bytes(folder, name):
    path = photo_path(folder, name)
    if not path:
        raise ValueError("没有找到聊天图片。")
    with path.open("rb") as handle:
        data = handle.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("聊天图片太大。")
    with Image.open(io.BytesIO(data)) as im:
        if (im.format not in ("JPEG", "PNG", "WEBP") or getattr(im, "is_animated", False)
                or im.width * im.height > 40_000_000):
            raise ValueError("不支持此图片格式。")
        im.verify()
    return data


def _classify(data):
    if sys.platform != "darwin":
        return {}
    import objc
    import Vision
    from Foundation import NSData, NSDictionary

    with objc.autorelease_pool():
        job = Vision.VNClassifyImageRequest.alloc().init()
        handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(
            NSData.dataWithData_(data), NSDictionary.dictionary())
        ok, _ = handler.performRequests_error_([job], None)
        return {str(c.identifier()): float(c.confidence()) for c in job.results()} if ok else {}


def _device_digits(lines):
    """Pick a row or column of large display digits, excluding dates, units and icons."""
    numbers = [(text, (x+r)/2, (y+b)/2, b-y) for text, x, y, r, b in lines
               if re.fullmatch(r"[0-9]{2,3}", text)]
    height = max((n[3] for n in numbers), default=0)
    big = [n for n in numbers if n[3] >= .6 * height]
    if len(big) not in (2, 3):
        return None
    for axis in (1, 2):
        if max(n[3-axis] for n in big) - min(n[3-axis] for n in big) > .85 * height:
            continue
        ordered = sorted(big, key=lambda n: n[axis])
        if min(y[axis] - x[axis] for x, y in zip(ordered, ordered[1:])) < .72 * height:
            continue
        # The third field on these displays is the pulse, not a temperature.
        high, low = (int(n[0]) for n in ordered[:2])
        if valid_pressure(high, low):
            rate = int(ordered[2][0]) if len(ordered) == 3 else None
            return high, low, rate if valid_heart_rate(rate) else None
    return None


def _consensus(votes):
    best = Counter(votes).most_common(2)
    if best and best[0][1] >= 2 and (len(best) == 1 or best[0][1] > best[1][1]):
        return best[0][0]
    return None


def _screen_reading(frames, hint, labels):
    pressures, temperatures, digits = [], [], []
    labelled_rates, paired_rates = [], []
    all_text = []
    for lines in frames:
        text = unicodedata.normalize("NFKC", " ".join(r[0] for r in lines))
        all_text.append(text)
        values = from_message(text)
        pairs = {(v["systolic_mmhg"], v["diastolic_mmhg"]) for v in values if v["systolic_mmhg"]}
        display = _device_digits(lines)
        rates = {v["heart_rate_bpm"] for v in values if v["heart_rate_bpm"]}
        if len(rates) == 1:
            labelled_rates.extend(rates)
        pair = None
        if len(pairs) == 1:
            pair = next(iter(pairs))
            pressures.append(pair)
        elif not pairs and display:
            pair = display[:2]
            digits.append(pair)
        if pair:
            if display and display[:2] == pair and display[2] is not None:
                rates.add(display[2])
            if len(rates) == 1:
                paired_rates.append((pair, next(iter(rates))))
        temps = {v["temperature_c"] for v in values if v["temperature_c"]}
        temps.update(float(m) for m in re.findall(r"(?<![\d.])(\d\d\.\d)\s*°?\s*[Cc](?![a-zA-Z])", text))
        if len(temps) == 1:
            temperatures.extend(temps)
    context = " ".join(all_text)
    is_bp = (bool(pressures) or re.search("血压|高压|低压|收缩压|舒张压|mmhg|sys\\b|dia\\b", context, re.I)
             or (re.search(r"omron|欧姆龙|afib", context, re.I)
                 and (MEASUREMENT_HINT.search(hint) or re.search(r"afib|脉搏", context, re.I))))
    is_temp = (re.search(r"体温|耳温|额温|腋温", context + hint)
               or labels.get("thermometer", 0) >= .25)
    if is_bp:
        pair = _consensus(pressures or digits)
        # Require two views agreeing on the full set of readings. A disputed pulse
        # must not discard reliable pressure or borrow a rate from another pair.
        rate = _consensus([r for p, r in paired_rates if p == pair])
        return "血压计", reading(*pair, heart_rate=rate) if pair else None
    if is_temp and not re.search("室温|气温|水温|环境温度", context + hint):
        value = _consensus(temperatures)
        return "体温计", reading(temperature=value) if value else None
    if labelled_rates:
        rate = _consensus(labelled_rates)
        return "心率计", reading(heart_rate=rate) if rate else None
    return "待核对", None


def recognize(data, hint, reader):
    try:
        labels = _classify(data)
    except Exception:
        labels = {}
    if (labels.get("food", 0) >= .45
            and max(labels.get(k, 0) for k in ("plate", "bowl", "tableware", "meal", "dish")) >= .35):
        return "餐食", None
    with Image.open(io.BytesIO(data)) as raw:
        raw.thumbnail((1500, 1500))
        picture = ImageOps.exif_transpose(raw).convert("RGB")
    if sys.platform == "win32":
        # Windows line OCR can merge separate fields and drop their labels.
        # Inspect the original pixels before relying on the system language pack.
        from work_orders.meter_ocr import read_display

        display = read_display(picture)
        if display is not None:
            return display
    first = reader.lines(picture)
    text = " ".join(t[0] for t in first)
    if not (MEASUREMENT_HINT.search(hint) or re.search(
            r"血压|体温|mmhg|omron|欧姆龙|脉搏|心率|脉率|心跳|bpm|pulse|heart rate|hr\b|°|℃|sys\b|dia\b|\d\d\.\d", text, re.I)
            or labels.get("thermometer", 0) >= .25):
        return "待核对", None
    # Correct tilt in both directions. A repeated reading must agree as a
    # pair, never assemble a high and a low from different OCR outcomes.
    frames = [first]
    for angle in (5, -5, 10, -10, 15, -15):
        view = picture.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor="white")
        frames.append(reader.lines(view))
    return _screen_reading(frames, hint, labels)


def _nearby(rows, source, radius):
    for row in rows[max(0, source["id"]-1-radius):source["id"]+radius]:
        if (row is not source and source["sender"] and row["sender"] == source["sender"]
                and row["time"] == source["time"]):
            yield row


def _day(row):
    return message_day(row["time"], row.get("export_day"))


def _daily_menus(rows, orders=()):
    """Count distinct menu messages, including ones omitted from the model's orders."""
    sources = {row["id"] for row in rows if menu_entry(row["text"])}
    by_day = defaultdict(set)
    for mid in sources:
        by_day[_day(rows[mid - 1])].add(mid)
    # A model can also recognize one menu split across several messages.
    for order in orders:
        ids = order["source_ids"]
        if order.get("category") == "备餐安排" and not sources.intersection(ids):
            days = {_day(rows[mid - 1]) for mid in ids}
            by_day[days.pop() if len(days) == 1 else None].add(ids[0])
    return by_day


def _unique_menu(menus, day):
    candidates = menus.get(day, ())
    if day and not menus.get(None) and len(candidates) == 1:
        return next(iter(candidates))
    return None


def menu_context(excel, selected, fallback):
    """Select candidate pictures before narrowing the transcript to one menu."""
    from work_orders.intake import load_chat
    try:
        _, rows = load_chat(excel, include_photos=True)
    except Exception:
        return fallback
    hits = [m for m in rows if all(m[k] == fallback[0][k] for k in ("text", "time", "sender"))]
    if len(hits) != 1:
        return fallback
    menu = hits[0]
    day = _day(menu)
    if _unique_menu(_daily_menus(rows), day) == menu["id"]:
        ids = {m["id"] for m in rows if m.get("photo") and _day(m) == day}
    else:
        nearby = list(_nearby(rows, menu, 3))
        if not menu["time"] or any(menu_entry(m["text"]) for m in nearby):
            return fallback
        ids = {m["id"] for m in nearby if m.get("photo") and _day(m) == day}
    for change in menu_changes(rows).get(menu["id"], []):
        ids.update(change["source_ids"] + change["context_ids"])
    return [dict(menu, id=1)] + [dict(rows[mid-1], id=i) for i, mid in enumerate(sorted(ids), 2)]


def only_menu(result):
    order = result["orders"][0]
    # Exclude unrelated photos and renumber *both* kinds of evidence together.
    keep = sorted({1, *order["context_ids"], *order["photo_ids"]})
    mapping = {mid: i for i, mid in enumerate(keep, 1)}
    messages = [dict(result["messages"][mid-1], id=mapping[mid]) for mid in keep]
    for field in ("context_ids", "photo_ids"):
        order[field] = [mapping[mid] for mid in order[field]]
    result.update(orders=[order], messages=messages, vital_signs=[],
                  summary="所选菜单及相关进展、餐食照片，请对照原话核实。")
    result.pop("service_summary", None)
    return result


def _link_photos(result):
    rows = result["messages"]
    orders = result["orders"]
    menus = _daily_menus(rows, orders)
    for order in orders:
        order["photo_ids"] = []
    for row in rows:
        if not row.get("photo_sha256") or row["photo_kind"] in DEVICES:
            continue
        day = _day(row)
        mid = _unique_menu(menus, day) if row["photo_kind"] == "餐食" else None
        if mid is not None:
            matches = [o for o in orders if mid in o["source_ids"]]
        else:
            # Multiple menus: retain the narrow sender/time match, never pick by day alone.
            nearby = {m["id"] for m in _nearby(rows, row, 3) if _day(m) == day}
            close = nearby.intersection(menus.get(day, ()))
            matches = []
            if row["photo_kind"] == "餐食" and row["time"] and len(close) == 1:
                matches = [o for o in orders if close.intersection(o["source_ids"])]
            if not matches:
                matches = [o for o in orders if row["id"] in o["context_ids"]
                           and o.get("category") != "备餐安排"
                           and nearby.intersection(o["source_ids"])]
        if len(matches) == 1:
            matches[0]["photo_ids"].append(row["id"])


def photo_count(rows):
    """Count photo rows attempted, including duplicates and unreadable files."""
    return sum(bool(row.get("photo")) for row in rows)


def collect(rows, folder, notify=lambda _: None, *, approved=None, photo_progress=None):
    """Send only explicitly approved photo hashes. Unselected photos stay local."""
    approved = approved or {}
    cloud_results = {}
    offline = False
    items = []
    total = photo_count(rows)
    done = 0
    with LocalOCR() as reader:
        for row in rows:
            number = row["id"]
            if not row.get("photo"):
                if not row["text"].startswith(("[图文或其他]", "[边界片段]")):
                    items.extend(draft(number, values, "文字") for values in from_message(row["text"]))
                continue
            done += 1
            engine = "华数 DeepSeek" if number in approved and not offline else "本机"
            message = f"正在用{engine}识别图片  {done} / {total}"
            if photo_progress:
                photo_progress(message, done - 1)
            else:
                notify(message)
            try:
                data = image_bytes(folder, row["photo"])
            except (OSError, ValueError, Image.DecompressionBombError, SyntaxError, EOFError):
                row["photo_kind"] = "无法读取"
                continue
            digest = hashlib.sha256(data).hexdigest()
            if number in approved and digest != approved[number]:
                row["photo_kind"] = "无法读取"
                row["photo_engine"] = "changed"
                continue
            row["photo_sha256"] = digest
            hint = " ".join(m["text"] for m in _nearby(rows, row, 1))
            if number in approved and digest not in cloud_results and not offline:
                try:
                    cloud_results[digest] = wasu_photos.recognize(data)
                except RuntimeError:
                    # Avoid multiplying failures or charges on a gateway error.
                    offline = True
                except (OSError, ValueError, SyntaxError, EOFError):
                    cloud_results[digest] = None
            remote = cloud_results.get(digest) if number in approved else None
            if remote is not None:
                kind, values = remote
                row["photo_engine"] = "deepseek"
            else:
                row["photo_engine"] = "fallback" if number in approved else "local"
                try:
                    kind, values = recognize(data, hint, reader)
                except Exception:
                    kind, values = "待核对", None
            row["photo_kind"] = kind
            if values:
                items.append(draft(number, values, "图片"))
    return items


def merge_vital_evidence(rows, items):
    """Pair a unique photo and text reading within one group's transcript."""
    matches = defaultdict(list)
    for index, item in enumerate(items):
        if (item.get("preview_status") != "待核实" or item.get("edited_at")
                or item.get("measured_at") or item.get("text_source_id")
                or item["origin"] not in ("图片", "文字")):
            continue
        source = rows[item["source_id"] - 1]
        day = _day(source)
        values = (item["systolic_mmhg"], item["diastolic_mmhg"], item.get("heart_rate_bpm"))
        if not day or None in values:
            continue
        if item["origin"] == "图片":
            if not source.get("photo_sha256"):
                continue
        elif re.search(r"复测|(?:重|重新|再|再次|又)(?:测|量)|第[二三23]次", source["text"]):
            continue
        matches[(day, item.get("lead_id"), *values)].append(index)

    merged = list(items)
    for indices in matches.values():
        # With several candidates, a repeat measurement could be lost by guessing.
        if len(indices) != 2:
            continue
        a, b = indices
        if items[a]["origin"] == items[b]["origin"]:
            continue
        photo, text = (items[a], items[b]) if items[a]["origin"] == "图片" else (items[b], items[a])
        temperature = photo["temperature_c"]
        if temperature is not None and text["temperature_c"] not in (None, temperature):
            continue
        # Keep the photo as the primary source for evidence and timestamp fallback.
        merged[a] = dict(
            photo,
            text_source_id=text["source_id"],
            temperature_c=temperature if temperature is not None else text["temperature_c"],
        )
        merged[b] = None
    return [item for item in merged if item is not None]


def complete(result, items):
    """Associate evidence and add the readings once all photos have been processed."""
    result["vital_signs"] = merge_vital_evidence(result["messages"], items)
    _link_photos(result)
    if result.get("summary"):
        update_summary(result)
    return result


def analyze(result, folder, notify=lambda _: None, *, approved=None):
    items = collect(result["messages"], folder, notify, approved=approved)
    return complete(result, items)
