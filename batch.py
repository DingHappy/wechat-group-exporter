"""Run each selected group on a single connected phone, in display order."""

import io
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from capture import AlignmentError, add_page, collect
from phone import GroupNeedsReview


@dataclass(frozen=True)
class Job:
    groups: tuple[str, ...]
    destination: Path
    limit: int = 0
    current_only: bool = False
    deepseek: bool = False
    today_only: bool = False
    download_photos: bool = False
    # On an explicit retry, keep the full first-pass list for ambiguous titles.
    review_targets: tuple[str, ...] = ()
    merge_history: bool = False


def split_names(text):
    # A real group name may contain commas or spaces.
    return list(dict.fromkeys(s.strip() for s in text.splitlines() if s.strip()))


def adb_location():
    if os.name == "nt":
        from windows_runtime import bundled_adb

        bundled = bundled_adb()
        if bundled:
            return bundled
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


def _photo_summary(report):
    if "photos" not in report:
        return ""
    note = report.get("photo_note")
    return (f" · 聊天图片 {report['photos']} 张，尝试 {report['attempts']} 张"
            + (f" · {note}" if note else ""))


def run_job(job, phone, stop, emit, writer=None, *, approve_image=None, approve_group=None):
    """Emit (event, group name, detail) to the UI, without logging chat text."""
    if job.download_photos:
        from chat_photos import PhotoCollector
    if writer is None:
        from report import write_report

        writer = write_report
    if job.deepseek and not callable(approve_image if job.current_only else approve_group):
        raise ValueError("云端识别需要预览和确认。")
    if job.review_targets and (job.current_only or not set(job.groups) <= set(job.review_targets)):
        raise ValueError("补导范围超出原群聊清单。")
    phone.batch_targets = job.review_targets or job.groups
    phone.manual_retry = bool(job.review_targets)
    model = phone.connect()
    emit("device", "", model)
    if stop.is_set():
        emit("end", "", "已停止")
        return
    if job.today_only:
        from day_filter import DayFilter
        from report import Recognizer

        day = phone.local_date()
        reader = Recognizer()
        emit("progress_day", "", f"按手机日期 {day} 筛选微信时间标记")
    if job.current_only:
        group, image = phone.current_group()
        reason = "仅采集当前可见的一屏"
        if job.today_only:
            window = DayFilter(reader)
            window.observe(image, 0)
            if day != phone.local_date():
                raise RuntimeError("采集跨过午夜，请重新导出当日记录。")
            image = window.crop(image)
            if image is None:
                emit("no_today", "", "当前屏未识别到当日时间，未导出。可用「开始导出」向前查找。")
                return
            reason = f"仅当日（{day}），从当前屏首个可辨认的时间标记开始"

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
            if job.download_photos:
                photos = PhotoCollector(phone, Path(scratch), lambda msg: emit("photo", "", msg))
                try:
                    photos.visit(image)
                except InterruptedError:
                    raise
                except (RuntimeError, OSError) as exc:
                    reason += "。图片下载中断，已保留当前屏截图。"
                    emit("fallback", group, explain(exc))
                options["photos"] = photos
            report = writer(folder, group, pages, reason, lambda _: None, **options)
        emit("folder", "", str(folder))
        emit("snapshot", "", f"共 {report['rows']} 条记录，其中 {report['texts']} 条文字消息"
             + _photo_summary(report))
        return report
    previous = {}
    scope = ""
    if job.merge_history:
        from chat_history import find_previous

        if job.today_only:
            scope = f"仅当日（{day}）"
        else:
            try:
                day = phone.local_date()
                scope = f"{'最近采集' if job.limit else '全部采集'}（{day}）"
            except (RuntimeError, OSError):
                emit("progress_day", "", "无法核对手机日期，本次独立保存。")
        if scope:
            previous = find_previous(job.destination, job.groups, scope)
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
            # Unfiltered day-boundary frames stay in private temporary storage.
            temp = Path(tempfile.mkdtemp(dir=None if job.today_only else folder, prefix=".pages-"))
            try:
                window = DayFilter(reader) if job.today_only else None
                capture_options = {}
                if job.download_photos:
                    capture_options["photos"] = PhotoCollector(phone, temp, tell)
                if window:
                    tell("正在向前查找当日首条时间标记")
                    capture_options["day_filter"] = window
                reanchor = None
                try:
                    reason = collect(phone, group, 0 if window else job.limit, temp, pages,
                                     stop, tell, **capture_options)
                except Exception as exc:
                    if not pages:
                        raise
                    part = True
                    problem = explain(exc)
                    reason = f"{problem.rstrip('。')}。已导出此前对齐的 {len(pages)} 屏。"
                    if window and job.download_photos and isinstance(exc, AlignmentError):
                        # Keep the last verified position before day masking.
                        from PIL import Image
                        with Image.open(pages[-1][0]) as last:
                            reanchor = last.copy()
                if window:
                    if not stop.is_set() and phone.local_date() != day:
                        raise RuntimeError("手机日期已改变，请重新导出当日记录。")
                    pages = window.restrict(pages)
                    if not pages:
                        shutil.rmtree(temp, ignore_errors=True)
                        if part:
                            emit("stopped" if stop.is_set() else "error", group, problem)
                        else:
                            emit("empty", group, "未识别到当日消息，已跳过")
                        continue
                    if job.download_photos and not stop.is_set() and (not part or reanchor is not None):
                        try:
                            capture_options["photos"].revisit(pages, window, reanchor=reanchor)
                        except (RuntimeError, OSError) as exc:
                            part = True
                            problem = explain(exc)
                            reason += f"补存图片中断，已保留消息截图。{problem}"
                        if not stop.is_set() and phone.local_date() != day:
                            raise RuntimeError("手机日期已改变，请重新导出当日记录。")
                    reason = f"仅当日（{day}），从首个可辨认的当日时间标记开始。{reason}"
                tell(f"正在整理 {len(pages)} 屏")
                if scope and not window:
                    try:
                        if phone.local_date() == day:
                            reason = f"{scope}。{reason}"
                        else:
                            previous.pop(group, None)
                    except (RuntimeError, OSError):
                        previous.pop(group, None)
                if part or stop.is_set():
                    reason += " 本次部分保存。"
                    previous.pop(group, None)
                options = {}
                if job.download_photos:
                    options["photos"] = capture_options["photos"]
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
                if group in previous and not stop.is_set():
                    from history_merge import save_with_history

                    report = save_with_history(
                        result_folder, previous[group], group, scope,
                        lambda path: writer(path, group, pages, reason, tell, **options), tell,
                    )
                else:
                    result_folder.mkdir(mode=0o700)
                    report = writer(result_folder, group, pages, reason, tell, **options)
            except Exception as exc:
                if job.today_only or not pages:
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
            if job.download_photos and "photos" in report:
                emit("photo_result", group, _photo_summary(report).removeprefix(" · "))
            if part:
                emit("partial", group, f"{len(pages)} 屏 · {problem}" + _photo_summary(report))
            elif report.get("duplicate"):
                emit("duplicate", group, f"无新增 · 跳过 {report['rows']} 条重复消息")
            elif "added" in report:
                change = f"新增 {report['added']} 条" if report["added"] else "已补充图片"
                emit("saved", group, f"{change} · 合计 {report['rows']} 条"
                     + _photo_summary(report))
            else:
                prefix = "历史不完整，独立保存" if report.get("merge_warning") else f"{len(pages)} 屏"
                emit("saved", group, f"{prefix} · {report['rows']} 条" + _photo_summary(report))
        except InterruptedError:
            emit("stopped", group, "已停止")
        except GroupNeedsReview as exc:
            if stop.is_set():
                emit("stopped", group, "已停止")
            elif job.review_targets or len(job.groups) > 1:
                emit("deferred", group, explain(exc))
            else:
                emit("error", group, explain(exc))
        except Exception as exc:
            emit("error", group, explain(exc))
    if not any(folder.iterdir()):
        folder.rmdir()
    emit("end", "", "已停止" if stop.is_set() else "任务结束")
