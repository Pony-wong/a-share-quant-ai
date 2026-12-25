import { useEffect, useRef, useState } from 'react'
import { ListPlus, NotebookPen, Star, Trash2, X } from 'lucide-react'
import { cls, del, fmt, gain, post, tidy, to, useApi, yuan } from '../../api'
import { Disclaimer, Empty, ErrorBox, Meta, Pct, Sheet, Skeleton, Spark, StockSearch, Term, toast, useTitle } from '../../components/ui'
import './simple.css'

const today = () => new Date().toLocaleDateString('sv-SE')     // 本地日期，形如 2026-12-25
/** 面板打开时浏览器会把光标放到第一个按钮（关闭）上，这里再移到要填的地方。 */
function useFocusIn(deps) {
  const ref = useRef(null)
  useEffect(() => { const t = setTimeout(() => (ref.current?.querySelector('[data-first]') || ref.current?.querySelector('input, textarea'))?.focus(), 30); return () => clearTimeout(t) }, deps)
  return ref
}
const tagClass = (t) => ({ 涨停: 't-up', 跌停: 't-down' }[t] || 't-warn')
const day = (iso) => (iso ? `${+iso.slice(5, 7)} 月 ${+iso.slice(8, 10)} 日` : '')
const big = (v) => yuan(v, Math.abs(v) >= 1000 ? 0 : 2).replace(' ', '\u00a0')          // 大数不带分，好读
const minLot = (code) => (/^68[89]/.test(code) ? 200 : 100)

function Total({ t }) {
  const tone = t.pnl > 0 ? 'up' : t.pnl < 0 ? 'down' : ''
  const sign = (v) => (v > 0 ? '赚' : v < 0 ? '亏' : '没变')
  return (
    <section className={'field ' + tone} style={{ marginBottom: 12 }}>
      <h1>{t.pnl ? <><span className="sp-nb">你买的一共{sign(t.pnl)}了</span> <span className="sp-nb num">{big(Math.abs(t.pnl))}</span></> : '你买的现在不赚不亏'}</h1>
      <p className="lead mt-s">买的时候花了 {big(t.cost)}，现在值 {big(t.market_value)}。{t.today_pnl !== null && t.today_pnl !== undefined && (t.today_pnl ? `最近一个交易日${t.today_pnl > 0 ? '多' : '少'}了 ${big(Math.abs(t.today_pnl))}。` : '最近一个交易日没变化。')}</p>
    </section>
  )
}

function Watch({ rows, reload }) {
  const [gone, setGone] = useState({})
  const [busy, setBusy] = useState(null)
  const drop = async (r) => {
    setBusy(r.symbol)
    try { await del('/watchlist/' + r.symbol); setGone((g) => ({ ...g, [r.symbol]: r })) } catch (e) { toast(e.message, 'err') }
    setBusy(null)
  }
  const undo = async (r) => {
    setBusy(r.symbol)
    try { await post('/watchlist', { symbol: r.symbol }); setGone((g) => { const n = { ...g }; delete n[r.symbol]; return n }) } catch (e) { toast(e.message, 'err') }
    setBusy(null)
  }
  // 刚取消的留在原来的位置，方便反悔；下次打开这一页才真正消失
  const list = [...rows, ...Object.values(gone).filter((g) => !rows.some((r) => r.symbol === g.symbol))]
  if (!list.length) return <div className="card"><Empty icon={Star} title="还没有关注的股票">在上面输入名字就能加。以后打开这里，就能看到它们涨了还是跌了。</Empty></div>
  return (
    <div className="sp-panel"><ul className="sp-list">
      {list.map((r) => gone[r.symbol] ? (
        <li key={r.symbol} className="sp-undo"><span>不再关注{tidy(r.name)}了</span><button className="btn sm" disabled={busy === r.symbol} onClick={() => undo(r)}>撤销</button></li>
      ) : (
        <li key={r.symbol} className="my-row">
          <div><a className="sp-cover" href={to('stock', r.symbol)}>{tidy(r.name)}</a><div className="row" style={{ gap: 8 }}><span className="faint num">{r.symbol}</span>{r.tag && <span className={'tag ' + tagClass(r.tag)}>{r.tag}</span>}</div></div>
          <p className="head muted">{r.headline || <span className="faint">打开看看，会自动整理出一句话介绍</span>}</p>
          <div className="line"><Spark values={r.spark} width={130} height={40} /></div>
          <div className="px num"><b>{r.price ? fmt(r.price) + ' 元' : '—'}</b><Pct value={r.pct_chg} /></div>
          <button className="btn icon quiet sp-up" aria-label={'不再关注' + tidy(r.name)} title="不再关注" disabled={busy === r.symbol} onClick={() => drop(r)}><X size={19} /></button>
        </li>
      ))}
    </ul></div>
  )
}

/** 一次加好几只：把名字或代码随便粘进来。 */
function Batch({ onDone, onClose }) {
  const [text, setText] = useState('')
  const [res, setRes] = useState(null)
  const [busy, setBusy] = useState(false)
  const form = useFocusIn([])
  const run = async (e) => {
    e.preventDefault(); setBusy(true)
    try { const r = await post('/watchlist/batch', { text }); setRes(r); onDone(); if (!r.unresolved.length) { toast(r.added.length ? `加了 ${r.added.length} 只` : '这些已经都关注过了'); onClose() } }
    catch (err) { toast(err.message, 'err') }
    setBusy(false)
  }
  return (
    <Sheet title="一次加好几只" onClose={onClose}>
      <form ref={form} onSubmit={run} className="stack">
        <label htmlFor="batch">把股票名字或代码粘进来，用空格、逗号或换行隔开都行。</label>
        <textarea id="batch" className="input" rows={5} value={text} placeholder={'贵州茅台 平安银行\n601899'} onChange={(e) => setText(e.target.value)} />
        {res && <div className="notice">
          {res.added.length > 0 && <p>加好了：{res.added.map((a) => tidy(a.name)).join('、')}</p>}
          <p><b>这几个没认出来：</b></p>
          {res.unresolved.map((u, i) => <p key={i}>{u.token || String(u)}{u.reason ? `：${u.reason}` : ''}</p>)}
        </div>}
        <button className="btn primary" disabled={busy || !text.trim()}>{busy ? '正在认…' : '加到关注'}</button>
      </form>
    </Sheet>
  )
}

function Positions({ rows, reload, onAdd }) {
  const [gone, setGone] = useState([])
  const [busy, setBusy] = useState(null)
  const drop = async (p) => {
    setBusy(p.id)
    try { await del('/positions/' + p.id); setGone((g) => [...g, p]); reload() } catch (e) { toast(e.message, 'err') }
    setBusy(null)
  }
  const undo = async (p) => {
    setBusy(p.id)
    try { await post('/positions', { symbol: p.symbol, shares: p.shares, cost: p.cost, buy_date: p.buy_date, note: p.note || '' }); setGone((g) => g.filter((x) => x !== p)); reload() } catch (e) { toast(e.message, 'err') }
    setBusy(null)
  }
  if (!rows.length && !gone.length) return (
    <div className="card"><Empty icon={NotebookPen} title="买过股票吗？记在这里">
      <p>会告诉你现在赚了还是亏了，以及卖掉、扣完手续费能拿回多少。</p><button className="btn primary mt" onClick={onAdd}>记一笔</button>
    </Empty></div>
  )
  return (
    <div className="sp-panel"><ul className="sp-list">
      {rows.map((p) => (
        <li key={p.id} className="my-pos">
          <div className="who"><a className="sp-cover" href={to('stock', p.symbol)}>{tidy(p.name)}</a><div className="faint num">{p.shares} 股，{fmt(p.cost)} 元买的{p.buy_date ? `，${day(p.buy_date)}` : ''}</div></div>
          <div className="col"><div className={'pnl num ' + cls(p.pnl)}>{gain(p.pnl)}</div><div className="faint num">{p.pnl > 0 ? '赚了' : p.pnl < 0 ? '亏了' : '不赚不亏'} {fmt(Math.abs((p.pnl_pct || 0) * 100))}%，现价 {fmt(p.price)} 元</div></div>
          <div className="col"><div>现在卖掉到手 <b className="num">{yuan(p.net_if_sold, 2)}</b></div><div className="faint num">扣掉手续费 {yuan(p.sell_fee, 2)}{p.today_pnl ? `，最近一天 ${gain(p.today_pnl)}` : ''}</div></div>
          <button className="btn icon quiet sp-up x" aria-label={`删掉${tidy(p.name)}这一笔`} title="删掉这一笔" disabled={busy === p.id} onClick={() => drop(p)}><Trash2 size={18} /></button>
        </li>
      ))}
      {gone.map((p) => <li key={'x' + p.id} className="sp-undo"><span>{tidy(p.name)}的 {p.shares} 股删掉了</span><button className="btn sm" disabled={busy === p.id} onClick={() => undo(p)}>撤销</button></li>)}
    </ul></div>
  )
}

function AddPosition({ onClose, onDone }) {
  const [pick, setPick] = useState(null)
  const [f, setF] = useState({ shares: '100', cost: '', buy_date: today() })
  const [busy, setBusy] = useState(false)
  const form = useFocusIn([pick])
  const up = (k) => (e) => setF({ ...f, [k]: e.target.value })
  const save = async (e) => {
    e.preventDefault(); setBusy(true)
    try { await post('/positions', { symbol: pick.symbol, shares: Number(f.shares), cost: Number(f.cost), buy_date: f.buy_date || null }); toast(`记下了：${tidy(pick.name)} ${f.shares} 股`); onDone(); onClose() }
    catch (err) { toast(err.message, 'err') }
    setBusy(false)
  }
  const ok = pick && Number(f.shares) > 0 && Number(f.cost) > 0
  return (
    <Sheet title="记一笔" onClose={onClose}>
      <form ref={form} onSubmit={save} className="stack" style={{ gap: 18 }}>
        {pick ? <div className="row nowrap" style={{ justifyContent: 'space-between' }}><span><b style={{ fontSize: 19 }}>{tidy(pick.name)}</b> <span className="faint num">{pick.symbol}</span></span><button type="button" className="btn sm" onClick={() => setPick(null)}>换一只</button></div>
          : <div><b>买的哪只？</b><div className="mt-s" style={{ minHeight: 60 }}><StockSearch wide onPick={(x) => { setPick(x); setF((o) => ({ ...o, shares: String(minLot(x.symbol)) })) }} /></div></div>}
        {pick && <>
          <div className="grid g2" style={{ gap: 14 }}>
            <label className="f">买了几股<input className="input num" type="number" min="1" step="1" inputMode="numeric" required value={f.shares} onChange={up('shares')} /></label>
            <label className="f">每股多少钱买的（元）<input className="input num" type="number" min="0.01" step="0.001" inputMode="decimal" required data-first value={f.cost} onChange={up('cost')} /></label>
          </div>
          <label className="f">哪天买的<input className="input" type="date" max={today()} value={f.buy_date} onChange={up('buy_date')} /></label>
          {ok && <p className="muted">一共花了 <b className="num">{yuan(Number(f.shares) * Number(f.cost), 2)}</b>（没算买入手续费）</p>}
        </>}
        <button className="btn primary" disabled={!ok || busy}>{busy ? '正在存…' : '记下来'}</button>
        <p className="faint">只存在这台电脑里，不连接你的证券账户。</p>
      </form>
    </Sheet>
  )
}

export default function Mine() {
  useTitle('我的股票')
  const m = useApi('/mine', [], { live: true })
  const [panel, setPanel] = useState(null)
  useEffect(() => { // 开着这一页时每分钟自己更新
    const t = setInterval(() => { if (!document.hidden) m.reload() }, 60000)
    return () => clearInterval(t)
  }, [])
  const d = m.data?.data
  const add = async (s) => { try { const r = await post('/watchlist', { symbol: s.symbol }); toast(r.existed ? `${tidy(r.name || s.name)}已经在下面了` : `已关注${tidy(r.name || s.name)}`); m.reload() } catch (e) { toast(e.message, 'err') } }
  return (
    <>
      {d?.positions.length > 0 ? <div style={{ marginTop: 12 }}><Total t={d.totals} /></div> : <header className="sp-head"><h1>我的股票</h1><p>想留意的放这里，买过的也能记下来算账。</p></header>}
      <ErrorBox error={m.error} onRetry={m.reload} />
      {!d && m.loading && <Skeleton rows={4} height={84} />}
      {d?.error && <p className="notice">{d.error}</p>}
      {d && <>
        <div className="sec"><h2>我关注的</h2>{d.watch.length > 0 && <span className="sub">{d.watch.length} 只</span>}</div>
        <div style={{ marginBottom: 16, maxWidth: 560 }}><StockSearch wide placeholder="输入名字或代码，加一只" onPick={add} /></div>
        <Watch rows={d.watch} />
        <button className="btn quiet mt-s" onClick={() => setPanel('batch')}><ListPlus size={18} aria-hidden />要加好几只？一次粘进来</button>
        <div className="sec"><h2>我买的</h2>{d.positions.length > 0 && <><span className="sub sp-wide">按现价算，<Term word="佣金">手续费</Term>已经扣在“到手”里</span><div className="spacer" /><button className="btn" onClick={() => setPanel('add')}>再记一笔</button></>}</div>
        <Positions rows={d.positions} reload={m.reload} onAdd={() => setPanel('add')} />
        <div className="mt"><Meta meta={m.data.meta} /></div>
      </>}
      {panel === 'batch' && <Batch onClose={() => setPanel(null)} onDone={m.reload} />}
      {panel === 'add' && <AddPosition onClose={() => setPanel(null)} onDone={m.reload} />}
      <Disclaimer />
    </>
  )
}
