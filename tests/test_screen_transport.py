"""Offline tests for the fast transport of verified WeChat history frames."""

import gzip
import io
import struct
import threading
import unittest
from unittest.mock import Mock, call, patch

from PIL import Image

from phone import CHAT, GALLERY, Phone, PageChanged, _compressed_screen


PNG = call("exec-out", "screencap", "-p")
COMPRESSED = call("exec-out", "screencap | gzip -1")


def screencap(size, *extra):
    header = struct.pack("<III", *size, 1) + b"".join(struct.pack("<I", v) for v in extra)
    return gzip.compress(header + bytes((12, 75, 218, 255)) * (size[0] * size[1]))


class ScreenTransportTests(unittest.TestCase):
    def setUp(self):
        self.phone = Phone("", Mock(), threading.Event())
        self.phone._require = Mock()
        self.phone._activity = CHAT
        self.phone._title = object()
        self.phone.screen_size = (600, 1200)
        self.phone._png_seconds = 0.80
        stream = io.BytesIO()
        Image.new("RGB", self.phone.screen_size, (12, 75, 218)).save(stream, "PNG")
        self.png = stream.getvalue()

    def test_both_headers_match_png_and_pass_through_scaling(self):
        for extra in ((), (1,)):
            self.phone._device = Mock(return_value=screencap(self.phone.screen_size, *extra))
            frame = self.phone._screen(CHAT)
            self.assertEqual(self.phone._device.call_args, COMPRESSED)
            self.assertEqual(frame.getpixel((0, 0)), (12, 75, 218))
            self.assertTrue(frame.info["rescaled"])
            self.assertEqual(frame.size, (1156, 2510))
        self.assertEqual(self.phone._require.call_args_list, [call(CHAT), call(CHAT)])

    def test_rejects_wrong_layout_color_space_or_extra_payload(self):
        size = (12, 8)
        raw = screencap(size)
        for data in (screencap((8, 12)), screencap(size, 2), raw[:-1], raw + raw,
                     gzip.compress(bytes(40000))):
            with self.assertRaises(ValueError):
                _compressed_screen(data, size)

    def test_unsupported_compression_rechecks_activity_and_uses_png_until_reconnected(self):
        self.phone._device = Mock(side_effect=[b"gzip not found", self.png, self.png])
        self.phone._read_screen(CHAT)
        self.phone._read_screen(CHAT)
        self.assertEqual(self.phone._device.call_args_list, [COMPRESSED, PNG, PNG])
        self.assertEqual(self.phone._require.call_count, 3)

    def test_page_change_stops_before_retry_and_stop_never_falls_back(self):
        self.phone._require.side_effect = [None, PageChanged("已切换页面")]
        self.phone._device = Mock(return_value=b"bad data")
        with self.assertRaises(PageChanged):
            self.phone._read_screen(CHAT)
        self.phone._device.assert_called_once()

    def test_cancellation_does_not_retry(self):
        self.phone._device = Mock(side_effect=InterruptedError)
        with self.assertRaises(InterruptedError):
            self.phone._read_screen(CHAT)
        self.phone._device.assert_called_once()

    def test_fast_png_and_non_chat_screens_keep_default_transport(self):
        self.phone._device = Mock(return_value=self.png)
        self.phone._read_screen("gallery")
        self.phone._png_seconds = 0.1
        self.phone._read_screen(CHAT)
        self.assertEqual(self.phone._device.call_args_list, [PNG, PNG])

    def test_slower_compression_is_disabled(self):
        self.phone._device = Mock(side_effect=[screencap(self.phone.screen_size), self.png])
        with patch("phone.time.monotonic", side_effect=[1.0, 2.5]):
            self.phone._read_screen(CHAT)
        self.phone._read_screen(CHAT)
        self.assertEqual(self.phone._device.call_args_list, [COMPRESSED, PNG])

    def test_gallery_only_uses_fast_transport_with_verified_chat(self):
        self.phone._device = Mock(side_effect=[screencap(self.phone.screen_size), self.png])
        self.phone._read_screen(GALLERY)
        self.phone._title = None
        self.phone._read_screen(GALLERY)
        self.assertEqual(self.phone._device.call_args_list, [COMPRESSED, PNG])
        self.assertEqual(self.phone._require.call_args_list, [call(GALLERY), call(GALLERY)])

    def test_gallery_fallback_rechecks_foreground_when_compression_is_unsupported(self):
        self.phone._require.side_effect = [None, PageChanged("预览已关闭")]
        self.phone._device = Mock(return_value=b"not a compressed screenshot")
        with self.assertRaises(PageChanged):
            self.phone._read_screen(GALLERY)
        self.phone._device.assert_called_once()
        self.assertEqual(self.phone._require.call_args_list, [call(GALLERY), call(GALLERY)])
