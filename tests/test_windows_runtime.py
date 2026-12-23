"""Portable Windows package checks. No system installation or real phone required."""

import hashlib
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import numpy as np

from phone import IME_PACKAGE, Phone
from portable_ocr import regions
from prepare_windows import extract_adb
from windows_runtime import cache_adb, helper_apk


class RuntimeTests(unittest.TestCase):
    def test_bad_download_is_rejected_before_unpacking(self):
        with self.assertRaisesRegex(ValueError, "checksum"):
            extract_adb(b"not the pinned archive")

    def test_cached_adb_reused_and_repaired(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp)
            cache = source / "user" / "tools"
            files = {}
            for name in ("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "NOTICE.txt"):
                data = name.encode()
                files[name] = hashlib.sha256(data).hexdigest()
                (source / name).write_bytes(data)
            with patch("windows_runtime.ADB_FILES", files):
                exe = Path(cache_adb(source, cache))
                stamp = exe.stat().st_mtime_ns
                dll = cache / "AdbWinApi.dll"
                dll.write_bytes(b"broken")
                self.assertEqual(cache_adb(source, cache), str(exe))
                self.assertEqual(stamp, exe.stat().st_mtime_ns)
                self.assertEqual(dll.read_bytes(), b"AdbWinApi.dll")
                dll.unlink()
                (source / dll.name).write_bytes(b"broken")
                with self.assertRaisesRegex(RuntimeError, "校验"):
                    cache_adb(source, cache)

    def test_helper_corruption(self):
        with TemporaryDirectory() as tmp, patch("windows_runtime.ROOT", Path(tmp)):
            (Path(tmp) / "InputHelper.apk").write_bytes(b"wrong")
            (Path(tmp) / "InputHelper.sha256").write_text("0" * 64)
            with self.assertRaisesRegex(RuntimeError, "损坏"):
                helper_apk()

    def test_detector_merges_only_connected_components(self):
        mask = np.array([[1, 0, 1, 0, 0, 1], [0, 1, 0, 0, 0, 1],
                         [0, 0, 0, 0, 0, 0], [1, 1, 0, 0, 0, 0]], bool)
        self.assertEqual(regions(mask), [[0, 0, 3, 2], [5, 0, 6, 2], [0, 3, 2, 4]])


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.phone = Phone("dummy", Mock(), threading.Event())
        self.phone._run = Mock()
        self.phone._shell = Mock()
        self.phone._has_export_ime = Mock(return_value=False)

    def test_missing_device_never_installs(self):
        with self.assertRaisesRegex(RuntimeError, "连接"):
            self.phone.install_input_helper()
        self.phone._run.assert_not_called()

    def test_existing_install_is_preserved(self):
        self.phone.serial = "usb-test"
        self.phone._has_export_ime.return_value = True
        self.assertIn("无需重复", self.phone.install_input_helper())
        self.phone._has_export_ime.return_value = False
        self.phone._shell.return_value = "package:" + IME_PACKAGE
        with self.assertRaisesRegex(RuntimeError, "未覆盖"):
            self.phone.install_input_helper()
        self.phone._run.assert_not_called()

    def test_old_device_skipped(self):
        self.phone.serial = "usb-test"
        self.phone._shell.side_effect = ["", "25"]
        with self.assertRaisesRegex(RuntimeError, "Android 8"):
            self.phone.install_input_helper()
        self.phone._run.assert_not_called()

    @patch("windows_runtime.helper_apk", return_value=Path("InputHelper.apk"))
    def test_install_bound_to_device_and_rechecked(self, _):
        self.phone.serial = "usb-test"
        self.phone._shell.side_effect = ["", "26"]
        self.phone._has_export_ime.side_effect = [False, True]
        self.assertIn("安装成功", self.phone.install_input_helper())
        self.phone._run.assert_called_once_with(
            "-s", "usb-test", "install", "InputHelper.apk", timeout=120
        )

    @patch("windows_runtime.helper_apk", return_value=Path("InputHelper.apk"))
    def test_no_success_if_device_did_not_install(self, _):
        self.phone.serial = "usb-test"
        self.phone._shell.side_effect = ["", "33"]
        with self.assertRaisesRegex(RuntimeError, "尚未检测"):
            self.phone.install_input_helper()
