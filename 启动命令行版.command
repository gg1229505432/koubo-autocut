#!/bin/bash
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/homebrew/bin:$HOME/.homebrew/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1   # 不在程序文件夹里生成 __pycache__
python3 autocut.py "$@"
echo
read -n 1 -s -r -p "按任意键关闭…"
