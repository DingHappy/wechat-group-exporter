"""Exercise the packaged OCR model before freezing, without a device or a language pack."""

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from phone import RESULTS_BOX, SIZE, _search_results
from search_ocr import SearchOCR


def check_search_model():
    reader = SearchOCR()
    screen = Image.new("RGB", SIZE, "white")
    draw = ImageDraw.Draw(screen)
    font = ImageFont.load_default(size=54)
    name = "TEST1234"
    draw.rectangle((115, 165, 1105, 307), fill="#f0f0f0")
    draw.text((222, 175), name, font=font, fill="#171717")
    draw.rectangle((52, 530, 151, 645), fill="#282828")
    draw.text((206, 550), name + "(6)", font=font, fill="#58b16b")
    assert reader.field(screen) == (name, False)
    native = [("最常使用", 43, 150, 210, 205), ("?", 50, 317, 981, 400)]
    rows = reader.rows(screen.crop(RESULTS_BOX), native)
    matches, _ = _search_results(rows, name, full_query=True)
    assert len(matches) == 1 and 555 <= matches[0][1] + RESULTS_BOX[1] <= 615
    print("Search model OK: query and highlighted result isolated from avatar")


if __name__ == "__main__":
    check_search_model()
