#!/bin/sh
# 首次安装：在项目目录内创建独立的 Python 环境（.env/）并安装依赖，不修改系统环境。
# macOS 和 Linux 通用，用 sh、bash、zsh 运行都可以。想指定 Python 时：PYTHON=/路径/python3 bash scripts/setup.sh
cd "$(dirname "$0")/.." || exit 1

# 第一个版本合适的 Python；都不合适就用第一个能运行的，由 launcher.py 给出中文提示
PY=""; ANY=""
for c in "${PYTHON:-.env/bin/python}" python3 python3.15 python3.14 python3.13 python3.12 python3.11; do
  "$c" -c 'import sys' >/dev/null 2>&1 || { [ -n "$PYTHON" ] && break; continue; }
  [ -n "$ANY" ] || ANY="$c"
  if "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11, 5))' >/dev/null 2>&1; then PY="$c"; break; fi
  [ -n "$PYTHON" ] && break
done
PY="${PY:-$ANY}"
[ -n "$PY" ] || { echo "没有找到可用的 Python。请安装 Python 3.11.5 或更高版本：https://www.python.org/downloads/"; exit 1; }

"$PY" scripts/launcher.py setup || exit 1
if [ "$(uname)" = Darwin ]; then
  echo "双击“启动 A-Share Quant AI.command”，或运行：zsh scripts/start.sh"
else
  echo "启动：bash scripts/start.sh"
fi
