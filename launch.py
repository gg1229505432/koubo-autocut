#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
口播自动剪辑 · 网页版启动器（macOS 和 Windows 通用）

  双击「启动网页版.command」（Mac）或「启动网页版.bat」（Windows）时运行的就是它：
  启动本地服务（只监听 127.0.0.1），再用浏览器打开页面。关掉这个窗口就停止。

  python launch.py [端口]        # 默认 8765
"""
import os
import socket
import subprocess
import sys
import time
import urllib.request

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import plat  # noqa: E402

plat.setup()

LIBS = {
    "mediabunny.min.mjs": "https://cdn.jsdelivr.net/npm/mediabunny@1.65.2/dist/bundles/mediabunny.min.mjs",
    "pinyin-pro.js": "https://cdn.jsdelivr.net/npm/pinyin-pro@3.28.1/dist/index.js",
}


def ensure_libs():
    """lib/ 里的两个库缺了就补下载（正常情况下随程序自带，不用下）。"""
    d = os.path.join(HERE, "lib")
    os.makedirs(d, exist_ok=True)
    for name, url in LIBS.items():
        dst = os.path.join(d, name)
        if os.path.exists(dst) and os.path.getsize(dst) > 0:
            continue
        print(f"正在下载视频处理库 {name} …", flush=True)
        try:
            # 用系统的 curl：python.org 装的 Python 常常没有根证书
            subprocess.run(["curl", "-fsSL", "--max-time", "60", "-o", dst, url], check=True)
        except Exception:
            plat.rm(dst)
            print("  下载失败，页面会改为在线加载（需要联网）", flush=True)


def port_busy(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def is_ours(url):
    """端口上是不是已经开着的口播自动剪辑。"""
    try:
        with urllib.request.urlopen(url + "api/asr", timeout=2) as r:
            return b'"ok"' in r.read(200)
    except Exception:
        return False


def find_chrome():
    """优先用 Chrome；Windows 上没有 Chrome 就用系统自带的 Edge（内核一样）。"""
    if plat.IS_MAC:
        p = "/Applications/Google Chrome.app"
        return ["open", "-a", "Google Chrome"] if os.path.isdir(p) else None
    if plat.IS_WIN:
        roots = [os.environ.get(k, "") for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        for rel in (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe"):
            for root in roots:
                exe = os.path.join(root, rel)
                if root and os.path.exists(exe):
                    return [exe]
    return None


def open_browser(url):
    cmd = find_chrome()
    try:
        if cmd:
            subprocess.Popen(cmd + [url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
    except OSError:
        pass
    import webbrowser
    webbrowser.open(url)


def config_port():
    """端口默认 8765；被别的程序占用时，可以在 config.json 里改 "port"。"""
    try:
        import json
        with open(os.path.join(HERE, "config.json"), encoding="utf-8") as f:
            return int(json.load(f).get("port") or 8765)
    except Exception:
        return 8765


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else config_port()
    url = f"http://127.0.0.1:{port}/"
    ensure_libs()
    if port_busy(port):
        if is_ours(url):
            print(f"本地服务已在运行，直接打开：{url}")
            open_browser(url)
            return 0
        print(f"{port} 端口被别的程序占用了。请用文本编辑器打开 config.json，把里面的 port 改成别的数字（比如 {port + 134}）再启动")
        return 1
    # 把自己的进程号告诉服务：启动器不在了（窗口被关、被强行结束），服务自己清理并退出
    srv = subprocess.Popen([sys.executable, os.path.join(HERE, "server.py"), str(port)],
                           env=dict(os.environ, AUTOCUT_PARENT=str(os.getpid())))

    def stop(*_):
        if srv.poll() is None:
            srv.terminate()
        sys.exit(0)
    plat.on_stop(stop)
    for _ in range(50):                      # 等服务起来再开浏览器
        if srv.poll() is not None:
            print("本地服务没能启动，错误信息见上。")
            return 1
        if port_busy(port):
            break
        time.sleep(0.1)
    if os.environ.get("AUTOCUT_NO_BROWSER") != "1":
        open_browser(url)
    print(f"口播自动剪辑已打开：{url}")
    print("用完关掉这个窗口即可（或按 Ctrl+C）。", flush=True)
    try:
        return srv.wait()
    except KeyboardInterrupt:
        return 0
    finally:
        if srv.poll() is None:
            srv.terminate()
            try:
                srv.wait(timeout=5)
            except subprocess.TimeoutExpired:
                srv.kill()


if __name__ == "__main__":
    sys.exit(main())
