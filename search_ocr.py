"""Region-specific offline OCR for WeChat search on Windows."""

from __future__ import annotations

import re
import unicodedata

import numpy as np
from PIL import Image

from report import Recognizer, _runs


class SearchOCR:
    """Reuse the bundled line model, without a Windows language pack dependency here."""

    def __init__(self):
        self._model = None

    def _read(self, pixels, *, gray=False):
        if self._model is None:
            self._model = Recognizer()
        text, confidence = self._model.scan(pixels, gray=gray)
        return text if confidence >= 0.85 else ""

    def field(self, screen: Image.Image) -> tuple[str, bool]:
        """Return the text and whether the image is consistent with a gray hint."""
        # Standard fields have a magnifier. Expanded ones start farther left.
        pixels = np.array(screen.crop((135, 125, 1000, 334)))
        r, g, b = pixels.astype(np.int16).transpose(2, 0, 1)
        # A blinking green caret must not turn a hint into a query, or vice versa.
        caret = (g > r + 35) & (g > b + 15)
        if 0 < caret.any(axis=0).sum() <= 10:
            pixels[caret] = 241
        dark = pixels.max(axis=2) < 135
        if dark.any():
            return self._read(pixels), False
        # Exclude the magnifier, keeping all of the placeholder. Do not infer
        # emptiness from a blank image or from a recognized Search button.
        return self._read(pixels[:, 82:], gray=True), True

    def rows(self, results: Image.Image, native):
        """Read section labels and green matches separately from the avatar gutter."""
        pixels = np.asarray(results)
        r, g, b = pixels.astype(np.int16).transpose(2, 0, 1)
        green = (g > r + 20) & (g > b + 10) & (g > 80) & (g < 222)
        rows = list(native)
        # Only recover a heading on a left-aligned line with a blank right
        # side. Keep unknown headings as boundaries, including network results.
        for y, end in _runs((r[:, 30:128] < 188).sum(axis=1) > 2, 9):
            if not 24 <= end - y <= 74 or (r[y:end, 430:960] < 210).any():
                continue
            if any(x < 200 and top < end and bottom > y for _, x, top, _, bottom in rows):
                continue
            label = self._read(pixels[max(0, y-6):end+6, 20:428], gray=True)
            rows.append((label or "?", 40, y, 410, end))

        for y, end in _runs(green[:, 177:1010].sum(axis=1) > 3, 12):
            if not 24 <= end - y <= 90:
                continue
            # A network suggestion starts much farther left. Require a gutter
            # and the first highlighted glyph next to a group avatar.
            left = 177 + int(np.flatnonzero(green[y:end, 177:].any(axis=0))[0])
            if not 188 <= left <= 350 or (r[y:end, 170:182] < 195).any():
                continue
            top = max(0, y - 16)
            strip = pixels[top:end+16, 178:1080]
            text = self._read(strip, gray=True)
            if not text:
                continue
            # Windows can join an avatar, name and member count into one
            # left-aligned line. Replace only that band, never another row.
            rows = [row for row in rows if not y <= (row[2] + row[4]) // 2 <= end]
            rows.append((text, left, y, 1000, end))
        return rows

    def title(self, image: Image.Image) -> str:
        # On short screens the title crop can also include the top of a
        # message. Do not concatenate that text or let it lower the score.
        pixels = np.asarray(image)
        for top, end in _runs((pixels[:, :, 1] < 154).sum(axis=1) >= 3, 6):
            if 26 <= end - top <= 95 and top < image.height // 2:
                band = pixels[top:end]
                # The inbox title and the search icon can share a baseline.
                # A center-only read may identify the inbox, never a chat.
                if ((band[:, -100:, 1] < 154).any()
                        and not (band[:, -170:-100, 1] < 154).any()
                        and not (band[:, :170, 1] < 154).any()):
                    center = self._read(band[:, 170:-170])
                    if re.fullmatch(r"微信(?:\(\d+\+?\))?", unicodedata.normalize("NFKC", center)):
                        return center
                return self._read(band)
        return ""
