import { useEffect, useMemo, useRef, useState } from 'react'
import { ArrowDown, ArrowUp, RefreshCw } from 'lucide-react'
import { api, useApi, go, to, money, pctRaw, cls, fmt, tidy, when } from '../api'
import { EChart, ErrorBox, Loading, Meta, Disclaimer, Pct, Seg, Sheet, Skeleton, Term, baseAxis, toast, tooltip, useTitle } from '../components/ui'
import './market.css'

const day = (iso) => (iso ? `${+iso.slice(5, 7)} 月 ${+iso.slice(8, 10)} 日 周${'日一二三四五六'[new Date(iso + 'T00:00').getDay()]}` : '')
const sign = (v, d = 2) => (v === null || v === undefined ? '—' : `${v > 0 ? '+' : ''}${v.toFixed(d)}`)

/** 手机上先列短一点的名单，其余点开再看。 */
const few = (phone, desktop) => (window.matchMedia('(max-width: 860px)').matches ? phone : desktop)

/** 每隔几秒更新一次；页面不在眼前时停下，回来时马上更新。 */
function usePolling(on, reload, seconds) {
  const f = useRef(reload), was = useRef(false)
  f.current = reload
  useEffect(() => {
    if (on) {
      was.current = true
      const tick = () => document.visibilityState === 'visible' && f.current()
      const t = setInterval(tick, seconds * 1000)
      document.addEventListener('visibilitychange', tick)
      return () => { clearInterval(t); document.removeEventListener('visibilitychange', tick) }
    }
    if (!was.current) return
    was.current = false // 刚收盘（或午休）：马上取一次，6 分钟后价格定下来了再取一次，不停在半路的价格上
    f.current()
    const t = setTimeout(() => f.current(), 360000)
    return () => clearTimeout(t)
  }, [on, seconds])
}
/** 现在是不是盘中。每分钟看一次，开盘前就打开的页面到点也会自己开始更新。 */
function useTrading() {
  const s = useApi('/status')
  usePolling(true, s.reload, 60)
  return s.data?.session === '交易中'
}

// ---------- 当天一句话 + 涨跌家数 ----------
function headline(s) {
  const r = s.up / Math.max(1, s.up + s.down)
  if (r >= 0.8) return ['up', '绝大多数股票在涨']
  if (r >= 0.55) return ['up', '涨的比跌的多']
  if (r > 0.45) return ['flat', '涨跌差不多一半一半']
  if (r > 0.2) return ['down', '跌的比涨的多']
  return ['down', '绝大多数股票在跌']
}

function Hero({ d, loading, reload }) {
  const s = d.sentiment, m = d.meta?.spot, busy = loading || d.refreshing || m?.extra?.refreshing
  const [tone, title] = headline(s)
  const med = s.median_pct
  const half = med > 0 ? `一半的股票涨了 ${med.toFixed(2)}% 以上` : med < 0 ? `一半的股票跌了 ${Math.abs(med).toFixed(2)}% 以上` : '中间的那只没有涨跌'
  return (
    <section className={'field mk-hero ' + tone}>
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <span className="num">{day(m?.extra?.date || m?.fetched_at?.slice(0, 10))}，{m?.extra?.settled ? '已收盘' : `${m?.fetched_at?.slice(11, 16)} 的行情`}</span>
        <button className="btn ghost sm" onClick={reload} disabled={busy}>{busy ? <span className="spin" /> : <RefreshCw size={15} aria-hidden />}{busy ? '更新中' : '刷新'}</button>
      </div>
      <h1>{title}</h1>
      <p className="lead">{half}。全市场成交 {money(s.total_amount)}元{s.suspended > 0 && `，${s.suspended} 只停牌`}。</p>
      <div className="mk-breadth num">
        <div aria-hidden><i style={{ flexGrow: s.up }} /><i style={{ flexGrow: s.flat }} /><i style={{ flexGrow: s.down }} /></div>
        <div><span>涨<b>{s.up}</b>只</span><span>没变<b>{s.flat}</b>只</span><span>跌<b>{s.down}</b>只</span></div>
      </div>
    </section>
  )
}

const TICKS = ['-9%', '-7', '-5', '-3', '-1', '0', '1', '3', '5', '7', '9%']
function Distribution({ rows }) {
  const max = Math.max(1, ...rows.map((r) => r.count))
  const name = (i) => (i === 0 ? '跌 9% 以上' : i === 11 ? '涨 9% 以上' : i < 6 ? `跌 ${TICKS[i].replace(/[-%]/g, '')}% 到 ${TICKS[i - 1].replace(/[-%]/g, '')}%` : `涨 ${TICKS[i - 1].replace('%', '')}% 到 ${TICKS[i].replace('%', '')}%`)
  return (
    <div role="img" aria-label={'各个涨跌幅区间的股票只数：' + rows.map((r, i) => `${name(i)} ${r.count} 只`).join('，')}>
      <div className="mk-dist" aria-hidden>{rows.map((r, i) => <div key={r.bucket} className={i >= 6 ? 'u' : ''} title={`${name(i)}：${r.count} 只`}>{r.count}<i style={{ height: `${(r.count / max) * 88}%` }} /></div>)}</div>
      <div className="mk-ticks" aria-hidden>{TICKS.map((t, i) => <span key={t} style={{ left: `${((i + 1) / 12) * 100}%` }}>{t}</span>)}</div>
    </div>
  )
}

function Indices({ trading, tick }) {
  const { data, error, reload } = useApi('/indices', [tick], { live: true })
  usePolling(trading, reload, 60)
  if (!data) return <div className="mt">{error ? <ErrorBox error={error} onRetry={reload} /> : <Skeleton rows={1} height={104} />}</div>
  return (
    <><div className="mk-idx num">{data.data.map((x) => (
      <div key={x.symbol}><span className="muted">{x.name}</span><b>{fmt(x.price)}</b>
        <Pct value={x.pct_chg} size={14} /> <span className={cls(x.change)}>{sign(x.change)}</span>
        <span className="faint">成交额 {money(x.amount)}</span>{x.chg_ytd != null && <span className="faint">今年 <span className={cls(x.chg_ytd)}>{pctRaw(x.chg_ytd, 1)}</span></span>}</div>))}</div>
      <div className="mt-s"><Meta meta={data.meta} /></div></>
  )
}

// ---------- 情绪 ----------
const PARTS = { breadth: '上涨股票的占比', limit_ratio: '涨停占涨跌停的比例', seal_rate: '封板率', median_move: '中位涨跌幅', height: '最高连板' }
const LEVELS = ['冰点', '低迷', '中性', '活跃', '过热']
function Mood({ s }) {
  const tw = Object.keys(s.components).reduce((a, k) => a + s.weights[k], 0)
  return (
    <section className="card mk-mood">
      <h3>市场情绪：{s.level}</h3>
      <div className="mk-scale" role="img" aria-label={`情绪指数 ${s.score.toFixed(0)}，满分 100，属于${s.level}`}>
        <em style={{ left: s.score + '%' }}>{s.score.toFixed(0)}</em><i style={{ left: s.score + '%' }} />
        <div style={{ gridTemplateColumns: 'repeat(5, 1fr)' }}>{LEVELS.map((l) => <span key={l} className={l === s.level ? 'on' : ''}>{l}</span>)}</div>
      </div>
      <div className="stats num">
        <div className="stat"><span className="k"><Term word="涨停和跌停">涨停 / 跌停</Term></span><span className="v"><span className="up">{s.limit_up ?? '—'}</span> / <span className="down">{s.limit_down ?? '—'}</span></span></div>
        <div className="stat"><span className="k" title="涨到涨停价后又打开的只数">炸板</span><span className="v">{s.broken ?? '—'}</span></div>
        <div className="stat"><span className="k" title="涨停的只数 ÷（涨停 + 炸板）">封板率</span><span className="v">{s.seal_rate != null ? (s.seal_rate * 100).toFixed(0) + '%' : '—'}</span></div>
        <div className="stat"><span className="k">最高连板</span><span className="v">{s.max_lianban ?? '—'}</span></div>
        <div className="stat"><span className="k">中位涨跌幅</span><span className={'v ' + cls(s.median_pct)}>{pctRaw(s.median_pct)}</span></div>
        <div className="stat"><span className="k">平均涨跌幅</span><span className={'v ' + cls(s.mean_pct)}>{pctRaw(s.mean_pct)}</span></div>
      </div>
      <details className="mk-more"><summary>这个分数怎么算的</summary>
        <table className="mk-parts num"><tbody>{Object.entries(s.components).map(([k, v]) => (
          <tr key={k}><td>{PARTS[k] || k}</td><td><div className="bar-bg"><div className="bar-fg" style={{ width: v * 100 + '%' }} /></div></td><td style={{ textAlign: 'right' }}>+{((100 * v * s.weights[k]) / tw).toFixed(1)} 分</td><td className="faint">最多 {((100 * s.weights[k]) / tw).toFixed(0)}</td></tr>))}</tbody></table>
        <pre className="code">{s.formula}</pre><p>{s.note}</p></details>
    </section>
  )
}

// ---------- 涨停梯队 ----------
const clock = (t) => (/^\d{6}$/.test(String(t)) ? `${t.slice(0, 2)}:${t.slice(2, 4)}` : '')
function Ladder({ rows, total, meta, busy }) {
  const [all, setAll] = useState(false)
  const rungs = useMemo(() => {
    const m = new Map()
    rows.forEach((r) => m.set(r.lianban, [...(m.get(r.lianban) || []), r]))
    return [...m.entries()].sort((a, b) => b[0] - a[0])
  }, [rows])
  return (
    <section className="card">
      <h3>涨停梯队 <span className="sub">连续几天涨停。越往上越少，跟风的风险也越大</span></h3>
      {!rows.length ? <p className="muted">{busy ? '正在取涨停名单…' : meta ? '当天没有涨停的股票。' : '涨停名单暂时取不到，数据源可能在限流，过几分钟再点刷新。'}</p> : (
        <div className="mk-rungs">{rungs.map(([n, list]) => {
          const show = n > 1 || all ? list : list.slice(0, few(6, 8))
          return (
            <div className="mk-rung" key={n}><div className="num"><b>{n}</b>{n > 1 ? '连板' : '首板'}</div>
              <div><div className="mk-stocks">{show.map((r) => <a key={r.symbol} href={to('stock', r.symbol)}><b>{tidy(r.name)}</b><span className="num">{clock(r.first_time)}</span><span>{r.industry}</span><span className="num">{r.broken > 0 && `开过 ${r.broken} 次`}</span></a>)}</div>
                {show.length < list.length && <button className="btn sm mt-s" onClick={() => setAll(true)}>再看 {list.length - show.length} 只</button>}</div></div>)
        })}</div>)}
      {rows.length > 0 && total > rows.length && <p className="faint mt-s">一共 {total} 只涨停，这里列出连板数最高的 {rows.length} 只。</p>}
      <div className="mt"><Meta meta={meta} extra={rows.length > 0 && <span>时间是第一次封住涨停的时刻，“开过”是中途打开的次数</span>} /></div>
    </section>
  )
}

function HotIndustries({ list, rows }) {
  const [all, setAll] = useState(false)
  const show = all ? list : list.slice(0, few(5, 12))
  const code = new Map(rows.map((r) => [r.name, r.symbol]))
  return (
    <section className="card">
      <h3>涨停最多的行业</h3>
      <ul className="mk-hotind">{show.map((r) => <li key={r.industry}><b>{r.industry}</b><span className="up num">{r.count} 只</span><span>{(r.stocks || []).map((n, i, a) => <span key={n} className="mk-nb">{code.has(n) ? <a href={to('stock', code.get(n))}>{tidy(n)}</a> : tidy(n)}{i < a.length - 1 && '、'}</span>)}{r.count > (r.stocks || []).length && ' 等'}</span></li>)}</ul>
      {show.length < list.length && <button className="btn sm mt-s" onClick={() => setAll(true)}>再看 {list.length - show.length} 个行业</button>}
    </section>
  )
}

// ---------- 行业 ----------
function IndustrySheet({ name, theme, onClose }) {
  const { data, error, reload } = useApi('/market/industry/' + encodeURIComponent(name))
  const c = data?.data
  const opt = useMemo(() => c && ((p) => ({
    legend: { top: 0, left: 0, textStyle: { color: p.text2, fontSize: 13 }, itemWidth: 16, itemHeight: 3, icon: 'rect' }, grid: { left: 4, right: 4, top: 36, bottom: 4, containLabel: true },
    tooltip: tooltip(p, { valueFormatter: (v) => (v == null ? '—' : pctRaw((v - 1) * 100)) }),
    xAxis: { type: 'category', data: c.date, ...baseAxis(p), axisLabel: { color: p.text3, fontSize: 12, hideOverlap: true, formatter: (v) => v.slice(0, 7) } },
    yAxis: { type: 'value', scale: true, ...baseAxis(p), axisLine: { show: false }, axisLabel: { color: p.text3, fontSize: 12, formatter: (v) => pctRaw((v - 1) * 100, 0) } },
    series: [{ name, type: 'line', data: c.norm, showSymbol: false, lineStyle: { width: 2.5, color: p.s[0] }, itemStyle: { color: p.s[0] } },
      { name: '沪深300', type: 'line', data: c.bench_norm, showSymbol: false, lineStyle: { width: 2, color: p.s[1] }, itemStyle: { color: p.s[1] } }],
  })), [data])
  const last = (a) => a?.filter((v) => v != null).at(-1)
  const a = c && (last(c.norm) - 1) * 100, b = c && (last(c.bench_norm) - 1) * 100
  return (
    <Sheet title={name + '行业'} onClose={onClose}>
      {error ? <ErrorBox error={error} onRetry={reload} /> : !c ? <Loading text="正在取这个行业近一年的走势…" /> : <>
        <p style={{ marginBottom: 14 }}>从 {c.date[0]} 到现在，{name}{a >= 0 ? '涨了' : '跌了'} <b className={cls(a)}>{Math.abs(a).toFixed(1)}%</b>，同期沪深300{b >= 0 ? '涨了' : '跌了'} <b className={cls(b)}>{Math.abs(b).toFixed(1)}%</b>。</p>
        <EChart option={opt} height={270} theme={theme} label={`${name}和沪深300近一年的涨跌幅对比`} /><div className="mt-s"><Meta meta={data.meta} /></div></>}
    </Sheet>
  )
}

function Industries({ theme, trading, tick }) {
  const { data, error, reload } = useApi('/market/rotation', [tick], { live: true })
  usePolling(trading, reload, 180)
  const [sort, setSort] = useState('今日')
  const [asc, setAsc] = useState(false)
  const [all, setAll] = useState(false)
  const [open, setOpen] = useState(null)
  const hs = data?.rotation?.horizons || []
  const rows = useMemo(() => {
    const info = new Map((data?.summary || []).map((r) => [r.name, r]))
    return (data?.rotation?.rows || []).map((r) => ({ ...info.get(r.name), ...r }))
  }, [data])
  const max = useMemo(() => Object.fromEntries(hs.map((h) => [h, Math.max(0.01, ...rows.map((r) => Math.abs(r[h] || 0)))])), [rows])
  const list = useMemo(() => [...rows].sort((a, b) => { const x = a[sort], y = b[sort]; return x == null ? 1 : y == null ? -1 : asc ? x - y : y - x }), [rows, sort, asc])
  const pick = (k) => { if (k === sort) setAsc(!asc); else { setSort(k); setAsc(false) } }
  const busy = data?.refreshing || data?.meta?.extra?.refreshing
  if (!rows.length) return <div className="mk-wide"><section className="card"><h3>行业涨跌</h3>{error ? <ErrorBox error={error} onRetry={reload} /> : !data || busy ? <Loading text="正在取行业数据，第一次约 10 到 60 秒…" /> : <ErrorBox error={data.errors?.join('；') || '行业数据暂时取不到'} onRetry={reload} />}</section><Hot tick={tick} /></div>
  const ends = few(6, 10), cut = !all && list.length > ends * 2
  const show = cut ? [...list.slice(0, ends), null, ...list.slice(-ends)] : list
  const col = (k, t, title) => <th key={k} className="r" aria-sort={sort === k ? (asc ? 'ascending' : 'descending') : undefined}><button className="mk-sort" data-on={sort === k} title={title} onClick={() => pick(k)}>{t}{sort === k && (asc ? <ArrowUp size={13} aria-hidden /> : <ArrowDown size={13} aria-hidden />)}</button></th>
  const flow = [...rows].filter((r) => r.net_inflow_yi != null).sort((a, b) => b.net_inflow_yi - a.net_inflow_yi)
  const side = few(5, 7), top = [...flow.slice(0, side).filter((r) => r.net_inflow_yi > 0), ...flow.slice(-side).filter((r) => r.net_inflow_yi < 0)]
  const fm = Math.max(0.01, ...top.map((r) => Math.abs(r.net_inflow_yi)))
  return (
    <div className="mk-wide">
      <section className="card">
        <h3>行业涨跌 <span className="sub">点行业名看它近一年的走势</span></h3>
        {data.errors?.length > 0 && <div className="notice" style={{ marginBottom: 12 }}>有几项没取到：{data.errors.join('；')}</div>}
        <div className="row" style={{ marginBottom: 10 }}><Seg label="按什么排序" value={sort} onChange={(k) => { setSort(k); setAsc(false) }} options={[...hs.map((h) => [h, h]), ['net_inflow_yi', '资金'], ['rank_change', '名次']]} /></div>
        <div className="scroll"><table className="t mk-pin mk-heat num">
          <thead><tr><th>行业</th>{hs.map((h) => col(h, h))}{col('net_inflow_yi', '净流入(亿)', '同花顺口径')}{col('rank_change', '名次变化', data.rotation.explain)}<th className="r">涨 / 跌</th><th>领涨股</th></tr></thead>
          <tbody>{show.map((r) => r === null ? <tr key="gap" className="gap"><td colSpan={hs.length + 5}><button className="btn sm" onClick={() => setAll(true)}>中间还有 {list.length - ends * 2} 个行业，全部显示</button></td></tr> : (
            <tr key={r.name}><th scope="row"><button onClick={() => setOpen(r.name)}>{r.name}</button></th>
              {hs.map((h) => <td key={h} className="h" style={{ '--c': r[h] >= 0 ? 'var(--up)' : 'var(--down)', '--k': Math.abs(r[h] || 0) / max[h] }}>{sign(r[h])}</td>)}
              <td className={'r ' + cls(r.net_inflow_yi)}>{sign(r.net_inflow_yi)}</td>
              <td className="r">{r.rank_change == null ? '—' : r.rank_change > 0 ? `升 ${Math.round(r.rank_change)}` : r.rank_change < 0 ? `降 ${Math.round(-r.rank_change)}` : '没变'}</td>
              <td className="r">{r.up ?? '—'} / {r.down ?? '—'}</td><td>{r.leader ? <>{tidy(r.leader)} <span className={cls(r.leader_pct)}>{pctRaw(r.leader_pct)}</span></> : '—'}</td></tr>))}</tbody></table></div>
        {all && <button className="btn sm mt-s" onClick={() => setAll(false)}>只看最前和最后 {ends} 个</button>}
        <p className="faint mt-s">数字是涨跌幅，单位 %；底色越深，在这一列里涨跌越多。{hs.length > 1 && `名次变化：和“${hs.at(-1)}”的排名比，“${hs[0]}”升了或降了几名。升得多，说明最近相对变强。`}</p>
        <div className="mt-s"><Meta meta={data.meta} /></div>
      </section>
      <div className="mk-col"><section className="card">
        <h3>资金净流入 <span className="sub">亿元，最多和最少的行业</span></h3>
        {top.length ? <ul className="mk-flow num">{top.map((r) => <li key={r.name} className={r.net_inflow_yi < 0 ? 'd' : ''}><span>{r.name}</span><i style={{ width: `${Math.max(1, (Math.abs(r.net_inflow_yi) / fm) * 100)}%` }} /><span className={cls(r.net_inflow_yi)}>{sign(r.net_inflow_yi, 1)}</span></li>)}</ul> : <p className="muted">暂时没有资金数据。</p>}
        <p className="faint mt">按成交是主动买还是主动卖估算，是同花顺的统计口径，不等于真的多出一笔钱。</p>
      </section><Hot tick={tick} /></div>
      {open && <IndustrySheet name={open} theme={theme} onClose={() => setOpen(null)} />}
    </div>
  )
}

// ---------- 涨跌榜与热门股 ----------
const BOARDS = [['gainers', '涨得最多'], ['losers', '跌得最多'], ['turnover', '成交最大']]
function TopList({ top }) {
  const [tab, setTab] = useState('gainers')
  const [all, setAll] = useState(false)
  const n = all ? 100 : few(8, 100)
  if (!top?.gainers?.length) return null
  return (
    <section className="card mt">
      <div className="row mk-boards-pick"><h3>涨跌榜</h3><Seg label="榜单" value={tab} onChange={setTab} options={BOARDS} /></div>
      <div className="mk-boards">{BOARDS.map(([k, t]) => (
        <div key={k} data-on={tab === k}><h3>{t}</h3>
          <div className="scroll"><table className="t num"><thead><tr><th>股票</th><th className="r">现价</th><th className="r">涨跌幅</th><th className="r">成交额</th></tr></thead>
            <tbody>{(top[k] || []).slice(0, n).map((r) => <tr key={r.symbol}><td><a href={to('stock', r.symbol)}>{tidy(r.name)} <span className="faint">{r.symbol}</span></a></td><td className="r">{fmt(r.price)}</td><td className="r"><Pct value={r.pct_chg} size={13} /></td><td className="r">{money(r.amount)}</td></tr>)}</tbody></table></div></div>))}</div>
      {top.gainers.length > n && <button className="btn sm mt-s" onClick={() => setAll(true)}>再看 {top.gainers.length - n} 只</button>}
    </section>
  )
}

function Hot({ tick }) {
  const { data, error, reload } = useApi('/market/hot', [tick], { live: true })
  const [all, setAll] = useState(false)
  const rows = data?.data || []
  const num = (v) => { const x = parseFloat(v); return Number.isNaN(x) ? null : x }
  const find = async (name) => { // 有的榜单只给名字，点的时候再查代码
    try { const r = await api('/search?q=' + encodeURIComponent(tidy(name))); r.data?.[0] ? go('stock', r.data[0].symbol) : toast(`没找到“${tidy(name)}”的代码`, 'err') } catch (e) { toast(e.message, 'err') }
  }
  const body = (r, i) => <><span className="faint">{r.rank || i + 1}</span><b>{tidy(r.name)}</b><Pct value={num(r.pct_chg)} size={13} /></>
  return (
    <section className="card">
      <h3>大家在搜什么 <span className="sub">热度高只说明关注的人多</span></h3>
      {!rows.length ? (error ? <ErrorBox error={error} onRetry={reload} /> : !data || data.meta?.extra?.refreshing ? <Skeleton rows={6} height={34} /> : <p className="muted">热门榜暂时取不到，过几分钟再看。</p>)
        : <ul className="mk-hotlist num">{rows.slice(0, all ? 60 : few(8, 12)).map((r, i) => <li key={i}>{r.symbol ? <a href={to('stock', r.symbol)}>{body(r, i)}</a> : <button onClick={() => find(r.name)}>{body(r, i)}</button>}</li>)}</ul>}
      {!all && rows.length > few(8, 12) && <button className="btn sm mt-s" onClick={() => setAll(true)}>再看 {Math.min(60, rows.length) - few(8, 12)} 只</button>}
      <div className="mt"><Meta meta={data?.meta?.source ? data.meta : null} /></div>
    </section>
  )
}

export default function Dashboard({ theme }) {
  useTitle('市场总览')
  const [tick, setTick] = useState(0) // 点“刷新”时，页面上每一块都重新取
  const { data, error, loading, reload } = useApi('/market/overview', [tick], { live: true })
  const trading = useTrading()
  usePolling(trading, reload, 60)
  const s = data?.sentiment, ready = s && s.up != null, busy = data?.refreshing || data?.meta?.extra?.refreshing
  return (
    <div className="mk-page">
      {!ready ? (error ? <ErrorBox error={error} onRetry={reload} /> : !data || busy ? <><Loading text="正在取全市场行情，第一次约 10 秒…" /><Skeleton rows={1} height={280} /></> : <ErrorBox error={data.errors?.join('；') || s?.error || '行情暂时取不到'} onRetry={reload} />) : (
        <div className="mk-top">
          <Hero d={data} loading={loading} reload={() => setTick(tick + 1)} />
          <section className="card"><h3>涨跌幅分布 <span className="sub">每一档有多少只</span></h3><Distribution rows={s.distribution} /><div className="mt-s"><Meta meta={data.meta.spot} /></div></section>
        </div>)}
      <Indices trading={trading} tick={tick} />
      {data && <>
        {ready && data.errors?.length > 0 && <div className="notice mt">{data.errors.join('；')}</div>}
        <div className="mk-two"><div className="mk-col">{s && !s.error && <Mood s={s} />}{data.hot_industries?.length > 0 && <HotIndustries list={data.hot_industries} rows={data.ladder || []} />}</div>
          <Ladder rows={data.ladder || []} total={s?.limit_up} meta={data.meta?.pools} busy={busy} /></div></>}
      <Industries theme={theme} trading={trading} tick={tick} />
      {data && <TopList top={data.top} />}
      <Disclaimer />
    </div>
  )
}
