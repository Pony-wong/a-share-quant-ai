import { useEffect, useMemo, useState } from 'react'
import { Minus, Plus, WalletMinimal } from 'lucide-react'
import { cls, fmt, gain, post, tidy, to, useApi, when, yuan } from '../../api'
import { Disclaimer, Empty, ErrorBox, Pct, Sheet, Skeleton, StockSearch, Term, toast, useTitle } from '../../components/ui'
import { feeCents } from './Words'
import './simple.css'

const MONEY = [[1000, '1 千元'], [5000, '5 千元'], [10000, '1 万元'], [100000, '10 万元']]
const DEFAULT_CASH = 1000000
const STARTED = 'asq-paper-started'
const STATUS = { rejected: '没有成交', cancelled: '已撤单', expired: '当天没成交，已自动撤销' }
const big = (v) => yuan(v, Math.abs(v) >= 1000 ? 0 : 2).replace(' ', '\u00a0')              // 大数不带分，好读
const minLot = (code) => (/^68[89]/.test(code) ? 200 : 100)          // 科创板一次至少 200 股
/** 这些钱连手续费最多能买几股（整手）。费率和后端一致，见 Words.jsx。 */
function mostShares(price, cash) {
  const p = Math.round(price * 100), have = Math.round(cash * 100)
  let n = Math.floor(have / p / 100) * 100
  while (n > 0 && p * n + feeCents(p * n, 'buy') > have) n -= 100
  return n
}
const started = () => { try { return localStorage.getItem(STARTED) === '1' } catch { return false } }
const markStarted = () => { try { localStorage.setItem(STARTED, '1') } catch { /* 无痕窗口 */ } }

/** 选本金：开始和“重新来过”共用。 */
function Amount({ onPick, busy, narrow }) {
  const [own, setOwn] = useState('')
  return (
    <>
      <div className={'pt-start' + (narrow ? ' two' : '')}>
        {MONEY.map(([v, t]) => <button key={v} type="button" disabled={busy} onClick={() => onPick(v)}><b>{t}</b><span className="muted">买得起 {Math.floor((v - 5) / 10) / 10 >= 100 ? Math.floor((v - 5) / 100) : Math.floor((v - 5) / 10) / 10} 元以内的股票</span></button>)}
      </div>
      <form className="row mt" onSubmit={(e) => { e.preventDefault(); onPick(Number(own)) }}>
        <label htmlFor="own-money">或者自己填</label><input id="own-money" className="input num" style={{ width: 150, textAlign: 'right' }} type="number" min="100" max="100000000" inputMode="numeric" value={own} onChange={(e) => setOwn(e.target.value)} /><span>元</span>
        <button className="btn primary" disabled={busy || !(Number(own) >= 100)}>用这个数开始</button>
      </form>
    </>
  )
}

function usePreview(order) {
  const [st, set] = useState({ data: null, error: null, busy: false })
  const key = order.symbol ? JSON.stringify(order) : null
  useEffect(() => {
    if (!key) { set({ data: null, error: null, busy: false }); return }
    let live = true
    set((x) => ({ ...x, error: null, busy: true }))
    const t = setTimeout(() => post('/paper/preview', { ...order, order_type: 'market' })
      .then((r) => live && set({ data: r.data, error: null, busy: false })).catch((e) => live && set({ data: null, error: e.message, busy: false })), 160)
    return () => { live = false; clearTimeout(t) }
  }, [key])
  return st
}

function Ticket({ pick, setPick, side, setSide, holdings, cash, onDone }) {
  const code = pick?.symbol
  const lot = code ? minLot(code) : 100
  const held = holdings.find((h) => h.symbol === code)
  const sellable = held?.sellable || 0
  const [shares, setShares] = useState(lot)
  const [busy, setBusy] = useState(false)
  useEffect(() => { setShares(side === 'sell' ? Math.min(lot, sellable) || lot : lot) }, [code, side])
  const p = usePreview({ symbol: code, side, shares })
  const v = p.data
  const buy = side === 'buy'
  const top = buy ? Infinity : sellable
  // 卖出时剩下的零头（不足一手）只能一次卖光，所以加号最后一步直接到“全部”
  const plus = () => setShares((n) => (!buy && n + 100 > top ? top : n + 100))
  const minus = () => setShares((n) => { const q = n % 100 ? Math.floor(n / 100) * 100 : n - 100; return Math.max(Math.min(lot, top), q) })
  const most = buy && v?.price ? mostShares(v.price, cash) : 0
  const submit = async () => {
    setBusy(true)
    try {
      const o = await post('/paper/order', { symbol: code, side, shares, order_type: 'market' })
      const word = buy ? '买' : '卖'
      if (o.status === 'filled') toast(`${word}好了：${tidy(o.name)} ${shares} 股`)
      else if (o.status === 'pending') toast(`记下了，${v?.when || '等开盘后成交'}`)
      else toast(`没${word}成：${o.reason}`, 'err')
      onDone(); setShares(lot)
    } catch (e) { toast(e.message, 'err') }
    setBusy(false)
  }
  if (!code) return (
    <section className="pt-ticket" aria-label="下单">
      <div><h2 style={{ fontSize: 24 }}>买哪只？</h2><p className="muted mt-s">没想法就先挑一只你听说过的公司。</p></div>
      <StockSearch wide onPick={(s) => setPick(s)} />
      <p className="muted">或者去 <a href={to('screener')}>找股票</a> 里挑，每只后面都能直接过来练。</p>
    </section>
  )
  return (
    <section className="pt-ticket" aria-label="下单">
      <div className="pt-who">
        <div><b><a href={to('stock', code)} style={{ color: 'inherit' }}>{tidy(v?.name || pick.name) || code}</a></b> <span className="faint num">{code}</span><div className="num">{v?.price ? <>大约 {fmt(v.price)} 元一股</> : <span className="faint">正在取价格…</span>}</div></div>
        <button className="btn sm" onClick={() => setPick(null)}>换一只</button>
      </div>
      <div className="pt-side" role="group" aria-label="买还是卖">
        <button type="button" aria-pressed={buy} onClick={() => setSide('buy')}>买</button>
        <button type="button" aria-pressed={!buy} disabled={!held} title={held ? '' : '你还没有这只'} onClick={() => setSide('sell')}>卖</button>
      </div>
      <div>
        <div className="pt-step">
          <button type="button" className="btn" aria-label="少一点" disabled={shares <= Math.min(lot, top)} onClick={minus}><Minus size={22} /></button>
          <output aria-live="polite" className="num">{shares} 股<small>{shares % 100 === 0 ? `${shares / 100} 手` : '含零头'}</small></output>
          <button type="button" className="btn" aria-label="多一点" disabled={shares >= top} onClick={plus}><Plus size={22} /></button>
        </div>
        <div className="row mt-s" style={{ justifyContent: 'center' }}>
          {buy && most >= lot && most !== shares && <button type="button" className="btn sm" onClick={() => setShares(most)}>最多能买 {most} 股</button>}
          {!buy && sellable > 0 && sellable !== shares && <button type="button" className="btn sm" onClick={() => setShares(sellable)}>全部卖掉（{sellable} 股）</button>}
          {lot === 200 && buy && <span className="faint">科创板一次至少买 200 股</span>}
        </div>
      </div>
      <div style={{ minHeight: 148 }} aria-busy={p.busy}>
        {p.error && <ErrorBox error={p.error} />}
        {v && <dl className="pt-sum num" style={{ opacity: p.busy ? 0.55 : 1 }}>
          <div className="all"><dt>{buy ? '一共要花' : '卖掉到手'}</dt><dd>{yuan(v.total, 2)}</dd></div>
          <div><dt>其中<Term word="佣金">手续费</Term></dt><dd>{yuan(v.fees?.total, 2)}</dd></div>
          {buy && v.cash_after < 0 ? <div><dt>你的假钱还差</dt><dd className="warn">{yuan(-v.cash_after, 2)}</dd></div>
            : <div><dt>{buy ? '买完还剩' : '卖完手里有'}</dt><dd>{yuan(v.cash_after, 2)}</dd></div>}
          <div><dt>什么时候成交</dt><dd>{v.when}</dd></div>
        </dl>}
        {v?.estimated && <p className="faint mt-s">现在不是交易时间，先按最近的价格估算，真正成交时会有点出入。</p>}
      </div>
      {v?.problem && <p className="notice" role="status">{v.problem}</p>}
      <button className="btn primary" style={{ minHeight: 54, fontSize: 17 }} disabled={busy || p.busy || !v?.ok} onClick={submit}>{busy ? '正在下单…' : buy ? `用假钱买 ${shares} 股` : `卖掉 ${shares} 股`}</button>
    </section>
  )
}

function Holdings({ rows, onSell }) {
  if (!rows.length) return <div className="card"><Empty icon={WalletMinimal} title="手里还没有股票">先买一只试试，就能看到它每天让你赚了还是亏了。</Empty></div>
  return (
    <div className="sp-panel"><ul className="sp-list">{rows.map((h) => (
      <li key={h.symbol} className="pt-hold">
        <div><a className="sp-cover" href={to('stock', h.symbol)}>{tidy(h.name)}</a><div className="faint num"><span className="sp-nb">{h.shares} 股，</span><span className="sp-nb">每股成本 {fmt(h.cost_price)} 元，</span><span className="sp-nb">现价 {h.price ? fmt(h.price) + ' 元' : '暂时取不到'}</span></div></div>
        <div className="sp-r"><div className={'num ' + cls(h.unrealized_pnl)} style={{ fontSize: 19, fontWeight: 600 }}>{gain(h.unrealized_pnl)}</div><Pct value={h.unrealized_pct * 100} size={13} /></div>
        <div className="act sp-up">{h.sellable > 0 ? <button className="btn sm" onClick={() => onSell(h)}>卖</button> : <span className="faint"><span className="sp-nb">今天买的，</span><span className="sp-nb"><Term word="T+1">下个交易日</Term>才能卖</span></span>}</div>
      </li>))}</ul></div>
  )
}

function Orders({ orders, reload }) {
  const wait = orders.filter((o) => o.status === 'pending')
  const cancel = async (o) => { try { await post(`/paper/cancel/${o.id}`); toast('撤掉了'); reload() } catch (e) { toast(e.message, 'err') } }
  if (!wait.length) return null
  return (
    <><div className="sec"><h2>等着成交</h2><span className="sub">{wait.length} 笔</span></div>
      <div className="sp-panel"><ul className="sp-list">{wait.map((o) => (
        <li key={o.id} className="pt-hold"><div><b style={{ fontSize: 18 }}>{o.side === 'buy' ? '买' : '卖'}{tidy(o.name)} {o.shares} 股</b><div className="faint">{o.reason || (o.active_date ? `${o.active_date} 交易时间里按当时的价格成交` : '')}</div></div>
          <span /><div className="act"><button className="btn sm" onClick={() => cancel(o)}>不要了，撤掉</button></div></li>))}</ul></div></>
  )
}

function History({ trades, orders }) {
  const [all, setAll] = useState(false)
  const list = useMemo(() => [
    ...trades.map((t) => ({ k: 't' + t.id, at: t.traded_at, buy: t.side === 'buy', t })),
    ...orders.filter((o) => ['rejected', 'expired', 'cancelled'].includes(o.status)).map((o) => ({ k: 'o' + o.id, at: o.updated_at || o.created_at, buy: o.side === 'buy', o })),
  ].sort((a, b) => String(b.at).localeCompare(String(a.at))), [trades, orders])
  if (!list.length) return null
  return (
    <><div className="sec"><h2>做过的买卖</h2></div>
      <div className="sp-panel"><ul className="sp-list">{(all ? list : list.slice(0, 8)).map(({ k, at, buy, t, o }) => (
        <li key={k} className="pt-log">
          <span className="faint num">{when(at)}</span>
          {t ? <div>{buy ? '买' : '卖'}<b>{tidy(t.name)}</b> <span className="num"><span className="sp-nb">{t.shares} 股，</span><span className="sp-nb">{fmt(t.price)} 元</span></span><div className="faint num">手续费 {yuan(t.commission + t.stamp_tax + t.transfer_fee, 2)}</div></div>
            : <div className="muted">{buy ? '买' : '卖'}<b>{tidy(o.name)}</b> <span className="num">{o.shares} 股</span><div className="faint">{o.status_label || STATUS[o.status]}{o.status === 'rejected' && o.reason ? `：${o.reason}` : ''}</div></div>}
          <span className={'num sp-r ' + (t && !buy ? cls(t.realized_pnl) : '')}>{t ? (buy ? `−${yuan(t.amount + t.commission + t.stamp_tax + t.transfer_fee, 2)}` : <><b>{gain(t.realized_pnl)}</b></>) : ''}</span>
        </li>))}</ul></div>
      {list.length > 8 && <div className="row mt" style={{ justifyContent: 'center' }}><button className="btn" onClick={() => setAll(!all)}>{all ? '收起来' : `看全部 ${list.length} 条`}</button></div>}</>
  )
}

export default function Practice({ code }) {
  useTitle('用假钱练手')
  const a = useApi('/paper', [], { live: true })
  const [pick, setPick] = useState(code ? { symbol: code, name: '' } : null)
  const [side, setSide] = useState('buy')
  const [reset, setReset] = useState(false)
  const [busy, setBusy] = useState(false)
  const [go, setGo] = useState(started())
  useEffect(() => {
    const t = setInterval(() => { if (!document.hidden) a.reload() }, 60000)
    return () => clearInterval(t)
  }, [])
  const d = a.data
  const begin = async (v) => {
    setBusy(true)
    try { await post('/paper/reset', { initial_cash: v }); markStarted(); setGo(true); setReset(false); setSide('buy'); if (reset) setPick(null); a.reload(); toast(`你有 ${yuan(v)}假钱了`) } catch (e) { toast(e.message, 'err') }
    setBusy(false)
  }
  if (!d) return <><header className="sp-head"><h1>用假钱练手</h1></header><ErrorBox error={a.error} onRetry={a.reload} />{a.loading && <Skeleton rows={3} height={120} />}</>
  // 还没选过本金、也没做过任何买卖：先选一个数。撤掉的单子不算
  const fresh = !go && d.account.initial_cash === DEFAULT_CASH && !d.trades.length && !d.holdings.length && !d.orders.some((o) => o.status === 'pending')
  if (fresh) return (
    <><header className="sp-head"><h1>先用假钱练手</h1><p>价格是真的，钱是假的，亏了也不心疼。挑一个和你真实情况差不多的数，练出来的感觉才准。</p></header>
      <Amount onPick={begin} busy={busy} /><Disclaimer /></>
  )
  const pnl = d.equity - d.account.initial_cash
  const flat = Math.abs(pnl) < 0.005
  return (
    <>
      <section className={'field ' + (flat ? '' : pnl > 0 ? 'up' : 'down')} style={{ margin: '12px 0 20px', paddingBlock: 'clamp(22px, 3vw, 34px)' }}>
        <h1 style={{ fontSize: 'clamp(28px, 4.4vw, 46px)' }}>{flat ? '还没赚也没亏' : <><span className="sp-nb">假钱{pnl > 0 ? '赚' : '亏'}了</span> <span className="sp-nb num">{big(Math.abs(pnl))}</span></>}</h1>
        <p className="lead mt-s num">{d.holdings.length || d.trades.length ? `从 ${yuan(d.account.initial_cash)}开始，现在手里有 ${big(d.cash)}，股票值 ${big(d.market_value)}。${d.total_fees > 0 ? `其中手续费花掉了 ${big(d.total_fees)}。` : ''}` : `你有 ${yuan(d.cash)}假钱，还没动过。在下面挑一只买买看。`}</p>
        <div className="row mt"><button className="btn ghost" onClick={() => setReset(true)}>重新来过</button></div>
      </section>
      <div className="pt-grid">
        <Ticket key={pick?.symbol || 'none'} {...{ pick, setPick, side, setSide }} holdings={d.holdings} cash={d.cash} onDone={a.reload} />
        <div><Holdings rows={d.holdings} onSell={(h) => { setPick({ symbol: h.symbol, name: h.name }); setSide('sell'); window.scrollTo({ top: 0, behavior: 'smooth' }) }} /></div>
      </div>
      <Orders orders={d.orders} reload={a.reload} />
      <History trades={d.trades} orders={d.orders} />
      <details className="mt-l"><summary className="muted" style={{ cursor: 'pointer', minHeight: 44 }}>练手和真买有什么不一样</summary>
        <ul className="muted" style={{ lineHeight: 1.9, maxWidth: '46em' }}>
          <li>用的是真实报价，交易时间里下单按当时的价格成交；其他时间下的单，等下一次开盘后再成交，当天没成交就自动撤销。</li>
          <li>涨停的买不进、跌停的卖不出、停牌的不能动，今天买的下个交易日才能卖，这些都和真的一样。</li>
          <li>手续费按常见标准收：佣金万分之 2.5、一笔最少 5 元，卖出另有印花税。你自己券商的费率可能不同。</li>
          <li>分红和送股不会自动算进来，所以除权那天账面可能突然少一块，真实账户里会补给你。</li>
          <li>真下单时，单子大了会把价格推高，练手里感觉不到。</li>
        </ul></details>
      {reset && <Sheet title="重新来过？" onClose={() => setReset(false)}><p style={{ marginBottom: 16 }}>现在的持仓和全部买卖记录会清空，找不回来。选一个新的数就开始：</p><Amount narrow onPick={begin} busy={busy} /><div className="row mt"><button className="btn quiet" onClick={() => setReset(false)}>算了，接着练</button></div></Sheet>}
      <Disclaimer />
    </>
  )
}
