import { useEffect, useMemo, useRef, useState } from 'react'
import { ListChecks, RefreshCw, RotateCcw, Wallet } from 'lucide-react'
import { cls, fmt, gain, money, num, pct, post, tidy, useApi, when, yuan } from '../api'
import { Disclaimer, EChart, Empty, ErrorBox, Loading, Meta, Pct, Seg, Sheet, baseAxis, toast, tooltip, useTitle } from '../components/ui'
import { StockField, Who } from './Portfolio'
import './tools.css'

const STATUS = { pending: '等成交', filled: '已成交', rejected: '没通过，已取消', cancelled: '已撤单', expired: '当天没成交，已自动撤销' }
const status = (o) => o.status_label || STATUS[o.status] || o.status
const SIDE = { buy: '买入', sell: '卖出' }
const code = (a) => (/^\d{6}$/.test(a || '') ? a : '')

// ---------- 下单 ----------
function OrderForm({ form, setForm, d, onDone }) {
  const { symbol, side, type, price, shares } = form
  const quote = useApi(symbol ? '/quote?symbols=' + symbol : null).data?.data?.[symbol]
  const held = d.holdings.find((h) => h.symbol === symbol)
  const [pre, setPre] = useState(null)
  const [busy, setBusy] = useState(false)
  const [last, setLast] = useState(null)
  const set = (patch) => { setForm({ ...form, ...patch }); setLast(null) }
  const body = { symbol, side, shares: +shares, order_type: type, limit_price: type === 'limit' && price ? +price : null }
  const ready = symbol && +shares > 0 && (type === 'market' || +price > 0)
  // 选“自己定价”时先填上现在的价格，再由人改
  useEffect(() => { if (type === 'limit' && price === '' && quote?.price) setForm((f) => ({ ...f, price: quote.price })) }, [type, symbol, quote?.price])
  // 停手 0.4 秒后，让后端按真实规则试算一遍；只算，不下单
  useEffect(() => {
    if (!ready) { setPre(null); return }
    let live = true
    const key = JSON.stringify(body)
    const t = setTimeout(() => post('/paper/preview', body).then((r) => live && setPre({ ...r.data, key })).catch((e) => live && setPre({ key, failed: e.message })), 400)
    return () => { live = false; clearTimeout(t) }
  }, [symbol, side, type, price, shares])
  const submit = async (e) => {
    e.preventDefault(); setBusy(true); setLast(null)
    try {
      const o = await post('/paper/order', body)
      setLast({ bad: o.status === 'rejected', title: `${SIDE[o.side]}${tidy(o.name)} ${num(o.shares)} 股：${status(o)}`, text: o.reason })
      onDone()
    } catch (x) { setLast({ bad: true, title: '没下成', text: x.message }) }
    setBusy(false)
  }
  const px = type === 'limit' ? +price : quote?.price
  const calc = pre && !pre.failed ? pre : null // 试算结果；试算接口不通时退回“价格 × 股数”
  const now = pre?.key === JSON.stringify(body) ? pre : null // 只有和当前填的内容对得上，才拿来拦单子
  const total = calc ? calc.total : px && +shares > 0 ? px * shares : null
  const none = side === 'sell' && symbol && !held
  const stop = now?.ok === false ? now.problem : none ? '你手上没有这只股票，卖不了。' : null
  const warn = stop || now?.problem || (!calc && side === 'buy' && total > d.cash ? `现金不够，还差 ${yuan(Math.ceil(total - d.cash))}。` : null)
  return (
    <form className="card tl-gap" onSubmit={submit}>
      <h3 style={{ margin: 0 }}>下单 <span className="sub">用的是假钱</span></h3>
      <Seg label="买还是卖" value={side} onChange={(v) => set({ side: v, ...(v === 'sell' && held ? { shares: held.sellable } : {}) })} options={[['buy', '买入'], ['sell', '卖出']]} />
      <StockField value={symbol} onPick={(s) => set({ symbol: s.symbol, price: '' })} />
      {quote && <p className="row" style={{ gap: '2px 12px' }}><b className="num" style={{ fontSize: 22 }}>{fmt(quote.price)}</b><Pct value={quote.pct_chg} /><span className="faint num">最高能到 {fmt(quote.limit_up)}，最低 {fmt(quote.limit_down)}</span></p>}
      <div className="tl-two">
        <label className="f">多少股<input className="input" type="number" min="1" step="any" inputMode="numeric" required value={shares} onChange={(e) => set({ shares: e.target.value })} /></label>
        <label className="f">按什么价<select className="input" value={type} onChange={(e) => set({ type: e.target.value, price: '' })}><option value="market">按市价</option><option value="limit">自己定价</option></select></label>
      </div>
      {side === 'sell' && held && <p className="faint">手上有 {num(held.shares)} 股，现在能卖 {num(held.sellable)} 股。{held.sellable < held.shares && '当天买的要等下个交易日。'}</p>}
      {type === 'limit' && <label className="f">{side === 'buy' ? '最高愿意出多少钱一股' : '最低多少钱一股才卖'}<input className="input" type="number" min="0.01" step="0.01" inputMode="decimal" required value={price} onChange={(e) => set({ price: e.target.value })} /></label>}
      {total != null && <div className="tl-calc">
        <div><span>{side === 'buy' ? '大约要花' : '大约到手'}</span><b>{yuan(total, 2)}</b></div>
        {calc && <><div><span>其中手续费和税</span><span>{yuan(calc.fees.total, 2)}</span></div>
          {calc.ok && <><div><span>剩下的现金</span><span>{yuan(calc.cash_after, 2)}</span></div><div><span>什么时候成交</span><span style={{ textAlign: 'right' }}>{calc.when}</span></div></>}
          {calc.ok && calc.estimated && <p className="faint">现在不是交易时间，先按最近的价格估算，开盘后会不一样。</p>}</>}
        {!calc && <p className="faint">还没算手续费和税，以成交时为准。</p>}
      </div>}
      {warn && <div className="notice" role="status">{warn}</div>}
      <button className="btn primary tl-wide" disabled={busy || !ready || !!stop}>{busy ? <><span className="spin" />提交中…</> : `模拟${SIDE[side]}`}</button>
      {last && <div className={'notice ' + (last.bad ? 'err' : 'info')} role="status"><b>{last.title}</b>{last.text && <div>{last.text}</div>}</div>}
      <details className="tl-more"><summary>成交规则</summary>
        <ul className="muted" style={{ margin: 0, paddingLeft: '1.2em', lineHeight: 1.7 }}>{d.rules.split('\n').map((r) => r.replace(/^- /, '').replace(/[；;]$/, '')).filter(Boolean).map((r, i) => <li key={i}>{r}</li>)}</ul></details>
    </form>
  )
}

// ---------- 重置 ----------
function Reset({ now, onClose, onDone }) {
  const [cash, setCash] = useState(now)
  const [busy, setBusy] = useState(false)
  const go = async () => {
    setBusy(true)
    try { await post('/paper/reset', { initial_cash: +cash }); toast(`重新开始了，本金 ${yuan(+cash)}`); onDone(); onClose() } catch (e) { toast(e.message, 'err'); setBusy(false) }
  }
  return (
    <Sheet title="重新开始模拟" onClose={onClose}>
      <div className="tl-gap">
        <p>现在的持仓、委托、成交记录和资产曲线<b>会全部清空，找不回来</b>。</p>
        <label className="f">重新开始的本金（元）<input className="input" type="number" min="1" step="any" inputMode="decimal" value={cash} onChange={(e) => setCash(e.target.value)} /></label>
        <div className="row" style={{ gap: 8 }}>{[[10000, '1 万'], [50000, '5 万'], [100000, '10 万'], [1000000, '100 万']].map(([v, l]) => <button key={v} className={'btn sm' + (+cash === v ? ' on' : '')} onClick={() => setCash(v)}>{l}</button>)}</div>
        <p className="faint">填一个和你真实打算投入差不多的数，练起来更像真的。</p>
        <div className="row" style={{ justifyContent: 'flex-end' }}><button className="btn quiet" onClick={onClose}>不清空</button><button className="btn danger" disabled={busy || !(+cash > 0)} onClick={go}>{busy ? '清空中…' : '清空，重新开始'}</button></div>
      </div>
    </Sheet>
  )
}

const Side = ({ side }) => <span className={'tag ' + (side === 'buy' ? 't-up' : 't-down')}>{SIDE[side]}</span>

export default function Paper({ arg, theme }) {
  useTitle('模拟交易')
  const s = useApi('/paper')
  const [form, setForm] = useState({ symbol: code(arg), side: 'buy', type: 'market', price: '', shares: 100 })
  const [tab, setTab] = useState('orders')
  const [asking, setAsking] = useState(false)
  const box = useRef(null)
  useEffect(() => { if (code(arg)) setForm((f) => ({ ...f, symbol: arg })) }, [arg])
  const d = s.data
  const curve = useMemo(() => {
    if (!(d?.curve.length > 1)) return null
    const all = [d.account.initial_cash, ...d.curve.map((c) => c.equity)], lo = Math.min(...all), hi = Math.max(...all), pad = Math.max((hi - lo) * 0.12, hi * 0.01)
    return (p) => ({
    grid: { left: 58, right: 12, top: 14, bottom: 26 }, tooltip: tooltip(p, { valueFormatter: (v) => yuan(v, 2) }),
    xAxis: { type: 'category', boundaryGap: false, data: d.curve.map((c) => c.date), ...baseAxis(p), axisLabel: { color: p.text3, fontSize: 12, hideOverlap: true, alignMinLabel: 'left', alignMaxLabel: 'right', formatter: (v) => v.slice(5) } },
    yAxis: { type: 'value', min: lo - pad, max: hi + pad, splitNumber: 4, ...baseAxis(p), axisLabel: { color: p.text3, fontSize: 12, showMinLabel: false, showMaxLabel: false, formatter: (v) => (hi >= 1e4 ? +(v / 1e4).toFixed(hi - lo < 2e4 ? 2 : 1) + '万' : Math.round(v)) } },
    series: [{ name: '总资产', type: 'line', data: d.curve.map((c) => c.equity), showSymbol: false, lineStyle: { width: 2.2, color: p.s[0] }, itemStyle: { color: p.s[0] },
      markLine: { symbol: 'none', silent: true, data: [{ yAxis: d.account.initial_cash }], lineStyle: { color: p.text3, type: 'dashed' }, label: { formatter: '本金', position: 'insideStartTop', color: p.text3 } } }],
    })
  }, [d])
  if (s.loading && !d) return <Loading />
  if (s.error) return <ErrorBox error={s.error} onRetry={s.reload} />
  const profit = d.equity - d.account.initial_cash
  const waiting = d.orders.filter((o) => o.status === 'pending').length
  const missing = d.holdings.filter((h) => h.price_missing).length
  const sell = (h) => { setForm({ ...form, symbol: h.symbol, side: 'sell', type: 'market', shares: h.sellable }); box.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }) }
  const cancel = (o) => post('/paper/cancel/' + o.id).then(() => { toast('已撤单'); s.reload() }).catch((e) => { toast(e.message, 'err'); s.reload() })
  return (
    <div className="tl-page">
      <header className="tl-head"><div><h1>模拟交易</h1><p>用假钱、按真实价格练手。不连接证券账户，不会真的买卖。</p></div>
        <div className="row"><button className="btn quiet" onClick={s.reload} disabled={s.loading}><RefreshCw size={16} aria-hidden />刷新</button><button className="btn" onClick={() => setAsking(true)}><RotateCcw size={16} aria-hidden />重新开始</button></div></header>
      {asking && <Reset now={d.account.initial_cash} onClose={() => setAsking(false)} onDone={s.reload} />}

      <dl className="tl-nums" style={{ marginBottom: 20 }}>
        <div className="lead"><dt>总资产</dt><dd>{yuan(d.equity)}</dd></div>
        <div><dt>{profit < 0 ? '一共亏了' : '一共赚了'}</dt><dd className={cls(profit)}>{gain(profit, 0)}</dd></div>
        <div><dt>收益率</dt><dd className={cls(d.total_return)}>{pct(d.total_return)}</dd></div>
        <div><dt>能用的现金</dt><dd>{yuan(d.cash)}</dd></div>
        <div><dt>股票市值</dt><dd>{yuan(d.market_value)}</dd></div>
      </dl>
      {missing > 0 && <div className="notice" style={{ marginBottom: 16 }}>有 {missing} 只股票没取到报价，先按成本价算在总资产里。</div>}

      <div className="tl-side right">
        <div ref={box} className="tl-stick tl-order"><OrderForm form={form} setForm={setForm} d={d} onDone={s.reload} /></div>
        <div className="tl-gap" style={{ minWidth: 0 }}>
          <div className="card"><h3>手上的股票</h3>
            {d.holdings.length === 0 ? <Empty icon={Wallet} title="还没买过">选一只股票，填上股数，就可以模拟买入。</Empty> : <>
              <div className="scroll"><table className="t tl-pin"><thead><tr><th>股票</th><th className="r">盈亏</th><th className="r">收益率</th><th className="r">现价</th><th className="r">当天涨跌</th><th className="r">成本</th><th className="r">股数</th><th className="r">现在能卖</th><th className="r">市值</th><th><span className="sr">操作</span></th></tr></thead>
                <tbody>{d.holdings.map((h) => { const ok = !h.price_missing; return (
                  <tr key={h.symbol}><td><Who symbol={h.symbol} name={h.name} /></td><td className={'r ' + (ok ? cls(h.unrealized_pnl) : '')}><b>{ok ? gain(h.unrealized_pnl) : '—'}</b></td><td className={'r ' + (ok ? cls(h.unrealized_pct) : '')}>{ok ? pct(h.unrealized_pct) : '—'}</td>
                    <td className="r">{fmt(h.price)}</td><td className="r"><Pct value={h.pct_chg} /></td><td className="r">{fmt(h.cost_price, 3)}</td><td className="r">{num(h.shares)}</td><td className="r">{num(h.sellable)}</td><td className="r">{ok ? money(h.market_value) : '—'}</td>
                    <td className="r"><button className="btn sm" disabled={!h.sellable} title={h.sellable ? undefined : '当天买的，下个交易日才能卖'} onClick={() => sell(h)}>卖出</button></td></tr>) })}</tbody></table></div>
              <p className="faint mt-s">成本里已经算上买入的手续费。</p>
              <div className="mt-s"><Meta meta={d.quote_meta} /></div></>}
          </div>

          <div className="card">
            <nav className="tabs" aria-label="委托和成交">{[['orders', `委托${waiting ? `（${waiting} 笔等成交）` : ''}`], ['trades', '成交']].map(([k, l]) => <button key={k} aria-current={tab === k ? 'true' : undefined} className={tab === k ? 'on' : ''} onClick={() => setTab(k)}>{l}</button>)}</nav>
            {tab === 'orders' ? (d.orders.length === 0 ? <Empty icon={ListChecks} title="还没有下过单">下单以后，成没成交、为什么没成交，都会写在这里。</Empty>
              : <div className="scroll" style={{ maxHeight: 420 }}><table className="t tl-pin"><thead><tr><th>股票</th><th>方向</th><th className="r">股数</th><th>价格</th><th>状态</th><th>说明</th><th>下单时间</th><th className="r">编号</th></tr></thead>
                <tbody>{d.orders.map((o) => <tr key={o.id}><td><Who symbol={o.symbol} name={o.name} /></td><td><Side side={o.side} /></td><td className="r">{num(o.shares)}</td><td>{o.order_type === 'limit' ? `限价 ${fmt(o.limit_price)}` : '市价'}</td>
                  <td>{o.status === 'pending' ? <span className="row nowrap" style={{ gap: 10 }}><b>{status(o)}</b><button className="btn sm" onClick={() => cancel(o)}>撤单</button></span> : <span className={o.status === 'filled' ? '' : 'muted'}>{status(o)}</span>}</td>
                  <td className="wrap muted">{o.reason}</td><td className="muted">{when(String(o.created_at))}</td><td className="r faint">{o.id}</td></tr>)}</tbody></table></div>)
              : d.trades.length === 0 ? <Empty icon={ListChecks} title="还没有成交">委托成交以后，成交价和手续费会记在这里。</Empty>
                : <div className="scroll" style={{ maxHeight: 420 }}><table className="t tl-pin"><thead><tr><th>股票</th><th>方向</th><th className="r">成交价</th><th className="r">股数</th><th className="r">手续费和税</th><th className="r">这笔赚亏</th><th>成交时间</th></tr></thead>
                  <tbody>{d.trades.map((t) => <tr key={t.id}><td><Who symbol={t.symbol} name={t.name} /></td><td><Side side={t.side} /></td><td className="r">{fmt(t.price)}</td><td className="r">{num(t.shares)}</td><td className="r">{fmt(t.commission + t.stamp_tax + t.transfer_fee)}</td>
                    <td className={'r ' + (t.side === 'sell' ? cls(t.realized_pnl) : '')}>{t.side === 'sell' ? gain(t.realized_pnl) : '—'}</td><td className="muted">{when(String(t.traded_at))}</td></tr>)}</tbody></table></div>}
          </div>

          <div className="card"><h3>总资产变化 <span className="sub">{String(d.account.created_at).slice(0, 10)} 开始，本金 {yuan(d.account.initial_cash)}</span></h3>
            {curve ? <EChart option={curve} height={230} theme={theme} label={`总资产从 ${yuan(d.account.initial_cash)} 变成 ${yuan(d.equity)}`} /> : <p className="muted">每个交易日收盘后记一次，过几天就能看到曲线。</p>}
            <dl className="tl-nums mt">
              <div><dt>已经卖掉的赚亏</dt><dd className={cls(d.realized_pnl)}>{gain(d.realized_pnl, 0)}</dd></div>
              <div><dt>一共付的手续费和税</dt><dd>{yuan(d.total_fees, 2)}</dd></div>
              <div><dt>卖出时赚钱的比例</dt><dd>{d.win_rate != null ? pct(d.win_rate, 0, false) : '—'}</dd></div>
              <div><dt>从最高点最多跌掉</dt><dd>{pct(d.max_drawdown, 1, false)}</dd></div></dl>
            {d.closed_trades > 0 && d.closed_trades < 20 && <p className="faint mt">只卖过 {d.closed_trades} 次，赚钱的比例还说明不了什么。</p>}
          </div>
        </div>
      </div>
      <Disclaimer />
    </div>
  )
}
