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
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        api_key.save_key("test-two")
        assert api_key.configured_key() == "test-two"
        path.chmod(0o644)
        try:
            api_key.configured_key()
        except RuntimeError:
            pass
        else:
            raise AssertionError("world-readable credential accepted")
        api_key.clear_key()
        assert not api_key.has_saved_key() and api_key.configured_key() == "environment-only"
        path.symlink_to(Path(tmp) / "other")
        try:
            api_key.configured_key()
        except RuntimeError:
            pass
        else:
            raise AssertionError("symbolic link accepted")
        api_key.clear_key()
        assert not list(path.parent.iterdir())
        print("Private local file permissions, update, deletion and environment fallback OK")
