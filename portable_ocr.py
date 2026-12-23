"""Offline, axis-aligned WeChat UI text detection and recognition for Windows."""

from pathlib import Path

import numpy as np
from PIL import Image

from report import Recognizer

DETECTOR = Path(__file__).resolve().with_name("det.onnx")


def regions(mask):
    """Bound 8-connected text components by joining touching runs of adjacent rows."""
    starts = np.diff(np.pad(mask.view(np.int8), ((0, 0), (1, 1))), axis=1)
    ys, lefts = np.where(starts == 1)
    rights = np.where(starts == -1)[1]
    boxes = []
    parents = []

    def root(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    previous, current = [], []
    last = -2
    for y, x, end in zip(ys.tolist(), lefts.tolist(), rights.tolist()):
        if y != last:
            previous, current = current if y == last + 1 else [], []
            last, pos = y, 0
        while pos < len(previous) and previous[pos][1] < x:
            pos += 1
        component = None
        for i in range(pos, len(previous)):
            left, _, index = previous[i]
            if left > end:
                break
            index = root(index)
            if component is None:
                component = index
            elif index != component:
                parents[index] = component
                other, box = boxes[index], boxes[component]
                box[0] = min(box[0], other[0])
                box[1] = min(box[1], other[1])
                box[2] = max(box[2], other[2])
        if component is None:
            component = len(boxes)
            boxes.append([x, y, end, y + 1])
            parents.append(component)
        box = boxes[component]
        box[0] = min(box[0], x)
        box[2] = max(box[2], end)
        box[3] = y + 1
        current.append((x, end, component))
    return [box for i, box in enumerate(boxes) if parents[i] == i]


class PortableOCR:
    """Reuse the packaged PP-OCRv4 recognizer. No system languages or shell required."""

    def __init__(self, model=DETECTOR):
        self.model = model
        self.detector = self.reader = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.detector = self.reader = None

    def start(self):
        import onnxruntime as ort

        self.reader = Recognizer()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 3
        options.inter_op_num_threads = 1
        self.detector = ort.InferenceSession(
            str(self.model), options, providers=["CPUExecutionProvider"]
        )

    def lines(self, img):
        if self.detector is None:
            self.start()
        rgb = img.convert("RGB")
        scale = min(1, 1280 / max(rgb.size))
        size = tuple(max(1, round(d * scale / 32)) * 32 for d in rgb.size)
        pixels = np.asarray(rgb.resize(size, Image.Resampling.BILINEAR), dtype=np.float32)
        data = pixels[:, :, ::-1] / 255.0
        data -= (0.485, 0.456, 0.406)
        data /= (0.229, 0.224, 0.225)
        key = self.detector.get_inputs()[0].name
        scores = self.detector.run(None, {key: data.transpose(2, 0, 1)[None]})[0][0, 0]
        h, w = scores.shape
        sx, sy = rgb.width / w, rgb.height / h
        rows = []
        for x, y, right, bottom in regions(scores > 0.3):
            width, height = right - x, bottom - y
            if min(width, height) < 3 or scores[y:bottom, x:right].mean() < 0.5:
                continue
            pad = 0.75 * width * height / (width + height)
            box = (max(0, round((x - pad) * sx)), max(0, round((y - pad) * sy)),
                   min(rgb.width, round((right + pad) * sx)),
                   min(rgb.height, round((bottom + pad) * sy)))
            text, score = self.reader.line(np.asarray(rgb.crop(box)))
            if text and score >= 0.65:
                rows.append((text, *box))
        return sorted(rows, key=lambda row: (row[2], row[1]))
