# -*- coding: utf-8 -*-
"""
AI 复查：自动剪完以后，让 Claude 或 GPT 通读一遍逐字稿，把规则看不出来的改过来。

规则按"字面重复"判断，两种情况天生分不清：
  · 排比对仗（"文档写了你没做，是你的锅；文档没写你做了，是你多事"）长得像重说，会误删；
  · 换了说法又说一遍、说一半放弃的残句，字面不重复，会漏删。
这些读一遍意思就知道，所以交给 AI。只发逐字稿文字，不发视频和声音。

输入输出都是一行一行的 {"i": 行号, "t": 秒, "text": 原文, "keep": 现在保留的字}；
AI 只回要改的行，改完的 keep 必须能从原文里按顺序挑出来，对不上的不收。
"""
import json
import re

LIMIT = 1500            # 一次最多多少行；再长就分段发

PROMPT = """你是口播视频的剪辑师，帮博主复查自动剪辑的结果。

博主对着镜头录，一句话说坏了就马上重说，所以原片里有很多旧版本、说一半放弃的残句和嘟囔。软件已经按字面重复剪过一遍：方括号 [ ] 里的字是它删掉的，括号外面是留下的。它只看字面像不像，不懂意思，所以会犯两种错，你来改：

**一、误删了，要放回来**
- 排比、对仗的两句长得像，被当成重说删了一句。比如「[文档写了你没做那]是你的锅文档没写你做了是你多事」，「文档写了你没做」和「文档没写你做了」是一对，都要留。「业务说A他说没问题，业务说B他说没问题，业务说C他说没问题」三句都要留。
- 删完以后句子接不上、少了主语或前半句，说明删错了地方。

**二、漏删了，要删掉**
- 同一个意思换了说法又说一遍：留后面那遍完整的，删前面的旧版本，哪怕字面不太一样。
- 说到一半放弃、后面重新说的残句。比如「你要是说怎么预防」后面又有「你要问博主怎么预防」，前面那截删掉。
- 夹在中间、和上下文都接不上的嘟囔和识别乱码。

**怎么判断**
- 把留下来的字从头到尾连起来读，应该是一篇通顺的稿子，每个意思只说一遍，没有断掉的半句。读着别扭的地方就是要改的地方。
- 同一句录了好几遍时，永远留**最后一遍完整的**。前后两遍各有一半时，也优先用后面那遍。
- 每行开头的数字是行号和秒数。「停 2.1」表示这行之前停顿了 2.1 秒，重说之前往往会停一下；一口气连着说出来的相似句子，多半是排比。
- 文字是语音识别出来的，有同音错字，按读音理解，不要因为错字删句子。
- 你不做内容取舍：只说过一遍、意思通顺的话，再啰嗦也留着。语气词「啊呀吧呢」跟着前面的字走，不要单独删。
- 拿不准就不改。

**怎么回答**
只输出一个 JSON，不要解释。只写要改的行，没改的行不要写：
{"lines":[{"i":行号,"keep":"这一行改完以后要留下的全部字","why":"十个字以内的理由"}]}
- keep 只能从这一行的原文（方括号内外都算）里按原来的顺序挑字，原样照抄，不能加字、改字、调顺序，也不要写方括号。
- 整行都删写 "keep": ""。
- 一处要改的地方跨了几行，就把这几行都写上。
- 一处都不用改就输出 {"lines":[]}。

逐字稿：
"""

# 录之前写的稿子：哪句说完整了、听错的字原来是什么，有它就不用猜
SCRIPT = """**录之前写的稿子**
这期录之前写了稿子，附在下面。博主录的时候会临场改词、加几句、跳过几句，所以它只用来{use}，不能照它{never}。
<稿子>
{text}
</稿子>

"""


def with_script(prompt, script, use, never):
    """把稿子放在逐字稿前面。没写稿子就原样"""
    text = str(script or "").strip()[:20000]
    if not text:
        return prompt
    head, tail = prompt.rsplit("\n\n", 1)
    return head + "\n\n" + SCRIPT.format(use=use, never=never, text=text.replace("</稿子>", "")) + tail


_an = re.compile(r"[^\W_]", re.U)


def chars(text):
    return [c for c in str(text or "") if _an.match(c)]


def _hits(text, keep):
    """keep 的每个字在 text 里的位置。同样的字出现几遍时，尽量对到后面、并且连在一起的那段。对不上返回 None。"""
    n, m = len(text), len(keep)
    a, b = [c.lower() for c in text], [c.lower() for c in keep]
    if m > n:
        return None
    # best[j][i]：keep 的前 j 个字全对上、且第 j 个字落在 text 的第 i 个字时，最少断开几次
    INF = 10 ** 9
    prev, back = [INF] * n, []
    for j in range(m):
        cur, frm, low, at = [INF] * n, [-1] * n, INF, -1
        for i in range(n):
            if a[i] == b[j]:
                if j == 0:
                    cur[i] = 0
                else:
                    if low < INF:
                        cur[i], frm[i] = low + 1, at
                    if i and prev[i - 1] <= cur[i]:
                        cur[i], frm[i] = prev[i - 1], i - 1
            if prev[i] <= low:
                low, at = prev[i], i
        back.append(frm)
        prev = cur
    if not m:
        return []
    i = min(range(n), key=lambda k: (prev[k], -k))
    if prev[i] >= INF:
        return None
    out = [i]
    for j in range(m - 1, 0, -1):
        i = back[j][i]
        out.append(i)
    return out[::-1]


def flags(text, keep):
    """这一行每个字留不留。keep 里有原文没有的字返回 None"""
    t = chars(text)
    if keep is True:
        return [True] * len(t)
    if keep is False or keep is None:
        return [False] * len(t)
    h = _hits(t, chars(keep))
    if h is None:
        return None
    h = set(h)
    return [i in h for i in range(len(t))]


def show(lines):
    """逐字稿：删掉的字放进方括号"""
    out, end = [], None
    for L in lines:
        t, f = chars(L["text"]), L.get("flags") or flags(L["text"], L.get("keep", True))
        s, on = "", True
        for c, k in zip(t, f):
            if k != on:
                s += "[" if on else "]"
                on = k
            s += c
        s += "" if on else "]"
        gap = L["t"] - end if end is not None else 0
        out.append(f"{L['i']} {L['t']:.1f} {f'停 {gap:.1f} ' if gap >= 0.5 else ''}{s}")
        end = L.get("e")
    return "\n".join(out)


def parse(reply, lines):
    """AI 的回答 → (要改的行 [{i, keep, why, flags}], 没收的条数)"""
    text = re.sub(r"^```[a-z]*\s*|\s*```$", "", str(reply).strip())
    data, at = None, text.find("{")
    while at >= 0 and data is None:
        try:
            got, _ = json.JSONDecoder().raw_decode(text, at)
            data = got if isinstance(got, dict) and isinstance(got.get("lines"), list) else None
        except ValueError:
            pass
        at = text.find("{", at + 1)
    if data is None:
        raise ValueError("AI 没按格式回答，再试一次")
    by, out, bad = {L["i"]: L for L in lines}, {}, 0
    for x in data["lines"]:
        L = by.get(x.get("i")) if isinstance(x, dict) else None
        if not L or "keep" not in x:
            bad += 1
            continue
        f = flags(L["text"], x["keep"])
        if f is None:
            bad += 1
            continue
        if f != (L.get("flags") or flags(L["text"], L.get("keep", True))):
            out[L["i"]] = {"i": L["i"], "keep": "".join(c for c, k in zip(chars(L["text"]), f) if k),
                           "why": str(x.get("why") or "")[:40], "flags": f}
    return [out[i] for i in sorted(out)], bad


def split(lines, limit=LIMIT):
    """太长的稿子在停顿最久的地方分段，两段之间重叠几行，免得刚好把一组重说拆开"""
    if len(lines) <= limit:
        return [lines]
    half = len(lines) // 2
    cut = max(range(half - limit // 5, half + limit // 5), key=lambda k: lines[k]["t"] - (lines[k - 1].get("e") or lines[k - 1]["t"]))
    return split(lines[:cut], limit) + split(lines[cut:], limit)


def review(lines, ask, log=lambda *a: None, script=""):
    """lines: [{i, t, e?, text, keep}]；ask(提示词) → 回答。返回 (要改的行, 没收的条数)"""
    lines = [dict(L, flags=flags(L["text"], L.get("keep", True))) for L in lines if chars(L.get("text"))]
    if any(L["flags"] is None for L in lines):
        raise ValueError("逐字稿里 keep 和原文对不上")
    if not lines:
        return [], 0
    out, bad = [], 0
    parts = split(lines)
    prompt = with_script(PROMPT, script, "看出哪一遍说完整了、哪半句是放弃的、哪两句本来就是排比", "增删内容：说了但稿子里没有的话照样留着")
    for k, part in enumerate(parts, 1):
        if len(parts) > 1:
            log(f"  第 {k}/{len(parts)} 段…")
        got, b = parse(ask(prompt + show(part)), part)
        out += got
        bad += b
    return out, bad


def editor(ask, log=print, script=""):
    """命令行用：交给 retake.plan 的 edit。出错只提示，保留自动判断的结果，不耽误剪辑"""
    def edit(S):
        by = {}
        for x in S:
            by.setdefault(x["si"], []).append(x)
        lines = [{"i": si + 1, "t": xs[0]["t0"], "e": xs[-1]["t1"], "text": "".join(x["c"] for x in xs),
                  "keep": "".join(x["c"] for x in xs if x["keep"])} for si, xs in by.items()]
        try:
            changes, _ = review(lines, ask, log, script)
        except ValueError as e:
            log(f"  AI 复查没做成：{e}。先按自动判断的剪")
            return
        for c in changes:
            for x, keep in zip(by[c["i"] - 1], c["flags"]):
                if x["keep"] != keep:
                    x["keep"], x["why"] = keep, "" if keep else "AI 复查：" + (c["why"] or "删掉")
        log(f"  AI 改了 {len(changes)} 行" if changes else "  AI 通读了一遍，没有要改的")
        for c in changes:
            log(f"    #{c['i']} {c['why']}：{c['keep'] or '（整行删掉）'}")
    return edit


# ---------------------------------------------------------------- 校对字幕
PROOF = """下面是一条口播视频剪好以后的字幕，一行一句，从头到尾是一篇完整的稿子。字是语音识别出来的，有同音错字和听错的英文。请你校对，再断成适合竖屏的短句。

**校对**
- 先通读全文，弄清在讲什么，再改错字。同一个词前后要写得一样。
- 只改识别错的字：读音相同或相近、放在上下文里明显不通的。比如「哼爆了」→「夯爆了」，「数值报告」→「述职报告」，「写个飞车」→「写个feature」，「没人爱你」（说的是群里没消息）→「没人@你」。
- 英文、数字和专有名词改成通用写法：it works on my machine、code review、prompt、N+1、PBC、360环评、ICU。
- 不润色、不删语气词、不补字、不加标点，口语怎么说就怎么写。拿不准就不改。
{words}
**断句**
- 在说话自然停顿的地方加斜杠 / ，每小句 4 到 12 个字，最好 8 个字左右。语气词「啊呀吧呢」留在前一小句的末尾。
- 不要把一个词、一个英文短语拆到两边。整行本来就短的不用断。

只输出一个 JSON，每一行都要写，行号不变：
{{"lines":[{{"i":1,"text":"说句难听的呀/有些研发领导啊/根本不是在做管理"}}]}}

字幕：
"""


def _tokens(text):
    from align import char_tok
    return [char_tok(c) for c in chars(text)]


def _near(a, b):
    """改之前和改之后读起来像不像（0~1）。英文和汉字互换时读音比不了，只看前后没改的部分"""
    import difflib
    x, y = _tokens(a), _tokens(b)
    if not x or not y:
        return 0
    same = sum(m.size for m in difflib.SequenceMatcher(None, x, y, autojunk=False).get_matching_blocks())
    return same / max(1, min(len(x), len(y)))


def join(segs, gap=0.12, most=60):
    """连着说、没停顿的几行并成一行，免得识别时在词中间断开的地方（"毕竟博 | 主嘴皮子"）留在字幕里"""
    out = []
    for s in segs:
        if not s["keep"] or not s.get("ct"):
            out.append(dict(s) if s["keep"] else None)      # None：中间剪掉了东西，两边不能并
            continue
        p = out[-1] if out else None
        if p and p.get("ct") and p.get("clip") == s.get("clip") and s["ct"][0][0] - p["ct"][-1][1] < gap \
                and len(p["ct"]) + len(s["ct"]) <= most:
            sep = " " if p["text"][-1:].isascii() and s["text"][:1].isascii() else ""
            p.update(text=p["text"] + sep + s["text"], ct=p["ct"] + s["ct"], end=s["end"])
        else:
            out.append(dict(s, ct=list(s["ct"])))
    return [s for s in out if s]


def proofread(texts, ask, words="", script=""):
    """texts：剪好以后每句的文字 → {原文: 改好并断句的文字，小句之间用 / 隔开}。
    改得面目全非的不收，免得 AI 借机改稿子"""
    texts = [str(t).strip() for t in texts]
    if not any(texts):
        return {}
    hint = f"- 这个博主常说的词：{words.strip()}\n" if words and words.strip() else ""
    prompt = with_script(PROOF.format(words=hint), script, "认出听错的字原来是什么（读音对得上的，以稿子的写法为准）", "改掉博主临场换的说法")
    reply = ask(prompt + "\n".join(f"{i} {t}" for i, t in enumerate(texts, 1)))
    text = re.sub(r"^```[a-z]*\s*|\s*```$", "", str(reply).strip())
    try:
        got, _ = json.JSONDecoder().raw_decode(text, text.index("{"))
        rows = got["lines"]
    except (ValueError, KeyError, TypeError):
        raise ValueError("AI 没按格式回答，再试一次")
    fix = {}
    for x in rows:
        try:
            old, new = texts[int(x["i"]) - 1], re.sub(r"[，。！？、；：]+", " ", str(x["text"]))
        except (KeyError, TypeError, ValueError, IndexError):
            continue
        new = "/".join(p.strip() for p in new.split("/") if chars(p))
        flat = new.replace("/", "")
        if new and new != old and len(flat) <= len(old) * 2 + 6 and _near(old, flat) >= 0.5:
            fix[old] = new
    return fix


def cues(text, times, fixed):
    """一句字幕按 fixed 里的 / 拆成几条 [(起, 止, 文字)]。times 是原文每个字的 (起, 止)；
    改过错字以后字数会变，按没改的字对位置"""
    import difflib
    parts = [p for p in (fixed or text).split("/") if p.strip()]
    n = len(times)
    if len(parts) < 2 or n < 2:
        return [(times[0][0], times[-1][1], "".join(parts))] if n else []
    a, b = _tokens(text), _tokens("".join(parts))
    pts = [(0, 0)]
    for m in difflib.SequenceMatcher(None, b, a, autojunk=False).get_matching_blocks():
        pts += [(m.a, m.b), (m.a + m.size, m.b + m.size)] if m.size else [(len(b), n)]
    at, k = [0], 0
    for p in parts[:-1]:
        k += len(chars(p))
        (x0, y0), (x1, y1) = next(((p0, p1) for p0, p1 in zip(pts, pts[1:]) if p0[0] <= k <= p1[0]), (pts[0], pts[-1]))
        at.append(round(y0 + (y1 - y0) * (k - x0) / (x1 - x0)) if x1 > x0 else y1)
    at.append(n)
    out, keep = [], ""
    for p, i, j in zip(parts, at, at[1:]):
        if j <= i:                          # 这一小句在原文里没占到字：并到下一句
            keep += p
            continue
        out.append([times[i][0], times[j - 1][1], keep + p])
        keep = ""
    if keep and out:
        out[-1][2] += keep
    for x, y in zip(out, out[1:]):          # 挨着说的，前一条一直显示到后一条出来，不闪
        if y[0] - x[1] < 0.3:
            x[1] = y[0]
    return [tuple(x) for x in out]


# ---------------------------------------------------------------- 网页用的接口
def handle(handler, route, port):
    """POST /api/review/status · run · proof · login，只接受本机剪辑页面的请求"""
    from paipian import ai
    headers = handler.headers
    host = headers.get("Host")
    if (host not in (f"127.0.0.1:{port}", f"localhost:{port}") or headers.get("Origin") != "http://" + host
            or headers.get("X-Koubo-Review") != "1"):
        return handler._json(403, {"error": "请从本机口播剪辑页面使用 AI 复查。"})
    try:
        amount = int(headers.get("Content-Length", "0"))
        if not 0 < amount <= 8 * 1024 * 1024:
            raise ValueError("请求内容过大或为空")
        req = json.loads(handler.rfile.read(amount))
        if not isinstance(req, dict):
            raise ValueError("请求格式有误")
        if route == "/status":
            return handler._json(200, {"engines": ai.status(), "engine": ai.settings().get("engine") or "claude"})
        if route == "/login":
            ai.open_login(req.get("provider"))
            return handler._json(200, {"ok": True})
        ask = lambda prompt: ai.ask(req.get("provider"), prompt)  # noqa: E731
        if route == "/run":
            changes, skipped = review(req.get("lines") or [], ask, script=req.get("script"))
            for c in changes:
                c.pop("flags")
            return handler._json(200, {"lines": changes, "skipped": skipped})
        if route == "/proof":
            from asr import _cfg
            texts = [str(t) for t in req.get("texts") or []]
            return handler._json(200, {"fix": proofread(texts, ask, str(_cfg().get("asr_hotwords") or ""), req.get("script"))})
        return handler._json(404, {"error": "没有这个接口"})
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError) as exc:
        return handler._json(400, {"error": str(exc) or "AI 复查没成功，再试一次"})
