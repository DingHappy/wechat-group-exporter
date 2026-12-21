"""Store the WASU key outside the project in a private, user-owned plaintext file."""

import os
import re
import stat
import sys
import tempfile
from pathlib import Path

KEY_FILE = (Path.home() / "Library" / "Application Support" / "WeChatGroupExport"
            / "credentials" / "wasu.key")


def validate_key(key: str) -> str:
    key = key.strip()
    if not re.fullmatch(r"[!-~]{1,512}", key):
        raise ValueError("请输入有效的华数 API Key，不要包含空格或换行。")
    return key


def environment_key() -> str:
    return os.environ.get("WASU_API_KEY", "").strip()


def _directory(create=False) -> bool:
    if sys.platform != "darwin":
        if create:
            raise RuntimeError("仅 macOS 支持保存本地密钥。")
        return False
    folder = KEY_FILE.parent
    if create:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        info = folder.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError("华数密钥目录应归当前用户所有，权限应为 700。")
    return True


def _check_file(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_nlink != 1):
        raise RuntimeError("华数密钥文件应归当前用户所有，权限应为 600。")


def has_saved_key() -> bool:
    if not _directory():
        return False
    try:
        _check_file(KEY_FILE.lstat())
    except FileNotFoundError:
        return False
    return True


def configured_key() -> str:
    if not has_saved_key():
        return environment_key()
    fd = os.open(KEY_FILE, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as file:
        _check_file(os.fstat(fd))
        raw = file.read(514)
    try:
        return validate_key(raw.decode("ascii"))
    except ValueError:
        raise RuntimeError("本地华数密钥格式异常，请重新配置。") from None


def save_key(key: str) -> None:
    key = validate_key(key)
    _directory(create=True)
    with tempfile.NamedTemporaryFile(dir=KEY_FILE.parent, delete=False) as tmp:
        staged = Path(tmp.name)
        try:
            os.fchmod(tmp.fileno(), 0o600)
            tmp.write(key.encode("ascii"))
            tmp.flush()
            os.fsync(tmp.fileno())
            staged.replace(KEY_FILE)
        finally:
            staged.unlink(missing_ok=True)


def clear_key() -> None:
    if _directory():
        KEY_FILE.unlink(missing_ok=True)
