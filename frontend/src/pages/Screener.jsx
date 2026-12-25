import { useEffect, useState } from 'react'
import { api, post, waitJob, fmt, pctRaw, cls, money } from '../api'
import { ErrorBox, Loading, Meta, Disclaimer } from '../components/ui'
import { go } from '../App'

const FIELD_UNITS = { total_mv: 1e8, float_mv: 1e8, amount: 1e8, main_net_inflow: 1e4 }
const UNIT_LABEL = { total_mv: '亿', float_mv: '亿', amount: '亿', main_net_inflow: '万' }

export default function Screener() {
  const [meta, setMeta] = useState(null)
  const [preset, setPreset] = useState('value')
  const [filters, setFilters] = useState([])
  const [weights, setWeights] = useState({})
  const [opts, setOptsRaw] = useState({ exclude_st: true, exclude_bj: false, main_board_only: localStorage.getItem('asq-main-board') === '1', top: 50 })
  const setOpts = (o) => { localStorage.setItem('asq-main-board', o.main_board_only ? '1' : '0'); setOptsRaw(o) }
  const [tech, setTech] = useState({ ma_bull: false, macd_above: false, above_ma20: false, rsi_min: '', rsi_max: '', top_k: 30 })
  const [res, setRes] = useState(null)
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(false)
  const [prog, setProg] = useState(null)
  const [fundBusy, setFundBusy] = useState(false)
  const [watched, setWatched] = useState(new Set())
  const [watchMsg, setWatchMsg] = useState(null)
  const loadWatched = () => api('/watchlist').then((w) => setWatched(new Set(w.data.map((r) => r.symbol)))).catch(() => {})
  useEffect(() => { loadWatched() }, [])
  const addWatch = async (codes) => {
    const todo = codes.filter((c) => !watched.has(c))
    if (!todo.length) { setWatchMsg('这些股票都已在自选中'); return }
    if (todo.length > 10 && !window.confirm(`将把 ${todo.length} 只股票加入自选。\n首次打开自选页时需要逐只下载历史行情计算信号，可能要几分钟。继续吗？`)) return
    try {
      const r = await post('/watchlist/batch', { symbols: todo })
      setWatched(new Set([...watched, ...r.added.map((a) => a.symbol), ...r.existing.map((a) => a.symbol)]))
      setWatchMsg(`⭐ 已加入自选 ${r.added.length} 只` + (r.unresolved.length ? `，${r.unresolved.length} 只未识别` : ''))
    } catch (e) { setWatchMsg('加入自选失败：' + e.message) }
  }
  useEffect(() => { api('/screener/meta').then((m) => { setMeta(m); applyPreset(m, 'value') }) }, [])
  const refreshFund = async () => {
    setFundBusy(true); setErr(null)
    try { const { job_id } = await post('/screener/fundamentals/refresh', {}); await waitJob(job_id); setMeta(await api('/screener/meta')) } catch (e) { setErr(e.message) }
    setFundBusy(false)
  }
  const applyPreset = (m, k) => {
    setPreset(k)
    const p = m.presets[k]
    setFilters(p.filters.map((f) => ({ ...f })))
    setWeights({ ...p.weights })
  }
  const run = async () => {
    setBusy(true); setErr(null); setRes(null); setProg(null)
    const t = { ...tech, rsi_min: tech.rsi_min === '' ? null : +tech.rsi_min, rsi_max: tech.rsi_max === '' ? null : +tech.rsi_max }
    try {
      const r = await post('/screener/run', { filters, weights, ...opts, tech: t })
      setRes(r.job_id ? await waitJob(r.job_id, setProg) : r)
    } catch (e) { setErr(e.message) }
    setBusy(false)
  }
  if (!meta) return <Loading />
  const F = meta.factors
  const fields = [...Object.keys(F), 'float_mv', 'amplitude'].filter((v, i, a) => a.indexOf(v) === i)
  const label = (f) => (F[f]?.name || { float_mv: '流通市值', amplitude: '振幅' }[f] || f)
  const scale = (f) => FIELD_UNITS[f] || 1
  const setF = (i, k, v) => setFilters(filters.map((f, j) => (j === i ? { ...f, [k]: v } : f)))
  return (
    <div>
      <div className="grid g2">
        <div className="card">
          <h3>① 条件筛选 <span className="sub">基于全市场实时快照</span></h3>
          <div className="row faint" style={{ marginBottom: 8, fontSize: 12.5 }}>
            {meta.fundamentals?.ready ? <span>基本面：{meta.fundamentals.meta.note}（{meta.fundamentals.meta.source}，{String(meta.fundamentals.meta.fetched_at).slice(0, 16).replace('T', ' ')}）</span> : <span className="down">基本面数据尚未下载</span>}
            <button className="btn sm" disabled={fundBusy} onClick={refreshFund}>{fundBusy ? <><span className="spin" /> 下载中（1–4 分钟）…</> : meta.fundamentals?.ready ? '重新下载基本面' : '下载基本面数据'}</button>
            <span title={meta.fundamentals?.policy}>ⓘ 基本面仅用于当前选股，不参与历史回测</span>
          </div>
          <div className="row" style={{ marginBottom: 8 }}>
            <span className="faint">预设：</span>
            {Object.entries(meta.presets).map(([k, p]) => <button key={k} className={'btn sm' + (preset === k ? ' primary' : '')} onClick={() => applyPreset(meta, k)}>{p.name}</button>)}
          </div>
          {filters.map((f, i) => (
            <div className="row" key={i} style={{ marginBottom: 6 }}>
              <select className="input" value={f.field} onChange={(e) => setF(i, 'field', e.target.value)}>{fields.map((k) => <option key={k} value={k}>{label(k)}</option>)}</select>
              <select className="input" value={f.op} onChange={(e) => setF(i, 'op', e.target.value)}>{meta.ops.map((o) => <option key={o}>{o}</option>)}</select>
              {f.op === 'between'
                ? <>{[0, 1].map((j) => <input key={j} className="input" style={{ width: 80 }} type="number" value={Array.isArray(f.value) ? f.value[j] / scale(f.field) : ''}
                    onChange={(e) => { const v = Array.isArray(f.value) ? [...f.value] : [0, 0]; v[j] = +e.target.value * scale(f.field); setF(i, 'value', v) }} />)}</>
                : <input className="input" style={{ width: 100 }} type="number" value={Array.isArray(f.value) ? f.value[0] / scale(f.field) : f.value / scale(f.field)} onChange={(e) => setF(i, 'value', +e.target.value * scale(f.field))} />}
              <span className="faint">{UNIT_LABEL[f.field] || ''}</span>
              <button className="btn sm danger" onClick={() => setFilters(filters.filter((_, j) => j !== i))}>✕</button>
            </div>
          ))}
          <button className="btn sm" onClick={() => setFilters([...filters, { field: 'pe_ttm', op: '<', value: 30 }])}>+ 添加条件</button>
          <div className="row mt">
            <label className="row"><input type="checkbox" checked={opts.exclude_st} onChange={(e) => setOpts({ ...opts, exclude_st: e.target.checked })} />剔除 ST/退市</label>
            <label className="row"><input type="checkbox" checked={opts.exclude_bj} onChange={(e) => setOpts({ ...opts, exclude_bj: e.target.checked })} />剔除北交所</label>
            <label className="row" title="创业板（300/301）、科创板（688）、北交所都要求 24 个月交易经验和资产门槛；沪深主板无门槛。勾选后会记住。"><input type="checkbox" checked={opts.main_board_only} onChange={(e) => setOpts({ ...opts, main_board_only: e.target.checked })} />只看沪深主板（开户不满 2 年可买）</label>
            <label className="row faint">显示前 <input className="input" type="number" style={{ width: 60 }} value={opts.top} onChange={(e) => setOpts({ ...opts, top: +e.target.value })} /> 名</label>
          </div>
        </div>
        <div className="card">
          <h3>② 因子打分 <span className="sub">去极值 → z-score → 加权求和</span></h3>
          <table className="t"><thead><tr><th>因子</th><th>分组</th><th>方向</th><th>权重</th><th>说明</th></tr></thead><tbody>
            {Object.entries(F).map(([k, f]) => (
              <tr key={k}><td>{f.name}</td><td className="faint">{f.group}</td><td>{f.direction > 0 ? '越大越好' : '越小越好'}</td>
                <td><input className="input" type="number" step="0.1" style={{ width: 64 }} value={weights[k] ?? 0} onChange={(e) => setWeights({ ...weights, [k]: +e.target.value })} /></td>
                <td className="faint" style={{ whiteSpace: 'normal', fontSize: 11.5 }}>{f.desc}</td></tr>))}
          </tbody></table>
          <h3 className="mt">③ 技术面二次筛选 <span className="sub">对得分前 K 名逐只计算（较慢）</span></h3>
          <div className="row">
            <label className="row"><input type="checkbox" checked={tech.ma_bull} onChange={(e) => setTech({ ...tech, ma_bull: e.target.checked })} />均线多头 C&gt;MA20&gt;MA60</label>
            <label className="row"><input type="checkbox" checked={tech.above_ma20} onChange={(e) => setTech({ ...tech, above_ma20: e.target.checked })} />站上 MA20</label>
            <label className="row"><input type="checkbox" checked={tech.macd_above} onChange={(e) => setTech({ ...tech, macd_above: e.target.checked })} />DIF&gt;DEA</label>
            <span className="faint">RSI14</span><input className="input" style={{ width: 54 }} placeholder="下限" value={tech.rsi_min} onChange={(e) => setTech({ ...tech, rsi_min: e.target.value })} />
            <input className="input" style={{ width: 54 }} placeholder="上限" value={tech.rsi_max} onChange={(e) => setTech({ ...tech, rsi_max: e.target.value })} />
            <span className="faint">K=</span><input className="input" style={{ width: 54 }} type="number" value={tech.top_k} onChange={(e) => setTech({ ...tech, top_k: +e.target.value })} />
          </div>
          <div className="row mt"><button className="btn primary" disabled={busy} onClick={run}>{busy ? <><span className="spin" /> 选股中…</> : '开始选股'}</button>
            {prog && busy && <span className="faint">{prog.message} {prog.total ? `(${prog.done}/${prog.total})` : ''}</span>}</div>
        </div>
      </div>
      {err && <div className="mt"><ErrorBox error={err} /></div>}
      {res && (
        <div className="card mt">
          <h3>选股结果 <span className="sub">全市场 {res.universe} 只 → 条件通过 {res.passed_filters} 只 → 展示 {res.rows.length} 只 {res.tech_note ? '｜' + res.tech_note : ''}</span>
            <span className="spacer" />{watchMsg && <span className="faint" style={{ fontSize: 13, marginRight: 8 }}>{watchMsg}</span>}
            {res.rows.length > 0 && <button className="btn sm" onClick={() => addWatch(res.rows.map((r) => r.symbol))}>⭐ 全部加入自选（{res.rows.filter((r) => !watched.has(r.symbol)).length} 只未加）</button>}</h3>
          <div className="scroll" style={{ maxHeight: 560 }}><table className="t">
            <thead><tr><th>#</th><th title="加入自选">⭐</th><th>代码</th><th>名称</th><th className="r">得分</th><th className="r">现价</th><th className="r">涨跌幅</th><th className="r">PE</th><th className="r">PB</th><th className="r">总市值</th><th className="r">换手率</th><th className="r">20日</th><th className="r">60日</th><th className="r">成交额</th><th className="r">ROE%</th><th className="r">ROA%</th><th className="r">营收同比%</th><th className="r">净利同比%</th><th className="r">负债率%</th><th className="r">现金/EPS</th>{res.rows[0]?.tech && <><th className="r">RSI14</th><th>均线</th></>}</tr></thead>
            <tbody>{res.rows.map((r, i) => (
              <tr key={r.symbol} className="click" onClick={() => go('stock', r.symbol)}>
                <td className="faint">{i + 1}</td>
                <td onClick={(e) => e.stopPropagation()}>{watched.has(r.symbol)
                  ? <span title="已在自选" style={{ color: 'var(--accent)' }}>★</span>
                  : <button className="btn sm" title="加入自选" style={{ padding: '0 6px' }} onClick={() => addWatch([r.symbol])}>☆</button>}</td>
                <td className="mono">{r.symbol}</td><td>{r.name}</td><td className="r"><b>{fmt(r.score)}</b></td><td className="r">{fmt(r.price)}</td>
                <td className={'r ' + cls(r.pct_chg)}>{pctRaw(r.pct_chg)}</td><td className="r">{fmt(r.pe_ttm, 1)}</td><td className="r">{fmt(r.pb)}</td><td className="r">{money(r.total_mv)}</td>
                <td className="r">{fmt(r.turnover_rate)}%</td><td className={'r ' + cls(r.chg_20d)}>{pctRaw(r.chg_20d)}</td><td className={'r ' + cls(r.chg_60d)}>{pctRaw(r.chg_60d)}</td><td className="r">{money(r.amount)}</td>
                <td className="r">{fmt(r.roe, 1)}</td><td className="r">{fmt(r.roa, 1)}</td><td className={'r ' + cls(r.revenue_yoy)}>{fmt(r.revenue_yoy, 1)}</td><td className={'r ' + cls(r.profit_yoy)}>{fmt(r.profit_yoy, 1)}</td><td className="r">{fmt(r.debt_ratio, 1)}</td><td className="r">{fmt(r.ocf_to_eps, 2)}</td>
                {r.tech && <><td className="r">{fmt(r.tech.rsi14, 1)}</td><td>{r.tech.ma_bull ? '多头' : r.tech.above_ma20 ? '站上MA20' : '偏弱'}</td></>}
              </tr>))}</tbody></table></div>
          {res.fund_note && <div className="faint mt">{res.fund_note}</div>}
          <div className="notice mt">{res.warning}</div>
          <div className="mt"><Meta meta={res.meta} /></div>
        </div>
      )}
      <Disclaimer />
    </div>
  )
}
