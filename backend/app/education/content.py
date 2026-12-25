"""量化金融教学中心。

每节课 = 直觉解释 + 数学公式（LaTeX）+ 参数含义 + 使用误区 + 平台真实源码（运行时反射，永远与实现一致）。
"""
from __future__ import annotations

import inspect
from pathlib import Path

from ..quant import backtest, factors, indicators, market, metrics, ml, risk, rules, signals

BACKEND = Path(__file__).resolve().parents[2]
L = []


def lesson(id, cat, title, intuition, formulas, params=None, pitfalls=None, code=None, exercise=None):
    L.append({"id": id, "category": cat, "title": title, "intuition": intuition, "formulas": formulas,
              "params": params or [], "pitfalls": pitfalls or [], "code_refs": code or [], "exercise": exercise})


# ------------------------------- 技术指标 -------------------------------
lesson("ma", "技术指标", "MA / EMA 移动平均",
       "移动平均把每天的价格“抹平”，用来观察趋势方向。MA 对窗口内每天一视同仁；EMA 越近的价格权重越大，对变化反应更快，但也更容易被噪声干扰。",
       [r"MA_t(n)=\frac{1}{n}\sum_{i=0}^{n-1}C_{t-i}",
        r"EMA_t = \alpha C_t + (1-\alpha)EMA_{t-1},\quad \alpha=\frac{2}{n+1}",
        r"\text{EMA 的有效记忆长度} \approx \frac{1}{\alpha}=\frac{n+1}{2}\ \text{（权重按 }(1-\alpha)^k\text{ 指数衰减）}"],
       [("n", "窗口长度：5/10 日看短线，20 日（月线）看波段，60 日（季线）看中期，250 日（年线）看牛熊")],
       ["均线是滞后指标，只能确认趋势、不能预测拐点", "震荡市中均线交叉会频繁发出假信号（来回打脸）", "前复权与后复权价格计算出的 MA 数值不同，但交叉时点一致"],
       [indicators.ma, indicators.ema, indicators.add_ma],
       "在行情页切换 MA 与 EMA，观察同一次下跌中哪条线先拐头？为什么？")
lesson("macd", "技术指标", "MACD 指数平滑异同移动平均",
       "MACD 衡量“快均线比慢均线高出多少”。DIF>0 说明短期均价高于长期均价（多头），DIF 上穿 DEA 叫金叉，表示上涨动能在增强。柱状线是 DIF 与 DEA 的差，反映动能变化的速度（二阶导数的味道）。",
       [r"DIF_t = EMA_{12}(C)_t - EMA_{26}(C)_t", r"DEA_t = EMA_9(DIF)_t", r"MACD_t = 2\times(DIF_t - DEA_t)"],
       [("12/26/9", "快线、慢线、信号线周期（Gerald Appel 1970 年代提出的经典参数）")],
       ["国内软件的柱状线乘以 2，国外一般不乘，阅读资料时注意", "零轴下方的金叉往往只是下跌中的反弹", "“顶背离/底背离”主观性强，平台未将其作为自动信号"],
       [indicators.add_macd], "用回测中心比较 MACD 默认参数与 (8,26,9)，再看参数扫描里的 DSR，思考参数优化是否可靠。")
lesson("kdj", "技术指标", "KDJ 随机指标",
       "RSV 表示今天收盘价位于过去 9 天最高最低区间的什么位置（0% 是最低、100% 是最高）。K、D 是对 RSV 的两次平滑，J 放大了 K 与 D 的差距，更敏感。",
       [r"RSV_t=\frac{C_t-\min(L_{t-8..t})}{\max(H_{t-8..t})-\min(L_{t-8..t})}\times 100",
        r"K_t=\tfrac{2}{3}K_{t-1}+\tfrac{1}{3}RSV_t,\quad D_t=\tfrac{2}{3}D_{t-1}+\tfrac{1}{3}K_t,\quad K_0=D_0=50", r"J_t=3K_t-2D_t"],
       [("9,3,3", "RSV 窗口 9 天，K、D 平滑因子 1/3")],
       ["强势股可能长期“超买”（J>100）仍继续上涨，超买≠要跌", "初值 50 会影响前几十根 K 线的数值，样本太短时不可靠"],
       [indicators.add_kdj, indicators._kdj_np])
lesson("rsi", "技术指标", "RSI 相对强弱指标",
       "RSI 比较一段时间内“上涨幅度之和”占“总波动幅度之和”的比例。RSI=70 表示最近的涨幅占了总波动的 70%。",
       [r"U_t=\max(C_t-C_{t-1},0),\quad D_t=|C_t-C_{t-1}|",
        r"RSI_t=100\times\frac{SMA(U,n,1)_t}{SMA(D,n,1)_t},\quad SMA(X,n,1)_t=\frac{X_t+(n-1)SMA_{t-1}}{n}"],
       [("n", "6 日偏短线，14 日为 Wilder 原始参数")],
       ["Wilder 平滑（α=1/n）与普通 EMA（α=2/(n+1)）不同，不同软件数值会有差异", "趋势行情中 RSI 会长时间停留在超买/超卖区"],
       [indicators.add_rsi, indicators.sma_cn])
lesson("boll", "技术指标", "BOLL 布林带",
       "以 20 日均线为中轨，上下各加减 2 倍标准差。若收益近似正态，价格约 95% 的时间落在带内；带宽收窄常预示波动即将放大。",
       [r"MID_t=MA_{20}(C)_t", r"UP_t = MID_t + k\sigma_t,\quad LOW_t = MID_t - k\sigma_t,\quad \sigma_t=\sqrt{\tfrac{1}{n}\sum_{i=0}^{n-1}(C_{t-i}-MID_t)^2}",
        r"\%b_t=\frac{C_t-LOW_t}{UP_t-LOW_t}"],
       [("n=20, k=2", "窗口与倍数")],
       ["股价收益存在“肥尾”，跌破下轨的频率远高于正态分布估计的 2.5%", "本平台使用总体标准差（ddof=0），通达信等软件可能使用样本标准差"],
       [indicators.add_boll])
lesson("atr", "技术指标", "ATR 平均真实波幅",
       "ATR 衡量“每天通常波动多少元”，考虑了跳空缺口。它不判断方向，常用于设置止损距离与仓位大小（波动大则少买）。",
       [r"TR_t=\max(H_t-L_t,\ |H_t-C_{t-1}|,\ |L_t-C_{t-1}|)", r"ATR_t=\frac{(n-1)ATR_{t-1}+TR_t}{n}",
        r"\text{吊灯止损: } C_t < \max(C_{t-21..t}) - 3\cdot ATR_t"],
       [("n=14", "Wilder 原始参数")],
       ["ATR 是价格单位，不同股票比较时用 ATR/价格", "除权日未复权价格会产生虚假的巨大 TR，平台用复权价计算"],
       [indicators.add_atr])

# ------------------------------- 信号与选股 -------------------------------
lesson("signals", "信号系统", "规则信号与历史表现检验",
       "每条信号规则都是一个只使用当日及以前数据的布尔条件。平台不仅告诉你“触发了”，还统计该规则在这只股票历史上触发后 5/10/20 日的收益，并与“随便哪天买入”的无条件基线对比。如果规则的胜率和基线差不多，它就没有信息量。",
       [r"\text{触发后收益 } r^{(h)}_t = \frac{C_{t+h}}{O_{t+1}}-1 \quad(\text{T+1 开盘买入才是可执行的})",
        r"\text{胜率 Wilson 95\% 区间: }\ \frac{\hat p+\frac{z^2}{2n}\pm z\sqrt{\frac{\hat p(1-\hat p)}{n}+\frac{z^2}{4n^2}}}{1+\frac{z^2}{n}}",
        r"t=\frac{\bar r}{s/\sqrt{n}}\quad(\text{注意：重叠持有期使样本不独立，t 值会被高估})"],
       None, ["样本只有十几次时，胜率 70% 的置信区间可能是 [40%, 90%]，几乎说明不了什么", "同一股票上反复挑规则本身就是一种过拟合"],
       [signals.analyze, signals.rule_history, signals._wilson, signals.forward_returns])
lesson("factor", "多因子选股", "因子标准化与打分",
       "不同因子量纲不同（PE 是倍数、市值是元），需要先去极值再标准化成 z-score，才能加权求和。方向为负的因子（如 PE 越低越好）乘以 −1。",
       [r"x'_i=\text{clip}(x_i,\ q_{1\%},\ q_{99\%})", r"z_i=\frac{x'_i-\bar{x}'}{\sigma_{x'}}", r"S_i=\frac{1}{\sum|w_k|}\sum_k w_k\, d_k\, z_{i,k}",
        r"IC=\text{corr}_{\text{rank}}(S_{i,t},\ r_{i,t+1})\ \ (\text{信息系数，检验因子有效性的常用指标})"],
       [("d_k", "因子方向 ±1"), ("w_k", "权重")],
       ["快照中的 PE/PB 是当前值，用于历史回测会产生未来函数（财报公布时间问题）", "小市值因子在 A 股长期有效但回撤巨大（如 2017、2021 年）"],
       [factors.zscore_winsor, factors.score, factors.apply_filters])

# ------------------------------- 回测与绩效 -------------------------------
lesson("backtest", "回测方法", "回测引擎与 A 股交易规则",
       "回测是“用历史数据模拟策略”。最常见的错误是用当天收盘价算出信号，又按当天收盘价成交——现实中做不到。本平台信号在 T 日收盘生成，T+1 开盘成交，并模拟 A 股特有的规则。",
       [r"\text{买入成本}=P_{open}(1+s)\cdot Q + \max(Q P\cdot 0.025\%,\,5) + QP\cdot 0.001\%",
        r"\text{卖出所得}=P_{open}(1-s)\cdot Q - \text{佣金} - QP\cdot 0.05\%_{\text{印花税}} - \text{过户费}",
        r"\text{涨停价}=\text{round}_{0.01}\big(C^{ref}_{t-1}(1+\delta)\big),\ \ \delta=10\%\ (\text{主板})/20\%\ (\text{创业/科创})/30\%\ (\text{北交所})",
        r"\text{除权参考价 } C^{ref}_{t-1}=C_{t-1}\cdot\frac{F_{t-1}}{F_t}\ \ (F\text{ 为后复权因子})"],
       [("s", "滑点，默认 5bp"), ("Q", "股数，买入为 100 的整数倍")],
       ["开盘涨停买不进、开盘跌停卖不出——忽略这一点会严重高估追涨策略", "T+1 意味着当天买入当天无法止损", "停牌期间无法交易，复牌后可能连续跌停"],
       [backtest.run_engine, rules.limit_prices, rules.trade_fees, rules.limit_pct])
lesson("metrics", "回测方法", "收益与风险指标",
       "只看总收益是不够的：同样赚 50%，一个过程平稳、一个中途腰斩，风险完全不同。",
       [r"CAGR=\left(\frac{E_T}{E_0}\right)^{252/T}-1", r"Sharpe=\frac{\overline{r-r_f}}{\sigma_r}\sqrt{252}",
        r"Sortino=\frac{\overline{r-r_f}}{\sqrt{\overline{\min(r-r_f,0)^2}}}\sqrt{252}",
        r"MDD=\max_t\left(1-\frac{E_t}{\max_{s\le t}E_s}\right)", r"Calmar=\frac{CAGR}{MDD}",
        r"r_p-r_f=\alpha+\beta(r_m-r_f)+\varepsilon,\quad IR=\frac{\overline{r_p-r_m}}{\sigma(r_p-r_m)}\sqrt{252}"],
       None, ["胜率高不代表赚钱：盈亏比同样重要（期望 = 胜率×平均盈利 − 败率×平均亏损）", "基准沪深300为价格指数，不含分红，与含分红的策略比较时对策略略有利"],
       [metrics.performance, metrics.sharpe, metrics.max_drawdown, metrics.alpha_beta])
lesson("overfit", "回测方法", "过拟合、PSR 与紧缩夏普比率 DSR",
       "试了 100 组参数，总有一组碰巧表现很好。DSR 回答：考虑到你试了 N 次，最优结果的夏普比率仍然显著为正的概率有多大？",
       [r"PSR(SR^*)=\Phi\left(\frac{(\widehat{SR}-SR^*)\sqrt{n-1}}{\sqrt{1-\gamma_3\widehat{SR}+\frac{\gamma_4-1}{4}\widehat{SR}^2}}\right)",
        r"SR^*=\sqrt{V[\{SR_k\}]}\left((1-\gamma)\Phi^{-1}\left(1-\tfrac{1}{N}\right)+\gamma\,\Phi^{-1}\left(1-\tfrac{1}{Ne}\right)\right),\ \gamma\approx0.5772",
        r"DSR = PSR(SR^*)"],
       [("γ₃, γ₄", "收益的偏度与峰度：负偏、肥尾会降低 PSR"), ("N", "尝试的参数组合数")],
       ["参数越多、尝试越多，SR* 越高，越难通过检验", "参考：Bailey & López de Prado (2014), The Deflated Sharpe Ratio"],
       [metrics.probabilistic_sharpe, metrics.deflated_sharpe, backtest.param_scan])
lesson("walkforward", "回测方法", "滚动前进验证（Walk-Forward）",
       "把历史切成若干段：每次只用“过去”挑选参数，然后在紧接着的“未来”一段检验，再向前滚动。把所有样本外片段拼接起来，才是对策略真实能力的估计。样本内夏普远高于样本外，就是过拟合的证据。",
       [r"\theta^*_k=\arg\max_\theta\ Sharpe(\theta;\ [0,s_k)),\quad \text{OOS}_k=Perf(\theta^*_k;\ [s_k,s_{k+1}))",
        r"\text{衰减比}=\frac{Sharpe_{OOS}}{Sharpe_{IS}}\ \ (\text{经验上 }<0.5\text{ 需警惕})"],
       None, ["测试集只能用一次：看了结果再改策略，测试集就变成了训练集"],
       [backtest.walk_forward])
lesson("bias", "回测方法", "未来函数、数据泄漏与幸存者偏差",
       "三大回测陷阱：①未来函数——用到了当时还不知道的信息（如用当日收盘价成交、用报告期而非公告日的财报）；②数据泄漏——训练和测试数据通过重叠的标签“串通”；③幸存者偏差——只用今天还活着的股票做历史回测，自动排除了退市的失败者。",
       [r"\text{因果性: } f(X_{0..t}) = f(X_{0..T})_{[0..t]}\quad\forall t<T",
        r"\text{财报可用日} = \max(\text{公告日},\ \text{法定截止日})"],
       None, ["本平台的轮动回测使用“当前”沪深300成分股，存在幸存者偏差，页面已明确标注", "前复权价格本身含有“未来的分红信息”，但只影响价格水平不影响收益率；涉及价格阈值的规则应使用后复权"],
       [backtest.strategy_targets, backtest.rotation_targets])

# ------------------------------- 机器学习 -------------------------------
lesson("ml_setup", "机器学习", "预测问题的正确建模",
       "把“明天涨不涨”转化为二分类问题：特征 X_t 只用 t 日收盘前已知的信息；标签 y_t 为 T+1 开盘买入、持有 h 天后是否赚钱。金融数据信噪比极低，AUC 0.52~0.55 就已经很难得。",
       [r"y_t=\mathbb{1}\left[\frac{C_{t+h}}{O_{t+1}}-1>0\right]", r"\hat p_t=P(y_t=1\mid X_t)",
        r"\text{Logistic: } \hat p=\sigma(w^\top x+b)=\frac{1}{1+e^{-(w^\top x+b)}}", r"\min_w\ -\sum_i[y_i\log\hat p_i+(1-y_i)\log(1-\hat p_i)]+\frac{1}{2C}\|w\|^2"],
       None, ["标签窗口重叠：相邻样本共享 h−1 天的收益，必须 purge", "标准化必须只在训练集上 fit，否则测试集的均值/方差泄漏进训练"],
       [ml.build_features, ml._model])
lesson("ml_cv", "机器学习", "Purged Walk-Forward 交叉验证",
       "普通 K 折交叉验证会随机打乱时间，用未来训练、预测过去，在金融数据上严重高估效果。Purged walk-forward 只用过去训练，并剔除训练集末尾与测试期标签重叠的 h 天，再留 embargo 缓冲。",
       [r"\text{Train}_k=[0,\ s_k-h-e),\quad \text{Test}_k=[s_k,\ s_{k+1})"],
       [("h", "预测周期"), ("e", "embargo 缓冲天数")], ["参考：López de Prado (2018), Advances in Financial Machine Learning, Ch.7"],
       [ml.predict])
lesson("ml_uncertainty", "机器学习", "概率、校准与不确定性",
       "一个只会输出 0.5 的模型是“诚实但无用”的；一个输出 0.9 但实际命中 50% 的模型是“自信但错误”的。平台用 AUC 衡量排序能力、Brier 分数衡量概率准确度、校准曲线检查“说 60% 是否真的 60%”，并用 bootstrap 集成给出概率区间。",
       [r"AUC=P(\hat p_{i}>\hat p_{j}\mid y_i=1,y_j=0)", r"Brier=\frac{1}{n}\sum(\hat p_i-y_i)^2,\quad BSS=1-\frac{Brier}{Brier_{\text{climatology}}}",
        r"\hat p^{(b)}=f_b(x_{T}),\ \ f_b\ \text{在第 }b\text{ 个分块 bootstrap 样本上训练},\ \ [\,q_{5\%},q_{95\%}\,]"],
       None, ["AUC 的 95% 置信区间包含 0.5 时，请把预测当作“无信息”", "BSS<0 表示还不如直接用历史上涨频率当预测"],
       [ml._auc_ci, ml._block_bootstrap_idx, ml._importance])
lesson("gbdt", "机器学习", "梯度提升树 GBDT",
       "GBDT 逐棵训练浅层决策树，每棵树拟合之前所有树的残差（负梯度）。它能自动捕捉非线性与交互作用，但在噪声大的金融数据上极易过拟合，所以平台限制树深 3、学习率 0.05、叶子最少 40 样本并加 L2 正则。",
       [r"F_m(x)=F_{m-1}(x)+\eta\, h_m(x),\quad h_m=\arg\min_h\sum_i\left(g_i-h(x_i)\right)^2,\ \ g_i=-\frac{\partial L(y_i,F)}{\partial F}\Big|_{F_{m-1}}"],
       None, ["置换重要性衡量“打乱某特征后 AUC 下降多少”，比树模型自带的分裂增益更可靠"], [ml._model, ml._importance])

# ------------------------------- 风险与市场 -------------------------------
lesson("risk", "风险管理", "组合波动率、VaR、CVaR 与风险贡献",
       "分散投资降低风险的关键是相关性：两只高度相关的股票等于一只。风险贡献告诉你组合的风险究竟来自哪里——常常 20% 的仓位贡献了 50% 的风险。",
       [r"\sigma_p=\sqrt{w^\top\Sigma w}\cdot\sqrt{252}", r"RC_i=\frac{w_i(\Sigma w)_i}{\sqrt{w^\top\Sigma w}},\quad \sum_i RC_i=\sigma_p",
        r"VaR_{95\%}=-q_{5\%}(r_p),\quad CVaR_{95\%}=-E[r_p\mid r_p\le q_{5\%}]", r"HHI=\sum w_i^2,\quad N_{eff}=1/HHI"],
       None, ["历史 VaR 假设未来像过去，极端行情（如 2015 年股灾）会远超 VaR", "CVaR 比 VaR 更能反映尾部风险"],
       [risk.portfolio_risk])
lesson("sentiment", "市场分析", "市场情绪指数与行业轮动",
       "情绪指数综合了上涨家数占比、涨跌停对比、封板率、中位涨幅和连板高度。行业轮动用不同周期的涨幅排名变化，识别资金可能正在流入的方向。",
       [r"S=100\times(0.35\,b+0.20\,\ell+0.15\,s+0.20\,m+0.10\,h)",
        r"b=\frac{N_{up}}{N_{up}+N_{down}},\ \ell=\frac{ZT}{ZT+DT},\ s=\frac{ZT}{ZT+ZB},\ m=\text{clip}\left(\frac{\tilde r+3\%}{6\%},0,1\right),\ h=\min\left(\frac{H}{7},1\right)",
        r"\Delta rank = rank_{20d}-rank_{5d}"],
       None, ["情绪是描述性统计，“冰点”之后不一定立即反弹", "权重为经验设定，可在教学中自行修改源码实验"],
       [market.sentiment, market.rotation_matrix])
lesson("a_share_rules", "A股规则", "T+1、涨跌停、停牌与复权",
       "A 股与美股差异很大：①T+1，当日买入次日才能卖；②涨跌幅限制，主板 ±10%、创业板/科创板 ±20%、北交所 ±30%、主板风险警示股 ±5%（2026-07-06 起调整为 ±10%），新股上市前 5 日不设涨跌幅（注册制板块）；③停牌期间无法交易；④分红送转导致价格跳空，必须复权才能正确计算收益。",
       [r"F_t=\frac{P^{hfq}_t}{P^{raw}_t}\ (\text{后复权因子}),\quad P^{qfq}_t=P^{hfq}_t\cdot\frac{P^{raw}_T}{P^{hfq}_T}",
        r"\text{分红再投资: } Q_t = Q_{t-1}\cdot\frac{F_t}{F_{t-1}}"],
       None, ["前复权价格会随着每次分红而改变历史数值，因此平台底层只存储不复权与后复权，前复权实时推导", "印花税 2023-08-28 起由 0.1% 降为 0.05%，回测按日期自动切换"],
       [rules.board_of, rules.limit_pct, rules.round_price, rules.stamp_tax_rate])


LESSONS = {l["id"]: l for l in L}


def list_lessons() -> list[dict]:
    return [{"id": l["id"], "category": l["category"], "title": l["title"]} for l in L]


def get_lesson(id: str) -> dict:
    l = LESSONS[id]
    code = []
    for fn in l["code_refs"]:
        try:
            src = inspect.getsource(fn)
            file = Path(inspect.getsourcefile(fn)).relative_to(BACKEND).as_posix()   # 只给项目内的路径，不露出本机目录
            line = inspect.getsourcelines(fn)[1]
        except (OSError, TypeError):
            continue
        code.append({"name": fn.__name__, "file": file, "line": line, "source": src})
    return {**{k: v for k, v in l.items() if k != "code_refs"}, "code": code,
            "params": [{"name": p[0], "desc": p[1]} for p in l["params"]]}
