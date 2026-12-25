import { useEffect, useMemo, useState } from 'react'
import { api, post, waitJob, fmt, pct, cls } from '../api'
import { EChart, ErrorBox, Loading, Meta, Seg, Stat, Disclaimer, StockSearch, baseAxis, tooltip } from '../components/ui'

function EquityChart({ curve, theme, benchName = '基准' }) {
  const opt = useMemo(() => (p) => ({
    legend: { top: 0, textStyle: { color: p.text2 } },
    tooltip: tooltip(p, { valueFormatter: (v) => (v == null ? '—' : Number(v).toFixed(3)) }),
    axisPointer: { link: [{ xAxisIndex: 'all' }] },
    grid: [{ left: 56, right: 16, top: 28, height: '58%' }, { left: 56, right: 16, top: '74%', height: '18%' }],
    xAxis: [0, 1].map((i) => ({ type: 'category', data: curve.dates, gridIndex: i, ...baseAxis(p), axisLabel: { ...baseAxis(p).axisLabel, show: i === 1 } })),
    yAxis: [{ type: 'value', scale: true, gridIndex: 0, name: '净值', nameTextStyle: { color: p.text3 }, ...baseAxis(p) },
      { type: 'value', gridIndex: 1, name: '回撤', nameTextStyle: { color: p.text3 }, ...baseAxis(p), axisLabel: { color: p.text3, formatter: (v) => (v * 100).toFixed(0) + '%' } }],
    dataZoom: [{ type: 'inside', xAxisIndex: [0, 1] }],
    series: [
      { name: '策略净值', type: 'line', data: curve.equity, showSymbol: false, lineStyle: { width: 2, color: p.s[0] }, itemStyle: { color: p.s[0] } },
      curve.benchmark && { name: benchName, type: 'line', data: curve.benchmark, showSymbol: false, lineStyle: { width: 1.5, color: p.s[1] }, itemStyle: { color: p.s[1] } },
      { name: '回撤', type: 'line', data: curve.drawdown, xAxisIndex: 1, yAxisIndex: 1, showSymbol: false, lineStyle: { width: 1, color: p.down }, areaStyle: { color: p.down, opacity: 0.25 }, itemStyle: { color: p.down } },
    ].filter(Boolean),
  }), [curve, benchName])
  return <EChart option={opt} height={420} theme={theme} />
}

function Metrics({ m, benchName = '基准' }) {
  return (
    <div className="stats">
      <Stat k="累计收益率" v={pct(m.total_return)} c={cls(m.total_return)} />
      <Stat k="年化收益 CAGR" v={pct(m.cagr)} c={cls(m.cagr)} />
      <Stat k={`基准收益(${benchName})`} v={pct(m.benchmark_return)} c={cls(m.benchmark_return)} />
      <Stat k="超额收益" v={pct(m.excess_return)} c={cls(m.excess_return)} />
      <Stat k="最大回撤" v={pct(m.max_drawdown, 2, false)} c="down" title={`${m.mdd_peak} → ${m.mdd_trough}`} />
      <Stat k="夏普比率" v={fmt(m.sharpe)} />
      <Stat k="PSR(夏普>0概率)" v={m.psr != null ? pct(m.psr, 0, false) : '—'} title="Probabilistic Sharpe Ratio" />
      <Stat k="索提诺比率" v={fmt(m.sortino)} />
      <Stat k="卡玛比率" v={fmt(m.calmar)} />
      <Stat k="年化波动率" v={pct(m.volatility, 1, false)} />
      <Stat k="胜率(平仓)" v={m.win_rate != null ? pct(m.win_rate, 1, false) : '—'} />
      <Stat k="盈亏比" v={fmt(m.profit_factor)} />
      <Stat k="平仓次数" v={m.round_trips ?? '—'} />
      <Stat k="平均持仓天数" v={fmt(m.avg_holding_days, 0)} />
      <Stat k="Alpha(年化)" v={pct(m.alpha)} c={cls(m.alpha)} />
      <Stat k="Beta" v={fmt(m.beta)} />
      <Stat k="信息比率" v={fmt(m.information_ratio)} />
      <Stat k="成交笔数 / 费用" v={`${m.trades ?? 0} / ${fmt(m.total_fees, 0)}元`} />
      <Stat k="受限未成交" v={m.blocked_orders ?? 0} title="停牌/涨跌停/T+1 导致的未成交订单数" />
    </div>
  )
}

function Result({ r, theme }) {
  const [tab, setTab] = useState('trades')
  const d = r.data || r
  const bnote = d.assumptions?.benchmark || ''
  const benchName = bnote.includes('全收益') && !bnote.includes('退回') ? '沪深300全收益' : '沪深300价格指数'
  return (
    <div className="card mt">
      <h3>{d.name || ''} {d.symbol || ''} · {d.strategy} <span className="sub">{d.metrics.start} 至 {d.metrics.end}，{d.metrics.days} 个交易日</span></h3>
      <Metrics m={d.metrics} benchName={benchName} />
      <EquityChart curve={d.curve} theme={theme} benchName={benchName} />
      {bnote && <div className={'faint' + (benchName.includes('价格') ? ' down' : '')}>基准：{bnote}</div>}
      {d.universe_note && <div className="notice">{d.universe_note}</div>}
      {d.degradation && <div className="notice info">样本内平均夏普 <b>{fmt(d.degradation.in_sample_sharpe)}</b> → 样本外夏普 <b>{fmt(d.degradation.out_of_sample_sharpe)}</b>
        （衰减比 {fmt(d.degradation.ratio)}）。{d.degradation.ratio != null && d.degradation.ratio < 0.5 ? '样本外表现明显变差，说明参数优化存在过拟合。' : ''}</div>}
      <div className="tabs mt">{[['trades', '交易记录'], ['events', '受限事件'], ['folds', '滚动验证'], ['assume', '回测假设']].filter(([k]) => k !== 'folds' || d.folds).map(([k, l]) =>
        <button key={k} className={tab === k ? 'on' : ''} onClick={() => setTab(k)}>{l}</button>)}</div>
      {tab === 'trades' && <div className="scroll" style={{ maxHeight: 320 }}><table className="t"><thead><tr><th>日期</th><th>代码</th><th>方向</th><th className="r">成交价</th><th className="r">股数</th><th className="r">金额</th><th className="r">费用</th></tr></thead>
        <tbody>{[...d.trades].reverse().map((t, i) => <tr key={i}><td>{t.date}</td><td className="mono">{t.symbol}</td><td className={t.side === '买入' ? 'up' : 'down'}>{t.side}</td><td className="r">{fmt(t.price, 3)}</td><td className="r">{fmt(t.shares, 0)}</td><td className="r">{fmt(t.amount, 0)}</td><td className="r">{fmt(t.fees)}</td></tr>)}</tbody></table></div>}
      {tab === 'events' && <div className="scroll" style={{ maxHeight: 320 }}>{d.events.length === 0 ? <div className="faint">无</div> :
        <table className="t"><tbody>{d.events.map((e, i) => <tr key={i}><td>{e.date}</td><td className="mono">{e.symbol}</td><td>{e.event}</td></tr>)}</tbody></table>}</div>}
      {tab === 'folds' && d.folds && <table className="t"><thead><tr><th>折</th><th>训练截止</th><th>测试区间</th><th>选中参数</th><th className="r">训练夏普</th><th className="r">测试夏普</th></tr></thead>
        <tbody>{d.folds.map((f) => <tr key={f.fold}><td>{f.fold}</td><td>{f.train_end}</td><td>{f.test_start} ~ {f.test_end}</td><td className="mono">{JSON.stringify(f.params)}</td><td className="r">{fmt(f.train_sharpe)}</td><td className={'r ' + cls(f.test_sharpe)}>{fmt(f.test_sharpe)}</td></tr>)}</tbody></table>}
      {tab === 'assume' && <table className="t"><tbody>{Object.entries(d.assumptions).map(([k, v]) => <tr key={k}><td className="faint">{k}</td><td>{String(v)}</td></tr>)}</tbody></table>}
      {r.meta && <div className="mt"><Meta meta={r.meta} /></div>}
    </div>
  )
}

function ScanResult({ r }) {
  const d = r.data
  return (
    <div className="card mt">
      <h3>参数扫描 · {d.strategy} <span className="sub">{d.results.length} 组参数</span></h3>
      <div className={'notice ' + (d.deflated.dsr >= 0.95 ? 'info' : '')}>
        最优参数 <span className="mono">{JSON.stringify(d.best.params)}</span>，夏普 {fmt(d.best.sharpe)}。考虑到尝试了 {d.deflated.trials} 组参数，
        <b>紧缩夏普比率 DSR = {pct(d.deflated.dsr, 1, false)}</b>（门槛夏普 SR* = {fmt(d.deflated.sr_star, 4)}/日）。{d.interpretation}
      </div>
      <div className="scroll mt" style={{ maxHeight: 360 }}><table className="t"><thead><tr><th>参数</th><th className="r">夏普</th><th className="r">累计收益</th><th className="r">最大回撤</th></tr></thead>
        <tbody>{[...d.results].sort((a, b) => (b.sharpe ?? -9) - (a.sharpe ?? -9)).map((x, i) => <tr key={i}><td className="mono">{JSON.stringify(x.params)}</td><td className="r">{fmt(x.sharpe)}</td>
          <td className={'r ' + cls(x.total_return)}>{pct(x.total_return)}</td><td className="r down">{pct(x.max_drawdown, 1, false)}</td></tr>)}</tbody></table></div>
    </div>
  )
}

export default function Backtest({ arg, theme }) {
  const [strats, setStrats] = useState([])
  const [symbol, setSymbol] = useState(/^\d{6}$/.test(arg || '') ? arg : '600519')
  const [strategy, setStrategy] = useState('ma_cross')
  const [params, setParams] = useState({})
  const [mode, setMode] = useState('single')
  const [start, setStart] = useState('')
  const [slip, setSlip] = useState(5)
  const [rot, setRot] = useState({ pool: 'watchlist', symbols: '', max_stocks: 30, top_n: 5, lookback: 120, skip: 20, rebalance_every: 20 })
  const [res, setRes] = useState(null)
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(false)
  const [prog, setProg] = useState(null)
  useEffect(() => { api('/backtest/strategies').then((r) => setStrats(r.data)) }, [])
  const spec = strats.find((s) => s.id === strategy)
  useEffect(() => { if (spec) setParams({ ...spec.defaults }) }, [strategy, strats.length])
  const run = async () => {
    setBusy(true); setErr(null); setRes(null)
    try {
      if (mode === 'rotation') {
        const j = await post('/backtest/rotation', { ...rot, symbols: rot.symbols.split(/[,\s，]+/).filter(Boolean), start: start || null })
        setRes({ kind: 'single', r: await waitJob(j.job_id, setProg) })
      } else {
        const r = await post('/backtest/run', { symbol, strategy, params, mode, start: start || null, slippage_bps: +slip })
        setRes({ kind: mode === 'scan' ? 'scan' : 'single', r })
      }
    } catch (e) { setErr(e.message) }
    setBusy(false)
  }
  return (
    <div>
      <div className="card">
        <h3>策略回测 <span className="sub">信号 T 日收盘生成 → T+1 开盘成交；含佣金/印花税/过户费/滑点；处理 T+1、涨跌停、停牌、除权除息</span></h3>
        <div className="row" style={{ marginBottom: 10 }}>
          <Seg value={mode} onChange={setMode} options={[['single', '单次回测'], ['scan', '参数扫描 + DSR'], ['walk_forward', '滚动前进验证'], ['rotation', '多股动量轮动']]} />
        </div>
        {mode !== 'rotation' ? (
          <div className="row">
            <label className="f">股票<div className="row"><input className="input" style={{ width: 90 }} value={symbol} onChange={(e) => setSymbol(e.target.value)} /><StockSearch width={180} onPick={(s) => setSymbol(s.symbol)} placeholder="搜索…" /></div></label>
            <label className="f">策略<select className="input" value={strategy} onChange={(e) => setStrategy(e.target.value)}>{strats.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
            {mode === 'single' && spec && Object.keys(spec.defaults).map((k) => (
              <label className="f" key={k}>{k}<input className="input" style={{ width: 70 }} type="number" step="any" value={params[k] ?? ''} onChange={(e) => setParams({ ...params, [k]: +e.target.value })} /></label>))}
            {mode !== 'walk_forward' && <label className="f">开始日期（默认近5年）<input className="input" type="date" value={start} onChange={(e) => setStart(e.target.value)} /></label>}
            {mode === 'single' && <label className="f">滑点(bp)<input className="input" style={{ width: 60 }} type="number" value={slip} onChange={(e) => setSlip(e.target.value)} /></label>}
          </div>
        ) : (
          <div className="row">
            <label className="f">股票池<select className="input" value={rot.pool} onChange={(e) => setRot({ ...rot, pool: e.target.value })}><option value="watchlist">自选股</option><option value="hs300">沪深300(当前成分)</option><option value="custom">自定义</option></select></label>
            {rot.pool === 'custom' && <label className="f">代码（逗号分隔）<input className="input" style={{ width: 260 }} value={rot.symbols} onChange={(e) => setRot({ ...rot, symbols: e.target.value })} /></label>}
            {[['max_stocks', '最多股票数'], ['top_n', '持有前N只'], ['lookback', '动量回看日'], ['skip', '跳过近期日'], ['rebalance_every', '调仓间隔日']].map(([k, l]) =>
              <label className="f" key={k}>{l}<input className="input" style={{ width: 80 }} type="number" value={rot[k]} onChange={(e) => setRot({ ...rot, [k]: +e.target.value })} /></label>)}
            <label className="f">开始日期<input className="input" type="date" value={start} onChange={(e) => setStart(e.target.value)} /></label>
          </div>
        )}
        <div className="faint mt">{mode === 'scan' ? '对网格内所有参数组合回测，并用紧缩夏普比率（DSR）评估“挑出来的最优参数”是否只是运气。' :
          mode === 'walk_forward' ? '把历史切成 5 段，每段只用之前的数据挑参数，在下一段样本外检验，拼接得到真实可期的表现。' :
          mode === 'rotation' ? '横截面动量：每隔 N 日按过去 lookback 日（跳过最近 skip 日）的复权涨幅选前 N 只等权持有。首次需下载每只股票的历史数据，较慢。' : spec?.description}</div>
        <div className="row mt"><button className="btn primary" disabled={busy} onClick={run}>{busy ? <><span className="spin" /> 回测中…</> : '运行回测'}</button>
          {busy && prog && <span className="faint">{prog.message} ({prog.done}/{prog.total})</span>}</div>
      </div>
      {err && <div className="mt"><ErrorBox error={err} /></div>}
      {res && res.kind === 'scan' && <ScanResult r={res.r} />}
      {res && res.kind === 'single' && (res.r.data?.error || res.r.error ? <div className="notice mt">{res.r.data?.error || res.r.error}</div> : <Result r={res.r} theme={theme} />)}
      <Disclaimer />
    </div>
  )
}
