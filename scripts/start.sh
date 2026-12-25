#!/bin/zsh
# 启动服务并打开浏览器；服务已在运行时只打开网页。按 Ctrl+C 停止。
PORT="${ASQ_PORT:-8765}"
URL="http://127.0.0.1:$PORT"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PYTHON="$ROOT/.env/bin/python"
cd "$ROOT/backend" || exit 1
open_page() { if command -v open >/dev/null; then open "$URL"; elif command -v xdg-open >/dev/null; then xdg-open "$URL"; fi; echo "请用浏览器访问 $URL"; }

if curl -s -o /dev/null --max-time 2 "$URL/api/status"; then open_page; exit 0; fi
[[ -x "$PYTHON" ]] || { echo "还没有安装，请先运行：zsh scripts/setup.sh"; exit 1; }

echo "正在启动…（首次启动可能要 1–2 分钟，之后几秒）"
"$PYTHON" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" &
SERVER_PID=$!
trap 'kill $SERVER_PID 2>/dev/null' EXIT INT TERM
for i in {1..180}; do
  kill -0 $SERVER_PID 2>/dev/null || { echo "服务启动失败，请查看上面的错误信息。"; exit 1; }
  if curl -s -o /dev/null --max-time 1 "$URL/api/status"; then
    [[ -n "$ASQ_NO_BROWSER" ]] || open_page
    echo "使用期间请不要关闭这个窗口；按 Ctrl+C 停止服务。"
    wait $SERVER_PID; exit 0
  fi
  sleep 1
done
echo "服务启动超时，请查看上面的错误信息。"; exit 1
