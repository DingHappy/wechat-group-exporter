"""Match a previous day export during capture and publish a self-contained merged copy."""

import hashlib
import re
import shutil
import tempfile
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

import numpy as np
import openpyxl
from PIL import Image

from chat_history import export_scope
from chat_time import parse_clock
from report import CHAT_BOX, Message, _blocks, _write_transcript


_SCREEN = re.compile(r"图片/(?:华数)?[0-9]{6,9}\.png")
_PHOTO = re.compile(r"微信图片-[0-9]{4,9}\.(?:jpg|png|webp)")


@dataclass(frozen=True)
class Row:
    label: str
    clock: str
    item: Message
    screen: Path
    photo: Path | None
    divider: Path | None


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def _dividers(workbook):
    """Only Markdown carries links to the time-divider crops."""
    md = workbook.with_suffix(".md")
    result = {}
    if md.is_file() and not md.is_symlink():
        with md.open(encoding="utf-8-sig", errors="replace") as stream:
            for line in stream:
                match = re.fullmatch(r"## (.+)　\[时间截图\]\((.+)\)", line.rstrip())
                if match and _SCREEN.fullmatch(match[2]):
                    path = md.parent / match[2]
                    if not path.is_symlink() and path.is_file():
                        result.setdefault(match[1], path)
    return result


def _read(path, group, scope):
    """Revalidate every sheet and accept only the app's relative evidence paths."""
    folder = path.parent
    images = folder / "图片"
    originals = images / "聊天图片"
    if any(p.is_symlink() for p in (path, folder, folder.parent, images, originals)):
        raise ValueError("不合并符号链接")
    photos = {p.name: p for p in originals.glob("微信图片-*")
              if _PHOTO.fullmatch(p.name) and not p.is_symlink() and p.is_file()}
    dividers = _dividers(path)
    rows = []
    book = openpyxl.load_workbook(path, data_only=True, keep_links=False)
    try:
        for sheet in book.worksheets:
            context = sheet["A2"].value or ""
            if (sheet["A1"].value != f"{group} · 聊天记录" or export_scope(context) != scope
                    or sheet["E3"].value != "消息内容" or sheet["G3"].value != "原始画面"):
                raise ValueError("记录范围不一致")
            for cells in sheet.iter_rows(min_row=4, max_col=8):
                number, label, sender, kind, body, review, _, name = (c.value for c in cells)
                if number != len(rows) + 1 or not (label and kind and body):
                    raise ValueError("消息不完整")
                link = cells[6].hyperlink
                relative = (link.target or "").replace("\\", "/") if link else ""
                if not _SCREEN.fullmatch(relative):
                    raise ValueError("截图位置无效")
                screen = folder / relative
                if screen.is_symlink() or not screen.is_file():
                    raise ValueError("缺少对照截图")
                try:
                    clock = parse_clock(label).isoformat(timespec="minutes")
                except ValueError:
                    clock = ""
                rows.append(Row(label, clock, Message(kind, sender or "", body, bool(review)),
                                screen, photos[name] if name else None, dividers.get(label)))
    finally:
        book.close()
    return rows, list(photos.values())


def _same_crop(path, pixels):
    """Only use individual local crops. Allow a rescaled screen to shift by a pixel."""
    with Image.open(path) as image:
        if image.width != CHAT_BOX[2] or abs(image.height - len(pixels)) > 2:
            return False
        saved = np.asarray(image.convert("RGB"))
    if np.array_equal(saved, pixels):
        return True
    # Vertical interpolation can move ink into a neighbouring row. Limit
    # both the pixel error and the net change in each short column segment
    # so that one changed digit cannot hide in a mostly blank screenshot.
    for dy in (0, -1, 1):
        a, b = saved[max(0, dy):], pixels[max(0, -dy):]
        n = min(len(a), len(b))
        if n < 10:
            continue
        diff = a[:n].astype(np.int16) - b[:n]
        error = np.abs(diff)
        if error.max() > 110 or error.mean() > 1.7:
            continue
        integral = np.cumsum(diff, axis=0, dtype=np.int32)
        if np.abs(integral[8:] - integral[:-8]).max() < 180:
            return True
    return False


def _missing_photo(row, screen_size):
    if row.photo or row.item.kind != "图文或其他":
        return False
    from chat_photos import photo_box
    from report import message_spans

    with Image.open(row.screen) as image:
        if image.width != CHAT_BOX[2] or image.height > CHAT_BOX[3] - CHAT_BOX[1]:
            return False
        pixels = np.asarray(image.convert("RGB"))
    return any(photo_box(pixels[a:b], side, screen_size) for a, b, side in message_spans(pixels))


@dataclass(frozen=True)
class HistoryTail:
    """A previous full-day export, scoped to one group and phone date."""
    rows: list[Row]
    start: int
    download_photos: bool

    def match(self, pages, position, label, screen_size):
        """Confirm the last clock AND every old bubble under it in order."""
        try:
            if parse_clock(label).isoformat(timespec="minutes") != self.rows[-1].clock:
                return None
            blocks = (b for b in _blocks(pages, lambda _: None) if b.position >= position - 2)
            marker = next(blocks)
            if (marker.side != "center" or abs(marker.position - position) > 2
                    or not _same_crop(self.rows[-1].divider, marker.pixels)):
                return None
            linked = set()
            for row in self.rows[self.start:]:
                last = next(blocks)
                if last.edge or not _same_crop(row.screen, last.pixels):
                    return None
                if row.photo:
                    linked.add(last.position)
            if self.download_photos:
                # A previous run may have saved only screenshots. Leave those
                # messages available for download, even if no text was added.
                for i, row in enumerate(self.rows):
                    if _missing_photo(row, screen_size):
                        if i < self.start:
                            return None
                        return Overlap(position, None, False, replayed=len(self.rows) - self.start,
                                       linked_photos=frozenset(linked))
            gap = (marker.position + len(marker.pixels), last.position + len(last.pixels))
            return Overlap(position, gap, next(blocks, None) is None)
        except (StopIteration, ValueError, OSError, Image.DecompressionBombError):
            return None


@dataclass(frozen=True)
class Overlap:
    position: int
    # Keep the clock to date new replies, hiding only the verified old bubbles.
    skip: tuple[int, int] | None
    unchanged: bool
    replayed: int = 0
    # Only after verifying the complete tail. Keep these messages for alignment
    # but do not save their originals to the phone album a second time.
    linked_photos: frozenset[int] = frozenset()


def history_tail(path, group, scope, download_photos):
    """Fall back to the normal scan if the saved evidence cannot prove continuity."""
    try:
        rows, _ = _read(path, group, scope)
    except Exception:
        return None
    if not rows or not rows[-1].clock or not rows[-1].divider:
        return None
    start = len(rows) - 1
    while start and rows[start - 1].clock == rows[-1].clock:
        start -= 1
    if any(row.screen.name.startswith("华数") or row.item.kind == "边界片段"
           for row in rows[start:]):
        return None
    return HistoryTail(rows, start, download_photos)


def _keys(rows, digest):
    # A cloud screenshot can cover several messages. Avoid using its digest
    # alone to identify an individual photo when the original is available.
    for r in rows:
        message = r.item
        key = (r.clock or r.label, message.sender, message.kind)
        if message.kind in ("图文或其他", "边界片段") or r.photo or message.text == "请查看原图":
            yield key + (digest(r.photo or r.screen),)
        else:
            yield key + (message.text,)


def _interleave(old, new):
    """Preserve both runs in a gap, using visible clocks where available."""
    i = 0
    for row in new:
        while i < len(old) and (not old[i].clock or not row.clock or old[i].clock <= row.clock):
            yield old[i]
            i += 1
        yield row
    yield from old[i:]


def _matches(a, b):
    """Strip both common ends before aligning the rest, including repeated replies."""
    length = min(len(a), len(b))
    start = 0
    while start < length and a[start] == b[start]:
        start += 1
    yield 0, 0, start
    end = 0
    while end < length - start and a[-1 - end] == b[-1 - end]:
        end += 1
    x, y = len(a) - end, len(b) - end
    if start < min(x, y):
        blocks = SequenceMatcher(None, a[start:x], b[start:y], autojunk=False)
        for u, v, count in blocks.get_matching_blocks():
            if count:
                yield u + start, v + start, count
    yield x, y, end


def _combine(old, new, digest):
    a, b = list(_keys(old, digest)), list(_keys(new, digest))
    # A newly downloaded original can enrich an earlier, identical local crop.
    # Only bridge a crop to a single unambiguous original.
    originals = {}
    for row in old + new:
        if row.photo and not row.screen.name.startswith("华数"):
            originals.setdefault(digest(row.screen), set()).add(digest(row.photo))
    for rows, keys in ((old, a), (new, b)):
        for i, row in enumerate(rows):
            if not row.photo and row.item.kind == "图文或其他":
                matches = originals.get(keys[i][-1])
                if matches and len(matches) == 1:
                    keys[i] = keys[i][:-1] + (next(iter(matches)),)

    # The usual case is a replay of the full day plus a tail. Match by
    # occurrence, never by set membership, even for a long run of "收到".
    merged = []
    i = j = 0
    upgraded = False
    for x, y, count in _matches(a, b):
        merged.extend(_interleave(old[i:x], new[j:y]))
        for before, after in zip(old[x:x + count], new[y:y + count]):
            if after.photo and not before.photo:
                merged.append(after)
                upgraded = True
            else:
                merged.append(before)
        i, j = x + count, y + count
    return merged, upgraded


def _publish(folder, group, scope, rows, extras, added, report):
    images = folder / "图片"
    images.mkdir(parents=True)
    screens = {}
    photos = {}

    def copy_screen(src):
        if src not in screens:
            prefix = "华数" if src.name.startswith("华数") else ""
            target = f"图片/{prefix}{len(screens) + 1:06d}.png"
            shutil.copyfile(src, folder / target)
            screens[src] = target
        return screens[src]

    for row in rows:
        if row.divider:
            copy_screen(row.divider)
        copy_screen(row.screen)
    for src in [r.photo for r in rows if r.photo] + extras:
        if src not in photos:
            (images / "聊天图片").mkdir(exist_ok=True)
            target = f"图片/聊天图片/微信图片-{len(photos) + 1:04d}{src.suffix}"
            shutil.copyfile(src, folder / target)
            photos[src] = target

    def items():
        label = None
        for row in rows:
            if row.label != label:
                label = row.label
                yield Message("时间", "", label), screens.get(row.divider), None
            yield row.item, screens[row.screen], photos.get(row.photo)

    sources = {"华数 DeepSeek" if p.name.startswith("华数") else "本地 OCR" for p in screens}
    context = (f"{scope}。同群合并，新增 {added} 条，共 {len(rows)} 条，聊天图片 {len(photos)} 张。\n"
               f"时间沿用微信分组标记，{'、'.join(sorted(sources))}识别结果请对照截图核实。")
    if report.get("photo_note"):
        context += " " + report["photo_note"] + "。"
    table, texts = _write_transcript(folder, group=group, context=context, items=items(),
                                     photo_paths=set(photos.values()), photos=bool(photos))
    report.update(rows=table.count, texts=texts, added=added)


def _resume(old, new, digest, overlap):
    if overlap is None:
        return _combine(old, new, digest)
    # A masked prefix is already accounted for. Even an identical reply is new.
    count = overlap.replayed
    if not count:
        return old + new, False
    # Old rows kept for a missing photo were verified against individual
    # messages. A rescaled thumbnail may have a different PNG digest.
    if len(new) < count or len(old) < count or any(
        b.screen.name.startswith("华数") or a.clock != b.clock
        for a, b in zip(old[-count:], new[:count])
    ):
        return _combine(old, new, digest)
    rows = old.copy()
    upgraded = False
    for n, row in enumerate(new[:count], len(old) - count):
        if row.photo and not rows[n].photo:
            rows[n] = row
            upgraded = True
    return rows + new[count:], upgraded


def _merge(previous, fresh, merged, group, scope, report, *, overlap=None):
    old, old_files = _read(previous, group, scope)
    new, new_files = _read(fresh / "聊天记录.xlsx", group, scope)
    if not old or not new:
        return fresh
    digest = lru_cache(maxsize=None)(_digest)
    rows, upgraded = _resume(old, new, digest, overlap)
    added = len(rows) - len(old)
    known = {digest(p) for p in old_files}
    if not added and not upgraded and all(digest(p) in known for p in new_files):
        report["duplicate"] = True
        return None
    # Keep photos which the model could not place available in Markdown,
    # without assigning them to a message or a work order by guesswork.
    linked = {digest(r.photo) for r in rows if r.photo}
    extras = {digest(p): p for p in old_files + new_files if digest(p) not in linked}
    _publish(merged, group, scope, rows, list(extras.values()), added, report)
    return merged


def save_with_history(destination, previous, group, scope, write, tell, *, overlap=None):
    """Publish exactly one directory on success, or none for a full replay."""
    with tempfile.TemporaryDirectory(prefix=".merge-", dir=destination.parent) as tmp:
        fresh = Path(tmp) / "fresh"
        fresh.mkdir()
        report = write(fresh)
        tell("正在与同群历史记录核对")
        try:
            result = _merge(previous, fresh, Path(tmp) / "merged", group, scope, report, overlap=overlap)
        except Exception:
            # An unreadable workbook or a moved image must not lose the new capture.
            report["merge_warning"] = True
            result = fresh
        if result is None:
            return {"duplicate": True, "rows": report["rows"]}
        result.rename(destination)
        report.update(xlsx=str(destination / "聊天记录.xlsx"), md=str(destination / "聊天记录.md"))
        return report
