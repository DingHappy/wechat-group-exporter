"""Local, label-checked recognition of digital displays from untrusted photos."""

from __future__ import annotations

import numpy as np
from PIL import Image, ImageFilter, ImageOps

from report import Recognizer, _runs
from work_orders.vitals import reading, valid_heart_rate, valid_pressure


def _components(mask):
    """Bound connected dark strokes, joining adjacent scan lines. Ignore busy photos."""
    # Bounding work up front avoids walking millions of individual pixels.
    edges = np.diff(np.pad(mask.astype(np.int8), ((0, 0), (1, 1))), axis=1)
    if np.count_nonzero(edges) > 32000:
        return []
    previous = []
    boxes = {}
    serial = 0
    for y, row in enumerate(edges):
        current = []
        if np.count_nonzero(row) > 360:
            return []
        for left, right in np.flatnonzero(row).reshape(-1, 2).tolist():
            keys = {k for x, r, k in previous if x <= right and r >= left}
            if not keys:
                serial += 1
                key = serial
                boxes[key] = (left, y, right, y + 1)
            else:
                key = min(keys)
                x0, top, x1 = left, y, right
                for k in keys:
                    x, t, r, _ = boxes.pop(k)
                    x0, top, x1 = min(x0, x), min(top, t), max(x1, r)
                boxes[key] = (x0, top, x1, y + 1)
                if len(keys) > 1:
                    for runs in (previous, current):
                        for run in runs:
                            if run[2] in keys:
                                run[2] = key
            current.append([left, right, key])
        previous = current
    return list(boxes.values())


def _fields(gray, threshold):
    # Dilation connects the bars within a digit, leaving gaps between digits.
    mask = gray < threshold
    minimum = max(20, round(max(gray.shape) * 0.032))
    digits = sorted(
        (x, y, r, b)
        for x, y, r, b in _components(mask)
        if minimum <= b - y and 0.12 <= (r - x) / (b - y) <= 0.94
    )
    if not 4 <= len(digits) <= 42:
        return []
    groups = []
    for box in digits:
        x, y, _, b = box
        for group in groups:
            _, top, right, bottom = group[-1]
            h = bottom - top
            if (
                -0.12 * h <= x - right <= 0.68 * h
                and 0.73 * h <= b - y <= 1.36 * h
                and abs(b + y - bottom - top) < 0.52 * h
            ):
                group.append(box)
                break
        else:
            groups.append([box])
    return [
        (g[0][0], min(d[1] for d in g), g[-1][2], max(d[3] for d in g), len(g))
        for g in groups
        if len(g) in (2, 3)
    ]


_LABELS = {
    "高压": "high",
    "收缩压": "high",
    "SYS": "high",
    "低压": "low",
    "舒张压": "low",
    "DIA": "low",
    "脉搏": "pulse",
    "脉率": "pulse",
    "心率": "pulse",
    "PUL": "pulse",
}


def _label(reader, pixels, box):
    """Read only the legend next to this number. Never assign fields by value."""
    x, y, _, b, _ = box
    h = b - y
    raw = pixels[
        max(0, y - round(h * 0.17)) : y + round(h * 0.52), max(0, x - round(h * 1.33)) : x - 3
    ]
    if min(raw.shape) < 8:
        return None
    ink = raw < float(np.median(raw)) - 18
    for t, end in _runs(ink.sum(axis=1) > 1, 1):
        if end - t < 6:
            continue
        for left, r in _runs(ink[t:end].any(axis=0), 6):
            if r - left < 10:
                continue
            # A small units line (e.g. mmHg) may touch the label above it.
            bottom = t + round((r - left) * 0.48) if end - t > (r - left) * 0.65 else end
            crop = raw[t:bottom, left:r]
            norm = np.asarray(ImageOps.autocontrast(Image.fromarray(crop), cutoff=2))
            text, score = reader.line(
                np.repeat(np.pad(norm, 2, constant_values=255)[:, :, None], 3, 2)
            )
            if score >= 0.65 and text.upper() in _LABELS:
                return _LABELS[text.upper()]
    return None


def _read_frame(reader, pixels, dilated, threshold):
    fields = _fields(dilated, threshold)
    if not 2 <= len(fields) <= 3:
        return None
    # Only use similarly sized fields from a single row or column.
    heights = [b - y for _, y, _, b, _ in fields]
    if min(heights) < 0.65 * max(heights):
        return None
    if np.ptp([(b + y) / 2 for _, y, _, b, _ in fields]) > 0.6 * max(heights) and np.ptp(
        [(x + r) / 2 for x, _, r, _, _ in fields]
    ) > max(heights):
        return None
    values = {}
    for box in fields:
        x, y, r, b, count = box
        if x <= 8:
            continue
        label = _label(reader, pixels, box)
        if label is None:
            continue
        if label in values:
            return None
        patch = np.where(pixels[y:b, x:r] < threshold, 0, 255).astype("uint8")
        text, score = reader.scan(np.repeat(patch[:, :, None], 3, 2))
        if score >= 0.95 and len(text) == count and text.isascii() and text.isdigit():
            values[label] = int(text)
    high, low, pulse = (values.get(k) for k in ("high", "low", "pulse"))
    if valid_pressure(high, low):
        return high, low, pulse if valid_heart_rate(pulse) else None
    return None


def _agree(votes):
    """Never pair values from different rotations or invent an uncertain pulse."""
    if len(votes) < 2:
        return None
    pairs = {v[:2] for v in votes}
    if len(pairs) != 1:
        return None
    rates = [v[2] for v in votes if v[2] is not None]
    rate = rates[0] if len(rates) >= 2 and len(set(rates)) == 1 else None
    return reading(*votes[0][:2], heart_rate=rate)


def read_display(picture):
    """Read labeled LCD fields using the bundled model, independent of Windows.Media.Ocr."""
    gray = picture.convert("L")
    gray.thumbnail((1024, 1024))
    reader = Recognizer()
    votes = []
    for angle in (0, 3, -3, 6, -6, 9, -9, 12, -12, 15, -15):
        view = gray.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=255)
        pixels = np.asarray(view)
        dilated = np.asarray(view.filter(ImageFilter.MinFilter(3)))
        for threshold in (90, 108):
            result = _read_frame(reader, pixels, dilated, threshold)
            if result:
                votes.append(result)
                # Multiple thresholds on one image count as one vote only.
                break
    if not votes:
        return None
    return "血压计", _agree(votes)
