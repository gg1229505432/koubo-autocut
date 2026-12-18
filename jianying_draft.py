"""剪映草稿导出。所有时间均为整数微秒，原片仅在本机按文件顺序流式复制。"""
from __future__ import annotations

import json
import math
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import uuid
from pathlib import Path

MAC = sys.platform == "darwin"
WIN = sys.platform == "win32"
DEFAULT_ROOT = ((Path(os.getenv("LOCALAPPDATA", str(Path.home()))) if WIN else Path.home() / "Movies")
                / "JianyingPro/User Data/Projects/com.lveditor.draft")
EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".mts", ".m2ts", ".mxf", ".flv", ".ts", ".mpg", ".mpeg"}
US = 1_000_000
_LOCK = threading.Lock()
_PENDING = {}
_MANIFEST_MAX = 8 * 1024 * 1024

def uid():
    return str(uuid.uuid4()).upper()

def norm(name):
    return unicodedata.normalize("NFC", name).casefold()

def safe_name(name, video=False):
    if not isinstance(name, str) or not name.strip() or name in (".", "..") or name.startswith("."):
        raise ValueError("请填写有效的" + ("视频文件名" if video else "草稿名称"))
    if re.search(r'[\\/:*?"<>|\x00-\x1f]', name) or name.endswith((" ", ".")):
        raise ValueError(f"只允许文件名，不要填写路径或特殊字符「{name}」")
    if len(name.encode("utf-8")) > (250 if video else 160):
        raise ValueError("文件名或草稿名过长，请缩短后重试")
    if video and Path(name).suffix.lower() not in EXTS:
        raise ValueError(f"请填写带视频扩展名的文件名「{name}」")
    return name


def binary(name):
    found = shutil.which(name)
    if found:
        return found
    for prefix in ("/opt/homebrew/bin", "/usr/local/bin"):
        path = Path(prefix) / name
        if path.is_file():
            return str(path)
    return None


def documents(data, target):
    now = time.time_ns() // 1000
    project = uid()
    platform_info = dict(os="windows" if WIN else "mac", app_id=3704, app_source="lv",
                         app_version="5.9.0", os_version=platform.mac_ver()[0] if MAC else "")
    width, height = data["canvas"]
    free_layers = data.get("free_layers", False)
    track_list = [dict(id=uid(), type="video", attribute=0, flag=0, is_default_name=False,
                       name="主轨道" if i == 0 else f"视频 {i+1}", segments=[])
                  for i in range(data["tracks"])]
    groups = """ai_translates audio_balances audio_effects audio_fades audio_track_indexes audios beats
        canvases chromas common_mask color_curves digital_humans drafts effects flowers green_screens
        handwrites hsl images log_color_wheels loudnesses manual_deformations masks material_animations
        material_colors multi_language_refs placeholders plugin_effects primary_color_wheels
        realtime_denoises shapes smart_crops smart_relights sound_channel_mappings speeds stickers
        tail_leaders text_templates texts time_marks transitions video_effects video_trackings videos
        vocal_beautifys vocal_separations""".split()
    mats = {g: [] for g in groups}
    local_ids, records = {}, []
    crop = {corner + "_" + axis: float(int(positive))
            for corner in ("upper_left", "upper_right", "lower_left", "lower_right")
            for axis, positive in (("x", "right" in corner), ("y", "lower" in corner))}
    for source, info in data["media"].items():
        media_id, local_id = uid(), uid()
        local_ids[source] = media_id
        path = (target / "Resources" / source.name).as_posix()
        dims = dict(duration=info["duration"], height=info["height"], width=info["width"])
        mats["videos"].append(dict(**dims, id=media_id, type="video", path=path, media_path="",
            category_name="local", category_id="", material_name=source.name, check_flag=63487,
            material_id=media_id, local_material_id=local_id, audio_fade=None, crop=crop,
            crop_ratio="free", crop_scale=1.0))
        records.append(dict(**dims, id=local_id, file_Path=path, extra_info=source.name,
            metetype="video", type=0, create_time=now//US, import_time=now//US, import_time_ms=now,
            item_source=1, md5="", roughcut_time_range=dict(start=-1, duration=-1),
            sub_time_range=dict(start=-1, duration=-1)))
    for order, item in enumerate(data["clips"]):
        # 排片按轨道定层级，晚插入的片段复用低轨时仍在高轨下方。
        lane = item["lane"]
        speed_id = uid()
        mats["speeds"].append(dict(id=speed_id, type="speed", mode=0, speed=1.0, curve_speed=None))
        transform = dict(alpha=1.0, rotation=0.0, scale=dict(x=1.0, y=1.0),
                         flip=dict(horizontal=False, vertical=False), transform=dict(x=0.0, y=0.0))
        segment = dict(id=uid(), material_id=local_ids[item["path"]], extra_material_refs=[speed_id],
            target_timerange=dict(start=item["start"], duration=item["duration"]),
            source_timerange=dict(start=item["source"], duration=item["duration"]),
            render_index=lane if free_layers else order, track_render_index=lane if free_layers else 0,
            track_attribute=0, volume=item["volume"],
            last_nonzero_volume=1.0, speed=1.0, reverse=False, visible=True, is_tone_modify=False,
            clip=transform, uniform_scale=dict(on=True, value=1.0),
            hdr_settings=dict(intensity=1.0, mode=1, nits=1000), common_keyframes=[], keyframe_refs=[],
            enable_adjust=True, enable_color_curves=True, enable_lut=True, enable_color_wheels=True,
            enable_smart_color_adjust=False, enable_color_match_adjust=False, enable_color_correct_adjust=False)
        track_list[lane]["segments"].append(segment)
    config = dict(maintrack_adsorb=data.get("maintrack_adsorb", True), video_mute=False, material_save_mode=0,
        adjust_max_index=1, combination_max_index=1, original_sound_last_index=1, record_audio_last_index=1,
        extract_audio_last_index=1, sticker_max_index=1, export_range=None, attachment_info=[],
        multi_language_current="none", multi_language_main="none", multi_language_mode="none",
        multi_language_list=[], lyrics_recognition_id="", lyrics_sync=True, lyrics_taskinfo=[],
        subtitle_recognition_id="", subtitle_sync=True, subtitle_taskinfo=[], subtitle_keywords_config=None,
        system_font_list=[], zoom_info_params=None)
    content = dict(id=project, name=target.name, duration=data["duration"], fps=float(data["fps"]),
        canvas_config=dict(width=width, height=height, ratio="original"),
        materials=mats, tracks=track_list, config=config, platform=platform_info, last_modified_platform=platform_info,
        version=360000, new_version="110.0.0", color_space=0, create_time=0, update_time=0,
        free_render_index_mode_on=free_layers, render_index_track_mode_on=free_layers, group_container=None,
        keyframe_graph_list=[], keyframes={k: [] for k in "adjusts audios effects filters handwrites stickers texts videos".split()},
        mutable_config=None, cover=None, retouch_cover=None, relationships=[], extra_info=None,
        static_cover_image_path="", source="default", time_marks=timeline_notes(data))
    entry_file = "draft_content.json" if WIN else "draft_info.json"
    entry = dict(draft_name=target.name, draft_id=project, draft_root_path=target.parent.as_posix(),
        draft_fold_path=target.as_posix(), draft_cover=(target / "draft_cover.jpg").as_posix(),
        draft_json_file=(target / entry_file).as_posix(), draft_new_version="", draft_type="",
        draft_timeline_materials_size=data["size"], tm_duration=data["duration"], tm_draft_create=now,
        tm_draft_modified=now, tm_draft_removed=0, streaming_edit_draft_ready=True,
        tm_draft_cloud_modified=0, tm_draft_cloud_entry_id=-1, tm_draft_cloud_parent_entry_id=-1,
        tm_draft_cloud_space_id=-1, tm_draft_cloud_user_id=-1, tm_draft_cloud_completed="",
        cloud_draft_sync=False, cloud_draft_cover=False, draft_cloud_last_action_download=False,
        draft_cloud_purchase_info="", draft_cloud_template_id="", draft_cloud_tutorial_info="",
        draft_cloud_videocut_purchase_info="", draft_is_ai_shorts=False, draft_is_cloud_temp_draft=False,
        draft_is_infinite_canvas_draft=False, draft_is_invisible=False, draft_is_pippit_draft=False,
        draft_is_web_article_video=False, draft_web_article_video_enter_from="", pippit_avatar_url="",
        pippit_extra_info="", pippit_id="", pippit_user_name="")
    meta = dict(entry)
    meta.update(draft_cover="draft_cover.jpg", draft_timeline_materials_size_=data["size"],
        draft_materials=[dict(type=i, value=records if i == 0 else []) for i in (0, 1, 2, 3, 6, 7, 8)],
        draft_materials_copied_info=[], draft_removable_storage_device="", draft_segment_extra_info=[],
        draft_category="", draft_is_from_deeplink=False, draft_is_from_shoot=False,
        draft_deeplink_url="", draft_enterprise_info={}, draft_is_ai_packaging_used=False)
    return content, meta, entry

def dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")

def check_closed():
    # 只检查，不启动或强制退出剪映。
    unknown = "无法确认剪映是否已关闭，请从终端启动或选择独立文件夹。"
    if MAC:
        p = subprocess.run(["/usr/bin/pgrep", "-if",
                            r"/(VideoFusion-macOS|JianyingPro|剪映专业版)\.app/Contents/MacOS/(VideoFusion-macOS|JianyingPro|剪映专业版)( |$)"],
                           capture_output=True)
        if p.returncode not in (0, 1):
            raise ValueError(unknown)
        running = p.returncode == 0
    elif WIN:
        p = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True)
        if p.returncode:
            raise ValueError(unknown)
        running = b'jianyingpro.exe' in p.stdout.lower()
    else:
        raise ValueError("直接写入剪映需要 macOS 或 Windows。也可以选择独立文件夹。")
    if running:
        raise ValueError("剪映仍在运行。请保存工作并完全退出剪映（Mac 按 ⌘Q），再重试。")

# 懒人包自带的 Python 没有 tkinter，用系统自带的 PowerShell 弹目录选择框。
# 提示文字走环境变量，不拼进命令；置顶的空窗口让选择框不被浏览器挡住。
PICK_WINDOWS = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
Add-Type -AssemblyName System.Windows.Forms
$owner = New-Object System.Windows.Forms.Form -Property @{TopMost = $true; ShowInTaskbar = $false}
$box = New-Object System.Windows.Forms.FolderBrowserDialog
$box.Description = $env:KOUBO_PICK_MESSAGE
if ($env:KOUBO_PICK_TEST) { [Console]::Write($env:KOUBO_PICK_MESSAGE); exit 0 }
if ($box.ShowDialog($owner) -eq 'OK') { [Console]::Write($box.SelectedPath) }
$owner.Dispose()
"""

def choose_folder_windows(message, test=False):
    env = dict(os.environ, KOUBO_PICK_MESSAGE=message)
    env.pop("KOUBO_PICK_TEST", None)
    if test:                            # 自测用：走完整条路，只是不弹窗
        env["KOUBO_PICK_TEST"] = "1"
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-Command", PICK_WINDOWS],
                           capture_output=True, env=env)
    except OSError as exc:
        raise ValueError("系统无法打开目录选择器") from exc
    if p.returncode:
        raise ValueError("系统无法打开目录选择器")
    return p.stdout.decode("utf-8").strip("\ufeff\r\n")

def choose_folder(message):
    if MAC:
        # 提示文字是固定的，文件名和 JSON 均不作为 AppleScript 执行。
        p = subprocess.run(["/usr/bin/osascript", "-e", "on run argv",
                            "-e", "return POSIX path of (choose folder with prompt (item 1 of argv))",
                            "-e", "end run", message], capture_output=True)
        result = p.stdout.decode("utf-8").rstrip("\r\n")
        if p.returncode and b"-128" not in p.stderr:
            raise ValueError("系统无法打开目录选择器，请检查文件夹访问权限")
    elif WIN:
        result = choose_folder_windows(message)
    else:
        try:
            import tkinter as tk
            from tkinter.filedialog import askdirectory
            app = tk.Tk()
            app.withdraw()
            try:
                result = askdirectory(title=message, mustexist=True)
            finally:
                app.destroy()
        except Exception as exc:
            raise ValueError("请安装 tkinter，或直接使用命令行参数指定文件夹") from exc
    if not result:
        raise ValueError("已取消选择")
    return Path(result).resolve(strict=True)

def get_index(root):
    path = root / "root_meta_info.json"
    if not path.is_file() or path.is_symlink():
        raise ValueError("该位置缺少剪映首页索引。请先在剪映中新建并保存一个草稿，退出后再选择设置里的草稿根目录。")
    raw = path.read_bytes()
    try:
        idx = json.loads(raw)
        if not isinstance(idx, dict) or not isinstance(idx.get("all_draft_store"), list):
            raise ValueError()
        if any(not isinstance(i, dict) for i in idx["all_draft_store"]):
            raise ValueError()
        if "draft_ids" in idx and type(idx["draft_ids"]) is not int:
            raise ValueError()
        hint = idx.get("root_path")
        if hint and Path(hint).expanduser().resolve() != root:
            raise ValueError()
    except (ValueError, TypeError, OSError) as exc:
        raise ValueError("剪映索引格式或目录与预期不符，已停止写入。可选「独立目录」生成一份草稿。") from exc
    return path, raw, idx

def register(root, original, doc, entry):
    ipath = root / "root_meta_info.json"
    doc["all_draft_store"].insert(0, entry)
    # 保留原索引的计数器和未知字段，不复用任何现有项目 ID。
    key = time.strftime("%Y%m%d_%H%M%S") + "_" + uid()[:8]
    backup = root / ("root_meta_info.json." + key + ".bak")
    temp = root / (".index_" + key + ".tmp")
    try:
        with temp.open("xb") as h:
            h.write(dump(doc))
            h.flush()
            os.fsync(h.fileno())
        with backup.open("xb") as h:
            h.write(original)
            h.flush()
            os.fsync(h.fileno())
        check_closed()
        if ipath.is_symlink() or ipath.read_bytes() != original:
            raise ValueError("剪映索引在生成期间发生变化，已取消注册，请完全退出剪映后重试")
        os.replace(temp, ipath)
    finally:
        temp.unlink(missing_ok=True)
    return str(backup)

def number(value, lo, hi):
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError("素材参数或剪辑区间无效，请重新导入视频。")
    return value


def clean_label(value):
    if not isinstance(value, str):
        raise ValueError("标记内容应为文字。")
    text = " ".join(value.replace("\0", "").split())
    if not text:
        raise ValueError("标记缺少内容或原因。")
    return text


def read_notes(notes, clips, duration):
    if not isinstance(notes, list) or len(notes) > len(clips)+1:
        raise ValueError("废片标记数量不符合切点数量。")
    legal = {s["start"] for s in clips} | {duration}
    result = []
    for group in notes:
        if not isinstance(group, dict):
            raise ValueError("废片标记格式无效。")
        at = number(group.get("at"), 0, duration)
        rows = group.get("items")
        if at not in legal or (result and at <= result[-1]["at"]):
            raise ValueError("废片标记必须按顺序对准成片切点。")
        if not isinstance(rows, list) or not rows:
            raise ValueError("废片标记缺少删句。")
        items = []
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("废片条目格式无效。")
            a = number(row.get("from"), 0, 365*86400*US)
            b = number(row.get("to"), a+1, 365*86400*US)
            items.append(dict(source=clean_label(row.get("source")), a=a, b=b,
                              text=clean_label(row.get("text")), reason=clean_label(row.get("reason"))))
        result.append(dict(at=at, items=items))
    return result


def short_label(text, limit):
    return text if len(text) <= limit else text[:limit-1] + "…"


def note_title(i, mark, duration):
    rows = mark["items"]
    prefix = "片头" if mark["at"] == 0 else "片尾" if mark["at"] == duration else ""
    text = " / ".join(row["text"] for row in rows)
    reasons = []
    for row in rows:
        reason = row["reason"]
        if reason.startswith(("后面重说了", "后面几句里又说了一遍")) or "处重录了" in reason:
            reason = "后面重录"
        elif reason.startswith("说了半句又停下"):
            reason = "半句重说"
        elif reason.startswith("夹在重说中间"):
            reason = "重复口误"
        elif reason == "导入的 JSON 里删掉":
            reason = "按剪辑清单删除"
        if reason not in reasons:
            reasons.append(reason)
    return f"#{i:02d} {prefix}删「{short_label(text, 34)}」 · {short_label(' / '.join(reasons), 22)}"


def timeline_notes(data):
    if not data.get("notes"):
        return None
    marks = []
    for i, mark in enumerate(data["notes"], 1):
        at = mark["at"]
        if at == data["duration"]:
            # 片尾没有下一段，落在最后一帧内，避免标记消失在时间轴之外。
            tail = data["clips"][-1]
            at -= max(1, min(round(US/data["fps"]), tail["duration"]//2))
        marks.append(dict(id=uid(), title=note_title(i, mark, data["duration"]),
                          color="#ff3b30", time_range=dict(start=at, duration=0)))
    return dict(id=uid(), mark_items=marks)


def timecode(us):
    seconds, ms = divmod(us // 1000, 1000)
    minutes, sec = divmod(seconds, 60)
    hour, minute = divmod(minutes, 60)
    return f"{hour:02d}:{minute:02d}:{sec:02d}.{ms:03d}"


def note_report(data):
    lines = ["废片标记", "红标编号对应粗剪接缝。每行的原片时间从该文件的开头计算。"]
    for i, mark in enumerate(data["notes"], 1):
        lines.extend(["", f"#{i:02d}  粗剪 {timecode(mark['at'])}"])
        for row in mark["items"]:
            lines.append(f"  {row['source']}  {timecode(row['a'])} – {timecode(row['b'])}")
            lines.append(f"  删「{row['text']}」 · {row['reason']}")
    return "\n".join(lines) + "\n"



def plan(manifest):
    if not isinstance(manifest, dict) or manifest.get("format") not in ("koubo-jianying/1", "koubo-jianying/2"):
        raise ValueError("剪辑清单版本不符，请刷新网页。")
    name = safe_name(manifest.get("name"))
    media, blocks = manifest.get("media"), manifest.get("blocks")
    if not isinstance(media, list) or not 1 <= len(media) <= 1000:
        raise ValueError("缺少原视频或视频数量过多。")
    if not isinstance(blocks, list) or not 1 <= len(blocks) <= 50000:
        raise ValueError("没有保留片段或切点数量过多。")
    sources, total_size, used = [], 0, set()
    for item in media:
        if not isinstance(item, dict):
            raise ValueError("无法读取视频信息。")
        filename = safe_name(item.get("name"), True)
        if WIN and Path(filename).is_reserved():
            raise ValueError("请更换视频文件名。")
        original = Path(filename)
        n = 1
        while norm(filename) in used:
            n += 1
            filename = safe_name(f"{original.stem} ({n}){original.suffix}", True)
        used.add(norm(filename))
        info = dict(size=number(item.get("size"), 1, 2**50),
                    duration=number(item.get("duration"), 1, 365*86400*US),
                    width=number(item.get("width"), 1, 65536),
                    height=number(item.get("height"), 1, 65536))
        total_size += info["size"]
        sources.append((Path(filename), info))
    clips, cursor, indices = [], 0, set()
    for row in blocks:
        if not isinstance(row, list) or len(row) != 3:
            raise ValueError("切点格式错误。")
        k = number(row[0], 0, len(sources)-1)
        path, info = sources[k]
        a = number(row[1], 0, info["duration"]-1)
        z = number(row[2], a+1, info["duration"])
        # 不合并相邻片段，逐个保留剪刀位置。
        clips.append(dict(path=path, source=a, start=cursor, duration=z-a, lane=0, volume=1.0))
        cursor += z-a
        indices.add(k)
    if len(indices) != len(sources):
        raise ValueError("素材与清单不匹配。")
    fps = manifest.get("fps")
    if type(fps) not in (int, float) or not math.isfinite(fps) or not 1 <= fps <= 240:
        raise ValueError("帧率无效。")
    srt = manifest.get("srt", "")
    if not isinstance(srt, str) or "\0" in srt:
        raise ValueError("字幕格式错误。")
    notes = read_notes(manifest.get("notes", []), clips, cursor)
    first = sources[blocks[0][0]][1]
    return dict(name=name, tracks=1, duration=cursor, media=dict(sources), size=total_size,
                clips=clips, notes=notes, fps=fps, canvas=(first["width"], first["height"]), srt=srt)


def cover(path, at):
    exe = binary("ffmpeg")
    if not exe:
        return b""
    try:
        return subprocess.run([exe, "-v", "error", "-nostdin", "-protocol_whitelist", "file",
                               "-ss", str(at / US), "-i", str(path), "-frames:v", "1",
                               "-vf", "scale=720:720:force_original_aspect_ratio=decrease",
                               "-c:v", "mjpeg", "-f", "image2pipe", "-"],
                              capture_output=True, check=True, timeout=12).stdout
    except (OSError, subprocess.SubprocessError):
        return b""


def file_signature(p):
    s = p.stat()
    return s.st_size, s.st_mtime_ns, s.st_ino


def copy_exact(src, dest, size):
    with dest.open("xb") as out:
        while size:
            part = src.read(min(size, 2**20))
            if not part:
                raise ValueError("复制中断。请检查原视频是否还在，重新导出。")
            out.write(part)
            size -= len(part)


def check_target(root, publish, size):
    if publish:
        check_closed()
        _, original, index = get_index(root)
    else:
        if any((x / "root_meta_info.json").exists() or x == DEFAULT_ROOT.resolve()
               for x in (root, *root.parents)):
            raise ValueError("独立目录请选在剪映草稿库之外。")
        original, index = None, {"all_draft_store": []}
    if shutil.disk_usage(root).free < size + 32_000_000:
        raise ValueError("空间不足，复制完整原片需要更多可用空间。")
    return original, index


def build(data, root, publish, stream):
    root = Path(root).resolve(strict=True)
    original, index = check_target(root, publish, data["size"])
    taken = {norm(str(e.get("draft_name", ""))) for e in index["all_draft_store"]}
    name = data["name"]
    target, n = root / name, 1
    while os.path.lexists(target) or norm(target.name) in taken:
        n += 1
        target = root / f"{name} ({n})"
    backup = None
    with tempfile.TemporaryDirectory(prefix=".koubo-", dir=root) as td:
        stage = Path(td) / "new"
        folder = stage / "Resources"
        folder.mkdir(parents=True)
        for p, info in data["media"].items():
            dest = folder / p.name
            if p not in data.get("local_files", {}):
                copy_exact(stream, dest, info["size"])
                continue
            # 排片素材来自本机目录，口播原片仍从浏览器按清单顺序读取。
            src, signature = data["local_files"][p]
            if src.is_symlink() or file_signature(src) != signature:
                raise ValueError(f"素材已变化，请重新选择「{p.name}」")
            with src.open("rb") as video:
                copy_exact(video, dest, info["size"])
            if file_signature(src) != signature:
                raise ValueError(f"复制时素材发生变化，请重新选择「{p.name}」")
        first = data["clips"][0]
        pic = cover(folder / first["path"].name, first["source"])
        if pic:
            (stage / "draft_cover.jpg").write_bytes(pic)
        content, meta, entry = documents(data, target)
        payload = dump(content)
        for filename in ("draft_info.json", "draft_content.json"):
            (stage / filename).write_bytes(payload)
        (stage / "draft_meta_info.json").write_bytes(dump(meta))
        if data.get("notes"):
            (stage / "废片标记.txt").write_text(note_report(data), encoding="utf-8-sig")
        if data["srt"]:
            (stage / "剪后字幕.srt").write_text(data["srt"], encoding="utf-8-sig")
        if publish:
            check_closed()
        if os.path.lexists(target):
            raise ValueError("同名草稿刚被创建，请重试。")
        stage.rename(target)
        if publish:
            try:
                backup = register(root, original, index, entry)
            except Exception:
                if (target / "draft_info.json").read_bytes() == payload and (root / "root_meta_info.json").read_bytes() == original:
                    target.rename(stage)
                    raise
                raise ValueError(f"首页索引有变化，未覆盖。独立草稿已保留在 {target}，请先检查。")
    return dict(name=target.name, path=str(target), published=publish, count=len(data["clips"]),
                duration=data["duration"], tracks=data["tracks"], backup=backup, subtitles=bool(data["srt"]), markCount=len(data["notes"]))


def prepare_export(data, root, publish):
    """两个页面共用的导出队列，调用方持有导出锁。"""
    now = time.monotonic()
    for key in list(_PENDING):
        if _PENDING[key][0] < now:
            del _PENDING[key]
    if len(_PENDING) >= 8:
        raise ValueError("等待写入的草稿过多，请稍后重试。")
    check_target(root, publish, data["size"])
    token = secrets.token_urlsafe(24)
    _PENDING[token] = (now+300, data, root, publish)
    return {"token": token, "markCount": len(data["notes"])}


def export_timeline(data, root, publish):
    if not _LOCK.acquire(blocking=False):
        raise ValueError("另一个草稿正在导出，请稍后再试。")
    try:
        if data["upload_size"]:
            return prepare_export(data, root, publish)
        return build(data, root, publish, None)
    finally:
        _LOCK.release()


def process(action, headers, stream):
    size = int(headers.get("Content-Length", "0"))
    if action == "prepare":
        if not 0 < size <= _MANIFEST_MAX:
            raise ValueError("清单过大或有太多请求，请稍后重试。")
        body = json.loads(stream.read(size))
        data = plan(body)
        mode = body.get("mode")
        if mode == "default":
            root = DEFAULT_ROOT.resolve()
        elif mode in ("custom", "folder"):
            root = choose_folder("选择含 root_meta_info.json 的剪映草稿库" if mode == "custom" else "选择独立草稿的保存位置")
        else:
            raise ValueError("请选择导出位置。")
        publish = mode != "folder"
        return prepare_export(data, root, publish)
    if action == "write":
        job = _PENDING.pop(headers.get("X-Koubo-Token", ""), None)
        if not job or job[0] < time.monotonic():
            raise ValueError("导出请求已过期，请重新导出。")
        _, data, root, publish = job
        if size != data.get("upload_size", data["size"]):
            raise ValueError("视频文件大小与清单不一致。")
        return build(data, root, publish, stream)
    raise ValueError("未知导出操作。")


def handle(handler, path, port):
    host = handler.headers.get("Host")
    if (host not in (f"127.0.0.1:{port}", f"localhost:{port}")
            or handler.headers.get("Origin") != "http://" + host
            or handler.headers.get("X-Koubo-Draft") != "1"):
        return handler._json(403, {"error": "请从本机口播剪辑页面导出。"})
    if not _LOCK.acquire(blocking=False):
        return handler._json(409, {"error": "另一个草稿正在导出，请稍后再试。"})
    try:
        result = process(path.rsplit("/", 1)[-1], handler.headers, handler.rfile)
    except (OSError, ValueError, UnicodeError, OverflowError, RecursionError) as exc:
        return handler._json(400, {"error": str(exc)})
    finally:
        _LOCK.release()
    return handler._json(200, result)

