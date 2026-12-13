#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
口播自动剪辑 · 安装可选功能（macOS 和 Windows 通用）

不装这些也能用：拖入视频和 SRT 字幕就可以判重、预览、导出成片。
这里装的是三样可选的东西，装哪样用哪样：

  本机识别字幕   Mac（苹果芯片）装 mlx-whisper；Windows 和其他电脑装 faster-whisper
  人物抠像       PyTorch（Windows 上有英伟达显卡会装显卡版）
  ffmpeg         命令行版、人物抠像要用；Mac 上的本机识别也要用

  python install_extras.py                 # 出菜单，按数字选
  python install_extras.py --all --yes     # 全部安装，不提问
  参数：--asr  --matte  --ffmpeg  --all  --mirror（用国内镜像）  --cpu（抠像只装 CPU 版）  --yes
"""
import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import plat  # noqa: E402

plat.setup()

PIP_MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"
HF_MIRROR = "https://hf-mirror.com"
FFMPEG_WIN = (          # 同一个作者的两个下载点，前一个连不上就换下一个
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    "https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip",
)
TORCH_CUDA = "https://download.pytorch.org/whl/cu126"
APPLE_ARM = plat.IS_MAC and platform.machine() == "arm64"


def has(mod):
    try:
        return importlib.util.find_spec(mod) is not None
    except Exception:
        return False


def status():
    asr = "mlx-whisper" if has("mlx_whisper") else "faster-whisper" if has("faster_whisper") else None
    ff = shutil.which("ffmpeg") and shutil.which("ffprobe")
    return {"asr": asr, "matte": has("torch"), "ffmpeg": bool(ff)}


def show(st):
    mark = lambda ok: "已安装" if ok else "未安装"          # noqa: E731
    print(f"  本机识别字幕：{st['asr'] or '未安装'}")
    print(f"  人物抠像（PyTorch）：{mark(st['matte'])}")
    print(f"  ffmpeg：{mark(st['ffmpeg'])}")


def ensure_pip():
    if subprocess.run([sys.executable, "-m", "pip", "--version"], capture_output=True).returncode == 0:
        return True
    print("这个 Python 里没有 pip，正在补装…")
    if subprocess.run([sys.executable, "-m", "ensurepip", "--upgrade"]).returncode == 0:
        return True
    print("pip 装不上。请从 python.org 重新安装 Python（安装时勾选 pip），再运行一次。")
    return False


def pip(pkgs, mirror=False, extra=()):
    """装 Python 包。系统自带的 Python 不让直接装时，改装到当前用户名下。"""
    base = [sys.executable, "-m", "pip", "install", "--upgrade", "--disable-pip-version-check"]
    if mirror and "--index-url" not in extra:
        base += ["-i", PIP_MIRROR]
    cmd = base + list(extra) + list(pkgs)
    print("  " + " ".join(cmd[2:]), flush=True)
    if subprocess.run(cmd).returncode == 0:
        return True
    return subprocess.run(cmd[:4] + ["--user"] + cmd[4:]).returncode == 0


def install_asr(mirror):
    pkg = "mlx-whisper" if APPLE_ARM else "faster-whisper"
    print(f"\n【本机识别字幕】安装 {pkg} …")
    # socksio：电脑开着 SOCKS 代理时，下载模型的库要靠它才能联网
    ok = pip([pkg, "pypinyin", "socksio"], mirror)
    if ok:
        print("  装好了。第一次识别时会自动下载约 1.6 GB 的模型，之后不用再下。")
        if mirror:
            set_config("hf_endpoint", HF_MIRROR)
            print(f"  已把模型下载地址设成国内镜像 {HF_MIRROR}（写在 config.json 的 hf_endpoint 里，删掉就恢复官方地址）。")
    return ok


def has_nvidia():
    exe = shutil.which("nvidia-smi")
    try:
        return bool(exe) and subprocess.run([exe], capture_output=True, timeout=20).returncode == 0
    except Exception:
        return False


def install_matte(mirror, cpu_only=False):
    print("\n【人物抠像】安装 PyTorch …")
    if plat.IS_WIN and not cpu_only and has_nvidia():
        print("  检测到英伟达显卡，安装显卡版（约 2.5 GB，要下一会儿）。")
        if pip(["torch"], extra=["--index-url", TORCH_CUDA]):
            return True
        print("  显卡版没装上，改装 CPU 版。")
    elif plat.IS_WIN:
        print("  没有检测到英伟达显卡，安装 CPU 版。抠像能用，但会很慢（每秒 1 帧左右）。")
    return pip(["torch"], mirror)


def install_ffmpeg():
    print("\n【ffmpeg】")
    if not has("numpy"):                    # 命令行版算音量要用
        pip(["numpy"])
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        print("  已经有了：" + shutil.which("ffmpeg"))
        return True
    if plat.IS_WIN:
        return ffmpeg_windows()
    brew = shutil.which("brew")
    if brew:
        print("  用 Homebrew 安装（brew install ffmpeg）…")
        return subprocess.run([brew, "install", "ffmpeg"]).returncode == 0
    print("  这台 Mac 没装 Homebrew，没法自动装 ffmpeg。两步就能装好：")
    print("    1. 打开 https://brew.sh ，把首页那行安装命令粘贴到「终端」里运行")
    print("    2. 再运行：brew install ffmpeg")
    return False


def ffmpeg_windows():
    """下载 ffmpeg 的 Windows 版，只取 ffmpeg.exe 和 ffprobe.exe 放进程序文件夹的 bin/。"""
    dst = os.path.join(HERE, "bin")
    os.makedirs(dst, exist_ok=True)
    tmp = os.path.join(tempfile.gettempdir(), f"autocut_ffmpeg_{os.getpid()}_.zip")
    try:
        for url in FFMPEG_WIN:
            print(f"  正在下载 ffmpeg（约 120 MB）：{url}", flush=True)
            # 网速低于 10 KB/s 持续 30 秒就当连不上，换下一个
            r = subprocess.run(["curl", "-fL", "--connect-timeout", "20", "--retry", "2", "--speed-limit", "10240",
                                "--speed-time", "30", "-o", tmp, url])
            if r.returncode == 0 and zipfile.is_zipfile(tmp):
                break
            print(f"  这个地址没下成（curl 返回 {r.returncode}）。", flush=True)
        else:
            raise RuntimeError("下载失败")
        got = 0
        with zipfile.ZipFile(tmp) as z:
            for n in z.namelist():
                base = n.rsplit("/", 1)[-1].lower()
                if base in ("ffmpeg.exe", "ffprobe.exe"):
                    with z.open(n) as src, open(os.path.join(dst, base), "wb") as out:
                        shutil.copyfileobj(src, out)
                    got += 1
        if got < 2:
            raise RuntimeError("压缩包里没找到 ffmpeg.exe")
        print("  装好了：" + dst)
        return True
    except Exception as e:
        print(f"  没装上（{e}）。也可以自己装：在「终端」里运行 winget install Gyan.FFmpeg ，装完重开窗口。")
        return False
    finally:
        plat.rm(tmp)


def set_config(key, value):
    path = os.path.join(HERE, "config.json")
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
        if cfg.get(key) == value:
            return
        cfg[key] = value
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.write("\n")
    except Exception:
        pass


def ask(prompt, default=""):
    try:
        return input(prompt).strip() or default
    except EOFError:
        return default


def main(argv):
    flags = {a for a in argv if a.startswith("--")}
    auto = "--yes" in flags
    print("口播自动剪辑 · 安装可选功能\n")
    print("现在的情况：")
    show(status())
    want = set()
    if "--all" in flags:
        want = {"asr", "matte", "ffmpeg"}
    want |= {k for k in ("asr", "matte", "ffmpeg") if "--" + k in flags}
    if not want:
        print("\n要装哪些？")
        print("  1  全部（本机识别字幕 + 人物抠像 + ffmpeg）")
        print("  2  只装本机识别字幕")
        print("  3  只装人物抠像（会连 ffmpeg 一起装）")
        print("  4  只装 ffmpeg（特效排片、命令行版和人物抠像使用）")
        print("  0  不装了，退出")
        c = ask("输入数字后回车 [1]：", "1")
        want = {"1": {"asr", "matte", "ffmpeg"}, "2": {"asr"}, "3": {"matte", "ffmpeg"}, "4": {"ffmpeg"}}.get(c, set())
        if not want:
            return 0
    if "asr" in want and plat.IS_MAC:
        want.add("ffmpeg")                   # Mac 上的识别引擎靠 ffmpeg 读音频
    mirror = "--mirror" in flags
    if not mirror and not auto and want & {"asr", "matte"}:
        mirror = ask("\n下载慢或连不上时可以用国内镜像（清华 PyPI、hf-mirror）。用国内镜像吗？[y/N]：", "n").lower().startswith("y")
    if want & {"asr", "matte"} and not ensure_pip():
        return 1
    res = {}
    if "ffmpeg" in want:
        res["ffmpeg"] = install_ffmpeg()
    if "asr" in want:
        res["本机识别字幕"] = install_asr(mirror)
    if "matte" in want:
        res["人物抠像"] = install_matte(mirror, "--cpu" in flags)
    print("\n" + "─" * 40)
    for k, ok in res.items():
        print(f"  {k}：{'完成' if ok else '没装上，往上翻看原因'}")
    print("\n装完之后的情况：")
    importlib.invalidate_caches()
    show(status())
    print("\n如果网页版正开着，关掉那个窗口重新启动一次，新功能的按钮才会出现。")
    return 0 if all(res.values()) else 1


if __name__ == "__main__":
    code = main(sys.argv[1:])
    if "--yes" not in sys.argv:
        ask("\n按回车键关闭…")
    sys.exit(code)
