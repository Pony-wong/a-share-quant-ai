import { useMemo, useState } from 'react'
import { useApi, post, del, fmt, pct, pctRaw, cls, money } from '../api'
import { EChart, ErrorBox, Loading, Meta, Stat, Disclaimer, StockSearch, Signal, Seg, palette } from '../components/ui'
import { go } from '../App'

function BatchImport({ onDone }) {
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [res, setRes] = useState(null)
  const [err, setErr] = useState(null)
  const run = async () => {
    setBusy(true); setErr(null); setRes(null)
    try { const r = await post('/watchlist/batch', { text }); setRes(r); if (r.added.length) onDone(); setText(r.unresolved.map((u) => u.token).join('\n')) } catch (e) { setErr(e.message) }
    setBusy(false)
  }
  const pick = (c, u) => post('/watchlist', { symbol: c.symbol }).then(() => {
    setRes((prev) => ({ ...prev, added: [...prev.added, c], unresolved: prev.unresolved.filter((x) => x !== u) }))
    setText((prev) => prev.split(/\n/).filter((t) => t.trim() !== u.token).join('\n'))
    onDone()
  }).catch((e) => setErr(e.message))
  return (
    <div className="notice info" style={{ marginBottom: 12 }}>
      <div>一次粘贴多只股票：<b>代码或名称都可以</b>，用空格、逗号或换行隔开，例如 <span className="mono">600519 000001 紫金矿业</span>。已在自选里的不会重复添加；认不出的会单独列出，不会猜测。</div>
      <textarea className="input mt" rows={4} style={{ width: '100%', boxSizing: 'border-box', fontFamily: 'inherit' }} value={text}
        onChange={(e) => setText(e.target.value)} placeholder={'600519\n000001\n紫金矿业'} />
      <div className="row mt"><button className="btn primary sm" disabled={busy || !text.trim()} onClick={run}>{busy ? '核对中…' : '导入'}</button>
        {busy && <span className="faint">首次使用需要下载全市场股票列表，约 10–60 秒</span>}</div>
      <ErrorBox error={err} />
      {res && <div className="mt">
        <div>✅ 新加入 {res.added.length} 只{res.added.length > 0 && '：' + res.added.map((a) => `${a.name}(${a.symbol})`).join('、')}</div>
        {res.existing.length > 0 && <div className="faint">已在自选中 {res.existing.length} 只：{res.existing.map((a) => a.name).join('、')}</div>}
        {res.unresolved.length > 0 && <div className="mt"><b>⚠️ 未能识别 {res.unresolved.length} 项</b>（输入框里只留下了这些，可修改后再导入）：
          {res.unresolved.map((u, i) => <div key={i} style={{ marginTop: 4 }}>
            <span className="mono">“{u.token}”</span> — {u.reason}
            {u.candidates.length > 0 && <span> 　是不是：{u.candidates.map((c) => <button key={c.symbol} className="btn sm" style={{ marginLeft: 4 }} onClick={() => pick(c, u)}>{c.name} {c.symbol}</button>)}</span>}
          </div>)}
        </div>}
      </div>}
    </div>
  )
}

function Watchlist() {
  const w = useApi('/watchlist')
  const sig = useApi('/watchlist/signals')
  const [batch, setBatch] = useState(false)
  const sigMap = Object.fromEntries((sig.data?.data || []).map((s) => [s.symbol, s]))
  const reload = () => { w.reload(); sig.reload() }
  const add = (s) => post('/watchlist', { symbol: s.symbol }).then(reload)
  return (
    <div className="card">
      <h3>自选股 <span className="spacer" /><button className="btn sm" onClick={() => setBatch(!batch)}>{batch ? '收起批量导入' : '📋 批量导入'}</button><StockSearch width={220} onPick={add} placeholder="添加自选…" /></h3>
      {batch && <BatchImport onDone={reload} />}
      {w.loading && !w.data ? <Loading /> : w.error ? <ErrorBox error={w.error} onRetry={w.reload} /> : (
        <div className="scroll"><table className="t">
          <thead><tr><th>代码</th><th>名称</th><th className="r">现价</th><th className="r">涨跌幅</th><th className="r">换手率</th><th className="r">PE</th><th>今日信号</th><th>触发依据</th><th /></tr></thead>
          <tbody>{w.data.data.map((r) => {
            const q = r.quote || {}, s = sigMap[r.symbol]
            return (<tr key={r.symbol}>
              <td className="mono"><a href={'#/stock/' + r.symbol}>{r.symbol}</a></td><td>{q.name || r.name}</td><td className="r">{fmt(q.price)}</td>
              <td className={'r ' + cls(q.pct_chg)}>{pctRaw(q.pct_chg)}</td><td className="r">{fmt(q.turnover_rate)}%</td><td className="r">{fmt(q.pe_ttm, 1)}</td>
              <td>{s ? (s.error ? <span className="faint">—</span> : <span className={s.decision === '偏多条件触发' ? 'up' : s.decision === '偏空条件触发' ? 'down' : 'muted'}>{s.decision} ({fmt(s.score, 1)})</span>) : sig.loading ? <span className="spin" /> : ''}</td>
              <td style={{ whiteSpace: 'normal' }}>{s?.active?.map((a, i) => <Signal key={i} kind={a.kind}>{a.name}</Signal>)} {s?.risks?.map((x, i) => <Signal key={'r' + i} kind="risk">{x}</Signal>)}</td>
              <td><button className="btn sm danger" onClick={() => del('/watchlist/' + r.symbol).then(() => { w.reload(); sig.reload() })}>删除</button></td>
            </tr>)
          })}</tbody></table>
          {w.data.data.length === 0 && <div className="faint">还没有自选股：用右上角搜索框逐只添加，或点“📋 批量导入”一次粘贴多只，也可以在“多因子选股”结果里点 ⭐ 加入。</div>}
          <Meta meta={w.data.meta} /></div>
      )}
    </div>
  )
}

function Positions({ onChange }) {
  const p = useApi('/positions')
  const [form, setForm] = useState({ symbol: '', shares: 100, cost: '', buy_date: '' })
  const save = () => post('/positions', { ...form, shares: +form.shares, cost: +form.cost, buy_date: form.buy_date || null })
    .then(() => { setForm({ symbol: '', shares: 100, cost: '', buy_date: '' }); p.reload(); onChange() }).catch((e) => alert(e.message))
  const rows = p.data?.data || []
  const tot = rows.reduce((a, r) => ({ mv: a.mv + r.market_value, pnl: a.pnl + r.pnl, today: a.today + r.today_pnl, cost: a.cost + r.cost * r.shares }), { mv: 0, pnl: 0, today: 0, cost: 0 })
  return (
    <div className="card">
      <h3>持仓管理 <span className="sub">手动记录你在券商的真实持仓（本平台不连接证券账户）</span></h3>
      <div className="stats" style={{ marginBottom: 10 }}>
        <Stat k="总市值" v={money(tot.mv)} /><Stat k="总成本" v={money(tot.cost)} /><Stat k="浮动盈亏" v={money(tot.pnl)} c={cls(tot.pnl)} />
        <Stat k="收益率" v={tot.cost ? pct(tot.pnl / tot.cost) : '—'} c={cls(tot.pnl)} /><Stat k="今日盈亏" v={money(tot.today)} c={cls(tot.today)} />
      </div>
      <div className="row" style={{ marginBottom: 8 }}>
        <input className="input" style={{ width: 90 }} placeholder="代码" value={form.symbol} onChange={(e) => setForm({ ...form, symbol: e.target.value })} />
        <input className="input" style={{ width: 80 }} type="number" placeholder="股数" value={form.shares} onChange={(e) => setForm({ ...form, shares: e.target.value })} />
        <input className="input" style={{ width: 90 }} type="number" placeholder="成本价" value={form.cost} onChange={(e) => setForm({ ...form, cost: e.target.value })} />
        <input className="input" type="date" value={form.buy_date} onChange={(e) => setForm({ ...form, buy_date: e.target.value })} />
        <button className="btn primary sm" onClick={save} disabled={!form.symbol || !form.cost}>添加持仓</button>
      </div>
      {p.loading && !p.data ? <Loading /> : p.error ? <ErrorBox error={p.error} /> : (
        <div className="scroll"><table className="t"><thead><tr><th>代码</th><th>名称</th><th className="r">股数</th><th className="r">成本</th><th className="r">现价</th><th className="r">市值</th><th className="r">盈亏</th><th className="r">收益率</th><th>买入日</th><th /></tr></thead>
          <tbody>{rows.map((r) => <tr key={r.id}><td className="mono"><a href={'#/stock/' + r.symbol}>{r.symbol}</a></td><td>{r.name}</td><td className="r">{r.shares}</td><td className="r">{fmt(r.cost)}</td>
            <td className={'r ' + cls(r.pct_chg)}>{fmt(r.price)}</td><td className="r">{money(r.market_value)}</td><td className={'r ' + cls(r.pnl)}>{money(r.pnl)}</td><td className={'r ' + cls(r.pnl_pct)}>{pct(r.pnl_pct)}</td>
            <td>{r.buy_date || ''}</td><td><button className="btn sm danger" onClick={() => del('/positions/' + r.id).then(() => { p.reload(); onChange() })}>删除</button></td></tr>)}</tbody></table>
          <Meta meta={p.data?.meta} /></div>
      )}
    </div>
  )
}

function Risk({ ver, theme }) {
  const [src, setSrc] = useState('positions')
  const r = useApi('/portfolio/risk?source=' + src, [ver])
  const d = r.data?.data
  const pie = useMemo(() => d && !d.error ? (p) => ({
    tooltip: { trigger: 'item', backgroundColor: p.panel, borderColor: p.border, textStyle: { color: p.text }, valueFormatter: (v) => (v * 100).toFixed(1) + '%' },
    legend: { bottom: 0, textStyle: { color: p.text2 } },
    series: [
      { name: '市值权重', type: 'pie', radius: ['0%', '38%'], center: ['50%', '45%'], data: d.risk_contribution.map((x, i) => ({ name: x.name, value: x.weight, itemStyle: { color: p.s[i % 8] } })), label: { show: false } },
      { name: '风险贡献', type: 'pie', radius: ['48%', '66%'], center: ['50%', '45%'], data: d.risk_contribution.map((x, i) => ({ name: x.name, value: Math.max(x.rc_pct, 0), itemStyle: { color: p.s[i % 8], borderColor: p.panel, borderWidth: 2 } })),
        label: { color: p.text2, formatter: (x) => `${x.name}\n${(x.value * 100).toFixed(0)}%` } },
    ],
  }) : null, [d])
  const heat = useMemo(() => d && !d.error && d.names.length > 1 ? (p) => {
    const vals = []
    d.corr.forEach((row, i) => row.forEach((v, j) => vals.push([j, i, v])))
    return {
      grid: { left: 80, right: 10, top: 10, bottom: 60 }, tooltip: { backgroundColor: p.panel, borderColor: p.border, textStyle: { color: p.text }, formatter: (x) => `${d.names[x.value[1]]} × ${d.names[x.value[0]]}<br/>相关系数 ${x.value[2].toFixed(2)}` },
      xAxis: { type: 'category', data: d.names, axisLabel: { color: p.text2, rotate: 30 }, axisLine: { show: false }, axisTick: { show: false } },
      yAxis: { type: 'category', data: d.names, axisLabel: { color: p.text2 }, axisLine: { show: false }, axisTick: { show: false } },
      visualMap: { min: -1, max: 1, show: false, inRange: { color: [p.s[0], p.panel, p.up] } },
      series: [{ type: 'heatmap', data: vals, label: { show: true, color: p.text, formatter: (x) => x.value[2].toFixed(2) }, itemStyle: { borderColor: p.panel, borderWidth: 2 } }],
    }
  } : null, [d])
  return (
    <div className="card">
      <h3>组合风险分析 <span className="sub">近一年日收益 · 历史模拟法</span><span className="spacer" /><Seg value={src} onChange={setSrc} options={[['positions', '真实持仓'], ['paper', '模拟账户']]} /></h3>
      {r.loading ? <Loading text="计算风险指标（需下载各持仓历史数据）…" /> : r.error ? <ErrorBox error={r.error} onRetry={r.reload} /> : d?.error ? <div className="faint">{d.error}</div> : d && (
        <>
          <div className="stats">
            <Stat k="组合年化波动率" v={pct(d.annual_vol, 1, false)} />
            <Stat k="1日 VaR 95%" v={pct(d.var95_1d, 2, false)} c="down" title={'约 ' + money(d.var95_amount)} />
            <Stat k="1日 CVaR 95%" v={pct(d.cvar95_1d, 2, false)} c="down" title={'约 ' + money(d.cvar95_amount)} />
            <Stat k="VaR 金额" v={money(d.var95_amount)} c="down" />
            <Stat k="历史最大回撤" v={pct(d.max_drawdown_hist, 1, false)} c="down" />
            <Stat k="Beta(沪深300)" v={fmt(d.beta)} />
            <Stat k="有效持仓数" v={fmt(d.effective_n, 1)} title="1/HHI" />
            <Stat k="总市值" v={money(d.total_value)} />
          </div>
          {d.warnings.length > 0 && <div className="mt">{d.warnings.map((w, i) => <div key={i} className="notice" style={{ marginBottom: 4 }}>⚠️ {w}</div>)}</div>}
          <div className="grid g2 mt">
            <div><div className="faint">内圈：市值权重　外圈：风险贡献</div>{pie && <EChart option={pie} height={300} theme={theme} />}</div>
            <div><div className="faint">相关系数矩阵</div>{heat ? <EChart option={heat} height={300} theme={theme} /> : <div className="faint">至少 2 只股票</div>}</div>
          </div>
          {Object.keys(d.industry_exposure || {}).length > 0 && <div className="mt"><span className="faint">行业暴露（巨潮行业分类）：</span>{Object.entries(d.industry_exposure).map(([k, v]) => <span key={k} className="tag" style={{ marginRight: 6 }}>{k} {(v * 100).toFixed(0)}%</span>)}</div>}
          <div className="faint mt">{d.method} 样本：{d.sample.start} ~ {d.sample.end}（{d.sample.days} 天）</div>
        </>
      )}
    </div>
  )
}

export default function Portfolio({ theme }) {
  const [ver, setVer] = useState(0)
  return (
    <div>
      <Watchlist />
      <div className="mt"><Positions onChange={() => setVer(ver + 1)} /></div>
      <div className="mt"><Risk ver={ver} theme={theme} /></div>
      <Disclaimer />
    </div>
  )
}
