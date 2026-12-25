import { useEffect, useState } from 'react'
import { ArrowRight, Star } from 'lucide-react'
import { api, fmt, go, pct, saveSettings, settings, tidy, to, useApi, yuan } from '../../api'
import { Disclaimer, Dots, Empty, Meta, Pct, Skeleton, Spark, StockSearch, Ten, Term, toast, useTitle } from '../../components/ui'
import './home.css'

const TAG = { 涨停: 't-up', 跌停: 't-down', 停牌: 't-warn', 新股: 't-warn' }

function Hero({ d, error, reload }) {
  const m = d?.market, s = d?.session
  if (!d && !error) return <section className="field" style={{ minHeight: 340 }} role="status" aria-label="加载中"><h1 style={{ opacity: .6 }}>正在看今天的行情…</h1></section>
  if (!m && d?.refreshing) return <section className="field" style={{ minHeight: 340 }} role="status"><h1>正在下载今天的行情</h1><p className="lead mt">第一次打开要多等一会儿，通常十几秒。下好了会自动显示。</p></section>
  if (!m) return (
    <section className="field"><h1>暂时取不到行情</h1><p className="lead mt">{error || d.errors?.[0] || '免费数据源没有回应。'}过几分钟再试通常就好。</p>
      <button className="btn mt" onClick={reload}>再试一次</button></section>
  )
  return (
    <section className={'field hero ' + m.tone}>
      <div>
        <div className="when"><span>{s.label}</span><span>{s.state}</span>{s.next_label && <span>{s.next_label}</span>}</div>
        <h1>{m.title}</h1>
        <p className="lead">{m.text}</p>
      </div>
      <div className="pic"><Ten up={m.up10} down={m.down10} /><p>每 10 只股票里，约 {m.up10} 只涨、{m.down10} 只跌</p></div>
      {d.indices?.length > 0 && <div className="idx">{d.indices.map((i) => <div key={i.symbol}><span>{i.name}</span><b>{fmt(i.price)}</b><Pct value={i.pct_chg} plain /></div>)}</div>}
    </section>
  )
}

/** 第一次打开时问两件事；不想填就点“以后再说”，以后在设置里也能改。 */
function Setup() {
  const s = settings.use()
  const [budget, setBudget] = useState('')
  const [more, setMore] = useState(false)
  if (!s || s.onboarded) return null
  const save = (skip) => saveSettings(skip ? { onboarded: true } : { onboarded: true, budget: budget ? Number(budget) : null, boards: more ? ['主板', '创业板', '科创板'] : ['主板'] })
    .then(() => toast(skip ? '好的，以后可以在右上角“设置”里填' : '记住了，找股票时会先排除你买不起、买不了的')).catch((e) => toast(e.message, 'err'))
  return (
    <section className="card setup" aria-label="第一次使用">
      <div>
        <h3>先说两件事，找股票时就只看你买得起、买得了的</h3>
        <form onSubmit={(e) => { e.preventDefault(); save(false) }}>
          <label className="f">打算拿多少钱买股票（元）<input className="input" style={{ width: 170 }} type="number" min="1" inputMode="numeric" placeholder="可以不填" value={budget} onChange={(e) => setBudget(e.target.value)} /></label>
          <label className="check" style={{ minHeight: 44 }}><input type="checkbox" checked={more} onChange={(e) => setMore(e.target.checked)} />我已经开通了创业板和科创板</label>
          <div className="row"><button className="btn primary">记住</button><button type="button" className="btn quiet" onClick={() => save(true)}>以后再说</button></div>
        </form>
      </div>
    </section>
  )
}

function Mine() {
  const { data, loading } = useApi('/mine', [], { live: true })
  const rows = data?.data.watch
  if (loading && !rows) return <Skeleton rows={1} height={92} />
  if (!rows?.length) return (
    <div className="card"><Empty icon={Star} title="还没有关注的股票">搜一只你听说过的，打开后点“关注”，以后在这里一眼就能看到。
      <div style={{ maxWidth: 420, margin: '16px auto 0', textAlign: 'left' }}><StockSearch wide onPick={(s) => go('stock', s.symbol)} placeholder="例如 贵州茅台 或 600519" /></div></Empty></div>
  )
  return (
    <div className="mine">{rows.slice(0, 8).map((r) => (
      <a key={r.symbol} href={to('stock', r.symbol)}>
        <span className="n">{tidy(r.name)}</span>
        <span className="row" style={{ gap: 8 }}><span className="p">{fmt(r.price)}</span>{r.tag === '停牌' ? <span className="tag t-warn">停牌</span> : <Pct value={r.pct_chg} />}</span>
        <Spark values={r.spark} width={84} height={40} />
      </a>))}
    </div>
  )
}

function Hot({ hot }) {
  const [odds, setOdds] = useState({})
  const [all, setAll] = useState(false)
  const rows = all ? hot.rows : hot.rows.slice(0, 5)
  const ids = rows.map((r) => r.symbol).join()
  useEffect(() => { // 一只一只来：第一次要下载历史数据，同时请求太多会被免费数据源限制
    let stop = false
    ;(async () => {
      for (const c of ids.split(',')) {
        if (stop) return
        if (odds[c]) continue
        const o = await api(`/stock/${c}/odds`).then((r) => r.data).catch(() => ({ failed: true }))
        if (!stop) setOdds((p) => ({ ...p, [c]: o }))
      }
    })()
    return () => { stop = true }
  }, [ids])
  const done = rows.filter((r) => odds[r.symbol])
  const better = done.filter((r) => odds[r.symbol].verdict === 'better')
  return (
    <>
      <div className="notice info" style={{ marginBottom: 12 }}><b>哪只更可能涨？</b>{done.length < rows.length ? `正在翻它们的历史，${done.length}/${rows.length}…`
        : better.length === 0 ? `这 ${rows.length} 只都看不出来。上热搜只说明很多人在看，不说明会涨。`
          : `${better.map((r) => tidy(r.name)).join('、')}过去在类似情况后比平常好一点，其余看不出差别。一次看好几只，碰巧出现一两只很正常，别当成买入理由。`}</div>
      <ol className="hot">{rows.map((r) => { const o = odds[r.symbol]; return (
        <li key={r.symbol}>
          <span className="k">{r.rank}</span>
          <div className="t"><a href={to('stock', r.symbol)}>{tidy(r.name)}</a>
            {(r.tag || !r.can_buy) && <div className="tags">{r.tag && <span className={'tag ' + (TAG[r.tag] || '')}>{r.tag}</span>}{!r.can_buy && <span className="tag t-warn" title={r.buy_note}>{r.board === '主板' ? '你买不了' : r.board + '，你买不了'}</span>}</div>}
            {r.lot_cost != null && <div className="lot">买<Term>一手</Term>约 {yuan(r.lot_cost)}</div>}</div>
          <div className="r"><b>{fmt(r.price)}</b>{r.tag !== '停牌' && <Pct value={r.pct_chg} />}</div>
          <div className="w"><p>{r.why}</p>{r.care && <p className="c">{r.care}</p>}</div>
          <div className="o">{!o ? <span className="faint"><span className="spin" /> 正在翻它过去的走势</span>
            : o.failed || o.up10 == null ? <span className="muted">{o.failed ? '历史数据暂时下载不了。' : o.text}</span>
              : <><Dots n={o.up10} /><span className="muted">过去出现类似情况后，10 次约有 {o.up10} 次涨；平常约 {o.base10} 次。</span></>}</div>
        </li>) })}</ol>
      {hot.rows.length > 5 && !all && <button className="btn mt" onClick={() => setAll(true)}>再看 {hot.rows.length - 5} 只</button>}
    </>
  )
}

function Report() {
  const { data } = useApi('/hot/report', [], { live: true })
  const d = data?.data
  if (!d?.latest && !d?.follow) return null
  const l = d.latest, f = d.follow
  const md = (x) => x && `${+x.slice(5, 7)} 月 ${+x.slice(8, 10)} 日`
  return (
    <>
      <div className="sec"><h2>上了热搜之后，真的涨了吗</h2></div>
      <div className="report">
        {l && <div className="card">
          <p className="say">{md(l.list_date)}的热搜前 {l.n} 只，下一个交易日 {l.up} 只涨、{l.down} 只跌</p>
          <Ten up={l.up} down={l.down} label={`${l.n} 只里 ${l.up} 只涨、${l.down} 只跌`} />
          <p className="muted">平均 <Pct value={l.avg * 100} />，结果来自 {md(l.result_date)}的收盘价。</p>
        </div>}
        {f && <div className="card">
          <p className="say">{f.enough ? `每次都跟着买，${f.n} 次里 ${f.win} 次赚` : '记录还太少，先别下结论'}</p>
          <p className="muted mt">{f.text}</p>
          {f.enough && <p className="mt-s">平均每次 <b className="num">{pct(f.avg)}</b>，还没扣手续费。</p>}
          <p className="faint mt-s">{f.rule}</p>
        </div>}
      </div>
    </>
  )
}

export default function Home() {
  useTitle('')
  const { data, error, reload } = useApi('/home', [], { live: true })
  const d = data?.data
  return (
    <>
      <Hero d={d} error={error} reload={reload} />
      <Setup />
      <div className="sec"><h2>我关注的</h2><span className="spacer" /><a href={to('portfolio')}>全部和持仓</a></div>
      <Mine />
      <div className="sec"><h2>大家都在搜</h2><span className="sub">为什么火，要小心什么</span></div>
      {!d && !error ? <Skeleton rows={4} height={96} /> : d?.hot?.rows?.length ? <Hot hot={d.hot} /> : <div className="card muted">今天的热搜榜暂时取不到。不会拿别的名单冒充，过一会儿再来看。</div>}
      <Report />
      <div className="card nudge"><div><b>看中一只又不敢买？</b><p className="muted">先用假钱按真实价格试一遍，亏了也没关系。</p></div><a className="btn primary" href={to('paper')}>用假钱练手<ArrowRight size={18} aria-hidden /></a></div>
      <div className="mt">{data && <Meta meta={data.meta} extra={<a href={to('about')}>数据从哪来</a>} />}</div>
      <Disclaimer />
    </>
  )
}
