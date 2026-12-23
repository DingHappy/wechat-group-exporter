"""Windows-only package resources. No downloads or PATH changes at runtime."""

import hashlib
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
ADB_VERSION = "37.0.0"
ADB_FILES = {
    "adb.exe": "957e46b8615f7af5b7292a2ddabe98d2e61940c3fb2b0545756507f080613e71",
    "AdbWinApi.dll": "120bef587119c6cb926b86b9be90fdfbce38937588eae28cd91a94ce63c7b965",
    "AdbWinUsbApi.dll": "6ca69a2ca0e31309c087d288f058977d421ad03500e4c3e1dbd981241a069c60",
    "NOTICE.txt": "628f43e9c88e2bf5aee9fc4c1cb672bf3931ba12dd5ef75c8170678395f3ca23",
}


def verified(data, expected):
    return hashlib.sha256(data).hexdigest() == expected


def bundled_adb():
    """The adb server may outlive PyInstaller's temporary extraction directory."""
    source = ROOT / "platform-tools"
    if not getattr(sys, "frozen", False) and not source.is_dir():
        return None
    local = os.getenv("LOCALAPPDATA")
    if not local or not Path(local).is_absolute():
        raise RuntimeError("无法定位本机应用数据目录，请检查 LOCALAPPDATA。")
    return cache_adb(source, Path(local) / "WeChatGroupExporter" / "platform-tools" / ADB_VERSION)


def cache_adb(source, target):
    try:
        target.mkdir(parents=True, exist_ok=True)
        for name, digest in ADB_FILES.items():
            dest = target / name
            if dest.is_file() and verified(dest.read_bytes(), digest):
                continue
            data = (source / name).read_bytes()
            if not verified(data, digest):
                raise RuntimeError("内置 ADB 文件校验失败，请重新获取完整的助手程序。")
            with TemporaryDirectory(dir=target) as temp:
                staged = Path(temp) / name
                staged.write_bytes(data)
                staged.replace(dest)
    except OSError as exc:
        raise RuntimeError("无法准备内置 ADB，请检查本机应用目录的写入权限和文件占用。") from exc
    return str(target / "adb.exe")


def helper_apk():
    path = ROOT / "InputHelper.apk"
    try:
        expected = (ROOT / "InputHelper.sha256").read_text(encoding="ascii").strip()
        if verified(path.read_bytes(), expected):
            return path
    except OSError:
        pass
    raise RuntimeError("内置输入助手文件缺失或损坏，请重新获取完整的助手程序。")
