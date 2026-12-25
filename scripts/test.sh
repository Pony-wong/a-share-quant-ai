#!/bin/zsh
# 运行全部离线测试：几个文件同时跑，约半分钟。任何一个失败，整体就算失败。
# 加 --network 再跑联网测试：会访问真实的数据源，约 1–2 分钟。
cd "$(dirname "$0")/../backend" || exit 1
PY="$PWD/../.env/bin/python"
[[ -x "$PY" ]] || { echo "还没有安装，请先运行：zsh scripts/setup.sh"; exit 1; }
LOGS=$(mktemp -d) || exit 1
trap 'rm -rf "$LOGS"' EXIT

files=(tests/test_*.py(N:t))
files=(${files:#test_network.py})
# 每个文件用自己的临时数据库（见 conftest.py），互不影响；最多同时跑 4 个，不把电脑占满
print -l $files | xargs -P 4 -I{} sh -c \
  '"$0" -m pytest -q -p no:cacheprovider "tests/$1" > "$2/$1.log" 2>&1; echo $? > "$2/$1.code"' "$PY" {} "$LOGS"

fail=()
for f in $files; do
  if [[ "$(cat "$LOGS/$f.code" 2>/dev/null)" == 0 ]]; then
    echo "✅ $f：$(tail -1 "$LOGS/$f.log")"
  else
    echo "\n❌ $f"; cat "$LOGS/$f.log"; fail+=($f)
  fi
done
(( $#files )) || { echo "没有找到测试文件"; exit 1; }
if (( $#fail )); then echo "\n${#fail} 个文件没有通过：$fail"; exit 1; fi
echo "\n离线测试全部通过（$#files 个文件）"

if [[ "$1" == "--network" ]]; then
  echo "\n联网测试…"
  ASQ_NETWORK_TESTS=1 "$PY" -m pytest -q -p no:cacheprovider tests/test_network.py || exit 1
fi
