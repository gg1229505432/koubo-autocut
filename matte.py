#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
人物抠像：剪好的成片 → 只剩人物、背景全透明的视频（可以直接叠到剪映 / PR / 达芬奇的时间线上）。

用 Robust Video Matting（RVM，resnet50）在本机显卡上逐帧算透明度，全部在本机运行。
第一次用会从 RVM 官方 GitHub 发布页下载模型（约 103 MB），放在 ~/.cache/autocut-matte/。

  python3 matte.py 成片.mp4 [输出.mov] [--quality fine|std|fast] [--fps 30] [--format prores|hevc]

  --quality  fine = 精细（默认，发丝更干净，慢一倍）；std = 标准；
             fast = 快速（比标准快三成，头发轮廓圆滑些、翘出去的发丝少些；一键出片换背景用）
  --fps      输出帧率；不写就和成片一样。60 帧的成片写 30 能快一倍、文件小一半
  --format   prores = ProRes 4444（默认，剪辑软件都认，文件大）；hevc = HEVC 透明（文件小很多）；
             pair = 左边是颜色、右边是透明度的普通 H.264（一键出片换背景用：省一遍转码，不占 GB 级的临时文件；剪辑软件不当它是透明素材）

网页版点「导出透明视频」走的也是这个文件（server.py 用 --worker 调用）。
"""
import hashlib
import importlib.util
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import plat  # noqa: E402

plat.setup()                        # 找 ffmpeg（程序文件夹里的 bin/ 优先）、统一用 UTF-8

INSTALL_HINT = ("双击「安装可选功能.bat」装 PyTorch 和 ffmpeg" if plat.IS_WIN
                else "双击「安装可选功能.command」，或在终端运行 pip3 install torch；brew install ffmpeg")
HEVC_OK = plat.IS_MAC               # HEVC 透明靠苹果的硬件编码器，只有 Mac 能导出

MODEL_URL = "https://github.com/PeterL1n/RobustVideoMatting/releases/download/v1.0.0/rvm_resnet50_fp32.torchscript"
MODEL_SHA = "072adec3c75a1af773ec35d8b595612f8e3472b7a4b8a210684432b493376852"
MODEL_SIZE = 108063684
CACHE = os.path.expanduser("~/.cache/autocut-matte")
MODEL = os.path.join(CACHE, "rvm_resnet50_fp32.torchscript")

# 透明度是在缩小的图上算、再回到原尺寸精修的：长边缩到这么多像素。越大发丝越准，越慢
LONG_SIDE = {"fast": 384, "std": 480, "fine": 768}
STD_FPS = (23.976, 24, 25, 29.97, 30, 50, 59.94, 60)
# 每个像素每帧大约占多少字节（实测），用来估文件大小
BYTES_PX = {"prores": 0.16, "hevc": 0.024}
FORMATS = (*BYTES_PX, "pair")


def available():
    """本机能不能抠像：要有 PyTorch 和 ffmpeg。"""
    return bool(importlib.util.find_spec("torch")) and all(shutil.which(x) for x in ("ffmpeg", "ffprobe", "curl"))


def model_ready():
    return os.path.exists(MODEL) and os.path.getsize(MODEL) == MODEL_SIZE


def ensure_model(report=lambda p: None):
    """模型不在就下载；下完核对校验值，不对就不用。"""
    if model_ready():
        return
    os.makedirs(CACHE, exist_ok=True)
    part = MODEL + ".part"
    _rm(part)
    # 用系统的 curl 下：python.org 装的 Python 常常没有根证书，自己下会报证书错误
    p = subprocess.Popen(["curl", "-fL", "-sS", "--connect-timeout", "20", "--max-time", "1800", "-o", part, MODEL_URL],
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **plat.TEXT)
    _LIVE["procs"].append(p)
    _LIVE["files"].append(part)                # 下到一半被中断：半截文件删掉
    while p.poll() is None:
        time.sleep(0.3)
        if os.path.exists(part):
            report(min(0.99, os.path.getsize(part) / MODEL_SIZE))
    _LIVE["procs"].remove(p)
    _LIVE["files"].remove(part)
    if p.returncode != 0:
        why = (p.stderr.read().strip().splitlines() or ["没连上"])[-1]
        _rm(part)
        raise RuntimeError(f"抠像模型下载失败（{why}）。需要能访问 github.com；也可以手动下载 {MODEL_URL} 放到 {CACHE}/")
    h = hashlib.sha256()
    with open(part, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    if h.hexdigest() != MODEL_SHA:
        _rm(part)
        raise RuntimeError("抠像模型下载下来的文件不对（校验值不符），已删除，请重试")
    os.replace(part, MODEL)


def _rm(p):
    plat.rm(p)


# 正在跑的子进程和还没写完的文件：中断（Ctrl+C、关窗口、被服务停掉）或出错时全部停掉、删掉，不留半截文件
_LIVE = {"procs": [], "files": []}


def _abort():
    for p in _LIVE["procs"]:
        if p.poll() is None:
            p.kill()
    for f in _LIVE["files"]:
        _rm(f)


def _on_signal(*_):
    _abort()
    try:
        print("\n已中断，没写完的文件已删除。", file=sys.stderr, flush=True)
    except Exception:
        pass
    os._exit(1)


def _guard():
    plat.on_stop(_on_signal, with_int=True)


def probe(src):
    """成片的尺寸（按显示方向）、帧率、时长、色彩信息。"""
    try:
        j = json.loads(subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries",
             "stream=codec_type,codec_name,width,height,avg_frame_rate,duration,color_space,color_primaries,color_transfer"
             ":stream_side_data=rotation:format=duration", "-of", "json", src], stderr=subprocess.DEVNULL))
    except (subprocess.CalledProcessError, ValueError):
        raise RuntimeError("读不了这个视频文件") from None
    v = next((s for s in j["streams"] if s.get("codec_type") == "video"), None)
    if not v:
        raise RuntimeError("这个文件里没有画面")
    a = next((s for s in j["streams"] if s.get("codec_type") == "audio"), None)
    w, h = int(v["width"]), int(v["height"])
    rot = 0
    for sd in v.get("side_data_list", []):
        rot = int(float(sd.get("rotation", 0) or 0))
    if abs(rot) % 180 == 90:
        w, h = h, w
    num, _, den = (v.get("avg_frame_rate") or "30/1").partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 30.0
    # 剪过的成片在每个接缝处会少一两帧，平均帧率偏低（60 帧的能算出 58）；看相邻两帧实际隔多久更准
    try:
        pk = subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-read_intervals", "%+#300",
             "-show_entries", "packet=pts_time", "-of", "csv=p=0", src], **plat.TEXT)
        ts = sorted(float(x.strip(",")) for x in pk.split() if x.strip(",") not in ("", "N/A"))
        gaps = sorted(b - a for a, b in zip(ts, ts[1:]) if b > a)
        if len(gaps) >= 20:
            fps = 1 / gaps[len(gaps) // 2]
    except Exception:
        pass
    if not 1 <= fps <= 240:
        fps = 30.0
    dur = float(v.get("duration") or j.get("format", {}).get("duration") or 0)
    return {"w": w, "h": h, "fps": fps, "dur": dur, "acodec": a.get("codec_name") if a else None,
            "cs": v.get("color_space"), "pri": v.get("color_primaries"), "trc": v.get("color_transfer")}


def out_fps(src_fps, want=None):
    """输出帧率：剪过的成片平均帧率常是 60.2 这种怪数，靠到最近的标准帧率上。"""
    f = min(STD_FPS, key=lambda s: abs(s - src_fps))
    if abs(f - src_fps) / src_fps > 0.02:
        f = round(src_fps, 3)
    if want and want < f - 1:
        f = float(want)
    return f


def estimate(w, h, fps, dur, fmt):
    """估输出文件多大（字节）。"""
    return int(w * h * fps * dur * BYTES_PX.get(fmt, BYTES_PX["prores"]))


def run(src, out, quality="fine", fps=None, fmt="prores", report=lambda d: None):
    """src 成片 → out 透明视频。report 收到 {"stage","n","total",...} 的进度。"""
    import torch

    _guard()
    info = probe(src)
    w, h = info["w"], info["h"]
    rate = out_fps(info["fps"], fps)
    total = max(1, round(info["dur"] * rate))
    ratio = min(1.0, LONG_SIDE.get(quality, LONG_SIDE["fine"]) / max(w, h))

    if fmt == "hevc" and not HEVC_OK:
        raise RuntimeError("HEVC 透明只有 Mac 能导出，请把格式改成 ProRes 4444。")
    report({"stage": "model", "p": 0})
    ensure_model(lambda p: report({"stage": "model", "p": p}))
    report({"stage": "load"})
    dev = torch.device("mps" if torch.backends.mps.is_available() else "cuda" if torch.cuda.is_available() else "cpu")
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        net = torch.jit.load(MODEL, map_location="cpu").eval().to(dev)
    # Mac 显卡上用半精度：模型快两三成，透明度和全精度最多差 5/255，看不出来。N 卡没实测过，先不动
    half = dev.type == "mps"
    if half:
        net.half()

    # 颜色：按成片自己标的矩阵转成 RGB，输出时再转回去并标上，别让画面偏色
    known = ("bt709", "smpte170m", "bt470bg", "bt2020nc")
    mat = info["cs"] if info["cs"] in known else ("bt709" if max(w, h) >= 1280 else "smpte170m")
    pri = info["pri"] if info["pri"] in ("bt709", "smpte170m", "bt470bg", "bt2020") else "bt709"
    trc = info["trc"] if info["trc"] in ("bt709", "smpte170m", "arib-std-b67", "smpte2084", "iec61966-2-1") else "bt709"
    elog = tempfile.TemporaryFile()          # 两个 ffmpeg 的报错都记到这里
    dec = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-i", src, "-map", "0:v:0",
         "-vf", f"fps={rate},scale=in_color_matrix={mat}:flags=bicubic+accurate_rnd+full_chroma_int,format=rgb24",
         "-f", "rawvideo", "-"], stdout=subprocess.PIPE, stderr=elog)
    tags = ["-color_primaries", pri, "-color_trc", trc, "-colorspace", mat, "-color_range", "tv"]
    mark = f"setparams=color_primaries={pri}:color_trc={trc}:colorspace={mat}:range=tv"   # 把色彩信息标在每一帧上
    if fmt == "pair":
        # 和以前「先存 ProRes 4444、再拆成颜色 | 透明度」得到的一样，只是不落地那份大文件
        h264 = (["-c:v", "h264_videotoolbox", "-b:v", "26M", "-allow_sw", "1"] if plat.IS_MAC
                else ["-c:v", "libx264", "-crf", "17", "-preset", "fast"])
        venc = ["-vf", f"scale=out_color_matrix={mat}:out_range=tv:flags=bicubic+accurate_rnd+full_chroma_int,format=yuva444p,"
                       f"split[c][m];[c]format=yuv420p[c1];[m]alphaextract,format=yuv420p[m1];[c1][m1]hstack,{mark}",
                *h264, "-pix_fmt", "yuv420p"]
    elif fmt == "hevc":
        br = max(4_000_000, int(w * h * rate * 0.13))
        venc = ["-vf", "format=bgra", "-c:v", "hevc_videotoolbox",       # 颜色转换交给系统编码器自己做
                "-alpha_quality", "0.9", "-b:v", str(br), "-tag:v", "hvc1"]
    else:
        # 编码器只给 4 个线程：占满 CPU 反而拖慢显卡上的模型
        venc = ["-vf", f"scale=out_color_matrix={mat}:out_range=tv:flags=bicubic+accurate_rnd+full_chroma_int,format=yuva444p10le,{mark}",
                "-threads", "4", "-c:v", "prores_ks", "-profile:v", "4444", "-alpha_bits", "16", "-vendor", "apl0", "-qscale:v", "11"]
    aenc = (["-c:a", "aac", "-b:a", "256k"] if fmt == "pair"
            else ["-c:a", "copy"] if info["acodec"] in ("aac", "pcm_s16le", "pcm_s24le", "alac") else ["-c:a", "aac", "-b:a", "192k"])
    enc = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{w}x{h}", "-r", str(rate), "-i", "-",
         "-i", src, "-map", "0:v:0", "-map", "1:a:0?", *venc, *tags, *aenc, "-f", "mp4" if fmt == "pair" else "mov", out],
        stdin=subprocess.PIPE, stderr=elog)
    procs = [dec, enc]
    _LIVE["procs"] += procs
    _LIVE["files"].append(out)

    T = 4 if w * h <= 2_200_000 else 1          # 一次送几帧进显卡；大画面一帧一帧来，省内存
    fb = w * h * 3
    qin, qout = queue.Queue(6), queue.Queue(6)
    errs = []

    def reader():
        try:
            first = True
            while True:
                want = fb if first else fb * T      # 第一帧单独送：给模型建好"记忆"，后面才能成批
                first = False
                buf, got = bytearray(want), 0       # 直接读进一块内存，不来回拷贝
                mv = memoryview(buf)
                while got < want:
                    r = dec.stdout.readinto(mv[got:])
                    if not r:
                        break
                    got += r
                k = got // fb
                if k:
                    qin.put((mv[:k * fb], k))
                if got < want:
                    break
        except Exception as e:
            errs.append(e)
        qin.put(None)

    def writer():
        try:
            while True:
                b = qout.get()
                if b is None:
                    break
                enc.stdin.write(b)
            enc.stdin.close()
        except Exception as e:
            errs.append(e)
            while qout.get() is not None:
                pass

    tr, tw = threading.Thread(target=reader, daemon=True), threading.Thread(target=writer, daemon=True)
    tr.start()
    tw.start()
    rec = [None] * 4
    n, t0, last, item = 0, time.time(), 0, None
    t1 = n1 = None                               # 头几帧要预热，算速度时不算它们
    try:
        with torch.no_grad():
            while True:
                item = qin.get()
                if item is None or errs:
                    break
                buf, k = item
                x = torch.frombuffer(buf, dtype=torch.uint8).to(dev).view(k, h, w, 3).permute(0, 3, 1, 2)
                x = (x.half() if half else x.float()).div_(255)
                if k == 1:
                    fgr, pha, *rec = net(x, *rec, ratio)
                else:
                    fgr, pha, *rec = net(x.unsqueeze(0), *rec, ratio)
                    fgr, pha = fgr[0], pha[0]
                # 人物里面用原画面，边缘用模型去掉背景杂色后的颜色，中间平滑过渡；全透明处填黑
                wt = ((pha - 0.9) / 0.1).clamp_(0, 1)
                rgb = (fgr + (x - fgr) * wt) * (pha > 0.004)
                rgba = torch.cat([rgb, pha], 1).permute(0, 2, 3, 1).mul_(255).round_().clamp_(0, 255).to(torch.uint8).contiguous().cpu().numpy()
                qout.put(memoryview(rgba))
                n += k
                now = time.time()
                if t1 is None and n > T:
                    t1, n1 = now, n
                if now - last > 0.4:
                    last = now
                    sp = (n - n1) / (now - t1) if t1 and now - t1 > 1.5 else 0
                    report({"stage": "run", "n": n, "total": max(total, n), "speed": sp})
    except BaseException:
        _abort()
        raise
    if errs or item is not None:               # 中途出错（多半是编码器不干了）：两个 ffmpeg 都停掉，别互相等着卡死
        for p in procs:
            if p.poll() is None:
                p.kill()
    qout.put(None)
    tw.join()
    dec.wait()
    enc.wait()
    elog.seek(0)
    err = elog.read().decode("utf-8", "ignore").strip()
    elog.close()
    _LIVE["procs"][:] = [p for p in _LIVE["procs"] if p not in procs]
    if errs or enc.returncode != 0 or n == 0:
        _rm(out)
        lines = [x for x in err.splitlines() if x.strip()]
        tail = lines[0] if lines else (str(errs[0]) if errs else "没读到画面")
        raise RuntimeError(tail)
    _LIVE["files"].remove(out)                 # 写完整了，这个文件要留着
    res = {"stage": "done", "n": n, "total": n, "w": w, "h": h, "fps": rate, "size": os.path.getsize(out),
           "sec": round(time.time() - t0, 1), "device": str(dev)}
    report(res)
    return res


def _worker(argv):
    """给 server.py 用：进度一行一个 JSON 打到标准输出。"""
    src, out, quality, fps, fmt = argv[:5]
    try:
        run(src, out, quality, float(fps) if fps not in ("", "0", "src") else None, fmt,
            lambda d: print(json.dumps(d, ensure_ascii=False), flush=True))
    except Exception as e:
        print(json.dumps({"stage": "error", "error": str(e)}, ensure_ascii=False), flush=True)
        sys.exit(1)


def main(argv):
    if argv and argv[0] == "--worker":
        return _worker(argv[1:])
    opts = {"quality": "fine", "fps": None, "format": "prores"}
    files = []
    it = iter(argv)
    for a in it:
        if a in ("--quality", "--fps", "--format"):
            opts[a[2:]] = next(it, None)
        else:
            files.append(a)
    if not files or opts["quality"] not in LONG_SIDE or opts["format"] not in FORMATS:
        print(__doc__)
        return 1
    if not available():
        print("抠像需要 PyTorch 和 ffmpeg：" + INSTALL_HINT)
        return 1
    src = files[0]
    out = files[1] if len(files) > 1 else os.path.splitext(src)[0] + "_透明.mov"

    def show(d):
        if d["stage"] == "model" and d.get("p"):
            print(f"\r首次使用，正在下载抠像模型（103 MB）… {d['p'] * 100:.0f}%", end="", flush=True)
        elif d["stage"] == "run":
            eta = f"（每秒 {d['speed']:.1f} 帧，还要约 {(d['total'] - d['n']) / d['speed'] / 60:.1f} 分钟）" if d["speed"] else ""
            print(f"\r正在抠像… {d['n']} / {d['total']} 帧{eta}  ", end="", flush=True)
    try:
        r = run(src, out, opts["quality"], float(opts["fps"]) if opts["fps"] else None, opts["format"], show)
    except Exception as e:
        print(f"\n抠像失败：{e}")
        return 1
    print(f"\n完成：{out}\n{r['w']}×{r['h']}，{r['fps']:g} 帧，{r['size'] / 1e9:.2f} GB，用时 {r['sec'] / 60:.1f} 分钟")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
