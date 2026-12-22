"""Export one visible group screen without taps, swipes, IME changes or chat logs."""

import argparse
import sys
import threading
from pathlib import Path

from api_key import configured_key
from batch import Job, adb_location, explain, run_job
from local_ocr import LocalOCR
from phone import Phone


def main() -> int:
    parser = argparse.ArgumentParser(description="导出安卓手机微信当前群聊的一屏，不操作手机。")
    parser.add_argument("--output", type=Path, default=Path.home() / "WeChatGroupExports")
    parser.add_argument("--deepseek", action="store_true", help="上传当前一屏聊天区至 token.wasu.cn 的 DeepSeek（付费）")
    args = parser.parse_args()
    stop = threading.Event()

    def progress(event, _group, detail):
        if event in ("snapshot", "upload"):
            print(detail)
        elif event == "folder":
            print("保存目录", detail)

    try:
        key = configured_key() if args.deepseek else ""
        if args.deepseek and not key:
            raise ValueError("请在应用中配置华数 API Key 或设置 WASU_API_KEY。")
        with LocalOCR() as reader:
            phone = Phone(adb_location(), reader.lines, stop)
            job = Job((), args.output, 1, current_only=True, deepseek=args.deepseek)
            report = run_job(job, phone, stop, progress, approve_image=lambda _: key)
            return 0 if report and report["texts"] else 2
    except Exception as exc:
        print(explain(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
