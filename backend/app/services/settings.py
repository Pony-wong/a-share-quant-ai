"""用户偏好：预算、能买哪些板块。只存在本机数据库里，不上传。"""
from __future__ import annotations

import json

from ..data.cache import now_cn
from ..db import get_db

BOARDS = ("主板", "创业板", "科创板", "北交所")
MAX_BUDGET = 1e9
# 新开的账户只能买沪深主板，其余板块都有交易经验和资产门槛，所以默认只勾主板
DEFAULTS = {"budget": None, "boards": ["主板"], "onboarded": False}


def _budget(v):
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        raise ValueError("预算应该是一个数字，不限预算就留空")
    if v <= 0 or v > MAX_BUDGET:
        raise ValueError("预算要大于 0 元，并且不超过 10 亿元")
    return float(v)


def _boards(v):
    if not isinstance(v, (list, tuple)) or not v:
        raise ValueError("至少要选一个板块")
    bad = [str(x) for x in v if x not in BOARDS]
    if bad:
        raise ValueError(f"没有这个板块：{'、'.join(bad[:4])}。可选：{'、'.join(BOARDS)}")
    return [b for b in BOARDS if b in v]          # 去重，并按固定顺序保存


def _onboarded(v):
    if not isinstance(v, bool):
        raise ValueError("onboarded 只能是 true 或 false")
    return v


_CHECK = {"budget": _budget, "boards": _boards, "onboarded": _onboarded}


def get() -> dict:
    """当前设置。没存过的、或存坏了的字段用默认值，不会让页面打不开。"""
    out = {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULTS.items()}
    for r in get_db().query_dicts("SELECT key, value FROM app_setting"):
        if r["key"] in _CHECK:
            try:
                out[r["key"]] = _CHECK[r["key"]](json.loads(r["value"]))
            except (TypeError, ValueError):
                pass
    return out


def update(patch: dict) -> dict:
    """只改传进来的字段。先全部检查再写入：有一个不合法就一个都不改。"""
    if not isinstance(patch, dict) or not patch:
        raise ValueError("没有要修改的设置")
    unknown = [k for k in patch if k not in _CHECK]
    if unknown:
        raise ValueError(f"没有这个设置项：{'、'.join(map(str, unknown[:4]))}")
    clean = {k: _CHECK[k](v) for k, v in patch.items()}
    now = now_cn()
    with get_db().transaction() as tx:
        for k, v in clean.items():
            tx.execute("INSERT OR REPLACE INTO app_setting VALUES (?, ?, ?)", [k, json.dumps(v, ensure_ascii=False), now])
    return get()
