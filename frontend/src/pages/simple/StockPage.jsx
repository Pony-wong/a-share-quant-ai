import { useMemo, useState } from 'react'
import { ArrowRight, CircleCheck, CircleHelp, CircleMinus, TriangleAlert } from 'lucide-react'
import { fmt, pct, tidy, to, useApi, yuan } from '../../api'
import { baseAxis, Disclaimer, Dots, EChart, ErrorBox, FollowButton, Loading, Meta, Pct, Seg, Term, tooltip, useTitle, YearBar } from '../../components/ui'
import './home.css'

const LEVEL = { good: [CircleCheck, '不错'], warn: [TriangleAlert, '要小心'], neutral: [CircleMinus, '一般'], none: [CircleHelp, '没有数据'] }
const RANGES = [[22, '一个月'], [66, '三个月'], [0, '一年']]

function Price({ line, year, price, theme }) {
  const [n, setN] = useState(0)
  const option = useMemo(() => (p) => {
    const date = n ? line.date.slice(-n) : line.date, close = n ? line.close.slice(-n) : line.close
    return {
      grid: { left: 8, right: 8, top: 14, bottom: 4, containLabel: true },
      tooltip: tooltip(p, { axisPointer: { type: 'line', lineStyle: { color: p.text3 } }, valueFormatter: (v) => fmt(v) + ' 元' }),
      xAxis: { type: 'category', data: date, boundaryGap: false, ...baseAxis(p), axisLabel: { color: p.text3, fontSize: 12, hideOverlap: true, formatter: (v) => v.slice(5) } },
      yAxis: { type: 'value', scale: true, splitNumber: 4, ...baseAxis(p), axisLine: { show: false } },
      series: [{ name: '收盘价', type: 'line', data: close, showSymbol: false, symbolSize: 9, lineStyle: { width: 2.5, color: p.accent }, itemStyle: { color: p.accent } }],
    }
  }, [line, n])
  if (!line?.date?.length) return null
  const k = n ? line.close.slice(-n) : line.close
  const chg = k[k.length - 1] / k[0] - 1
  return (
    <section className="card">
      <div className="row" style={{ justifyContent: 'space-between', marginBottom: 6 }}><h3 style={{ margin: 0 }}>这段时间的价格</h3><Seg label="时间范围" value={n} options={RANGES} onChange={setN} /></div>
      <p className="muted">从 {line.date[line.date.length - k.length]} 到现在{' '}<Pct value={chg * 100} /></p>
      <EChart option={option} height={300} theme={theme} label={`收盘价走势，${chg >= 0 ? '涨' : '跌'}了 ${pct(Math.abs(chg), 1, false)}`} />
      <YearBar year={year} price={price} />
    </section>
  )
}

function Cost({ c, d }) {
  if (!c) return null
  return (
    <section className="card">
      <h3><span>买<Term>一手</Term>要多少钱</span></h3>
      <div className="lots">{yuan(c.amount)}</div>
      <p className="muted">一手 {c.lot} 股{c.budget != null && (c.affordable_lots > 0 ? `，你的预算最多买 ${c.affordable_lots} 手` : '，超过了你的预算')}</p>
      <table className="bill"><tbody>
        <tr><th scope="row">买和卖的<Term word="佣金">手续费</Term></th><td>{yuan(c.buy_fee + c.sell_fee, 2)}</td></tr>
        <tr><th scope="row">要涨到多少才不亏</th><td>{fmt(c.breakeven_price)} 元<small>也就是先涨 {pct(c.breakeven_pct, 2, false)}</small></td></tr>
        <tr><th scope="row">一天最多亏多少</th><td>{c.day_max_loss == null ? '没有上限' : '约 ' + yuan(c.day_max_loss)}<small>{c.day_limit_pct == null ? '新股前几天不设涨跌幅' : <>碰到<Term word="涨跌停">跌停</Term>，跌 {pct(c.day_limit_pct, 0, false)}</>}</small></td></tr>
      </tbody></table>
      {!d.suspended && <a className="btn primary mt" style={{ width: '100%' }} href={to('paper', d.symbol)}>先用假钱试试<ArrowRight size={18} aria-hidden /></a>}
    </section>
  )
}

function Odds({ data, error, loading, reload }) {
  const o = data?.data
  return (
    <section className="card">
      <h3>过去类似情况下，后来涨了吗</h3>
      {loading && !o ? <Loading text="正在翻历史" /> : error ? <ErrorBox error={error} onRetry={reload} /> : <>
        {o.up10 != null && <div className="cmp"><span>类似情况</span><Dots n={o.up10} /><b>10 次约 {o.up10} 次涨</b><span className="muted">平常</span><Dots n={o.base10} label={`平常 10 次里约 ${o.base10} 次`} /><span className="muted">10 次约 {o.base10} 次涨</span></div>}
        <p className="muted">{o.text}</p>
      </>}
    </section>
  )
}

export default function StockPage({ code, theme, onPro }) {
  const { data, error, loading, reload } = useApi(`/stock/${code}/plain`, [], { live: true })
  const odds = useApi(`/stock/${code}/odds`, [], { live: true })
  const d = data?.data
  useTitle(d ? tidy(d.name) : code)
  if (error && !d) return <ErrorBox error={error} onRetry={reload} />
  if (loading && !d) return <><section className="field" style={{ minHeight: 280 }}><h1 style={{ opacity: .6 }}>{code}</h1><p className="lead mt" role="status">正在整理。第一次看这只股票要下载历史数据，大约 5 到 20 秒。</p></section></>
  const name = tidy(d.name) || code
  const notices = odds.data?.data?.notices || []
  return (
    <>
      <section className={'field stock-top ' + (d.suspended ? '' : d.tone || '')}>
        <div>
          <h1>{name}<small>{code}</small></h1>
          <div className="chips"><span className="chip">{d.board}</span>{d.tag && <span className="chip">{d.tag}</span>}{d.state_label && <span className="chip">{d.state_label}</span>}</div>
        </div>
        <div className="now"><b>{fmt(d.price)}</b>{!d.suspended && <Pct value={d.pct_chg} plain size={22} />}</div>
        <div className="foot">
          <p className="lead">{d.headline}</p>
          <div className="row"><FollowButton symbol={code} name={name} followed={d.followed} /><button className="btn ghost" onClick={onPro}>看专业图表</button></div>
        </div>
      </section>
      {!d.can_buy && d.buy_note && <div className="notice mt" role="note"><b>你现在买不了这只。</b>{d.buy_note}</div>}
      <div className="two">
        <div className="stack">
          <section className="card">
            <h3>这家公司怎么样</h3>
            <dl className="qas">{d.items.map((i) => { const [I, t] = LEVEL[i.level] || LEVEL.none; return (
              <div key={i.key}><I size={22} className={'lv-' + i.level} aria-label={t} role="img" /><dt>{i.question}</dt><dd><div className="a">{i.answer}</div><p className="muted">{i.detail}</p></dd></div>) })}</dl>
          </section>
        </div>
        <div className="stack">
          <Cost c={d.cost} d={d} />
          <Odds {...odds} />
          {notices.length > 0 && <section className="card"><h3>最近的公告</h3><ul className="news">{notices.map((n) => <li key={n.url + n.title}><a href={n.url} target="_blank" rel="noreferrer">{n.title}</a></li>)}</ul></section>}
        </div>
      </div>
      <div className="mt"><Price line={d.line} year={d.year} price={fmt(d.price)} theme={theme} /></div>
      <p className="muted mt">{d.note}</p>
      <div className="mt-s"><Meta meta={data.meta} extra={<a href={to('about')}>数据从哪来</a>} /></div>
      <Disclaimer />
    </>
  )
}
