import { Suspense, lazy, useEffect, useId, useRef, useState, useSyncExternalStore } from 'react'
import { ArrowDown, ArrowUp, Check, Minus, Search, Star, X } from 'lucide-react'
import { api, cls, css, del, fmt, glossary, pctRaw, post, tidy, when } from '../api'

// ---------- 图表 ----------
const ECharts = lazy(() => import('./ECharts'))
export const EChart = (props) => (
  <Suspense fallback={<div className="sk" style={{ height: props.height || 320 }} />}><ECharts {...props} /></Suspense>
)

export function palette() {
  return {
    text: css('--text'), text2: css('--text-2'), text3: css('--text-3'), grid: css('--grid'), border: css('--border'), ink: css('--ink'),
    panel: css('--panel'), up: css('--up'), down: css('--down'), warn: css('--warn'), accent: css('--accent'),
    s: [1, 2, 3, 4, 5, 6, 7, 8].map((i) => css('--s' + i)),
  }
}

export function baseAxis(p) {
  return {
    axisLine: { lineStyle: { color: p.border } }, axisTick: { show: false },
    axisLabel: { color: p.text3, fontSize: 12 }, splitLine: { lineStyle: { color: p.grid } },
  }
}

export function tooltip(p, extra = {}) {
  return {
    trigger: 'axis', confine: true, backgroundColor: p.panel, borderColor: p.border, borderRadius: 12, padding: [10, 14], textStyle: { color: p.text, fontSize: 13 },
    axisPointer: { type: 'cross', lineStyle: { color: p.text3 }, crossStyle: { color: p.text3 }, label: { backgroundColor: p.text2, color: p.panel } },
    ...extra,
  }
}

// ---------- 状态 ----------
/** 数据来源标注：来源、抓取时间、缓存状态、延迟说明。 */
export function Meta({ meta, extra }) {
  if (!meta) return null
  const old = meta.cache === 'stale'
  return (
    <div className="meta" title={meta.delay}>
      <span><span className={'dot' + (old ? ' stale' : '')} />数据：{meta.source}</span>
      <span>{when(meta.fetched_at)} 更新{old && (meta.extra?.refreshing ? '，正在取最新的' : '（旧数据）')}</span>
      {meta.delay && <span>{meta.delay}</span>}
      {meta.note && <span className="warn">{meta.note}</span>}
      {extra}
    </div>
  )
}

export const Loading = ({ text = '加载中…' }) => <div className="loading" role="status"><span className="spin" /> {text}</div>
export const Skeleton = ({ rows = 3, height = 64 }) => (
  <div className="stack" style={{ gap: 10 }} role="status" aria-label="加载中">{Array.from({ length: rows }, (_, i) => <div key={i} className="sk" style={{ height }} />)}</div>
)
export const ErrorBox = ({ error, onRetry }) => error ? (
  <div className="notice err" role="alert"><b>没取到数据：</b>{error} {onRetry && <button className="btn sm" onClick={onRetry}>再试一次</button>}
    <div className="faint">取不到就是取不到，这里不会用假数据顶替。免费数据源有时会限制访问，过几分钟再试通常就好。</div></div>
) : null
export const Empty = ({ icon: I, title, children }) => <div className="empty-box">{I && <I size={34} strokeWidth={1.6} aria-hidden />}<b>{title}</b>{children}</div>

// ---------- 小部件 ----------
export function Seg({ value, options, onChange, label }) {
  return (
    <div className="seg" role="group" aria-label={label}>
      {options.map(([v, l]) => <button key={v} type="button" aria-pressed={v === value} className={v === value ? 'on' : ''} onClick={() => onChange(v)}>{l}</button>)}
    </div>
  )
}

export const Stat = ({ k, v, c, title }) => <div className="stat" title={title}><span className="k">{k}</span><span className={'v ' + (c || '')}>{v}</span></div>

/** 涨跌幅：箭头 + 数字 + 颜色，不靠颜色也能看出方向。value 单位是 %。 */
export function Pct({ value, digits = 2, size = 15, plain }) {
  if (value === null || value === undefined || Number.isNaN(value)) return <span className="faint">—</span>
  const I = value > 0 ? ArrowUp : value < 0 ? ArrowDown : Minus
  return <span className={'pct ' + (plain ? '' : cls(value))}><I size={size} strokeWidth={2.6} aria-hidden /><span className="sr">{value > 0 ? '涨' : value < 0 ? '跌' : '没变'}</span>{pctRaw(value, digits).replace(/^[+-]/, '')}</span>
}

/** 十根柱子：10 只里几只涨（朝上）、几只跌（朝下），剩下的是没变化。 */
export function Ten({ up, down, small, label }) {
  const flat = Math.max(0, 10 - up - down)
  return (
    <div className={'ten' + (small ? ' s' : '')} role="img" aria-label={label || `每 10 只里约 ${up} 只涨、${down} 只跌`}>
      {Array.from({ length: 10 }, (_, i) => <i key={i} className={i < up ? 'u' : i < up + flat ? '' : 'd'} />)}
    </div>
  )
}
/** 十个圆点：10 次里约几次。 */
export const Dots = ({ n, label }) => (
  <span className="dots" role="img" aria-label={label || `10 次里约 ${n} 次`}>{Array.from({ length: 10 }, (_, i) => <i key={i} className={i < n ? 'on' : ''} />)}</span>
)

/** 一小段走势，只看形状。颜色跟着整段的涨跌走。 */
export function Spark({ values, width = 120, height = 36 }) {
  if (!values || values.length < 2) return <span className="spark" style={{ width, height, display: 'inline-block' }} />
  const lo = Math.min(...values), hi = Math.max(...values), k = hi - lo || 1
  const pts = values.map((v, i) => `${((i / (values.length - 1)) * width).toFixed(1)},${(height - 3 - ((v - lo) / k) * (height - 6)).toFixed(1)}`).join(' ')
  const d = values[values.length - 1] - values[0]
  return (
    <svg className="spark" width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="img" aria-label={`最近 ${values.length} 个交易日${d > 0 ? '涨了' : d < 0 ? '跌了' : '没变'}`}>
      <polyline points={pts} fill="none" stroke={d > 0 ? 'var(--up)' : d < 0 ? 'var(--down)' : 'var(--text-3)'} strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
    </svg>
  )
}

/** 现价在一年最低和最高之间的位置，pos 为 0~1。 */
export function YearBar({ year, price }) {
  if (!year) return null
  const x = Math.min(1, Math.max(0, year.pos))
  return (
    <div>
      <div className="year"><em style={{ left: x * 100 + '%', translate: x < 0.15 ? '-9px 0' : x > 0.85 ? 'calc(-100% + 9px) 0' : '-50% 0' }}>现在 {price}</em><i style={{ left: x * 100 + '%' }} /></div>
      <div className="row nowrap faint" style={{ justifyContent: 'space-between' }}><span>一年最低 {fmt(year.low)}（{year.low_date}）</span><span style={{ textAlign: 'right' }}>一年最高 {fmt(year.high)}（{year.high_date}）</span></div>
    </div>
  )
}

// ---------- 弹出面板 ----------
/** 用浏览器自带的 <dialog>：Esc 能关、焦点不会跑到后面、点空白处也能关。 */
export function Sheet({ title, onClose, children }) {
  const ref = useRef(null)
  const id = useId()
  useEffect(() => { // 关掉以后把焦点还给打开它的按钮，用键盘的人才不会丢了位置
    const d = ref.current, from = document.activeElement
    if (!d.open) d.showModal()
    return () => { d.close(); if (from?.isConnected) from.focus({ preventScroll: true }) }
  }, [])
  return (
    <dialog ref={ref} className="sheet" aria-labelledby={id} onCancel={(e) => { e.preventDefault(); onClose() }} onMouseDown={(e) => e.target === ref.current && onClose()}>
      <header><h2 id={id}>{title}</h2><button className="btn icon quiet" aria-label="关闭" onClick={onClose}><X size={20} /></button></header>
      {children}
    </dialog>
  )
}

// ---------- 底部提示条 ----------
let toasts = [], tid = 0
const tsubs = new Set()
const emit = () => tsubs.forEach((f) => f())
export function toast(text, kind = '') {
  const id = ++tid
  toasts = [...toasts.slice(-2), { id, text, kind }]; emit()
  setTimeout(() => { toasts = toasts.filter((t) => t.id !== id); emit() }, kind === 'err' ? 6000 : 3200)
}
export function Toasts() {
  const list = useSyncExternalStore((f) => { tsubs.add(f); return () => tsubs.delete(f) }, () => toasts)
  return <div className="toasts" role="status" aria-live="polite">{list.map((t) => <div key={t.id} className={'toast ' + t.kind}>{t.text}</div>)}</div>
}

// ---------- 点词看解释 ----------
export const findTerm = (g, word) => {
  const all = (g?.groups || []).flatMap((x) => x.terms)
  return all.find((t) => t.term === word) || all.find((t) => t.term.includes(word)) || null
}
export function TermBody({ t }) {
  return (
    <div className="stack" style={{ gap: 12 }}>
      <p style={{ fontSize: 18, fontWeight: 600, lineHeight: 1.5 }}>{t.short}</p>
      <p className="muted">{t.detail}</p>
      {t.example && <div className="notice info"><b>举个例子：</b>{t.example}</div>}
      {t.tip && <div className="notice"><b>记住：</b>{t.tip}</div>}
    </div>
  )
}
/** <Term>市盈率</Term>：带虚线的词，点一下弹出大白话解释。词典里没有这个词就只显示文字。 */
export function Term({ children, word }) {
  const [open, setOpen] = useState(false)
  const g = glossary.use()
  const t = g && findTerm(g, word || children)
  if (!t) return <>{children}</>
  return <><button type="button" className="term" onClick={(e) => { e.preventDefault(); e.stopPropagation(); setOpen(true) }}>{children}</button>{open && <Sheet title={t.term} onClose={() => setOpen(false)}><TermBody t={t} /></Sheet>}</>
}

// ---------- 关注 ----------
export function FollowButton({ symbol, name, followed, onChange, className = '', small }) {
  const [on, setOn] = useState(!!followed)
  const [busy, setBusy] = useState(false)
  useEffect(() => setOn(!!followed), [followed, symbol])
  const flip = async (e) => {
    e.preventDefault(); e.stopPropagation(); setBusy(true)
    try {
      if (on) await del('/watchlist/' + symbol); else await post('/watchlist', { symbol })
      setOn(!on); toast(on ? `不再关注${tidy(name)}` : `已关注${tidy(name)}，在“我的”里能看到`); onChange && onChange(!on)
    } catch (err) { toast(err.message, 'err') }
    setBusy(false)
  }
  return (
    <button type="button" className={`btn ${small ? 'sm' : ''} ${className}`} aria-pressed={on} disabled={busy} onClick={flip} aria-label={(on ? '取消关注' : '关注') + tidy(name)}>
      {on ? <Check size={small ? 15 : 18} strokeWidth={2.4} aria-hidden /> : <Star size={small ? 15 : 18} aria-hidden />}{on ? '已关注' : '关注'}
    </button>
  )
}

// ---------- 搜索 ----------
export function StockSearch({ onPick, placeholder = '股票名字或代码', width, wide, autoFocus }) {
  const [q, setQ] = useState('')
  const [res, setRes] = useState(null)
  const [hl, setHl] = useState(0)
  const [open, setOpen] = useState(false)
  const box = useRef(null)
  const id = useId()
  useEffect(() => {
    const k = q.trim()
    if (!k) { setRes(null); return }
    let live = true
    const t = setTimeout(() => api('/search?q=' + encodeURIComponent(k)).then((r) => { if (live) { setRes(r.data || []); setHl(0); setOpen(true) } }).catch(() => live && setRes([])), 180)
    return () => { live = false; clearTimeout(t) }
  }, [q])
  useEffect(() => {
    const f = (e) => { if (!box.current?.contains(e.target)) setOpen(false) }
    document.addEventListener('mousedown', f)
    return () => document.removeEventListener('mousedown', f)
  }, [])
  const pick = (s) => { onPick(s); setQ(''); setRes(null); setOpen(false) }
  const show = open && res && q.trim()
  return (
    <div ref={box} className={'search' + (wide ? ' wide' : '')} style={width ? { width } : undefined}>
      <div className="box"><Search size={wide ? 20 : 17} aria-hidden />
        <input className="input" type="search" role="combobox" aria-expanded={!!show} aria-controls={id} aria-autocomplete="list" aria-activedescendant={show && res[hl] ? `${id}-${hl}` : undefined}
          aria-label="搜索股票" autoComplete="off" spellCheck={false} enterKeyHint="search" autoFocus={autoFocus} value={q} placeholder={placeholder}
          onFocus={() => setOpen(true)} onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing) return // 中文输入法选字时按回车，不算提交
            if (e.key === 'ArrowDown') { e.preventDefault(); setHl((h) => Math.min(h + 1, (res?.length || 1) - 1)) }
            if (e.key === 'ArrowUp') { e.preventDefault(); setHl((h) => Math.max(h - 1, 0)) }
            if (e.key === 'Enter') { if (res?.[hl]) pick(res[hl]); else if (/^\d{6}$/.test(q.trim())) pick({ symbol: q.trim(), name: '' }) }
            if (e.key === 'Escape') setOpen(false)
          }} />
      </div>
      {show && (
        <div className="dd" id={id} role="listbox">
          {res.length === 0 && <div className="empty">没找到“{q.trim()}”。试试完整的名字，或 6 位代码。</div>}
          {res.map((s, i) => <div key={s.symbol} id={`${id}-${i}`} role="option" aria-selected={i === hl} onMouseEnter={() => setHl(i)} onMouseDown={(e) => { e.preventDefault(); pick(s) }}><b>{tidy(s.name)}</b><span className="faint num">{s.symbol}</span></div>)}
        </div>
      )}
    </div>
  )
}

export const Disclaimer = () => (
  <p className="disclaimer">这里只帮你看懂数据，用来学习。所有判断都来自过去的数据，过去的规律以后可能不灵，不是买卖建议，也不保证赚钱。平台不连接证券账户，也不会替你下单。</p>
)

export function Signal({ kind, children }) {
  const m = { buy: 'buy', sell: 'sell', risk: 'risk', trend: 'info' }
  return <span className={'tag ' + (m[kind] || '')}>{children}</span>
}

/** 每页的浏览器标题。 */
export function useTitle(t) {
  useEffect(() => { document.title = (t ? t + ' · ' : '') + 'A-Share Quant AI' }, [t])
}
