"""A 股交易规则：板块识别、涨跌停价、交易费用、整手。

参考：沪深北交易所交易规则（截至 2026 年）。规则有调整时只需改本文件。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal

from ..config import SETTINGS, FeeConfig

CHINEXT_REFORM = date(2020, 8, 24)        # 创业板注册制：涨跌幅 10% → 20%
STAMP_TAX_CUT_2023 = date(2023, 8, 28)    # 印花税减半：0.1% → 0.05%
STAMP_TAX_2008 = date(2008, 9, 19)        # 改为单边向卖方征收
TRANSFER_FEE_2022 = date(2022, 4, 29)     # 过户费下调为 0.001%
TRANSFER_FEE_2015 = date(2015, 8, 1)      # 沪深统一按成交金额 0.002% 双向收取（此前仅沪市按股数收取）
SH_TRANSFER_2012 = date(2012, 9, 1)       # 沪市过户费 1 元/千股 → 0.6 元/千股
STAR_START = date(2019, 7, 22)            # 科创板开市
MAIN_BOARD_REG = date(2023, 4, 10)        # 沪深主板全面注册制首批新股上市
BSE_START = date(2021, 11, 15)            # 北交所开市

# 印花税历史（双边期间买卖都收）：(起始日, 买方税率, 卖方税率)
STAMP_TAX_SCHEDULE = [
    (date(2001, 11, 16), 0.002, 0.002),
    (date(2005, 1, 24), 0.001, 0.001),
    (date(2007, 5, 30), 0.003, 0.003),
    (date(2008, 4, 24), 0.001, 0.001),
    (STAMP_TAX_2008, 0.0, 0.001),
    (STAMP_TAX_CUT_2023, 0.0, 0.0005),
]
ST_MAIN_BOARD_10PCT = date(2026, 7, 6)    # 沪深主板风险警示股涨跌幅 5% → 10%（交易所 2026-04-24 发布修订规则，2026-07-06 起施行）


def board_of(code: str) -> str:
    if code.startswith(("688", "689")):
        return "科创板"
    if code.startswith(("300", "301", "302")):
        return "创业板"
    if code.startswith(("4", "8", "920")):
        return "北交所"
    if code.startswith(("600", "601", "603", "605", "000", "001", "002", "003")):
        return "主板"
    return "其他"


def is_unreformed(name: str | None) -> bool:
    """名称以 S 开头（不是 ST）：至今没有完成股权分置改革的主板公司，涨跌幅一直是 5%。"""
    return bool(name) and name.startswith("S") and not name.startswith("ST")


def is_new_no_limit(name: str | None) -> bool:
    """交易所给新股名称加的前缀：N = 上市首日，C = 上市第 2–5 日。这几天不设涨跌幅。
    后面必须紧跟汉字，避免把本来就以英文字母开头的公司名误判为新股。"""
    return bool(name) and len(name) > 1 and name[0] in "NC" and not name[1].isascii()


def limit_pct(code: str, on: date, is_st: bool = False, name: str | None = None) -> float:
    """当日涨跌幅限制比例。给出 name 时自动识别 ST 和未股改的 S 股。"""
    b = board_of(code)
    is_st = is_st or "ST" in (name or "")
    if b == "主板" and is_unreformed(name):
        return 0.05
    if b == "科创板":
        return 0.20
    if b == "创业板":
        return 0.20 if on >= CHINEXT_REFORM else (0.05 if is_st else 0.10)
    if b == "北交所":
        return 0.30
    if is_st:
        return 0.10 if on >= ST_MAIN_BOARD_10PCT else 0.05
    return 0.10


def round_price(x: float) -> float:
    """交易所价格按“四舍五入到分”计算（不是 Python 的银行家舍入）。"""
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def limit_prices(prev_close: float, pct: float, code: str | None = None) -> tuple[float, float]:
    """(涨停价, 跌停价)。全程用十进制计算：浮点数 17.155 实际是 17.15499…，直接相乘再取整会差 1 分。

    沪深：四舍五入到分。北交所：涨停价向下取整、跌停价向上取整（结果不能超出 30%）。
    2026-12-25 用全市场 5583 只股票的交易所涨跌停价逐一核对，全部一致。"""
    p, k, cent = Decimal(str(prev_close)), Decimal(str(pct)), Decimal("0.01")
    bse = code is not None and board_of(code) == "北交所"
    up = (p * (1 + k)).quantize(cent, rounding=ROUND_FLOOR if bse else ROUND_HALF_UP)
    dn = (p * (1 - k)).quantize(cent, rounding=ROUND_CEILING if bse else ROUND_HALF_UP)
    return float(up), float(dn)


def lot_size(code: str) -> int:
    """买入最小申报数量：科创板 200 股；其余 100 股。"""
    return 200 if board_of(code) == "科创板" else 100


def lot_step(code: str) -> int:
    """买入数量递增单位：科创板、北交所超过起点后以 1 股递增；主板、创业板以 100 股为整数倍。"""
    return 1 if board_of(code) in ("科创板", "北交所") else 100


def round_lot(shares: float, code: str = "600000") -> int:
    """把买入意向股数向下取整为合法申报数量；不足最小申报数量返回 0。"""
    step = lot_step(code)
    n = int(shares // step) * step
    return n if n >= lot_size(code) else 0


def valid_buy_qty(qty: float, code: str) -> bool:
    return qty >= lot_size(code) and float(qty).is_integer() and int(qty) % lot_step(code) == 0


def valid_sell_qty(qty: float, holding: float, code: str) -> bool:
    """卖出：主板/创业板须为 100 股整数倍；科创板单笔不少于 200 股、1 股递增；北交所不少于 100 股、1 股递增。
    持仓余额不足最小申报数量的零股部分，必须一次性全部卖出（因此“卖出全部持仓”总是合法的）。"""
    if qty <= 0 or qty > holding + 1e-9:
        return False
    if abs(qty - holding) < 1e-9:
        return True
    remain = holding - qty
    if not float(qty).is_integer() or qty < lot_size(code) or int(qty) % lot_step(code) != 0:
        return False
    # 卖出后剩余的零股（< 最小申报数量）只能在之后一次性卖出，这是允许的；但不能“拆零卖”
    return remain >= 0


def round_sell_lot(shares: float, holding: float, code: str) -> float:
    """把卖出意向股数调整为合法数量：剩余不足一手时直接全部卖出。"""
    if shares >= holding - 1e-9:
        return holding
    q = float(round_lot(shares, code))
    if holding - q < lot_size(code):   # 卖完后只剩零股 → 一并卖出，避免留下难以处理的零股
        return holding
    return q


def ipo_no_limit(code: str, listing_date: date | None, on: date, days_since_listing: int | None) -> bool:
    """新股上市初期不设涨跌幅限制：
    - 科创板（2019-07-22 起）、创业板注册制（2020-08-24 起）、主板注册制（2023-04-10 起）：上市后前 5 个交易日；
    - 北交所：上市首日；
    - 更早的主板/创业板新股：首日有 44%/−36% 的特殊限制，此处按“首日不按 10% 限制”近似处理。
    days_since_listing：on 是上市后的第几个交易日（上市首日为 0）。"""
    if listing_date is None or days_since_listing is None:
        return False
    b = board_of(code)
    if b == "北交所":
        return days_since_listing == 0
    registered = (b == "科创板") or (b == "创业板" and listing_date >= CHINEXT_REFORM) or (b == "主板" and listing_date >= MAIN_BOARD_REG)
    return days_since_listing < 5 if registered else days_since_listing == 0


@dataclass
class FeeBreakdown:
    commission: float
    stamp_tax: float
    transfer_fee: float

    @property
    def total(self) -> float:
        return self.commission + self.stamp_tax + self.transfer_fee


def stamp_tax_rate(on: date, side: str) -> float:
    """按成交日期查历史印花税率（见 STAMP_TAX_SCHEDULE）。"""
    buy, sell = 0.002, 0.002
    for start, b, s_ in STAMP_TAX_SCHEDULE:
        if on >= start:
            buy, sell = b, s_
    return sell if side == "sell" else buy


def transfer_fee(amount: float, on: date, fee: FeeConfig, code: str | None = None, shares: float | None = None) -> float:
    """过户费：2015-08-01 起沪深统一按成交金额收取（0.002%，2022-04-29 起 0.001%）。
    此前仅沪市收取，按股数计（1 元/千股，2012-09-01 起 0.6 元/千股，最低 1 元）；深市不收。
    未提供 code/shares 时按 2015 年后的金额口径近似。"""
    if on >= TRANSFER_FEE_2022:
        return amount * fee.transfer_fee_rate
    if on >= TRANSFER_FEE_2015 or code is None or shares is None:
        return amount * 0.00002
    if not code.startswith("6"):
        return 0.0
    per_share = 0.0006 if on >= SH_TRANSFER_2012 else 0.001
    return max(shares * per_share, 1.0)


def trade_fees(amount: float, side: str, on: date, fee: FeeConfig | None = None,
               code: str | None = None, shares: float | None = None) -> FeeBreakdown:
    """amount 为成交金额（元）。side: buy / sell。"""
    fee = fee or SETTINGS.fee
    if amount <= 0:
        return FeeBreakdown(0.0, 0.0, 0.0)
    commission = max(amount * fee.commission_rate, fee.min_commission)
    transfer = transfer_fee(amount, on, fee, code, shares)
    return FeeBreakdown(round(commission, 2), round(amount * stamp_tax_rate(on, side), 2), round(transfer, 2))


def slipped_price(price: float, side: str, slippage_bps: float) -> float:
    s = slippage_bps / 1e4
    return price * (1 + s) if side == "buy" else price * (1 - s)
