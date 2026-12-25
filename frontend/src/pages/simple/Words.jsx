import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { ChevronDown, Search, SearchX } from 'lucide-react'
import { fmt, useApi, yuan } from '../../api'
import { Disclaimer, Empty, ErrorBox, Sheet, Skeleton, TermBody, findTerm, useTitle } from '../../components/ui'
import './simple.css'

const FIRST = ['lot', 't1', 'commission', 'price_limit', 'hot']       // 最先该弄懂的几个词
const SHORT = { commission: '佣金最低 5 元', price_limit: '涨停和跌停' }

// ---------- 回本计算 ----------
// 费率和算法跟后端 quant/rules.py、quant/plain.py 的 cost_card 一致：全程用“分”，回本价逐分往上试
const RATE = { commission: 0.00025, min: 5, transfer: 0.00001, stamp: 0.0005 }
/** 元 → 分，取舍规则同 Python 的 round(x, 2)：按二进制真实值四舍五入，正好在一半时取偶数。 */
function cents(x) {
  if (Number.isInteger(x * 8) && (x * 8) % 2 !== 0) { const c = Math.floor(x * 100); return c % 2 ? c + 1 : c }
  return Math.round(Number(x.toFixed(2)) * 100)
}
export function feeCents(amountCents, side) {
  const a = amountCents / 100
  return cents(Math.max(a * RATE.commission, RATE.min)) + cents(a * RATE.transfer) + (side === 'sell' ? cents(a * RATE.stamp) : 0)
}
export function breakeven(price, shares) {
  const p0 = Math.round(price * 100), amount = p0 * shares, buy = feeCents(amount, 'buy')
  let p = p0
  while (p * shares - feeCents(p * shares, 'sell') < amount + buy) p++
  return { amount: amount / 100, buyFee: buy / 100, sellFee: feeCents(p * shares, 'sell') / 100, spent: (amount + buy) / 100, price: p / 100, pct: p / p0 - 1 }
}

function CostCalc() {
  const [price, setPrice] = useState('10')
  const [lots, setLots] = useState('1')
  const a = useId(), b = useId()
  const p = Number(price), n = Number(lots)
  const ok = p >= 0.01 && p <= 100000 && Number.isInteger(n) && n >= 1 && n <= 100000
  const r = ok ? breakeven(p, n * 100) : null
  const big = ok && n < 20 ? breakeven(p, 2000) : null
  return (
    <section className="wd-calc">
      <h3>涨多少才回本？</h3>
      <div className="in">
        <label htmlFor={a}>股价</label><input id={a} className="input num" type="number" min="0.01" step="0.01" inputMode="decimal" value={price} onChange={(e) => setPrice(e.target.value)} /><span>元，买</span>
        <label className="sr" htmlFor={b}>买几手</label><input id={b} className="input num" style={{ width: 84 }} type="number" min="1" step="1" inputMode="numeric" value={lots} onChange={(e) => setLots(e.target.value)} /><span>手</span>
      </div>
      {r ? <>
        <output className="wd-out num" htmlFor={`${a} ${b}`}>涨 {fmt(r.pct * 100, 1)}%，到 {fmt(r.price)} 元才不亏</output>
        <p className="muted">{n * 100} 股要 {yuan(r.amount, 2)}，加上手续费 {yuan(r.buyFee, 2)}，一共花 {yuan(r.spent, 2)}。卖的时候还要再收大约 {yuan(r.sellFee, 2)}。</p>
        {big && r.pct - big.pct >= 0.002 && <p className="muted">买得越少，手续费占得越多：同样的价格一次买 20 手，涨 {fmt(big.pct * 100, 1)}% 就回本。</p>}
      </> : <output className="wd-out faint">填一个大于 0 的股价，再填几手</output>}
      <p className="faint" style={{ marginTop: 'auto' }}>按佣金万分之 2.5、一笔最少 5 元估算，实际以你的券商为准。</p>
    </section>
  )
}

function FallCalc() {
  const [drop, setDrop] = useState(30)
  const id = useId()
  const left = 10000 * (1 - drop / 100)
  const up = drop / (100 - drop) * 100
  return (
    <section className="wd-calc">
      <h3>跌了以后，要涨多少才回得来？</h3>
      <div><label htmlFor={id}>跌了 <b className="num" style={{ fontSize: 20 }}>{drop}%</b></label>
        <input id={id} type="range" min="5" max="90" step="5" value={drop} aria-valuetext={`跌了 ${drop}%`} onChange={(e) => setDrop(Number(e.target.value))} /></div>
      <output className="wd-out num" htmlFor={id}>要涨 {fmt(up, up >= 100 ? 0 : 1)}% 才回到原来</output>
      <div className="wd-bars num" aria-hidden>
        <div><span>原来</span><i style={{ '--w': '100%' }} /></div>
        <div><span>跌完剩</span><i style={{ '--w': `${100 - drop}%` }} /></div>
      </div>
      <p className="muted" style={{ marginTop: 'auto' }}>1 万元跌掉 {drop}%，剩 {yuan(left)}。要赚回 {yuan(10000 - left)}，得靠剩下的 {yuan(left)}去赚。</p>
    </section>
  )
}

function Item({ t, open }) {
  return (
    <details className="wd-term" id={'w-' + t.id} open={open || undefined}>
      <summary><b>{t.term}</b><span>{t.short}</span><ChevronDown size={18} aria-hidden /></summary>
      <div className="body"><p>{t.detail}</p>{t.example && <p className="notice info"><b>举个例子：</b>{t.example}</p>}{t.tip && <p className="notice"><b>记住：</b>{t.tip}</p>}</div>
    </details>
  )
}

export default function Words({ arg, onPro }) {
  useTitle('学一点')
  const g = useApi('/glossary', [], { live: true })
  const [q, setQ] = useState('')
  const [show, setShow] = useState(null)
  const id = useId()
  const jumped = useRef(false)
  const groups = g.data?.data?.groups || []
  const all = useMemo(() => groups.flatMap((x) => x.terms), [g.data])
  const target = arg ? all.find((t) => t.id === arg) || findTerm(g.data?.data, arg) : null
  useEffect(() => { // 地址里带了词（#/learn/市盈率）就直接翻到那里
    if (!target || jumped.current) return
    jumped.current = true
    setTimeout(() => document.getElementById('w-' + target.id)?.scrollIntoView({ block: 'center' }), 80)
  }, [target])
  const k = q.trim().toLowerCase()
  const hit = k ? groups.map((x) => ({ ...x, terms: x.terms.filter((t) => [t.term, t.short, t.detail, t.tip].some((s) => s?.toLowerCase().includes(k))) })).filter((x) => x.terms.length) : groups
  const n = hit.reduce((s, x) => s + x.terms.length, 0)
  const first = FIRST.map((x) => all.find((t) => t.id === x)).filter(Boolean)
  return (
    <>
      <header className="sp-head"><h1>学一点</h1><p>看到不懂的词，来这里查。每个都用大白话讲，再拿数字算一遍。</p></header>
      <div className="wd-search"><Search size={20} aria-hidden /><label className="sr" htmlFor={id}>查一个词</label>
        <input id={id} className="input" type="search" placeholder="查一个词，比如：市盈率" autoComplete="off" value={q} onChange={(e) => setQ(e.target.value)} /></div>
      <ErrorBox error={g.error} onRetry={g.reload} />
      {!k && first.length > 0 && <div className="row mt"><span className="muted">先弄懂这 {first.length} 个：</span>{first.map((t) => <button key={t.id} className="btn" onClick={() => setShow(t)}>{SHORT[t.id] || t.term}</button>)}</div>}
      {!k && <><div className="sec"><h2>算一算</h2></div><div className="wd-calcs"><CostCalc /><FallCalc /></div></>}
      <div className="sec">{k ? <h2 aria-live="polite">{n ? `找到 ${n} 个` : '没找到'}</h2> : <><h2>全部的词</h2>{all.length > 0 && <span className="sub">{all.length} 个，点开看解释</span>}</>}</div>
      {!g.data && g.loading && <Skeleton rows={5} height={52} />}
      {k && !n && <div className="card"><Empty icon={SearchX} title={`词典里还没有“${q.trim()}”`}>换个说法试试，或者只输入其中两个字。</Empty></div>}
      {hit.map((x) => (
        <section key={x.id} className="wd-group"><h2>{x.name}</h2><div>{x.terms.map((t) => <Item key={t.id + (k ? 'q' : '')} t={t} open={(k && n <= 2) || target?.id === t.id} />)}</div></section>
      ))}
      {!k && <section className="wd-group"><h2>想学更深的</h2><div><p className="muted">专业模式里有量化教学：公式、代码，还有为什么很多“策略”其实不赚钱。</p><button className="btn mt" onClick={onPro}>打开量化教学</button></div></section>}
      {show && <Sheet title={show.term} onClose={() => setShow(null)}><TermBody t={show} /></Sheet>}
      <Disclaimer />
    </>
  )
}
