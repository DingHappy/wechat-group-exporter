"""Collect overlapping pages, always keeping the last verified page as the anchor."""

import json
import shutil
import zlib
from collections import Counter, defaultdict

import numpy as np
from PIL import Image

CHAT_TOP = 298
CHAT_BOTTOM = 2278
CHAT_WIDTH = 1124
HEIGHT = CHAT_BOTTOM - CHAT_TOP

# An Android swipe can coast well beyond the requested distance. Leave
# roughly half the viewport as overlap even when the list keeps moving.
HISTORY_STEP = 555
HISTORY_DURATION_MS = 765
HISTORY_SETTLE_SECONDS = 1.30


def pixels(image):
    return np.asarray(image)[CHAT_TOP:CHAT_BOTTOM, :CHAT_WIDTH]


def signatures(array):
    # Exclude avatars and the scroll bar. Flat background rows cannot anchor a join.
    stripe = array[:, 165:996:3, 0].copy()
    positions = defaultdict(list)
    for y in np.flatnonzero(np.ptp(stripe, axis=1) > 20):
        positions[zlib.crc32(stripe[y])].append(int(y))
    return positions


def _rescaled_offset(first, second):
    """Match overlapping rows after resampling has changed individual pixels."""
    def profile(page):
        stripe = page[:, 165:965:2, 0].astype(np.float32) - 237
        # Horizontal pooling preserves the vertical displacement in reference pixels.
        rows = stripe.reshape(HEIGHT, 25, -1).mean(axis=2)
        energy = np.r_[0, np.square(rows).sum(axis=1).cumsum(dtype=np.float64)]
        return rows, energy

    a, aa = profile(first)
    b, bb = profile(second)
    shifts = np.arange(1 - HEIGHT, HEIGHT)
    dots = sum(np.correlate(x, y, mode="full") for x, y in zip(a.T, b.T))
    start_a = np.maximum(0, shifts)
    start_b = start_a - shifts
    energy_a = aa[HEIGHT - start_b] - aa[start_a]
    energy_b = bb[HEIGHT - start_a] - bb[start_b]
    score = 2 * dots / np.maximum(1, energy_a + energy_b)
    score[(HEIGHT - abs(shifts) < 235) | (np.minimum(energy_a, energy_b) < 2e5)] = 0
    best = score.argmax()
    # Reject weak matches and repeated runs with another plausible alignment.
    alternative = score[abs(shifts - shifts[best]) > 3].max()
    if score[best] >= 0.98 and score[best] - alternative > 0.012:
        return int(shifts[best])
    return None


def _motion_mask(first, second):
    """Locate local animation in two captures taken without a swipe."""
    tile = 24
    # Measure only meaningful changes and cover the edges of moving stickers.
    changed = np.max(np.abs(first.astype(np.int16) - second), axis=2) > 8
    padded = np.pad(changed, ((0, -HEIGHT % tile), (0, -CHAT_WIDTH % tile)))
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
    return expanded.repeat(tile, axis=0).repeat(tile, axis=1)[:HEIGHT, :CHAT_WIDTH]


def offset(older, newer, *, stationary=None):
    """Positive displacement toward history, negative past the last anchor.

    A stationary sample is an extra frame at the *older* position. It can
    identify animation, but must never replace evidence of a unique overlap.
    """
    first, second = pixels(older), pixels(newer)
    if older.info.get("rescaled") or newer.info.get("rescaled"):
        return _rescaled_offset(first, second)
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
    candidates = []
    for shift, votes_for_shift in votes.most_common(18):
        if abs(shift) > HEIGHT - 235 or votes_for_shift < 12:
            continue
        a = first[max(0, shift) : HEIGHT + min(0, shift), 25:1110:3]
        b = second[max(0, -shift) : HEIGHT - max(0, shift), 25:1110:3]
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
        ink = np.count_nonzero((a != 237) | (b != 237))
        ink_error = difference / max(1, ink)
        if error < 0.009 or (error < 0.11 and ink_error < 0.26 and votes_for_shift >= 30):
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


def slide(phone, stop, amount, duration=640, delay=0.55):
    if stop.is_set():
        raise InterruptedError("已停止")
    phone.swipe(amount, duration)
    if stop.wait(delay):
        raise InterruptedError("已停止")
    return phone.frame()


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


def _realign(phone, stop, current, sample, tell):
    """Retry in place before making a smaller corrective swipe."""
    for delay in (0.48, 0.32):
        if stop.wait(delay):
            raise InterruptedError("已停止")
        picture = phone.frame()
        shift = offset(picture, current)
        if shift is not None:
            return picture, shift
        shift = offset(picture, current, stationary=sample)
        if shift is not None:
            tell("已根据静止区域对齐，保留原始画面")
            return picture, shift
        sample = picture
    return sample, None


def collect(phone, name, limit, folder, pages, stop, tell, *, day_filter=None):
    tell("正在核对群名")
    start = phone.open_group(name)
    current = latest(phone, start, stop, tell)
    add_page(current, 0, folder, pages)
    tell("已采集 1 屏")
    if day_filter and day_filter.observe(current, 0):
        return "已翻到更早日期。"

    still_count = 0
    step = HISTORY_STEP
    while limit == 0 or len(pages) < limit:
        picture = slide(
            phone, stop, step, duration=HISTORY_DURATION_MS,
            delay=HISTORY_SETTLE_SECONDS,
        )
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
                raise RuntimeError("相邻画面无法可靠对齐，已保留连续部分。请保持画面稳定后重试。")
            step = 415
        if shift == 0:
            still_count += 1
            if still_count >= 3:
                return "连续三次向前翻页后画面保持原位，已保存本次可见记录。"
            continue
        still_count = 0
        add_page(picture, shift, folder, pages)
        current = picture
        tell(f"已采集 {len(pages)} 屏")
        if day_filter and day_filter.observe(picture, shift):
            return "已翻到更早日期。"
        step = min(HISTORY_STEP, step + 35)
    return f"已按设定采集最近 {len(pages)} 屏。"
