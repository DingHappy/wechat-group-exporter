"""Private per-service credential files, outside the project."""

import os
import re
import stat
import sys
import tempfile
from pathlib import Path

_WINDOWS = sys.platform == "win32"
if _WINDOWS:
    import msvcrt

    import ntsecuritycon
    import win32api
    import win32con
    import win32security as security

    _base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
else:
    _base = Path.home() / "Library" / "Application Support"
KEY_FILE = _base / "WeChatGroupExport" / "credentials" / "wasu.key"


def validate_key(key: str) -> str:
    key = key.strip()
    if not re.fullmatch(r"[!-~]{1,512}", key):
        raise ValueError("请输入有效的华数 API Key，不要包含空格或换行。")
    return key


def environment_key() -> str:
    return os.environ.get("WASU_API_KEY", "").strip()


def _user_sid():
    token = security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        return security.GetTokenInformation(token, security.TokenUser)[0]
    finally:
        token.Close()


def _protect_windows(path, *, folder=False):
    """Use a protected, non-inherited ACL. Only the current SID receives access."""
    sid = _user_sid()
    acl = security.ACL()
    inherit = win32con.OBJECT_INHERIT_ACE | win32con.CONTAINER_INHERIT_ACE if folder else 0
    acl.AddAccessAllowedAceEx(security.ACL_REVISION, inherit, ntsecuritycon.FILE_ALL_ACCESS, sid)
    security.SetNamedSecurityInfo(
        str(path), security.SE_FILE_OBJECT,
        security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION
        | security.PROTECTED_DACL_SECURITY_INFORMATION,
        sid, None, acl, None,
    )


def _check_windows(path, fd=None):
    mask = security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION
    if fd is None:
        sd = security.GetNamedSecurityInfo(str(path), security.SE_FILE_OBJECT, mask)
    else:
        sd = security.GetSecurityInfo(msvcrt.get_osfhandle(fd), security.SE_FILE_OBJECT, mask)
    sid = _user_sid()
    acl = sd.GetSecurityDescriptorDacl()
    # SE_DACL_PROTECTED prevents later parent-permission changes from granting access.
    protected = sd.GetSecurityDescriptorControl()[0] & 0x1000
    if (not protected or sd.GetSecurityDescriptorOwner() != sid or acl is None
            or acl.GetAceCount() != 1):
        raise RuntimeError("密钥目录或文件权限不安全，请检查当前用户的访问权限。")
    ace, rights, owner = acl.GetAce(0)
    if (ace[0] != security.ACCESS_ALLOWED_ACE_TYPE or owner != sid
            or rights != ntsecuritycon.FILE_ALL_ACCESS):
        raise RuntimeError("密钥文件应仅允许当前用户访问。")


def _directory(create=False) -> bool:
    if sys.platform not in ("darwin", "win32"):
        if create:
            raise RuntimeError("仅 macOS 和 Windows 支持保存本地密钥。")
        return False
    folder = KEY_FILE.parent
    if _WINDOWS:
        if create:
            folder.parent.mkdir(parents=True, exist_ok=True)
        if folder.parent.exists() and _reparse(folder.parent.lstat()):
            raise RuntimeError("应用配置目录不能是链接。")
    created = False
    if create:
        try:
            folder.mkdir(parents=True, mode=0o700)
            created = True
        except FileExistsError:
            pass
    try:
        info = folder.lstat()
    except FileNotFoundError:
        if create:
            raise RuntimeError("无法创建密钥目录。") from None
        return False
    if not stat.S_ISDIR(info.st_mode) or _reparse(info):
        raise RuntimeError("密钥目录不能是链接。")
    if _WINDOWS:
        if created:
            _protect_windows(folder, folder=True)
        _check_windows(folder)
    elif info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError("密钥目录应归当前用户所有，权限应为 700。")
    return True


def _reparse(info):
    return _WINDOWS and bool(info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _check_file(path, info, fd=None):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or _reparse(info):
        raise RuntimeError("密钥文件必须是独立的普通文件。")
    if _WINDOWS:
        _check_windows(path, fd)
    elif info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError("密钥文件应归当前用户所有，权限应为 600。")


def _path(crm):
    return KEY_FILE.with_name("crm.key") if crm else KEY_FILE


def has_saved_key(*, crm=False) -> bool:
    path = _path(crm)
    if not _directory():
        return False
    try:
        _check_file(path, path.lstat())
    except FileNotFoundError:
        return False
    return True


def read_credential(*, crm=False) -> bytes:
    if not has_saved_key(crm=crm):
        return b""
    path = _path(crm)
    flags = os.O_BINARY if _WINDOWS else os.O_NOFOLLOW
    fd = os.open(path, os.O_RDONLY | flags)
    with os.fdopen(fd, "rb") as file:
        _check_file(path, os.fstat(fd), fd)
        return file.read(8256 if crm else 514)


def configured_key() -> str:
    if not has_saved_key():
        return environment_key()
    raw = read_credential()
    try:
        return validate_key(raw.decode("ascii"))
    except ValueError:
        raise RuntimeError("本地华数密钥格式异常，请重新配置。") from None


def save_key(key: str) -> None:
    write_credential(validate_key(key).encode("ascii"))


def write_credential(data: bytes, *, crm=False) -> None:
    path = _path(crm)
    _directory(create=True)
    if path.exists() or path.is_symlink():
        _check_file(path, path.lstat())
    fd, name = tempfile.mkstemp(dir=path.parent)
    staged = Path(name)
    try:
        with os.fdopen(fd, "wb") as tmp:
            if _WINDOWS:
                _protect_windows(staged)
                _check_windows(staged, fd)
            else:
                os.fchmod(fd, 0o600)
            tmp.write(data)
            tmp.flush()
            os.fsync(fd)
        # Windows requires the temporary handle to be closed before renaming.
        staged.replace(path)
        _check_file(path, path.lstat())
    finally:
        staged.unlink(missing_ok=True)


def clear_key(*, crm=False) -> None:
    if _directory():
        _path(crm).unlink(missing_ok=True)
