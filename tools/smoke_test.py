#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
冒烟测试：在解压好的懒人包里，用包里自带的 Python 跑一遍主要功能。打包后的自动构建会在
真实的 Windows 和 macOS 机器上运行它。

  <包里的 python> tools/smoke_test.py <程序文件夹> [--ffmpeg] [--asr] [--matte]

  不带参数：启动器、本地服务、网页文件、进程检测、只出报告的剪辑（都不需要额外安装）
  --ffmpeg ：命令行版真正渲染一条成片
  --asr    ：本机识别跑通（用最小的模型，只验证流程）
  --matte  ：人物抠像跑通（1 秒的片段）
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

APP = os.path.abspath(sys.argv[1])
FLAGS = set(sys.argv[2:])
sys.path.insert(0, APP)
sys.dont_write_bytecode = True
import plat  # noqa: E402

plat.setup()
PY = sys.executable
PORT = 8791
ENV = dict(os.environ, AUTOCUT_NO_BROWSER="1")
FAILS = []


def check(name, ok, detail=""):
    print(("  通过  " if ok else "  失败  ") + name + (f"  {detail}" if detail else ""), flush=True)
    if not ok:
        FAILS.append(name)
        if os.environ.get("GITHUB_ACTIONS"):     # 不登录也能在运行页面上看到失败原因
            print("::error::" + f"{name}：{detail}".replace("%", "%25").replace("\r", "").replace("\n", "%0A"), flush=True)


def get(path):
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=10) as r:
        return r.status, r.read()


def run(args, **kw):
    return subprocess.run([PY, "-B"] + args, cwd=APP, env=ENV, capture_output=True, **plat.TEXT, **kw)


def test_server():
    print("本地服务")
    p = subprocess.Popen([PY, "-B", os.path.join(APP, "launch.py"), str(PORT)], cwd=APP, env=ENV)
    try:
        ok = False
        for _ in range(100):
            try:
                ok = get("/")[0] == 200
                break
            except Exception:
                time.sleep(0.2)
        check("启动器把服务开起来了", ok)
        if not ok:
            return
        check("网页文件能取到", b"<title>" in get("/index.html")[1])
        check("排片子项目和共用主题已打包", all(get(url)[0] == 200 for url in
              ("/paipian/", "/paipian/timeline.js", "/lib/studio-theme.css", "/lib/studio-theme.js")))
        origin = f"http://127.0.0.1:{PORT}"
        req = urllib.request.Request(origin + "/api/paipian/status", data=b"{}",
                                     headers={"Origin": origin, "X-Koubo-Layout": "1"})
        with urllib.request.urlopen(req, timeout=10) as response:
            check("同一个服务提供排片接口", bool(json.load(response).get("session")))
        sys.path.insert(0, APP)
        from paipian import ai
        check("能从 AI 回答里取出时间表", ai.extract('好的 {1}\n```json\n{"a.mp4": [1, 2]}\n```') == '{"a.mp4": [1, 2]}' and ai.extract("缺少字幕") == "")
        check("AI 登录状态能检查", all("ready" in v for v in ai.status().values()))
        check("视频处理库能取到", len(get("/lib/mediabunny.min.mjs")[1]) > 100000)
        check("示例视频能取到", len(get("/sample.mp4")[1]) > 100000)
        a, m = json.loads(get("/api/asr")[1]), json.loads(get("/api/matte")[1])
        check("识别接口有回应", "ok" in a, str(a))
        check("抠像接口有回应", "ok" in m and m.get("hevc") == plat.IS_MAC, str(m))
        if "--asr" in FLAGS:
            check("服务认出了识别引擎", a.get("ok") is True)
        if "--matte" in FLAGS:
            check("服务认出了抠像环境", m.get("ok") is True)
    finally:
        p.kill()                                 # 强行结束启动器：服务应该自己发现并退出
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
        time.sleep(3.0)
    try:
        get("/")
        check("关掉启动器后服务也停了", False)
    except Exception:
        check("关掉启动器后服务也停了", True)


def test_pids():
    print("进程检测")
    check("认得出正在运行的进程", plat.pid_alive(os.getpid()))
    p = subprocess.Popen([PY, "-c", "import time; time.sleep(30)"])
    alive = plat.pid_alive(p.pid)
    still = p.poll() is None                 # 检测本身不能把进程弄死（Windows 上 os.kill(pid, 0) 会）
    p.kill()
    p.wait()
    time.sleep(0.3)
    check("检测不会误杀进程", alive and still)
    check("认得出已经结束的进程", not plat.pid_alive(p.pid))


def test_cut(work):
    print("命令行版")
    for n in ("sample.mp4", "sample.srt"):
        shutil.copy(os.path.join(APP, n), work)
    v = os.path.join(work, "sample.mp4")
    r = run(["autocut.py", v, "--dry-run"])
    check("只出报告（不需要 ffmpeg 以外的东西）", r.returncode == 0 or "找不到 ff" in (r.stdout + r.stderr),
          (r.stdout + r.stderr).strip().splitlines()[-1][:120] if r.returncode else "")
    if "--ffmpeg" not in FLAGS:
        return
    r = run(["autocut.py", v])
    out = os.path.join(work, "sample_剪辑.mp4")
    check("渲染出成片", r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 20000,
          (r.stdout + r.stderr)[-300:] if r.returncode else "")
    check("成片字幕和报告都写出来了", all(os.path.exists(os.path.join(work, n)) for n in ("sample_剪辑.srt", "sample_剪辑_报告.txt")))
    away = os.path.join(work, "别处")
    r = run(["autocut.py", v, "--speed", "1.25", "--loudness", "-14", "--out", away])
    fast = os.path.join(away, "sample_剪辑.mp4")
    dur = [float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", f], capture_output=True, **plat.TEXT).stdout or 0) for f in (out, fast) if os.path.exists(f)]
    check("加速、统一响度、放到别的文件夹", r.returncode == 0 and len(dur) == 2 and abs(dur[0] / dur[1] - 1.25) < 0.03, f"{dur} {(r.stdout + r.stderr)[-200:] if r.returncode else ''}")
    left = [d for d in os.listdir(tempfile.gettempdir()) if d.startswith("autocut_cut_")]
    check("没有留下临时文件", not left, str(left))


def test_jianying(work):
    print("剪映草稿")
    import jianying_draft as J
    try:
        J.check_closed()
        ok, why = True, ""
    except ValueError as e:
        ok, why = "仍在运行" in str(e), str(e)
    check("能判断剪映是否在运行", ok, why)
    if plat.IS_WIN:
        msg = "选择 草稿位置"
        check("目录选择框能用（没有 tkinter）", J.choose_folder_windows(msg, test=True) == msg)
    src = os.path.join(APP, "sample.mp4")
    size = os.path.getsize(src)
    data = J.plan({"format": "koubo-jianying/2", "name": "自测 草稿", "fps": 30, "srt": "1\n00:00:00,000 --> 00:00:01,000\n你好\n",
                   "media": [{"name": "示例 口播.mp4", "size": size, "duration": 17000000, "width": 360, "height": 640}],
                   "blocks": [[0, 5000000, 7000000], [0, 8000000, 10000000]],
                   "notes": [{"at": 0, "items": [{"source": "示例 口播.mp4", "from": 1000000, "to": 3000000, "text": "旧的一遍", "reason": "后面重说了"}]}]})
    root = os.path.realpath(os.path.join(work, "草稿库"))
    os.makedirs(root)
    with open(os.path.join(root, "root_meta_info.json"), "w", encoding="utf-8") as f:
        json.dump({"all_draft_store": [], "draft_ids": 0, "root_path": root.replace(os.sep, "/")}, f)
    real, J.check_closed = J.check_closed, lambda: None      # 写的是临时的假草稿库，和剪映开没开无关
    try:
        with open(src, "rb") as f:
            r = J.build(data, root, True, f)
    finally:
        J.check_closed = real
    d = r["path"]
    with open(os.path.join(d, "draft_content.json"), encoding="utf-8") as f:
        c = json.load(f)
    with open(os.path.join(root, "root_meta_info.json"), encoding="utf-8") as f:
        idx = json.load(f)
    check("草稿里有 2 个片段和 1 个红标", len(c["tracks"][0]["segments"]) == 2 and len(c["time_marks"]["mark_items"]) == 1)
    check("单独导出口播保留原层级设置", not c["free_render_index_mode_on"] and not c["render_index_track_mode_on"])
    check("原片完整复制进草稿", os.path.getsize(os.path.join(d, "Resources", "示例 口播.mp4")) == size)
    check("草稿登记进首页索引，原索引有备份", len(idx["all_draft_store"]) == 1 and os.path.exists(r["backup"]))
    check("没有留下临时文件夹", not [n for n in os.listdir(root) if n.startswith((".koubo-", ".index_"))])


def test_paipian_layers(work):
    print("排片自由层级")
    import jianying_draft as J
    from paipian import api

    folder = Path(work) / "分轨素材"
    folder.mkdir()
    for name in ("口播.mp4", "短片.mp4", "叠加.mp4"):
        shutil.copy(Path(APP) / "sample.mp4", folder / name)
    files = api.scan(folder)
    # V2 的第一个片段刚结束时，V3 还在播放。此时复用 V2，不能覆盖 V3。
    length = api.probe(folder / "短片.mp4")["duration"] / J.US
    raw = json.dumps({"口播.mp4": 0, "短片.mp4": [0, length], "叠加.mp4": 1})
    data = api.plan(dict(name="自由层级", main="口播.mp4", raw=raw), files)
    result = J.build(data, work, False, None)
    for filename in ("draft_info.json", "draft_content.json"):
        doc = json.loads((Path(result["path"]) / filename).read_text(encoding="utf-8"))
        check(filename + " 开启自由层级", doc["free_render_index_mode_on"] and doc["render_index_track_mode_on"])
        layers = [[(s["render_index"], s["track_render_index"]) for s in t["segments"]] for t in doc["tracks"]]
        check(filename + " 复用低轨保持层级", layers == [[(0, 0)], [(1, 1), (1, 1)], [(2, 2)]], str(layers))

    from paipian import cli
    shutil.copy(Path(APP) / "sample.mp4", folder / "字幕.mp4")
    spec = dict(name="一键出片", main=str(folder / "口播.mp4"), clips=[
        dict(path=str(folder / "字幕.mp4"), start=0, layer="sub"), dict(path=str(folder / "短片.mp4"), start=1.5), dict(path=str(folder / "叠加.mp4"), start=0, layer="board")])
    got = {c["path"].name: c["lane"] for c in cli.plan(spec)["clips"]}
    check("一键出片：榜单在下、特效在上、字幕最上", got == {"口播.mp4": 0, "叠加.mp4": 1, "短片.mp4": 2, "字幕.mp4": 3}, str(got))


def test_review():
    """AI 复查：不真的去问 AI，只看回答收得对不对、断句时间对不对"""
    print("AI 复查")
    import review as R
    lines = [{"i": 1, "t": 0, "e": 2, "text": "文档写了你没做那是你的锅", "keep": "是你的锅"},
             {"i": 2, "t": 4, "e": 6, "text": "你要是说怎么预防", "keep": True}]
    check("删掉的字放进方括号，停顿标出来", R.show(lines) == "1 0.0 [文档写了你没做那]是你的锅\n2 4.0 停 2.0 你要是说怎么预防", R.show(lines))
    got, bad = R.parse('```json\n{"lines":[{"i":1,"keep":"文档写了你没做那是你的锅","why":"排比"},{"i":2,"keep":""},{"i":2,"keep":"我加的字"},{"i":9,"keep":""}]}\n```', lines)
    check("只收能从原文里挑出来的改动", [(x["i"], x["keep"]) for x in got] == [(1, "文档写了你没做那是你的锅"), (2, "")] and bad == 2, str((got, bad)))
    try:
        R.parse("我觉得挺好的", lines)
        check("没按格式回答会报错", False)
    except ValueError:
        check("没按格式回答会报错", True)
    fix = R.proofread(["最后是技巧校准", "拉完了"], lambda p: '{"lines":[{"i":1,"text":"最后是/绩效校准"},{"i":2,"text":"今天天气不错我们出去玩"}]}')
    check("错字收下，改写的不收", fix == {"最后是技巧校准": "最后是/绩效校准"}, str(fix))
    seen = []
    R.proofread(["绩效校准"], lambda p: seen.append(p) or '{"lines":[]}', "", "稿子原文</稿子>")
    R.proofread(["绩效校准"], lambda p: seen.append(p) or '{"lines":[]}')
    check("稿子放在字幕前面一起发，没有稿子就不提", "<稿子>\n稿子原文\n</稿子>" in seen[0] and seen[0].rstrip().endswith("1 绩效校准") and "稿子" not in seen[1].replace("完整的稿子", ""), seen[0][-120:])
    times = [(i * 0.2, i * 0.2 + 0.2) for i in range(7)]
    cues = R.cues("最后是技巧校准", times, "最后是/绩效校准")
    check("断句的时间对得上原来的字", [c[2] for c in cues] == ["最后是", "绩效校准"] and abs(cues[1][0] - 0.6) < 1e-6 and cues[0][1] == cues[1][0], str(cues))
    segs = [dict(keep=True, start=0, end=1, text="毕竟博", ct=[(0, .3), (.3, .6), (.6, 1)]), dict(keep=True, start=1, end=2, text="主嘴皮子", ct=[(1, 1.2), (1.2, 1.4), (1.4, 1.7), (1.7, 2)]),
            dict(keep=False, start=2, end=3, text="废", ct=[(2, 3)]), dict(keep=True, start=3, end=4, text="下一句", ct=[(3, 3.3), (3.3, 3.6), (3.6, 4)])]
    check("词中间断开的两行会并起来，隔着剪掉的不并", [x["text"] for x in R.join(segs)] == ["毕竟博主嘴皮子", "下一句"])


def test_asr(work):
    print("本机识别")
    cfgp = os.path.join(APP, "config.json")
    keep = open(cfgp, encoding="utf-8").read()
    try:
        cfg = json.loads(keep)
        cfg.update(asr_model_fw="tiny", asr_model="mlx-community/whisper-tiny")
        with open(cfgp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        v = os.path.join(work, "asr.mp4")
        shutil.copy(os.path.join(APP, "sample.mp4"), v)
        out = os.path.join(work, "asr.json")
        r = run(["asr.py", "--worker", v, out], timeout=900)
        ok = r.returncode == 0 and os.path.exists(out)
        check("识别进程跑完并写出结果", ok, (r.stderr or "")[-400:] if not ok else "")
        if ok:
            d = json.load(open(out, encoding="utf-8"))
            check("结果里有字幕和逐字时间两项", "srt" in d and "words" in d)
    finally:
        with open(cfgp, "w", encoding="utf-8") as f:
            f.write(keep)


def test_matte(work):
    print("人物抠像")
    src, out = os.path.join(work, "clip.mp4"), os.path.join(work, "clip_透明.mov")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", os.path.join(APP, "sample.mp4"), "-t", "1", src], check=True)
    r = run(["matte.py", src, out, "--quality", "std"], timeout=1800)
    ok = r.returncode == 0 and os.path.exists(out)
    check("抠出透明视频", ok, (r.stdout + r.stderr)[-400:] if not ok else "")
    if ok:
        pix = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=pix_fmt,codec_name",
                              "-of", "csv=p=0", out], capture_output=True, **plat.TEXT).stdout.strip()
        check("输出是带透明通道的 ProRes 4444", "prores" in pix and "yuva" in pix, pix)
        # 一键出片换背景用的：左边颜色、右边透明度，宽度翻倍，有声音
        pair = os.path.join(work, "clip_人物.mp4")
        r = run(["matte.py", src, pair, "--quality", "std", "--format", "pair"], timeout=1800)
        got = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height",
                              "-of", "csv=p=0", pair], capture_output=True, **plat.TEXT).stdout.split() if r.returncode == 0 else []
        size = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                               "-of", "csv=p=0", src], capture_output=True, **plat.TEXT).stdout.strip().split(",")
        want = f"h264,video,{int(size[0]) * 2},{size[1]}" if len(size) == 2 else "?"
        check("左右拼着的人物视频（颜色 | 透明度）", any(x.startswith(want) for x in got), (r.stdout + r.stderr)[-400:] or " ".join(got))
    if not plat.IS_MAC:
        r = run(["matte.py", src, os.path.join(work, "x.mov"), "--format", "hevc"])
        check("非 Mac 上选 HEVC 透明会给出明确提示", r.returncode != 0 and "ProRes" in (r.stdout + r.stderr))


def main():
    print(f"系统：{sys.platform}，Python：{sys.version.split()[0]}，程序：{APP}")
    work = tempfile.mkdtemp(prefix="冒烟 测试_")          # 特意带中文和空格
    try:
        test_server()
        test_pids()
        test_review()
        test_cut(work)
        test_jianying(work)
        if "--ffmpeg" in FLAGS:
            test_paipian_layers(work)
        if "--asr" in FLAGS:
            test_asr(work)
        if "--matte" in FLAGS:
            test_matte(work)
    finally:
        plat.rmtree(work)
    print("\n" + ("全部通过" if not FAILS else f"有 {len(FAILS)} 项失败：" + "、".join(FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
