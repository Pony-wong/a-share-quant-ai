import { useCallback, useEffect, useRef, useState } from 'react'
import { BadgeCheck, Check, HandCoins, Landmark, SearchX, Tag, TriangleAlert } from 'lucide-react'
import { fmt, num, post, saveSettings, settings, tidy, to, useApi, yuan } from '../../api'
import { Disclaimer, Empty, ErrorBox, FollowButton, Meta, Pct, Skeleton, toast, useTitle } from '../../components/ui'
import './simple.css'

const ICON = { quality: BadgeCheck, value: Tag, dividend: HandCoins, steady: Landmark }
const BOARDS = ['主板', '创业板', '科创板', '北交所']
const PAGE = 12, MOST = 48
const KEEP_MS = 10 * 60 * 1000
const told = (w) => (w && !w.startsWith('没有符合') ? w : null)      // 后端那句通用的“没有符合条件”，这里会说得更具体
const TAG = { 涨停: 't-up', 跌停: 't-down' }

const found = new Map()     // 刚选过的结果留在内存里：看完一只股票点“返回”，名单还在
let knownStyles = []         // 选法也留着：返回时第一帧就能画出整个名单，滚动位置才回得去
const fresh = (key) => { const o = found.get(key); return o && Date.now() - o.at < KEEP_MS ? o : null }
const styleInHash = () => decodeURIComponent((window.location.hash.match(/^#\/screener\/([^/]+)/) || [])[1] || '')

function useFinder(style, s) {
  const key = s && style ? JSON.stringify([style, s.budget, s.boards]) : null
  const [limit, setLimit] = useState(() => fresh(key)?.limit || PAGE)
  const [state, set] = useState(() => ({ key, res: fresh(key)?.res || null, error: null, busy: false }))
  const seq = useRef(0), timer = useRef(null)
  const run = useCallback(async (n, { force, quiet, tries = 0 } = {}) => {
    const id = ++seq.current
    clearTimeout(timer.current)
    if (!key) { set({ key, res: null, error: null, busy: false }); return }
    const old = fresh(key)
    if (!force && old && old.limit >= n) { set({ key, res: old.res, error: null, busy: false }); setLimit(old.limit); return }
    if (!quiet) set((x) => ({ key, res: n > PAGE ? x.res : null, error: null, busy: true }))
    try {
      const res = await post('/finder', { style, budget: s.budget, limit: n })
      if (id !== seq.current) return
      // 财报或行情还在后台下载：先不当成“一只都没有”，隔几秒再来取
      const late = !!res.meta?.extra?.refreshing, wait = late && tries < 40
      if (!late) found.set(key, { res, limit: n, at: Date.now() })
      set({ key, res, error: null, busy: false, gaveUp: late && !wait }); setLimit(n)
      if (wait) timer.current = setTimeout(() => run(n, { force: true, quiet: true, tries: tries + 1 }), res.data.rows.length ? 4000 : 6000)
    } catch (e) { if (id === seq.current) set({ key, res: null, error: e.message, busy: false }) }
  }, [key])
  useEffect(() => { run(PAGE); return () => { seq.current++; clearTimeout(timer.current) } }, [run])
  // 只改了一只的“关注”，不用重新选一遍
  const setFollow = (symbol, on) => { const o = found.get(key); if (o) o.res.data.rows.forEach((r) => { if (r.symbol === symbol) r.followed = on }) }
  // 刚换选法的那一帧，手里还是上一种的结果，不能拿来画
  const now = state.key === key ? state : { res: null, error: null, busy: true }
  return { ...now, limit, more: () => run(Math.min(limit + PAGE, MOST), { force: true }), retry: () => run(PAGE, { force: true }), setFollow }
}

function Budget({ s }) {
  const [text, setText] = useState(null)
  const value = text ?? (s?.budget ? String(s.budget) : '')
  const save = async () => {
    if (text === null) return
    const v = text.trim() === '' ? null : Number(text)
    if (v === (s.budget ?? null)) { setText(null); return }
    try { await saveSettings({ budget: v }); setText(null); toast(v ? `只看一手不超过 ${yuan(v)}的` : '不限价钱了') } catch (e) { toast(e.message, 'err') }
  }
  return (
    <form onSubmit={(e) => { e.preventDefault(); save() }}>
      <label htmlFor="fd-budget">我最多拿</label>
      <input id="fd-budget" className="input num" type="number" min="1" inputMode="numeric" placeholder="不限" disabled={!s} value={value}
        onChange={(e) => setText(e.target.value)} onBlur={save} />
      <span>元来买</span>
    </form>
  )
}

function Boards({ s }) {
  const [open, setOpen] = useState(false)
  if (!s) return null
  const flip = (b) => {
    const next = s.boards.includes(b) ? s.boards.filter((x) => x !== b) : [...s.boards, b]
    if (next.length) saveSettings({ boards: next }).catch((e) => toast(e.message, 'err')); else toast('至少要留一个板块', 'err')
  }
  return (
    <div className="fd-boards">
      <span>只看{s.boards.join('、')}</span>
      <button type="button" className="btn sm" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? '好了' : '改'}</button>
      {open && BOARDS.map((b) => <button key={b} type="button" className={'btn sm' + (s.boards.includes(b) ? ' on' : '')} aria-pressed={s.boards.includes(b)} onClick={() => flip(b)}>{b}</button>)}
      {open && <span className="faint">刚开户只能买主板，其他板块以券商开通为准</span>}
    </div>
  )
}

function Row({ r, onFollow }) {
  return (
    <li className="fd-row">
      <div className="who">
        <div className="id"><a className="sp-cover" href={to('stock', r.symbol)}>{tidy(r.name)}</a><div className="row" style={{ gap: 8 }}><span className="faint num">{r.symbol} {r.board}</span>{r.tag && <span className={'tag ' + (TAG[r.tag] || 't-warn')}>{r.tag}</span>}</div></div>
        <div className="px num"><b>{fmt(r.price)} 元</b><Pct value={r.pct_chg} /></div>
      </div>
      <ul className="fd-why">
        {r.reasons.map((t) => <li key={t}><Check size={17} strokeWidth={2.4} aria-label="选它的理由" />{t}</li>)}
        {r.cautions.map((t) => <li key={t} className="care"><TriangleAlert size={17} strokeWidth={2.2} aria-label="要小心" />{t}</li>)}
      </ul>
      <div className="buy"><span className="num">买一手要 <b>{yuan(r.lot_cost)}</b></span><span className="sp-up"><FollowButton small symbol={r.symbol} name={r.name} followed={r.followed} onChange={(on) => onFollow(r.symbol, on)} /></span></div>
    </li>
  )
}

/** 一只都没有时，把预算放开再查一次，才能说清楚是钱卡住了，还是条件本身太严。 */
function Nothing({ style, s, warning }) {
  const [free, setFree] = useState(null)
  useEffect(() => {
    let live = true
    if (s.budget) post('/finder', { style, budget: null, limit: PAGE }).then((r) => live && setFree(r.meta?.extra?.refreshing && !r.data.rows.length ? { total: null, rows: [] } : r.data)).catch(() => live && setFree({ total: null, rows: [] }))
    return () => { live = false }
  }, [style, s])
  const min = free?.rows?.length ? Math.min(...free.rows.map((r) => r.lot_cost)) : null
  const only = s.boards.length < BOARDS.length
  // 预算压得很低时只剩几只股票，后端会误以为“某项没有数据”，所以有预算时以放开预算后的说法为准
  const why = told(s.budget ? free?.warning : warning)
  return (
    <div className="card"><Empty icon={SearchX} title={s.budget ? '这个预算下一只都没有' : '现在一只都没有'}>
      {s.budget && !free && <p>正在看是不是预算的原因…</p>}
      {free?.total > 0 && <>
        <p>是价钱卡住了：不看预算有 {free.total} 只符合，排在前面的里头最便宜的一手也要 {yuan(min)}。</p>
        <button className="btn primary mt" onClick={() => saveSettings({ budget: null }).catch((e) => toast(e.message, 'err'))}>先不管预算，看看有哪些</button>
      </>}
      {free && free.total == null && <p>可以把预算调高一点，或者换一种选法。</p>}
      {(!s.budget || free?.total === 0) && <p>{why || <>{s.budget ? '不是预算的问题，' : ''}是这种选法的条件比较严。{only ? '可以换一种选法，或者放开板块再看。' : '换一种选法试试。'}</>}</p>}
    </Empty></div>
  )
}

export default function Finder({ arg }) {
  useTitle('找股票')
  const styles = useApi('/finder/styles', [], { live: true })
  const s = settings.use()
  const [style, setStyle] = useState(arg || '')
  useEffect(() => {
    const f = () => window.location.hash.startsWith('#/screener') && setStyle(styleInHash())
    window.addEventListener('hashchange', f)
    return () => window.removeEventListener('hashchange', f)
  }, [])
  const list = styles.data?.data || knownStyles
  if (styles.data?.data) knownStyles = styles.data.data
  const known = list.find((x) => x.id === style)
  const f = useFinder(known ? style : '', s)
  // 换选法时只改地址、不新增一步历史：点“返回”是回到来的地方，而不是一个个退回上一种选法
  const choose = (id) => { picked.current = true; window.history.replaceState(window.history.state, '', to('screener', id)); setStyle(id) }
  const picked = useRef(false), result = useRef(null)
  useEffect(() => { // 手机上选完以后结果在屏幕下面，自动滚过去
    if (!f.res || !picked.current) return
    picked.current = false
    if (result.current.getBoundingClientRect().top > window.innerHeight * 0.62) result.current.scrollIntoView({ block: 'start', behavior: 'smooth' })
  }, [f.res])
  const d = known ? f.res?.data : null
  const coming = d && !d.rows.length && f.res.meta?.extra?.refreshing     // 数据还在路上，不是“没有”
  const loading = coming && !f.gaveUp
  const none = d && d.total === 0 && !coming
  return (
    <>
      <header className="sp-head"><h1>想找哪种股票？</h1><p>选一种，马上从全市场里挑一批出来，并告诉你每只为什么被挑中。</p></header>
      <ErrorBox error={styles.error} onRetry={styles.reload} />
      {!list.length && !styles.error ? <div className="fd-styles">{[0, 1, 2, 3].map((i) => <div key={i} className="sk" style={{ height: 164, borderRadius: 20 }} />)}</div> : (
        <div className="fd-styles" role="group" aria-label="选法">
          {list.map((x) => { const I = ICON[x.id] || Tag; return <button key={x.id} type="button" className="fd-style" aria-pressed={style === x.id} onClick={() => choose(x.id)}><I size={28} strokeWidth={1.8} aria-hidden /><b>{x.name}</b><span>{x.plain}</span></button> })}
        </div>
      )}
      <div className="fd-ask"><Budget s={s} /><Boards s={s} /></div>

      <div ref={result} aria-busy={f.busy}>
        {!known && list.length > 0 && <p className="muted mt-l" style={{ textAlign: 'center' }}>点上面任意一种，结果会出现在这里。</p>}
        {known && (f.busy && !d ? <div className="mt-l"><p className="muted" style={{ marginBottom: 14 }}><span className="spin" /> 正在从全市场里挑…第一次可能要等几十秒</p><Skeleton rows={4} height={112} /></div>
          : <div className="mt-l"><ErrorBox error={f.error} onRetry={f.retry} /></div>)}
        {loading && <p className="card muted"><span className="spin" /> {d.warning || '正在准备数据，好了会自动出现在这里。'}</p>}
        {coming && f.gaveUp && <div className="card"><p>等了几分钟，数据还没下载好。可能是网络慢，或者数据来源暂时连不上。</p><button className="btn primary mt" onClick={f.retry}>再试一次</button></div>}
        {none && <Nothing key={style} style={style} s={s} warning={d.warning} />}
        {d && d.total > 0 && <>
          <div className="sec" style={{ marginTop: 32 }}><h2 role="status">现在符合条件的有 {num(d.total)} 只</h2><span className="sub">从 {num(d.universe)} 只里挑的{d.rows.length < d.total ? `，先看前 ${d.rows.length} 只` : ''}</span></div>
          <p className="notice"><b>这不是“接下来会涨”的名单，</b>只是现在的数据符合条件。</p>
          {known.weakness && <p className="muted" style={{ margin: '12px 0 18px', maxWidth: '50em' }}><b>这种选法的短处：</b>{known.weakness}</p>}
        </>}
        {d && d.total > 0 && <>
          {d.warning && <p className="notice" style={{ marginBottom: 16 }}>{d.warning}</p>}
          <div className="sp-panel"><ul className="sp-list">{d.rows.map((r) => <Row key={r.symbol} r={r} onFollow={f.setFollow} />)}</ul></div>
          {d.rows.length < d.total && f.limit < MOST && <div className="row mt" style={{ justifyContent: 'center' }}><button className="btn" disabled={f.busy} onClick={f.more}>{f.busy ? '正在取…' : '再看一些'}</button></div>}
          {d.note && <p className="faint mt">{d.note}</p>}
          <div className="mt-s"><Meta meta={f.res.meta} /></div>
        </>}
      </div>
      <Disclaimer />
    </>
  )
}
