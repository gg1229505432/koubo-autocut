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
    check("原片完整复制进草稿", os.path.getsize(os.path.join(d, "Resources", "示例 口播.mp4")) == size)
    check("草稿登记进首页索引，原索引有备份", len(idx["all_draft_store"]) == 1 and os.path.exists(r["backup"]))
    check("没有留下临时文件夹", not [n for n in os.listdir(root) if n.startswith((".koubo-", ".index_"))])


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
    if not plat.IS_MAC:
        r = run(["matte.py", src, os.path.join(work, "x.mov"), "--format", "hevc"])
        check("非 Mac 上选 HEVC 透明会给出明确提示", r.returncode != 0 and "ProRes" in (r.stdout + r.stderr))


def main():
    print(f"系统：{sys.platform}，Python：{sys.version.split()[0]}，程序：{APP}")
    work = tempfile.mkdtemp(prefix="冒烟 测试_")          # 特意带中文和空格
    try:
        test_server()
        test_pids()
        test_cut(work)
        test_jianying(work)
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
