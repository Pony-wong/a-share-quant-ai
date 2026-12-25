import { useEffect, useMemo, useRef, useState } from 'react'
import { ArrowDown, ArrowUp, ChevronDown, Download, ListFilter, Plus, Star, X } from 'lucide-react'
import { api, del, post, waitJob, settings, to, fmt, pctRaw, cls, money, num, tidy } from '../api'
import { Empty, ErrorBox, Loading, Meta, Disclaimer, Sheet, toast, useTitle } from '../components/ui'
import './market.css'

const SCALE = { total_mv: 1e8, float_mv: 1e8, amount: 1e8, main_net_inflow: 1e4, volume: 1e4 }
const UNIT = { total_mv: '亿', float_mv: '亿', amount: '亿', main_net_inflow: '万', volume: '万股', pe_ttm: '倍', pb: '倍', volume_ratio: '倍', ocf_to_eps: '倍', ocf_ps: '元', price: '元', change: '元', lot_cost: '元', high_52w: '元', low_52w: '元',
  chg_5d: '%', chg_20d: '%', chg_60d: '%', chg_ytd: '%', pct_chg: '%', turnover_rate: '%', amplitude: '%', roe: '%', roa: '%', revenue_yoy: '%', profit_yoy: '%', debt_ratio: '%', gross_margin: '%', dividend_yield: '%', payout_ratio: '%', range_52w: '%' }
const EXTRA = { float_mv: '流通市值', amplitude: '振幅', price: '股价', lot_cost: '买一手的钱', chg_ytd: '今年涨跌幅' }
const OPS = { '>': '大于', '>=': '至少', '<': '小于', '<=': '最多', between: '介于' }
const GROUPS = ['估值', '规模', '趋势', '成交量', '资金', '分红', '波动', '基本面']
const plain = (s) => s.replace(/\s*\(%\)$/, '')
const store = { get: (k) => { try { return localStorage.getItem(k) } catch { return null } }, set: (k, v) => { try { localStorage.setItem(k, v) } catch { /* 无痕窗口 */ } } }
const NO_TECH = { ma_bull: false, macd_above: false, above_ma20: false, rsi_min: '', rsi_max: '', top_k: 30 }
const techOn = (t) => t.ma_bull || t.macd_above || t.above_ma20 || t.rsi_min !== '' || t.rsi_max !== ''

/** 数字框：能清空、能打负号，离开时才写回去；存的是原始单位，显示的是“亿 / 万 / %”。 */
function Num({ value, scale = 1, onChange, ...rest }) {
  const shown = value === null || value === undefined || value === '' ? '' : String(+(value / scale).toFixed(4))
  const [text, setText] = useState(shown)
  useEffect(() => { if (text === '' || Number(text) !== Number(shown)) setText(shown) }, [shown])
  return <input className="input num" type="number" step="any" inputMode="decimal" value={text} onChange={(e) => { setText(e.target.value); if (e.target.value !== '' && !Number.isNaN(+e.target.value)) onChange(+e.target.value * scale) }} onBlur={() => text === '' && setText(shown)} {...rest} />
}

// ---------- 结果表的列 ----------
const COLS = [
  ['score', '得分', (r) => <b>{fmt(r.score)}</b>, '按左边的权重算出来的相对分数，只能和同一次结果比'],
  ['price', '现价', (r) => fmt(r.price)], ['pct_chg', '涨跌幅', (r) => pctRaw(r.pct_chg), null, true], ['lot_cost', '买一手', (r) => (r.lot_cost != null ? num(Math.round(r.lot_cost)) : '—'), '买最少一手大约要多少元，不含手续费'],
  ['pe_ttm', '市盈率', (r) => (r.pe_ttm < 0 ? '亏损' : fmt(r.pe_ttm, 1))], ['pb', '市净率', (r) => fmt(r.pb)], ['dividend_yield', '股息率', (r) => (r.dividend_yield > 0 ? fmt(r.dividend_yield) + '%' : '—')], ['total_mv', '总市值', (r) => money(r.total_mv)],
  ['turnover_rate', '换手率', (r) => fmt(r.turnover_rate) + '%'], ['chg_20d', '20 日', (r) => pctRaw(r.chg_20d), null, true], ['chg_60d', '60 日', (r) => pctRaw(r.chg_60d), null, true], ['amount', '成交额', (r) => money(r.amount)],
  ['roe', 'ROE %', (r) => fmt(r.roe, 1)], ['roa', 'ROA %', (r) => fmt(r.roa, 1)], ['revenue_yoy', '营收同比 %', (r) => fmt(r.revenue_yoy, 1), null, true], ['profit_yoy', '净利同比 %', (r) => fmt(r.profit_yoy, 1), null, true], ['debt_ratio', '负债率 %', (r) => fmt(r.debt_ratio, 1)], ['ocf_to_eps', '现金 / 每股收益', (r) => fmt(r.ocf_to_eps, 2)],
]
const TECH_COLS = [['rsi14', 'RSI14', (r) => fmt(r.tech?.rsi14, 1)], ['ma', '均线状态', (r) => (r.tech?.ma_bull ? '多头排列' : r.tech?.above_ma20 ? '在 MA20 上方' : '在 MA20 下方')]]

/** 带交易所后缀的代码：000001 直接写进表格会被 Excel 当成数字 1。 */
const exchange = (c) => c + (/^(4|8|92)/.test(c) ? '.BJ' : /^[69]/.test(c) ? '.SH' : '.SZ')

/** 导出成 Excel、Numbers 都能直接打开的表格文件。 */
const CSV_HEAD = { price: '现价（元）', pct_chg: '涨跌幅 %', lot_cost: '买一手（元）', dividend_yield: '股息率 %', total_mv: '总市值（元）', turnover_rate: '换手率 %', chg_20d: '20 日涨跌 %', chg_60d: '60 日涨跌 %', amount: '成交额（元）' }
function exportCsv(rows, tech) {
  const cols = [['symbol', '代码'], ['name', '名称'], ...COLS.map(([k, t]) => [k, CSV_HEAD[k] || t])]
  const cell = (v) => { const s = v === null || v === undefined ? '' : typeof v === 'number' ? String(+v.toFixed(4)) : String(v); return /[",\n]/.test(s) || /^[=+@]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s }
  const head = [...cols.map((c) => c[1]), ...(tech ? ['RSI14', '均线状态'] : [])]
  const body = rows.map((r) => [...cols.map(([k]) => (k === 'symbol' ? exchange(r.symbol) : k === 'name' ? tidy(r.name) : r[k])), ...(tech ? [r.tech?.rsi14, TECH_COLS[1][2](r)] : [])].map(cell).join(','))
  const url = URL.createObjectURL(new Blob(['\ufeff' + [head.join(','), ...body].join('\r\n')], { type: 'text/csv;charset=utf-8' }))
  const a = Object.assign(document.createElement('a'), { href: url, download: `选股结果-${new Date().toLocaleDateString('sv')}.csv` })
  a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export default function Screener() {
  useTitle('多因子选股')
  const [meta, setMeta] = useState(null)
  const [metaErr, setMetaErr] = useState(null)
  const [preset, setPreset] = useState('value')
  const [filters, setFilters] = useState([])
  const [weights, setWeights] = useState([])   // [[因子, 权重], …]
  const [opts, setOptsRaw] = useState({ exclude_st: true, exclude_bj: false, main_board_only: store.get('asq-main-board') !== '0', max_lot_cost: null, top: 50 })
  const [tech, setTech] = useState(NO_TECH)
  const [res, setRes] = useState(null)
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(false)
  const [prog, setProg] = useState(null)
  const [fundBusy, setFundBusy] = useState(false)
  const [watched, setWatched] = useState(new Set())
  const [ask, setAsk] = useState(null)
  const [open, setOpen] = useState(false)       // 手机上条件区是否展开
  const [sort, setSort] = useState(['score', false])
  const last = useRef('')                       // 上一次选股用的条件，用来提示“条件改过了”
  const seq = useRef(0)
  const result = useRef(null)
  const budget = settings.use()?.budget
  const setOpts = (o) => { store.set('asq-main-board', o.main_board_only ? '1' : '0'); setOptsRaw(o) }

  // 后端只在“列出前几名”里做第二轮检查，所以开了第二轮时按要检查的只数去取，显示时再截到要列的只数
  // “介于”的两个数填反了也照样能用
  const request = (f, w, o, t) => ({ filters: f.map((x) => (Array.isArray(x.value) ? { ...x, value: [...x.value].sort((a, b) => a - b) } : x)), weights: Object.fromEntries(w), ...o, top: techOn(t) ? Math.max(o.top, t.top_k) : o.top, tech: { ...t, rsi_min: t.rsi_min === '' ? null : +t.rsi_min, rsi_max: t.rsi_max === '' ? null : +t.rsi_max } })
  const now = JSON.stringify(request(filters, weights, opts, tech))
  const run = async (body = JSON.parse(now), show = false) => {
    const id = ++seq.current
    setBusy(true); setErr(null); setProg(null); last.current = JSON.stringify(body)
    try {
      const r = await post('/screener/run', body)
      const out = r.job_id ? await waitJob(r.job_id, (p) => id === seq.current && setProg(p)) : r
      if (id === seq.current) { setRes(out); setSort(['score', false]); setOpen(false); if (show && window.innerWidth <= 1020) setTimeout(() => result.current?.scrollIntoView({ block: 'start' }), 0) }
    } catch (e) { if (id === seq.current) { setErr(e.message); setRes(null) } }
    if (id === seq.current) setBusy(false)
  }
  /** 换预设就直接出结果；开着“日线再筛一遍”时比较慢，等点按钮再跑。 */
  const apply = (m, k) => {
    const p = m.presets[k], f = p.filters.map((x) => ({ ...x })), w = Object.entries(p.weights)
    setPreset(k); setFilters(f); setWeights(w)
    if (!techOn(tech)) run(request(f, w, opts, tech))
  }
  const loadMeta = () => { setMetaErr(null); api('/screener/meta').then((m) => { setMeta(m); apply(m, m.presets.value ? 'value' : Object.keys(m.presets)[0]) }).catch((e) => setMetaErr(e.message)) }
  useEffect(() => { loadMeta(); api('/watchlist').then((w) => setWatched(new Set(w.data.map((r) => r.symbol)))).catch(() => {}); return () => { seq.current++ } }, [])

  const refreshFund = async () => {
    setFundBusy(true)
    try { const { job_id } = await post('/screener/fundamentals/refresh', {}); await waitJob(job_id); setMeta(await api('/screener/meta')); toast('基本面数据已更新') } catch (e) { toast(e.message, 'err') }
    setFundBusy(false)
  }
  const addAll = async (codes) => {
    setAsk(null)
    try {
      const r = await post('/watchlist/batch', { symbols: codes })
      setWatched(new Set([...watched, ...r.added.map((a) => a.symbol), ...r.existing.map((a) => a.symbol)]))
      toast(`已关注 ${r.added.length} 只` + (r.unresolved.length ? `，${r.unresolved.length} 只没认出来` : ''))
    } catch (e) { toast(e.message, 'err') }
  }
  /** 先把星星点亮，再去存；存失败就变回来。上一次还没存完时不重复提交。 */
  const saving = useRef(new Set())
  const flip = async ({ symbol, name }) => {
    if (saving.current.has(symbol)) return
    const on = watched.has(symbol)
    const mark = (add) => setWatched((w) => { const n = new Set(w); add ? n.add(symbol) : n.delete(symbol); return n })
    saving.current.add(symbol); mark(!on)
    try { await (on ? del('/watchlist/' + symbol) : post('/watchlist', { symbol })); toast(on ? `不再关注${tidy(name)}` : `已关注${tidy(name)}`) } catch (e) { mark(on); toast(e.message, 'err') }
    saving.current.delete(symbol)
  }
  const hasTech = !!res?.rows[0]?.tech
  const rank = new Map((res?.rows || []).map((r, i) => [r.symbol, i + 1])) // 按得分排的名次，换别的列排序时也看得到
  const list = !res ? [] : res.tech_note ? res.rows.slice(0, opts.top || 50) : res.rows
  const rows = useMemo(() => {
    const [k, asc] = sort, v = (r) => (k === 'rsi14' ? r.tech?.rsi14 : r[k])
    return [...list].sort((a, b) => { const x = v(a), y = v(b); return x == null ? 1 : y == null ? -1 : asc ? x - y : y - x })
  }, [res, sort, list.length])

  if (metaErr) return <ErrorBox error={metaErr} onRetry={loadMeta} />
  if (!meta) return <Loading />
  const F = meta.factors
  const fields = Object.entries({ ...Object.fromEntries(Object.entries(F).map(([k, f]) => [k, plain(f.name)])), ...EXTRA })
  const name = (k) => plain(F[k]?.name || EXTRA[k] || k)
  const setF = (i, patch) => setFilters(filters.map((f, j) => (j === i ? { ...f, ...patch } : f)))
  const setOp = (i, op) => { const v = filters[i].value; setF(i, { op, value: op === 'between' ? (Array.isArray(v) ? v : [0, v]) : Array.isArray(v) ? v[1] : v }) }
  const total = weights.reduce((a, [, w]) => a + Math.abs(w), 0) || 1
  const rest = Object.keys(F).filter((k) => !weights.some(([w]) => w === k))
  const dirty = !!last.current && last.current !== now
  const p0 = meta.presets[preset], asIs = !!p0 && JSON.stringify([filters, weights]) === JSON.stringify([p0.filters, Object.entries(p0.weights)]) // 预设有没有被改动
  const todo = res ? list.filter((r) => !watched.has(r.symbol)).map((r) => r.symbol) : []
  const fund = meta.fundamentals
  const usesFund = [...filters.map((f) => f.field), ...weights.map(([k]) => k)].some((k) => F[k]?.group === '基本面')
  const head = (k, t, title) => <th key={k} className="r" aria-sort={sort[0] === k ? (sort[1] ? 'ascending' : 'descending') : undefined}><button className="mk-sort" data-on={sort[0] === k} title={title || undefined} onClick={() => setSort([k, sort[0] === k ? !sort[1] : false])}>{t}{sort[0] === k && (sort[1] ? <ArrowUp size={13} aria-hidden /> : <ArrowDown size={13} aria-hidden />)}</button></th>
  return (
    <div className="mk-page">
      <h1 className="sr">多因子选股</h1>
      <div className="mk-screen">
        <form className="card mk-form" data-open={open} onSubmit={(e) => { e.preventDefault(); run(undefined, true) }}>
          <button type="button" className="mk-fold" aria-expanded={open} onClick={() => setOpen(!open)}><span>条件：{p0 ? p0.name + (asIs ? '' : '（改过）') : '自己定的'}，{filters.length} 个筛选，{weights.length} 个因子</span><ChevronDown size={20} aria-hidden style={{ rotate: open ? '180deg' : '0deg' }} /></button>
          <div className="mk-form-body">
            <fieldset><legend>从一套现成的开始</legend><p className="faint">选了就直接出结果，下面还能改。</p>
              <div className="mk-presets">{Object.entries(meta.presets).map(([k, p]) => <button type="button" key={k} className={'btn sm' + (preset === k && asIs ? ' on' : '')} aria-pressed={preset === k && asIs} onClick={() => apply(meta, k)}>{p.name}</button>)}</div></fieldset>
            <fieldset><legend>必须满足</legend><p className="faint">不满足任何一条就排除。</p>
              {filters.map((f, i) => {
                const s = SCALE[f.field] || 1
                return (
                  <div className="mk-cond" key={i}>
                    <select className="input" aria-label="筛选什么" value={f.field} onChange={(e) => setF(i, { field: e.target.value, value: f.op === 'between' ? [0, 0] : 0 })}>{fields.map(([k, t]) => <option key={k} value={k}>{t}</option>)}</select>
                    <select className="input" aria-label="怎么比较" value={f.op} onChange={(e) => setOp(i, e.target.value)}>{meta.ops.map((o) => <option key={o} value={o}>{OPS[o] || o}</option>)}</select>
                    <span>{f.op === 'between' ? <><Num aria-label={name(f.field) + '最小'} value={f.value[0]} scale={s} onChange={(v) => setF(i, { value: [v, f.value[1]] })} /><small>到</small><Num aria-label={name(f.field) + '最大'} value={f.value[1]} scale={s} onChange={(v) => setF(i, { value: [f.value[0], v] })} /></>
                      : <Num aria-label={name(f.field) + '的数值'} value={f.value} scale={s} onChange={(v) => setF(i, { value: v })} />}{UNIT[f.field] && <small>{UNIT[f.field]}</small>}</span>
                    <button type="button" className="mk-x" aria-label={`去掉“${name(f.field)}”这个条件`} onClick={() => setFilters(filters.filter((_, j) => j !== i))}><X size={17} /></button>
                  </div>)
              })}
              <button type="button" className="btn sm" onClick={() => setFilters([...filters, { field: 'pe_ttm', op: 'between', value: [0, 30] }])}><Plus size={15} aria-hidden />加一个条件</button>
            </fieldset>
            <fieldset><legend>按这些打分排名</legend><p className="faint">权重越大越重要，设成负数就反过来排。</p>
              {weights.map(([k, w], i) => (
                <div className="mk-weight" key={k}><label htmlFor={'w-' + k} title={F[k]?.desc}>{name(k)}<small>{F[k]?.direction > 0 ? '越大越好' : '越小越好'}</small></label>
                  <Num id={'w-' + k} value={w} onChange={(v) => setWeights(weights.map((x, j) => (j === i ? [k, v] : x)))} /><span className="faint num" title="占总权重的比例">{Math.round((Math.abs(w) / total) * 100)}%</span>
                  <button type="button" className="mk-x" aria-label={`不用“${name(k)}”打分`} onClick={() => setWeights(weights.filter((_, j) => j !== i))}><X size={17} /></button></div>))}
              {rest.length > 0 && <select className="input mt-s" aria-label="加一个打分因子" value="" onChange={(e) => e.target.value && setWeights([...weights, [e.target.value, 1]])}><option value="">加一个打分因子…</option>{GROUPS.map((g) => { const ks = rest.filter((k) => F[k].group === g); return ks.length > 0 && <optgroup key={g} label={g}>{ks.map((k) => <option key={k} value={k}>{name(k)}（{F[k].direction > 0 ? '越大越好' : '越小越好'}）</option>)}</optgroup> })}</select>}
              <details className="mk-more"><summary>每个因子是什么意思</summary>{weights.map(([k]) => <p key={k}><b>{name(k)}：</b>{F[k]?.desc || '当天的涨跌幅度。'}</p>)}<p>先把最极端的 1% 压到边上，再换算成“比平均高多少”，最后按权重加起来。</p></details>
            </fieldset>
            <fieldset><legend>范围</legend>
              <div className="mk-opts mt-s">
                <label className="check" title="创业板、科创板、北交所要求 24 个月交易经验和资产门槛，沪深主板没有门槛"><input type="checkbox" checked={opts.main_board_only} onChange={(e) => setOpts({ ...opts, main_board_only: e.target.checked })} />只看沪深主板（刚开户就能买）</label>
                <label className="check"><input type="checkbox" checked={opts.exclude_st} onChange={(e) => setOpts({ ...opts, exclude_st: e.target.checked })} />去掉 ST 和退市股</label>
                <label className="check"><input type="checkbox" checked={opts.exclude_bj} onChange={(e) => setOpts({ ...opts, exclude_bj: e.target.checked })} />去掉北交所</label>
                <div className="mk-inline"><label htmlFor="mk-lot">买一手最多花</label><input id="mk-lot" className="input num" style={{ width: 96 }} type="number" min="1" inputMode="numeric" placeholder="不限" value={opts.max_lot_cost ?? ''} onChange={(e) => setOpts({ ...opts, max_lot_cost: +e.target.value > 0 ? +e.target.value : null })} />元{budget > 0 && opts.max_lot_cost !== budget && <button type="button" className="link" onClick={() => setOpts({ ...opts, max_lot_cost: budget })}>用我的预算 {num(budget)} 元</button>}</div>
                <div className="mk-inline"><label htmlFor="mk-top">列出前</label><input id="mk-top" className="input num" style={{ width: 72 }} type="number" min="1" max="500" inputMode="numeric" value={opts.top || ''} onChange={(e) => setOpts({ ...opts, top: Math.min(500, Math.max(0, +e.target.value)) })} onBlur={() => !opts.top && setOpts({ ...opts, top: 50 })} />名</div>
              </div></fieldset>
            <details className="mk-more" style={{ marginTop: 24 }}><summary>用日线再筛一遍{techOn(tech) ? '（已开启）' : '（较慢）'}</summary>
              <p className="faint">对得分靠前的几十只逐只下载日线检查，没下载过的每只要几秒。</p>
              <div className="mk-opts mt-s">
                <label className="check"><input type="checkbox" checked={tech.ma_bull} onChange={(e) => setTech({ ...tech, ma_bull: e.target.checked })} />均线多头：股价 &gt; MA20 &gt; MA60</label>
                <label className="check"><input type="checkbox" checked={tech.above_ma20} onChange={(e) => setTech({ ...tech, above_ma20: e.target.checked })} />股价在 MA20 上方</label>
                <label className="check"><input type="checkbox" checked={tech.macd_above} onChange={(e) => setTech({ ...tech, macd_above: e.target.checked })} />MACD：DIF 在 DEA 上方</label>
                <div className="mk-inline">RSI14 在<input className="input num" style={{ width: 66 }} aria-label="RSI14 下限" type="number" placeholder="不限" value={tech.rsi_min} onChange={(e) => setTech({ ...tech, rsi_min: e.target.value })} />到<input className="input num" style={{ width: 66 }} aria-label="RSI14 上限" type="number" placeholder="不限" value={tech.rsi_max} onChange={(e) => setTech({ ...tech, rsi_max: e.target.value })} />之间</div>
                <div className="mk-inline"><label htmlFor="mk-k">检查得分前</label><input id="mk-k" className="input num" style={{ width: 66 }} type="number" min="1" max="60" value={tech.top_k} onChange={(e) => setTech({ ...tech, top_k: Math.min(60, +e.target.value) })} />只（最多 60）</div>
              </div></details>
            <details className="mk-more"><summary>基本面数据{fund?.ready ? `（${fund.meta.note}）` : '（还没下载）'}</summary>
              <p>{fund?.ready ? `来自${fund.meta.source}，${String(fund.meta.fetched_at).slice(0, 16).replace('T', ' ')} 下载。` : 'ROE、营收增长、负债率这些要先下载一次，约 1 到 4 分钟。'}{fund?.policy}</p>
              <button type="button" className="btn sm mt-s" disabled={fundBusy} onClick={refreshFund}>{fundBusy ? <><span className="spin" />下载中，1 到 4 分钟…</> : fund?.ready ? '重新下载' : '现在下载'}</button></details>
          </div>
          <div className="mk-form-go"><button className="btn primary" disabled={busy}>{busy ? <><span className="spin" />正在选…</> : dirty ? '按新条件选股' : '开始选股'}</button>
            {busy && prog && <span className="faint num" role="status">{prog.message}{prog.total ? `（${prog.done}/${prog.total}）` : ''}</span>}
            {!busy && usesFund && !fund?.ready && <span className="warn">这套条件要用基本面数据，先在上面下载。</span>}</div>
        </form>

        <section className="card mk-result" ref={result} aria-busy={busy}>
          {err ? <ErrorBox error={err} onRetry={() => run()} /> : !res ? (busy ? <Loading text="正在从全市场里挑选…" /> : <Empty icon={ListFilter} title="还没有结果">选一套现成的，或者定好条件后点“开始选股”。</Empty>) : <>
            <div className="mk-res-head"><h2>{res.tech_note ? `两轮筛完剩 ${res.rows.length} 只` : `${num(res.passed_filters)} 只符合条件`}{list.length < (res.tech_note ? res.rows.length : res.passed_filters) && `，列出前 ${list.length} 只`}</h2>
              {busy && <span className="spin" role="status" aria-label="更新中" />}
              {res.rows.length > 0 && <><button className="btn" onClick={() => exportCsv(rows, hasTech)}><Download size={16} aria-hidden />导出表格</button>
                <button className="btn" disabled={!todo.length} onClick={() => (todo.length > 10 ? setAsk(todo) : addAll(todo))}><Star size={16} aria-hidden />{todo.length ? `全部关注（${todo.length} 只）` : '都已关注'}</button></>}</div>
            <p className="muted" style={{ marginBottom: 10 }}>从 {num(res.universe)} 只里挑的{res.tech_note ? `，${num(res.passed_filters)} 只符合条件；${res.tech_note}` : ''}。这是现在符合条件的名单，不是接下来会涨的名单。{dirty && !busy && <b className="warn"> 条件改过了，点“按新条件选股”更新。</b>}</p>
            {res.missing_note && <div className="notice" style={{ marginBottom: 12 }}>{res.missing_note}</div>}
            {res.rows.length === 0 ? <Empty icon={ListFilter} title="一只都没有">{res.filters?.some((f) => res.missing?.includes(f.field)) ? '有一项条件现在没有数据，先把它去掉再试。' : '条件太严了。去掉一两条，或者把范围放宽一点再试。'}</Empty> : (
              <div className="scroll mk-res"><table className="t mk-pin num">
                <thead><tr><th>股票</th><th><span className="sr">关注</span></th><th className="r">名次</th>{COLS.map(([k, t, , title]) => head(k, t, title))}{hasTech && <>{head('rsi14', 'RSI14')}<th>均线状态</th></>}</tr></thead>
                <tbody>{rows.map((r) => (
                  <tr key={r.symbol}><th scope="row"><a href={to('stock', r.symbol)}>{tidy(r.name)}<small>{r.symbol}</small></a></th>
                    <td><button className="mk-star" aria-pressed={watched.has(r.symbol)} aria-label={(watched.has(r.symbol) ? '取消关注' : '关注') + tidy(r.name)} onClick={() => flip(r)}><Star size={17} fill={watched.has(r.symbol) ? 'currentColor' : 'none'} /></button></td><td className="r faint">{rank.get(r.symbol)}</td>
                    {COLS.map(([k, , show, , colored]) => <td key={k} className={'r ' + (colored ? cls(r[k]) : '')}>{show(r)}</td>)}
                    {hasTech && <><td className="r">{TECH_COLS[0][2](r)}</td><td>{TECH_COLS[1][2](r)}</td></>}</tr>))}</tbody></table></div>)}
            <div className="mt">{res.fund_note && <p className="faint">{res.fund_note.replace(/T(\d\d:\d\d):\d\d\+08:00/, ' $1')}</p>}<p className="faint">{res.warning}</p><Meta meta={res.meta} /></div>
          </>}
        </section>
      </div>
      {ask && <Sheet title={`关注这 ${ask.length} 只？`} onClose={() => setAsk(null)}><p>关注很多只以后，第一次打开自选页要逐只下载历史行情，可能要几分钟。以后可以随时取消。</p><div className="row mt"><button className="btn primary" onClick={() => addAll(ask)}>全部关注</button><button className="btn" onClick={() => setAsk(null)}>先不用</button></div></Sheet>}
      <Disclaimer />
    </div>
  )
}
