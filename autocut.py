#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
口播自动剪辑：视频 + SRT 字幕 → 去掉重说的旧版本，只留最后一遍。

规则（从手剪成片里总结出来的，见 retake.py）
  1. 把整段口播看成一串字，在任意位置找"重新开口"：某处开头和前面某处一样，
     而且前面那一遍至少 75%（rt_cover）都被这一遍覆盖 → 前面那一遍是旧版本，删掉
     （包括说一半的残句、"把bug改把bug改名…"这种一句话里的重来）。只保留最后一遍。
     重说时多几个词、换几个词都没关系；隔了 90 秒以上才重录的，只删旧的那几句。
  2. 句子中间很短的重复（"工厂的工厂"、"负责兼容负责兼容"）是故意的，不删。
  3. 只念数字的试音（"1234567"）删掉。
  4. 下刀点：用本机 Whisper 得到每个字的时间，切在两个字之间最安静的地方；
     句子首尾贴着真实的声音，不切字、不切尾音。
  5. 字幕时间轴和视频对不上（剪映 1.1 倍速识别后导出的字幕）会自动换算。
  6. 没有字幕时自动用本机 Whisper 识别（asr.py），生成同名 .srt，下次直接复用。
  7. 紧凑：句间停顿超过 max_pause 秒的压短到 max_pause 秒（默认 0.3 秒，和手剪的紧凑版一样；0 = 不处理）。
  8. 支持多段视频：按文件名自然排序（2 在 10 前面）拼成一条再剪。字幕可以每段一个
     同名 .srt，也可以只给一个覆盖全部视频的 .srt（剪映里按顺序放好后识别导出的）。

用法
  python3 autocut.py                          # 交互模式，把文件拖进终端
  python3 autocut.py 视频.mp4 [字幕.srt]       # 字幕省略时找同名 .srt，没有就本机识别
  python3 autocut.py 1.mp4 2.mp4 3.mp4 [全部.srt]   # 多段合成一条
  python3 autocut.py 视频.mp4 --dry-run        # 只出报告，不渲染
  python3 autocut.py 视频.mp4 --review gpt     # 剪完让 AI 通读一遍：放回误删的排比句、删掉残句、改字幕错字（或 claude）
  python3 autocut.py 视频.mp4 --review gpt --script 稿子.txt   # 有录之前写的稿子：错字照稿子改，重说也判断得更准
  python3 autocut.py 视频.mp4 --speed 1.1      # 成片和字幕一起加速
  python3 autocut.py 视频.mp4 --loudness -14   # 把音量统一到 -14 LUFS，压住爆音
  python3 autocut.py 视频.mp4 --out 文件夹      # 成片放到别处，默认放在视频旁边
参数在同目录 config.json 里改。
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys

sys.dont_write_bytecode = True      # 不在程序文件夹里生成 __pycache__
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import plat  # noqa: E402
import review  # noqa: E402

plat.setup()                        # 找 ffmpeg（程序文件夹里的 bin/ 优先）、统一用 UTF-8

DEFAULT_CONFIG = {
    "rt_cover": 0.75,           # 旧的一遍至少有这么多被后面那遍覆盖，才算重说
    "rt_window": 90,            # 往前找多少秒内的旧版本；更远的只删整句几乎一样的
    "pad_head": 0.08,           # 每段保留内容前面留多少秒
    "pad_tail": 0.20,           # 每段保留内容后面留多少秒（保住尾音）
    "silence_snap": True,       # 下刀点吸附到静音
    "silence_db": "auto",       # 低于多少 dB 算静音；"auto" = 按每条视频的底噪自动定
    "silence_min": 0.12,        # 至少多长算一段静音
    "snap_max": 0.40,           # 最多挪多少秒去找静音
    "fade_ms": 15,              # 接缝处音频淡入淡出，防"咔哒"声
    "max_pause": 0.3,           # 句间停顿超过这么多秒就压到这么长（紧凑版）；0 = 不处理
    "asr_hotwords": "",         # 本机识别的提示词：专有名词、人名，提高识别准确率
    "align_with_asr": True,     # 用剪映字幕时，也用本机识别校准每个字的时间（下刀更准）
    "asr_model": "mlx-community/whisper-large-v3-turbo",
    "video_codec": "libx264",   # Mac 上想更快可改 "h264_videotoolbox"
    "crf": 18,                  # libx264 画质，越小越清晰
    "preset": "veryfast",
    "videotoolbox_bitrate": "12M",
    "audio_bitrate": "192k",
    "output_suffix": "_剪辑",
    "speed": 1.0,               # 成片加速几倍，字幕跟着变；1.1 = 剪映里的 1.1 倍速
    "loudness": 0,              # 成片统一到多响（LUFS），一般填 -14；0 = 保持原片音量
    "review": "",               # 剪完让 AI 复查："claude" / "gpt"，用本机登录的账号，只发文字；"" = 不用
}

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".flv", ".webm"}


# ---------------------------------------------------------------- 工具函数
def find_bin(name):
    p = shutil.which(name)
    if p:
        return p
    how = "双击「安装可选功能.bat」，或运行 winget install Gyan.FFmpeg" if plat.IS_WIN else "brew install ffmpeg"
    sys.exit(f"找不到 {name}。请先安装：{how}")


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            user = json.load(f)
        cfg.update({k: v for k, v in user.items() if not k.startswith("_")})
    return cfg


def read_text(path):
    for enc in ("utf-8-sig", "gb18030", "utf-16"):
        try:
            with open(path, encoding=enc) as f:
                return f.read()
        except UnicodeError:
            continue
    sys.exit(f"字幕文件编码读不出来：{path}")


def parse_ts(s):
    s = s.strip().replace(".", ",")
    h, m, rest = s.split(":")
    sec, ms = (rest.split(",") + ["0"])[:2]
    return int(h) * 3600 + int(m) * 60 + int(sec) + int(ms.ljust(3, "0")[:3]) / 1000


def fmt_ts(t):
    t = max(0.0, t)
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def parse_srt(path):
    segs = []
    blocks = re.split(r"\n\s*\n", read_text(path).replace("\r\n", "\n").strip())
    for b in blocks:
        lines = [l for l in b.strip().split("\n") if l.strip()]
        for i, l in enumerate(lines):
            if "-->" in l:
                a, z = l.split("-->")
                text = " ".join(lines[i + 1:]).strip()
                if text:
                    segs.append({"start": parse_ts(a), "end": parse_ts(z.split()[0]),
                                 "text": text})
                break
    segs.sort(key=lambda s: s["start"])
    return segs


sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import asr
except ImportError:
    asr = None
try:
    import numpy  # noqa: F401
except ImportError:
    sys.exit("缺少 numpy。" + ("双击「安装可选功能.bat」选 4" if plat.IS_WIN else "双击「安装可选功能.command」选 4") + "，或运行 pip install numpy")
import align
import retake


def asr_available():
    return bool(asr and asr.available())


# ---------------------------------------------------------------- 静音检测
def probe_duration(ffprobe, video):
    out = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=nw=1:nk=1", video],
                         capture_output=True, **plat.TEXT)
    return float(out.stdout.strip())


def detect_silence(ffmpeg, video, cfg):
    cmd = [ffmpeg, "-hide_banner", "-nostats", "-i", video, "-vn",
           "-af", f"silencedetect=noise={cfg['silence_db']}dB:d={cfg['silence_min']}",
           "-f", "null", "-"]
    err = subprocess.run(cmd, capture_output=True, **plat.TEXT).stderr
    sil, cur = [], None
    for line in err.splitlines():
        m = re.search(r"silence_start: ([\d.]+)", line)
        if m:
            cur = float(m.group(1))
        m = re.search(r"silence_end: ([\d.]+)", line)
        if m and cur is not None:
            sil.append((cur, float(m.group(1))))
            cur = None
    if cur is not None:
        sil.append((cur, 1e12))
    return sil


def natural_key(path):
    name = os.path.basename(path).lower()
    return [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", name)]


def stem(path):
    return os.path.splitext(os.path.basename(path))[0]


def assemble(clips, srts):
    """把多段视频拼成一条时间线，字幕换算到全局时间，每句标上属于第几段。"""
    t = 0.0
    for c in clips:
        c["start"] = t
        t += c["dur"]
    per = None
    if len(srts) > 1:
        by = {stem(p): p for p in srts}
        per = [by.get(stem(c["path"])) for c in clips]
        if None in per:
            per = sorted(srts, key=natural_key) if len(srts) == len(clips) else None
    segs = []
    if per:
        mode = "每段视频用各自的字幕" if len(clips) > 1 else ""
        for i, (c, sp) in enumerate(zip(clips, per)):
            for s in parse_srt(sp):
                if s["start"] < c["dur"]:
                    segs.append({"start": c["start"] + s["start"],
                                 "end": c["start"] + min(s["end"], c["dur"]),
                                 "text": s["text"], "clip": i})
    else:
        one = srts[0]
        mode = f"一个字幕「{os.path.basename(one)}」按剪映时间轴覆盖全部视频" if len(clips) > 1 else ""
        for s in parse_srt(one):
            if s["start"] >= t:
                continue
            i = max(k for k, c in enumerate(clips) if s["start"] >= c["start"] - 1e-6)
            c = clips[i]
            segs.append({"start": s["start"], "end": min(s["end"], c["start"] + c["dur"]),
                         "text": s["text"], "clip": i})
    segs.sort(key=lambda x: x["start"])
    return segs, t, mode


def in_silence(t, sil):
    return any(a <= t <= b for a, b in sil)


def snap_end(t, sil, mx):
    if not sil or in_silence(t, sil):
        return t
    nxt = [a for a, b in sil if t < a <= t + mx]
    return min(nxt) if nxt else t


def snap_start(t, sil, mx):
    if not sil or in_silence(t, sil):
        return t
    prv = [b for a, b in sil if t - mx <= b < t]
    return max(prv) if prv else t


# ---------------------------------------------------------------- 生成保留区间
def build_blocks(segs, sil, clips, cfg):
    blocks, cur = [], None
    for idx, s in enumerate(segs):
        if s["keep"]:
            if cur and cur["last"] == idx - 1 and cur["clip"] == s["clip"]:
                cur["end"], cur["last"] = s["end"], idx
                cur["segs"].append(idx)
            else:
                cur = {"start": s["start"], "end": s["end"], "first": idx,
                       "last": idx, "segs": [idx], "clip": s["clip"]}
                blocks.append(cur)
    mx = cfg["snap_max"] if cfg["silence_snap"] else 0
    for b in blocks:
        c = clips[b["clip"]]
        c_start, c_end = c["start"], c["start"] + c["dur"]
        prev = segs[b["first"] - 1] if b["first"] > 0 else None
        nxt = segs[b["last"] + 1] if b["last"] + 1 < len(segs) else None
        # 不能吃进被删掉的那句话，也不能越过本段视频的首尾
        lo = prev["end"] if prev and prev["clip"] == b["clip"] else c_start
        hi = nxt["start"] if nxt and nxt["clip"] == b["clip"] else c_end
        st = snap_start(b["start"], sil, mx) - cfg["pad_head"]
        en = snap_end(b["end"], sil, mx) + cfg["pad_tail"]
        b["cut_start"] = max(st, lo, c_start)
        b["cut_end"] = min(en, hi, c_end)
    merged = []
    for b in blocks:
        if merged and merged[-1]["clip"] == b["clip"] and b["cut_start"] <= merged[-1]["cut_end"]:
            merged[-1]["cut_end"] = max(merged[-1]["cut_end"], b["cut_end"])
            merged[-1]["segs"] += b["segs"]
        else:
            merged.append(b)
    merged = [b for b in merged if b["cut_end"] > b["cut_start"]]
    return shorten_pauses(merged, sil, cfg)


def shorten_pauses(blocks, sil, cfg):
    """句间停顿超过 max_pause 秒的，从停顿中间挖掉一段，只留 max_pause 秒。"""
    P = float(cfg.get("max_pause") or 0)
    if P <= 0 or not sil:
        return blocks
    out = []
    for b in blocks:
        cs = b["cut_start"]
        for a, z in sil:
            if a <= b["cut_start"] + 0.05 or z >= b["cut_end"] - 0.05 or z - a <= P:
                continue
            if a < cs:
                continue
            piece = dict(b, cut_start=cs, cut_end=a + P / 2)
            out.append(piece)
            cs = z - P / 2
        out.append(dict(b, cut_start=cs))
    return out


# ---------------------------------------------------------------- 渲染
def probe_video(ffprobe, path):
    """画面显示尺寸（考虑手机竖拍的旋转）、帧率字符串。"""
    r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height,r_frame_rate:stream_side_data=rotation",
                        "-of", "json", path], capture_output=True, **plat.TEXT)
    st = (json.loads(r.stdout or "{}").get("streams") or [{}])[0]
    w, h = int(st.get("width", 1920)), int(st.get("height", 1080))
    rot = next((abs(int(d.get("rotation", 0))) for d in st.get("side_data_list", []) if "rotation" in d), 0)
    if rot % 180 == 90:
        w, h = h, w
    fps = st.get("r_frame_rate") or "30/1"
    num, den = (fps.split("/") + ["1"])[:2]
    return w, h, fps, float(num) / float(den or 1)


def level_filter(ffmpeg, lst, target):
    """统一响度：先量剪好的声音有多响，轻轻压一下忽大忽小，再整体调到 target，最后限住峰值不爆音。
    返回 ffmpeg 滤镜；target 是 0、没有声音或太安静时返回 ""（不动）"""
    if not target:
        return ""

    def loud(af):
        r = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-f", "concat", "-safe", "0", "-i", lst, "-map", "0:a:0?",
                            "-af", af + "ebur128", "-f", "null", "-"], capture_output=True, **plat.TEXT)
        m = re.findall(r"I:\s+(-?[\d.]+) LUFS", r.stderr)
        return float(m[-1]) if r.returncode == 0 and m else None

    now = loud("")
    if now is None or now < -50:
        return ""
    squeeze = f"acompressor=threshold={max(-60, now - 2):.1f}dB:ratio=2.5:attack=8:release=120"
    limit = "alimiter=limit=0.84:attack=4:release=60:level=disabled,aresample=48000"
    gain = target - (loud(squeeze + ",") or now)
    # 限峰值会吃掉一点响度，按实际结果再补一次
    got = loud(f"{squeeze},volume={gain:.2f}dB,{limit},")
    if got is not None:
        gain += max(-2, min(3, target - got))
    print(f"统一响度：{now:.1f} → {target:g} LUFS")
    return f"{squeeze},volume={gain:.2f}dB,{limit}"


def render(ffmpeg, clips, blocks, out, cfg, workdir=None):
    """每个保留区间单独编码（从区间开头附近跳进去解码，不用从头读整条视频），
    再无损拼接，最后统一编码一次音频。比一条大滤镜快很多，也不占大量内存。"""
    import tempfile
    from concurrent.futures import ThreadPoolExecutor
    ffprobe = find_bin("ffprobe")
    W, H, fps_s, fps = probe_video(ffprobe, clips[0]["path"])
    multi = len(clips) > 1
    fade = cfg["fade_ms"] / 1000
    speed = float(cfg.get("speed") or 1)
    if cfg["video_codec"] == "h264_videotoolbox":
        venc = ["-c:v", "h264_videotoolbox", "-b:v", cfg["videotoolbox_bitrate"]]
    else:
        venc = ["-c:v", cfg["video_codec"], "-crf", str(cfg["crf"]), "-preset", cfg["preset"]]
    sweep_tmp()
    tmp = tempfile.mkdtemp(prefix=f"autocut_cut_{os.getpid()}_")   # 名字里带进程号：万一被强杀没删掉，下次运行时能认出来清掉
    jobs = []
    for i, b in enumerate(blocks):
        c = clips[b["clip"]]
        s = b["cut_start"] - c["start"]
        # 时长取整到整帧，音频和画面一样长，拼起来不会越拼越不同步
        d = max(1, round((b["cut_end"] - b["cut_start"]) / speed * fps)) / fps
        vf = f"fps={fps_s}"
        if multi:   # 多段视频尺寸可能不同：统一成第一段的尺寸，等比缩放加黑边
            vf = (f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
                  f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1," + vf)
        af = "aresample=48000"
        if fade > 0 and d > fade * 3:
            af += f",afade=t=in:d={fade},afade=t=out:st={d - fade:.4f}:d={fade}"
        if speed != 1:
            vf = f"setpts=PTS/{speed}," + vf
            af = f"atempo={speed}," + af
        seg = os.path.join(tmp, f"{i:04d}.mkv")
        cmd = [ffmpeg, "-v", "error", "-y", "-ss", f"{s:.4f}", "-i", c["path"], "-t", f"{d:.4f}",
               "-map", "0:v:0", "-map", "0:a:0?", "-vf", vf, "-af", af,
               *venc, "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-ac", "2", "-ar", "48000", seg]
        jobs.append((seg, cmd))
    done = [0]
    live, stopped = set(), [False]

    def run(job):
        if stopped[0]:
            return None
        p = subprocess.Popen(job[1], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **plat.TEXT)
        live.add(p)
        err = p.communicate()[1]
        live.discard(p)
        done[0] += 1
        if not stopped[0]:
            print(f"\r  渲染中 {done[0]}/{len(jobs)} 段", end="", flush=True)
        return p.returncode, err

    print("正在渲染（时间取决于视频长度）…")
    whole, moving = os.path.join(tmp, "whole.mp4"), False    # 成片先在临时目录里拼，中断了不会在视频旁边留半截文件
    try:
        ex = ThreadPoolExecutor(max_workers=max(1, min(4, (os.cpu_count() or 4) // 3)))
        try:
            results = list(ex.map(run, jobs))
        except BaseException:                    # 中断（Ctrl+C、关窗口）：没开始的段不再跑，正在跑的立刻停
            stopped[0] = True
            ex.shutdown(wait=False, cancel_futures=True)
            for p in list(live):
                p.kill()
            ex.shutdown(wait=True)
            raise
        ex.shutdown()
        print()
        bad = [r for r in results if r[0] != 0]
        if bad:
            print(bad[0][1][-3000:])
            sys.exit("ffmpeg 渲染失败，错误信息见上。")
        lst = os.path.join(tmp, "list.txt")
        with open(lst, "w", encoding="utf-8") as f:
            f.writelines("file '%s'\n" % seg.replace("\\", "/") for seg, _ in jobs)   # Windows 的反斜杠换成 /
        level = level_filter(ffmpeg, lst, float(cfg.get("loudness") or 0))
        r = subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst,
                            "-map", "0:v", "-map", "0:a?", "-c:v", "copy", *(["-af", level] if level else []),
                            "-c:a", "aac", "-b:a", cfg["audio_bitrate"],
                            "-movflags", "+faststart", whole], capture_output=True, **plat.TEXT)
        if r.returncode != 0:
            print(r.stderr[-3000:])
            sys.exit("ffmpeg 拼接失败，错误信息见上。")
        moving = True
        shutil.move(whole, out)                  # 完整了才放到视频旁边；同名的旧成片到这一步才被换掉
        moving = False
    except BaseException:
        if moving:                               # 正搬到一半被中断（只有跨硬盘才会）：半截的删掉
            try:
                os.remove(out)
            except OSError:
                pass
        raise
    finally:
        plat.rmtree(tmp)                         # 完成、出错、中断，临时文件都删


def sweep_tmp():
    """以前被强杀时没来得及删的临时文件夹（名字里的进程号已经不在了）：清掉。"""
    import glob
    import tempfile
    for d in glob.glob(os.path.join(tempfile.gettempdir(), "autocut_*")):
        try:
            pid = int(os.path.basename(d).split("_")[2])
        except (ValueError, IndexError):
            continue
        if not plat.pid_alive(pid):
            plat.rmtree(d) if os.path.isdir(d) else plat.rm(d)


def write_outputs(base, segs, blocks, clips, mode, cfg, defer=False, subs=None):
    """写新字幕和报告，返回成片时长。subs：AI 校对、断好句的字幕行，没有就一句一行。defer=True：先不写，把（路径, 内容）一起返回，
    等成片渲染成功了再写——渲染被中断时，视频旁边什么都不留。"""
    todo = []
    speed = float(cfg.get("speed") or 1)

    # 新时间轴字幕
    def out_time(t):
        return cut_time(t) / speed

    def cut_time(t):
        off = 0.0
        for b in blocks:
            if t < b["cut_start"]:
                return off
            if t <= b["cut_end"]:
                return off + t - b["cut_start"]
            off += b["cut_end"] - b["cut_start"]
        return off

    lines, n = [], 1
    for s in subs or segs:
        if not s["keep"]:
            continue
        parts = [(s["start"], s["end"], s["text"])]
        if s.get("fixed"):                   # AI 校对过的：按断好的短句拆开，首尾还用整句的时间
            got = review.cues(s["text"], s.get("ct") or [], s["fixed"])
            if got:
                got[0] = (s["start"], *got[0][1:])
                got[-1] = (*got[-1][:1], s["end"], got[-1][2])
                parts = got
        for a, z, text in parts:
            a, z = out_time(a), out_time(z)
            if z - a < 0.05:
                continue
            lines.append(f"{n}\n{fmt_ts(a)} --> {fmt_ts(z)}\n{text}\n")
            n += 1
    offset = sum(b["cut_end"] - b["cut_start"] for b in blocks) / speed
    todo.append((base + cfg["output_suffix"] + ".srt", "\n".join(lines)))
    # 报告
    multi = len(clips) > 1
    rep = [f"原字幕 {len(segs)} 句，保留 {sum(s['keep'] for s in segs)} 句，"
           f"成片约 {offset:.1f} 秒，共 {len(blocks)} 段拼接。"]
    if cfg.get("max_pause"):
        rep.append(f"句间停顿超过 {cfg['max_pause']} 秒的已压短。")
    if multi:
        rep += ["", f"视频片段（按此顺序拼接；{mode}）："]
        rep += [f"  片段{i}  {os.path.basename(c['path'])}  {c['dur']:.1f} 秒"
                for i, c in enumerate(clips, 1)]
    rep.append("")
    for i, s in enumerate(segs, 1):
        tag = "保留" if s["keep"] else "删除"
        c = clips[s["clip"]]
        where = f"片段{s['clip'] + 1} {fmt_ts(s['start'] - c['start'])}" if multi else fmt_ts(s["start"])
        rep.append(f"[{tag}] #{i:<3} {where}  {s['text']}"
                   + (f"    ← {s['why']}" if s["why"] else ""))
    typos = [(s["text"], s["fixed"].replace("/", "")) for s in subs or [] if s.get("fixed")]
    typos = [(a, b) for a, b in typos if re.sub(r"\s", "", a) != re.sub(r"\s", "", b)]
    if typos:
        rep += ["", "字幕改过的错字："] + [f"  {a} → {b}" for a, b in typos]
    rep += ["", "保留区间（各片段自己的时间）：" if multi else "保留区间（原视频时间）："]
    for b in blocks:
        c = clips[b["clip"]]
        rep.append(f"  {'片段%d ' % (b['clip'] + 1) if multi else ''}"
                   f"{fmt_ts(b['cut_start'] - c['start'])} → {fmt_ts(b['cut_end'] - c['start'])}")
    todo.append((base + cfg["output_suffix"] + "_报告.txt", "\n".join(rep) + "\n"))
    if defer:
        return offset, todo
    write_files(todo)
    return offset


def write_files(todo):
    for path, text in todo:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)


# ---------------------------------------------------------------- 入口
def pick_files(args, folder=None, heard=None):
    if not args:
        print("把视频拖进这个窗口（可以多段；有剪映字幕可以一起拖，没有会在本机自动识别），然后回车：")
        args = plat.split_paths(input("> ").strip())
    videos = sorted({a for a in args if os.path.splitext(a)[1].lower() in VIDEO_EXT},
                    key=natural_key)
    srts = [a for a in args if a.lower().endswith(".srt")]
    if not videos:
        sys.exit("没找到视频文件（支持 mp4/mov/m4v/mkv 等）。")
    if not srts:
        guess = [os.path.splitext(v)[0] + ".srt" for v in videos]
        if not all(os.path.exists(g) for g in guess) and asr_available():
            cfg = load_config()
            for i, (v, g) in enumerate(zip(videos, guess)):
                if not os.path.exists(g):
                    guess[i] = asr.transcribe_to_file(v, cfg, folder=folder, heard=heard)
        if all(os.path.exists(g) for g in guess):
            srts = guess
        else:
            tip = "覆盖全部视频的 .srt（或每段一个）" if len(videos) > 1 else "剪映导出的 .srt"
            print(f"没找到同名字幕，把{tip}拖进来，然后回车：")
            srts = [a for a in plat.split_paths(input("> ").strip()) if a.lower().endswith(".srt")]
    srts = [p for p in srts if os.path.exists(p)]
    if not srts:
        sys.exit("没有字幕文件，无法剪辑。")
    return videos, srts


def main():
    argv = sys.argv[1:]
    dry = "--dry-run" in argv
    argv = [a for a in argv if a != "--dry-run"]
    cfg = load_config()
    opt = {}
    for k in ("--review", "--script", "--speed", "--loudness", "--out"):
        if k in argv:
            i = argv.index(k)
            if i + 1 >= len(argv):
                sys.exit(f"{k} 后面要写内容")
            opt[k[2:]] = argv[i + 1]
            del argv[i:i + 2]
    cfg.update({k: v for k, v in opt.items() if k not in ("out", "script")})
    try:
        cfg["speed"] = float(cfg.get("speed") or 1)
    except ValueError:
        sys.exit("--speed 要写数字，比如 1.1")
    if not 0.5 <= cfg["speed"] <= 2:
        sys.exit("--speed 只能在 0.5 到 2 之间")
    try:
        cfg["loudness"] = float(cfg.get("loudness") or 0)
    except ValueError:
        sys.exit("--loudness 要写数字，比如 -14")
    if cfg["loudness"] and not -40 <= cfg["loudness"] <= -8:
        sys.exit("--loudness 只能在 -40 到 -8 之间，0 是不动")
    ask = None
    if cfg.get("review"):
        if cfg["review"] not in ("claude", "gpt"):
            sys.exit("--review 只能是 claude 或 gpt")
        from paipian import ai
        ask = lambda prompt: ai.ask(cfg["review"], prompt)  # noqa: E731
    script = ""
    if opt.get("script"):
        try:
            with open(os.path.expanduser(opt["script"]), encoding="utf-8-sig") as f:
                script = f.read()
        except (OSError, UnicodeDecodeError) as e:
            sys.exit(f"稿子打不开：{e}")
        if not ask:
            sys.exit("--script 要和 --review gpt（或 claude）一起用")
    ffmpeg, ffprobe = find_bin("ffmpeg"), find_bin("ffprobe")
    if opt.get("out"):
        opt["out"] = os.path.abspath(os.path.expanduser(opt["out"]))
        os.makedirs(opt["out"], exist_ok=True)
    heard = {}
    videos, srts = pick_files(argv, opt.get("out"), heard)
    print("视频（按此顺序拼接）：" if len(videos) > 1 else "视频：")
    for v in videos:
        print("  " + v)
    print("字幕：" + "、".join(srts))

    clips = [{"path": v, "dur": probe_duration(ffprobe, v)} for v in videos]
    segs, duration, mode = assemble(clips, srts)
    if mode:
        print("字幕对应方式：" + mode)
    if not segs:
        sys.exit("字幕里没有内容。")
    # 下刀点校准：每个字的时间来自本机 Whisper，再贴到真实的声音上
    env = align.concat_env([(c["start"], align.envelope(ffmpeg, c["path"])) for c in clips], duration)
    if str(cfg.get("silence_db", "auto")).lower() == "auto":
        cfg["silence_db"] = align.auto_db(env)
        print(f"静音阈值：{cfg['silence_db']} dB（按这条视频的底噪自动定）")
    sil = []
    for c in clips:
        sil += [(a + c["start"], min(b, c["dur"]) + c["start"]) for a, b in detect_silence(ffmpeg, c["path"], cfg)]
    words = []
    if cfg.get("align_with_asr", True) and asr_available():
        for c in clips:
            if c["path"] not in heard:
                print(f"校准下刀点：{os.path.basename(c['path'])}（用本机识别每个字的时间，要等一会）")
            words += [dict(w, start=w["start"] + c["start"], end=w["end"] + c["start"])
                      for w in heard.get(c["path"]) or asr.transcribe_words(c["path"], cfg, log=lambda *a: None)]
    if words:
        align.fix_timeline(segs, words)
    n_al = align.refine(segs, words, env, cfg)
    if words:
        print(f"  {n_al}/{len(segs)} 句对上了逐字时间")
    if ask:
        print(f"AI 复查：{ai.NAMES[cfg['review']]} 正在通读逐字稿（只发文字，一般 20 秒左右）…", flush=True)
    segs = retake.plan(segs, env, cfg, review.editor(ask, script=script) if ask else None)
    subs = None
    if ask:
        try:
            subs = review.join(segs)
            fix = review.proofread([s["text"] for s in subs], ask, str(cfg.get("asr_hotwords") or ""), script)
            for s in subs:
                s["fixed"] = fix.get(s["text"].strip())
                if s["fixed"] and re.sub(r"[/\s]", "", s["fixed"]) != re.sub(r"\s", "", s["text"]):
                    print(f"  改错字：{s['text']} → {s['fixed'].replace('/', '')}")
        except ValueError as e:
            print(f"  字幕没校对成：{e}")
            subs = None
    blocks = build_blocks(segs, sil, clips, cfg)
    if not blocks:
        sys.exit("所有内容都被判为重复，检查一下字幕或调高 rt_cover。")

    base = os.path.splitext(videos[0])[0] + (f"_等{len(videos)}段" if len(videos) > 1 else "")
    if opt.get("out"):
        os.makedirs(opt["out"], exist_ok=True)
        base = os.path.join(opt["out"], os.path.basename(base))
    total, todo = write_outputs(base, segs, blocks, clips, mode, cfg, defer=True, subs=subs)
    deleted = [s for s in segs if not s["keep"]]
    print(f"删掉 {len(deleted)} 处旧版本，成片约 {total:.1f} 秒（原片 {duration:.1f} 秒）。")
    for s in deleted:
        print(f"  ✂ {s['text']}    ← {s['why']}")
    if dry:
        write_files(todo)
        print(f"报告：{base + cfg['output_suffix']}_报告.txt")
        print("（--dry-run：只出报告，未渲染）")
        return
    out = base + cfg["output_suffix"] + ".mp4"
    render(ffmpeg, clips, blocks, out, cfg, os.path.dirname(os.path.abspath(videos[0])))
    write_files(todo)                            # 成片出来了才写字幕和报告；中途中断就什么都不留
    print(f"完成：{out}\n新字幕：{base + cfg['output_suffix']}.srt（可直接导入剪映）\n报告：{base + cfg['output_suffix']}_报告.txt")


if __name__ == "__main__":
    plat.on_stop(lambda *_: sys.exit("\n已中断。"))   # 关掉终端窗口也按"中断"处理：临时文件和半截成片照样删
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\n已中断，临时文件和没写完的成片已删除。")
