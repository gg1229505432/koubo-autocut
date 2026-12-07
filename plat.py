# -*- coding: utf-8 -*-
"""
macOS 和 Windows 的差别都收在这里，其他文件不用再分平台写。

  · 找 ffmpeg：程序文件夹里的 bin/（懒人包自带的）优先，其次是系统里装的
  · 子进程一律用 UTF-8 说话（Windows 默认是 GBK，中文会乱码）
  · 判断一个进程还在不在（Windows 上 os.kill(pid, 0) 会把那个进程直接杀掉，不能用）
  · 关窗口 / 被结束时的信号（Windows 没有 SIGHUP）
  · 删文件夹：Windows 上文件刚关闭时可能还被占着，多试几次
"""
import os
import shutil
import signal
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"


def setup():
    """每个入口文件开头调一次：补 PATH、让本进程和子进程都用 UTF-8。"""
    dirs = [os.path.join(HERE, "bin")]
    if not IS_WIN:
        home = os.path.expanduser("~")
        dirs += ["/opt/homebrew/bin", "/usr/local/bin", home + "/homebrew/bin", home + "/.homebrew/bin", "/opt/local/bin"]
    os.environ["PATH"] = os.pathsep.join(dirs + [os.environ.get("PATH", "")])
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


# 子进程的输出按 UTF-8 读（配合上面的 PYTHONUTF8）
TEXT = {"text": True, "encoding": "utf-8", "errors": "replace"}


def pid_alive(pid):
    """这个进程号现在有没有进程在用。拿不准时返回 True（宁可不删别人的临时文件）。"""
    if pid <= 0:
        return False
    if IS_WIN:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))      # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.GetLastError() == 5           # 拒绝访问 = 进程在，只是不归我们管
        try:
            code = ctypes.c_ulong()
            return bool(k.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259   # STILL_ACTIVE
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def stop_signals(with_int=False):
    """程序被结束时会收到的信号：终端窗口被关（SIGHUP / Windows 的 SIGBREAK）、被 kill（SIGTERM）。"""
    names = ["SIGTERM", "SIGHUP", "SIGBREAK"] + (["SIGINT"] if with_int else [])
    return [getattr(signal, n) for n in names if hasattr(signal, n)]


def on_stop(handler, with_int=False):
    for sig in stop_signals(with_int):
        try:
            signal.signal(sig, handler)
        except (OSError, ValueError):
            pass


_KEEP = []


def on_console_close(fn):
    """Windows：直接点 × 关掉黑色窗口时不会发普通信号，要单独登记，才来得及删临时文件。"""
    if not IS_WIN:
        return
    try:
        import ctypes
        proto = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)

        def handler(ev):
            if ev in (2, 5, 6):          # 关窗口、注销、关机
                try:
                    fn()
                except Exception:
                    pass
            return 0
        _KEEP.append(proto(handler))     # 留一个引用，不然会被回收
        ctypes.windll.kernel32.SetConsoleCtrlHandler(_KEEP[-1], True)
    except Exception:
        pass


def rmtree(path):
    """删文件夹；Windows 上刚结束的进程可能还占着文件，等一下再试。删不掉就留给下次启动清。"""
    for i in range(6 if IS_WIN else 1):
        shutil.rmtree(path, ignore_errors=True)
        if not os.path.exists(path):
            return True
        time.sleep(0.3)
    return not os.path.exists(path)


def rm(path):
    for i in range(4 if IS_WIN else 1):
        try:
            os.remove(path)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            time.sleep(0.2)
    return False


def split_paths(line):
    """把拖进终端的一行文件路径拆开。Windows 的路径里有反斜杠，不能按 Unix 的规则拆。"""
    import shlex
    if not IS_WIN:
        return shlex.split(line)
    return [a.strip('"') for a in shlex.split(line, posix=False)]
