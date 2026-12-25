#!/bin/zsh
# 恢复备份（平台每天下午 4:20 自动备份一次，存在 data/backup/，保留最近 14 份）
#   zsh scripts/restore_backup.sh            看看有哪些备份
#   zsh scripts/restore_backup.sh 1          恢复最新的一份
#   zsh scripts/restore_backup.sh 某个.zip    恢复指定的文件
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PYTHON="$ROOT/.env/bin/python"
[[ -x "$PYTHON" ]] || { echo "还没有安装，请先运行：zsh scripts/setup.sh"; exit 1; }

WHICH="$1"
[[ -f "$WHICH" ]] && WHICH="$(cd "$(dirname "$WHICH")" && pwd)/$(basename "$WHICH")"   # 下面要换文件夹，先记住完整位置
cd "$ROOT/backend" || exit 1
if [[ -z "$WHICH" ]]; then
  "$PYTHON" -m app.services.backup list
  echo "要恢复哪一份，就在命令后面加上它的编号，例如：zsh scripts/restore_backup.sh 1"
  exit 0
fi

# 平台在运行时，数据被它占用，恢复程序会拒绝执行并返回 3
"$PYTHON" -m app.services.backup restore "$WHICH" "${@:2}"
CODE=$?
LABEL=$(launchctl list 2>/dev/null | awk '$3 ~ /ashare-quant-ai$/ {print $3; exit}')
PLIST=("$HOME"/Library/LaunchAgents/*ashare-quant-ai.plist(N))
if (( CODE == 3 )); then
  if [[ -n "$LABEL" ]]; then
    echo "它设成了开机自动运行，关掉窗口也不会停。先停掉它：\n  launchctl bootout gui/$(id -u)/$LABEL\n再运行一次刚才的命令。"
  else
    echo "到启动平台的那个窗口按 Ctrl+C，等它停下，再运行一次刚才的命令。"
  fi
elif (( CODE == 0 )); then
  if [[ -z "$LABEL" && -n "$PLIST[1]" ]]; then
    echo "现在可以重新启动平台了：\n  launchctl bootstrap gui/$(id -u) \"$PLIST[1]\""
  else
    echo "现在可以重新启动平台了：zsh scripts/start.sh"
  fi
fi
exit $CODE
