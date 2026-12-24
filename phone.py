"""USB navigation in reference coordinates. No messages are sent."""

from __future__ import annotations

import base64
import io
import re
import struct
import subprocess
import threading
import time
import unicodedata
import zlib
from collections.abc import Callable, Iterable
from datetime import date

import numpy as np
from PIL import Image, ImageOps

SIZE = (1156, 2510)
MAIN = "com.tencent.mm.ui.LauncherUI"
SEARCH = "com.tencent.mm.plugin.fts.ui.FTSMainUI"
IME_PACKAGE = "io.github.groupchat.exportime"
IME = IME_PACKAGE + "/.ExportIme"
CHAT = "com.tencent.mm.ui.chatting.ChattingUI"
GALLERY = "com.tencent.mm.ui.chatting.gallery.ImageGalleryUI"
# Keep the exact component for _require, including when returning from the gallery.
CHAT_PAGES = (MAIN, CHAT, "com.tencent.mm.ui.chatting.variants.ChattingMainUI")
TITLE = (155, 143, 1005, 279)
TOOLS = (10, 2300, 110, 2425)
TOOL_CHANGE_LIMIT = .04
Line = tuple[str, int, int, int, int]
RETRY = "请在手机微信中打开目标群，收起键盘后重试。"


class GroupNeedsReview(RuntimeError):
    """A named chat needs help before its first page can be captured."""


class PageChanged(RuntimeError):
    """WeChat changed screens during a guarded interaction."""


def _compressed_screen(data: bytes, size: tuple[int, int]) -> Image.Image:
    """Read a lossless Android screencap with a known size and RGBA pixel layout."""
    length = size[0] * size[1] * 4
    stream = zlib.decompressobj(16 + zlib.MAX_WBITS)
    raw = stream.decompress(data, length + 17)
    header = len(raw) - length
    if not stream.eof or stream.unused_data or header not in (12, 16):
        raise ValueError("截图数据不完整")
    if struct.unpack_from("<III", raw) != (*size, 1):
        raise ValueError("截图格式或分辨率已变化")
    if header == 16 and struct.unpack_from("<I", raw, 12)[0] not in (0, 1):
        raise ValueError("截图色彩格式不支持")
    return Image.frombytes("RGB", size, raw[header:], "raw", "RGBX")


def _normal(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


def _group(text: str, name: str) -> bool:
    # An individual contact, a result snippet and a bare mention are not groups.
    match = re.fullmatch(r"(.+)\(([1-9][0-9]*)人?\)", _normal(text))
    return bool(match and match[1] == _normal(name))


def _chat_title(text: str, name: str) -> bool:
    """Match a requested chat, including WeChat's middle-elided title."""
    target = _normal(name)
    value = _normal(text)
    if not target:
        return False
    # In a named export the list supplies the full name. An OCR member
    # count is optional and is never part of the exported customer name.
    if value == target:
        return True
    value = re.sub(r"\([0-9]+人?\)$", "", value)
    if value == target:
        return True
    # Vision can read a middle ellipsis as just one period. Require both
    # visible ends, including any final customer or room number.
    for dots in re.finditer(r"[.。·⋯]+", value):
        left, right = value[:dots.start()], value[dots.end():]
        visible = len(left) + len(right)
        if (
            min(len(left), len(right)) >= 2 and 6 <= visible < len(target)
            and target.startswith(left) and target.endswith(right)
        ):
            return True
    return False


# Search results are measured after conversion to SIZE. Some layouts put the
# first section label just above the lower edge of the search field.
RESULTS_BOX = (0, 240, SIZE[0], 2240)
RESULT_LEFT = int(SIZE[0] * 0.125)
RESULT_RIGHT = int(SIZE[0] * 0.34)
GROUP_SECTIONS = {"群聊", "群组", "群組", "groupchats"}
FREQUENT_SECTIONS = {"最常使用", "最近使用", "frequentlyused", "mostfrequent"}
OTHER_SECTIONS = {
    "联系人", "聯絡人", "聊天记录", "聊天記錄", "消息", "公众号", "小程序", "文件", "功能",
    "服务", "关注的服务号", "搜索网络结果", "搜一搜", "网络结果", "视频号", "朋友圈",
    "contacts", "chathistory", "messages", "officialaccounts", "miniprograms",
    "files", "features", "services", "moments", "channels", "searchtheweb",
}


def _visual_lines(lines: Iterable[Line], *, search=False) -> list[Line]:
    """Join nearby OCR fragments on the same baseline, never across an avatar gutter."""
    bands = []
    for box in sorted(lines, key=lambda b: b[2]):
        text, x, y, right, bottom = box
        if not _normal(text) or right <= x or bottom <= y:
            continue
        for band in reversed(bands):
            # Compare against the first box, not the union. This prevents a tall
            # fragment from linking two distinct rows into a single candidate.
            _, _, top, _, end = band[0]
            overlap = min(bottom, end) - max(y, top)
            if overlap >= 0.55 * min(end - top, bottom - y):
                band.append(box)
                break
        else:
            bands.append([box])

    merged = []
    for band in bands:
        row = []
        for text, x, y, right, bottom in sorted(band, key=lambda b: b[1]):
            if row:
                prev, left, top, end, base = row[-1]
                gap = x - end
                same_side = not search or (left < RESULT_LEFT) == (x < RESULT_LEFT)
                if same_side and -10 <= gap <= max(52, 2 * max(base - top, bottom - y)):
                    row[-1] = (prev + text, left, min(top, y), max(end, right), max(base, bottom))
                    continue
            row.append((text, x, y, right, bottom))
        merged.extend(row)
    return merged


def _truncated_group(value: str, target: str) -> bool:
    """Recognize an explicit ellipsis before a member count, only for navigation."""
    # WeChat can hide the distinguishing suffix even when the full query was
    # entered. OCR sometimes reads two dots instead of three. Never accept a
    # plain substring or use a shortened name to authorize capture.
    match = re.fullmatch(r"(.+?)(?:[.。·]{2,}|⋯)\([1-9][0-9]*人?\)", value)
    if not match:
        return False
    prefix = match[1]
    return 6 <= len(prefix) < len(target) and target.startswith(prefix)


def _code_result(value: str, target: str, code: str) -> bool:
    # Searching by a trailing ID can elide the *start* of the row. Vision
    # sometimes reads the leading ellipsis as a colon. Require the entire
    # visible suffix, including context before the ID and a member count.
    if not code or not target.endswith(code):
        return False
    row = re.fullmatch(r"[.。·⋯:]+(.+)\([1-9][0-9]*人?\)", value)
    return bool(row and max(8, len(code) + 3) <= len(row[1]) < len(target)
                and target.endswith(row[1]))


def _search_results(
    lines: Iterable[Line], name: str, *, code: str = "", full_query: bool = False
) -> tuple[list[tuple[int, int]], bool]:
    """Find candidate group rows without treating the search field as a result."""
    target = _normal(name)
    matches = []
    section = ""
    found_section = False
    for text, x, y, right, bottom in _visual_lines(lines, search=True):
        value = _normal(text)
        # A network heading can be indented or include its icon in the OCR
        # text. Never keep the previous Group Chats section open below it.
        if x < 200 and value.endswith(("搜索网络结果", "网络结果")):
            section = ""
            continue
        if x < RESULT_LEFT:
            heading = re.sub(r"(?:\(\d+\+?\)|\d+\+?)?[>›»]?$", "", value.casefold())
            if heading in GROUP_SECTIONS | FREQUENT_SECTIONS:
                section = heading
                found_section = True
            elif heading in OTHER_SECTIONS or right > 180:
                # Unknown wide left-aligned labels may start another section.
                # Ignore small bits of OCR noise inside the avatar column.
                section = ""
            continue
        if not section or not target or x > RESULT_RIGHT:
            continue
        # A bare name is only a candidate under the explicit Group Chats
        # heading. Mixed sections also contain contacts, so require a count.
        if _group(value, target) or _code_result(value, target, code) or (
            section in GROUP_SECTIONS and value == target
        ) or (
            not code and (section in GROUP_SECTIONS or full_query) and _truncated_group(value, target)
        ):
            matches.append(((x + right) // 2, (y + bottom) // 2))
    return matches, found_section


def _results(lines: Iterable[Line], name: str) -> list[tuple[int, int]]:
    return _search_results(lines, name)[0]


def _inbox_title(text: str) -> bool:
    return bool(re.fullmatch(r"微信(?:\(\d+\+?\))?", _normal(text)))


def _search_code(name: str, targets=()) -> str:
    """Use only a unique alphanumeric ID, never pass arbitrary names to adb shell."""
    match = re.search(r"(?<![A-Za-z0-9])([A-Za-z0-9]{4,20})$", name.strip())
    code = match[1] if match and re.search("[0-9]", match[1]) else ""
    if code and not any(
        _normal(other) != _normal(name) and code.casefold() in other.casefold()
        for other in targets
    ):
        return code
    return ""


def _recent_row(image, lines, name, targets=()):
    """Only a navigation hint. A clipped list row must never authorize a capture."""
    def matches(value, target):
        if _chat_title(value, target):
            return True
        prefix = re.fullmatch(r"(.{8,}?)[.。·⋯]+", value)
        return bool(prefix and len(prefix[1]) < len(_normal(target))
                    and _normal(target).startswith(prefix[1]))

    rows = []
    gray = np.asarray(image.convert("L"))
    # Remove timestamps before merging fragments, even when they share a baseline.
    titles = (row for row in lines if row[1] < 930)
    for text, x, y, right, bottom in _visual_lines(titles, search=True):
        # Name lines sit beside the top half of the avatar. Exclude preview
        # snippets, the date column, the top bar and bottom tab bar.
        if not (170 <= x <= 275 and 285 <= y < bottom <= 2150
                and 31 <= bottom - y <= 96 and x < right <= 985):
            continue
        value = _normal(text)
        if not matches(value, name):
            continue
        if any(_normal(other) != _normal(name) and matches(value, other) for other in targets):
            return None
        region = gray[y:bottom, x:right]
        if (region < 110).mean() < .04:
            continue
        middle = (y + bottom) // 2
        avatar = gray[middle:middle + 65, 50:163]
        if avatar.std() < 10:
            continue
        rows.append((x, y, right, bottom))
    return rows[0] if len(rows) == 1 else None


class Phone:
    def __init__(
        self, adb_path: str, lines: Callable[[Image.Image], Iterable[Line]], stop: threading.Event
    ):
        self.adb_path = adb_path
        self.lines = lines
        self.search_ocr = None
        self.stop = stop
        self.serial = ""
        self.search_progress: Callable[[str, str], None] | None = None
        self.confirm_chat: Callable[[str], bool] | None = None
        self.manual_open: Callable[[str], bool] | None = None
        self.batch_targets: tuple[str, ...] = ()
        self.manual_retry = False
        self._activity = ""
        self._title = None
        self._target = ""
        self._tools = None
        self.screen_size = None
        self._png_seconds = 0.0
        self._gzip_available = True

    def _wait(self, delay: float = 0) -> None:
        if self.stop.wait(delay):
            raise InterruptedError("已停止")

    def _run(self, *args: str, timeout=15) -> bytes:
        self._wait()
        try:
            result = subprocess.run(
                [self.adb_path, *args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=False,
                timeout=timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError("ADB 响应超时，请检查 USB 连接和手机授权。") from error
        except OSError as error:
            raise RuntimeError("无法启动 ADB，请检查 Android SDK。") from error
        self._wait()
        if result.returncode:
            detail = result.stderr.decode(errors="replace").lower()
            for keyword, message in (
                ("unauthorized", "请解锁手机，允许这台电脑进行 USB 调试。"),
                ("offline", "手机处于离线状态，请重新连接 USB 并开启 USB 调试。"),
                ("more than one", "检测到多台 USB 设备，请只连接一台安卓手机。"),
                ("no device", "没有检测到安卓设备，请检查 USB 数据线与调试授权。"),
                ("securityexception", "手机拒绝模拟操作，请检查 USB 调试（安全设置）权限。"),
            ):
                if keyword in detail:
                    raise RuntimeError(message)
            raise RuntimeError("ADB 操作失败，请检查数据线、USB 调试及手机授权。")
        return result.stdout

    def _device(self, *args: str) -> bytes:
        if not self.serial:
            raise RuntimeError("请先连接一台安卓手机。")
        return self._run("-s", self.serial, *args)

    def _shell(self, *args: str) -> str:
        return self._device("shell", *args).decode(errors="replace").strip()

    def connect(self) -> str:
        # -d binds only to USB and rejects multiple physical devices.
        self.serial = ""
        self._activity = ""
        self.screen_size = None
        self._png_seconds = 0.0
        self._gzip_available = True
        serial = self._run("-d", "get-serialno").decode(errors="replace").strip()
        if not serial or serial == "unknown":
            raise RuntimeError("请连接一台安卓手机并允许 USB 调试。")
        self.serial = serial
        self._device("get-state")
        return self._shell("getprop", "ro.product.model") or "安卓手机"

    def local_date(self) -> date:
        """Use the phone's calendar day, which determines WeChat's labels."""
        try:
            return date.fromisoformat(self._shell("date +%Y-%m-%d"))
        except ValueError:
            raise RuntimeError("无法核对手机日期，请检查手机时间后重试。") from None

    def _focus(self) -> str:
        state = self._shell("dumpsys window | grep mCurrentFocus")
        match = re.search(r"\bcom\.tencent\.mm/([a-zA-Z0-9_.$]+)", state)
        if not match:
            return ""
        return "com.tencent.mm" + match[1] if match[1].startswith(".") else match[1]

    def _require(self, expected: str) -> None:
        self._wait()
        if not expected or self._focus() != expected:
            raise PageChanged("手机页面发生变化，请保持微信在前台。" + RETRY)

    def _read_screen(self, activity: str) -> Image.Image:
        self._require(activity)
        # Use the lossless transport only after attaching to a chat. The gallery
        # and its menu are particularly expensive to encode as full-screen PNGs.
        if (self._gzip_available and self._png_seconds >= 0.30 and self.screen_size
                and self._activity and self._title is not None
                and activity in (self._activity, GALLERY)):
            started = time.monotonic()
            try:
                data = self._device("exec-out", "screencap | gzip -1")
                image = _compressed_screen(data, self.screen_size)
            except (ValueError, zlib.error, RuntimeError):
                self._gzip_available = False
                self._require(activity)
            else:
                # Compare only like-for-like screens, never a full photo against
                # a mostly blank chat.
                if activity == self._activity and time.monotonic() - started > self._png_seconds * 1.2:
                    self._gzip_available = False
                return image
        started = time.monotonic()
        data = self._device("exec-out", "screencap", "-p")
        try:
            with Image.open(io.BytesIO(data)) as screenshot:
                width, height = screenshot.size
                if width < 600 or not 1.7 <= height / width <= 2.45:
                    raise RuntimeError("请使用竖屏安卓手机，退出分屏或横屏模式。")
                if self.screen_size and screenshot.size != self.screen_size:
                    raise RuntimeError("设备分辨率已变化，请重新检测连接。")
                self.screen_size = screenshot.size
                image = screenshot.convert("RGB")
                self._png_seconds = time.monotonic() - started
        except OSError as error:
            raise RuntimeError("截图失败，请解锁手机并保持微信在前台。") from error
        return image

    def _screen(self, activity: str) -> Image.Image:
        image = self._read_screen(activity)
        if image.size != SIZE:
            image = image.resize(SIZE, Image.Resampling.BILINEAR)
            image.info["rescaled"] = True
        return image

    def _capture(self, activity: str) -> Image.Image:
        image = self._screen(activity)
        if np.median(np.asarray(image.crop(TITLE))) < 210:
            raise RuntimeError("请将微信切换为浅色模式，并关闭弹窗。")
        return image

    def _input(self, activity: str, *args: str) -> None:
        self._require(activity)
        command, *values = args
        if command in ("tap", "swipe"):
            if not self.screen_size:
                raise RuntimeError("尚未获取手机屏幕尺寸。")
            for i in range(2 if command == "tap" else 4):
                values[i] = str(round(int(values[i]) * self.screen_size[i % 2] / SIZE[i % 2]))
        self._shell("input", command, *values)

    @staticmethod
    def _title_region(image: Image.Image):
        """A shorter screen can put scrolling messages inside the reference title crop."""
        if image.info.get("rescaled"):
            # Require a nearly full-width separator below the title, leaving room
            # for the rows blended by bilinear scaling on either side of the line.
            stripe = np.asarray(image.crop((0, 244, SIZE[0], TITLE[3])))[:, :, 0]
            lines = np.flatnonzero((stripe < 230).mean(axis=1) > .98)
            if len(lines):
                return (*TITLE[:3], 244 + int(lines[0]) - 2)
        return TITLE

    def _headings(self, im: Image.Image) -> list[str]:
        crop = im.crop(self._title_region(im))
        names = [_normal(row[0]) for row in _visual_lines(self.lines(crop))]
        if self.search_ocr is not None:
            title = _normal(self.search_ocr.title(crop))
            if title and title not in names:
                names.append(title)
        return names

    def _matches_target(self, text: str, name: str) -> bool:
        if not _chat_title(text, name):
            return False
        # Two customers can differ only in the hidden middle. Never silently
        # reuse the previous customer's open conversation for the next one.
        return not any(
            _normal(other) != _normal(name) and _chat_title(text, other)
            for other in self.batch_targets
        )

    def verify_title(self, im: Image.Image, name: str) -> bool:
        if im.size != SIZE or not _normal(name):
            return False
        if any(self._matches_target(text, name) for text in self._headings(im)):
            return True
        wide = im.crop((105, TITLE[1], SIZE[0] - 105, self._title_region(im)[3]))
        return any(self._matches_target(row[0], name) for row in _visual_lines(self.lines(wide)))

    def current_group(self) -> tuple[str, Image.Image]:
        """Take exactly one screenshot without launching WeChat or injecting any input."""
        activity = self._focus()
        if activity not in CHAT_PAGES:
            if activity:
                raise RuntimeError("当前微信页面无法导出，请打开目标群并收起键盘。")
            raise RuntimeError("请解锁手机，打开要导出的微信群并收起键盘。")
        image = self._capture(activity)
        names = []
        for text in self._headings(image):
            match = re.fullmatch(r"(.+)\([1-9][0-9]*人?\)", text)
            if match and match[1] not in {"微信", "WeChat", "群聊", "通讯录"}:
                names.append(match[1])
        if len(names) != 1:
            raise RuntimeError("未能确认唯一的群名和人数，请打开聊天页面，确保标题完整可见。")
        return names[0], self._attach(image, activity)

    @staticmethod
    def _toolbar(image: Image.Image):
        # A three-button Android navigation bar pushes the composer into the
        # reference chat area. Require its full-width divider and both icons.
        if image.info.get("rescaled"):
            gray = np.asarray(image)[:, :, 0]
            lines = np.flatnonzero((gray[2080:2278] < 230).mean(axis=1) > .98)
            for y in reversed(lines + 2080):
                band = gray[y + 20:y + 160]
                if (np.median(gray[y + 3:y + 12]) >= 243
                        and (band[:, 10:110] < 100).sum() >= 80
                        and (band[:, -115:-10] < 100).sum() >= 80):
                    return (10, int(y + 20), 110, int(y + 160)), int(y - 2)
        return TOOLS, 2278

    @classmethod
    def _has_toolbar(cls, image: Image.Image) -> bool:
        box, _ = cls._toolbar(image)
        return np.count_nonzero(np.asarray(image.crop(box))[:, :, 0] < 100) >= 80

    def _chat_area(self, image: Image.Image) -> Image.Image:
        if self._composer_top < 2278:
            image.info["composer_top"] = self._composer_top
            image.paste((237,) * 3, (0, self._composer_top, SIZE[0], 2278))
        return image

    def _attach(self, image: Image.Image, activity: str, target: str = "") -> Image.Image:
        self._require(activity)
        if not self._has_toolbar(image):
            raise GroupNeedsReview("未找到微信底部工具栏，请收起手机键盘或表情面板。")
        self._title_box = self._title_region(image)
        self._title = np.asarray(image.crop(self._title_box))
        self._tools_box, self._composer_top = self._toolbar(image)
        self._tools = np.asarray(image.crop(self._tools_box))
        self._activity = activity
        self._target = target
        return self._chat_area(image)

    def _find_result(self, name: str, *, code: str = "") -> tuple[int, int] | None:
        """Never tap the query itself. None means the user opened a chat manually."""
        seen_section = False
        for attempt, delay in enumerate((0.85, 0.65, 1.0)):
            self._wait(delay)
            if self._focus() in CHAT_PAGES:
                return None
            screen = self._capture(SEARCH)
            results = screen.crop(RESULTS_BOX)
            if attempt == 1:
                # Search terms are often highlighted in green and counts in
                # light gray. A darkened red channel improves the OCR contrast.
                red = results.getchannel("R")
                results = red.point(lambda v: max(0, 255 - (255 - v) * 1.75)).convert("RGB")
            # Mixed sections can include contacts. Only consider an elided
            # group with a member count after seeing the full query on-screen.
            lines = list(self.lines(results))
            full_query = False
            if self.search_ocr is not None:
                if self._field_state(screen, code or name) != "target":
                    continue
                full_query = not code
            elif not code and attempt and any(
                _truncated_group(_normal(row[0]), _normal(name))
                for row in _visual_lines(lines, search=True)
            ):
                for left in (110, 180):
                    field = screen.crop((left, 120, 1090, 332))
                    if _normal("".join(row[0] for row in self.lines(field))) == _normal(name):
                        full_query = True
                        break
            matches, saw_groups = _search_results(lines, name, code=code, full_query=full_query)
            if self.search_ocr is not None:
                isolated = self.search_ocr.rows(screen.crop(RESULTS_BOX), lines)
                recovered, found = _search_results(
                    isolated, name, code=code, full_query=full_query
                )
                saw_groups |= found
                for x, y in recovered:
                    if not any(abs(old_y - y) < 36 for _, old_y in matches):
                        matches.append((x, y))
            seen_section |= saw_groups
            # Include labels high on the screen, but never tap in the search box.
            matches = [(x, y + RESULTS_BOX[1]) for x, y in matches if y + RESULTS_BOX[1] >= 330]
            if len(matches) > 1:
                return self._manual_result(name, "有多个可能匹配的群，未自动选择。")
            if matches:
                if code or full_query or self.search_ocr is not None:
                    _, center = matches[0]
                    row = (165, center - 30, 1000, center + 30)
                    current = self._capture(SEARCH)
                    if current.crop(row).tobytes() != screen.crop(row).tobytes():
                        continue
                    if (self.search_ocr is not None
                            and self._field_state(current, code or name) != "target"):
                        continue
                return matches[0]
        why = "群聊列表中未匹配到目标群。" if seen_section else "未识别到群聊分区。"
        return self._manual_result(name, why)

    def _manual_result(self, name: str, reason: str) -> None:
        # No further taps. Allow a desktop user to pick the row on the phone.
        # _search still checks the selected conversation and toolbar.
        if self._defer_review():
            raise GroupNeedsReview(reason)
        if self.manual_open:
            self._request_open(name)
            return None
        if self.search_progress:
            for remaining in range(15, 0, -1):
                self.search_progress(name, f"请在手机上点开目标群（{remaining} 秒）。{reason}")
                self._wait(1.0)
                activity = self._focus()
                if activity in CHAT_PAGES:
                    return None
                if activity != SEARCH:
                    raise RuntimeError("微信搜索页面已切换，已停止。" + RETRY)
        raise RuntimeError(reason + RETRY)

    def _has_export_ime(self) -> bool:
        return IME in self._shell("ime", "list", "-a", "-s").splitlines()

    def install_input_helper(self) -> str:
        """User-initiated installation on the single USB device bound by connect()."""
        from windows_runtime import helper_apk

        if not self.serial:
            raise RuntimeError("请先连接一台安卓手机。")
        if self._has_export_ime():
            return "输入助手已安装，无需重复安装。"
        if "package:" + IME_PACKAGE in self._shell("pm", "list", "packages", IME_PACKAGE).splitlines():
            raise RuntimeError("手机上已有同名应用，未覆盖。请检查输入法设置或手动打开群。")
        version = self._shell("getprop", "ro.build.version.sdk")
        if not version.isdigit() or int(version) < 26:
            raise RuntimeError("输入助手需要 Android 8.0 或以上版本。也可手动打开群聊导出。")
        apk = helper_apk()
        try:
            self._run("-s", self.serial, "install", str(apk), timeout=120)
        except RuntimeError as exc:
            raise RuntimeError("安装未完成，请检查手机安装提示和 USB 授权。也可手动打开群聊导出。") from exc
        if not self._has_export_ime():
            raise RuntimeError("尚未检测到输入助手，请在手机上核对安装结果。")
        return "输入助手安装成功，已可搜索完整中文群名。"

    def _defer_review(self) -> bool:
        # Batch navigation must not prompt mid-search. An explicit retry owns
        # its one manual fallback at the open_group boundary.
        return len(self.batch_targets) > 1 or self.manual_retry

    def _request_open(self, name: str) -> None:
        self._wait()
        if not self.manual_open:
            raise RuntimeError("请在手机微信中打开目标群并收起键盘，再开始导出。无需安装输入法。")
        if not self.manual_open(name):
            self._wait()
            raise GroupNeedsReview("已跳过手动选群。")
        self._wait()

    def _open_manually(self, name: str) -> Image.Image:
        if self._defer_review():
            raise GroupNeedsReview("未能自动定位群聊，需要手动打开。")
        self._request_open(name)
        return self._finish_open(name, manual=True)

    def _open_from_inbox(self, name: str, image: Image.Image) -> Image.Image:
        if not self.manual_retry and self._has_export_ime():
            return self._search(name)
        if self.search_progress:
            self.search_progress(name, "正在从微信消息列表查找群聊")
        row = _recent_row(image, self.lines(image), name, self.batch_targets)
        if row:
            current = self._capture(MAIN)
            # New messages can reorder the list during OCR. Do not use stale coordinates.
            if (current.crop(row).tobytes() == image.crop(row).tobytes()
                    and current.crop(TITLE).tobytes() == image.crop(TITLE).tobytes()):
                x, y, right, bottom = row
                if self.manual_retry and self.search_progress:
                    self.search_progress(name, "已在消息列表找到目标群，正在进群核对")
                self._input(MAIN, "tap", str((x + right) // 2), str((y + bottom) // 2))
                return self._finish_open(name, guided=True)
            return self._open_manually(name)
        if self.manual_retry and self._has_export_ime():
            if self.search_progress:
                self.search_progress(name, "正在用完整群名搜索")
            return self._search(name)
        code = _search_code(name, self.batch_targets)
        if not code:
            return self._open_manually(name)
        if self.search_progress:
            self.search_progress(name, "正在用群名末尾的编号查找，将核对完整群名")
        return self._search(name, code=code)

    def _enter_full_name(self, name: str) -> None:
        self._require(SEARCH)
        previous = self._shell("settings", "get", "secure", "default_input_method")
        if not re.fullmatch(r"[\w.]+/[\w.$]+", previous):
            raise RuntimeError("无法确定当前输入法，已停止搜索。")
        enabled = IME in self._shell("ime", "list", "-s").splitlines()
        payload = base64.b64encode(name.encode("utf-8")).decode("ascii")
        try:
            if not enabled:
                self._shell("ime", "enable", IME)
            self._shell("ime", "set", IME)
            for delay in (0.45, 0.45, 0.65):
                self._wait(delay)
                self._require(SEARCH)
                if self.search_ocr is not None:
                    # The keyboard switch can outlive the original frame. Never
                    # append after a lost broadcast acknowledgement.
                    state = self._field_state(self._capture(SEARCH), name)
                    if state == "target":
                        return
                    if state != "empty":
                        continue
                reply = self._shell(
                    "am", "broadcast", "-a", IME_PACKAGE + ".INSERT",
                    "-p", IME_PACKAGE, "--es", "payload", payload,
                )
                if re.search(r"\bresult=1\b", reply):
                    return
            raise GroupNeedsReview("完整群名未能输入微信搜索框。" + RETRY)
        finally:
            commands = [("set", previous)]
            if not enabled and previous != IME:
                commands.append(("disable", IME))
            for command, value in commands:
                result = subprocess.run(
                    [self.adb_path, "-s", self.serial, "shell", "ime", command, value],
                    capture_output=True, timeout=15, check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if result.returncode:
                    raise RuntimeError("恢复原输入法失败，请检查手机的输入法设置。")

    def _field_state(self, screen: Image.Image, query: str) -> str:
        """Only write to a positively identified empty search field."""
        text, light = self.search_ocr.field(screen)

        def classify(value):
            value = _normal(value)
            if light and value in {"搜索", "搜索本地或网络结果", "搜索本地或网络内容"}:
                return "empty"
            if not light and value == _normal(query):
                return "target"
            return "unknown"

        state = classify(text)
        if state != "unknown":
            return state
        field = screen.crop((185, 170, 980, 305))
        for image in (field, ImageOps.autocontrast(field.convert("L")).convert("RGB")):
            state = classify("".join(row[0] for row in self.lines(image)))
            if state != "unknown":
                return state
        return "unknown"

    def _search(self, name: str, *, code: str = "") -> Image.Image:
        if code and code != _search_code(name, self.batch_targets):
            raise RuntimeError("群编号无效或重复，已停止自动搜索。")
        if self.search_ocr is not None and self.search_progress:
            self.search_progress(name, "正在核对微信搜索框")
        self._input(MAIN, "tap", "960", "212")
        self._wait(0.75)
        if self.search_ocr is not None:
            for delay in (0.0, 0.45, 0.7):
                self._wait(delay)
                if self._focus() == MAIN:
                    continue
                screen = self._capture(SEARCH)
                state = self._field_state(screen, code or name)
                if state == "target":
                    return self._open_result(name, code)
                if state == "empty":
                    # Recheck just before input. A caret may blink between frames.
                    screen = self._capture(SEARCH)
                    if self._field_state(screen, code or name) == "empty":
                        break
            else:
                if self.manual_open:
                    return self._open_manually(name)
                raise GroupNeedsReview("无法核对微信搜索框，未输入群名。" + RETRY)
        else:
            screen = self._capture(SEARCH)
            field = screen.crop((185, 170, 980, 305))
            hint = "".join(row[0] for row in self.lines(field))
            if "搜索" not in _normal(hint):
                high_contrast = ImageOps.autocontrast(field.convert("L")).convert("RGB")
                hint = "".join(row[0] for row in self.lines(high_contrast))
            if "搜索" not in _normal(hint):
                if code:
                    return self._open_manually(name)
                raise GroupNeedsReview("未确认微信搜索框为空。" + RETRY)
            # A changed search field can contain user input. Leave it alone.
            if code and self._capture(SEARCH).crop((185, 170, 980, 305)).tobytes() != field.tobytes():
                return self._open_manually(name)
        if code:
            self._input(SEARCH, "text", code)
        else:
            self._enter_full_name(name)
        return self._open_result(name, code)

    def _open_result(self, name: str, code: str) -> Image.Image:
        if self.search_ocr is not None and self.search_progress:
            self.search_progress(name, "正在查找匹配的群聊")
        result = self._find_result(name, code=code)
        if result is not None:
            x, y = result
            self._input(SEARCH, "tap", str(x), str(y))
            if self.search_ocr is not None and self.search_progress:
                self.search_progress(name, "正在核对群聊标题")
        return self._finish_open(
            name, guided=bool(code and result is not None),
            manual=result is None and not self.manual_retry,
        )

    def _finish_open(self, name: str, *, guided=False, manual=False) -> Image.Image:
        previous = None
        delays = (0.8, 0.35, 0.55, 0.8)
        if self.search_ocr is not None:
            delays += (0.55,)
        for delay in delays:
            self._wait(delay)
            activity = self._focus()
            image = self._capture(activity) if activity in CHAT_PAGES else None
            if (image is not None and self.verify_title(image, name)
                    and self._has_toolbar(image)):
                box, _ = self._toolbar(image)
                tools = np.asarray(image.crop(box))
                if (previous is not None and previous[:2] == (activity, box)
                        and np.mean(tools != previous[2]) <= TOOL_CHANGE_LIMIT):
                    return self._attach(image, activity, name)
                if previous is not None and self.search_progress:
                    self.search_progress(name, "已找到群聊，正在等待底部工具栏稳定")
                previous = activity, box, tools
            else:
                previous = None
        if previous is not None:
            raise GroupNeedsReview("入群后工具栏尚未稳定，未开始采集。请收起键盘后重试。")
        if self.search_ocr is not None and activity == SEARCH:
            if self.manual_open and not manual:
                return self._open_manually(name)
            raise GroupNeedsReview("仍停在搜索页，未开始采集。" + RETRY)
        if guided:
            return self._open_manually(name)
        if image is not None and activity == MAIN and any(
            _inbox_title(t) for t in self._headings(image)
        ):
            raise GroupNeedsReview("手机仍在微信消息列表。请先点开目标群，再点「单独补导」。")
        if image is None or not self._has_toolbar(image):
            raise GroupNeedsReview("未进入可导出的聊天页面。" + RETRY)
        if self._defer_review() and not (self.manual_retry and manual):
            raise GroupNeedsReview("未能自动核对群标题。")
        if self.manual_retry and any(
            self._matches_target(text, other) for text in self._headings(image)
            for other in self.batch_targets if other != name
        ):
            raise GroupNeedsReview("当前打开的是清单中的其他群，请切换到目标群。")
        # When OCR cannot establish a match, the operator can identify this
        # conversation on the phone. A decision applies to this screen only.
        if not self.confirm_chat or not self.confirm_chat(name):
            self._wait()
            raise GroupNeedsReview("未确认当前聊天，已跳过该群。")
        self._wait()
        current = self._capture(activity)
        region = self._title_region(image)
        if current.crop(region).tobytes() != image.crop(region).tobytes():
            raise GroupNeedsReview("确认时聊天页面发生变化，已跳过该群。")
        return self._attach(current, activity)

    def open_group(self, name: str) -> Image.Image:
        self._activity = ""
        self._target = ""
        self._title = self._tools = None
        name = name.strip()
        if not name:
            raise ValueError("请填写群名。")
        if not self.manual_retry:
            return self._navigate(name)
        try:
            self._wait()
            if self.search_progress:
                self.search_progress(name, "正在自动补导，核对当前微信页面")
            return self._navigate(name)
        except (GroupNeedsReview, PageChanged):
            # Only a navigation failure should prompt. Cancellation, USB and
            # input-method restoration errors must propagate without a dialog.
            self._request_open(name)
            return self._finish_open(name, manual=True)

    def _navigate(self, name: str) -> Image.Image:
        if not self._focus():
            self._shell(
                "am",
                "start",
                "-a",
                "android.intent.action.MAIN",
                "-c",
                "android.intent.category.LAUNCHER",
                "-n",
                "com.tencent.mm/.ui.LauncherUI",
            )
            self._wait(1.3)
        for _ in range(5):
            activity = self._focus()
            if not activity:
                raise RuntimeError("请解锁手机，打开微信并切换到消息列表。")
            if activity != SEARCH:
                if activity not in CHAT_PAGES:
                    raise GroupNeedsReview("当前微信页面无法自动切群，请返回消息列表或打开目标群。")
                image = self._capture(activity)
                headings = self._headings(image)
                if activity == MAIN and any(_inbox_title(text) for text in headings):
                    return self._open_from_inbox(name, image)
                if (any(self._matches_target(text, name) for text in headings)
                        or self.verify_title(image, name)):
                    if self.manual_retry:
                        return self._finish_open(name)
                    return self._attach(image, activity, name)
                if activity == MAIN:
                    if not any(re.fullmatch(r".+\([1-9][0-9]*人?\)", text) for text in headings):
                        raise GroupNeedsReview("请先回到微信消息列表，或直接进入目标群。")
            # Search may need two BACK actions, one to dismiss the soft keyboard.
            self._input(activity, "keyevent", "4")
            self._wait(0.6)
        raise GroupNeedsReview("无法回到微信消息列表。" + RETRY)

    def frame(self) -> Image.Image:
        if self._title is None or not self._activity:
            raise RuntimeError("请先核对并打开目标群。")
        for attempt in range(2):
            image = self._capture(self._activity)
            title = np.asarray(image.crop(self._title_box))
            toolbar = np.asarray(image.crop(self._tools_box))
            if np.mean(toolbar != self._tools) <= TOOL_CHANGE_LIMIT:
                if np.array_equal(title, self._title):
                    return self._chat_area(image)
                # A badge or title animation can change a few pixels. Confirm
                # the same named group again before accepting a new baseline.
                if attempt and self._target and self.verify_title(image, self._target):
                    self._title = title
                    return self._chat_area(image)
            if not attempt:
                self._wait(0.65)
        self._activity = ""
        if np.mean(toolbar != self._tools) > TOOL_CHANGE_LIMIT:
            raise RuntimeError("底部工具栏已变化，已暂停采集。请收起键盘或表情面板后重试。")
        raise RuntimeError("无法再次核对当前群名，已暂停采集。请检查手机是否仍在目标群。")

    def swipe(self, delta: int, duration: int) -> None:
        self._wait()
        if not self._activity or self._title is None:
            raise RuntimeError("请先核对并打开目标群。")
        if not (0 < abs(delta) <= 1750 and 100 <= duration <= 4000):
            raise ValueError("滑动范围或时长超出支持范围。")
        start = 1250 - delta // 2
        self._input(
            self._activity, "swipe", "541", str(start), "541", str(start + delta), str(duration)
        )
