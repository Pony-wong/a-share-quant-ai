#!/bin/sh
# 启动服务并打开浏览器；服务已在运行时只打开网页；还没安装时先安装。按 Ctrl+C 停止。
# macOS 和 Linux 通用，用 sh、bash、zsh 运行都可以。换端口：ASQ_PORT=8766 bash scripts/start.sh
cd "$(dirname "$0")/.." || exit 1
[ -x .env/bin/python ] || sh scripts/setup.sh || exit 1
exec .env/bin/python scripts/launcher.py
