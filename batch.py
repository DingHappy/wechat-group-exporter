"""Run each selected group on a single connected phone, in display order."""

import io
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from capture import add_page, collect


@dataclass(frozen=True)
class Job:
    groups: tuple[str, ...]
    destination: Path
    limit: int = 0
    current_only: bool = False
    deepseek: bool = False


def split_names(text):
    # A real group name may contain commas or spaces.
    return list(dict.fromkeys(s.strip() for s in text.splitlines() if s.strip()))


def adb_location():
    executable = "adb.exe" if os.name == "nt" else "adb"
    candidates = [shutil.which(executable)]
    for var in ("ANDROID_SDK_ROOT", "ANDROID_HOME"):
        if os.environ.get(var):
            candidates.append(Path(os.environ[var]) / "platform-tools" / executable)
    if os.name == "nt":
        candidates.append(Path(os.environ.get("LOCALAPPDATA", "")) / "Android/Sdk/platform-tools/adb.exe")
    else:
        candidates.extend([
            Path.home() / "Library/Android/sdk/platform-tools/adb",
            Path("/opt/homebrew/bin/adb"),
            Path("/usr/local/bin/adb"),
        ])
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return str(Path(candidate).resolve())
    raise RuntimeError("找不到 ADB，请安装 Android platform-tools 或设置 ANDROID_HOME。")


def new_batch(destination):
    destination.mkdir(parents=True, exist_ok=True)
    prefix = datetime.now().strftime("群聊导出_%Y%m%d_%H%M%S")
    folder = destination / prefix
    for suffix in range(1000):
        try:
            folder.mkdir(mode=0o700)
            return folder
        except FileExistsError:
            folder = destination / f"{prefix}_{suffix + 1}"
    raise FileExistsError("无法创建新的导出文件夹")


def group_dir(root, index, name):
    label = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)[:52].strip(" .") or "群聊"
    return root / f"{index:02d} {label}"


def explain(exc):
    if isinstance(exc, InterruptedError):
        return "按要求停止"
    if isinstance(exc, (RuntimeError, ValueError, FileNotFoundError, PermissionError, OSError)):
        return str(exc)[:220] or "设备连接或文件读写异常"
    return f"操作中断（{type(exc).__name__}）"


def _transcribe_group(group, pages, temp, stop, tell, approve):
    """Return the paid prefix, if any. Never retry an uncertain request."""
    from deepseek_vision import transcribe
    from report import BatchTranscript, prepare_preview

    try:
        preview = prepare_preview(group, pages, temp, tell, stop)
    except InterruptedError:
        return None, ""
    except OSError:
        return None, "预览生成失败，已改用本地 OCR。"
    if stop.is_set() or not preview.images:
        return None, ""
    total = len(preview.images)
    tell(f"请确认本群的 {total} 张预览图")
    key = approve(preview)
    if not key or stop.is_set():
        tell("本群未上传，正在使用本地 OCR")
        return None, ""

    results = []
    warning = ""
    for i, image in enumerate(preview.images, 1):
        if stop.is_set():
            break
        tell(f"华数 DeepSeek 正在识别第 {i} / {total} 张")
        try:
            png = image.read()
            if stop.is_set():
                break
            results.append(transcribe(png, key))
        except (OSError, ValueError, RuntimeError):
            warning = f"第 {i} / {total} 张识别失败，已停止上传。本张及后续内容改用本地 OCR。"
            tell(warning)
            break
    return BatchTranscript(preview, results) if results else None, warning


def run_job(job, phone, stop, emit, writer=None, *, approve_image=None, approve_group=None):
    """Emit (event, group name, detail) to the UI, without logging chat text."""
    if writer is None:
        from report import write_report

        writer = write_report
    if job.deepseek and not callable(approve_image if job.current_only else approve_group):
        raise ValueError("云端识别需要预览和确认。")
    model = phone.connect()
    emit("device", "", model)
    if stop.is_set():
        emit("end", "", "已停止")
        return
    if job.current_only:
        group, image = phone.current_group()
        options = {}
        if job.deepseek:
            from deepseek_vision import transcribe
            from report import CHAT_BOX

            preview = io.BytesIO()
            image.crop(CHAT_BOX).save(preview, format="PNG")
            png = preview.getvalue()
            key = approve_image(png)
            if not key or stop.is_set():
                emit("cancelled", "", "已取消，没有上传截图。")
                return
            emit("upload", "", "正在使用 DeepSeek Flash 识别已确认的截图…")
            options["cloud_items"] = transcribe(png, key)
        if stop.is_set():
            raise InterruptedError
        folder = new_batch(job.destination)
        pages = []
        with tempfile.TemporaryDirectory(dir=folder, prefix=".pages-") as scratch:
            add_page(image, 0, Path(scratch), pages)
            report = writer(folder, group, pages, "仅采集当前可见的一屏", lambda _: None, **options)
        emit("folder", "", str(folder))
        emit("snapshot", "", f"共 {report['rows']} 条记录，其中 {report['texts']} 条文字消息")
        return report
    folder = new_batch(job.destination)
    emit("folder", "", str(folder))
    for i, group in enumerate(job.groups, start=1):
        if stop.is_set():
            break

        def tell(msg, group=group):
            emit("progress", group, msg)

        pages = []
        part = False
        problem = ""
        result_folder = group_dir(folder, i, group)
        try:
            temp = Path(tempfile.mkdtemp(dir=folder, prefix=".pages-"))
            try:
                try:
                    reason = collect(phone, group, job.limit, temp, pages, stop, tell)
                except Exception as exc:
                    if not pages:
                        raise
                    part = True
                    problem = explain(exc)
                    reason = f"{problem.rstrip('。')}。已导出此前对齐的 {len(pages)} 屏。"
                tell(f"正在整理 {len(pages)} 屏")
                result_folder.mkdir(mode=0o700)
                options = {}
                if job.deepseek and not stop.is_set():
                    transcript, warning = _transcribe_group(
                        group, pages, temp, stop, tell, approve_group
                    )
                    if transcript:
                        options["cloud_batch"] = transcript
                    if warning:
                        reason = f"{reason.rstrip('。')}。{warning}"
                        emit("fallback", group, warning)
                if options:
                    tell("正在生成 Excel、Markdown 和对照截图")
                report = writer(result_folder, group, pages, reason, tell, **options)
            except Exception as exc:
                if not pages:
                    shutil.rmtree(temp, ignore_errors=True)
                    raise
                # A failed export should still leave recoverable frames.
                evidence = folder / f"{i:02d} 待整理截图"
                try:
                    temp.rename(evidence)
                except OSError:
                    evidence = temp
                raise RuntimeError(
                    f"生成文件失败，原始页面在 {evidence.name}。{explain(exc)}"
                ) from exc
            else:
                shutil.rmtree(temp, ignore_errors=True)
            if part:
                emit("partial", group, f"{len(pages)} 屏 · {problem}")
            else:
                emit("saved", group, f"{len(pages)} 屏 · {report['rows']} 条")
        except InterruptedError:
            emit("stopped", group, "已停止")
        except Exception as exc:
            emit("error", group, explain(exc))
    emit("end", "", "已停止" if stop.is_set() else "任务结束")
