import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { Bell, ChartCandlestick, Coins, ExternalLink, FlaskConical, Percent } from 'lucide-react'
import { useApi, go, to, fmt, pct, pctRaw, cls, money, tidy } from '../api'
import { EChart, Empty, ErrorBox, FollowButton, Loading, Meta, Pct, Seg, Disclaimer, Signal, Skeleton, StockSearch, Term, baseAxis, tooltip, useTitle } from '../components/ui'
import KChart from '../components/KChart'
import './market.css'

const board = (c) => (/^(688|689)/.test(c) ? '科创板' : /^30/.test(c) ? '创业板' : /^(8|4|92)/.test(c) ? '北交所' : '主板')
const md = (iso) => `${+iso.slice(5, 7)} 月 ${+iso.slice(8, 10)} 日`

function useNarrow() {
  const q = '(max-width: 860px)'
  const [v, set] = useState(() => window.matchMedia(q).matches)
  useEffect(() => { const m = window.matchMedia(q), f = () => set(m.matches); m.addEventListener('change', f); return () => m.removeEventListener('change', f) }, [])
  return v
}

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

// ---------- 报价 ----------
/** 价格在一段区间里的位置。 */
function Range({ label, lo, hi, v }) {
  if (!(hi > lo) || !(lo > 0)) return null
  const x = Math.min(100, Math.max(0, ((v - lo) / (hi - lo)) * 100))
  return (
    <div className="mk-range num"><span>{label}</span><span>{fmt(lo)}</span>
      <div role="img" aria-label={`${label}最低 ${fmt(lo)}，最高 ${fmt(hi)}，现价在从低到高 ${x.toFixed(0)}% 的位置`}><i style={{ left: x + '%' }} /></div><span>{fmt(hi)}</span></div>
  )
}

/** 价格旁边那句“这是什么时候的价格”。 */
function priceTime(q, trading) {
  if (q.suspended) return '停牌中，这是停牌前的价格'
  if (!q.time) return ''
  const t = q.time.slice(11, 16)
  if (trading) return `盘中 ${q.time.slice(11, 19)}，价格还在变`
  return t >= '15:00' || t < '09:15' ? `${md(q.time)}收盘价` : `${md(q.time)} ${t} 的价格`
}

function Quote({ code, title, trading, onFound }) {
  const { data, error, reload } = useApi('/quote?symbols=' + code, [], { live: true })
  const watch = useApi('/watchlist')
  const q = data?.data?.[code]
  useTitle(q ? `${tidy(q.name)} ${fmt(q.price)}` : code)
  useEffect(() => { if (data) onFound(!!q) }, [data])
  usePolling(trading, reload, 15)
  if (!q && error) return <section className="card"><div className="row" style={{ marginBottom: 12 }}><h1 style={{ fontSize: 24 }}>{title || code}</h1>{title && <span className="muted num">{code}</span>}</div><ErrorBox error={error} onRetry={reload} /></section>
  if (!data) return <div className="card"><Skeleton rows={2} height={70} /></div>
  if (!q) return (
    <div className="card"><h3>没有找到代码 {code}</h3><p className="muted">可能已经退市，或者代码写错了。换一只看看：</p><div className="mt" style={{ maxWidth: 420 }}><StockSearch wide onPick={(s) => go('stock', s.symbol)} /></div></div>)
  const name = tidy(q.name)
  const at = (x) => x > 0 && Math.abs(q.price - x) < 0.005
  const limit = (v) => (v > 0 ? fmt(v) : '不限')
  const chg = (v) => <span className={cls(v)}>{pctRaw(v)}</span>
  const stats = [
    ['今开', q.suspended ? '—' : fmt(q.open)], ['昨收', fmt(q.prev_close)], ['涨停价', limit(q.limit_up)], ['跌停价', limit(q.limit_down)],
    ['成交量', q.suspended ? '—' : money(q.volume) + '股'], ['成交额', q.suspended ? '—' : money(q.amount) + '元', '成交额'], ['换手率', q.suspended ? '—' : fmt(q.turnover_rate) + '%', '换手率'], ['量比', q.suspended ? '—' : fmt(q.volume_ratio), '量比'], ['振幅', q.suspended ? '—' : fmt(q.amplitude) + '%'],
    ['市盈率 TTM', q.pe_ttm > 0 ? fmt(q.pe_ttm) : q.pe_ttm < 0 ? '亏损' : '—', '市盈率'], ['市净率', fmt(q.pb), '市净率'], ['股息率', q.dividend_yield > 0 ? fmt(q.dividend_yield) + '%' : '—', '股息率'], ['总市值', money(q.total_mv), '市值'], ['流通市值', money(q.float_mv)],
    ['5 日涨跌', chg(q.chg_5d)], ['20 日涨跌', chg(q.chg_20d)], ['60 日涨跌', chg(q.chg_60d)], ['今年以来', chg(q.chg_ytd)],
  ]
  return (
    <section className="card mk-head">
      <div className="mk-head-l">
        <div className="row"><h1>{name}</h1><span className="muted num">{code}</span><span className="tag"><Term>{board(code)}</Term></span>
          {/ST/.test(name) && <span className="tag t-warn"><Term word="ST 和 *ST">风险警示</Term></span>}{/退/.test(name) && <span className="tag t-warn"><Term word="退市">退市整理</Term></span>}
          {q.suspended && <span className="tag t-warn"><Term>停牌</Term></span>}{!q.suspended && at(q.limit_up) && <span className="tag t-up">涨停</span>}{!q.suspended && at(q.limit_down) && <span className="tag t-down">跌停</span>}</div>
        <div className={'mk-price num ' + cls(q.pct_chg)}><b>{fmt(q.price)}</b>{!q.suspended && <span><Pct value={q.pct_chg} size={20} /><span>{q.change > 0 ? '+' : ''}{fmt(q.change)} 元</span></span>}</div>
        <p className="faint">{priceTime(q, trading)}</p>
        {!q.suspended && <Range label="当天" lo={q.low} hi={q.high} v={q.price} />}
        <Range label="一年" lo={q.low_52w} hi={q.high_52w} v={q.price} />
        <div className="row mk-acts">
          <FollowButton symbol={code} name={name} followed={watch.data?.data?.some((r) => r.symbol === code)} onChange={() => watch.reload()} />
          <a className="btn" href={to('paper', code)}><Coins size={17} aria-hidden />模拟交易</a>
          <a className="btn" href={to('backtest', code)}><FlaskConical size={17} aria-hidden />回测</a>
          <a className="btn" href={to('predict', code)}><Percent size={17} aria-hidden />AI 预测</a>
          <a className="btn" href={to('alerts', code)}><Bell size={17} aria-hidden />设提醒</a>
        </div>
      </div>
      <div className="mk-head-r">
        <dl className="mk-facts num">{stats.map(([k, v, w]) => <div key={k}><dt>{w ? <Term word={w}>{k}</Term> : k}</dt><dd>{v}</dd></div>)}</dl>
        <Meta meta={data.meta} />
      </div>
    </section>
  )
}

// ---------- K 线 ----------
const PERIODS = [['daily', '日K'], ['weekly', '周K'], ['monthly', '月K']]
const RANGES = {
  daily: [['60', '3 个月'], ['120', '半年'], ['245', '1 年'], ['730', '3 年'], ['all', '全部']],
  weekly: [['52', '1 年'], ['156', '3 年'], ['260', '5 年'], ['all', '全部']],
  monthly: [['36', '3 年'], ['60', '5 年'], ['120', '10 年'], ['all', '全部']],
}
const ADJUST = { qfq: ['前复权', '以现在的价格为准，把过去的价格按分红送股折算，走势是连贯的'], hfq: ['后复权', '以刚上市的价格为准往后折算，适合看长期总收益'], none: ['不复权', '当时真实的成交价，分红送股那天会有一段“假的下跌”'] }
const MAIN_TEXT = {
  ma: ['均线', (u) => `把最近 5、10、20、60 ${u}的收盘价各算一个平均数，连成线。价格在线上面，说明比这段时间的平均价高。`],
  ema: ['EMA', () => '也是均线，但越近的价格分量越重，所以转弯更快，也更容易来回反复。'],
  boll: ['布林带', (u) => `中间是 20 ${u}均线，上下各隔两倍标准差。价格多数时候待在带子里；带子变宽，说明波动变大。`],
}
const SUB_TEXT = {
  macd: ['MACD', () => '比较快、慢两条均线的距离。柱子是红的，说明短期比前一阵强；绿的，比前一阵弱。它总是慢半拍。'],
  kdj: ['KDJ', (u) => `收盘价在最近 9 ${u}高低点之间的位置。80 以上叫超买，20 以下叫超卖，但强势股可以一直超买。`],
  rsi: ['RSI', () => '最近的涨跌里，上涨占多少。70 以上偏热，30 以下偏冷，不代表马上会反转。'],
  atr: ['ATR', (u) => `最近 14 ${u}里，平均每${u === '天' ? '天' : u === '周' ? '周' : '月'}波动多少元。只说明波动大小，不说明方向。`],
  obv: ['OBV', () => '上涨那天加上成交量，下跌那天减去。用来看成交量和价格是不是往同一个方向走。'],
}

function Chart({ code, theme, trading }) {
  const narrow = useNarrow()
  const [period, setPeriodRaw] = useState('daily')
  const [adjust, setAdjust] = useState('qfq')
  const [overlay, setOverlay] = useState('ma')
  const [sub, setSub] = useState('macd')
  const [markers, setMarkers] = useState(true)
  const [range, setRange] = useState(narrow ? '60' : '245')
  const setPeriod = (p) => { setPeriodRaw(p); setRange(p === 'daily' ? (narrow ? '60' : '245') : p === 'weekly' ? (narrow ? '52' : '156') : narrow ? '60' : 'all') }
  const [full, setFull] = useState(false) // 点“全部”才取完整历史，平时只取最近 1500 根
  useEffect(() => { if (range === 'all') setFull(true) }, [range])
  const res = useApi(`/kline/${code}?period=${period}&adjust=${adjust}${full ? '&limit=12000' : ''}`)
  const { error, loading, reload } = res
  usePolling(trading, reload, 60)
  const kept = useRef(null) // 盘中自动更新偶尔失败时，继续显示上一次的图
  if (res.data) kept.current = res.data
  const old = kept.current?.data, data = res.data || (old?.symbol === code && old.period === period && old.adjust === adjust ? kept.current : null)
  const d = data?.data
  const fallback = data?.meta?.note?.includes('退回不复权')
  const unit = { daily: '天', weekly: '周', monthly: '个月' }[period]
  return (
    <section className="card mt mk-chart">
      <div className="mk-tools">
        <Seg label="K 线周期" value={period} onChange={setPeriod} options={PERIODS} />
        <div className="mk-tool"><span>主图</span><Seg label="主图指标" value={overlay} onChange={setOverlay} options={[['ma', '均线'], ['ema', 'EMA'], ['boll', '布林带'], ['none', '不画']]} /></div>
        <div className="mk-tool"><span>副图</span><Seg label="副图指标" value={sub} onChange={setSub} options={[['macd', 'MACD'], ['kdj', 'KDJ'], ['rsi', 'RSI'], ['atr', 'ATR'], ['obv', 'OBV']]} /></div>
        <div className="mk-tool mk-adj"><span><Term word="除权">复权</Term></span><select className="input" aria-label="复权方式" value={adjust} onChange={(e) => setAdjust(e.target.value)}>{Object.entries(ADJUST).map(([k, [t]]) => <option key={k} value={k}>{t}</option>)}</select></div>
        {period === 'daily' && <label className="check"><input type="checkbox" checked={markers} onChange={(e) => setMarkers(e.target.checked)} />标出条件触发</label>}
        {loading && d && <span className="spin" role="status" aria-label="更新中" />}
      </div>
      {error && !d ? <ErrorBox error={error} onRetry={reload} /> : !d ? <><Loading text="正在取 K 线。第一次看这只股票要下载全部历史，一般 5 到 20 秒，数据源忙时会更久" /><div className="sk" style={{ height: narrow ? 380 : 540 }} /></> : (
        <>
          {fallback && adjust !== 'none' && <div className="notice">复权数据这次没取到，图上是<b>不复权</b>价格：分红送股那天会出现一段假的下跌。过一阵再打开通常就好了。</div>}
          <KChart data={d} overlay={overlay} sub={sub} showMarkers={markers && period === 'daily'} theme={theme} height={narrow ? 500 : 640} compact={narrow} range={range} onRange={setRange} label={code} raw={fallback || adjust === 'none'}>
            <Seg label="看多长时间" value={range} onChange={setRange} options={RANGES[period]} />
          </KChart>
          <div className="mk-hints">
            {MAIN_TEXT[overlay] && <p><b><Term>{MAIN_TEXT[overlay][0]}</Term></b>{MAIN_TEXT[overlay][1](unit)}</p>}
            <p><b><Term>{SUB_TEXT[sub][0]}</Term></b>{SUB_TEXT[sub][1](unit)}</p>
            <p><b>{ADJUST[fallback ? 'none' : adjust][0]}</b>{ADJUST[fallback ? 'none' : adjust][1]}。</p>
            {markers && period === 'daily' && <p><b>三角标记</b>▲ 那天有偏多的条件触发，▼ 有偏空的。只是条件成立，不是买卖点；准不准看下面的“规则历史表现”。</p>}
            <p><b>怎么移动</b>{narrow ? '在图上左右滑，看更早的；两根手指张开或捏合，放大缩小。' : '在图上左右拖，看更早的；按住 Ctrl 或 ⌘ 再滚动，放大缩小。'}</p>
          </div>
          <Meta meta={data.meta} />
        </>
      )}
    </section>
  )
}

// ---------- 买卖信号 ----------
const KIND = { buy: '偏多', sell: '偏空', risk: '风险', trend: '趋势' }

function History({ h }) {
  return (
    <div className="scroll"><table className="t mk-hist mk-pin num">
      <thead><tr><th>触发后持有</th><th className="r">出现过</th><th className="r">其中上涨</th><th className="r">平均涨跌</th><th className="r">平时上涨</th><th className="r">平时平均</th><th>和平时比</th></tr></thead>
      <tbody>{['5', '10', '20'].map((k) => {
        const s = h.by_horizon[k]?.signal, b = h.by_horizon[k]?.baseline
        if (!s?.n) return <tr key={k}><th scope="row">{k} 天</th><td colSpan={6} className="faint">历史上没有出现过</td></tr>
        return (
          <tr key={k}><th scope="row">{k} 天</th><td className="r">{s.n} 次<span className="faint">（不重叠 {s.n_independent ?? '—'}）</span></td>
            <td className="r"><b>{pct(s.win_rate, 0, false)}</b> <span className="faint">{pct(s.win_ci?.[0], 0, false)}–{pct(s.win_ci?.[1], 0, false)}</span></td>
            <td className={'r ' + cls(s.mean)}>{pct(s.mean)}</td><td className="r">{pct(b.win_rate, 0, false)}</td><td className="r">{pct(b.mean)}</td>
            <td>{s.significant ? <b>差别明显</b> : <span className="muted">看不出差别</span>}</td></tr>)
      })}</tbody>
    </table></div>
  )
}

function Signals({ code }) {
  const { data, error, loading, reload } = useApi('/stock/' + code + '/signals')
  if (loading) return <Loading text="正在算信号和它们过去的表现…" />
  if (error) return <ErrorBox error={error} onRetry={reload} />
  const d = data.data
  if (d.error) return <div className="notice">{d.error}</div>
  const x = Math.min(100, Math.max(0, ((d.score + 4) / 8) * 100))
  return (
    <div className="mk-sig">
      <div className="mk-verdict">
        <div><p className="faint">按 {md(d.date)}收盘数据</p><h3>{d.decision}</h3><p className="muted">{d.decision_note}。</p></div>
        <div className="mk-scale" role="img" aria-label={`综合得分 ${fmt(d.score)}，1.5 以上算偏多，负 1.5 以下算偏空`}>
          <em style={{ left: x + '%' }}>{fmt(d.score)}</em><i style={{ left: x + '%' }} />
          <div style={{ gridTemplateColumns: '2.5fr 3fr 2.5fr' }}><span className={d.score <= -1.5 ? 'on' : ''}>偏空</span><span className={Math.abs(d.score) < 1.5 ? 'on' : ''}>没有明显方向</span><span className={d.score >= 1.5 ? 'on' : ''}>偏多</span></div>
        </div>
      </div>
      <h4>最近 3 个交易日触发了什么</h4>
      {d.active.length === 0 && <p className="muted">没有规则触发。</p>}
      {d.active.map((a) => (
        <article key={a.id}>
          <div className="row"><Signal kind={a.kind}>{KIND[a.kind]}</Signal><b>{a.name}</b><span className="faint num">{a.date?.slice(5)} 触发，权重 {a.weight}</span></div>
          <p>{a.reason}。<span className="faint">规则：{a.logic}</span></p>
          {a.history && <History h={a.history} />}
        </article>
      ))}
      <h4>要留意的风险</h4>
      {d.risks.length === 0 ? <p className="muted">没有触发风险规则。这不等于没有风险。</p> : <ul className="mk-risks">{d.risks.map((r, i) => <li key={i}><Signal kind="risk">{r.name}</Signal>{r.reason}</li>)}</ul>}
      <details className="mk-more"><summary>这些数字怎么来的</summary>
        <p>“其中上涨”是这只股票历史上每次触发后，下一个交易日开盘买入、持有到期的结果，后面的范围是 95% 置信区间。“平时”是随便哪天买入的平均结果。两者差不多，说明这个信号没提供什么信息。</p>
        <p>{d.method}</p><p>{d.caveat} {data.note_adjust}</p></details>
      <Meta meta={data.meta} />
    </div>
  )
}

function RuleStats({ code }) {
  const { data, error, loading, reload } = useApi('/stock/' + code + '/rule-stats')
  const [h, setH] = useState('10')
  if (loading) return <Loading text="正在逐条统计历史…" />
  if (error) return <ErrorBox error={error} onRetry={reload} />
  const sig = data.data.filter((r) => r.by_horizon[h].signal.significant).length
  return (
    <div>
      <div className="row"><span>触发后持有</span><Seg label="持有天数" value={h} onChange={setH} options={[['5', '5 天'], ['10', '10 天'], ['20', '20 天']]} />
        <span className="muted">{data.data.length} 条规则里，{sig ? `${sig} 条和“随便哪天买”有明显差别` : '没有一条和“随便哪天买”有明显差别'}。</span></div>
      <div className="scroll mt mk-tall"><table className="t mk-pin num">
        <thead><tr><th>规则</th><th>类型</th><th className="r">触发次数</th><th className="r">不重叠</th><th className="r">其中上涨</th><th className="r">95% 区间</th><th className="r">平均涨跌</th><th className="r">中位数</th><th className="r">平时上涨</th><th className="r">平时平均</th><th className="r">差异 t 值</th><th>差别明显吗</th><th>怎么算触发</th></tr></thead>
        <tbody>{data.data.map((r) => {
          const s = r.by_horizon[h].signal, b = r.by_horizon[h].baseline
          return (<tr key={r.id}><th scope="row">{r.name}</th><td><Signal kind={r.kind}>{KIND[r.kind]}</Signal></td>
            <td className="r">{s.n || 0}</td><td className="r">{s.n_independent ?? '—'}</td><td className="r">{s.n ? pct(s.win_rate, 1, false) : '—'}</td><td className="r">{s.n && s.win_ci ? `${pct(s.win_ci[0], 0, false)}–${pct(s.win_ci[1], 0, false)}` : '—'}</td>
            <td className={'r ' + cls(s.mean)}>{s.n ? pct(s.mean) : '—'}</td><td className={'r ' + cls(s.median)}>{s.n ? pct(s.median) : '—'}</td>
            <td className="r">{pct(b.win_rate, 1, false)}</td><td className="r">{pct(b.mean)}</td><td className="r">{fmt(s.diff_vs_baseline_t)}</td><td>{s.n ? (s.significant ? <b>明显</b> : <span className="faint">看不出</span>) : '—'}</td><td className="muted">{r.logic}</td></tr>)
        })}</tbody></table></div>
      <details className="mk-more"><summary>怎么看这张表</summary>
        <p>“平时”是任意一个交易日买入的平均结果。只有明显好过或差过平时，规则才算提供了信息。偏空和风险类规则，看的是触发后有没有更容易跌。</p>
        <p>“不重叠”是持有期互不重叠的触发次数，区间和 t 值都按它算，避免把同一段行情重复数好几遍。{data.data.length} 条规则一起检验，即使全都没用，也大约会有 1 条碰巧显得“明显”。</p></details>
      <Meta meta={data.meta} />
    </div>
  )
}

// ---------- 财务 ----------
const report = (p) => (p?.length === 8 ? `${p.slice(0, 4)} ${{ '0331': '一季报', '0630': '半年报', '0930': '三季报', 1231: '年报' }[p.slice(4)] || p.slice(4)}` : p)

function Financials({ code, theme }) {
  const { data, error, loading, reload } = useApi('/stock/' + code + '/financials')
  const [showAll, setShowAll] = useState(false)
  const chart = useMemo(() => {
    if (!data) return null
    const d = data.data
    const rev = d.rows.find((r) => r.indicator === '营业总收入'), net = d.rows.find((r) => r.indicator === '归母净利润')
    if (!rev || !net) return null
    const ps = d.periods.slice(0, 12).reverse()
    const idx = ps.map((p) => d.periods.indexOf(p))
    return (p) => ({
      legend: { top: 0, left: 0, textStyle: { color: p.text2, fontSize: 13 }, itemWidth: 12, itemHeight: 12 }, tooltip: tooltip(p, { axisPointer: { type: 'shadow' }, valueFormatter: (v) => (v == null ? '—' : money(v) + '元') }),
      grid: { left: 4, right: 4, top: 36, bottom: 4, containLabel: true },
      xAxis: { type: 'category', data: ps.map(report), ...baseAxis(p), axisLabel: { color: p.text3, fontSize: 12, hideOverlap: true, formatter: (v) => v.replace(' ', '\n') } }, yAxis: { type: 'value', ...baseAxis(p), axisLine: { show: false }, axisLabel: { color: p.text3, fontSize: 12, formatter: (v) => +(v / 1e8).toFixed(1) + '亿' } },
      series: [
        { name: '营业总收入', type: 'bar', data: idx.map((i) => rev.values[i]), itemStyle: { color: p.s[0], borderRadius: [4, 4, 0, 0] }, barGap: '12%', barMaxWidth: 20 },
        { name: '归母净利润', type: 'bar', data: idx.map((i) => net.values[i]), itemStyle: { color: p.s[1], borderRadius: [4, 4, 0, 0] }, barMaxWidth: 20 },
      ],
    })
  }, [data])
  if (loading) return <Loading text="正在取财务报表…" />
  if (error) return <ErrorBox error={error} onRetry={reload} />
  const d = data.data
  const rows = showAll ? d.rows : d.rows.filter((r) => r.key)
  const percent = (k) => (/率/.test(k) && !/周转率|比率/.test(k)) || k === '产权比率' || k === '所得税/利润总额'
  const show = (v, k) => (v == null ? '—' : percent(k) ? fmt(v) + '%' : Math.abs(v) >= 1e6 ? money(v) : +Number(v).toFixed(3))
  return (
    <div>
      {chart && <><h4>收入和利润 <span className="faint">每根都是从年初累计到报告期末，所以一年里会越来越高</span></h4><EChart option={chart} height={250} theme={theme} label="最近 12 个报告期的营业总收入和归母净利润" /></>}
      <div className="row mt" style={{ justifyContent: 'space-between' }}><h4 style={{ margin: 0 }}>主要指标</h4><label className="check"><input type="checkbox" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} />显示全部 {d.rows.length} 项</label></div>
      <div className="scroll mt-s mk-tall"><table className="t mk-pin num"><thead><tr><th>指标</th>{d.periods.slice(0, 8).map((p) => <th key={p} className="r">{report(p)}</th>)}</tr></thead>
        <tbody>{rows.map((r) => <tr key={r.indicator}><th scope="row">{r.indicator.includes('(ROE)') ? <Term word="ROE">{r.indicator}</Term> : r.indicator}</th>{r.values.slice(0, 8).map((v, i) => <td key={i} className={'r' + (v < 0 ? ' down' : '')}>{show(v, r.indicator)}</td>)}</tr>)}</tbody></table></div>
      <p className="faint mt">{d.pit_note}</p>
      <Meta meta={data.meta} />
      <PitTable code={code} />
    </div>
  )
}

function PitTable({ code }) {
  const [on, setOn] = useState(false)
  const { data, error, loading, reload } = useApi(on ? '/stock/' + code + '/fundamentals-pit' : null, [on])
  if (!on) return <div className="mt"><button className="btn" onClick={() => setOn(true)}>看每期财报是哪天公布的</button> <span className="faint">第一次约 30 秒</span></div>
  if (error) return <div className="mt"><ErrorBox error={error} onRetry={reload} /></div>
  if (loading || !data) return <Loading text="正在按公告日对齐财报，约 30 秒…" />
  const d = data.data
  return (
    <div className="mt">
      <h4>财务时点表 <span className="faint">每期数据要到“可用日”才能拿来用，也就是公告的下一个交易日</span></h4>
      <div className="scroll mk-tall"><table className="t mk-pin num">
        <thead><tr><th>报告期</th><th>公告日</th><th>可用日</th><th>日期来源</th><th className="r">ROE %</th><th className="r">ROA %</th><th className="r">营收增长 %</th><th className="r">净利增长 %</th><th className="r">负债率 %</th><th className="r">每股经营现金流</th><th className="r" title="经营活动现金流净额 ÷ 净利润">经营现金 / 净利（倍）</th></tr></thead>
        <tbody>{d.rows.map((r) => (
          <tr key={r.period}><th scope="row">{r.period}</th><td>{r.disclosed}</td><td>{r.available_from}</td><td className={r.date_source === '实际披露日' ? 'muted' : 'warn'}>{r.date_source}</td>
            <td className="r">{fmt(r.roe)}</td><td className="r">{fmt(r.roa)}</td><td className={'r ' + cls(r.revenue_yoy)}>{fmt(r.revenue_yoy)}</td><td className={'r ' + cls(r.profit_yoy)}>{fmt(r.profit_yoy)}</td>
            <td className="r">{fmt(r.debt_ratio)}</td><td className="r">{fmt(r.ocf_ps, 3)}</td><td className="r">{fmt(r.ocf_to_profit, 2)}</td></tr>))}</tbody></table></div>
      <p className="faint mt-s">{d.note}</p><p className="faint mt-s">{d.policy}</p>
      <Meta meta={data.meta} />
    </div>
  )
}

function FundFlow({ code, theme }) {
  const { data, error, loading, reload } = useApi('/stock/' + code + '/fundflow')
  const rows = useMemo(() => (data?.data || []).slice(-60).map((r) => ({ date: String(r['日期']).slice(0, 10), v: parseFloat(r['主力净流入-净额']) })).filter((r) => !Number.isNaN(r.v)), [data])
  const opt = useMemo(() => rows.length ? (p) => ({
    tooltip: tooltip(p, { axisPointer: { type: 'shadow' }, valueFormatter: (v) => (v > 0 ? '+' : '') + money(v) + '元' }), grid: { left: 4, right: 4, top: 12, bottom: 4, containLabel: true },
    xAxis: { type: 'category', data: rows.map((r) => r.date), ...baseAxis(p), axisLabel: { color: p.text3, fontSize: 12, hideOverlap: true, formatter: (v) => v.slice(5) } },
    yAxis: { type: 'value', ...baseAxis(p), axisLine: { show: false }, axisLabel: { color: p.text3, fontSize: 12, formatter: (v) => +(v / 1e8).toFixed(1) + '亿' } },
    series: [{ name: '主力净流入', type: 'bar', barMaxWidth: 14, data: rows.map(({ v }) => ({ value: v, itemStyle: { color: v >= 0 ? p.up : p.down } })) }],
  }) : null, [rows])
  if (loading) return <Loading text="正在取资金流向…" />
  if (error) return <ErrorBox error={error} onRetry={reload} />
  if (!opt) return <p className="muted">数据源没有给出这只股票的资金流向。</p>
  const sum = (n) => rows.slice(-n).reduce((a, r) => a + r.v, 0)
  return (
    <div>
      <div className="stats">{[5, 20, 60].filter((n) => rows.length >= n).map((n) => <div className="stat" key={n}><span className="k">近 {n} 天合计</span><span className={'v ' + cls(sum(n))}>{sum(n) > 0 ? '+' : ''}{money(sum(n))}</span></div>)}</div>
      <div className="mt"><EChart option={opt} height={260} theme={theme} label="最近 60 个交易日的主力净流入" /></div>
      <p className="faint mt-s">“主力”是把单笔金额大的成交加起来，是数据源自己的划分，不代表真的是哪家机构在买卖。</p><Meta meta={data.meta} />
    </div>
  )
}

function Notices({ code }) {
  const { data, error, loading, reload } = useApi('/stock/' + code + '/notices?days=365')
  const [all, setAll] = useState(false)
  if (loading) return <Loading text="正在取公告…" />
  if (error) return <ErrorBox error={error} onRetry={reload} />
  const rows = data.data
  if (!rows.length) return <p className="muted">最近一年没有公告。</p>
  return (
    <div><ul className="mk-notices">{(all ? rows : rows.slice(0, 20)).map((n, i) => <li key={i}><span className="faint num">{n.date}</span><a href={n.url} target="_blank" rel="noreferrer">{n.title}<ExternalLink size={13} aria-label="在新窗口打开" /></a></li>)}</ul>
      {!all && rows.length > 20 && <button className="btn mt-s" onClick={() => setAll(true)}>显示最近一年全部 {rows.length} 条</button>}
      <div className="mt-s"><Meta meta={data.meta} /></div></div>
  )
}

function Profile({ code }) {
  const { data, error, loading, reload } = useApi('/stock/' + code + '/profile')
  if (loading) return <Loading text="正在取公司资料…" />
  if (error) return <ErrorBox error={error} onRetry={reload} />
  const keys = ['主营业务', '公司名称', '所属市场', '所属行业', '成立日期', '上市日期', '法人代表', '注册资金', '官方网站', '经营范围', '机构简介']
  return (
    <div><dl className="mk-profile">{keys.filter((k) => data.data[k]).map((k) => <div key={k}><dt>{k}</dt><dd>{k === '注册资金' && /^[\d.]+$/.test(data.data[k]) ? data.data[k] + ' 万元' : data.data[k]}</dd></div>)}</dl><Meta meta={data.meta} /></div>
  )
}

// ---------- 页面 ----------
const TABS = [['signals', '买卖信号', Signals], ['rules', '规则历史表现', RuleStats], ['fin', '财务报表', Financials], ['flow', '资金流向', FundFlow], ['notice', '公司公告', Notices], ['profile', '公司资料', Profile]]

function More({ code, theme }) {
  const [tab, setTab] = useState('signals')
  const seen = useRef(new Set())
  seen.current.add(tab) // 打开过的才加载，切回来不用再等
  const id = useId()
  const onKey = (e) => {
    const i = TABS.findIndex(([k]) => k === tab), n = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: TABS.length - 1 }[e.key]
    if (n === undefined) return
    e.preventDefault()
    const k = TABS[(n + TABS.length) % TABS.length][0]
    setTab(k); document.getElementById(id + k)?.focus()
  }
  return (
    <section className="card mt">
      <div className="tabs" role="tablist" aria-label="更多资料" onKeyDown={onKey}>{TABS.map(([k, t]) => <button key={k} id={id + k} role="tab" aria-selected={tab === k} aria-controls={id + k + 'p'} tabIndex={tab === k ? 0 : -1} className={tab === k ? 'on' : ''} onClick={() => setTab(k)}>{t}</button>)}</div>
      {TABS.filter(([k]) => seen.current.has(k)).map(([k, , P]) => <div key={k} id={id + k + 'p'} role="tabpanel" aria-labelledby={id + k} hidden={tab !== k}><P code={code} theme={theme} /></div>)}
    </section>
  )
}

function Pick() {
  useTitle('个股行情')
  const w = useApi('/watchlist', [], { live: true })
  const rows = w.data?.data || []
  return (
    <div className="mk-page mk-pick">
      <h1>想看哪只股票？</h1>
      <StockSearch wide autoFocus onPick={(s) => go('stock', s.symbol)} placeholder="例如 贵州茅台 或 600519" />
      <h2>我关注的</h2>
      {w.error && !rows.length ? <ErrorBox error={w.error} onRetry={w.reload} /> : !w.data ? <Skeleton rows={3} height={52} /> : rows.length === 0
        ? <Empty icon={ChartCandlestick} title="还没有关注的股票">打开一只股票，点“关注”，下次就能从这里直接进。可以先看看 <a href={to('stock', '600519')}>贵州茅台</a>、<a href={to('stock', '601899')}>紫金矿业</a>。</Empty>
        : <div className="mk-lines">{rows.map((r) => <a key={r.symbol} href={to('stock', r.symbol)}><b>{tidy(r.quote?.name || r.name)}</b><span className="faint num">{r.symbol}</span><span className="num">{fmt(r.quote?.price)}</span><Pct value={r.quote?.pct_chg} /></a>)}</div>}
    </div>
  )
}

export default function Stock({ arg, theme }) {
  const code = /^\d{6}$/.test(arg || '') ? arg : null
  // 先查本地名单（几毫秒）。名单里没有的代码要等报价确认存在，才去取 K 线和信号：
  // 拿写错的代码去问，数据源会连续报错被暂停使用，连累所有股票都取不到
  const list = useApi(code ? '/search?q=' + code : null)
  const [found, setFound] = useState(false)
  const trading = useTrading()
  const row = list.data?.data?.find((r) => r.symbol === code), show = found || !!row
  if (!code) return <Pick />
  return <div className="mk-page"><Quote code={code} title={row && tidy(row.name)} trading={trading} onFound={setFound} />{show && <><Chart code={code} theme={theme} trading={trading} /><More code={code} theme={theme} /></>}<Disclaimer /></div>
}
