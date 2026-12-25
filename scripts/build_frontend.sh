#!/bin/zsh
# 重新构建前端，并重启后台服务使改动生效
cd "$(dirname "$0")/../frontend" || exit 1
export PATH="$PWD/../.env/bin:$PATH"
[[ -d node_modules ]] || npm install
npx vite build || exit 1
# 如果设置过开机自启（标签以 ashare-quant-ai 结尾），顺便重启它
LABEL=$(launchctl list 2>/dev/null | awk '$3 ~ /ashare-quant-ai$/ {print $3; exit}')
[[ -n "$LABEL" ]] && launchctl kickstart -k "gui/$(id -u)/$LABEL" && echo "已重启后台服务"
exit 0
