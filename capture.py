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


def offset(older, newer):
    """Positive displacement toward history, negative past the last anchor."""
    first, second = pixels(older), pixels(newer)
    if older.info.get("rescaled") or newer.info.get("rescaled"):
        return _rescaled_offset(first, second)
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
        difference = np.count_nonzero(a != b)
        error = difference / a.size
        ink = np.count_nonzero((a != 237) | (b != 237))
        ink_error = difference / max(1, ink)
        if error < 0.009 or (error < 0.11 and ink_error < 0.26 and votes_for_shift >= 30):
            candidates.append((ink_error, -votes_for_shift, shift))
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
        if same_page(after, current) or offset(after, current) == 0:
            return after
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


def collect(phone, name, limit, folder, pages, stop, tell):
    tell("正在核对群名")
    start = phone.open_group(name)
    current = latest(phone, start, stop, tell)
    add_page(current, 0, folder, pages)
    tell("已采集 1 屏")
    still_count = 0
    step = 755
    while limit == 0 or len(pages) < limit:
        picture = slide(
            phone, stop, step if not still_count else 585, delay=0.52 if not still_count else 1.1
        )
        shift = offset(picture, current)
        if shift is None or shift < 0:
            tell(f"第 {len(pages)} 屏后正在重新对齐")
            if stop.wait(0.85):
                raise InterruptedError("已停止")
            picture = phone.frame()
            shift = offset(picture, current)
            # A late-loading image or a fling may push the anchor offscreen.
            for delta in (-350, -325, -250):
                if shift is not None:
                    break
                picture = slide(phone, stop, delta, 560)
                shift = offset(picture, current)
            if shift is not None and shift < 0:
                picture = slide(phone, stop, min(640, -shift + 150), 650)
                shift = offset(picture, current)
            if shift is None or shift < 0:
                raise RuntimeError("相邻页面无法可靠对齐，已保留连续部分。")
            step = 545
        if shift == 0:
            still_count += 1
            if still_count >= 3:
                return "连续三次向前翻页后画面保持原位，已保存本次可见记录。"
            continue
        still_count = 0
        add_page(picture, shift, folder, pages)
        current = picture
        tell(f"已采集 {len(pages)} 屏")
        step = min(755, step + 40)
    return f"已按设定采集最近 {len(pages)} 屏。"
