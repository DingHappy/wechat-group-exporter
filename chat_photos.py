"""Opt-in, local copies of still photos saved using WeChat's own gallery."""

import io
import re
import shutil
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from phone import GALLERY, SIZE
from report import CHAT_BOX, _blocks, _runs, message_spans

STICKER_VIEWER = "com.tencent.mm.plugin.lite.ui.WxaLiteAppLiteUI"
ALBUMS = ("/sdcard/Pictures/WeiXin", "/sdcard/DCIM/WeiXin", "/sdcard/tencent/MicroMsg/WeiXin",
          "/sdcard/Pictures/WeChat", "/sdcard/Download/WeiXin")
FORMATS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}
# The strip between the two avatar columns in the normalised chat layout.
MEDIA_LEFT, MEDIA_RIGHT = 158, 996
CHAT_HEIGHT = CHAT_BOX[3] - CHAT_BOX[1]


def _sample(image):
    small = image.resize((32, 32), Image.Resampling.BOX)
    return np.asarray(small, dtype=np.float32)[2:-2, 2:-2]


def _matches(sample, image):
    other = _sample(image)
    return (sample.std() > 8 and other.std() > 8 and np.abs(other - sample).mean() < 23
            and np.corrcoef(other.ravel(), sample.ravel())[0, 1] > .90)


def _square_sticker(pixels, screen_size):
    """Small WeChat stickers are square on device and lack the rounded corners of photos."""
    if not isinstance(screen_size, tuple):
        return False
    h, w = pixels.shape[:2]
    width = w * screen_size[0] / SIZE[0]
    height = h * screen_size[1] / SIZE[1]
    if w > SIZE[0] / 3 or abs(width - height) > .04 * max(width, height):
        return False
    rounded = 0
    for corner in (pixels, pixels[::-1], pixels[:, ::-1], pixels[::-1, ::-1]):
        background = np.abs(corner[:7, :7].astype(np.int16) - 237).max(axis=2) <= 8
        # Resampling or stitching can leave one row of chat background at the edge.
        if background.sum() >= 10:
            rounded += 1
    return rounded < 2


def photo_swipe_limit(chat, screen_size):
    """Keep the lower edge of a cut thumbnail above the composer on the next page."""
    height = len(chat)
    area = chat[:, MEDIA_LEFT:MEDIA_RIGHT]
    # Sample across the whole viewport, including pale photos on near-white
    # backgrounds. A tile spanning both edges cannot fit yet, so keep moving.
    stride = 4
    sample = np.abs(area[:, ::stride].astype(np.int16) - 237).max(axis=2)
    runs = _runs((sample > 2).sum(axis=1) * stride > 96, 4)
    if runs and runs[0][0] <= 10 and height // 3 <= runs[0][1] < height:
        room = height - runs[0][1]
        # Use the same 1.4 travel allowance as the post-swipe alignment check.
        # Leave a small margin and keep making progress on oversized images.
        return min(round(height * .35), max(100, int((room - 12) / 1.4)))
    ink = sample[:height * 2 // 3] > 8
    for top, bottom in _runs(ink.sum(axis=1) * stride > 130, 4):
        if top <= 10 and bottom >= height // 3:
            return round(height * .35)
        if bottom - top < 140 or top >= height // 2:
            continue
        columns = np.flatnonzero(ink[top:bottom].mean(axis=0) > .75)
        if len(columns) and isinstance(screen_size, tuple):
            # A sticker can shrink or lose its corners between animation
            # frames. Be conservative about scrolling, not about discarding
            # photos: only photo_box uses the stricter sticker test.
            width = (int(columns[-1] - columns[0]) + 1) * stride
            w = width * screen_size[0] / SIZE[0]
            h = (bottom - top) * screen_size[1] / SIZE[1]
            if width <= SIZE[0] / 3 and abs(w - h) <= .18 * max(w, h):
                return round(height * .35)
    return round(height * .45)


def _photo_bounds(ink, side):
    # Ignore captions and icons. The surrounding message and the avatar
    # columns bound the thumbnail, regardless of the phone's aspect ratio.
    runs = _runs(ink.sum(axis=1) > 96, 4)
    large = [(a, b) for a, b in runs if b - a >= 100]
    if len(large) != 1:
        return None
    top, bottom = large[0]
    if len(ink) - bottom > 6 or not (36 <= top <= 94 if side == "left" else top <= 10):
        return None
    columns = np.flatnonzero(ink[top:bottom].mean(axis=0) > .75)
    if not len(columns):
        return None
    x, end = int(columns[0]) + MEDIA_LEFT, int(columns[-1]) + MEDIA_LEFT + 1
    if x <= MEDIA_LEFT or end >= MEDIA_RIGHT or end - x < 100:
        return None
    if abs(x - 182 if side == "left" else end - 974) > 13:
        return None
    return x, top, end, bottom


def _rounded_photo(tile):
    for edge in (tile, tile[:, ::-1]):
        for corner in (edge[:7, :7], edge[-7:, :7]):
            if (corner == 237).all(axis=2).sum() < 5:
                return False
    return True


def _ordinary_thumbnail(tile, screen_size):
    """Legacy fallback only for photos whose rounded corners were lost in scaling."""
    h, w = tile.shape[:2]
    # Compare in units of screen width on devices with a shorter display.
    if isinstance(screen_size, tuple):
        h *= min(1, screen_size[1] * SIZE[0] / (screen_size[0] * SIZE[1]))
    return (145 <= w <= (MEDIA_RIGHT - MEDIA_LEFT) * 2 / 3 and h >= 140
            and 315 <= max(w, h) <= SIZE[0] * .6)


def _photo_texture(changes):
    return (changes > 6).mean() >= .10 and (changes == 0).mean() <= .55


def _outlined_photo(tile, patch, changes):
    """Check a faint thumbnail against its frame and the texture inside it."""
    # WeChat draws a thin darker outline with rounded corners around photos.
    # Require both vertical edges and the actual chat background at the corners.
    for edge in (tile, tile[:, ::-1]):
        if (edge[10:-10, :3].max(axis=2).min(axis=1) < 230).mean() < .80:
            return False
    if (patch.min(axis=2) > 215).mean() >= .50:
        # Preserve the gentler texture test for mostly white instruments.
        return (changes > 6).mean() >= .05 and ((changes > 0) & (changes < 13)).mean() >= .10

    # A large grey display can cover most of a pale instrument. Require both
    # detail and gradual shading along both axes to reject text and flat cards.
    vertical = np.abs(np.diff(patch, axis=0)).max(axis=2)
    for delta in (changes, vertical):
        if not _photo_texture(delta) or ((delta > 0) & (delta < 13)).mean() < .20:
            return False
    return True


def photo_box(block, side, screen_size=None):
    """Only accept an avatar-aligned, complete photo. Ignore cards and bubbles."""
    if side not in ("left", "right") or not 100 <= len(block) <= CHAT_HEIGHT:
        return None
    contrast = np.abs(block[:, MEDIA_LEFT:MEDIA_RIGHT].astype(np.int16) - 237).max(axis=2)
    # Retain the usual texture test. A white product photo can be close to
    # the chat background, so recover its full outline with a narrower tolerance.
    for tolerance in (8, 2):
        bounds = _photo_bounds(contrast > tolerance, side)
        if not bounds:
            continue
        x, top, end, bottom = bounds
        tile = block[top:bottom, x:end]
        if _square_sticker(tile, screen_size):
            return None
        # Keep accepting ordinary thumbnails whose corners were lost in
        # resampling. For other shapes require all four WeChat corners so
        # expanding the search doesn't turn rectangular cards into tap targets.
        if not _rounded_photo(tile) and (tolerance == 2 or not _ordinary_thumbnail(tile, screen_size)):
            continue
        patch = tile[::3, ::3].astype(np.int16)
        if patch.std() < 19:
            continue
        changes = np.abs(np.diff(patch, axis=1)).max(axis=2)
        if tolerance == 8:
            if ((np.abs(patch - 237).max(axis=2) <= 8).mean() <= .09
                    and _photo_texture(changes)):
                return bounds
        elif _outlined_photo(tile, patch, changes):
            return bounds
    return None


def _album(phone):
    listing = phone._shell(
        "for d in " + " ".join(ALBUMS) + '; do if [ -d "$d" ]; then '
        'find "$d" -maxdepth 1 -type f -name "mmexport*" -print; fi; done'
    )
    return {line for line in listing.splitlines()
            if line.rpartition("/")[0] in ALBUMS and re.fullmatch(
                r"mmexport[0-9]{10,20}\.(?:jpe?g|png|webp)", line.rpartition("/")[2], re.I)}


def _skip(notify, reason):
    if notify is not None:
        notify(reason)
    return None


def _new_file(phone, before, sample, notify=None):
    reason = "微信相册未发现新增照片，请检查相册权限和保存路径"
    for delay in (.12, .53, .8, 1.2, 1.5, 2.0):
        phone._wait(delay)
        paths = _album(phone) - before
        if not paths:
            continue
        if len(paths) != 1:
            return _skip(notify, "相册同时出现多个新文件，无法确认照片")
        path = paths.pop()
        size = phone._shell("stat", "-c", "%s", path)
        reason = "相册文件尚未写完或读取不完整"
        if not size.isdigit() or not int(size):
            continue
        if int(size) > 32 * 1024**2:
            return _skip(notify, "相册照片超过 32 MB")
        data = phone._device("exec-out", "cat", path)
        if len(data) != int(size):
            continue
        try:
            with Image.open(io.BytesIO(data)) as original:
                ext = FORMATS.get(original.format)
                if not ext or original.width * original.height > 40_000_000 or getattr(original, "is_animated", False):
                    return _skip(notify, "相册图片格式或尺寸不支持")
                original.draft("RGB", (512, 512))
                if _matches(sample, ImageOps.exif_transpose(original).convert("RGB")):
                    return data, ext
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
        return _skip(notify, "相册照片与聊天缩略图不匹配")
    return _skip(notify, reason)


SAVE_ACTIONS = {"保存图片", "保存到手机", "保存到相册"}
MENU_ACTIONS = {"发送给朋友", "转发", "收藏", "编辑", "翻译", "提取文字", "搜一搜", "取消"}


def _save_labels(lines):
    return [(x, y, r, b) for text, x, y, r, b in lines
            if "".join(text.split()) in SAVE_ACTIONS
            and 0 < x < r < SIZE[0] and SIZE[1] * .55 < y < b < SIZE[1]]


def _save_point(lines):
    labels = _save_labels(lines)
    return labels[0] if len(labels) == 1 else None


def _menu_items(menu, viewer, reader):
    """Read individual labels in a newly opened light action sheet, never the photo."""
    top = int(SIZE[1] * .55)
    pixels = np.asarray(menu)[top:]
    original = np.asarray(viewer)[top:]
    ink = pixels.max(axis=2) < 164
    # Icons, the system navigation bar and the photo itself are not labels.
    for y, end in _runs(ink.sum(axis=1) >= 3, 4):
        if not 20 <= end - y <= 118:
            continue
        band = pixels[y:end]
        if (band.min(axis=2) > 215).mean() < .55:
            continue
        for x, right in _runs(ink[y:end].any(axis=0), 18):
            if not 38 <= right - x <= 340:
                continue
            # Neighbouring actions can wrap onto a second line.
            indices = np.flatnonzero(ink[y:end, x:right].any(axis=1))
            start, stop = y + int(indices[0]), y + int(indices[-1]) + 1
            if not 20 <= stop - start <= 72:
                continue
            patch = pixels[start:stop, x:right]
            change = np.abs(patch.astype(np.int16) - original[start:stop, x:right]).max(axis=2)
            if (change > 25).mean() < .18:
                continue
            text, score = reader.scan(patch)
            label = "".join(text.split())
            if score >= .90 and label in SAVE_ACTIONS | MENU_ACTIONS:
                yield label, x, top + start, right, top + stop


def _windows_save_point(menu, viewer, reader):
    items = list(_menu_items(menu, viewer, reader))
    # Require context beyond the save text. Do not guess the button index.
    if len({row[0] for row in items} & MENU_ACTIONS) < 2:
        return None
    return _save_point(items)


def _menu_label(phone, menu, viewer):
    try:
        lines = list(phone.lines(menu))
    except RuntimeError:
        if sys.platform != "win32":
            raise
        lines = []
    label = _save_point(lines) if len(lines) >= 3 else None
    if sys.platform == "win32" and not label and len(_save_labels(lines)) <= 1:
        # Windows.Media.Ocr can merge an entire row or split a single label.
        from report import Recognizer

        label = _windows_save_point(menu, viewer, Recognizer())
        native = _save_point(lines)
        if label and native and (max(label[0], native[0]) >= min(label[2], native[2])
                                 or max(label[1], native[1]) >= min(label[3], native[3])):
            label = None
    if label and menu.crop(label).tobytes() != viewer.crop(label).tobytes():
        return label
    return None


def _from_viewer(phone, box, sample, notify=None):
    # The activity may be ready before WeChat finishes drawing the picture.
    x, y, r, b = box
    scale = min(SIZE[0] / (r - x), SIZE[1] / (b - y))
    w, h = round((r - x) * scale), round((b - y) * scale)
    cx, cy = SIZE[0] // 2, SIZE[1] // 2
    area = (cx - w//2, cy - h//2, cx + w//2, cy + h//2)
    viewer = phone._screen(GALLERY)
    if not _matches(sample, viewer.crop(area)):
        phone._wait(.55)
        viewer = phone._screen(GALLERY)
        if not _matches(sample, viewer.crop(area)):
            return _skip(notify, "预览大图与聊天缩略图未能核对")
    before = _album(phone)
    phone._input(GALLERY, "swipe", str(cx), str(cy), str(cx), str(cy), "750")
    for delay in (.18, .57):
        phone._wait(delay)
        menu = phone._screen(GALLERY)
        label = _menu_label(phone, menu, viewer)
        if label:
            break
    else:
        phone._input(GALLERY, "keyevent", "4")
        phone._wait(.45)
        return _skip(notify, "未能识别唯一的「保存图片」菜单")
    # Never tap a guessed grid location or an OCR result from a stale menu.
    current = phone._screen(GALLERY)
    if current.crop(label).tobytes() != menu.crop(label).tobytes():
        raise RuntimeError("图片菜单发生变化，已暂停。请返回群聊。")
    l, t, r, b = label
    phone._input(GALLERY, "tap", str((l + r) // 2), str((t + b) // 2))
    return _new_file(phone, before, sample, notify)


def _wait_for(phone, activity):
    # Some phones briefly report an empty focus while switching activities.
    for delay in (.12, .20, .33, .35, .45, .6, .8):
        phone._wait(delay)
        if phone._focus() == activity:
            phone._wait(.10)
            return True
    return False


def download(phone, box, thumbnail, notify=None):
    """Return unmodified file bytes only after returning to the same chat position."""
    if phone.frame().crop(box).tobytes() != thumbnail.tobytes():
        return _skip(notify, "缩略图发生变化，未打开照片")
    x, y, r, b = box
    phone._input(phone._activity, "tap", str((x + r) // 2), str((y + b) // 2))
    if not _wait_for(phone, GALLERY):
        if phone._focus() == STICKER_VIEWER:
            # Only back out of this specific viewer after our own verified tap.
            phone._input(STICKER_VIEWER, "keyevent", "4")
            if not _wait_for(phone, phone._activity) or not _matches(
                _sample(thumbnail), phone.frame().crop(box)
            ):
                raise RuntimeError("表情预览关闭后未能核对原聊天位置，已暂停。")
            return _skip(notify, "微信打开了表情或小程序，已跳过")
        phone.frame()
        return _skip(notify, "微信未打开图片预览页")
    sample = _sample(thumbnail)
    try:
        result = _from_viewer(phone, box, sample, notify)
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
        self.issues = {}

    def _miss(self, position, reason):
        self.issues[position] = reason
        self.notify(reason + "，已保留消息截图")

    def summary(self, linked):
        issues = Counter(self.issues.values())
        if len(self.saved) > linked:
            issues["与最终消息未匹配"] += len(self.saved) - linked
        if not issues and not self.attempts:
            return "导出范围内未识别到完整可下载的照片"
        return "，".join(f"{reason}（{count}）" for reason, count in issues.items())

    def _attempted(self, position):
        return any(position + d in self.attempts for d in range(-4, 5))

    def visit(self, image, shift=0, *, linked=()):
        self.distance += shift
        if image is None:
            return
        pixels = np.asarray(image.crop(CHAT_BOX))
        for start, end, side in message_spans(pixels):
            bottom = image.info.get("composer_top", CHAT_BOX[3])
            if not start or end + CHAT_BOX[1] >= bottom - 2:
                continue
            position = start - self.distance
            if position in linked or self._attempted(position):
                continue
            box = photo_box(pixels[start:end], side, getattr(self.phone, "screen_size", None))
            if not box:
                continue
            x, y, r, b = box
            top = start + CHAT_BOX[1]
            region = (x, y + top, r, b + top)
            thumbnail = image.crop(region)
            self.attempts.add(position)
            self.notify(f"正在保存第 {len(self.attempts)} 张聊天图片")
            result = download(self.phone, region, thumbnail,
                              lambda reason: self._miss(position, reason))
            if not result:
                continue
            data, ext = result
            path = self.folder / f"微信图片-{len(self.saved) + 1:04d}.{ext}"
            path.write_bytes(data)
            self.saved[position] = SavedPhoto(side, _sample(thumbnail), path)

    def restrict(self, first):
        """Drop out-of-day temporary downloads and diagnostics, never phone files."""
        for position in tuple(self.attempts):
            if position < first:
                self.attempts.remove(position)
                self.issues.pop(position, None)
                photo = self.saved.pop(position, None)
                if photo:
                    photo.path.unlink(missing_ok=True)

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
            box = photo_box(block.pixels, block.side, getattr(self.phone, "screen_size", None))
            if box and _matches(photo.sample, Image.fromarray(block.pixels).crop(box)):
                link = "图片/聊天图片/" + photo.path.name
                (staging / link).parent.mkdir(exist_ok=True)
                shutil.copyfile(photo.path, staging / link)
                links[index] = link
        return links
