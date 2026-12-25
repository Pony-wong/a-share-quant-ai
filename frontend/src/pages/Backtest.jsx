import { useEffect, useMemo, useRef, useState } from 'react'
import { FlaskConical, TriangleAlert } from 'lucide-react'
import { api, cls, fmt, gain, num, pct, post, to, waitJob, yuan } from '../api'
import { Disclaimer, EChart, Empty, ErrorBox, Meta, baseAxis, tooltip, useTitle } from '../components/ui'
import { StockField } from './Portfolio'
import './tools.css'

const MODES = [
  ['single', '单次回测', '用一组参数，看照着做会怎样'],
  ['scan', '参数扫描', '常见参数全试一遍，再查最好的那组是不是碰巧'],
  ['walk_forward', '滚动验证', '只用过去挑参数，放到没见过的时间里考它'],
  ['rotation', '多股轮动', '每隔一段时间，换成近期涨得多的几只'],
]
const PARAM = { fast: '快线天数', slow: '慢线天数', signal: '信号线天数', n: '计算天数', low: '低于多少买入', high: '高于多少卖出', k: '带宽倍数', entry: '创几天新高买入', exit: '创几天新低卖出',
  threshold: '得分门槛', lookback: '看过去几天的涨幅', skip: '跳过最近几天', top_n: '同时持有几只', rebalance_every: '隔几天换一次', max_stocks: '最多用几只股票' }
const ASSUME = { execution: '什么时候成交', slippage_bps: '滑点', commission: '佣金', stamp_tax: '印花税', transfer_fee: '过户费', lot: '一次买多少', limit: '涨跌停和停牌', dividends: '分红', st: 'ST 股票', benchmark: '和谁比' }
const paramText = (p) => Object.entries(p || {}).map(([k, v]) => `${PARAM[k] || k} ${v}`).join('，') || '没有参数'
const wan = (v) => (v >= 1e4 ? (v / 1e4).toFixed(1).replace(/\.0$/, '') + ' 万元' : yuan(v))
const keep = { res: null, form: null } // 点进别的页面再回来，条件和结果还在
const START = { symbol: '600519', strategy: 'ma_cross', params: null, mode: 'single', start: '', end: '', cash: 1000000, fee: 2.5, slip: 5, folds: 5,
  rot: { pool: 'watchlist', symbols: '', max_stocks: 30, top_n: 5, lookback: 120, skip: 20, rebalance_every: 20 } }

/** 没拿到可靠的复权数据时，分红送股那天会出现假的大跌，结果不能当真。 */
export const RawPrice = ({ meta, what }) => /退回不复权/.test(meta?.note || '') ? (
  <div className="notice" style={{ marginBottom: 16 }}><b>{what}先别当真。</b>这只股票没有拿到可靠的复权数据，只能用原始价格算，分红送股那天会出现假的大跌。</div>
) : null

function Notes({ items }) {
  const list = items.filter(Boolean)
  return list.length ? <ul className="tl-notes mt">{list.map((t, i) => <li key={i}><TriangleAlert size={18} aria-hidden /><span>{t}</span></li>)}</ul> : null
}

function EquityChart({ curve, theme, benchName }) {
  const opt = useMemo(() => (p) => ({
    legend: { top: 0, left: 0, icon: 'roundRect', itemWidth: 18, itemHeight: 3, textStyle: { color: p.text2, fontSize: 13 }, data: ['照规则做', curve.benchmark && benchName].filter(Boolean) },
    tooltip: tooltip(p, { formatter: (ps) => {
      const i = ps[0].dataIndex, line = (c, n, v) => `<span style="display:inline-block;width:12px;height:3px;border-radius:2px;background:${c};margin-right:7px;vertical-align:middle"></span>${n}　<b>${v}</b><br/>`
      return `${curve.dates[i]}<br/>${line(p.s[0], '照规则做', fmt(curve.equity[i], 3))}${curve.benchmark ? line(p.text3, benchName, fmt(curve.benchmark[i], 3)) : ''}${line(p.down, '比最高点低', fmt(-curve.drawdown[i] * 100, 1) + '%')}`
    } }),
    axisPointer: { link: [{ xAxisIndex: 'all' }] },
    grid: [{ left: 46, right: 12, top: 38, height: '56%' }, { left: 46, right: 12, top: '77%', height: '15%' }],
    xAxis: [0, 1].map((i) => ({ type: 'category', data: curve.dates, gridIndex: i, boundaryGap: false, ...baseAxis(p), splitLine: { show: false }, axisLabel: { ...baseAxis(p).axisLabel, show: i === 1, hideOverlap: true, alignMaxLabel: 'right', formatter: (v) => v.slice(0, 7) } })),
    yAxis: [{ type: 'value', scale: true, gridIndex: 0, ...baseAxis(p) },
      { type: 'value', gridIndex: 1, splitNumber: 2, ...baseAxis(p), axisLabel: { color: p.text3, fontSize: 12, formatter: (v) => (v * 100).toFixed(0) + '%' } }],
    dataZoom: [{ type: 'inside', xAxisIndex: [0, 1], zoomOnMouseWheel: 'shift', preventDefaultMouseMove: false }],
    series: [
      curve.benchmark && { name: benchName, type: 'line', data: curve.benchmark, showSymbol: false, lineStyle: { width: 1.5, color: p.text3 }, itemStyle: { color: p.text3 } },
      { name: '照规则做', type: 'line', data: curve.equity, showSymbol: false, z: 3, lineStyle: { width: 2.4, color: p.s[0] }, itemStyle: { color: p.s[0] } },
      { name: '回撤', type: 'line', data: curve.drawdown, xAxisIndex: 1, yAxisIndex: 1, showSymbol: false, lineStyle: { width: 1, color: p.down }, areaStyle: { color: p.down, opacity: 0.22 }, itemStyle: { color: p.down } },
    ].filter(Boolean),
  }), [curve, benchName])
  // ECharts 会拦下图上所有滚轮事件，页面滚到这里就卡住；没按 Shift 的滚动不交给它
  return <div className="tl-curve" onWheelCapture={(e) => { if (!e.shiftKey) e.stopPropagation() }}><EChart option={opt} height={400} theme={theme} label={`净值曲线：从 1 变成 ${fmt(curve.equity[curve.equity.length - 1], 2)}`} /></div>
}

const metricRows = (m, bench) => [
  ['累计收益率', pct(m.total_return), cls(m.total_return), '从头到尾一共赚或亏多少'],
  ['年化收益（CAGR）', pct(m.cagr), cls(m.cagr), '折算成平均每年'],
  [`${bench}收益`, pct(m.benchmark_return), cls(m.benchmark_return), '同一段时间，什么都不挑、只买大盘'],
  ['超额收益', pct(m.excess_return), cls(m.excess_return), '比大盘多赚或少赚多少'],
  ['最大回撤', pct(m.max_drawdown, 2, false), 'down', `从最高点最多跌掉多少，发生在 ${m.mdd_peak} 到 ${m.mdd_trough}`],
  ['夏普比率', fmt(m.sharpe), '', '每承担一份波动换来多少收益，一般 1 以上才算不错'],
  ['夏普大于 0 的把握（PSR）', m.psr != null ? pct(m.psr, 0, false) : '—', '', '考虑样本长短和暴涨暴跌以后的估计，95% 以上才算可信'],
  ['索提诺比率', fmt(m.sortino), '', '和夏普类似，但只把下跌算作风险'],
  ['卡玛比率', fmt(m.calmar), '', '年化收益除以最大回撤'],
  ['年化波动率', pct(m.volatility, 1, false), '', '一年里上下晃动的幅度'],
  ['胜率', m.win_rate != null ? pct(m.win_rate, 1, false) : '—', '', '买入再卖出的来回里，赚钱的占多少'],
  ['平均赚 / 平均亏', m.avg_win || m.avg_loss ? `${num(Math.round(m.avg_win))} / ${num(Math.round(m.avg_loss))} 元` : '—', '', '赚的那些平均赚多少，亏的那些平均亏多少'],
  ['盈利因子', fmt(m.profit_factor), '', '赚的总额除以亏的总额，大于 1 才是赚'],
  ['来回次数', m.round_trips ?? '—', '', '买入到卖出算一个来回'],
  ['平均持有', m.avg_holding_days != null ? fmt(m.avg_holding_days, 0) + ' 个交易日' : '—', '', '每个来回平均拿多久'],
  ['Alpha（年化）', pct(m.alpha), cls(m.alpha), '去掉跟着大盘涨跌的部分，剩下的收益'],
  ['Beta', fmt(m.beta), '', '大盘涨跌 1%，它平均跟着动百分之几'],
  ['信息比率', fmt(m.information_ratio), '', '超额收益稳不稳定'],
  ['成交笔数和费用', `${m.trades ?? 0} 笔，${yuan(m.total_fees)}`, '', '佣金、印花税和过户费加在一起'],
  ['没能成交', `${m.blocked_orders ?? 0} 次`, '', '因为停牌、涨跌停或当天买的当天不能卖'],
]

function Result({ r, cash, mode, theme, onMode, busy }) {
  const d = r.data || r, m = d.metrics
  const [tab, setTab] = useState('rounds')
  const bnote = d.assumptions?.benchmark || ''
  const priceOnly = !(bnote.includes('全收益') && !bnote.includes('退回'))
  const bench = priceOnly ? '沪深300价格指数' : '沪深300全收益'
  const ex = m.excess_return, g = d.degradation
  const few = mode === 'rotation' && Array.isArray(d.pool) && d.pool.length <= (d.params?.top_n ?? 0)
  const rounds = [...(d.round_trips || [])].reverse(), open = d.open_positions || []
  const many = mode === 'rotation' // 只测一只股票时，表格里不重复写股票代码
  const stock = (s) => many && <td><a href={to('stock', s)} className="num">{s}</a></td>
  const tabs = [['rounds', '每次赚亏'], ['trades', '交易记录'], ['events', '没能成交'], d.folds && ['folds', '每一段的表现'], ['assume', '回测假设']].filter(Boolean)
  return (
    <div>
      <RawPrice meta={r.meta} what="这次的收益和回撤" />
      <p className="tl-say">{m.total_return < 0 ? '亏了' : '赚了'} <span className={cls(m.total_return)}>{pct(Math.abs(m.total_return), 1, false)}</span>
        {ex != null && (ex > 0.01 ? '，跑赢沪深300' : ex < -0.01 ? `，${m.total_return < 0 ? '还' : '但'}跑输沪深300` : '，和沪深300差不多')}，中途从高点最多跌掉 <span className="down">{pct(m.max_drawdown, 1, false)}</span></p>
      <p className="tl-lead">{m.start} 到 {m.end}，共 {num(m.days)} 个交易日。照这个规则做，{wan(cash)}会变成 <b>{wan(cash * (1 + m.total_return))}</b>
        {m.benchmark_return != null && <>，同期{bench}{m.benchmark_return < 0 ? '跌' : '涨'}了 {pct(Math.abs(m.benchmark_return), 1, false)}</>}。{mode === 'walk_forward' && '每段都只用更早的数据挑参数，这里算的全是考试时的成绩。'}
        一共成交 {num(m.trades ?? 0)} 笔，手续费和税花掉 <b>{yuan(m.total_fees)}</b>，相当于本金的 {pct(m.total_fees / cash, 1, false)}。</p>
      <Notes items={[
        few ? `能挑的只有 ${d.pool.length} 只，都会一直拿着，看不出“挑”有没有用。多加几只股票，或者少拿几只。`
          : m.round_trips === 0 ? '还没有一次买入后又卖出，看不出规则好不好。' : m.round_trips < 30 && `只有 ${m.round_trips} 个来回，次数太少，结果里运气占很大一部分。`,
        g && (g.ratio == null ? `挑参数那段时间的夏普是 ${fmt(g.in_sample_sharpe)}，本来就不赚钱；没见过的时间里是 ${fmt(g.out_of_sample_sharpe)}。`
          : `挑参数那段时间的夏普是 ${fmt(g.in_sample_sharpe)}，到了没见过的时间里是 ${fmt(g.out_of_sample_sharpe)}，剩下 ${pct(g.ratio, 0, false)}。${g.ratio < 0.5 ? '明显变差，说明之前的好成绩多半是凑出来的（过拟合）。' : ''}`),
        mode === 'single' && Object.keys(d.params || {}).length > 0 && '参数是自己选的，换一组结果可能完全不同。用下面两种方法再查一遍，看它是不是碰巧。',
        d.universe_note, d.failed?.length > 0 && `有 ${d.failed.length} 只没下载到，没有参加：${d.failed.join('、')}`,
        priceOnly && bnote && `这次比较用的大盘指数不含分红，会让规则显得更好一点。${bnote}`]} />
      {mode === 'single' && Object.keys(d.params || {}).length > 0 && <div className="row mt"><button className="btn" disabled={busy} onClick={() => onMode('scan')}>做参数扫描</button><button className="btn" disabled={busy} onClick={() => onMode('walk_forward')}>做滚动验证</button></div>}

      <dl className="tl-nums four" style={{ marginTop: 20 }}>
        {[['平均每年', pct(m.cagr, 1), cls(m.cagr)], ['夏普（过 1 才算不错）', fmt(m.sharpe), ''], ['胜率', m.win_rate != null ? pct(m.win_rate, 0, false) : '—', ''], ['平均每次拿', m.avg_holding_days != null ? fmt(m.avg_holding_days, 0) + ' 天' : '—', '']]
          .filter((x) => x[1] !== '—').map(([k, v, c]) => <div key={k}><dt>{k}</dt><dd className={c}>{v}</dd></div>)}
      </dl>

      <div className="card" style={{ marginTop: 18 }}>
        <h3>1 块钱变成多少 <span className="sub">下面绿色部分是比最高点低了多少</span></h3>
        <EquityChart curve={d.curve} theme={theme} benchName={bench} />
        <p className="faint">想看清某一段：电脑上按住 Shift 滚动，手机上两指张开。</p>
        {bnote && <p className="faint">和谁比：{bnote}</p>}
        {r.meta && <div className="mt-s"><Meta meta={r.meta} /></div>}
      </div>

      <details className="card tl-fold tl-more mt" open={window.innerWidth > 860}><summary>全部指标 <span>每一项都有解释</span></summary>
        <div className="scroll"><table className="t tl-defs"><tbody>{metricRows(m, bench).map(([k, v, c, t]) => <tr key={k}><td>{k}</td><td className={'r ' + c}>{v}</td><td>{t}</td></tr>)}</tbody></table></div></details>

      <div className="card mt">
        <nav className="tabs" aria-label="回测明细">{tabs.map(([k, l]) => <button key={k} aria-current={tab === k ? 'true' : undefined} className={tab === k ? 'on' : ''} onClick={() => setTab(k)}>{l}</button>)}</nav>
        {tab === 'rounds' && (rounds.length + open.length === 0 ? <p className="muted">这段时间里没有买卖。</p> : <div className="scroll" style={{ maxHeight: 380 }}><table className="t"><thead><tr>{many && <th>股票</th>}<th>买入</th><th>卖出</th><th className="r">盈亏</th><th className="r">持有交易日</th></tr></thead>
          <tbody>{open.map((t, i) => <tr key={'o' + i}>{stock(t.symbol)}<td>{t.entry}</td><td className="muted">还没卖</td><td className={'r ' + cls(t.unrealized_pnl)}>{gain(t.unrealized_pnl, 0)}</td><td className="r">—</td></tr>)}
            {rounds.map((t, i) => <tr key={i}>{stock(t.symbol)}<td>{t.entry}</td><td>{t.exit}</td><td className={'r ' + cls(t.pnl)}>{gain(t.pnl, 0)}</td><td className="r">{t.days}</td></tr>)}</tbody></table></div>)}
        {tab === 'trades' && (d.trades.length === 0 ? <p className="muted">这段时间里没有买卖。</p> : <><div className="scroll" style={{ maxHeight: 380 }}><table className="t"><thead><tr><th>日期</th>{many && <th>股票</th>}<th>方向</th><th className="r">成交价</th><th className="r">股数</th><th className="r">金额</th><th className="r">费用</th></tr></thead>
          <tbody>{[...d.trades].reverse().map((t, i) => <tr key={i}><td>{t.date}</td>{stock(t.symbol)}<td>{t.side}</td><td className="r">{fmt(t.price, 3)}</td><td className="r">{num(Math.round(t.shares))}</td><td className="r">{num(Math.round(t.amount))}</td><td className="r">{fmt(t.fees)}</td></tr>)}</tbody></table></div>
          {m.trades > d.trades.length && <p className="faint mt-s">一共 {num(m.trades)} 笔，这里只列最近 {d.trades.length} 笔。</p>}</>)}
        {tab === 'events' && (d.events.length === 0 ? <p className="muted">没有。每次想买想卖都成交了。</p> : <div className="scroll" style={{ maxHeight: 380 }}><table className="t"><thead><tr><th>日期</th>{many && <th>股票</th>}<th>原因</th></tr></thead><tbody>{d.events.map((e, i) => <tr key={i}><td>{e.date}</td>{stock(e.symbol)}<td className="wrap">{e.event}</td></tr>)}</tbody></table></div>)}
        {tab === 'folds' && <div className="scroll"><table className="t"><thead><tr><th>第几段</th><th>考试时间</th><th className="r">考试时的夏普</th><th className="r">挑参数时的夏普</th><th>挑中的参数</th><th>用到哪天的数据挑参数</th></tr></thead>
          <tbody>{d.folds.map((f) => <tr key={f.fold}><td>{f.fold}</td><td>{f.test_start} 到 {f.test_end}</td><td className={'r ' + cls(f.test_sharpe)}>{fmt(f.test_sharpe)}</td><td className="r">{fmt(f.train_sharpe)}</td><td>{paramText(f.params)}</td><td>{f.train_end}</td></tr>)}</tbody></table></div>}
        {tab === 'assume' && <div className="scroll"><table className="t tl-defs"><tbody>{Object.entries(d.assumptions).filter(([, v]) => v !== '').map(([k, v]) => <tr key={k}><td>{ASSUME[k] || k}</td><td>{k === 'slippage_bps' ? `每次成交按差万分之 ${v} 的价格算` : String(v).replace(/([\d.]+)‱/g, '万分之 $1')}</td></tr>)}</tbody></table></div>}
      </div>
    </div>
  )
}

function ScanResult({ r, onMode, busy }) {
  const d = r.data, n = d.results.length, pass = d.deflated.dsr >= 0.95
  const rows = [...d.results].sort((a, b) => (b.sharpe ?? -9) - (a.sharpe ?? -9))
  const top = Math.max(...rows.map((x) => Math.abs(x.sharpe ?? 0)), 0.01)
  if (n < 2) return <div className="card"><Empty icon={FlaskConical} title="这个策略没有参数可以试">换一个带参数的策略，再做参数扫描。</Empty></div>
  return (
    <div>
      <RawPrice meta={r.meta} what="这次的排名" />
      <p className="tl-say">试了 {n} 组参数，最好的一组{pass ? '不太像是碰巧' : '很可能只是碰巧'}</p>
      <p className="tl-lead">最好的是 <b>{paramText(d.best.params)}</b>：累计 <span className={cls(d.best.total_return)}>{pct(d.best.total_return, 1)}</span>，从高点最多跌掉 {pct(d.best.max_drawdown, 1, false)}，夏普 {fmt(d.best.sharpe)}。{''}
        试得越多，越容易碰上一组好看的。扣掉这个运气成分后，它真正有效的把握约 <b>{pct(d.deflated.dsr, 0, false)}</b>，一般要到 95% 才算数。</p>
      <div className="row mt"><button className="btn" disabled={busy} onClick={() => onMode('walk_forward')}>再做滚动验证</button></div>
      <div className="card" style={{ marginTop: 20 }}><h3>每组参数的结果</h3>
        <div className="scroll" style={{ maxHeight: 460 }}><table className="t tl-scan"><thead><tr><th>参数</th><th className="r">夏普</th><th><span className="sr">夏普大小</span></th><th className="r">累计收益</th><th className="r">最大回撤</th></tr></thead>
          <tbody>{rows.map((x, i) => <tr key={i}><td>{paramText(x.params)}</td><td className="r">{fmt(x.sharpe)}</td><td style={{ width: '22%' }}><div className="tl-mini"><i style={{ width: (Math.max(x.sharpe ?? 0, 0) / top) * 100 + '%' }} /></div></td>
            <td className={'r ' + cls(x.total_return)}>{pct(x.total_return)}</td><td className="r">{pct(x.max_drawdown, 1, false)}</td></tr>)}</tbody></table></div>
        <p className="faint mt">紧缩夏普比率（DSR）{pct(d.deflated.dsr, 1, false)}，门槛夏普 SR* 为每天 {fmt(d.deflated.sr_star, 4)}，一共尝试 {d.deflated.trials} 组。{d.interpretation}</p>
        {r.meta && <div className="mt-s"><Meta meta={r.meta} /></div>}</div>
    </div>
  )
}

const code = (a) => (/^\d{6}$/.test(a || '') ? a : null)
export default function Backtest({ arg, theme }) {
  useTitle('策略回测')
  const other = code(arg) && keep.form && keep.form.symbol !== arg // 从别的股票页点进来：换股票，旧结果不再显示
  const [strats, setStrats] = useState([])
  const [form, setFormRaw] = useState(() => ({ ...START, ...keep.form, ...(code(arg) ? { symbol: arg } : {}) }))
  const [res, setResRaw] = useState(other ? null : keep.res)
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(false)
  const [prog, setProg] = useState(null)
  const out = useRef(null)
  const setForm = (patch) => setFormRaw((f) => (keep.form = { ...f, ...patch }))
  const setRes = (r) => { keep.res = r; setResRaw(r) }
  const setRot = (patch) => setForm({ rot: { ...form.rot, ...patch } })
  const load = () => api('/backtest/strategies').then((r) => setStrats(r.data)).catch((e) => setErr(e.message))
  useEffect(() => { load() }, [])
  const spec = strats.find((s) => s.id === form.strategy)
  const params = form.params || spec?.defaults || {}
  const { mode, rot } = form
  const inverted = params.fast !== undefined && +params.fast >= +params.slow

  const run = async (m = mode) => {
    const nums = m === 'rotation' ? ['max_stocks', 'top_n', 'lookback', 'skip', 'rebalance_every'].map((k) => rot[k]) : m === 'single' ? Object.values(params) : []
    if (nums.some((v) => v === '' || !Number.isFinite(+v))) return setErr('有参数没填，或者填的不是数字。')
    if (form.start && form.end && form.start >= form.end) return setErr('开始日期要早于结束日期。')
    setForm({ mode: m }); setBusy(true); setErr(null); setRes(null); setProg(null)
    if (window.innerWidth <= 1100) setTimeout(() => out.current?.scrollIntoView({ block: 'start' }), 60)
    const cash = m === 'rotation' ? 1000000 : +form.cash
    try {
      if (m === 'rotation') {
        const j = await post('/backtest/rotation', { pool: rot.pool, symbols: rot.symbols.split(/[,\s，、]+/).filter(Boolean), start: form.start || null, ...Object.fromEntries(['max_stocks', 'top_n', 'lookback', 'skip', 'rebalance_every'].map((k) => [k, +rot[k]])) })
        setRes({ mode: m, cash, r: await waitJob(j.job_id, setProg) })
      } else {
        const dates = m === 'walk_forward' ? { folds: +form.folds } : { start: form.start || null, end: form.end || null }
        setRes({ mode: m, cash, r: await post('/backtest/run', { symbol: form.symbol, strategy: form.strategy, mode: m, params: m === 'single' ? Object.fromEntries(Object.entries(params).map(([k, v]) => [k, +v])) : {},
          initial_cash: cash, commission_rate: form.fee / 1e4, slippage_bps: +form.slip, ...dates }) })
      }
    } catch (e) { setErr(e.message) }
    setBusy(false)
  }
  const field = (k, v, onChange, extra = {}) => <label className="f" key={k}>{PARAM[k] || k}<input className="input" type="number" step="any" inputMode="decimal" value={v} onChange={onChange} {...extra} /></label>
  const fail = res && (res.r.data?.error || res.r.error)
  return (
    <div className="tl-page">
      <header className="tl-head"><div><h1>策略回测</h1><p>拿过去的真实行情检验一个买卖规则：如果当年照着做，会赚还是会亏。过去有效，不代表以后也有效。</p></div></header>
      <div className="tl-side">
        <form className="card tl-gap tl-stick" onSubmit={(e) => { e.preventDefault(); run() }}>
          <fieldset className="tl-modes"><legend className="sr">回测方式</legend>{MODES.map(([k, t, s]) => <label key={k}><input type="radio" name="mode" checked={mode === k} onChange={() => setForm({ mode: k })} /><span><b>{t}</b><small>{s}</small></span></label>)}</fieldset>
          {mode !== 'rotation' ? <>
            <StockField value={form.symbol} onPick={(s) => setForm({ symbol: s.symbol })} />
            <div className="tl-f"><label className="f">策略<select className="input" value={form.strategy} onChange={(e) => setForm({ strategy: e.target.value, params: null })}>{strats.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>{spec && <span>{spec.description}</span>}</div>
            {mode === 'single' && spec && Object.keys(spec.defaults).length > 0 && <div className="tl-two">{Object.keys(spec.defaults).map((k) => field(k, params[k] ?? '', (e) => setForm({ params: { ...params, [k]: e.target.value } })))}</div>}
            {mode === 'single' && inverted && <p className="warn" style={{ fontSize: 13 }}>快线天数要小于慢线天数，不然买卖信号会反过来。</p>}
          </> : <>
            <label className="f">从哪些股票里挑<select className="input" value={rot.pool} onChange={(e) => setRot({ pool: e.target.value })}><option value="watchlist">我的自选</option><option value="hs300">沪深300（现在的成分股）</option><option value="custom">自己填</option></select></label>
            {rot.pool === 'custom' && <label className="f">股票代码，用逗号或空格隔开<textarea className="input" rows={2} value={rot.symbols} onChange={(e) => setRot({ symbols: e.target.value })} placeholder="600519, 000001" /></label>}
            <div className="tl-two">{['top_n', 'rebalance_every', 'lookback', 'skip', 'max_stocks'].map((k) => field(k, rot[k], (e) => setRot({ [k]: e.target.value }), { min: 0, step: 1 }))}</div>
          </>}
          <details className="tl-more"><summary>更多设置 <span>{mode === 'rotation' ? '开始日期' : '时间、本金、手续费'}</span></summary>
            <div className="tl-two">
              {mode !== 'walk_forward' && <label className="f">开始日期<input className="input" type="date" value={form.start} onChange={(e) => setForm({ start: e.target.value })} /></label>}
              {(mode === 'single' || mode === 'scan') && <label className="f">结束日期<input className="input" type="date" value={form.end} onChange={(e) => setForm({ end: e.target.value })} /></label>}
              {mode === 'walk_forward' && <label className="f">切成几段<input className="input" type="number" min="2" max="10" value={form.folds} onChange={(e) => setForm({ folds: e.target.value })} /></label>}
              {mode !== 'rotation' && <>
                <label className="f">本金（元）<input className="input" type="number" min="10001" step="any" value={form.cash} onChange={(e) => setForm({ cash: e.target.value })} /></label>
                <label className="f">佣金（万分之几）<input className="input" type="number" min="0" max="30" step="any" value={form.fee} onChange={(e) => setForm({ fee: e.target.value })} /></label>
                <label className="f">滑点（万分之几）<input className="input" type="number" min="0" max="500" step="any" value={form.slip} onChange={(e) => setForm({ slip: e.target.value })} /></label></>}
            </div>
            <p className="faint mt-s">{mode === 'walk_forward' ? '滚动验证会用上全部历史。' : '日期不填，就看最近 5 年。'}{mode !== 'rotation' && '滑点是成交价比看到的价差多少。佣金每笔最低 5 元。'}</p>
          </details>
          <button className="btn primary tl-wide" disabled={busy || (mode !== 'rotation' && !form.symbol)}>{busy ? <><span className="spin" />正在算…</> : '开始回测'}</button>
        </form>

        <div ref={out} style={{ scrollMarginTop: 76, minWidth: 0 }}>
          {err && <div className="notice err" role="alert"><b>没跑成：</b>{err}{strats.length === 0 && <> <button className="btn sm" onClick={() => { setErr(null); load() }}>再试一次</button></>}</div>}
          {busy && <div className="card" role="status"><div className="loading"><span className="spin" /> {prog?.total ? prog.message : mode === 'single' ? '正在算。第一次用这只股票要先下载历史行情，大约 5 到 20 秒' : mode === 'rotation' ? '正在准备每只股票的历史行情，第一次要几分钟' : '正在把每组参数都跑一遍，要几秒到几十秒'}
            {prog?.total > 0 && <div style={{ maxWidth: 420, margin: '16px auto 0' }}><div className="bar-bg"><div className="bar-fg" style={{ width: (prog.done / prog.total) * 100 + '%' }} /></div><p className="mt-s num">{prog.done} / {prog.total}</p></div>}</div></div>}
          {!busy && !res && !err && <div className="card"><Empty icon={FlaskConical} title="左边选好条件，点“开始回测”">
            <p style={{ maxWidth: '30em', margin: '0 auto' }}>算的时候会按真实规则来：当天收盘看信号，第二天开盘才成交，扣掉佣金、印花税和滑点，涨停买不进、跌停卖不出。</p></Empty></div>}
          {!busy && res && (fail ? <div className="notice"><b>算不了：</b>{fail}</div> : res.mode === 'scan' ? <ScanResult r={res.r} busy={busy} onMode={run} /> : <Result r={res.r} cash={res.cash} mode={res.mode} theme={theme} busy={busy} onMode={run} />)}
        </div>
      </div>
      <Disclaimer />
    </div>
  )
}
