#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
本机语音识别：视频 → 按停顿切好的短句 SRT（不用再去剪映识别字幕）。

全部在本机运行，按电脑自动选识别引擎：
  · 苹果芯片的 Mac：mlx-whisper（最快）            pip3 install mlx-whisper
  · Windows / 其他电脑：faster-whisper（显卡或 CPU）  pip install faster-whisper
  python3 asr.py 视频.mp4 [视频2.mp4 …]     # 在视频旁边生成同名 .srt

切句规则：停顿 ≥ split_gap 秒、句号问号叹号处断句；太长的句子在逗号或最大停顿处再断。
切得碎一点对判重更有利：重说通常是停一下再重新开口。
"""
import importlib.util
import json
import os
import re
import sys

MODEL = "mlx-community/whisper-large-v3-turbo"
MODEL_FW = "large-v3-turbo"          # faster-whisper 用的同一个模型（CTranslate2 格式）
INSTALL_HINT = ("双击「安装可选功能」，或在终端运行 pip3 install mlx-whisper"
                if sys.platform == "darwin" else "双击「安装可选功能.bat」，或运行 pip install faster-whisper")
PROMPT = "以下是普通话口播，使用简体中文和标点。"

# Whisper 在静音/音乐上常见的"幻听"字幕，整句丢掉
HALLU = ("字幕志愿者", "字幕由", "字幕提供", "请不吝点赞", "点赞订阅", "订阅转发",
         "明镜与点点", "中文字幕", "李宗盛", "Amara.org")

END_P = "。！？!?…；;"
MID_P = "，,、：:"
ALL_P = END_P + MID_P + "\"'“”‘’（）()《》【】[]「」『』—-·~～"


def backend():
    """用哪个识别引擎："mlx"（苹果芯片）、"fw"（faster-whisper）、None（都没装）。"""
    for name, mod in (("mlx", "mlx_whisper"), ("fw", "faster_whisper")):
        try:
            if importlib.util.find_spec(mod):
                return name
        except Exception:
            pass
    return None


def available():
    return backend() is not None


def _clean(text):
    """去掉标点（剪映风格），中英文之间的空格合并。"""
    t = "".join(" " if c in ALL_P else c for c in text)
    t = re.sub(r"\s+", " ", t).strip()
    # 中文和中文之间不留空格
    t = re.sub(r"(?<=[一-鿿])\s+(?=[一-鿿])", "", t)
    return t


def _words(result):
    out = []
    for seg in result.get("segments", []):
        txt = seg.get("text", "")
        if any(h in txt.replace(" ", "") for h in HALLU):
            continue
        if seg.get("no_speech_prob", 0) > 0.6 and seg.get("avg_logprob", 0) < -0.5:
            continue
        for w in seg.get("words") or []:
            s = w["word"]
            if not s.strip():
                continue
            out.append({"w": s.strip(), "start": float(w["start"]), "end": float(w["end"])})
    return out


def sentences(words, split_gap=0.3, max_chars=24):
    sents, cur = [], []

    def flush():
        if cur:
            text = _clean(" ".join(x["w"] for x in cur))
            if text:
                sents.append({"start": cur[0]["start"], "end": cur[-1]["end"], "text": text})
        cur.clear()

    for w in words:
        if cur:
            prev = cur[-1]
            gap = w["start"] - prev["end"]
            n = len(_clean(" ".join(x["w"] for x in cur)).replace(" ", ""))
            if (gap >= split_gap or prev["w"][-1] in END_P
                    or (prev["w"][-1] in MID_P and n >= 10)
                    or (n >= max_chars and gap >= 0.1) or n >= max_chars * 1.5):
                flush()
        cur.append(w)
    flush()
    # 被硬切出来的一两个字的尾巴，并回上一句
    merged = []
    for s in sents:
        p = merged[-1] if merged else None
        if p and len(s["text"]) <= 2 and s["start"] - p["end"] < 0.15:
            p["text"] += s["text"]
            p["end"] = s["end"]
        else:
            merged.append(s)
    sents = merged
    # 句子时长修正：Whisper 有时把长停顿后的首字起点估得过早
    for s in sents:
        if s["end"] - s["start"] > 0.6 * max(1, len(s["text"])) + 1.0:
            s["start"] = max(s["start"], s["end"] - 0.35 * len(s["text"]) - 0.3)
    return sents


def fmt_ts(t):
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def to_srt(sents):
    return "\n".join(f"{i}\n{fmt_ts(s['start'])} --> {fmt_ts(s['end'])}\n{s['text']}\n"
                     for i, s in enumerate(sents, 1))


def model_path(repo):
    """模型已经下载过就直接用本地文件，完全不联网；没下载过才去下载（只有第一次）。"""
    if os.path.isdir(repo):
        return repo
    try:
        from huggingface_hub import snapshot_download
        return snapshot_download(repo, local_files_only=True)
    except Exception:
        return repo


class _CachedEncoder:
    """mlx-whisper 算逐字时间时，会把同一段 30 秒音频再过一遍编码器（最耗时的部分）。
    记住上一次的结果，同一段音频只编码一次：结果完全一样，整体快 40% 左右。"""

    def __init__(self, enc):
        self.enc, self.key, self.out = enc, None, None

    def __call__(self, mel):
        import mlx.core as mx
        m = mel.astype(mx.float32)
        key = (tuple(mel.shape), str(mel.dtype), mx.sum(m).item(), mx.sum(m * m).item())
        if key != self.key:
            self.key, self.out = key, self.enc(mel)
        return self.out


def _load_fast(path):
    import importlib
    import mlx.core as mx
    T = importlib.import_module("mlx_whisper.transcribe")
    model = T.ModelHolder.get_model(path, mx.float16)
    if not isinstance(model.__dict__.get("encoder"), _CachedEncoder):
        object.__setattr__(model, "encoder", _CachedEncoder(model["encoder"]))


def _audio_ffmpeg(path):
    import shutil
    import subprocess
    import numpy as np
    if not shutil.which("ffmpeg"):
        raise RuntimeError("没有 ffmpeg")
    raw = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", path, "-map", "0:a:0", "-f", "s16le",
                          "-ac", "1", "-ar", "16000", "-"], check=True, capture_output=True).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0


def _audio_av(path):
    import av
    import numpy as np
    out = []
    with av.open(path) as c:
        rs = av.AudioResampler(format="s16", layout="mono", rate=16000)
        for frame in c.decode(audio=0):
            out += [f.to_ndarray().reshape(-1) for f in rs.resample(frame)]
        out += [f.to_ndarray().reshape(-1) for f in rs.resample(None)]
    return np.concatenate(out).astype(np.float32) / 32768.0


def _load_audio(path, log):
    """把视频里的声音读成 16 kHz 单声道。自己读，不依赖 faster-whisper 自带的读法（它和新版解码库不兼容）。
    有 ffmpeg 用 ffmpeg，没有就用随 faster-whisper 一起装的 PyAV。"""
    err = None
    for fn in (_audio_ffmpeg, _audio_av):
        try:
            a = fn(path)
            if len(a):
                return a
        except Exception as e:
            err = e
    raise RuntimeError(f"读不了这个视频的声音（{err}）")


def _transcribe_fw(video, cfg, prompt, log):
    """faster-whisper：有英伟达显卡就用显卡，没有（或显卡的运行库不全）就用 CPU。
    返回和 mlx-whisper 一样的结构，后面的处理不用分开写。"""
    from faster_whisper import WhisperModel
    name = cfg.get("asr_model_fw") or MODEL_FW
    tries = [("cpu", "int8")] if cfg.get("asr_device") == "cpu" else [("auto", "default"), ("cpu", "int8")]
    audio = _load_audio(video, log)
    err = None
    for dev, ctype in tries:
        try:
            model = WhisperModel(name, device=dev, compute_type=ctype,
                                 cpu_threads=min(8, os.cpu_count() or 4))
            segs, _ = model.transcribe(
                audio,
                language=cfg.get("asr_language") or "zh",
                word_timestamps=True,
                condition_on_previous_text=False,
                initial_prompt=prompt,
            )
            out = []
            for g in segs:
                out.append({"text": g.text, "no_speech_prob": g.no_speech_prob, "avg_logprob": g.avg_logprob,
                            "words": [{"word": w.word, "start": w.start, "end": w.end} for w in (g.words or [])]})
            return {"segments": out}
        except Exception as e:          # 显卡跑不起来（缺 cuDNN 之类）：换 CPU 再试一次
            err = e
            if dev != "cpu":
                log(f"  显卡识别没跑起来（{str(e)[:80]}），改用 CPU…")
    raise err


def _cache_path(video):
    d, name = os.path.split(os.path.abspath(video))
    return os.path.join(d, "." + name + ".words.json")


def transcribe_words(video, cfg=None, log=print, cache=None):
    """返回每个词的时间 [{w, start, end}]。默认不留任何缓存，每次重新识别。
    config.json 里写 "asr_cache": true 才会把结果存到视频旁边的隐藏文件里（.视频名.words.json），第二次直接读。"""
    cfg = cfg or {}
    if cache is None:
        cache = bool(cfg.get("asr_cache"))
    st = os.stat(video)
    key = [st.st_size, int(st.st_mtime), cfg.get("asr_model") or MODEL, cfg.get("asr_hotwords") or "", backend()]
    cp = _cache_path(video)
    if cache and os.path.exists(cp):
        try:
            with open(cp, encoding="utf-8") as f:
                c = json.load(f)
            if c.get("key") == key:
                return c["words"]
        except Exception:
            pass
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    if cfg.get("hf_endpoint"):          # 下载模型用的镜像站（访问不了 huggingface.co 时填）
        os.environ.setdefault("HF_ENDPOINT", cfg["hf_endpoint"])
    prompt = PROMPT + (cfg.get("asr_hotwords") or "")
    log(f"正在本机识别字幕：{os.path.basename(video)}（第一次运行要加载模型，稍等）…")
    if backend() == "fw":
        r = _transcribe_fw(video, cfg, prompt, log)
    else:
        import mlx_whisper
        path = model_path(cfg.get("asr_model") or MODEL)
        try:
            _load_fast(path)
        except Exception:
            pass   # 加速失败不影响识别，只是慢一点
        r = mlx_whisper.transcribe(
            video,
            path_or_hf_repo=path,
            language=cfg.get("asr_language") or "zh",
            word_timestamps=True,
            condition_on_previous_text=False,   # 防止一句话被循环重复识别
            initial_prompt=prompt,
            verbose=None,
        )
    words = _words(r)
    if cache:
        try:
            with open(cp, "w", encoding="utf-8") as f:
                json.dump({"key": key, "words": words}, f, ensure_ascii=False)
        except OSError:
            pass
    return words


def transcribe(video, cfg=None, log=print, cache=None):
    """返回短句列表 [{start, end, text}]。"""
    cfg = cfg or {}
    return sentences(transcribe_words(video, cfg, log, cache),
                     cfg.get("asr_split_gap", 0.3), cfg.get("asr_max_chars", 24))


def transcribe_to_file(video, cfg=None, log=print, folder=None, heard=None):
    """folder：字幕放到哪个文件夹，不写就放在视频旁边。heard：把逐字时间也记进这个字典，后面校准不用再识别一遍"""
    cfg = cfg or {}
    words = transcribe_words(video, cfg, log)
    if heard is not None:
        heard[video] = words
    sents = sentences(words, cfg.get("asr_split_gap", 0.3), cfg.get("asr_max_chars", 24))
    out = os.path.splitext(video)[0] + ".srt"
    if folder:
        out = os.path.join(folder, os.path.basename(out))
    with open(out, "w", encoding="utf-8") as f:
        f.write(to_srt(sents))
    log(f"  识别出 {len(sents)} 句 → {out}")
    return out


def _cfg():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return {k: v for k, v in json.load(f).items() if not k.startswith("_")}
    return {}


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    import plat
    plat.setup()
    if sys.argv[1:2] == ["--worker"]:
        # 网页版用：在单独的进程里识别，方便随时停止。asr.py --worker 输入视频 输出.json
        src, dst = sys.argv[2], sys.argv[3]
        c = _cfg()
        words = transcribe_words(src, c, log=lambda *a: None, cache=False)
        sents = sentences(words, c.get("asr_split_gap", 0.3), c.get("asr_max_chars", 24))
        with open(dst, "w", encoding="utf-8") as f:
            json.dump({"srt": to_srt(sents), "words": words}, f, ensure_ascii=False)
        sys.exit(0)
    if not sys.argv[1:]:
        sys.exit("用法：python3 asr.py 视频.mp4 [视频2.mp4 …]")
    if not available():
        sys.exit("没装语音识别：" + INSTALL_HINT)
    for v in sys.argv[1:]:
        transcribe_to_file(v, _cfg())
