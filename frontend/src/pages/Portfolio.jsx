import { useEffect, useState } from 'react'
import { ClipboardList, Star, Trash2, Undo2, Wallet } from 'lucide-react'
import { cls, del, fmt, gain, go, money, num, pct, post, tidy, to, useApi, yuan } from '../api'
import { Disclaimer, Empty, ErrorBox, Loading, Meta, Pct, Seg, Signal, StockSearch, toast, useTitle } from '../components/ui'
import './tools.css'

// ---------- 几个页面共用的小部件 ----------
/** 代码 → 名字。查的是存在本机的股票列表，不用联网。 */
export function useName(code) {
  const r = useApi(/^\d{6}$/.test(code || '') ? '/search?q=' + code : null)
  return tidy(r.data?.data?.find((s) => s.symbol === code)?.name)
}

/** 选股票：选好以后显示名字和代码，点一下可以换。 */
export function StockField({ value, onPick, label = '股票' }) {
  const ok = /^\d{6}$/.test(value || '')
  const [edit, setEdit] = useState(!ok)
  const known = useName(value)
  useEffect(() => { setEdit(!ok) }, [value])
  return (
    <div className="tl-f">
      <span>{label}</span>
      {edit ? <>
        {/* 在这里按回车只是选股票，不能把整张表单（比如下单）提交出去 */}
        <div onKeyDown={(e) => { if (e.key === 'Enter') e.preventDefault() }}><StockSearch width="100%" autoFocus={ok} onPick={(s) => { onPick(s); setEdit(false) }} placeholder="输入名字或代码" /></div>
        {ok && <button type="button" className="link" style={{ alignSelf: 'flex-start', minHeight: 28 }} onClick={() => setEdit(false)}>不换了，还用{known || value}</button>}
      </> : <button type="button" className="tl-stock" onClick={() => setEdit(true)}><b>{known || value}</b>{known && <span className="faint num">{value}</span>}<em>换一只</em></button>}
    </div>
  )
}

/** 删掉以后留一行，随时可以撤销。 */
export function Undo({ children, onUndo }) {
  const [busy, setBusy] = useState(false)
  return (
    <div className="notice info tl-undo" role="status"><span>{children}</span>
      <button className="btn sm" disabled={busy} onClick={async () => { setBusy(true); try { await onUndo() } catch (e) { toast('没能撤销：' + e.message, 'err') } setBusy(false) }}><Undo2 size={15} aria-hidden />撤销</button></div>
  )
}

/** 表格里的股票：名字能点，代码在下面。 */
export const Who = ({ symbol, name }) => <a className="who" href={to('stock', symbol)}>{tidy(name) || symbol}<span className="code num">{symbol}</span></a>

/** 有几只没拿到报价：直说，并且能再试一次。 */
const NoQuote = ({ n, all, busy, onRetry, children }) => n > 0 && (
  <div className="notice row" role="status" style={{ marginBottom: 14, gap: '8px 14px' }}><span><b>{all ? '报价都没取到。' : `有 ${n} 只没取到报价。`}</b>{children}多半是免费数据源在限流，过几分钟就好。</span>
    <button className="btn sm" disabled={busy} onClick={onRetry}>{busy ? '正在取…' : '再取一次'}</button></div>
)

// ---------- 自选 ----------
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
    <div className="card tl-gap" style={{ marginBottom: 14 }}>
      <label className="f"><span>把股票粘贴到这里，名字和代码都行，用空格、逗号或换行隔开</span>
        <textarea className="input" rows={4} value={text} onChange={(e) => setText(e.target.value)} placeholder={'600519\n000001\n紫金矿业'} /></label>
      <div className="row"><button className="btn primary" disabled={busy || !text.trim()} onClick={run}>{busy ? <><span className="spin" />核对中…</> : '导入'}</button>
        <span className="faint">{busy ? '第一次用要先下载股票列表，大约 10–60 秒' : '已经在自选里的不会重复添加。认不出的会列出来，不会乱猜。'}</span></div>
      <ErrorBox error={err} />
      {res && <div className="tl-gap" style={{ gap: 8 }} role="status">
        {res.added.length > 0 && <div><b>新加入 {res.added.length} 只</b>：{res.added.map((a) => `${tidy(a.name)}（${a.symbol}）`).join('、')}</div>}
        {res.existing.length > 0 && <div className="muted">本来就有 {res.existing.length} 只：{res.existing.map((a) => tidy(a.name)).join('、')}</div>}
        {res.unresolved.length > 0 && <div><b className="warn">{res.unresolved.length} 个没认出来</b>，已留在上面的框里，改好可以再导入：
          <ul className="tl-list">{res.unresolved.map((u, i) => (
            <li key={i} className="many"><div className="main">“{u.token}”：{u.reason}</div>
              {u.candidates.length > 0 && <div className="row"><span className="faint">你要找的是</span>{u.candidates.map((c) => <button key={c.symbol} className="btn sm" onClick={() => pick(c, u)}>{tidy(c.name)} {c.symbol}</button>)}</div>}
            </li>))}</ul></div>}
      </div>}
    </div>
  )
}

function Watchlist() {
  const w = useApi('/watchlist')
  const sig = useApi('/watchlist/signals')
  const [batch, setBatch] = useState(false)
  const [gone, setGone] = useState(null)
  const rows = w.data?.data || []
  const lost = rows.filter((r) => r.quote?.price == null && !r.quote?.suspended).length
  const sigMap = Object.fromEntries((sig.data?.data || []).map((s) => [s.symbol, s]))
  const reload = () => { w.reload(); sig.reload() }
  const add = (s) => rows.some((r) => r.symbol === s.symbol) ? toast(`${tidy(s.name)}已经在自选里了`)
    : post('/watchlist', { symbol: s.symbol }).then(() => { toast(`已加入自选：${tidy(s.name) || s.symbol}`); reload() }).catch((e) => toast(e.message, 'err'))
  const remove = (r) => del('/watchlist/' + r.symbol).then(() => { setGone(r); reload() }).catch((e) => toast(e.message, 'err'))
  return (
    <section aria-label="自选">
      <div className="row" style={{ marginBottom: 14 }}>
        <div className="tl-f" style={{ flex: '1 1 260px', maxWidth: 340 }}><StockSearch width="100%" onPick={add} placeholder="加一只：名字或代码" /></div>
        <button className="btn" aria-expanded={batch} onClick={() => setBatch(!batch)}><ClipboardList size={16} aria-hidden />{batch ? '收起' : '一次加多只'}</button>
      </div>
      {batch && <BatchImport onDone={reload} />}
      {gone && !rows.some((r) => r.symbol === gone.symbol) && <Undo onUndo={() => post('/watchlist', { symbol: gone.symbol, note: gone.note || '' }).then(() => { setGone(null); reload() })}>已移除{tidy(gone.name)}</Undo>}
      {w.loading && !w.data ? <Loading /> : w.error ? <ErrorBox error={w.error} onRetry={w.reload} /> : rows.length === 0
        ? <div className="card"><Empty icon={Star} title="自选是空的">在上面输入股票名字就能加。在“多因子选股”的结果里也可以一键加入。</Empty></div> : (
          <><NoQuote n={lost} all={lost === rows.length} busy={w.loading} onRetry={w.reload} />
          <div className="card">
            <div className="scroll"><table className="t tl-pin">
              <thead><tr><th>股票</th><th className="r">现价</th><th className="r">当天涨跌</th><th className="r">换手率</th><th className="r">市盈率</th><th>规则信号</th><th>触发了什么</th><th><span className="sr">操作</span></th></tr></thead>
              <tbody>{rows.map((r) => {
                const q = r.quote || {}, s = sigMap[r.symbol]
                return (
                  <tr key={r.symbol}>
                    <td><Who symbol={r.symbol} name={q.name || r.name} />{r.note && <span className="code">{r.note}</span>}</td>
                    <td className="r">{fmt(q.price)}</td><td className="r">{q.suspended ? <span className="faint">停牌</span> : <Pct value={q.pct_chg} />}</td>
                    <td className="r">{q.turnover_rate == null ? '—' : fmt(q.turnover_rate) + '%'}</td><td className="r">{q.pe_ttm < 0 ? <span className="faint">亏损</span> : fmt(q.pe_ttm, 1)}</td>
                    <td>{s ? (s.error ? <span className="faint" title={s.error}>没算出来</span> : <span className={s.decision === '偏多条件触发' ? 'up' : s.decision === '偏空条件触发' ? 'down' : 'muted'}>{s.decision}（{fmt(s.score, 1)} 分）</span>) : sig.loading ? <span className="spin" /> : '—'}</td>
                    <td className="wrap"><span className="row" style={{ gap: 6 }}>{s?.active?.map((a, i) => <span key={i} title={a.reason}><Signal kind={a.kind}>{a.name}</Signal></span>)}{s?.risks?.filter((x) => !s.active?.some((a) => a.name === x)).map((x, i) => <Signal key={'r' + i} kind="risk">{x}</Signal>)}</span></td>
                    <td className="r"><button className="btn icon quiet" aria-label={'移除' + tidy(r.name)} title="移除" onClick={() => remove(r)}><Trash2 size={16} /></button></td>
                  </tr>)
              })}</tbody></table></div>
            <p className="faint mt" role="status">{sig.loading ? '规则信号正在算。新加的股票要先下载历史行情，可能要几十秒。' : sig.error ? '规则信号没算出来：' + sig.error : '规则信号只说明“现在符合哪些技术条件”，不代表会涨或会跌。每条规则过去准不准，可以在个股页查看。'}</p>
            <div className="mt-s"><Meta meta={w.data.meta} /></div>
          </div></>)}
    </section>
  )
}

// ---------- 持仓 ----------
const BLANK = { symbol: '', shares: 100, cost: '', buy_date: '', note: '' }
function Positions() {
  const p = useApi('/positions')
  const [form, setForm] = useState(BLANK)
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [gone, setGone] = useState(null)
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value })
  const put = (r) => post('/positions', { symbol: r.symbol, shares: +r.shares, cost: +r.cost, buy_date: r.buy_date || null, note: r.note || '' })
  const save = async (e) => {
    e.preventDefault(); setBusy(true)
    try { await put(form); toast('已记下'); setForm(BLANK); setOpen(false); p.reload() } catch (x) { toast(x.message, 'err') }
    setBusy(false)
  }
  const remove = (r) => del('/positions/' + r.id).then(() => { setGone(r); p.reload() }).catch((e) => toast(e.message, 'err'))
  const rows = p.data?.data || []
  const priced = rows.filter((r) => r.price != null)
  const tot = priced.reduce((a, r) => ({ mv: a.mv + r.market_value, pnl: a.pnl + r.pnl, today: a.today + r.today_pnl, cost: a.cost + r.cost * r.shares }), { mv: 0, pnl: 0, today: 0, cost: 0 })
  const show = open || (!p.loading && !p.error && rows.length === 0)
  return (
    <section aria-label="持仓">
      {gone && <Undo onUndo={() => put(gone).then(() => { setGone(null); p.reload() })}>已删除{tidy(gone.name)}这笔记录</Undo>}
      {rows.length > 0 && <div className="tl-head" style={{ alignItems: 'center' }}>
        <dl className="tl-nums">{priced.length > 0 ? <>
          <div className="lead"><dt>一共{tot.pnl < 0 ? '亏' : '赚'}了</dt><dd className={cls(tot.pnl)}>{gain(tot.pnl, 0)}</dd></div>
          <div><dt>收益率</dt><dd className={cls(tot.pnl)}>{tot.cost ? pct(tot.pnl / tot.cost) : '—'}</dd></div>
          <div><dt>当天</dt><dd className={cls(tot.today)}>{gain(tot.today, 0)}</dd></div>
          <div><dt>现在值</dt><dd>{yuan(tot.mv)}</dd></div>
          <div><dt>花的成本</dt><dd>{yuan(tot.cost)}</dd></div>
        </> : <div><dt>花的成本</dt><dd>{yuan(rows.reduce((a, r) => a + r.cost * r.shares, 0))}</dd></div>}</dl>
        {!open && <button className="btn primary" onClick={() => setOpen(true)}>记一笔持仓</button>}
      </div>}
      <NoQuote n={rows.length - priced.length} all={priced.length === 0} busy={p.loading} onRetry={p.reload}>{priced.length ? '上面的合计没有算它们。' : '盈亏先算不了。'}</NoQuote>
      {show && <form className="card tl-gap" style={{ marginBottom: 14, maxWidth: 760 }} onSubmit={save}>
        <div><b>把你在券商买的股票记在这里</b><p className="muted">平台不连接证券账户，要手动记。只存在这台电脑里。</p></div>
        <div className="grid g3" style={{ alignItems: 'end' }}>
          <StockField value={form.symbol} onPick={(s) => setForm({ ...form, symbol: s.symbol })} />
          <label className="f">多少股<input className="input" type="number" min="1" step="any" inputMode="numeric" required value={form.shares} onChange={set('shares')} /></label>
          <label className="f">每股成本（元）<input className="input" type="number" min="0.001" step="any" inputMode="decimal" required value={form.cost} onChange={set('cost')} /></label>
          <label className="f">哪天买的（可不填）<input className="input" type="date" value={form.buy_date} onChange={set('buy_date')} /></label>
          <label className="f">备注（可不填）<input className="input" maxLength={60} value={form.note} onChange={set('note')} /></label>
        </div>
        <div className="row"><button className="btn primary" disabled={busy || !form.symbol || !form.cost}>{busy ? '保存中…' : '记下来'}</button>{rows.length > 0 && <button type="button" className="btn quiet" onClick={() => setOpen(false)}>取消</button>}</div>
      </form>}
      {p.loading && !p.data ? <Loading /> : p.error ? <ErrorBox error={p.error} onRetry={p.reload} /> : rows.length > 0 && (
        <div className="card">
          <div className="scroll"><table className="t tl-pin"><thead><tr><th>股票</th><th className="r">盈亏</th><th className="r">收益率</th><th className="r">当天涨跌</th><th className="r">现价</th><th className="r">成本</th><th className="r">股数</th><th className="r">市值</th><th>买入日</th><th>备注</th><th><span className="sr">操作</span></th></tr></thead>
            <tbody>{rows.map((r) => { const ok = r.price != null; return (
              <tr key={r.id}><td><Who symbol={r.symbol} name={r.name} /></td><td className={'r ' + (ok ? cls(r.pnl) : '')}><b>{ok ? gain(r.pnl) : '—'}</b></td><td className={'r ' + (ok ? cls(r.pnl_pct) : '')}>{ok ? pct(r.pnl_pct) : '—'}</td>
                <td className="r"><Pct value={r.pct_chg} /></td><td className="r">{fmt(r.price)}</td><td className="r">{fmt(r.cost, 3)}</td><td className="r">{num(r.shares)}</td><td className="r">{ok ? money(r.market_value) : '—'}</td>
                <td>{r.buy_date || '—'}</td><td className="wrap">{r.note}</td><td className="r"><button className="btn icon quiet" aria-label={'删除' + tidy(r.name)} title="删除" onClick={() => remove(r)}><Trash2 size={16} /></button></td></tr>) })}</tbody></table></div>
          <p className="faint mt">盈亏按现价减成本算，没有扣卖出时的手续费和印花税。</p>
          <div className="mt-s"><Meta meta={p.data?.meta} /></div>
        </div>)}
    </section>
  )
}

// ---------- 风险 ----------
function Risk() {
  const [src, setSrc] = useState('positions')
  const r = useApi('/portfolio/risk?source=' + src)
  const d = r.data?.data
  const top = d?.risk_contribution && [...d.risk_contribution].sort((a, b) => b.rc_pct - b.weight - (a.rc_pct - a.weight))[0]
  const bars = d?.risk_contribution && [...d.risk_contribution].sort((a, b) => b.rc_pct - a.rc_pct)
  const max = bars && Math.max(...bars.flatMap((x) => [x.weight, x.rc_pct]))
  return (
    <section aria-label="风险">
      <div style={{ marginBottom: 14 }}><Seg label="看哪个账户" value={src} onChange={setSrc} options={[['positions', '我记的持仓'], ['paper', '模拟账户']]} /></div>
      {r.loading ? <Loading text="正在算…要先取每只股票近一年的走势，第一次会慢一点" /> : r.error ? <ErrorBox error={r.error} onRetry={r.reload} /> : d?.error ? (
        <div className="card"><Empty icon={Wallet} title={d.error === '暂无持仓' ? '还没有持仓，算不了风险' : '现在算不了'}>
          {d.error !== '暂无持仓' ? d.error : src === 'positions' ? <a href={to('portfolio', 'positions')}>先去记一笔持仓</a> : <a href={to('paper')}>先去模拟交易买一只</a>}</Empty></div>) : d && (
        <>
          <p className="tl-say">按过去一年估算，大约每 20 个交易日里有 1 天，会亏掉 <span className="down">{yuan(d.var95_amount)}</span>以上</p>
          <p className="tl-lead">这是现在这些股票总市值（{yuan(d.total_value)}）的 {pct(d.var95_1d, 2, false)}。真碰上那样的日子，平均要亏 <b>{yuan(d.cvar95_amount)}</b>（{pct(d.cvar95_1d, 2, false)}）。估算只看过去一年，遇到大跌时实际可能更糟。</p>
          {d.missing_quotes?.length > 0 && <div className="notice mt">有 {d.missing_quotes.length} 只没取到报价，没有算进去：{d.missing_quotes.join('、')}</div>}
          {d.warnings.length > 0 && <div className="notice mt"><b>要留意</b><ul style={{ margin: '4px 0 0', paddingLeft: '1.2em' }}>{d.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul></div>}
          <div className="grid g2 mt">
            <div className="card">
              <h3>风险主要来自谁</h3>
              {top && bars.length > 1 && <p className="muted" style={{ marginBottom: 14 }}>{top.rc_pct - top.weight > 0.03 ? `${tidy(top.name)}占市值 ${pct(top.weight, 0, false)}，却占了 ${pct(top.rc_pct, 0, false)} 的风险。` : '每只股票带来的风险，和它占的钱差不多。'}</p>}
              <div className="tl-bars">{bars.map((x) => (
                <div key={x.symbol}><div className="who"><a className="who" style={{ color: 'inherit' }} href={to('stock', x.symbol)}>{tidy(x.name)}</a></div>
                  <div className="bar"><span>市值</span><span><i style={{ width: (x.weight / max) * 100 + '%' }} /></span><span>{pct(x.weight, 0, false)}</span></div>
                  <div className="bar risk"><span>风险</span><span><i style={{ width: (Math.max(x.rc_pct, 0) / max) * 100 + '%' }} /></span><span>{pct(x.rc_pct, 0, false)}</span></div></div>))}</div>
              {Object.keys(d.industry_exposure || {}).length > 0 && <><h3 style={{ margin: '22px 0 8px' }}>分布在哪些行业 <span className="sub">巨潮行业分类</span></h3>
                <div className="row" style={{ gap: 8 }}>{Object.entries(d.industry_exposure).sort((a, b) => b[1] - a[1]).map(([k, v]) => <span key={k} className="tag">{k} {pct(v, 0, false)}</span>)}</div></>}
            </div>
            <div className="card">
              <h3>是不是一起涨跌</h3>
              {d.names.length < 2 ? <p className="muted">至少要有 2 只股票才能比较。</p> : <>
                <p className="muted" style={{ marginBottom: 10 }}>越接近 1，越是同涨同跌，放在一起起不到分散作用。接近 0 才算各走各的。</p>
                <div className="scroll"><table className="tl-heat" style={{ width: '100%', maxWidth: 100 + d.names.length * 110 }}><thead><tr><td /><>{d.names.map((n, i) => <th key={i} scope="col">{tidy(n)}</th>)}</></tr></thead>
                  <tbody>{d.corr.map((row, i) => <tr key={i}><th scope="row">{tidy(d.names[i])}</th>{row.map((v, j) => <td key={j} style={i === j ? { color: 'var(--text-3)', fontWeight: 400 } : { background: `color-mix(in srgb, var(${v < 0 ? '--s2' : '--s1'}) ${Math.round(Math.min(1, Math.abs(v)) * 60)}%, var(--panel-2))` }}>{fmt(v)}</td>)}</tr>)}</tbody></table></div></>}
            </div>
          </div>
          <div className="card mt">
            <h3>其他指标</h3>
            <div className="scroll"><table className="t tl-defs"><tbody>
              {[['年化波动率', pct(d.annual_vol, 1, false), '一年里上下晃动的幅度，越大越颠簸'],
                ['历史最大回撤', pct(d.max_drawdown_hist, 1, false), '照现在的仓位回看过去一年，从最高点最多跌掉多少'],
                ['Beta（对沪深300）', fmt(d.beta), '大盘涨跌 1%，这些股票平均跟着动百分之几'],
                ['有效持仓数', fmt(d.effective_n, 1), `看起来有 ${d.names.length} 只，按钱的集中程度算，相当于平均分在这么多只上`],
                ['VaR 95%（1 天）', pct(d.var95_1d, 2, false) + '，' + yuan(d.var95_amount), '20 天里大约有 1 天，亏损会超过这个数'],
                ['CVaR 95%（1 天）', pct(d.cvar95_1d, 2, false) + '，' + yuan(d.cvar95_amount), '真碰上那 1 天，平均亏这么多']].map(([k, v, t]) => <tr key={k}><td>{k}</td><td className="r">{v}</td><td>{t}</td></tr>)}
            </tbody></table></div>
            <p className="faint mt">{d.method}数据从 {d.sample.start} 到 {d.sample.end}，共 {d.sample.days} 个交易日。</p>
          </div>
        </>)}
    </section>
  )
}

const TABS = [['watch', '自选'], ['positions', '持仓'], ['risk', '风险']]
export default function Portfolio({ arg }) {
  const tab = TABS.some(([k]) => k === arg) ? arg : 'watch'
  useTitle(TABS.find(([k]) => k === tab)[1])
  return (
    <div className="tl-page">
      <header className="tl-head"><div><h1>自选和持仓</h1><p>盯着哪些股票、手上有哪些、放在一起有多大风险。</p></div></header>
      <nav className="tabs" aria-label="自选和持仓">{TABS.map(([k, l]) => <button key={k} aria-current={tab === k ? 'page' : undefined} className={tab === k ? 'on' : ''} onClick={() => go('portfolio', k === 'watch' ? '' : k)}>{l}</button>)}</nav>
      {tab === 'watch' ? <Watchlist /> : tab === 'positions' ? <Positions /> : <Risk />}
      <Disclaimer />
    </div>
  )
}
