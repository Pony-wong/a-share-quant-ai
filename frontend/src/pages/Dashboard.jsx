import { useMemo, useState } from 'react'
import { useApi, money, pctRaw, cls, fmt } from '../api'
import { EChart, ErrorBox, Loading, Meta, Disclaimer, baseAxis, tooltip, Seg } from '../components/ui'
import { go } from '../App'

function Indices() {
  const { data, error, reload } = useApi('/indices')
  if (error) return <ErrorBox error={error} onRetry={reload} />
  if (!data) return <Loading />
  return (
    <>
      <div className="idx-grid">
        {data.data.map((x) => (
          <div className="card" key={x.symbol}>
            <div className="muted">{x.name}</div>
            <div className={'big ' + cls(x.pct_chg)} style={{ fontSize: 19 }}>{fmt(x.price)}</div>
            <div className={cls(x.pct_chg)}>{x.change > 0 ? '+' : ''}{fmt(x.change)}　{pctRaw(x.pct_chg)}</div>
            <div className="faint">成交额 {money(x.amount)}</div>
          </div>
        ))}
      </div>
      <div className="mt"><Meta meta={data.meta} /></div>
    </>
  )
}

function Sentiment({ s, theme }) {
  const gauge = useMemo(() => (p) => ({
    series: [{
      type: 'gauge', min: 0, max: 100, startAngle: 200, endAngle: -20, radius: '95%', center: ['50%', '62%'],
      axisLine: { lineStyle: { width: 12, color: [[0.2, p.s[0]], [0.4, p.s[2]], [0.6, p.text3], [0.8, p.s[1]], [1, p.up]] } },
      pointer: { width: 4, length: '60%', itemStyle: { color: p.text2 } }, axisTick: { show: false }, splitLine: { show: false },
      axisLabel: { color: p.text3, distance: 16, fontSize: 10 }, anchor: { show: true, size: 8, itemStyle: { color: p.text2 } },
      detail: { valueAnimation: false, formatter: (v) => `${v.toFixed(0)}\n${s.level}`, color: p.text, fontSize: 18, offsetCenter: [0, '38%'], lineHeight: 22 },
      data: [{ value: s.score }],
    }],
  }), [s])
  const dist = useMemo(() => (p) => ({
    grid: { left: 36, right: 8, top: 10, bottom: 26 },
    tooltip: tooltip(p, { axisPointer: { type: 'shadow' } }),
    xAxis: { type: 'category', data: s.distribution.map((d) => d.bucket), ...baseAxis(p), axisLabel: { color: p.text3, fontSize: 10, interval: 0, rotate: 30 } },
    yAxis: { type: 'value', ...baseAxis(p) },
    series: [{ type: 'bar', name: '家数', barMaxWidth: 22, data: s.distribution.map((d, i) => ({ value: d.count, itemStyle: { color: i < 6 ? p.down : p.up, borderRadius: [3, 3, 0, 0] } })),
      label: { show: true, position: 'top', color: p.text2, fontSize: 10 } }],
  }), [s])
  return (
    <div className="grid g2">
      <div>
        <EChart option={gauge} height={200} theme={theme} />
        <div className="stats">
          <div className="stat"><span className="k">上涨 / 下跌</span><span className="v"><span className="up">{s.up ?? '—'}</span> / <span className="down">{s.down ?? '—'}</span></span></div>
          <div className="stat"><span className="k">涨停 / 跌停</span><span className="v"><span className="up">{s.limit_up ?? '—'}</span> / <span className="down">{s.limit_down ?? '—'}</span></span></div>
          <div className="stat"><span className="k">炸板 / 封板率</span><span className="v">{s.broken ?? '—'} / {s.seal_rate != null ? (s.seal_rate * 100).toFixed(0) + '%' : '—'}</span></div>
          <div className="stat"><span className="k">中位涨跌幅</span><span className={'v ' + cls(s.median_pct)}>{pctRaw(s.median_pct)}</span></div>
          <div className="stat"><span className="k">最高连板</span><span className="v">{s.max_lianban ?? '—'}</span></div>
          <div className="stat"><span className="k">两市成交额</span><span className="v">{money(s.total_amount)}</span></div>
        </div>
      </div>
      <div>
        <div className="faint">涨跌幅分布（家数）</div>
        {s.distribution ? <EChart option={dist} height={260} theme={theme} /> : <div className="faint">无快照数据</div>}
        <details className="faint"><summary>情绪指数公式</summary><pre className="code">{s.formula}</pre>{s.note}</details>
      </div>
    </div>
  )
}

function TopList({ rows, kind }) {
  return (
    <div className="scroll" style={{ maxHeight: 340 }}>
      <table className="t">
        <thead><tr><th>代码</th><th>名称</th><th className="r">现价</th><th className="r">涨跌幅</th><th className="r">成交额</th></tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.symbol} className="click" onClick={() => go('stock', r.symbol)}>
              <td className="mono">{r.symbol}</td><td>{r.name}</td><td className="r">{fmt(r.price)}</td>
              <td className={'r ' + cls(r.pct_chg)}>{pctRaw(r.pct_chg)}</td><td className="r">{money(r.amount)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Rotation({ theme }) {
  const { data, error, loading, reload } = useApi('/market/rotation')
  const [sel, setSel] = useState(null)
  const hist = useApi(sel ? '/market/industry/' + encodeURIComponent(sel) : null)
  const heat = useMemo(() => {
    if (!data || !data.rotation.rows) return null
    const rows = data.rotation.rows.slice(0, 40)
    const hs = data.rotation.horizons
    return (p) => {
      const vals = []
      rows.forEach((r, i) => hs.forEach((h, j) => vals.push([j, i, r[h]])))
      const max = Math.max(...vals.map((v) => Math.abs(v[2] || 0)), 1)
      return {
        grid: { left: 90, right: 70, top: 8, bottom: 26 },
        tooltip: { position: 'top', backgroundColor: p.panel, borderColor: p.border, textStyle: { color: p.text }, formatter: (x) => `${rows[x.value[1]].name}<br/>${hs[x.value[0]]}：${x.value[2] == null ? '—' : x.value[2].toFixed(2) + '%'}` },
        xAxis: { type: 'category', data: hs, ...baseAxis(p), splitLine: { show: false } },
        yAxis: { type: 'category', data: rows.map((r) => r.name), inverse: true, ...baseAxis(p), axisLabel: { color: p.text2, fontSize: 11 }, splitLine: { show: false } },
        visualMap: { min: -max, max, calculable: false, orient: 'vertical', right: 0, top: 'center', itemHeight: 140, text: ['涨', '跌'], textStyle: { color: p.text3 },
          inRange: { color: [p.down, p.panel, p.up] } },
        series: [{ type: 'heatmap', data: vals, label: { show: true, color: p.text, fontSize: 10, formatter: (x) => (x.value[2] == null ? '' : x.value[2].toFixed(1)) },
          itemStyle: { borderColor: p.panel, borderWidth: 2 } }],
      }
    }
  }, [data])
  const rs = useMemo(() => {
    if (!hist.data) return null
    const c = hist.data.data
    return (p) => ({
      legend: { top: 0, textStyle: { color: p.text2 } }, grid: { left: 50, right: 16, top: 28, bottom: 24 }, tooltip: tooltip(p),
      xAxis: { type: 'category', data: c.date, ...baseAxis(p) }, yAxis: { type: 'value', scale: true, ...baseAxis(p) },
      series: [
        { name: sel + '（归一）', type: 'line', data: c.norm, showSymbol: false, lineStyle: { width: 2, color: p.s[0] }, itemStyle: { color: p.s[0] } },
        { name: '沪深300（归一）', type: 'line', data: c.bench_norm, showSymbol: false, lineStyle: { width: 2, color: p.s[1] }, itemStyle: { color: p.s[1] } },
      ],
    })
  }, [hist.data, sel])
  if (loading) return <Loading text="加载行业轮动数据（同花顺，首次约 10–60 秒）…" />
  if (error) return <ErrorBox error={error} onRetry={reload} />
  return (
    <>
      {data.errors?.length > 0 && <div className="notice">部分周期获取失败：{data.errors.join('；')}</div>}
      <div className="grid g-2-1 mt">
        <div>{heat && <EChart option={heat} height={Math.max(420, Math.min(40, data.rotation.rows.length) * 19)} theme={theme} onClick={(x) => setSel(data.rotation.rows[x.value[1]].name)} />}
          <div className="faint">点击行业查看与沪深300的相对走势。{data.rotation.explain}</div></div>
        <div>
          <h4 style={{ margin: '4px 0' }}>相对强度提升最多（可能轮入）</h4>
          <table className="t"><tbody>{(data.rotation.rising || []).map((r) => (
            <tr key={r.name} className="click" onClick={() => setSel(r.name)}><td>{r.name}</td><td className="r up">↑{r.rank_change}</td>
              <td className={'r ' + cls(r[data.rotation.horizons[0]])}>{pctRaw(r[data.rotation.horizons[0]])}</td></tr>))}</tbody></table>
          <h4 style={{ margin: '10px 0 4px' }}>相对强度下降最多（可能轮出）</h4>
          <table className="t"><tbody>{(data.rotation.fading || []).map((r) => (
            <tr key={r.name} className="click" onClick={() => setSel(r.name)}><td>{r.name}</td><td className="r down">↓{-r.rank_change}</td>
              <td className={'r ' + cls(r[data.rotation.horizons[0]])}>{pctRaw(r[data.rotation.horizons[0]])}</td></tr>))}</tbody></table>
        </div>
      </div>
      {sel && <div className="card mt"><h3>{sel} vs 沪深300 <span className="sub">近一年，起点归一为 1</span></h3>
        {hist.loading ? <Loading /> : hist.error ? <ErrorBox error={hist.error} /> : rs && <><EChart option={rs} height={260} theme={theme} /><Meta meta={hist.data.meta} /></>}</div>}
      <div className="mt"><Meta meta={data.meta} /></div>
    </>
  )
}

export default function Dashboard({ theme }) {
  const { data, error, loading, reload } = useApi('/market/overview')
  const hot = useApi('/market/hot')
  const [topTab, setTopTab] = useState('gainers')
  return (
    <div>
      <Indices />
      <div className="grid g-2-1 mt">
        <div className="card">
          <h3>市场情绪 <span className="sub">广度 · 涨跌停 · 封板率 · 连板高度</span><span className="spacer" /><button className="btn sm" onClick={reload}>刷新</button></h3>
          {loading ? <Loading text="抓取全市场快照（约 5–60 秒）…" /> : error ? <ErrorBox error={error} onRetry={reload} /> :
            <>{data.errors?.length > 0 && <div className="notice" style={{ marginBottom: 8 }}>{data.errors.join('；')}</div>}
              {data.sentiment.error ? <div className="faint">{data.sentiment.error}</div> : <Sentiment s={data.sentiment} theme={theme} />}
              <Meta meta={data.meta.spot} /> {data.meta.pools && <Meta meta={data.meta.pools} />}</>}
        </div>
        <div className="card">
          <h3>涨跌榜 <span className="spacer" /><Seg value={topTab} onChange={setTopTab} options={[['gainers', '涨幅'], ['losers', '跌幅'], ['turnover', '成交额']]} /></h3>
          {data?.top?.[topTab] ? <TopList rows={data.top[topTab]} /> : loading ? <Loading /> : <div className="faint">暂无数据</div>}
        </div>
      </div>
      <div className="grid g3 mt">
        <div className="card"><h3>连板天梯 <span className="sub">东方财富涨停池</span></h3>
          {data?.ladder?.length ? <div className="scroll" style={{ maxHeight: 320 }}><table className="t"><thead><tr><th>名称</th><th className="r">连板</th><th>行业</th><th className="r">炸板</th></tr></thead>
            <tbody>{data.ladder.map((r) => <tr key={r.symbol} className="click" onClick={() => go('stock', r.symbol)}><td>{r.name}</td><td className="r up">{r.lianban}</td><td>{r.industry}</td><td className="r">{r.broken}</td></tr>)}</tbody></table></div>
            : <div className="faint">{loading ? '加载中…' : '暂无涨停池数据（东方财富可能限流）'}</div>}
        </div>
        <div className="card"><h3>涨停热点行业 <span className="sub">按涨停家数</span></h3>
          {data?.hot_industries?.length ? <table className="t"><tbody>{data.hot_industries.map((r) => <tr key={r.industry}><td>{r.industry}</td><td className="r up">{r.count} 家</td><td className="faint">{(r.stocks || []).join('、')}</td></tr>)}</tbody></table>
            : <div className="faint">暂无</div>}
        </div>
        <div className="card"><h3>人气热度榜</h3>
          {hot.error ? <ErrorBox error={hot.error} onRetry={hot.reload} /> : !hot.data ? <Loading /> :
            <><div className="scroll" style={{ maxHeight: 300 }}><table className="t"><tbody>{hot.data.data.slice(0, 20).map((r, i) => (
              <tr key={i} className={r.symbol ? 'click' : ''} onClick={() => r.symbol && go('stock', r.symbol)}><td className="faint">{r.rank}</td><td>{r.name}</td><td className={'r ' + cls(parseFloat(r.pct_chg))}>{r.pct_chg ? pctRaw(parseFloat(r.pct_chg)) : ''}</td></tr>))}</tbody></table></div>
              <Meta meta={hot.data.meta} /></>}
        </div>
      </div>
      <div className="card mt"><h3>行业板块轮动 <span className="sub">同花顺行业 · 今日 / 5日 / 10日 / 20日 涨跌幅</span></h3><Rotation theme={theme} /></div>
      <Disclaimer />
    </div>
  )
}
