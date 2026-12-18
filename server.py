#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
口播自动剪辑 · 网页版的本地服务（只监听 127.0.0.1，视频不出这台电脑）

  python3 server.py [端口]

除了提供网页文件，还多一个接口：
  GET  /api/asr                → {"ok": true/false}  本机能不能识别字幕
  POST /api/transcribe?name=x  → 请求体是视频文件，返回 {"srt": "...", "n": 句数, "words": 每个词的时间}
  POST /api/cancel             → 停止正在进行的识别
  POST /api/review/run         → 让 Claude 或 GPT 通读逐字稿，返回要改的行；/api/review/proof 校对字幕错字
识别在单独的进程里跑：点"停止识别"、关掉网页，都会立刻把它停掉。

人物抠像（把剪好的成片变成背景透明的视频，见 matte.py）：
  GET  /api/matte                         → {"ok": 能不能抠像, "model": 模型下好了没}
  POST /api/matte?name=&quality=&fps=&fmt= → 请求体是剪好的成片，开始抠像，返回 {"id", "est": 预计文件大小}
  GET  /api/matte/status?id=              → 进度 {"state": run/done/error/cancelled, "n", "total", ...}
  GET  /api/matte/file?id=                → 下载抠好的透明视频
  POST /api/matte/cancel                  → 停止抠像
不留缓存：传上来的视频和抠好的视频只在处理期间放在系统临时目录里——
  · 识别完（或中途停止）就删掉传上来的视频；
  · 抠像中途停止、出错、关掉网页：立刻删；
  · 抠好的透明视频：浏览器下载完立刻删；
  · 关掉服务（关终端窗口、Ctrl+C）时把还在的全部删掉；上次异常退出留下的，下次启动时清掉。
"""
import atexit
import glob
import json
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import traceback
import uuid
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True               # 不在程序文件夹里生成 __pycache__
import plat  # noqa: E402
plat.setup()

import asr  # noqa: E402
import matte  # noqa: E402

LOCK = threading.Lock()
CUR = {"proc": None, "cancel": False}   # 正在跑的识别进程
TMP = set()                              # 识别用的临时文件（传上来的视频、识别结果），用完就删
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765


def stop_current():
    CUR["cancel"] = True
    p = CUR["proc"]
    if p and p.poll() is None:
        p.kill()


# ---------- 人物抠像：一次只跑一个，文件放系统临时目录 ----------
MJ = {"job": None}
MLOCK = threading.Lock()
MDIR = f"autocut_matte_{os.getpid()}_"


def matte_clear():
    """停掉正在跑的抠像，删掉它的临时文件。"""
    job, MJ["job"] = MJ["job"], None
    if not job:
        return
    job["cancel"] = True
    p = job.get("proc")
    if p and p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            p.kill()
    plat.rmtree(job["dir"])


def sweep():
    """上次没来得及删的临时文件（强制关机、被强杀）：名字里带着进程号，那个进程已经不在了就删掉。"""
    for d in glob.glob(os.path.join(tempfile.gettempdir(), "autocut_*")):
        try:
            pid = int(os.path.basename(d).split("_")[2])
        except (ValueError, IndexError):
            continue
        if not plat.pid_alive(pid):
            plat.rmtree(d) if os.path.isdir(d) else _rm(d)


def cleanup():
    """服务退出时：停掉识别和抠像，临时文件全部删掉。"""
    stop_current()
    matte_clear()
    for f in list(TMP):
        _rm(f)


def matte_run(job, quality, fps, fmt):
    st = job["st"]
    log = os.path.join(job["dir"], "log.txt")
    try:
        with open(log, "w", encoding="utf-8") as lf:
            p = job["proc"] = subprocess.Popen(
                [sys.executable, os.path.join(HERE, "matte.py"), "--worker", job["src"], job["out"], quality, fps, fmt],
                stdout=subprocess.PIPE, stderr=lf, **plat.TEXT)
            for line in p.stdout:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("stage") not in ("done", "error"):
                    st.update(d)
                else:
                    job["last"] = d
            p.wait()
        _rm(job["src"])                      # 成片已经用完，先删掉腾地方
        last = job.get("last") or {}
        if job["cancel"]:
            st.update(state="cancelled")
        elif p.returncode == 0 and last.get("stage") == "done":
            st.update(last, state="done")
            print(f"  抠像完成，{last['size'] / 1e9:.2f} GB，用时 {last['sec']:.0f} 秒", flush=True)
        else:
            err = last.get("error")
            if not err:
                with open(log, encoding="utf-8", errors="ignore") as f:
                    tail = [x for x in f.read().strip().splitlines() if x.strip()]
                err = tail[-1] if tail else "抠像进程出错"
            st.update(state="error", error=err)
            print(f"  抠像失败：{err}", flush=True)
    except Exception as e:
        traceback.print_exc()
        st.update(state="error", error=str(e))
    if st["state"] != "done":
        plat.rmtree(job["dir"])


def _rm(p):
    plat.rm(p)


class H(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=HERE, **kw)

    def log_message(self, *a):
        pass

    def end_headers(self):
        # 不让浏览器缓存页面：程序更新后刷新一下就是新版
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Koubo-Layout", "1")
        super().end_headers()

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _origin_ok(self):
        o = self.headers.get("Origin")
        return o is None or o in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}")

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/api/asr":
            return self._json(200, {"ok": asr.available()})
        if u.path == "/api/matte":
            return self._json(200, {"ok": matte.available(), "model": matte.model_ready(), "hevc": matte.HEVC_OK})
        if u.path in ("/api/matte/status", "/api/matte/file"):
            job = MJ["job"]
            if not job or job["id"] != (parse_qs(u.query).get("id") or [""])[0]:
                return self._json(404, {"state": "gone", "error": "这次抠像的结果已经不在了（服务重启过，或者又开始了新的一次）"})
            if u.path == "/api/matte/status":
                return self._json(200, job["st"])
            return self._matte_file(job)
        return super().do_GET()

    def _matte_file(self, job):
        if job["st"].get("state") != "done" or not os.path.exists(job["out"]):
            return self._json(404, {"error": "还没抠完"})
        self.send_response(200)
        self.send_header("Content-Type", "video/quicktime")
        self.send_header("Content-Length", str(os.path.getsize(job["out"])))
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(job["name"]))
        self.end_headers()
        sent = False
        try:
            with open(job["out"], "rb") as f:
                shutil.copyfileobj(f, self.wfile, 1 << 20)
            self.wfile.flush()
            sent = True
        except OSError:
            pass                                # 浏览器那边取消了下载：先留着，可以再点一次保存
        if sent:                                # 浏览器已经拿到完整的文件：这边的立刻删掉，不留缓存
            with MLOCK:
                if MJ["job"] is job:
                    matte_clear()
            print("  透明视频已交给浏览器，临时文件已删除", flush=True)

    def _matte_start(self, u):
        if not matte.available():
            return self._json(500, {"error": "抠像需要 PyTorch 和 ffmpeg：" + matte.INSTALL_HINT})
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        quality = q.get("quality") if q.get("quality") in matte.LONG_SIDE else "fine"
        fmt = q.get("fmt") if q.get("fmt") in matte.BYTES_PX else "prores"
        fps = q.get("fps") if (q.get("fps") or "").replace(".", "", 1).isdigit() else "src"
        name = os.path.basename(q.get("name") or "口播_剪辑") + "_透明.mov"
        n = int(self.headers.get("Content-Length") or 0)
        with MLOCK:
            matte_clear()
            d = tempfile.mkdtemp(prefix=MDIR)
            job = {"id": uuid.uuid4().hex, "dir": d, "src": os.path.join(d, "in.mp4"), "out": os.path.join(d, "out.mov"),
                   "name": name, "cancel": False, "proc": None, "st": {"state": "run", "stage": "upload"}}
            try:
                if shutil.disk_usage(d).free < n + (1 << 30):
                    raise RuntimeError("磁盘空间不够，放不下这次抠像的临时文件")
                with open(job["src"], "wb") as f:
                    left = n
                    while left > 0:
                        chunk = self.rfile.read(min(left, 1 << 20))
                        if not chunk:
                            break
                        f.write(chunk)
                        left -= len(chunk)
                if left > 0:
                    raise RuntimeError("成片没传完")
                info = matte.probe(job["src"])
                rate = matte.out_fps(info["fps"], None if fps == "src" else float(fps))
                est = matte.estimate(info["w"], info["h"], rate, info["dur"], fmt)
                free = shutil.disk_usage(d).free
                if free < est * 1.15 + (1 << 30):
                    raise RuntimeError(f"磁盘空间不够：透明视频大约 {est / 1e9:.1f} GB，现在只剩 {free / 1e9:.1f} GB。"
                                       "可以把帧率改成 30，或者把格式改成 HEVC 透明（小很多）")
            except Exception as e:
                shutil.rmtree(d, ignore_errors=True)
                return self._json(500, {"error": str(e)})
            MJ["job"] = job
            job["st"].update(stage="model", est=est, total=max(1, round(info["dur"] * rate)), n=0)
            print(f"人物抠像：{name}（{info['w']}×{info['h']}，{rate:g} 帧，{quality}，{fmt}）", flush=True)
            threading.Thread(target=matte_run, args=(job, quality, fps, fmt), daemon=True).start()
        self._json(200, {"id": job["id"], "est": est, "w": info["w"], "h": info["h"], "fps": rate})

    def _client_gone(self):
        try:
            r, _, _ = select.select([self.connection], [], [], 0)
            return bool(r) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True

    def do_POST(self):
        u = urlparse(self.path)
        if not self._origin_ok():
            return self._json(403, {"error": "只接受本机网页的请求"})
        if u.path.startswith("/api/paipian/"):
            from paipian import api
            return api.handle(self, u.path[len("/api/paipian"):], PORT)
        if u.path.startswith("/api/review/"):
            import review
            return review.handle(self, u.path[len("/api/review"):], PORT)
        if u.path in ("/api/jianying/prepare", "/api/jianying/write"):
            import jianying_draft
            return jianying_draft.handle(self, u.path, PORT)
        if u.path == "/api/cancel":
            stop_current()
            return self._json(200, {"ok": True})
        if u.path == "/api/matte":
            return self._matte_start(u)
        if u.path == "/api/matte/cancel":
            with MLOCK:
                job = MJ["job"]
                if job and job["st"].get("state") == "run":
                    job["st"]["state"] = "cancelled"
                matte_clear()
            return self._json(200, {"ok": True})
        if u.path != "/api/transcribe":
            return self._json(404, {"error": "没有这个接口"})
        if not asr.available():
            return self._json(500, {"error": "没装语音识别：" + asr.INSTALL_HINT})
        name = (parse_qs(u.query).get("name") or ["video.mp4"])[0]
        ext = os.path.splitext(name)[1] or ".mp4"
        n = int(self.headers.get("Content-Length") or 0)
        fd, tmp = tempfile.mkstemp(suffix=ext, prefix=f"autocut_asr_{os.getpid()}_")
        out = tmp + ".json"
        TMP.update((tmp, out))
        try:
            with os.fdopen(fd, "wb") as f:
                left = n
                while left > 0:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        break
                    f.write(chunk)
                    left -= len(chunk)
            if left > 0:   # 上传途中被取消
                return
            with LOCK:
                CUR["cancel"] = False
                print(f"识别字幕：{name}", flush=True)
                p = CUR["proc"] = subprocess.Popen(
                    [sys.executable, os.path.join(HERE, "asr.py"), "--worker", tmp, out],
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **plat.TEXT)
                while p.poll() is None:
                    try:
                        p.wait(timeout=0.3)
                    except subprocess.TimeoutExpired:
                        if self._client_gone():   # 网页关了或点了停止
                            stop_current()
                err = p.stderr.read()
                CUR["proc"] = None
                if CUR["cancel"]:
                    print("  已停止", flush=True)
                    return self._json(499, {"error": "已停止识别", "cancelled": True})
                if p.returncode != 0:
                    raise RuntimeError(err.strip().splitlines()[-1] if err.strip() else "识别进程出错")
            with open(out, encoding="utf-8") as f:
                res = json.load(f)
            res["n"] = res["srt"].count("-->")
            print(f"  完成，{res['n']} 句", flush=True)
            self._json(200, res)
        except Exception as e:
            traceback.print_exc()
            self._json(500, {"error": f"识别失败：{e}"})
        finally:
            for f in (tmp, out):
                _rm(f)
                TMP.discard(f)


if __name__ == "__main__":
    sweep()
    atexit.register(cleanup)
    plat.on_console_close(cleanup)                   # Windows：点 × 关窗口时也清
    plat.on_stop(lambda *_: sys.exit(0))             # 关掉终端窗口时也把抠像停掉、临时文件删掉
    parent = int(os.environ.get("AUTOCUT_PARENT") or 0)
    if parent:
        def watch():                                 # 启动器不在了：清理临时文件后退出，不在后台留着
            import time
            while plat.pid_alive(parent):
                time.sleep(1)
            cleanup()
            os._exit(0)
        threading.Thread(target=watch, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    print(f"本地服务已启动：http://127.0.0.1:{PORT}/", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
