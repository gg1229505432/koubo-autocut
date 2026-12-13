#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
打懒人包：程序 + 一份自带的 Python，解压后双击就能用，不用先装任何东西。

  python3 tools/build_release.py windows        # → dist/koubo-autocut-windows-x64.zip（任何系统上都能打）
  python3 tools/build_release.py macos-arm64    # → dist/koubo-autocut-macos-arm64.zip（要在 Mac 上打）
  python3 tools/build_release.py macos-x64      # → dist/koubo-autocut-macos-x64.zip

包里自带的 Python 只用来启动程序；本机识别、人物抠像这些可选功能体积很大（几百 MB 到几 GB），
不放进包里，由用户双击「安装可选功能」按需安装到这份自带的 Python 里。

自带的 Python 来源：
  Windows  python.org 的 embeddable 版 + PyPI 上的 pip
  macOS    astral-sh/python-build-standalone 的 install_only 版
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST = os.path.join(ROOT, "dist")
NAME = "koubo-autocut"
PY_WIN = "3.12.10"
PY_MAC = "3.12"
SKIP_DIRS = ("tools/", ".github/", "dist/")
SKIP_FILES = (".gitignore", ".gitattributes")


def fetch(url, what):
    print(f"  下载 {what}：{url}", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "koubo-autocut-build"})
    tok = os.environ.get("GITHUB_TOKEN")
    if tok and "api.github.com" in url:
        req.add_header("Authorization", "Bearer " + tok)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()
    except Exception:
        # python.org 装的 Python 常常没有根证书：换系统的 curl 再试
        return subprocess.run(["curl", "-fsSL", "--max-time", "300", url], check=True, capture_output=True).stdout


def app_files(target):
    """要放进包里的程序文件：以 git 里登记的为准，去掉另一个系统的启动脚本和打包工具。"""
    out = subprocess.run(["git", "-C", ROOT, "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                         check=True, capture_output=True).stdout.decode("utf-8")
    drop = ".command" if target == "windows" else ".bat"
    files = []
    for f in out.split("\0"):
        if not f or f.endswith(drop) or f in SKIP_FILES or f.startswith(SKIP_DIRS):
            continue
        if os.path.isfile(os.path.join(ROOT, f)):
            files.append(f)
    return sorted(files)


def copy_app(target, stage):
    for f in app_files(target):
        dst = os.path.join(stage, f)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, f), dst)
    with open(os.path.join(stage, "先看这里.txt"), "w", encoding="utf-8-sig", newline="\r\n" if target == "windows" else "\n") as f:
        f.write(README_WIN if target == "windows" else README_MAC)


README_WIN = """口播自动剪辑 · Windows 懒人包

怎么用
  1. 把整个文件夹解压到一个固定的位置（不要直接在压缩包里双击）。
  2. 双击「启动网页版.bat」。浏览器会自动打开操作页面。
     第一次运行如果弹出蓝色的"Windows 已保护你的电脑"，点「更多信息」→「仍要运行」。
  3. 点页面上的「用示例试试」，看一遍效果。
  4. 用完把那个黑色窗口关掉。

想用更多功能
  双击「安装可选功能.bat」，按提示选：
    · 本机识别字幕（没有字幕时自动识别）
    · 人物抠像（导出背景透明的视频）
    · ffmpeg（特效排片、命令行版和人物抠像使用）
  不装也能用：拖入视频和 SRT 字幕就可以剪、预览、导出。

浏览器
  需要 Chrome 或 Edge（Windows 自带 Edge）。

完整说明见 README.md，或 https://github.com/gg1229505432/koubo-autocut
"""

README_MAC = """口播自动剪辑 · macOS 懒人包

怎么用
  1. 把整个文件夹拖到一个固定的位置（比如「文稿」）。
  2. 双击「启动网页版.command」。
     第一次会被系统拦住，提示"无法验证开发者"。这时：
       · macOS 15 及以上：打开「系统设置 → 隐私与安全性」，往下翻，点「仍要打开」。
       · 更早的系统：右键这个文件 → 打开 → 再点「打开」。
     只需要放行这一次。
  3. 浏览器会自动打开操作页面。点「用示例试试」，看一遍效果。
  4. 用完把那个终端窗口关掉。

想用更多功能
  双击「安装可选功能.command」，按提示选：
    · 本机识别字幕（没有字幕时自动识别）
    · 人物抠像（导出背景透明的视频）
    · ffmpeg（特效排片、命令行版和人物抠像使用）
  不装也能用：拖入视频和 SRT 字幕就可以剪、预览、导出。

浏览器
  需要 Chrome。

完整说明见 README.md，或 https://github.com/gg1229505432/koubo-autocut
"""


def add_numpy(site, plat_re):
    """命令行版算音量要用 numpy：从 PyPI 找到对应系统的安装包，直接解压进自带的 Python。"""
    try:
        info = json.loads(fetch("https://pypi.org/pypi/numpy/json", "numpy 的版本信息"))
        vers = [v for v in info["releases"] if re.fullmatch(r"[0-9.]+", v)]
        vers.sort(key=lambda v: [int(x) for x in v.split(".")], reverse=True)
        tag = "cp" + PY_MAC.replace(".", "")
        for v in vers[:12]:                     # 从最新的版本往回找，直到有这个系统的安装包
            hit = [f for f in info["releases"][v] if f["filename"].endswith(".whl")
                   and f"-{tag}-{tag}-" in f["filename"] and re.search(plat_re, f["filename"])]
            if hit:
                zipfile.ZipFile(io.BytesIO(fetch(hit[0]["url"], hit[0]["filename"]))).extractall(site)
                return
        raise RuntimeError("PyPI 上没有这个系统的安装包")
    except Exception as e:
        print(f"  numpy 没放进去（{e}）：命令行版要先运行一次「安装可选功能」")


def build_windows(stage):
    py = os.path.join(stage, "python")
    os.makedirs(py)
    data = fetch(f"https://www.python.org/ftp/python/{PY_WIN}/python-{PY_WIN}-embed-amd64.zip", f"Python {PY_WIN}（Windows 免安装版）")
    zipfile.ZipFile(io.BytesIO(data)).extractall(py)
    # 免安装版默认不认 site-packages，也不把程序文件夹放进搜索路径：都补上
    pth = [n for n in os.listdir(py) if n.endswith("._pth")][0]
    stem = pth[:-len("._pth")]
    with open(os.path.join(py, pth), "w", encoding="ascii", newline="\r\n") as f:
        f.write("\n".join([stem + ".zip", ".", "Lib\\site-packages", "..", "import site", ""]))
    # pip 是纯 Python 的包，直接解压进去就能用，用户才能自己装可选功能
    info = json.loads(fetch("https://pypi.org/pypi/pip/json", "pip 的版本信息"))
    whl = [u for u in info["urls"] if u["filename"].endswith(".whl")][0]
    sp = os.path.join(py, "Lib", "site-packages")
    os.makedirs(sp)
    zipfile.ZipFile(io.BytesIO(fetch(whl["url"], "pip " + info["info"]["version"]))).extractall(sp)
    add_numpy(sp, r"win_amd64")


def build_macos(stage, arch):
    if sys.platform != "darwin":
        sys.exit("macOS 的包要在 Mac 上打（要保留可执行权限和符号链接）。")
    rel = json.loads(fetch("https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest", "Python 发行版列表"))
    key = ("aarch64" if arch == "arm64" else "x86_64") + "-apple-darwin-install_only.tar.gz"
    asset = [a for a in rel["assets"] if a["name"].startswith(f"cpython-{PY_MAC}.") and a["name"].endswith(key)][0]
    data = fetch(asset["browser_download_url"], asset["name"])
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        try:
            t.extractall(stage, filter="tar")     # 解出来就是 python/ 文件夹
        except TypeError:                         # 老版本 Python 没有 filter 参数
            t.extractall(stage)
    lib = os.path.join(stage, "python", "lib", "python" + PY_MAC)
    for junk in ("test", "idlelib", "tkinter", "turtledemo", "ensurepip/_bundled/__pycache__"):
        shutil.rmtree(os.path.join(lib, junk), ignore_errors=True)
    add_numpy(os.path.join(lib, "site-packages"), r"macosx_.*_arm64" if arch == "arm64" else r"macosx_.*_x86_64")
    for dp, dn, fn in os.walk(os.path.join(stage, "python")):
        if os.path.basename(dp) == "__pycache__":
            shutil.rmtree(dp, ignore_errors=True)


def pack(stage, out, target):
    if os.path.exists(out):
        os.remove(out)
    if target == "windows":
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for dp, dn, fn in os.walk(stage):
                for n in sorted(fn):
                    full = os.path.join(dp, n)
                    z.write(full, os.path.join(NAME, os.path.relpath(full, stage)).replace(os.sep, "/"))
    else:
        # ditto 打的 zip 会保留可执行权限和符号链接，双击解压后直接能用
        subprocess.run(["ditto", "-c", "-k", "--norsrc", "--keepParent", stage, out], check=True)


def main(argv):
    if len(argv) != 1 or argv[0] not in ("windows", "macos-arm64", "macos-x64"):
        sys.exit(__doc__)
    target = argv[0]
    work = os.path.join(DIST, "_stage_" + target)
    stage = os.path.join(work, NAME)
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(stage)
    print(f"打包 {target} …")
    copy_app("windows" if target == "windows" else "macos", stage)
    if target == "windows":
        build_windows(stage)
        out = os.path.join(DIST, f"{NAME}-windows-x64.zip")
    else:
        build_macos(stage, target.split("-")[1])
        out = os.path.join(DIST, f"{NAME}-{target}.zip")
    pack(stage, out, target)
    shutil.rmtree(work, ignore_errors=True)
    print(f"完成：{out}（{os.path.getsize(out) / 1e6:.1f} MB）")


if __name__ == "__main__":
    main(sys.argv[1:])
