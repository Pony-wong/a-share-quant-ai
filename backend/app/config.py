"""全局配置。所有路径都限定在项目目录内，不触碰系统设置。"""
from __future__ import annotations

import os

# AKShare 逐页下载时会打印进度条，作为后台服务运行时会不停写进 server.log；必须在导入 tqdm 之前设置
os.environ.setdefault("TQDM_DISABLE", "1")

from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("ASQ_DATA_DIR", PROJECT_ROOT / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("ASQ_DB_PATH", DATA_DIR / "quant.duckdb"))
FRONTEND_DIST = Path(os.environ.get("ASQ_FRONTEND_DIST", PROJECT_ROOT / "frontend" / "dist"))

CN_TZ = ZoneInfo("Asia/Shanghai")

DISCLAIMER = (
    "本平台仅用于学习与研究，所有信号、评分与预测均基于历史数据的统计规律，"
    "不构成任何投资建议，不保证盈利。股市有风险，投资需谨慎。"
)


@dataclass(frozen=True)
class FeeConfig:
    """A 股交易费用（默认值参考主流券商与现行规定，可在回测参数中覆盖）。"""

    commission_rate: float = 0.00025   # 佣金 万2.5，双向
    min_commission: float = 5.0        # 单笔最低 5 元
    transfer_fee_rate: float = 0.00001  # 过户费 0.001%，双向（2022-04-29 起）
    slippage_bps: float = 5.0          # 滑点 5 个基点（0.05%）


@dataclass(frozen=True)
class Settings:
    fee: FeeConfig = field(default_factory=FeeConfig)
    risk_free_rate: float = 0.02           # 年化无风险利率（夏普比率用）
    trading_days_per_year: int = 252
    benchmark_symbol: str = "sh000300"     # 沪深300
    request_min_interval: float = 0.35     # 同一数据源两次请求的最小间隔（秒），防止被限流
    monitor_interval_minutes: int = 5


SETTINGS = Settings()
