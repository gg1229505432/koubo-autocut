#!/bin/bash
# 口播自动剪辑 · macOS 双击运行。优先用程序文件夹里自带的 Python（懒人包），没有就用系统里装的。
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR" || exit 1
xattr -dr com.apple.quarantine "$DIR" 2>/dev/null   # 从网上下载的懒人包带"隔离"标记，去掉后自带的 Python 才能运行
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/homebrew/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1   # 不在程序文件夹里生成 __pycache__
if [ -x "$DIR/python/bin/python3" ]; then
  PY="$DIR/python/bin/python3"
elif command -v python3 >/dev/null 2>&1 && python3 -c "import sys" >/dev/null 2>&1; then
  PY=python3
else
  echo "没找到 Python。两种办法任选一种："
  echo "  1. 下载自带 Python 的懒人包（推荐）：https://github.com/gg1229505432/koubo-autocut/releases"
  echo "  2. 在这个窗口里运行 xcode-select --install ，装完重新双击这个文件"
  read -n 1 -s -r -p "按任意键关闭…"
  exit 1
fi
"$PY" autocut.py "$@"
echo
read -n 1 -s -r -p "按任意键关闭…"
