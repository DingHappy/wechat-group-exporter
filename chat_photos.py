"""Opt-in, local copies of still photos saved using WeChat's own gallery."""

import io
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from capture import HISTORY_DURATION_MS, HISTORY_SETTLE_SECONDS, HISTORY_STEP, _realign, offset, slide
from phone import SIZE
from report import CHAT_BOX, _blocks, _runs, message_spans

GALLERY = "com.tencent.mm.ui.chatting.gallery.ImageGalleryUI"
ALBUMS = ("/sdcard/Pictures/WeiXin", "/sdcard/DCIM/WeiXin", "/sdcard/tencent/MicroMsg/WeiXin",
          "/sdcard/Pictures/WeChat", "/sdcard/Download/WeiXin")
FORMATS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}


def _sample(image):
    small = image.resize((32, 32), Image.Resampling.BOX)
    return np.asarray(small, dtype=np.float32)[2:-2, 2:-2]


def _matches(sample, image):
    other = _sample(image)
    return (sample.std() > 8 and other.std() > 8 and np.abs(other - sample).mean() < 23
            and np.corrcoef(other.ravel(), sample.ravel())[0, 1] > .90)


def photo_box(block, side):
    """Only accept an avatar-aligned, complete, textured rectangle. Ignore cards and bubbles."""
    if side not in ("left", "right") or not 150 <= len(block) <= 790:
        return None
    body = block[:, 158:996]
    ink = np.abs(body.astype(np.int16) - 237).max(axis=2) > 8
    runs = _runs(ink.sum(axis=1) > 130, 4)
    large = [(a, b) for a, b in runs if b - a >= 140]
    if len(large) != 1:
        return None
    top, bottom = large[0]
    if len(block) - bottom > 6 or not (36 <= top <= 94 if side == "left" else top <= 10):
        return None
    columns = np.flatnonzero(ink[top:bottom].mean(axis=0) > .75)
    if not len(columns):
        return None
    x, end = int(columns[0]) + 158, int(columns[-1]) + 159
    if not 145 <= end - x <= 560 or not 315 <= max(end - x, bottom - top) <= 690:
        return None
    if abs(x - 182 if side == "left" else end - 974) > 13:
        return None
    patch = block[top:bottom:3, x:end:3].astype(np.int16)
    if (np.abs(patch - 237).max(axis=2) <= 8).mean() > .09:
        return None
    # Plain chat bubbles, illustrations and stickers have large flat areas.
    changes = np.abs(np.diff(patch, axis=1)).max(axis=2)
    if patch.std() < 19 or (changes > 6).mean() < .10 or (changes == 0).mean() > .55:
        return None
    return x, top, end, bottom


def _album(phone):
    listing = phone._shell(
        "for d in " + " ".join(ALBUMS) + '; do if [ -d "$d" ]; then '
        'find "$d" -maxdepth 1 -type f -name "mmexport*" -print; fi; done'
    )
    return {line for line in listing.splitlines()
            if line.rpartition("/")[0] in ALBUMS and re.fullmatch(
                r"mmexport[0-9]{10,20}\.(?:jpe?g|png|webp)", line.rpartition("/")[2], re.I)}


def _new_file(phone, before, sample):
    for delay in (.65, .8, 1.2, 1.5):
        phone._wait(delay)
        paths = _album(phone) - before
        if not paths:
            continue
        if len(paths) != 1:
            return None
        path = paths.pop()
        size = phone._shell("stat", "-c", "%s", path)
        if not size.isdigit() or not 0 < int(size) <= 32 * 1024**2:
            return None
        data = phone._device("exec-out", "cat", path)
        if len(data) != int(size):
            continue
        try:
            with Image.open(io.BytesIO(data)) as original:
                ext = FORMATS.get(original.format)
                if not ext or original.width * original.height > 40_000_000 or getattr(original, "is_animated", False):
                    return None
                original.draft("RGB", (512, 512))
                if _matches(sample, ImageOps.exif_transpose(original).convert("RGB")):
                    return data, ext
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
        return None
    return None


def _save_point(lines):
    labels = [(x, y, r, b) for text, x, y, r, b in lines
              if "".join(text.split()) in ("保存图片", "保存到手机", "保存到相册")
              and 0 < x < r < SIZE[0] and SIZE[1] * .55 < y < b < SIZE[1]]
    if len(labels) == 1:
        return labels[0]
    return None


def _from_viewer(phone, box, sample):
    # Check the centered picture before opening any menu. The reference frame
    # has been rescaled independently along each axis, including letterboxing.
    viewer = phone._screen(GALLERY)
    x, y, r, b = box
    scale = min(SIZE[0] / (r - x), SIZE[1] / (b - y))
    w, h = round((r - x) * scale), round((b - y) * scale)
    cx, cy = SIZE[0] // 2, SIZE[1] // 2
    if not _matches(sample, viewer.crop((cx - w//2, cy - h//2, cx + w//2, cy + h//2))):
        return None
    before = _album(phone)
    phone._input(GALLERY, "swipe", str(cx), str(cy), str(cx), str(cy), "750")
    phone._wait(.75)
    menu = phone._screen(GALLERY)
    lines = list(phone.lines(menu))
    label = _save_point(lines)
    # Avoid tapping text embedded in a photo when no menu appeared.
    if (not label or len(lines) < 3
            or menu.crop(label).tobytes() == viewer.crop(label).tobytes()):
        phone._input(GALLERY, "keyevent", "4")
        phone._wait(.45)
        return None
    # Never tap a guessed grid location or an OCR result from a stale menu.
    current = phone._screen(GALLERY)
    if current.crop(label).tobytes() != menu.crop(label).tobytes():
        raise RuntimeError("图片菜单发生变化，已暂停。请返回群聊。")
    l, t, r, b = label
    phone._input(GALLERY, "tap", str((l + r) // 2), str((t + b) // 2))
    return _new_file(phone, before, sample)


def _wait_for(phone, activity):
    # Some phones briefly report an empty focus while switching activities.
    for delay in (.65, .35, .45, .6, .8):
        phone._wait(delay)
        if phone._focus() == activity:
            phone._wait(.35)
            return True
    return False


def download(phone, box, thumbnail):
    """Return unmodified file bytes only after returning to the same chat position."""
    if phone.frame().crop(box).tobytes() != thumbnail.tobytes():
        return None
    x, y, r, b = box
    phone._input(phone._activity, "tap", str((x + r) // 2), str((y + b) // 2))
    if not _wait_for(phone, GALLERY):
        phone.frame()
        return None
    sample = _sample(thumbnail)
    try:
        result = _from_viewer(phone, box, sample)
    finally:
        if not phone.stop.is_set() and phone._focus() == GALLERY:
            phone._input(GALLERY, "keyevent", "4")
            _wait_for(phone, phone._activity)
    if not _matches(sample, phone.frame().crop(box)):
        raise RuntimeError("保存图片后聊天位置已改变，已暂停以避免跳过消息。")
    return result


@dataclass
class SavedPhoto:
    side: str
    sample: np.ndarray
    path: Path


class PhotoCollector:
    """Identify a message by its position in the stitched transcript, not OCR or sender."""

    def __init__(self, phone, folder, notify):
        self.phone = phone
        self.folder = folder
        self.notify = notify
        self.distance = 0
        self.attempts = set()
        self.saved = {}

    def _attempted(self, position):
        return any(position + d in self.attempts for d in range(-4, 5))

    def visit(self, image, shift=0, *, expected=None):
        self.distance += shift
        if image is None:
            return
        pixels = np.asarray(image.crop(CHAT_BOX))
        for start, end, side in message_spans(pixels):
            bottom = image.info.get("composer_top", CHAT_BOX[3])
            if not start or end + CHAT_BOX[1] >= bottom - 2:
                continue
            position = start - self.distance
            if self._attempted(position):
                continue
            box = photo_box(pixels[start:end], side)
            if not box:
                continue
            x, y, r, b = box
            top = start + CHAT_BOX[1]
            region = (x, y + top, r, b + top)
            thumbnail = image.crop(region)
            if expected is not None:
                # Match the final, day-filtered transcript before opening a viewer.
                key = next((position + d for d in range(-4, 5) if position + d in expected), None)
                if key is None:
                    continue
                expected_side, sample = expected[key]
                if expected_side != side or not _matches(sample, thumbnail):
                    continue
                position = key
                del expected[key]
            self.attempts.add(position)
            self.notify(f"正在保存第 {len(self.attempts)} 张聊天图片")
            result = download(self.phone, region, thumbnail)
            if not result:
                self.notify("无法核实聊天图片，已保留消息截图")
                continue
            data, ext = result
            path = self.folder / f"微信图片-{len(self.saved) + 1:04d}.{ext}"
            path.write_bytes(data)
            self.saved[position] = SavedPhoto(side, _sample(thumbnail), path)

    def revisit(self, pages, window, *, reanchor=None):
        """A photo can scroll off before its time divider confirms its date."""
        pending = {}
        for block in _blocks(pages, lambda _: None):
            if block.edge or self._attempted(block.position):
                continue
            box = photo_box(block.pixels, block.side)
            if box:
                pending[block.position] = (
                    block.side, _sample(Image.fromarray(block.pixels).crop(box))
                )
        if not pending:
            return
        self.notify("正在回到当日照片所在位置")
        current = self.phone.frame()
        stop = self.phone.stop
        if reanchor is not None:
            shift = offset(current, reanchor)
            if shift is None:
                current, shift = _realign(self.phone, stop, reanchor, current, self.notify)
            if shift is None or self.distance + shift < -4:
                self.notify("聊天位置未能核实，已保留消息截图")
                return
            self.distance += shift
        # Walk back over the verified overlap without adding transcript pages.
        # Bound the pass even if the handset barely moves on a swipe.
        for _ in range(2 * len(pages) + 2):
            self.visit(window.crop(current, self.distance), expected=pending)
            if not pending or max(pending) + self.distance <= 0 or self.distance < 100:
                break
            after = slide(self.phone, stop, -min(HISTORY_STEP, self.distance),
                          HISTORY_DURATION_MS, HISTORY_SETTLE_SECONDS)
            shift = offset(after, current)
            if shift is None:
                after, shift = _realign(self.phone, stop, current, after, self.notify)
            if shift is None or shift >= 0 or self.distance + shift < -4:
                break
            self.distance += shift
            current = after
        if pending:
            self.notify("部分当日照片未能重新定位，已保留消息截图")

    def publish(self, pages, staging):
        """Recheck against final filtered blocks. Never publish discarded day-boundary images."""
        links = {}
        if not self.saved:
            return links
        for index, block in enumerate(_blocks(pages, lambda _: None), 1):
            photo = next((self.saved[block.position + d] for d in range(-4, 5)
                          if block.position + d in self.saved), None)
            if not photo or block.edge or block.side != photo.side:
                continue
            box = photo_box(block.pixels, block.side)
            if box and _matches(photo.sample, Image.fromarray(block.pixels).crop(box)):
                link = "图片/聊天图片/" + photo.path.name
                (staging / link).parent.mkdir(exist_ok=True)
                shutil.copyfile(photo.path, staging / link)
                links[index] = link
        return links
