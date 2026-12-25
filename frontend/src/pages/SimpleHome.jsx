import { useEffect, useState } from 'react'
import { api, useApi, fmt, pctRaw, cls } from '../api'
import { ErrorBox, Loading, Meta, Disclaimer, StockSearch } from '../components/ui'
import { go } from '../App'

function Hot() {
  const { data, error, loading, reload } = useApi('/hot/plain')
  const [odds, setOdds] = useState({})
  const rows = data?.data
  useEffect(() => {
    if (!rows) return
    let stop = false
    ;(async () => { // 逐只请求，避免同时下载太多历史数据被限流
      for (const r of rows) {
        if (stop) return
        try { const o = await api(`/stock/${r.symbol}/odds`); if (!stop) setOdds((p) => ({ ...p, [r.symbol]: o.data })) }
        catch { if (!stop) setOdds((p) => ({ ...p, [r.symbol]: { verdict: 'none', text: '历史数据暂时下载不了。', notices: [] } })) }
      }
    })()
    return () => { stop = true }
  }, [rows])
  if (loading && !data) return <Loading text="正在整理最火的股票…（最多约 1 分钟）" />
  if (error) return <ErrorBox error={error} onRetry={reload} />
  const done = rows.filter((r) => odds[r.symbol])
  const better = done.filter((r) => odds[r.symbol].verdict === 'better')
  return (
    <>
      <div className="notice" style={{ fontSize: 14 }}>
        <b>哪只更可能涨？</b>{' '}
        {done.length < rows.length ? `正在逐只翻历史（${done.length}/${rows.length}）…`
          : better.length === 0 ? `这 ${rows.length} 只里，没有一只能从历史上看出“更容易涨”。火，不等于会涨。`
            : `${better.map((r) => r.name).join('、')} 过去在类似情况后比平常好一些，其余看不出差别。一次看这么多只，碰巧出现一两只很正常，不能当成买入理由。`}
      </div>
      {rows.map((r, i) => { const o = odds[r.symbol]; return (
        <div key={r.symbol} className="hotrow">
          <div className="row"><span className="faint">{i + 1}</span><button className="linkbtn" onClick={() => go('stock', r.symbol)}>{r.name}</button><span className="faint mono">{r.symbol}</span>
            {r.board !== '主板' && <span className="tag risk" title="需要 24 个月交易经验和资产门槛">{r.board}，开户不满 2 年买不了</span>}
            <span className="spacer" /><span>{fmt(r.price)} 元</span><span className={cls(r.pct_chg)}>{pctRaw(r.pct_chg)}</span></div>
          <div><b>有多火：</b>{r.why}</div>
          <div><b>要小心：</b>{r.care}</div>
          <div><b>历史上：</b>{o ? o.text : <span className="faint"><span className="spin" /> 正在数…</span>}</div>
          {o?.notices?.length > 0 && <div className="faint">最近公告：{o.notices.map((n, j) => <span key={j}>{j > 0 && '；'}<a href={n.url} target="_blank" rel="noreferrer">{n.title}</a></span>)}</div>}
        </div>) })}
      <div className="mt"><Meta meta={data.meta} /></div>
    </>
  )
}

export default function SimpleHome() {
  const w = useApi('/watchlist')
  const rows = w.data?.data || []
  return (
    <div className="simple">
      <div className="card hero">
        <h1>想了解哪只股票？</h1>
        <p className="muted">输入名字或代码，用几句大白话告诉你这家公司怎么样。</p>
        <StockSearch width="min(420px, 100%)" onPick={(s) => go('stock', s.symbol)} placeholder="例如：贵州茅台 或 600519" />
        <div className="row mt" style={{ justifyContent: 'center' }}>
          {[['600519', '贵州茅台'], ['601899', '紫金矿业'], ['000001', '平安银行']].map(([c, n]) => <button key={c} className="btn" onClick={() => go('stock', c)}>{n}</button>)}
        </div>
      </div>
      <div className="card mt"><h3>最近最火的股票，说人话</h3><Hot /></div>
      <div className="grid g3 mt">
        {[['screener', '🔍 找股票', '不知道看什么？选一个条件，帮你从全市场挑出一批。'],
          ['paper', '🎮 用假钱练手', '100 万虚拟资金，按真实价格买卖，亏了也没关系。'],
          ['learn', '🎓 学一点', '看到不懂的词，来这里查。']].map(([k, t, d]) => (
          <button key={k} className="card bigbtn" onClick={() => go(k)}><b>{t}</b><span className="muted">{d}</span></button>))}
      </div>
      <div className="card mt">
        <h3>我关注的股票</h3>
        {w.loading && !w.data ? <Loading /> : w.error ? <ErrorBox error={w.error} onRetry={w.reload} /> : rows.length === 0
          ? <div className="muted">还没有。打开一只股票后点“⭐ 关注”，就会出现在这里。</div>
          : rows.map((r) => (
            <button key={r.symbol} className="watchrow" onClick={() => go('stock', r.symbol)}>
              <b>{r.quote?.name || r.name}</b><span className="faint mono">{r.symbol}</span><span className="spacer" />
              <span>{fmt(r.quote?.price)} 元</span><span className={cls(r.quote?.pct_chg)} style={{ minWidth: 70, textAlign: 'right' }}>{pctRaw(r.quote?.pct_chg)}</span>
            </button>))}
      </div>
      <Disclaimer />
    </div>
  )
}
