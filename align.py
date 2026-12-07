# -*- coding: utf-8 -*-
"""
下刀点校准：字幕（剪映或本机识别）只有整句的起止时间，而且常常不准——
尾音拖长了、开口比字幕早了，都会切掉字。这里做三件事：

  1. 每个字的时间：把字幕的字和本机 Whisper 识别出的字对齐（按拼音/字比对），
     对上的字直接用 Whisper 的时间；没对上的按前后插值。没有 Whisper 时按字数估算。
  2. 句子起止贴着真实的声音：开口往前找到声音开始，结尾往后找到声音结束。
  3. 字幕时间轴整体偏移或倍速（剪映 1.1 倍速识别）时，自动换算到视频时间。
  在哪下刀由 retake.py 决定，这里只提供 quietest()：两个字之间最安静的地方。
"""
import bisect
import subprocess

FR = 0.01   # 能量包络每帧 10ms

try:
    from pypinyin import lazy_pinyin
except ImportError:
    lazy_pinyin = None


def char_tok(c):
    c = c.lower()
    if lazy_pinyin and "一" <= c <= "鿿":
        return lazy_pinyin(c)[0]
    return c


def weight(c):
    return 0.4 if c.isascii() else 1.0   # 英文字母念得比汉字快


# ---------------------------------------------------------------- 能量包络
def envelope(ffmpeg, path):
    """10ms 一帧的音量（dB）。"""
    import numpy as np
    raw = subprocess.run([ffmpeg, "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", "16000",
                          "-f", "f32le", "-"], capture_output=True).stdout
    x = np.frombuffer(raw, dtype=np.float32)
    n = len(x) // 160
    if n == 0:
        return np.zeros(0, dtype=np.float32) - 120
    e = (x[:n * 160].reshape(n, 160).astype(np.float64) ** 2).mean(axis=1)
    return (10 * np.log10(e + 1e-12)).astype(np.float32)


def concat_env(parts, total):
    """多段视频的包络拼成一条：parts = [(起点秒, env)]。"""
    import numpy as np
    out = np.full(int(total / FR) + 2, -120.0, dtype=np.float32)
    for st, e in parts:
        o = int(round(st / FR))
        k = max(0, min(len(e), len(out) - o))
        out[o:o + k] = e[:k]
    return out


def auto_db(env):
    """按这条视频自己的音量定静音阈值：底噪和说话音量的中间。
    录音很干净（底噪 -85 dB）时，字和字之间的小凹陷（-45 dB）不会再被当成停顿。"""
    import numpy as np
    e = np.asarray(env)[::4]
    e = e[e > -100]
    if len(e) < 100:
        return -35
    lo, hi = float(np.percentile(e, 10)), float(np.percentile(e, 90))
    return int(round(min(-30.0, max(-60.0, lo + 0.5 * (hi - lo)))))


def db_of(cfg, env):
    """配置里的静音阈值；"auto" 时按这条视频算。"""
    db = cfg.get("silence_db", "auto")
    if isinstance(db, (int, float)):
        return db
    return auto_db(env) if env is not None and len(env) else -35


def _db(env, t):
    i = int(t / FR)
    return float(env[i]) if 0 <= i < len(env) else -120.0


def quietest(env, a, b, db):
    """[a, b] 里最适合下刀的地方：有静音就返回 (静音起, 静音止)，否则返回最安静 30ms 的中点。"""
    if env is None or len(env) == 0 or b <= a:
        m = (a + b) / 2
        return m, m
    i0, i1 = max(0, int(a / FR)), min(len(env) - 1, int(b / FR))
    if i1 <= i0:
        m = (a + b) / 2
        return m, m
    # 最长的一段静音
    best, run = None, None
    for i in range(i0, i1 + 1):
        if env[i] < db:
            run = (run[0], i) if run else (i, i)
            if best is None or run[1] - run[0] > best[1] - best[0]:
                best = run
        else:
            run = None
    if best and best[1] - best[0] >= 3:
        # 静音可能延伸到搜索范围外，往两边扩到真实边界
        s, e = best
        while s > 0 and env[s - 1] < db:
            s -= 1
        while e + 1 < len(env) and env[e + 1] < db:
            e += 1
        return max(s * FR, a - 0.3), min((e + 1) * FR, b + 0.3)
    # 没有静音：找最安静的 30ms
    lo, pos = 1e9, i0
    for i in range(i0, max(i0 + 1, i1 - 2)):
        v = float(env[i] + env[min(i + 1, i1)] + env[min(i + 2, i1)])
        if v < lo:
            lo, pos = v, i
    m = (pos + 1.5) * FR
    return m, m


# ---------------------------------------------------------------- 字级时间
def whisper_chars(words):
    """Whisper 的词 → 每个字 (tok, t0, t1)。"""
    out = []
    for w in words:
        cs = [c for c in w["w"] if c.isalnum()]
        if not cs:
            continue
        ws = [weight(c) for c in cs]
        tot, acc = sum(ws), 0.0
        span = max(0.0, w["end"] - w["start"])
        for c, x in zip(cs, ws):
            t0 = w["start"] + span * acc / tot
            acc += x
            out.append((char_tok(c), t0, w["start"] + span * acc / tot))
    return out


def estimate(seg, chars):
    ws = [weight(c) for c in chars]
    tot, acc, out = sum(ws) or 1, 0.0, []
    d = seg["end"] - seg["start"]
    for x in ws:
        t0 = seg["start"] + d * acc / tot
        acc += x
        out.append((t0, seg["start"] + d * acc / tot))
    return out


def align(seg, chars, wc, wc_t0):
    """字幕这一句的每个字 → (t0, t1)。返回 (时间表, 是否对齐成功)。"""
    est = estimate(seg, chars)
    if not wc:
        return est, False
    lo = bisect.bisect_left(wc_t0, seg["start"] - 1.2)
    hi = bisect.bisect_right(wc_t0, seg["end"] + 1.2)
    win = wc[lo:hi]
    n, m = len(chars), len(win)
    if n == 0 or m == 0:
        return est, False
    tok = [char_tok(c) for c in chars]
    # 最长公共子序列；字数一样多时，选时间离字幕估计最近的对法（重说时同样的字会出现好几遍）
    cnt = [[0] * (m + 1) for _ in range(n + 1)]
    cost = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        ei = (est[i - 1][0] + est[i - 1][1]) / 2
        for j in range(1, m + 1):
            c, k = cnt[i - 1][j], cost[i - 1][j]
            if cnt[i][j - 1] > c or (cnt[i][j - 1] == c and cost[i][j - 1] < k):
                c, k = cnt[i][j - 1], cost[i][j - 1]
            if tok[i - 1] == win[j - 1][0]:
                c2 = cnt[i - 1][j - 1] + 1
                k2 = cost[i - 1][j - 1] + abs((win[j - 1][1] + win[j - 1][2]) / 2 - ei)
                if c2 > c or (c2 == c and k2 < k):
                    c, k = c2, k2
            cnt[i][j], cost[i][j] = c, k
    if cnt[n][m] < max(2, 0.5 * n):
        return est, False
    match = [None] * n
    i, j = n, m
    while i > 0 and j > 0:
        if (tok[i - 1] == win[j - 1][0] and cnt[i][j] == cnt[i - 1][j - 1] + 1
                and abs(cost[i][j] - cost[i - 1][j - 1]
                        - abs((win[j - 1][1] + win[j - 1][2]) / 2
                              - (est[i - 1][0] + est[i - 1][1]) / 2)) < 1e-9):
            match[i - 1] = (win[j - 1][1], win[j - 1][2])
            i, j = i - 1, j - 1
        elif cnt[i - 1][j] == cnt[i][j] and abs(cost[i - 1][j] - cost[i][j]) < 1e-9:
            i -= 1
        else:
            j -= 1
    # 没对上的字：在前后对上的字之间按字数插值
    out = list(match)
    k = 0
    while k < n:
        if out[k] is not None:
            k += 1
            continue
        e = k
        while e < n and out[e] is None:
            e += 1
        a = out[k - 1][1] if k > 0 else min(seg["start"], out[e][0] if e < n else seg["start"])
        b = out[e][0] if e < n else max(seg["end"], a)
        ws = [weight(c) for c in chars[k:e]]
        tot, acc = sum(ws), 0.0
        for q, x in zip(range(k, e), ws):
            t0 = a + (b - a) * acc / tot
            acc += x
            out[q] = (t0, a + (b - a) * acc / tot)
        k = e
    return out, True


def refine(segs, words, env, cfg):
    """给每句加上字级时间 s["ct"]，并把句子起止贴到真实的声音上。"""
    wc = whisper_chars(words or [])
    wc_t0 = [x[1] for x in wc]
    db = db_of(cfg, env)
    n_al = 0
    for s in segs:
        s["chars"] = [c for c in s["text"] if c.isalnum()]
        s["ct"], ok = align(s, s["chars"], wc, wc_t0)
        s["aligned"] = ok
        n_al += ok
        if ok and s["ct"]:
            # 两边都不缩：剪映和 Whisper 谁说得更早/更晚就信谁，后面再贴到真实声音上
            s["start"] = min(s["start"], s["ct"][0][0])
            s["end"] = max(s["end"], s["ct"][-1][1])
    if env is None or len(env) == 0:
        return n_al
    # 起止贴到真实声音：开口往前追到声音开始，结尾往后追到声音结束
    for i, s in enumerate(segs):
        prev = segs[i - 1] if i and segs[i - 1].get("clip") == s.get("clip") else None
        nxt = segs[i + 1] if i + 1 < len(segs) and segs[i + 1].get("clip") == s.get("clip") else None
        lo = prev["end"] if prev else s["start"] - 0.5
        hi = nxt["start"] if nxt else s["end"] + 0.8
        t = s["start"]
        if _db(env, t) >= db:
            while t - FR > max(lo, s["start"] - 0.5) and _db(env, t - FR) >= db:
                t -= FR
        else:
            while t < s["end"] and _db(env, t) < db:
                t += FR
            if t >= s["end"]:
                t = s["start"]
        e = s["end"]
        if _db(env, e) >= db:
            while e + FR < min(hi, s["end"] + 0.8) and _db(env, e + FR) >= db:
                e += FR
        else:
            while e > t and _db(env, e) < db:
                e -= FR
            e = e + FR if e > t else s["end"]
        s["start"], s["end"] = t, max(e, t + 0.05)
    # 相邻两句重叠了（中间没有停顿）：在两句之间最安静的地方分开
    for i in range(1, len(segs)):
        p, s = segs[i - 1], segs[i]
        if p.get("clip") == s.get("clip") and p["end"] > s["start"]:
            q0, q1 = quietest(env, s["start"], p["end"], db)
            p["end"], s["start"] = max(q0, p["start"] + 0.05), min(q1, s["end"] - 0.05)
    return n_al


def fit_timeline(segs, words):
    """字幕的时间轴和视频对不上时（比如剪映里按 1.1 倍速识别再导出），
    用"字幕里和本机识别里都只出现一次的三字词"配对，拟合 视频时间 = a × 字幕时间 + b。
    返回 (a, b, 配上的对数)；对不上返回 None。"""
    sc = []
    for s in segs:
        chars = [c for c in s["text"] if c.isalnum()]
        for c, (t0, t1) in zip(chars, estimate(s, chars)):
            sc.append((char_tok(c), (t0 + t1) / 2))
    wc = [(t, (a + b) / 2) for t, a, b in whisper_chars(words or [])]

    def grams(xs):
        g = {}
        for i in range(len(xs) - 2):
            g.setdefault((xs[i][0], xs[i + 1][0], xs[i + 2][0]), []).append(xs[i + 1][1])
        return {k: v[0] for k, v in g.items() if len(v) == 1}

    gs, gw = grams(sc), grams(wc)
    pts = sorted((gs[k], gw[k]) for k in gs.keys() & gw.keys())
    if len(pts) < 12:
        return None
    # 稳健拟合：相隔够远的点两两求斜率取中位数，再去掉离群点用最小二乘
    step = max(1, len(pts) // 150)
    sub = pts[::step]
    span = sub[-1][0] - sub[0][0]
    slopes = sorted((y2 - y1) / (x2 - x1) for i, (x1, y1) in enumerate(sub)
                    for x2, y2 in sub[i + 1:] if x2 - x1 > span * 0.2)
    if not slopes:
        return None
    a = slopes[len(slopes) // 2]
    b = sorted(y - a * x for x, y in pts)[len(pts) // 2]
    inl = [(x, y) for x, y in pts if abs(y - (a * x + b)) < 1.0]
    if len(inl) < max(12, 0.4 * len(pts)):
        return None
    n = len(inl)
    mx, my = sum(x for x, _ in inl) / n, sum(y for _, y in inl) / n
    vx = sum((x - mx) ** 2 for x, _ in inl)
    if vx <= 0:
        return None
    a = sum((x - mx) * (y - my) for x, y in inl) / vx
    return a, my - a * mx, n


def fix_timeline(segs, words, log=print):
    """字幕时间轴有整体偏移/倍速时自动换算到视频时间。多段视频按每段分别处理。返回是否改动。"""
    changed = False
    for ci in sorted({s.get("clip", 0) for s in segs}):
        ss = [s for s in segs if s.get("clip", 0) == ci]
        if not ss:
            continue
        lo, hi = ss[0]["start"] - 30, ss[-1]["end"] * 1.3 + 30
        ws = [w for w in words if lo <= w["start"] <= hi]
        fit = fit_timeline(ss, ws)
        if not fit:
            continue
        a, b, n = fit
        if abs(a - 1) < 0.004 and abs(b) < 0.25:
            continue
        for s in ss:
            s["start"], s["end"] = a * s["start"] + b, a * s["end"] + b
        changed = True
        speed = f"按 {a:.2f} 倍速" if abs(a - 1) >= 0.004 else ""
        shift = f"整体偏了 {b:+.2f} 秒" if abs(b) >= 0.25 or not speed else ""
        log(f"  字幕时间轴和视频对不上（{'、'.join(x for x in (speed, shift) if x)}，"
            f"{n} 处对照），已自动换算到视频时间")
    return changed
