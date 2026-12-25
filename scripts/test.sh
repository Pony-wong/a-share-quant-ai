#!/bin/zsh
# 运行全部离线测试；加参数 --network 同时运行联网集成测试
cd "$(dirname "$0")/../backend" || exit 1
../.env/bin/python -m pytest -q tests || exit 1
if [[ "$1" == "--network" ]]; then
  ASQ_NETWORK_TESTS=1 ../.env/bin/python -m pytest -q tests/test_network.py
fi
