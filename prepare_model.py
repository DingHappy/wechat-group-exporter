"""Fetch only the pinned, verified Chinese OCR recognition model for local use."""

import hashlib
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

BASE = Path(__file__).resolve().parent
MODEL = BASE / "rec.onnx"
WHEEL = "rapidocr_onnxruntime-1.4.4-py3-none-any.whl"
WHEEL_SHA256 = "971d7d5f223a7a808662229df1ef69893809d8457d834e6373d3854bc1782cbf"
MODEL_SHA256 = "48fc40f24f6d2a207a2b1091d3437eb3cc3eb6b676dc3ef9c37384005483683b"
MEMBER = "rapidocr_onnxruntime/models/ch_PP-OCRv4_rec_infer.onnx"


def prepare():
    if MODEL.is_file():
        if hashlib.sha256(MODEL.read_bytes()).hexdigest() == MODEL_SHA256:
            print("本地中文识别模型已就绪。")
            return
        raise RuntimeError("已有 rec.onnx 与预期版本不一致，请先移走原文件。")
    with TemporaryDirectory(dir=BASE) as temp:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "download",
                "--disable-pip-version-check",
                "--no-deps",
                "--only-binary=:all:",
                "--dest",
                temp,
                "rapidocr-onnxruntime==1.4.4",
            ],
            check=True,
        )
        wheel = Path(temp) / WHEEL
        if hashlib.sha256(wheel.read_bytes()).hexdigest() != WHEEL_SHA256:
            raise RuntimeError("RapidOCR 安装包的 SHA-256 校验失败。")
        with ZipFile(wheel) as archive:
            data = archive.read(MEMBER)
        if hashlib.sha256(data).hexdigest() != MODEL_SHA256:
            raise RuntimeError("识别模型的 SHA-256 校验失败。")
        staged = Path(temp) / MODEL.name
        staged.write_bytes(data)
        staged.replace(MODEL)
    print("已准备好本地中文识别模型。")


if __name__ == "__main__":
    prepare()
