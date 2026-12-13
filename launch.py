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


def export_api(url):
    """用无素材的清单检查真实导出接口，不读写草稿或发送视频。"""
    import json
    import urllib.error
    req = urllib.request.Request(url + "api/jianying/prepare", data=b'{"format":"koubo-jianying/2","name":"probe","media":[]}',
        headers={"Origin": url.rstrip("/"), "Content-Type": "application/json", "X-Koubo-Draft": "1"})
    # 回环流量不经过系统代理，也不跟随重定向。
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    try:
        with client.open(req, timeout=2):
            return "unknown"
    except urllib.error.HTTPError as err:
        with err:
            if err.headers.get("X-Koubo-Layout") != "1":
                return "legacy"
            try:
                data = json.loads(err.read(4096))
            except (TypeError, ValueError):
                return "unknown"
            if not isinstance(data, dict):
                return "unknown"
            if err.code == 400 and data.get("error") == "缺少原视频或视频数量过多。":
                return "ready"
            if err.code == 409 and "草稿" in str(data.get("error")):
                return "busy"
            if err.code == 404 and data.get("error") == "没有这个接口":
                return "legacy"
    except OSError:
        pass
    return "unknown"


def available_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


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
    reopen = os.environ.get("AUTOCUT_NO_BROWSER") != "1"
    if port_busy(port):
        state = export_api(url)
        if state in ("ready", "busy"):
            print(f"剪映导出接口已验证 {url}", flush=True)
            if reopen:
                open_browser(url)
            else:
                print("请回原标签页点「生成草稿」，不用刷新。")
            return 0
        if not reopen:
            print(f"{port} 上的服务未通过剪映接口检查。请保留网页，关闭旧的口播服务终端后再运行本脚本。")
            return 1
        # 不结束占用原端口的程序，避免打断用户的其他任务。
        print(f"{port} 上的服务未通过剪映接口检查。将单独启动新版，旧标签页的剪辑不会自动转移。")
        port = available_port()
        url = f"http://127.0.0.1:{port}/"
    # 把自己的进程号告诉服务：启动器不在了（窗口被关、被强行结束），服务自己清理并退出
    srv = subprocess.Popen([sys.executable, os.path.join(HERE, "server.py"), str(port)],
                           env=dict(os.environ, AUTOCUT_PARENT=str(os.getpid())))

    def stop(*_):
        if srv.poll() is None:
            srv.terminate()
        sys.exit(0)
    plat.on_stop(stop)
    for _ in range(100):
        if srv.poll() is not None:
            print("本地服务启动失败，请检查上方提示。")
            return 1
        if port_busy(port):
            if export_api(url) in ("ready", "busy") and srv.poll() is None:
                break
            print(f"本机服务已启动，但剪映导出接口检查失败 {url}")
            srv.terminate()
            srv.wait()
            return 1
        time.sleep(0.1)
    else:
        print("本地服务启动超时。")
        srv.terminate()
        srv.wait()
        return 1
    print(f"剪映导出接口已验证 {url}", flush=True)
    if reopen:
        open_browser(url)
    else:
        print("请保留这个终端。回原网页点「生成草稿」，不用刷新。", flush=True)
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
