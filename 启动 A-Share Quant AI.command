#!/bin/zsh
# 双击即可使用。首次使用会自动安装依赖（约几分钟）。
cd "$(dirname "$0")" || exit 1
[[ -x .env/bin/python ]] || zsh scripts/setup.sh || { read -k1 "?按任意键关闭"; exit 1; }
exec zsh scripts/start.sh
