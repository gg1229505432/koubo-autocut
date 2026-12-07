#!/bin/bash
# 口播自动剪辑 · 本地网页版启动器
# 双击运行：启动本地服务并用浏览器打开。关掉这个终端窗口即停止。
cd "$(dirname "$0")" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1   # 不在程序文件夹里生成 __pycache__
PORT=8765
URL="http://127.0.0.1:$PORT/"

# 第一次运行：把两个 JS 库下载到 lib/，之后断网也能用
mkdir -p lib
if [ ! -s lib/mediabunny.min.mjs ]; then
  echo "首次运行，正在下载视频处理库…"
  curl -fsSL --max-time 60 -o lib/mediabunny.min.mjs \
    "https://cdn.jsdelivr.net/npm/mediabunny@1.65.2/dist/bundles/mediabunny.min.mjs" \
    || { rm -f lib/mediabunny.min.mjs; echo "  下载失败，页面会改为在线加载（需要联网）"; }
fi
if [ ! -s lib/pinyin-pro.js ]; then
  curl -fsSL --max-time 60 -o lib/pinyin-pro.js \
    "https://cdn.jsdelivr.net/npm/pinyin-pro@3.28.1/dist/index.js" \
    || rm -f lib/pinyin-pro.js
fi

open_browser() {
  if [ -d "/Applications/Google Chrome.app" ]; then open -a "Google Chrome" "$URL"; else open "$URL"; fi
}

# 端口已被占用：多半是上次开的还在运行，直接打开
if lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1; then
  echo "本地服务已在运行，直接打开：$URL"
  open_browser
  exit 0
fi

python3 server.py $PORT &
SERVER=$!
trap 'kill $SERVER 2>/dev/null' EXIT INT TERM
sleep 0.8
open_browser
echo "口播自动剪辑已打开：$URL"
echo "用完关掉这个窗口即可（或按 Ctrl+C）。"
wait $SERVER
