"""Collect overlapping pages, always keeping the last verified page as the anchor."""

import json
import shutil
import time
import zlib
from collections import Counter, defaultdict

import numpy as np
from PIL import Image

CHAT_TOP = 298
CHAT_BOTTOM = 2278
CHAT_WIDTH = 1124
HEIGHT = CHAT_BOTTOM - CHAT_TOP

# Start with a conservative swipe to check how far the list coasts.
HISTORY_STEP = 555
HISTORY_DURATION_MS = 765
HISTORY_SETTLE_SECONDS = 1.30
HISTORY_FAST_SECONDS = 0.32
HISTORY_FAST_DURATION_MS = 500


class AlignmentError(RuntimeError):
    """The current screen could not be joined to the last verified frame."""


def pixels(image):
    return np.asarray(image)[CHAT_TOP:CHAT_BOTTOM, :CHAT_WIDTH]


def signatures(array):
    # Exclude avatars and the scroll bar. Flat background rows cannot anchor a join.
    stripe = array[:, 165:996:3, 0].copy()
    positions = defaultdict(list)
    for y in np.flatnonzero(np.ptp(stripe, axis=1) > 20):
        positions[zlib.crc32(stripe[y])].append(int(y))
    return positions


def _rescaled_offset(first, second, stationary=None):
    """Match overlapping rows after resampling has changed individual pixels."""
    height = len(first)

    def profile(page):
        stripe = page[:, 165:965:2, 0].astype(np.float32) - 237
        # Horizontal pooling preserves the vertical displacement in reference pixels.
        rows = stripe.reshape(height, 25, -1).mean(axis=2)
        energy = np.r_[0, np.square(rows).sum(axis=1).cumsum(dtype=np.float64)]
        return rows, energy

    a, aa = profile(first)
    b, bb = profile(second)
    shifts = np.arange(1 - height, height)
    dots = sum(np.correlate(x, y, mode="full") for x, y in zip(a.T, b.T))
    start_a = np.maximum(0, shifts)
    start_b = start_a - shifts
    energy_a = aa[height - start_b] - aa[start_a]
    energy_b = bb[height - start_a] - bb[start_b]
    score = 2 * dots / np.maximum(1, energy_a + energy_b)
    score[(height - abs(shifts) < 235) | (np.minimum(energy_a, energy_b) < 2e5)] = 0
    best = score.argmax()
    # Reject weak matches and repeated runs with another plausible alignment.
    alternative = score[abs(shifts - shifts[best]) > 3].max()
    shift = int(shifts[best])
    unique = score[best] - alternative > 0.012
    if unique and score[best] >= 0.98:
        return shift
    if stationary is None:
        return None

    # A moving sticker can spoil an otherwise unique match. Verify the same
    # displacement using only rows that were stable between stationary frames.
    if unique and score[best] >= 0.70 and shift == 0 and _motion_mask(first, second) is not None:
        # At the top, one sticker can pause while another keeps moving.
        # Require identical textured rows across three captures and both
        # ends of the viewport. A transient overscroll cannot satisfy this.
        stripe = first[:, 165:965:3]
        stable = np.ptp(stripe[:, :, 0], axis=1) > 20
        for other in (second, stationary):
            stable &= np.all(stripe == other[:, 165:965:3], axis=(1, 2))
        if stable[:height//3].sum() >= 40 and stable[-(height//3):].sum() >= 40:
            return 0
    moving = _motion_mask(first, stationary)
    if moving is None:
        return None
    stable_rows = ~moving[:, 165:965].any(axis=1)
    if not unique or score[best] < .70:
        # An animated sticker can dominate the score. Re-rank *all* possible
        # joins with the same stationary rows on both sides. Do not infer the
        # top of the chat or a corrective swipe from a masked match.
        if score[best] >= .98 or stable_rows.all():
            return None
        masked = a * stable_rows[:, None]
        dots = sum(np.correlate(x, y, mode="full") for x, y in zip(masked.T, b.T))
        energy = np.r_[0, np.square(masked).sum(axis=1).cumsum(dtype=np.float64)]
        energy_a = energy[height - start_b] - energy[start_a]
        energy_b = np.correlate(stable_rows.astype(np.float64), np.diff(bb), mode="full")
        score = 2 * dots / np.maximum(1, energy_a + energy_b)
        score[(height - abs(shifts) < 235) | (np.minimum(energy_a, energy_b) < 2e5)] = 0
        best = score.argmax()
        shift = int(shifts[best])
        alternative = score[abs(shifts - shift) > 3].max()
        if not 40 <= shift <= height * .64 or score[best] - alternative <= .024:
            return None
    i, j = max(0, shift), max(0, -shift)
    length = height - abs(shift)
    stable = stable_rows[i:i+length]
    if stable.sum() < max(160, length * .45):
        return None
    left, right = a[i:i+length][stable], b[j:j+length][stable]
    if np.count_nonzero(np.ptp(left, axis=1) > 20) < 60:
        return None
    energy = np.square(left).sum() + np.square(right).sum()
    if energy >= 4e5 and 2 * (left * right).sum() >= .98 * energy:
        return shift
    return None


def _motion_mask(first, second):
    """Locate local animation in two captures taken without a swipe."""
    tile = 24
    # Measure only meaningful changes and cover the edges of moving stickers.
    changed = np.max(np.abs(first.astype(np.int16) - second), axis=2) > 8
    height, width = changed.shape
    padded = np.pad(changed, ((0, -height % tile), (0, -width % tile)))
    cells = padded.reshape(padded.shape[0] // tile, tile, -1, tile).sum(axis=(1, 3)) > 6
    if not cells.any():
        return None
    h, w = cells.shape
    around = np.pad(cells, 1)
    expanded = np.logical_or.reduce([
        around[y:y+h, x:x+w] for y in range(3) for x in range(3)
    ])
    if expanded.mean() > 0.30:
        # The whole list may still be moving. Don't hide a change of page.
        return None
    return expanded.repeat(tile, axis=0).repeat(tile, axis=1)[:height, :width]


def offset(older, newer, *, stationary=None):
    """Positive displacement toward history, negative past the last anchor.

    A stationary sample is an extra frame at the *older* position. It can
    identify animation, but must never replace evidence of a unique overlap.
    """
    first, second = pixels(older), pixels(newer)
    if older.info.get("rescaled") or newer.info.get("rescaled"):
        # The blanked-out composer and navigation bar stay in place on
        # short displays. Only correlate rows that actually scroll.
        height = min(frame.info.get("composer_top", CHAT_BOTTOM)
                     for frame in (older, newer)) - CHAT_TOP
        sample = pixels(stationary)[:height] if stationary is not None else None
        return _rescaled_offset(first[:height], second[:height], sample)
    moving = None
    if stationary is not None:
        moving = _motion_mask(first, pixels(stationary))
        if moving is None:
            return None
    left, right = signatures(first), signatures(second)
    votes = Counter(
        i - j
        for key, coords in left.items()
        if key in right and len(coords) < 10 and len(right[key]) < 10
        for i in coords
        for j in right[key]
    )
    # The same columns are compared up to 18 times. Pack them once, retaining
    # the original full frames for the stationary fallback below.
    left_band = np.ascontiguousarray(first[:, 25:1110:3])
    right_band = np.ascontiguousarray(second[:, 25:1110:3])
    candidates = []
    for shift, votes_for_shift in votes.most_common(18):
        if abs(shift) > HEIGHT - 235 or votes_for_shift < 12:
            continue
        a = left_band[max(0, shift) : HEIGHT + min(0, shift)]
        b = right_band[max(0, -shift) : HEIGHT - max(0, shift)]
        if moving is not None:
            # Keep the avatar and text outside the animation as anchors.
            # Static row signatures alone must support the proposed shift.
            overlap = moving[max(0, shift) : HEIGHT + min(0, shift), 25:1110:3]
            if votes_for_shift < 60 or overlap.mean() > 0.40:
                continue
            stable_rows = ~overlap.any(axis=1)
            if stable_rows.sum() < 160:
                continue
            matching = stable_rows & (np.ptp(a[:, 47:320, 0], axis=1) > 20)
            matching &= np.all(a[:, 47:320] == b[:, 47:320], axis=(1, 2))
            if matching.sum() < 60:
                continue
            a, b = a[~overlap], b[~overlap]
        difference = np.count_nonzero(a != b)
        error = difference / a.size
        if error >= 0.11 or (error >= 0.009 and votes_for_shift < 30):
            continue
        ink_error = 0.0
        if difference:
            ink = np.count_nonzero((a != 237) | (b != 237))
            ink_error = difference / max(1, ink)
        if error < 0.009 or ink_error < 0.26:
            candidates.append((ink_error, -votes_for_shift, shift))
    if moving is not None:
        return candidates[0][2] if len(candidates) == 1 else None
    if not candidates:
        if np.mean(first[::2, ::3] == second[::2, ::3]) > 0.999:
            return 0
        return None
    candidates.sort()
    if len(candidates) > 1 and candidates[0][0] < 0.002 and candidates[1][0] < 0.002:
        # A repeated run can align in multiple ways. Do not silently discard messages.
        return None
    return candidates[0][2]


def same_page(a, b):
    return np.mean(pixels(a)[::3, ::4] == pixels(b)[::3, ::4]) > 0.998


def _swipe(phone, stop, amount, duration):
    if stop.is_set():
        raise InterruptedError("已停止")
    phone.swipe(amount, duration)


def _after_wait(phone, stop, delay):
    if stop.wait(delay):
        raise InterruptedError("已停止")
    return phone.frame()


def slide(phone, stop, amount, duration=640, delay=0.55):
    _swipe(phone, stop, amount, duration)
    return _after_wait(phone, stop, delay)


def latest(phone, start, stop, tell):
    tell("正在定位最新消息")
    current = start
    while not stop.is_set():
        after = slide(phone, stop, -1050, 505, 0.69)
        if same_page(after, current):
            return after
        shift = offset(after, current)
        if shift == 0:
            return after
        if shift is None and np.mean(pixels(after)[::4, ::4] == pixels(current)[::4, ::4]) > 0.8:
            settled = phone.frame()
            if offset(settled, current, stationary=after) == 0:
                return settled
            after = settled
        current = after
    raise InterruptedError("已停止")


def add_page(image, shift, folder, pages):
    if shutil.disk_usage(folder).free < 256 * 1024**2:
        raise RuntimeError("保存磁盘可用空间不足，请更换目录。")
    # Keep only the conversation area in the intermediate file.
    picture = Image.new("RGB", image.size, "#ededed")
    picture.paste(image.crop((0, CHAT_TOP, CHAT_WIDTH, CHAT_BOTTOM)), (0, CHAT_TOP))
    file = folder / f"{len(pages):06}.png"
    picture.save(file, compress_level=2)
    pages.append((file, shift))
    with (folder / "pages.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps([file.name, shift]) + "\n")


def _fast_gesture(picture, screen_size):
    """Allow for inertia, leaving extra overlap near tall photos and stickers."""
    from chat_photos import photo_swipe_limit

    if not isinstance(screen_size, tuple):
        return HISTORY_STEP, HISTORY_DURATION_MS
    height = picture.info.get("composer_top", CHAT_BOTTOM) - CHAT_TOP
    chat = pixels(picture)[:height]
    limit = photo_swipe_limit(chat, screen_size) if len(chat) else round(height * .45)
    return limit, HISTORY_FAST_DURATION_MS


def _advance(phone, stop, current, step, fast, tell):
    amount, duration = _fast_gesture(current, getattr(phone, "screen_size", None))
    if not fast:
        # The very first page may already cut through a portrait photo.
        step = min(step, amount)
        picture = slide(phone, stop, step, HISTORY_DURATION_MS, HISTORY_SETTLE_SECONDS)
        shift = offset(picture, current)
        regular = shift is not None and step // 2 <= shift <= step * 1.4
        return picture, shift, step == HISTORY_STEP and regular

    _swipe(phone, stop, amount, duration)
    settled_at = time.monotonic() + HISTORY_SETTLE_SECONDS
    picture = _after_wait(phone, stop, HISTORY_FAST_SECONDS)
    shift = offset(picture, current)
    height = picture.info.get("composer_top", CHAT_BOTTOM) - CHAT_TOP
    if shift is not None and amount // 2 <= shift <= min(amount * 1.4, height * .64):
        return picture, shift, True
    # Count the time spent transferring the early screenshot towards settling.
    # Recheck in place before counting a stall, recording a page or tapping a photo.
    remaining = max(0, settled_at - time.monotonic())
    picture, shift = _realign(phone, stop, current, picture, tell, delays=(remaining,))
    return picture, shift, False


def _realign(phone, stop, current, sample, tell, *, delays=(0.48, 0.32)):
    """Retry in place before making a smaller corrective swipe."""
    for delay in delays:
        picture = _after_wait(phone, stop, delay)
        shift = offset(picture, current)
        if shift is not None:
            return picture, shift
        shift = offset(picture, current, stationary=sample)
        if shift is not None:
            tell("已根据静止区域对齐，保留原始画面")
            return picture, shift
        sample = picture
    return sample, None


def collect(phone, name, limit, folder, pages, stop, tell, *, day_filter=None, photos=None):
    def record(image, shift):
        add_page(image, shift, folder, pages)
        tell(f"已采集 {len(pages)} 屏")
        ended = day_filter and day_filter.observe(
            image, shift, pages=pages, screen_size=getattr(phone, "screen_size", None)
        )
        if photos is not None:
            # A later swipe can reveal the time for a photo that is already
            # offscreen. Stage it now, and filter by the final day boundary.
            visible = day_filter.crop(image, day_filter.distance) if ended else image
            overlap = day_filter.overlap if ended else None
            photos.visit(visible, shift, linked=overlap.linked_photos if overlap else ())
        if ended:
            if day_filter.overlap:
                tell("已核对上次导出末尾，停止向前翻页")
                return "已与上次导出衔接。"
            return "已翻到更早日期。"

    tell("正在核对群名")
    start = phone.open_group(name)
    current = latest(phone, start, stop, tell)
    if reason := record(current, 0):
        return reason

    still_count = 0
    step = HISTORY_STEP
    fast = False
    while limit == 0 or len(pages) < limit:
        picture, shift, fast = _advance(phone, stop, current, step, fast, tell)
        if shift and abs(shift) < 40 and picture.info.get("rescaled"):
            # Near the limit a spring-back may briefly look like a new page.
            picture = phone.frame()
            shift = offset(picture, current)
        if shift is None or shift < 0:
            tell(f"第 {len(pages)} 屏后正在重新对齐")
            picture, shift = _realign(phone, stop, current, picture, tell)
            # A late-loading image or a fling may push the anchor offscreen.
            for delta in (-350, -325, -250):
                if shift is not None:
                    break
                picture = slide(phone, stop, delta, 560, delay=HISTORY_SETTLE_SECONDS)
                shift = offset(picture, current)
                if shift is None:
                    picture, shift = _realign(phone, stop, current, picture, tell)
            if shift is not None and shift < 0:
                picture = slide(
                    phone, stop, min(HISTORY_STEP, -shift + 150),
                    duration=HISTORY_DURATION_MS, delay=HISTORY_SETTLE_SECONDS,
                )
                shift = offset(picture, current)
            if shift is None or shift < 0:
                raise AlignmentError("相邻画面无法可靠对齐，已保留连续部分。请保持画面稳定后重试。")
            step = 415
        if shift == 0:
            still_count += 1
            if still_count >= 3:
                return "连续三次向前翻页后画面保持原位，已保存本次可见记录。"
            continue
        still_count = 0
        current = picture
        if reason := record(picture, shift):
            return reason
        step = min(HISTORY_STEP, step + 35)
    return f"已按设定采集最近 {len(pages)} 屏。"
