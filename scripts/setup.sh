#!/bin/zsh
# 首次安装：在项目目录内创建独立的 Python 环境（.env/）并安装依赖，不修改系统环境。
cd "$(dirname "$0")/.." || exit 1
PY="${PYTHON:-python3}"
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null || {
  echo "需要 Python 3.11 或更高版本。请从 https://www.python.org/downloads/ 安装后重试。"; exit 1; }
[[ -x .env/bin/python ]] || "$PY" -m venv .env || exit 1
.env/bin/python -m pip install -q --upgrade pip || exit 1
.env/bin/python -m pip install -r requirements.txt || exit 1
echo "正在做首次加载，让以后打开更快…"
(cd backend && ASQ_DATA_DIR="$(mktemp -d)" "$PWD/../.env/bin/python" -c "import akshare, app.main") >/dev/null 2>&1 || { echo "依赖已安装，但程序加载失败。请运行 zsh scripts/start.sh 查看错误。"; exit 1; }
echo "✅ 安装完成。双击“启动 A-Share Quant AI.command”，或运行：zsh scripts/start.sh"
