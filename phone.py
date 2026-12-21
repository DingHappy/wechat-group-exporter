"""USB navigation in reference coordinates. No messages are sent."""

from __future__ import annotations

import base64
import io
import re
import subprocess
import threading
import unicodedata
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
TITLE = (155, 143, 1005, 279)
TOOLS = (10, 2300, 110, 2425)
Line = tuple[str, int, int, int, int]
RETRY = "请在手机微信中打开目标群，收起键盘后重试。"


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


def _search_results(lines: Iterable[Line], name: str) -> tuple[list[tuple[int, int]], bool]:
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
        if _group(value, target) or (
            section in GROUP_SECTIONS and (value == target or _truncated_group(value, target))
        ):
            matches.append(((x + right) // 2, (y + bottom) // 2))
    return matches, found_section


def _results(lines: Iterable[Line], name: str) -> list[tuple[int, int]]:
    return _search_results(lines, name)[0]


class Phone:
    def __init__(
        self, adb_path: str, lines: Callable[[Image.Image], Iterable[Line]], stop: threading.Event
    ):
        self.adb_path = adb_path
        self.lines = lines
        self.stop = stop
        self.serial = ""
        self.search_progress: Callable[[str, str], None] | None = None
        self.confirm_chat: Callable[[str], bool] | None = None
        self.batch_targets: tuple[str, ...] = ()
        self._activity = ""
        self._title = None
        self._target = ""
        self._tools = None
        self.screen_size = None

    def _wait(self, delay: float = 0) -> None:
        if self.stop.wait(delay):
            raise InterruptedError("已停止")

    def _run(self, *args: str) -> bytes:
        self._wait()
        try:
            result = subprocess.run(
                [self.adb_path, *args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=False,
                timeout=15,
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
            raise RuntimeError("手机页面发生变化，请保持微信在前台。" + RETRY)

    def _capture(self, activity: str) -> Image.Image:
        self._require(activity)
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
                if image.size != SIZE:
                    image = image.resize(SIZE, Image.Resampling.BILINEAR)
                    image.info["rescaled"] = True
        except OSError as error:
            raise RuntimeError("截图失败，请解锁手机并保持微信在前台。") from error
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

    def _headings(self, im: Image.Image) -> list[str]:
        return [_normal(row[0]) for row in _visual_lines(self.lines(im.crop(TITLE)))]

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
        wide = im.crop((105, TITLE[1], SIZE[0] - 105, TITLE[3]))
        return any(self._matches_target(row[0], name) for row in _visual_lines(self.lines(wide)))

    def current_group(self) -> tuple[str, Image.Image]:
        """Take exactly one screenshot without launching WeChat or injecting any input."""
        activity = self._focus()
        if activity not in (MAIN, CHAT):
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
    def _has_toolbar(image: Image.Image) -> bool:
        return np.count_nonzero(np.asarray(image.crop(TOOLS))[:, :, 0] < 100) >= 80

    def _attach(self, image: Image.Image, activity: str, target: str = "") -> Image.Image:
        self._require(activity)
        if not self._has_toolbar(image):
            raise RuntimeError("未找到微信底部工具栏，请收起手机键盘或表情面板。")
        self._title = np.asarray(image.crop(TITLE))
        self._tools = np.asarray(image.crop(TOOLS))
        self._activity = activity
        self._target = target
        return image

    def _find_result(self, name: str) -> tuple[int, int] | None:
        """Never tap the query itself. None means the user opened a chat manually."""
        seen_section = False
        for attempt, delay in enumerate((0.85, 0.65, 1.0)):
            self._wait(delay)
            if self._focus() in (MAIN, CHAT):
                return None
            screen = self._capture(SEARCH)
            results = screen.crop(RESULTS_BOX)
            if attempt == 1:
                # Search terms are often highlighted in green and counts in
                # light gray. A darkened red channel improves the OCR contrast.
                red = results.getchannel("R")
                results = red.point(lambda v: max(0, 255 - (255 - v) * 1.75)).convert("RGB")
            matches, saw_groups = _search_results(self.lines(results), name)
            seen_section |= saw_groups
            # Include labels high on the screen, but never tap in the search box.
            matches = [(x, y + RESULTS_BOX[1]) for x, y in matches if y + RESULTS_BOX[1] >= 330]
            if len(matches) > 1:
                return self._manual_result(name, "有多个可能匹配的群，未自动选择。")
            if matches:
                return matches[0]
        why = "群聊列表中未匹配到目标群。" if seen_section else "未识别到群聊分区。"
        return self._manual_result(name, why)

    def _manual_result(self, name: str, reason: str) -> None:
        # No further taps. Allow a desktop user to pick the row on the phone.
        # _search still checks the selected conversation and toolbar.
        if self.search_progress:
            for remaining in range(15, 0, -1):
                self.search_progress(name, f"请在手机上点开目标群（{remaining} 秒）。{reason}")
                self._wait(1.0)
                activity = self._focus()
                if activity in (MAIN, CHAT):
                    return None
                if activity != SEARCH:
                    raise RuntimeError("微信搜索页面已切换，已停止。" + RETRY)
        raise RuntimeError(reason + RETRY)

    def _enter_full_name(self, name: str) -> None:
        self._require(SEARCH)
        if IME not in self._shell("ime", "list", "-a", "-s").splitlines():
            raise RuntimeError("手机缺少群聊导出输入助手。" + RETRY)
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
                reply = self._shell(
                    "am", "broadcast", "-a", IME_PACKAGE + ".INSERT",
                    "-p", IME_PACKAGE, "--es", "payload", payload,
                )
                if re.search(r"\bresult=1\b", reply):
                    return
            raise RuntimeError("完整群名未能输入微信搜索框。" + RETRY)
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

    def _search(self, name: str) -> Image.Image:
        self._input(MAIN, "tap", "960", "212")
        self._wait(0.75)
        screen = self._capture(SEARCH)
        field = screen.crop((185, 170, 980, 305))
        hint = "".join(row[0] for row in self.lines(field))
        if "搜索" not in _normal(hint):
            high_contrast = ImageOps.autocontrast(field.convert("L")).convert("RGB")
            hint = "".join(row[0] for row in self.lines(high_contrast))
        if "搜索" not in _normal(hint):
            raise RuntimeError("未确认微信搜索框为空。" + RETRY)
        self._enter_full_name(name)
        result = self._find_result(name)
        if result is not None:
            x, y = result
            self._input(SEARCH, "tap", str(x), str(y))
        for delay in (0.8, 0.7):
            self._wait(delay)
            activity = self._focus()
            image = self._capture(activity) if activity in (MAIN, CHAT) else None
            if image is not None and self.verify_title(image, name):
                return self._attach(image, activity, name)
        if image is None or not self._has_toolbar(image):
            raise RuntimeError("未进入可导出的聊天页面。" + RETRY)
        # When OCR cannot establish a match, the operator can identify this
        # conversation on the phone. A decision applies to this screen only.
        if not self.confirm_chat or not self.confirm_chat(name):
            self._wait()
            raise RuntimeError("未确认当前聊天，已跳过该群。")
        self._wait()
        current = self._capture(activity)
        if current.crop(TITLE).tobytes() != image.crop(TITLE).tobytes():
            raise RuntimeError("确认时聊天页面发生变化，已跳过该群。")
        return self._attach(current, activity)

    def open_group(self, name: str) -> Image.Image:
        self._activity = ""
        self._title = self._tools = None
        name = name.strip()
        if not name:
            raise ValueError("请填写群名。")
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
            if activity not in (MAIN, CHAT, SEARCH):
                raise RuntimeError("请解锁手机，打开微信并切换到消息列表。")
            if activity != SEARCH:
                image = self._capture(activity)
                headings = self._headings(image)
                if activity == MAIN and any(
                    re.fullmatch(r"微信(?:\(\d+\+?\))?", text) for text in headings
                ):
                    return self._search(name)
                if any(self._matches_target(text, name) for text in headings):
                    return self._attach(image, activity, name)
                if activity == MAIN:
                    if not any(re.fullmatch(r".+\([1-9][0-9]*人?\)", text) for text in headings):
                        raise RuntimeError("请先回到微信消息列表，或直接进入目标群。")
            # Search may need two BACK actions, one to dismiss the soft keyboard.
            self._input(activity, "keyevent", "4")
            self._wait(0.6)
        raise RuntimeError("无法回到微信消息列表。" + RETRY)

    def frame(self) -> Image.Image:
        if self._title is None or not self._activity:
            raise RuntimeError("请先核对并打开目标群。")
        for attempt in range(2):
            image = self._capture(self._activity)
            title = np.asarray(image.crop(TITLE))
            toolbar = np.asarray(image.crop(TOOLS))
            if np.mean(toolbar != self._tools) <= 0.04:
                if np.array_equal(title, self._title):
                    return image
                # A badge or title animation can change a few pixels. Confirm
                # the same named group again before accepting a new baseline.
                if attempt and self._target and self.verify_title(image, self._target):
                    self._title = title
                    return image
            if not attempt:
                self._wait(0.65)
        self._activity = ""
        raise RuntimeError("聊天标题或工具栏已变化，已暂停采集。")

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
