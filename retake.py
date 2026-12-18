# -*- coding: utf-8 -*-
"""
判重（第二版）：把整段口播看成一串字，在任意位置找"重新开口"。

规则（从你手剪的成片里总结出来的）：
  1. 某处开始说的话，开头和前面某处一样（前几个字相同），而且前面那一段
     几乎都被后面这一遍覆盖 → 前面那段是旧版本，整段删掉
     （包括说一半的残句、中间的"噢不对"）。重说时多几个词、换几个词都没关系。
  2. 重说可能隔很久才录（比如 8 分钟后）：这时只删旧的那几句，中间的内容不动。
  3. 只念数字的试音（"1234567"）删掉。

输入是已经校准过逐字时间的句子（align.refine 之后的 segs），
输出是切成小段的 pieces，每段带 keep / why，交给 build_blocks 下刀。
"""
import re

from align import char_tok, db_of, quietest

ORD = re.compile(r"第[零一二三四五六七八九十百两\d]+")

DEFAULT = {
    "rt_window": 90,        # 近距离重说：往前找多少秒
    "rt_cover": 0.75,       # 旧的一遍至少有这么多被新的一遍覆盖
    "rt_far_cover": 0.88,   # 隔得远的重说要更像才算
    "rt_far_min": 8,        # 隔得远的重说，旧的那句至少几个字
    "rt_min_old": 3,        # 旧版本至少几个字（两个字的"一步一步"不算）
    "rt_dense": 0.4,        # 新的一遍里对上的字至少占这么多（防止零散的字碰巧对上）
    "rt_filler": 6,         # 旧的一遍后面、重来之前，最多容忍几个字的嘟囔（"呃说错了"）
    "rt_verify": 5,         # 复查：删掉的句子里连着这么多个两字组合在最后留下的内容里都找不到 → 恢复（0 = 不复查）
    "rt_union": 1,          # 第二遍：每一对单独判断再合并
    "rt_island": 0.8,       # 夹在删掉的重说中间、和前面保留的一句重复这么多 → 口误，删掉
    "rt_line": 0.65,        # 按字幕行比：一行有这么多在后面几行里又说了 → 删（0 = 不用）
    "rt_line_tail": 3,      # 按行比删掉时，句尾没在后面再说过、至少这么多字就留着（0 = 整行删）
    "rt_restart": 0.6,      # 句首几个字马上重来，覆盖这么多就删前面那几个字（0 = 不用）
    "rt_line_ahead": 4,     # 往后看几行
    "rt_line_win": 30,      # 往后看多少秒
    "rt_line_min": 3,       # 至少几个字的行才比
    "rt_line_dense": 0.5,
    "rt_orphan": 2,         # 一句前面都删了、只剩句尾这么多字，下一句是保留的 → 尾巴也删
    "rt_frag": 6,           # 前后都停顿、不超过这么多字的半句，后面很快又完整说了 → 删
    "rt_far_gap": 30,       # 隔多少秒以后的重录，只删和后面几乎一样的那几句
}


def _lcs_row(a, b):
    row = [0] * (len(b) + 1)
    for x in a:
        diag = 0
        for j, y in enumerate(b, 1):
            cur = row[j]
            row[j] = diag + 1 if x == y else (row[j] if row[j] > row[j - 1] else row[j - 1])
            diag = cur
    return row


def _lcs_hits(a, b):
    """a 里哪些字和 b 对上了（最长公共子序列回溯），返回 a 的下标。"""
    n, m = len(a), len(b)
    D = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            D[i][j] = D[i + 1][j + 1] + 1 if a[i] == b[j] else max(D[i + 1][j], D[i][j + 1])
    out, i, j = [], 0, 0
    while i < n and j < m:
        if a[i] == b[j]:
            out.append(i); i += 1; j += 1
        elif D[i + 1][j] >= D[i][j + 1]:
            i += 1
        else:
            j += 1
    return out


def _stream(segs):
    """所有句子拼成一串字：每个字 (tok, t0, t1, 句号, 句内序号)。"""
    S = []
    for si, s in enumerate(segs):
        chars = [c for c in s["text"] if c.isalnum()]
        ct = s.get("ct")
        if not ct or len(ct) != len(chars):
            from align import estimate
            ct = estimate(s, chars)
        for k, (c, (t0, t1)) in enumerate(zip(chars, ct)):
            S.append({"tok": char_tok(c), "c": c, "t0": t0, "t1": t1, "si": si, "k": k, "ke": k,
                      "keep": True, "why": ""})
    return S



def _coverage(old, new, dense=0.4):
    """旧的一遍被新的一遍覆盖了多少：新的一遍取最合适的长度。
    对上的字不能太散（新的一遍里至少一半多的字是对上的），否则是碰巧有相同的字。"""
    if not old or not new:
        return 0.0, 0
    row = _lcs_row(old, new)
    best, bw = 0.0, 0
    for w in range(1, len(new) + 1):
        c = row[w] / len(old)
        if c > best + 1e-9 and row[w] / w >= dense:
            best, bw = c, w
    return best, bw


def _anchor_ok(old, new):
    """开头要对得上：前两个字相同；长一点的再看前四个字至少对上三个。"""
    if len(old) < 2 or len(new) < 2 or old[0] != new[0] or old[1] != new[1]:
        return False
    if len(old) >= 4:
        return _lcs_row(old[:4], new[:5])[-1] >= 3
    return True


def _lead_in(S, p, r):
    """新的一遍如果停顿后先说了几个引导字（"如果你|帮他们…"），从引导字开始算新的一遍。
    引导字和新的一遍之间是连着说的；中间又停了（"呃说错了 | 今天…"）就不是引导字。"""
    if S[r]["t0"] - S[r - 1]["t1"] >= 0.25:
        return r
    for i in range(r - 1, max(p, r - 5), -1):
        if S[i]["t0"] - S[i - 1]["t1"] >= 0.25:
            return i
    return r


def _try_pair(S, toks, p, r, cfg, only_kept, ko=0, kn=0):
    th = cfg.get("rt_cover", DEFAULT["rt_cover"])
    mn = cfg.get("rt_min_old", DEFAULT["rt_min_old"])
    if (not (ko or kn) and p > 0 and toks[p - 1] == toks[r - 1] and (S[p - 1]["keep"] or not only_kept)
):
        return None                    # 往前挪一个字对得更齐，交给那一对去判
    short_restart = cfg.get("rt_restart", DEFAULT["rt_restart"]) and _quick(S, p, r)
    rc = r if short_restart else _lead_in(S, p, r)   # 句首几个字马上重来，中间不会有引导字
    idx = [i for i in range(p, rc) if S[i]["keep"] or not only_kept]
    old = [toks[i] for i in idx]
    if len(old) < mn and not (len(old) == 2 and S[r]["t0"] - S[r - 1]["t1"] >= 0.15):
        return None
    restart = short_restart and rc == idx[-1] + 1       # 一句话开头说了几个字马上重来（"你半夜你半夜修好…"、"观察中观察者模式"）
    if not restart and cfg.get("rt_short", 1) and len(old) <= 4 and p > 0 and S[p]["t0"] - S[p - 1]["t1"] < 0.2:
        return None                    # 句子中间很短的一截重复："工厂的工厂"、"负责兼容负责兼容"是故意的
    if len(old) > 120:
        return None
    new = toks[r:r + int(len(old) * 1.6) + 4]
    if not _anchor_ok(old[ko:], new[kn:]):
        return None
    dense = cfg.get("rt_dense", DEFAULT["rt_dense"])
    cov, w = _coverage(old, new, dense)
    if restart and cov >= cfg.get("rt_restart", DEFAULT["rt_restart"]):
        cov = max(cov, th)
    if cov < th:
        # 旧的一遍说完、停了一下，又嘟囔了几句（"呃不对，我重新说"）才重来：
        # 停顿之前那部分被覆盖就算，嘟囔的也一起删
        tail_max = cfg.get("rt_filler", DEFAULT["rt_filler"])
        # 嘟囔完要停一下才重来；和后面连着说的（"一改三轮啊他|的想法…"）是新的一遍的开头，不是嘟囔
        mumble_ok = S[r]["k"] == 0 or S[r].get("pb", S[r]["t0"] - S[r - 1]["t1"]) >= cfg.get("rt_filler_pause", 0.15)
        for j in range(len(idx) - 1, 2, -1) if mumble_ok else ():
            if len(idx) - j > tail_max:
                break
            if j <= 4 and p > 0 and S[p]["t0"] - S[p - 1]["t1"] < 0.2:
                break                  # 剩下的太短又在句子中间（"第一个问题|我们来看第二个问题"），不算
            if S[idx[j]]["t0"] - S[idx[j - 1]]["t1"] >= 0.25:
                c2, w2 = _coverage(old[:j], toks[r:r + int(j * 1.6) + 4], dense)
                if c2 >= th:
                    cov, w = c2, w2
                    break
        if cov < th:
            return None
    # "我们来看第一个问题" 和 "我们来看第二个问题" 只差序号，不是重说
    mine = set(ORD.findall("".join(S[i]["c"] for i in idx)))
    theirs = set(ORD.findall("".join(x["c"] for x in S[r:r + w])))
    if mine and theirs and not (mine & theirs):
        return None
    preview = "".join(x["c"] for x in S[r:r + min(w, 14)])
    return idx, (r, idx[-1] - idx[0] + 1 != len(idx)), f"后面重说了：「{preview}…」（旧的这遍 {cov:.0%} 都被覆盖）"


def _quick(S, p, r):
    """同一句开头几个字之内马上重来。"""
    return r - p <= 4 and S[p]["si"] == S[r]["si"] and S[p]["k"] == 0


def find_retakes(S, cfg):
    """找"重新开口"：某处开头和前面某处一样，前面那一遍几乎都被这一遍覆盖 → 删前面那一遍。
    两遍扫描：
      ① 从前往后，已经删掉的字不算（"A 废话 废话 A'"：中间几遍删完以后 A 和 A' 直接比）；
      ② 每一对单独在原文上比，取并集（"A A' A''"：每一遍都由紧跟它的下一遍来判）。
    """
    n = len(S)
    win = cfg.get("rt_window", DEFAULT["rt_window"])
    toks = [x["tok"] for x in S]
    keys = {}
    for r in range(n - 1):
        keys.setdefault((toks[r], toks[r + 1]), []).append(r)

    def cands(r):
        out = []
        for p in keys[(toks[r], toks[r + 1])]:
            if p >= r:
                break
            if S[r]["t0"] - S[p]["t0"] <= win:
                out.append((p, 0, 0))
        # 同一句里几个字之内马上重来的（"观察中|观察者"）先比，免得被更早的同样开头抢走
        if out and _quick(S, out[-1][0], r):
            out.insert(0, out.pop())
        yield from out

    for r in range(n - 1):              # ①
        for p, ko, kn in cands(r):
            if not S[p]["keep"]:
                continue
            hit = _try_pair(S, toks, p, r, cfg, True, ko, kn)
            if hit:
                for i in hit[0]:
                    S[i]["keep"], S[i]["by"], S[i]["why"] = False, hit[1], hit[2]
                if not _quick(S, p, r):
                    break               # 句内马上重来的那一对不算数，还要接着看更早的旧版本
    if cfg.get("rt_union", DEFAULT["rt_union"]):
        hits = []
        for r in range(n - 1):          # ②
            for p, ko, kn in cands(r):
                hit = _try_pair(S, toks, p, r, cfg, False, ko, kn)
                if hit:
                    hits.append((p, r, hit))
                    if not _quick(S, p, r):
                        break
        extra = {}
        for p, r, hit in hits:
            for i in hit[0]:
                extra.setdefault(i, (hit[1], hit[2]))
        for i, (by, why) in extra.items():
            if S[i]["keep"]:
                S[i]["keep"], S[i]["by"], S[i]["why"] = False, by, why
    return S


def _pauses(S, env, db):
    """每个字前面真实的停顿（秒）：两字之间音量低于静音阈值的最长一段。"""
    fr = 0.01
    if S:
        S[0]["pb"] = 9.0
    for a, b in zip(S, S[1:]):
        if env is None or len(env) == 0:
            b["pb"] = max(0.0, b["t0"] - a["t1"])
            continue
        i0 = max(0, int((min(a["t1"], b["t0"]) - 0.1) / fr))
        i1 = min(len(env), int((max(a["t1"], b["t0"]) + 0.1) / fr) + 1)
        best = run = 0
        for v in env[i0:i1]:
            run = run + 1 if v < db else 0
            best = max(best, run)
        b["pb"] = max(best * fr, b["t0"] - a["t1"])


def drop_fragments(S, cfg):
    """孤零零的半句（前后都停顿、很短），后面很快又完整说了 → 是说一半放弃的残句，删掉
    （"它是真"、"观察中"、"啊没有工位"）。"""
    F = int(cfg.get("rt_frag", DEFAULT["rt_frag"]))
    if not F:
        return S
    P = cfg.get("rt_frag_pause", 0.35)
    n = len(S)
    kept = [i for i, x in enumerate(S) if x["keep"]]
    phrases, cur = [], []
    for a, b in zip([None] + kept, kept):
        if a is not None and (b != a + 1 or S[b].get("pb", 0) >= P):
            phrases.append(cur)
            cur = []
        cur.append(b)
    if cur:
        phrases.append(cur)
    for k, ph in enumerate(phrases):
        if not (3 <= len(ph) <= F) or k + 1 >= len(phrases):
            continue
        t_end = S[ph[-1]]["t1"]
        hay = [S[i]["tok"] for q in phrases[k + 1:] for i in q if S[i]["t0"] <= t_end + 20][:len(ph) * 3 + 12]
        old = [S[i]["tok"] for i in ph]
        cov, _ = _coverage(old, hay, 0.6)
        if cov >= 0.75:
            for i in ph:
                S[i]["keep"], S[i]["why"] = False, "说了半句又停下，后面重新完整说了"
    return S


def _words(toks):
    """连着的英文字母并成一个词（Whisper 常把英文识别错，按字母算会被放大）。"""
    out = []
    for t in toks:
        if out and t.isascii() and t.isalpha() and out[-1].isascii() and out[-1].isalpha():
            out[-1] += t
        else:
            out.append(t)
    return out


def _absent_run(old, hay):
    """旧的一句里，最长连着几个"两字组合"在 hay 里一次都没出现过（不看顺序）。"""
    old, hay = _words(old), _words(hay)
    have = {(a, b) for a, b in zip(hay, hay[1:])}
    best = run = 0
    for bg in zip(old, old[1:]):
        run = 0 if bg in have else run + 1
        best = max(best, run)
    return best


def verify_retakes(S, cfg):
    """复查：删掉的每一句，在最后留下来的内容里要真的有对应的版本。
    "A 的答案 | B 的问题 | 口误把 A 的答案又说了一遍 | B 的问题…"：口误那遍后来也被删了，
    最后留下的 B 里根本没有 A 答案里的那几个字（"防误触设计"）→ A 的答案不该删，恢复。
    结巴、换一两个词都不会触发：只看有没有连着 5 个字以上在后面完全找不到。"""
    run_min = cfg.get("rt_verify", DEFAULT["rt_verify"])
    if not run_min:
        return S
    n = len(S)
    kept0 = [x["keep"] for x in S]      # 用复查前的结果比，恢复一句不影响别的句子
    groups, cur = [], []
    for i, x in enumerate(S):
        if not x["keep"] and "by" in x and cur and i == cur[-1] + 1 \
                and x["by"] is S[cur[-1]]["by"] and x["si"] == S[cur[-1]]["si"]:
            cur.append(i)
        else:
            if cur:
                groups.append(cur)
            cur = [i] if (not x["keep"] and "by" in x) else []
    if cur:
        groups.append(cur)
    restore = set()
    for gi, g in enumerate(groups):
        if len(g) < 3:
            continue
        r, skipped = S[g[0]]["by"]
        if not skipped:
            continue                    # 只复查"中间隔着已删内容才对上"的那种
        hay = [S[j]["tok"] for j in range(r, n) if kept0[j] and S[j]["t0"] <= S[r]["t0"] + cfg.get("rt_window", DEFAULT["rt_window"])]
        if _absent_run([S[i]["tok"] for i in g], hay) >= run_min:
            restore.add(gi)
            # 同一次判断里挨着的一两个字（句尾的"啊"）也一起恢复，不在字中间下刀
            for nb in (gi - 1, gi + 1):
                if 0 <= nb < len(groups) and len(groups[nb]) <= 2 and S[groups[nb][0]]["by"] is S[g[0]]["by"] \
                        and abs(groups[nb][0 if nb > gi else -1] - g[-1 if nb > gi else 0]) == 1:
                    restore.add(nb)
    for gi in restore:
        for i in groups[gi]:
            S[i]["keep"], S[i]["why"] = True, ""
    return S


def find_far_retakes(S, cfg):
    """隔得很远才重录的：按停顿切成短语，旧短语几乎完全出现在后面某处 → 只删这个短语。"""
    th = cfg.get("rt_far_cover", DEFAULT["rt_far_cover"])
    mn = cfg.get("rt_far_min", DEFAULT["rt_far_min"])
    win = cfg.get("rt_window", DEFAULT["rt_window"])
    kept = [i for i, x in enumerate(S) if x["keep"]]
    # 短语：保留的字里，相邻字之间停顿 ≥ 0.35 秒、或句子换了且有停顿，就断开
    phrases, cur = [], []
    for a, b in zip([None] + kept, kept):
        if a is not None and (S[b]["t0"] - S[a]["t1"] >= 0.35 or b != a + 1):
            phrases.append(cur)
            cur = []
        cur.append(b)
    if cur:
        phrases.append(cur)
    toks = [x["tok"] for x in S]
    for ph in phrases:
        if len(ph) < mn:
            continue
        old = [toks[i] for i in ph]
        t_end = S[ph[-1]]["t1"]
        # 在 30 秒以后的后文里找（近处的由 find_retakes 处理）
        later = [i for i in kept if S[i]["t0"] > t_end + cfg.get("rt_far_gap", DEFAULT["rt_far_gap"]) and S[i]["keep"]]
        if not later:
            continue
        hay = [toks[i] for i in later]
        L = len(old)
        hit = None
        for st in range(len(hay) - 1):
            if hay[st] != old[0] or hay[st + 1] != old[1]:
                continue
            cov, w = _coverage(old, hay[st:st + int(L * 1.4) + 3])
            if cov >= th:
                hit = (st, cov, w)
                break
        if hit:
            st, cov, w = hit
            preview = "".join(S[later[j]]["c"] for j in range(st, min(len(later), st + min(w, 14))))
            mm = int(S[later[st]]["t0"] // 60)
            ss = int(S[later[st]]["t0"] % 60)
            for i in ph:
                S[i]["keep"] = False
                S[i]["why"] = f"{mm}:{ss:02d} 处重录了：「{preview}…」（{cov:.0%} 一致）"
    return S


PARTICLES = set("啊呀吧呢嘛啦哦哈嗯哇呐噢")


def drop_islands(S, cfg):
    """夹在一堆删掉的重说中间、孤零零留下的一行，内容和前面已经保留的一行重复
    （"…页面等待的几遍重说 | 你就告诉他这是防误触设计（口误）| 又一遍页面等待…"）→ 口误，删掉；前面那句保留。"""
    th = cfg.get("rt_island", DEFAULT["rt_island"])
    if not th:
        return S
    lines = {}
    for i, x in enumerate(S):
        lines.setdefault(x["si"], []).append(i)
    order = sorted(lines)
    kept_of = lambda si: [i for i in lines[si] if S[i]["keep"]]
    for a in range(1, len(order) - 1):
        U = kept_of(order[a])
        L, R = kept_of(order[a - 1]), kept_of(order[a + 1])
        if len(U) < 4 or len(L) > 1 or len(R) > 1:   # 前后两行都删了（只剩一个语气词也算删了）
            continue
        old = [S[i]["tok"] for i in U]
        t0 = S[U[0]]["t0"]
        for b in range(a - 2, -1, -1):
            P = kept_of(order[b])
            if not P or t0 - S[P[-1]]["t1"] > 60:
                if P:
                    break
                continue
            cov, _ = _coverage(old, [S[i]["tok"] for i in P], 0.5)
            if cov >= th:
                for i in U + L + R:
                    S[i]["keep"], S[i]["why"] = False, "夹在重说中间的口误，和前面已经保留的一句重复"
                break
    return S


def find_line_retakes(S, cfg):
    """按字幕行比：一行（保留的部分）几乎全在后面几行里又说了一遍 → 这一行是旧的一遍。
    不要求开头一样，能认出换了开头、调了语序的重说（"如果你顺手帮他… → 你如果顺手帮他…"）。"""
    th = cfg.get("rt_line", DEFAULT["rt_line"])
    if not th:
        return S
    ahead = int(cfg.get("rt_line_ahead", DEFAULT["rt_line_ahead"]))
    span = cfg.get("rt_line_win", DEFAULT["rt_line_win"])
    mn = int(cfg.get("rt_line_min", DEFAULT["rt_line_min"]))
    units = {}
    for i, x in enumerate(S):
        if x["keep"]:
            units.setdefault(x["si"], []).append(i)
    order = sorted(units)
    toks = [x["tok"] for x in S]
    for a, si in enumerate(order):
        U = [i for i in units[si] if S[i]["keep"]]
        if len(U) < mn:
            continue
        old = [toks[i] for i in U]
        t_end = S[U[-1]]["t1"]
        later = []
        for sj in order[a + 1:a + 1 + ahead]:
            V = [i for i in units[sj] if S[i]["keep"]]
            if V and S[V[0]]["t0"] - t_end <= span:
                later += V
        if not later:
            continue
        cov, w = _coverage(old, [toks[i] for i in later], cfg.get("rt_line_dense", DEFAULT["rt_line_dense"]))
        if cov >= th:
            preview = "".join(S[i]["c"] for i in later[:14])
            cut = U
            tail = int(cfg.get("rt_line_tail", DEFAULT["rt_line_tail"]))
            if tail:
                # 按字拆：只删到最后一个在后面又说过的字；后面没再说过的句尾（够长的话）留着
                hits = _lcs_hits(old, [toks[i] for i in later[:w]])
                last = hits[-1] if hits else len(U) - 1
                if len(U) - 1 - last >= tail:
                    cut = U[:last + 1]
            for i in cut:
                S[i]["keep"], S[i]["why"] = False, f"后面几句里又说了一遍：「{preview}…」（{cov:.0%} 一样）"
    return S


def drop_orphan_tails(S, cfg):
    """一句字幕前面都删了、只剩句尾一两个字，下一句又是保留的新的一遍
    （"[大概你做完了就]大概 | 你做完了就不大概了"）→ 剩下的是旧的一遍的尾巴，一起删。"""
    m = int(cfg.get("rt_orphan", DEFAULT["rt_orphan"]))
    if not m:
        return S
    n = len(S)
    by = {}
    for i, x in enumerate(S):
        by.setdefault(x["si"], []).append(i)
    for si, ids in by.items():
        kept = [i for i in ids if S[i]["keep"]]
        if not kept or len(kept) > m or kept[-1] != ids[-1] or kept[0] == ids[0]:
            continue
        if any(not S[i]["keep"] for i in range(kept[0], ids[-1] + 1)):
            continue
        nxt = ids[-1] + 1
        if nxt < n and S[nxt]["keep"] and S[nxt]["k"] == 0:
            why = next((S[i]["why"] for i in ids if S[i]["why"]), "")
            for i in kept:
                S[i]["keep"], S[i]["why"] = False, why or "旧的一遍剩下的尾巴"
    return S


def tidy_edges(S):
    """不在字中间下刀：
      · 保留的话后面紧跟的语气词（"…没反应|啊"）跟着保留；
      · 同一句里夹在两段保留之间、只有一两个字的删除，也保留（切出来只会是半个字）。"""
    n = len(S)
    for i in range(1, n):
        x, prev = S[i], S[i - 1]
        if not x["keep"] and prev["keep"] and prev["si"] == x["si"] and x["c"] in PARTICLES:
            x["keep"], x["why"] = True, ""
    i = 0
    while i < n:
        if S[i]["keep"]:
            i += 1
            continue
        j = i
        while j < n and not S[j]["keep"] and S[j]["si"] == S[i]["si"]:
            j += 1
        if j - i <= 2 and i > 0 and j < n and S[i - 1]["keep"] and S[j]["keep"] \
                and S[i - 1]["si"] == S[i]["si"] == S[j]["si"]:
            for k in range(i, j):
                S[k]["keep"], S[k]["why"] = True, ""
        i = j
    return S


def drop_mic_checks(S):
    """只有数字的一句（"1234567" 试音）删掉。"""
    by = {}
    for x in S:
        by.setdefault(x["si"], []).append(x)
    for xs in by.values():
        if len(xs) >= 4 and all(x["c"].isdigit() or x["c"] in "一二三四五六七八九十" for x in xs):
            for x in xs:
                if x["keep"]:
                    x["keep"], x["why"] = False, "试音（只念了数字）"
    return S


def to_pieces(segs, S, env, cfg):
    """字级判断 → 每句按留/删切成小段，切点放在两字之间最安静的地方。"""
    db = db_of(cfg, env)
    out = []
    by = {}
    for x in S:
        by.setdefault(x["si"], []).append(x)
    for si, s in enumerate(segs):
        xs = by.get(si)
        if not xs:
            out.append(dict(s, keep=True, why=""))
            continue
        runs = []
        for x in xs:
            if runs and runs[-1][0] == x["keep"]:
                runs[-1][1].append(x)
            else:
                runs.append((x["keep"], [x]))
        bounds = [s["start"]]
        for (_, a), (_, b) in zip(runs, runs[1:]):
            ta, tb = a[-1]["t1"], b[0]["t0"]
            q0, q1 = quietest(env, min(ta, tb) - 0.15, max(ta, tb) + 0.15, db)
            bounds.append((q0, q1))
        bounds.append(s["end"])
        raw = s["text"]
        idx = [i for i, c in enumerate(raw) if c.isalnum()]
        for j, (keep, xs_) in enumerate(runs):
            st = bounds[j] if j == 0 else bounds[j][1]
            en = bounds[j + 1] if j + 1 == len(runs) else bounds[j + 1][0]
            k0, k1 = xs_[0]["k"], xs_[-1]["ke"]
            a = 0 if k0 == 0 else idx[k0]
            b = len(raw) if k1 == len(idx) - 1 else idx[k1 + 1]
            why = next((x["why"] for x in xs_ if x["why"]), "")
            out.append(dict(s, start=st, end=max(en, st + 0.01), text=raw[a:b].strip(),
                            keep=keep, why=why if not keep else "", ct=[(x["t0"], x["t1"]) for x in xs_]))
    return out


def plan(segs, env, cfg, edit=None):
    """edit(S)：规则判完以后再改一遍（AI 复查），改完才下刀"""
    S = _stream(segs)
    drop_mic_checks(S)
    _pauses(S, env, db_of(cfg, env))
    find_retakes(S, cfg)
    verify_retakes(S, cfg)
    drop_fragments(S, cfg)
    find_far_retakes(S, cfg)
    drop_islands(S, cfg)
    find_line_retakes(S, cfg)
    drop_orphan_tails(S, cfg)
    tidy_edges(S)
    if edit:
        edit(S)
    return to_pieces(segs, S, env, cfg)
