"""Read the WeChat title and search results using Windows' local Chinese OCR."""

import base64
import json
import os
import queue
import subprocess
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent


class WindowsOCR:
    def __init__(self):
        self.engine = None
        self.replies = queue.Queue()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        proc, self.engine = self.engine, None
        if proc is not None:
            try:
                proc.stdin.close()
                proc.wait(timeout=2)
            except (subprocess.TimeoutExpired, OSError):
                proc.kill()
                proc.wait()
            proc.stdout.close()

    def start(self):
        executable = (
            Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        )
        script = (HERE / "ocr.ps1").read_text(encoding="utf-8-sig")
        self.engine = subprocess.Popen(
            [str(executable), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self.replies = queue.Queue()

        def listen(stream, replies):
            try:
                for line in stream:
                    replies.put(line)
            finally:
                replies.put(None)

        threading.Thread(
            target=listen, args=(self.engine.stdout, self.replies), daemon=True
        ).start()

    def lines(self, img):
        if self.engine is None:
            self.start()
        with tempfile.NamedTemporaryFile(delete=False, suffix=".png") as tmp:
            path = Path(tmp.name)
        try:
            img.save(path, compress_level=1)
            self.engine.stdin.write(base64.b64encode(str(path).encode("utf-8")) + b"\n")
            self.engine.stdin.flush()
            reply = self.replies.get(timeout=18)
            if not reply:
                raise ValueError("OCR closed")
            lines = json.loads(base64.b64decode(reply))
        except (queue.Empty, OSError, ValueError) as exc:
            self.close()
            raise RuntimeError("Windows 中文识别不可用，请检查简体中文 OCR 语言组件。") from exc
        finally:
            path.unlink(missing_ok=True)
        return [
            (
                "".join(word[0] for word in row),
                int(min(word[1] for word in row)),
                int(min(word[2] for word in row)),
                int(max(word[1] + word[3] for word in row)),
                int(max(word[2] + word[4] for word in row)),
            )
            for row in lines
            if row
        ]
