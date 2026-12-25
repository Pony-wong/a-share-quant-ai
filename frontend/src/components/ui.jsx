import { useEffect, useRef, useState } from 'react'
import * as echarts from 'echarts'
import { api, css } from '../api'

/** ECharts 容器：自动适配尺寸与主题。option 可以是函数（接收主题色）。 */
export function EChart({ option, height = 320, onClick, theme }) {
  const ref = useRef(null)
  const chart = useRef(null)
  useEffect(() => {
    chart.current = echarts.init(ref.current, null, { renderer: 'canvas' })
    const ro = new ResizeObserver(() => chart.current && chart.current.resize())
    ro.observe(ref.current)
    return () => { ro.disconnect(); chart.current.dispose(); chart.current = null }
  }, [])
  useEffect(() => {
    if (!chart.current || !option) return
    const o = typeof option === 'function' ? option(palette()) : option
    chart.current.setOption(o, true)
  }, [option, theme])
  useEffect(() => {
    if (!chart.current || !onClick) return
    chart.current.on('click', onClick)
    return () => chart.current && chart.current.off('click', onClick)
  }, [onClick])
  return <div ref={ref} style={{ width: '100%', height }} />
}

export function palette() {
  return {
    text: css('--text'), text2: css('--text-2'), text3: css('--text-3'), grid: css('--grid'), border: css('--border'),
    panel: css('--panel'), up: css('--up'), down: css('--down'), warn: css('--warn'), accent: css('--accent'),
    s: [1, 2, 3, 4, 5, 6, 7, 8].map((i) => css('--s' + i)),
  }
}

export function baseAxis(p) {
  return {
    axisLine: { lineStyle: { color: p.border } }, axisTick: { show: false },
    axisLabel: { color: p.text3, fontSize: 11 }, splitLine: { lineStyle: { color: p.grid } },
  }
}

export function tooltip(p, extra = {}) {
  return {
    trigger: 'axis', confine: true, backgroundColor: p.panel, borderColor: p.border, textStyle: { color: p.text, fontSize: 12 },
    axisPointer: { type: 'cross', lineStyle: { color: p.text3 }, crossStyle: { color: p.text3 }, label: { backgroundColor: p.text3 } },
    ...extra,
  }
}

/** 数据来源标注：来源、抓取时间、缓存状态、延迟说明。 */
export function Meta({ meta, extra }) {
  if (!meta) return null
  const t = meta.fetched_at ? meta.fetched_at.replace('T', ' ').slice(0, 19) : ''
  return (
    <div className="meta" title={meta.delay}>
      <span><span className={'dot' + (meta.cache === 'stale' ? ' stale' : '')} /> 数据源：{meta.source}</span>
      <span>更新：{t}</span>
      <span>{meta.cache === 'hit' ? '缓存' : meta.cache === 'stale' ? '⚠ 过期缓存' : '实时抓取'}</span>
      {meta.delay && <span>延迟：{meta.delay}</span>}
      {meta.note && <span className="warn">{meta.note}</span>}
      {extra}
    </div>
  )
}

export const Loading = ({ text = '加载中…' }) => <div className="loading"><span className="spin" /> {text}</div>
export const ErrorBox = ({ error, onRetry }) => error ? (
  <div className="notice err">数据获取失败：{error} {onRetry && <button className="btn sm" onClick={onRetry}>重试</button>}
    <div className="faint">平台不会用虚构数据替代真实行情；可稍后重试（免费数据源可能临时限流）。</div></div>
) : null

export function Seg({ value, options, onChange }) {
  return (
    <div className="seg">
      {options.map(([v, l]) => <button key={v} className={v === value ? 'on' : ''} onClick={() => onChange(v)}>{l}</button>)}
    </div>
  )
}

export const Stat = ({ k, v, c, title }) => <div className="stat" title={title}><span className="k">{k}</span><span className={'v ' + (c || '')}>{v}</span></div>

export function StockSearch({ onPick, placeholder = '代码 / 名称 / 拼音首字母外的中文名…', width }) {
  const [q, setQ] = useState('')
  const [res, setRes] = useState([])
  const [hl, setHl] = useState(0)
  useEffect(() => {
    if (!q.trim()) { setRes([]); return }
    const t = setTimeout(() => api('/search?q=' + encodeURIComponent(q.trim())).then((r) => { setRes(r.data || []); setHl(0) }).catch(() => setRes([])), 220)
    return () => clearTimeout(t)
  }, [q])
  const pick = (s) => { onPick(s); setQ(''); setRes([]) }
  return (
    <div className="search" style={width ? { width } : undefined}>
      <input className="input" style={{ width: '100%' }} value={q} placeholder={placeholder}
        onChange={(e) => setQ(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown') setHl((h) => Math.min(h + 1, res.length - 1))
          if (e.key === 'ArrowUp') setHl((h) => Math.max(h - 1, 0))
          if (e.key === 'Enter') { if (res[hl]) pick(res[hl]); else if (/^\d{6}$/.test(q.trim())) pick({ symbol: q.trim(), name: '' }) }
          if (e.key === 'Escape') setRes([])
        }} />
      {res.length > 0 && (
        <div className="dd">
          {res.map((s, i) => <div key={s.symbol} className={i === hl ? 'hl' : ''} onMouseDown={() => pick(s)}><span className="mono">{s.symbol}</span><span>{s.name}</span></div>)}
        </div>
      )}
    </div>
  )
}

export const Disclaimer = () => (
  <div className="disclaimer">⚠️ 本平台仅用于学习与研究。所有信号、评分与预测均基于历史数据的统计规律，不构成任何投资建议，不保证盈利。平台不连接真实证券账户，不执行真实交易。股市有风险，投资需谨慎。</div>
)

export function Signal({ kind, children }) {
  const m = { buy: 'buy', sell: 'sell', risk: 'risk', trend: 'info' }
  return <span className={'tag ' + (m[kind] || '')}>{children}</span>
}
