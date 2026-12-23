"""Stream previously captured WeChat screens into a local, portable transcript."""

from __future__ import annotations

import hashlib
import html
import re
import tempfile
from collections import OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import xlsxwriter
from PIL import Image

CHAT_BOX = (0, 298, 1124, 2278)
PAGE_HEIGHT = CHAT_BOX[3] - CHAT_BOX[1]
BACKGROUND = 237
SHEET_ROWS = 60000  # Excel has a separate per-sheet hyperlink limit.
Page = tuple[Path, int]


def _runs(mask: np.ndarray, gap: int) -> list[tuple[int, int]]:
    indices = np.flatnonzero(mask)
    if not indices.size:
        return []
    splits = np.where(np.diff(indices) > gap + 1)[0] + 1
    return [(int(run[0]), int(run[-1]) + 1) for run in np.split(indices, splits)]


def _direction(ink: np.ndarray) -> str:
    for start, end, side in ((34, 150, "left"), (1007, 1122, "right")):
        if np.count_nonzero(ink[:125, start:end].sum(axis=1) > 70) > 75:
            return side
    return "center"


@dataclass
class Block:
    pixels: np.ndarray
    side: str
    edge: bool
    position: int = 0


def message_spans(pixels):
    ink = np.any(pixels != BACKGROUND, axis=2)
    spans = []
    for start, end in _runs(ink.any(axis=1), 25):
        side = _direction(ink[start:end])
        # An attached quote has no avatar and sits close below the bubble.
        if (
            spans
            and side == "center"
            and spans[-1][2] != "center"
            and start - spans[-1][1] <= 44
        ):
            spans[-1] = (spans[-1][0], end, spans[-1][2])
        else:
            spans.append((start, end, side))
    return spans


def _blocks(pages: list[Page], notify: Callable[[str], None]) -> Iterator[Block]:
    """Keep overlap pixels only once, retaining an unfinished bubble across pages."""
    carry = np.empty((0, CHAT_BOX[2], 3), dtype=np.uint8)
    cursor = -sum(shift for _, shift in pages)
    at_start = True
    for index in reversed(range(len(pages))):
        path, shift = pages[index]
        if (index == 0 and shift != 0) or (index > 0 and not 0 < shift < PAGE_HEIGHT):
            raise ValueError("截图重叠数据无效，请重新采集。")
        height = shift if index else PAGE_HEIGHT
        with Image.open(path) as image:
            if image.size != (1156, 2510):
                raise ValueError("截图尺寸与当前微信识别布局不匹配。")
            chunk = np.asarray(image.crop((0, 298, 1124, 298 + height)).convert("RGB"))
        pixels = np.concatenate((carry, chunk))
        spans = message_spans(pixels)
        cut = len(pixels)
        if index and spans and len(pixels) - spans[-1][1] <= 44:
            # Wait for the next screen before deciding if the last run is complete.
            # A partial avatar could still belong to a new message.
            cut = spans.pop()[0]
            if spans and cut - spans[-1][1] <= 44:
                cut = spans.pop()[0]
        for start, end, side in spans:
            edge = (at_start and start == 0) or (not index and end == len(pixels))
            yield Block(pixels[start:end], side, edge, cursor + start)
        if len(pixels) - cut > 8000:
            # An unbroken image or a layout change must not grow the buffer forever.
            yield Block(pixels[cut:], "center", True, cursor + cut)
            cut = len(pixels)
        cursor += cut
        carry = pixels[cut:].copy()
        at_start = at_start and cut == 0
        notify(f"正在整理第 {len(pages) - index} / {len(pages)} 屏")


class Recognizer:
    """PaddleOCR CTC recognizer for one line at a time. No external service."""

    def __init__(self):
        import onnxruntime as ort

        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 3
        options.inter_op_num_threads = 1
        model = Path(__file__).resolve().with_name("rec.onnx")
        self.session = ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name
        characters = self.session.get_modelmeta().custom_metadata_map["character"]
        self.alphabet = [""] + characters.split("\n") + [" "]
        self.cache = OrderedDict()

    def line(self, image: np.ndarray) -> tuple[str, float]:
        height, width = image.shape[:2]
        key = (height, width, hashlib.blake2b(image.tobytes(), digest_size=16).digest())
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        target = min(1600, max(12, round(width * 48 / height)))
        resized = Image.fromarray(image).resize((target, 48), Image.Resampling.BILINEAR)
        data = np.zeros((1, 3, 48, max(160, target + 9)), dtype=np.float32)
        data[0, :, :, :target] = np.asarray(resized)[:, :, ::-1].transpose(2, 0, 1) / 127.5 - 1
        matrix = self.session.run(None, {self.input_name: data})[0][0]
        ids = matrix.argmax(axis=1)
        selected = (ids != 0) & (ids != np.r_[-1, ids[:-1]])
        text = "".join(self.alphabet[i] for i in ids[selected]).strip()
        score = float(matrix.max(axis=1)[selected].mean()) if selected.any() else 0.0
        if len(self.cache) >= 1024:
            self.cache.popitem(last=False)
        self.cache[key] = text, score
        return text, score

    def scan(self, pixels: np.ndarray, gray=False) -> tuple[str, float]:
        if not pixels.size:
            return "", 0.0
        mask = pixels[:, :, 0] < 221 if gray else pixels[:, :, 1] < 154
        lines = []
        for start, end in _runs(mask.any(axis=1), 11):
            if not 8 <= end - start <= 100:
                continue
            columns = np.flatnonzero(mask[start:end].any(axis=0))
            image = pixels[start:end, columns[0] : columns[-1] + 1]
            if gray:
                level = image[:, :, 0].astype("float32")
                enhanced = np.clip((level - 140) * 255 / 97, 0, 255).astype("uint8")
                image = np.repeat(enhanced[:, :, None], 3, axis=2)
            pad = max(4, round((end - start) * 0.21))
            padded = np.pad(image, ((pad, pad), (7, 7), (0, 0)), constant_values=255)
            lines.append(self.line(padded))
        text = "".join(value for value, _ in lines)
        # On a menu, row boundaries separate dish names. Ordinary chat still
        # joins wrapped text, including sender labels and time markers.
        if not gray and "主食" in text and "辅食" in text:
            text = "\n".join(value for value, _ in lines if value)
        return text, min((score for _, score in lines), default=0)


@dataclass
class Message:
    kind: str
    sender: str
    text: str
    review: bool = False


def _read(block: Block, ocr: Recognizer) -> Message:
    pixels = block.pixels
    if block.edge:
        return Message("边界片段", "待核对", "截图边界处的内容，请查看原图。", True)
    if block.side == "center":
        text, score = ocr.scan(pixels, gray=True)
        if re.fullmatch(r".{0,25}?\d{1,2}[:：]\d{2}", text):
            label = re.sub(r"(?<=\d)[:：](?=\d{2}$)", ":", text)
            label = re.sub(r"(?<=[日一二三四五六天昨])(?=\d{1,2}:\d{2}$)", " ", label)
            return Message("时间", "", label, score < 0.88)
        return Message("提示", "微信", text or "请查看原图", score < 0.88)
    left = block.side == "left"
    sender, name_score = ocr.scan(pixels[:50, 175:1010], gray=True) if left else ("我", 1)
    sender = sender or "群成员"
    body = pixels[56:] if left else pixels
    if len(body) >= 114:
        stripe = body[:, 192:208] if left else body[:, 927:950]
        if left:
            color = np.all(stripe == 255, axis=2)
        else:
            color = (stripe[:, :, 1] > 202) & (stripe[:, :, 0] < 190) & (stripe[:, :, 2] < 190)
        # Locate the actual lower bubble edge instead of assuming a fixed line height.
        # This leaves room for resampling, different font metrics and a quoted reply.
        for start, stop in _runs(color.mean(axis=1) > 0.70, 6):
            if start <= 18 and stop - start >= 80:
                text, score = ocr.scan(body[:stop, 183:973])
                if text:
                    kind = "文字"
                    if len(body) - stop > 12:
                        quote, quote_score = ocr.scan(body[stop + 3 :, 180:975], gray=True)
                        text += "\n引用或附加内容　" + (quote or "请查看原图")
                        score = min(score, quote_score)
                        kind = "文字及引用"
                    return Message(kind, sender, text, min(score, name_score) < 0.88)
                break
    return Message("图文或其他", sender, "查看图片、表情或其他消息截图", name_score < 0.88)


def _escape(value: str) -> str:
    literal = html.escape(value, quote=False)
    return re.sub(r"([\\*_#\[\]~|" + chr(96) + r"])", r"\\\1", literal).replace("\n", "  \n")


class Spreadsheet:
    def __init__(self, book, title: str, context: str, *, photos=False):
        self.book = book
        self.photos = photos
        self.capacity = SHEET_ROWS // 2 if photos else SHEET_ROWS
        self.title = title
        self.context = context
        self.count = 0
        self.sheet = None
        common = {"font_name": "微软雅黑", "font_size": 10, "valign": "vcenter"}
        self.heading = book.add_format(
            {
                **common,
                "bg_color": "#15344A",
                "font_color": "white",
                "font_size": 14,
                "bold": True,
                "indent": 1,
            }
        )
        self.details = book.add_format(
            {
                **common,
                "bg_color": "#E3F2F2",
                "font_color": "#214C54",
                "text_wrap": True,
                "indent": 1,
            }
        )
        self.columns = book.add_format(
            {
                **common,
                "bg_color": "#126F73",
                "font_color": "white",
                "bold": True,
                "align": "center",
            }
        )
        self.styles = []
        for tint in ("#FFFFFF", "#F0F6F9"):
            props = {
                **common,
                "bg_color": tint,
                "font_color": "#19364A",
                "text_wrap": True,
                "indent": 1,
            }
            self.styles.append(
                (
                    book.add_format(props),
                    book.add_format({**props, "font_color": "#0066A2", "underline": True}),
                )
            )
        self.alert = book.add_format(
            {**common, "bg_color": "#FFF0CD", "font_color": "#834D00", "align": "center"}
        )
        self._new_sheet()

    def _new_sheet(self):
        number = self.count // self.capacity + 1
        self.sheet = self.book.add_worksheet("聊天记录" if number == 1 else f"聊天记录 {number}")
        sheet = self.sheet
        sheet.hide_gridlines(2)
        sheet.freeze_panes(3, 2)
        for col, width in enumerate((11, 25, 22, 17, 71, 14, 16)):
            sheet.set_column(col, col, width)
        if self.photos:
            sheet.set_column(7, 7, 25)
            sheet.write_url(0, 7, "external:图片/聊天图片", self.styles[0][1], "打开聊天图片文件夹")
        sheet.set_row(0, 35)
        sheet.merge_range(0, 0, 0, 6, self.title, self.heading)
        sheet.set_row(1, 43)
        sheet.merge_range(1, 0, 1, 6, self.context, self.details)
        sheet.set_row(2, 26)
        sheet.write_row(
            2,
            0,
            ["序号", "微信时间分组", "发言人", "类型", "消息内容", "识别提示", "原始画面"]
            + (["聊天图片"] if self.photos else []),
            self.columns,
        )
        sheet.set_landscape()
        sheet.fit_to_pages(1, 0)
        sheet.repeat_rows(0, 2)
        sheet.set_tab_color("#126F73")

    def append(self, item, label, evidence, photo=None):
        if self.count and self.count % self.capacity == 0:
            self.finish()
            self._new_sheet()
        row = 3 + self.count % self.capacity
        plain, link = self.styles[self.count % 2]
        self.count += 1
        sheet = self.sheet
        height = sum(max(1, (len(line) + 29) // 30) for line in item.text.splitlines())
        sheet.set_row(row, min(405, max(32, 12 + height * 19)))
        sheet.write_number(row, 0, self.count, plain)
        for column, field in enumerate((label, item.sender, item.kind, item.text), 1):
            sheet.write_string(row, column, field[:32767], plain)
        sheet.write_string(
            row, 5, "请核对" if item.review else "", self.alert if item.review else plain
        )
        if sheet.write_url(row, 6, "external:" + evidence, link, "查看截图") != 0:
            raise RuntimeError("写入 Excel 截图链接失败。")
        if photo and sheet.write_url(row, 7, "external:" + photo, link, Path(photo).name) != 0:
            raise RuntimeError("写入 Excel 聊天图片链接失败。")

    def finish(self):
        if self.count:
            self.sheet.autofilter(2, 0, 3 + (self.count - 1) % self.capacity, 7 if self.photos else 6)


@dataclass(frozen=True)
class PreviewImage:
    path: Path
    digest: bytes
    block_count: int

    def read(self) -> bytes:
        data = self.path.read_bytes()
        if hashlib.sha256(data).digest() != self.digest:
            raise ValueError("预览图片已更改，已停止上传。")
        return data


@dataclass(frozen=True)
class GroupPreview:
    group: str
    screens: int
    images: tuple[PreviewImage, ...]


@dataclass
class BatchTranscript:
    preview: GroupPreview
    results: list[list[Message]]


def prepare_preview(group, pages, folder, notify, stop) -> GroupPreview:
    """Pack non-overlapping chat blocks oldest first, keeping each bubble intact."""
    images = []
    chunks = []
    gap = 32
    height = gap

    def flush():
        canvas = Image.new("RGB", (CHAT_BOX[2], max(320, height)), (BACKGROUND,) * 3)
        top = gap
        for pixels in chunks:
            canvas.paste(Image.fromarray(pixels), (0, top))
            top += len(pixels) + gap
        path = folder / f"preview-{len(images):06d}.png"
        canvas.save(path, compress_level=3)
        images.append(PreviewImage(path, hashlib.sha256(path.read_bytes()).digest(), len(chunks)))

    for block in _blocks(pages, notify):
        if stop.is_set():
            raise InterruptedError
        if chunks and height + len(block.pixels) + gap > PAGE_HEIGHT:
            flush()
            chunks.clear()
            height = gap
        chunks.append(block.pixels)
        height += len(block.pixels) + gap
    if chunks:
        flush()
    return GroupPreview(group, len(pages), tuple(images))


def _cloud_rows(messages, path, links, consumed, count):
    # The model can merge or omit rows. Only associate a photo when the
    # block count and the positions of the media messages both agree.
    expected = {i for i in range(1, count + 1) if i + consumed in links}
    media = {i for i, msg in enumerate(messages, 1) if msg.kind == "图文或其他"}
    aligned = len(messages) == count and expected == media
    for i, item in enumerate(messages, 1):
        yield item, path, links.get(consumed + i) if aligned else None


def _batch_items(batch, pages, notify, staging, links):
    # Only a contiguous prefix can have succeeded. Count source blocks, not
    # model rows: a sheet may contain timestamps, quotes and repeated messages.
    consumed = 0
    for i, messages in enumerate(batch.results):
        image = batch.preview.images[i]
        path = f"图片/华数{i + 1:06d}.png"
        (staging / path).write_bytes(image.read())
        yield from _cloud_rows(messages, path, links, consumed, image.block_count)
        consumed += image.block_count
    if len(batch.results) < len(batch.preview.images):
        yield from _local_items(pages, notify, staging, links, skip=consumed)


def _local_items(pages, notify, staging, links, *, skip=0):
    notify("正在加载本地文字识别模型")
    ocr = Recognizer()
    for number, block in enumerate(_blocks(pages, notify), 1):
        if number <= skip:
            continue
        path = f"图片/{number:06d}.png"
        Image.fromarray(block.pixels).save(staging / path, compress_level=3)
        item = _read(block, ocr)
        if number in links:
            item = Message("图文或其他", item.sender, "聊天图片", item.review)
        yield item, path, links.get(number)


def write_report(
    folder: Path, group: str, pages: list[Page], reason: str, notify: Callable[[str], None],
    *, cloud_items: list[Message] | None = None,
    cloud_batch: BatchTranscript | None = None,
    photos=None,
) -> dict:
    """Write Excel, Markdown and evidence into a fresh per-group directory."""
    if not pages:
        raise ValueError("没有可用截图。")
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    xlsx = folder / "聊天记录.xlsx"
    md = folder / "聊天记录.md"
    pictures = folder / "图片"
    if any(path.exists() for path in (xlsx, md, pictures)):
        raise FileExistsError("导出目录中已有同名记录，请选择新的文件夹。")
    date = datetime.fromtimestamp(Path(pages[0][0]).stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    source = "本地 OCR"
    if cloud_items is not None or cloud_batch is not None:
        source = "华数 DeepSeek V4.1 Flash"
    if cloud_batch is not None:
        preview = cloud_batch.preview
        if cloud_items is not None or preview.group != group or preview.screens != len(pages):
            raise ValueError("预览与本次导出的群聊不一致。")
        done = len(cloud_batch.results)
        if done < len(preview.images):
            source += f"（前 {done} 张）与本地 OCR（其余部分）"
    context = (
        f"采集于 {date}，共 {len(pages)} 屏。{reason.rstrip('。')}。\n"
        f"时间沿用微信的分组标记，文字与昵称由{source}识别，可能有错漏。请保留同目录的「图片」文件夹。"
    )
    with tempfile.TemporaryDirectory(dir=folder, prefix="整理中-") as temp:
        staging = Path(temp)
        (staging / pictures.name).mkdir()
        links = photos.publish(pages, staging) if photos else {}
        if photos:
            photo_note = photos.summary(len(links))
            context += f" 聊天图片保存 {len(links)} 张，尝试 {len(photos.attempts)} 张。"
            if photo_note:
                context += photo_note + "。"

        if cloud_batch is not None:
            items = _batch_items(cloud_batch, pages, notify, staging, links)
        elif cloud_items is None:
            items = _local_items(pages, notify, staging, links)
        else:
            if len(pages) != 1:
                raise ValueError("单屏预览与截图数量不一致。")
            with Image.open(pages[0][0]) as screen:
                screen.crop(CHAT_BOX).save(staging / "图片/画面.png")
            count = sum(1 for _ in _blocks(pages, notify)) if links else 0
            items = _cloud_rows(cloud_items, "图片/画面.png", links, 0, count)
        table, texts = _write_transcript(
            staging, group=group, context=context, items=items,
            photo_paths=set(links.values()), photos=bool(links), pages=pages,
            inline_media=cloud_items is None,
        )
        for destination in (pictures, md, xlsx):
            (staging / destination.name).rename(destination)
    result = {"rows": table.count, "texts": texts, "xlsx": str(xlsx), "md": str(md)}
    if photos:
        result.update(photos=len(links), attempts=len(photos.attempts), photo_note=photo_note)
    return result


def _write_transcript(staging, *, group, context, items, photo_paths, photos,
                      pages=None, inline_media=True):
    """Write the same portable workbook and Markdown for captured or merged rows."""
    options = {"constant_memory": True, "strings_to_formulas": False,
               "strings_to_urls": False, "tmpdir": str(staging)}
    label = "未显示时间"
    texts = 0
    with (
        (staging / "聊天记录.md").open("w", encoding="utf-8-sig") as doc,
        xlsxwriter.Workbook(str(staging / "聊天记录.xlsx"), options) as book,
    ):
        table = Spreadsheet(book, f"{group} · 聊天记录", context, photos=photos)
        unlinked = set(photo_paths)
        doc.write(f"# {_escape(group)} · 聊天记录\n\n{_escape(context)}\n\n")
        for item, path, photo in items:
            if item.kind == "时间":
                label = item.text
                suffix = f"　[时间截图]({path})" if path else ""
                doc.write(f"## {_escape(label)}{suffix}\n\n")
                continue
            table.append(item, label, path, photo)
            if item.kind in ("文字", "文字及引用"):
                texts += 1
            review = "　〔请核对〕" if item.review else ""
            doc.write(
                f"**{_escape(item.sender)}**　{_escape(item.text)}{review}　[截图]({path})\n\n"
            )
            if photo:
                doc.write(f"[打开聊天图片]({photo})\n\n![消息 {table.count}]({photo})\n\n")
                unlinked.discard(photo)
            elif (inline_media and not path.startswith("图片/华数")
                    and item.kind in ("边界片段", "图文或其他")):
                doc.write(f"![消息 {table.count}]({path})\n\n")
        if not table.count and pages:
            with Image.open(pages[0][0]) as screen:
                screen.crop(CHAT_BOX).save(staging / "图片/画面.png")
            doc.write("未识别到消息。 [查看聊天画面](图片/画面.png)\n")
            table.sheet.write_url(
                3, 6, "external:图片/画面.png", table.styles[0][1], "查看画面"
            )
        if unlinked:
            doc.write("## 聊天图片（请对照截图核实消息）\n\n")
            for photo in sorted(unlinked):
                doc.write(f"[{Path(photo).name}]({photo})\n\n")
        table.finish()
    return table, texts
