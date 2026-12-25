"""对正在运行的服务做并发压测，并每秒采样服务进程的内存（RSS）与 CPU。

用法：.env/bin/python scripts/load_test.py [持续秒数=120] [并发=8]
只调用读取/计算类接口（使用已缓存的数据），机器学习预测设置 record=false，不改动自选、持仓、模拟账户和预测记录。
"""
from __future__ import annotations

import json
import random
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx

B = "http://127.0.0.1:8765/api"
DUR = int(sys.argv[1]) if len(sys.argv) > 1 else 120
CONC = int(sys.argv[2]) if len(sys.argv) > 2 else 8
SYMS = ["600519", "000001", "300750"]


def pid() -> int:
    out = subprocess.run(["lsof", "-t", "-iTCP:8765", "-sTCP:LISTEN"], capture_output=True, text=True).stdout.split()
    if not out:
        raise SystemExit("服务未运行")
    return int(out[0])


def sample(p: int) -> tuple[float, float]:
    out = subprocess.run(["ps", "-o", "rss=,%cpu=", "-p", str(p)], capture_output=True, text=True).stdout.split()
    return int(out[0]) / 1024, float(out[1])


REQS = [
    ("GET", lambda: f"/kline/{random.choice(SYMS)}?period=daily&adjust=qfq", None, 30),
    ("GET", lambda: f"/stock/{random.choice(SYMS)}/signals", None, 20),
    ("GET", lambda: f"/stock/{random.choice(SYMS)}/rule-stats", None, 10),
    ("GET", lambda: "/learn", None, 10),
    ("GET", lambda: "/status", None, 10),
    ("GET", lambda: "/ml/predictions?limit=20", None, 5),
    ("POST", lambda: "/backtest/run", lambda: {"symbol": random.choice(SYMS), "strategy": random.choice(["ma_cross", "macd", "rsi", "boll"])}, 10),
    ("POST", lambda: "/ml/predict", lambda: {"symbol": random.choice(SYMS), "horizon": 5, "model": "logistic", "record": False}, 5),
]
weights = [r[3] for r in REQS]
lat: dict[str, list[float]] = {}
errors: dict[str, int] = {}
stop = time.time() + DUR
lock = threading.Lock()


def worker():
    with httpx.Client(base_url=B, timeout=120) as c:
        while time.time() < stop:
            m, path, body, _ = random.choices(REQS, weights)[0]
            p = path()
            key = f"{m} {p.split('?')[0].replace(SYMS[0], '{s}').replace(SYMS[1], '{s}').replace(SYMS[2], '{s}')}"
            t = time.perf_counter()
            try:
                r = c.request(m, p, json=body() if body else None)
                ok = r.status_code == 200
            except Exception:  # noqa: BLE001
                ok = False
            dt = time.perf_counter() - t
            with lock:
                lat.setdefault(key, []).append(dt)
                if not ok:
                    errors[key] = errors.get(key, 0) + 1


p = pid()
rss0, _ = sample(p)
subprocess.run(["ps", "-o", "%cpu=", "-p", str(p)], capture_output=True)
samples = []
ts = [threading.Thread(target=worker, daemon=True) for _ in range(CONC)]
[t.start() for t in ts]
while time.time() < stop:
    samples.append(sample(p))
    time.sleep(1)
[t.join() for t in ts]
time.sleep(5)
rss_after, cpu_idle = sample(p)
rows = {k: {"n": len(v), "p50_ms": round(statistics.median(v) * 1000), "p95_ms": round(sorted(v)[int(len(v) * 0.95) - 1] * 1000),
            "max_ms": round(max(v) * 1000), "errors": errors.get(k, 0)} for k, v in sorted(lat.items())}
res = {"duration_s": DUR, "concurrency": CONC, "total_requests": sum(len(v) for v in lat.values()), "errors": sum(errors.values()),
       "rss_mb_before": round(rss0, 1), "rss_mb_peak": round(max(s[0] for s in samples), 1), "rss_mb_after": round(rss_after, 1),
       "cpu_pct_mean": round(statistics.mean(s[1] for s in samples), 1), "cpu_pct_max": round(max(s[1] for s in samples), 1),
       "endpoints": rows}
print(json.dumps(res, ensure_ascii=False, indent=1))
Path(__file__).resolve().parents[1].joinpath("docs", "load_test.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
