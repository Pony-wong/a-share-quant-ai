import { useMemo, useState } from 'react'
import { useApi, post, fmt, pctRaw, cls } from '../api'
import { EChart, ErrorBox, Loading, Meta, Disclaimer, baseAxis, tooltip } from '../components/ui'
import { go } from '../App'

const ICON = { good: '🟢', neutral: '⚪', warn: '🟠', none: '❔' }

export default function SimpleStock({ code, theme, onPro }) {
  const { data, error, loading, reload } = useApi('/stock/' + code + '/plain')
  const [msg, setMsg] = useState(null)
  const d = data?.data
  const chart = useMemo(() => d && ((p) => ({
    tooltip: tooltip(p, { valueFormatter: (v) => fmt(v) + ' 元' }), grid: { left: 48, right: 12, top: 12, bottom: 26 },
    xAxis: { type: 'category', data: d.line.date, ...baseAxis(p) }, yAxis: { type: 'value', scale: true, ...baseAxis(p) },
    series: [{ name: '收盘价', type: 'line', data: d.line.close, showSymbol: false, lineStyle: { width: 2, color: p.s[0] }, itemStyle: { color: p.s[0] } }],
  })), [data])
  if (loading && !d) return <Loading text="正在整理…（第一次看这只股票要下载历史数据，约 5–20 秒）" />
  if (error) return <ErrorBox error={error} onRetry={reload} />
  const watch = () => post('/watchlist', { symbol: code }).then(() => setMsg('已关注，首页可以看到')).catch((e) => setMsg('关注失败：' + e.message))
  return (
    <div className="simple">
      <div className="card">
        <div className="row" style={{ alignItems: 'baseline', gap: 12 }}>
          <h1 style={{ margin: 0 }}>{d.name || code}</h1><span className="faint mono">{code}</span>
          <span className={'big ' + cls(d.pct_chg)}>{fmt(d.price)} 元</span><span className={cls(d.pct_chg)}>最近交易日 {pctRaw(d.pct_chg)}</span>
          <span className="spacer" />
          <button className="btn" onClick={watch}>⭐ 关注</button><button className="btn" onClick={() => go('paper', code)}>🎮 用假钱试试</button>
        </div>
        {msg && <div className="faint mt">{msg}</div>}
        <p className="headline">{d.headline}</p>
        <div className="faint">{d.note}</div>
      </div>
      <div className="card mt">
        {d.items.map((i) => (
          <div className="qa" key={i.key}>
            <div className="muted">{i.question}</div>
            <div><div className="ans">{ICON[i.level]} {i.answer}</div><div className="muted">{i.detail}</div></div>
          </div>))}
        <div className="faint mt">🟢 不错　🟠 要小心　⚪ 一般　❔ 没有数据</div>
      </div>
      <div className="card mt">
        <h3>近一年的价格</h3>
        <EChart option={chart} height={240} theme={theme} />
        <Meta meta={data.meta} />
      </div>
      <div className="mt"><button className="btn" onClick={onPro}>切换到专业模式，看完整图表和数据</button></div>
      <Disclaimer />
    </div>
  )
}
