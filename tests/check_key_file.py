"""Use a disposable directory to test key persistence, permissions and deletion."""

import os
import stat
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import api_key

if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, patch.dict(
        os.environ, {"WASU_API_KEY": "environment-only"}
    ), patch.object(api_key, "KEY_FILE", Path(tmp) / "credentials" / "test.key"):
        path = api_key.KEY_FILE
        assert not api_key.has_saved_key()
        api_key.save_key("test-one")
        assert api_key.has_saved_key() and api_key.configured_key() == "test-one"
        if sys.platform == "win32":
            import win32security as sec
            import ntsecuritycon

            assert path.read_bytes() == b"test-one"
            api_key._check_windows(path)
            api_key._check_windows(path.parent)
        else:
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        api_key.save_key("test-two")
        assert api_key.configured_key() == "test-two"
        if sys.platform == "win32":
            acl = sec.ACL()
            acl.AddAccessAllowedAce(sec.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS, api_key._user_sid())
            acl.AddAccessAllowedAce(sec.ACL_REVISION, ntsecuritycon.FILE_GENERIC_READ,
                                    sec.ConvertStringSidToSid("S-1-1-0"))
            sec.SetNamedSecurityInfo(str(path), sec.SE_FILE_OBJECT, sec.DACL_SECURITY_INFORMATION,
                                     None, None, acl, None)
        else:
            path.chmod(0o644)
        try:
            api_key.configured_key()
        except RuntimeError:
            pass
        else:
            raise AssertionError("world-readable credential accepted")
        api_key.clear_key()
        assert not api_key.has_saved_key() and api_key.configured_key() == "environment-only"
        other = Path(tmp) / "other"
        if sys.platform == "win32":
            other.touch()
            os.link(other, path)
        else:
            path.symlink_to(other)
        try:
            api_key.configured_key()
        except RuntimeError:
            pass
        else:
            raise AssertionError("linked file accepted")
        api_key.clear_key()
        assert not list(path.parent.iterdir())
        print("Private local file permissions, update, deletion and environment fallback OK")
