import { useMemo, useState } from 'react'
import { useApi, post, fmt, pct, pctRaw, cls, money } from '../api'
import { EChart, ErrorBox, Loading, Meta, Seg, Disclaimer, Signal, baseAxis, tooltip, StockSearch } from '../components/ui'
import KChart from '../components/KChart'
import { go } from '../App'

function Quote({ code }) {
  const { data, error } = useApi('/quote?symbols=' + code)
  const q = data?.data?.[code]
  if (error) return <ErrorBox error={error} />
  if (!q) return <Loading />
  return (
    <div className="card">
      <div className="row" style={{ alignItems: 'baseline', gap: 14 }}>
        <span style={{ fontSize: 20, fontWeight: 700 }}>{q.name}</span><span className="mono muted">{code}</span>
        <span className={'big ' + cls(q.pct_chg)}>{fmt(q.price)}</span>
        <span className={cls(q.pct_chg)}>{q.change > 0 ? '+' : ''}{fmt(q.change)} {pctRaw(q.pct_chg)}</span>
        {q.suspended && <span className="tag risk">停牌</span>}
        {q.name?.includes('ST') && <span className="tag risk">风险警示</span>}
        <span className="spacer" />
        <button className="btn sm" onClick={() => post('/watchlist', { symbol: code }).then(() => alert('已加入自选'))}>⭐ 加自选</button>
        <button className="btn sm" onClick={() => go('backtest', code)}>⏱ 回测</button>
        <button className="btn sm" onClick={() => go('predict', code)}>🤖 AI预测</button>
        <button className="btn sm" onClick={() => go('paper', code)}>🎮 模拟交易</button>
        <button className="btn sm" onClick={() => go('alerts', code)}>🔔 设预警</button>
      </div>
      <div className="stats mt">
        {[['今开', fmt(q.open)], ['昨收', fmt(q.prev_close)], ['最高', fmt(q.high)], ['最低', fmt(q.low)], ['涨停价', fmt(q.limit_up)], ['跌停价', fmt(q.limit_down)],
          ['成交量', money(q.volume) + '股'], ['成交额', money(q.amount)], ['换手率', pctRaw(q.turnover_rate).replace('+', '')], ['量比', fmt(q.volume_ratio)],
          ['市盈率TTM', fmt(q.pe_ttm)], ['市净率', fmt(q.pb)], ['总市值', money(q.total_mv)], ['流通市值', money(q.float_mv)], ['振幅', fmt(q.amplitude) + '%']].map(([k, v]) => (
          <div className="stat" key={k}><span className="k">{k}</span><span className="v" style={{ fontSize: 14 }}>{v}</span></div>))}
      </div>
      <div className="mt"><Meta meta={data.meta} extra={<span>报价时间：{q.time?.replace('T', ' ').slice(0, 19)}</span>} /></div>
    </div>
  )
}

function Chart({ code, theme }) {
  const [period, setPeriod] = useState('daily')
  const [adjust, setAdjust] = useState('qfq')
  const [overlay, setOverlay] = useState('ma')
  const [sub, setSub] = useState('macd')
  const [markers, setMarkers] = useState(true)
  const { data, error, loading, reload } = useApi(`/kline/${code}?period=${period}&adjust=${adjust}`)
  return (
    <div className="card mt">
      <div className="row" style={{ marginBottom: 8 }}>
        <Seg value={period} onChange={setPeriod} options={[['daily', '日K'], ['weekly', '周K'], ['monthly', '月K']]} />
        <Seg value={adjust} onChange={setAdjust} options={[['qfq', '前复权'], ['hfq', '后复权'], ['none', '不复权']]} />
        <Seg value={overlay} onChange={setOverlay} options={[['ma', 'MA'], ['ema', 'EMA'], ['boll', 'BOLL'], ['none', '无']]} />
        <Seg value={sub} onChange={setSub} options={[['macd', 'MACD'], ['kdj', 'KDJ'], ['rsi', 'RSI'], ['atr', 'ATR'], ['obv', 'OBV']]} />
        {period === 'daily' && <label className="row faint"><input type="checkbox" checked={markers} onChange={(e) => setMarkers(e.target.checked)} />条件触发标记</label>}
      </div>
      {loading && !data ? <Loading text="加载 K 线（首次需下载全部历史，约 5–20 秒）…" /> : error ? <ErrorBox error={error} onRetry={reload} /> :
        data && <><KChart data={data.data} overlay={overlay} sub={sub} showMarkers={markers} theme={theme} />
          <Meta meta={data.meta} extra={<span>复权：{{ qfq: '前复权（以最新价为基准）', hfq: '后复权（以上市首日为基准）', none: '不复权（真实成交价）' }[adjust]}</span>} /></>}
    </div>
  )
}

function HistStat({ h }) {
  const s = h?.signal, b = h?.baseline
  if (!s || !s.n) return <span className="faint">无历史触发</span>
  return (
    <span>
      n={s.n}（独立 {s.n_independent ?? '—'}），胜率 <b>{pct(s.win_rate, 0, false)}</b> <span className="faint">[{pct(s.win_ci?.[0], 0, false)}–{pct(s.win_ci?.[1], 0, false)}]</span>，
      均值 <b className={cls(s.mean)}>{pct(s.mean)}</b>{' '}
      <span className={s.significant ? 'up' : 'faint'}>{s.significant ? '与基线差异显著' : '与基线差异不显著'}</span>
      <span className="faint">　｜ 基线：胜率 {pct(b.win_rate, 0, false)}，均值 {pct(b.mean)}</span>
    </span>
  )
}

function Signals({ code }) {
  const { data, error, loading, reload } = useApi('/stock/' + code + '/signals')
  if (loading) return <Loading text="计算信号与历史表现…" />
  if (error) return <ErrorBox error={error} onRetry={reload} />
  const d = data.data
  if (d.error) return <div className="notice">{d.error}</div>
  const color = d.decision === '偏多条件触发' ? 'up' : d.decision === '偏空条件触发' ? 'down' : 'muted'
  return (
    <div>
      <div className="row" style={{ gap: 18 }}>
        <div><div className="faint">技术条件汇总（{d.date} 收盘）</div><div className={'big ' + color}>{d.decision}</div></div>
        <div><div className="faint">综合得分</div><div className="big">{fmt(d.score)}</div></div>
        <div style={{ flex: 1 }} className="muted">{d.decision_note}<div className="faint">{d.method}</div></div>
      </div>
      <h4>触发依据与历史表现 <span className="faint">（本股历史上触发后 T+1 开盘买入、持有 5/10/20 日的收益统计）</span></h4>
      {d.active.length === 0 && <div className="faint">最近 3 个交易日没有规则触发。</div>}
      {d.active.map((a) => (
        <div key={a.id} className="card" style={{ marginBottom: 8, background: 'var(--panel-2)' }}>
          <div className="row"><Signal kind={a.kind}>{a.name}</Signal><span>{a.reason}</span><span className="faint">{a.days_ago === 0 ? '今日' : a.days_ago + ' 日前'}触发 · 规则：{a.logic} · 权重 {a.weight}</span></div>
          {a.history && <div className="faint" style={{ marginTop: 6 }}>
            {['5', '10', '20'].map((h) => <div key={h}>持有 {h} 日：<HistStat h={a.history.by_horizon[h]} /></div>)}
          </div>}
        </div>
      ))}
      <h4>风险提示</h4>
      {d.risks.length === 0 ? <div className="faint">当前未触发风险规则（这不代表没有风险）。</div> :
        d.risks.map((r, i) => <div key={i} className="notice" style={{ marginBottom: 6 }}><Signal kind="risk">{r.name}</Signal> {r.reason}</div>)}
      <div className="notice info mt">{d.caveat} {data.note_adjust}</div>
      <Meta meta={data.meta} />
    </div>
  )
}

function RuleStats({ code }) {
  const { data, error, loading } = useApi('/stock/' + code + '/rule-stats')
  const [h, setH] = useState('10')
  if (loading) return <Loading />
  if (error) return <ErrorBox error={error} />
  return (
    <div>
      <div className="row"><span className="faint">持有期</span><Seg value={h} onChange={setH} options={[['5', '5日'], ['10', '10日'], ['20', '20日']]} />
        <span className="faint">“基线”= 任意交易日买入的平均表现。规则的胜率/均值显著高于基线才有信息量；卖出/风险类规则看“触发后下跌比例”。</span></div>
      <div className="scroll mt"><table className="t">
        <thead><tr><th>规则</th><th>类型</th><th>定义</th><th className="r">触发次数</th><th className="r">独立样本</th><th className="r">胜率</th><th>95%区间</th><th className="r">平均收益</th><th className="r">中位数</th><th className="r">与基线差异 t</th><th>显著?</th><th className="r">基线胜率</th><th className="r">基线均值</th></tr></thead>
        <tbody>{data.data.map((r) => {
          const s = r.by_horizon[h].signal, b = r.by_horizon[h].baseline
          return (<tr key={r.id}><td>{r.name}</td><td><Signal kind={r.kind}>{{ buy: '偏多', sell: '偏空', risk: '风险', trend: '趋势' }[r.kind]}</Signal></td><td className="faint">{r.logic}</td>
            <td className="r">{s.n || 0}</td><td className="r">{s.n_independent ?? '—'}</td><td className="r">{s.n ? pct(s.win_rate, 1, false) : '—'}</td><td className="faint">{s.n && s.win_ci ? `${pct(s.win_ci[0], 0, false)}–${pct(s.win_ci[1], 0, false)}` : ''}</td>
            <td className={'r ' + cls(s.mean)}>{s.n ? pct(s.mean) : '—'}</td><td className={'r ' + cls(s.median)}>{s.n ? pct(s.median) : '—'}</td><td className="r">{fmt(s.diff_vs_baseline_t)}</td><td>{s.n ? (s.significant ? '显著' : '否') : ''}</td>
            <td className="r faint">{pct(b.win_rate, 1, false)}</td><td className="r faint">{pct(b.mean)}</td></tr>)
        })}</tbody></table></div>
      <div className="faint mt">“独立样本”= 持有期互不重叠的触发次数，区间与 t 值都基于它计算（避免重叠样本夸大显著性）。19 条规则同时检验存在多重比较问题：即使全部无效，也预期约 1 条会“显著”。</div>
      <Meta meta={data.meta} />
    </div>
  )
}

function Financials({ code, theme }) {
  const { data, error, loading } = useApi('/stock/' + code + '/financials')
  const [showAll, setShowAll] = useState(false)
  const chart = useMemo(() => {
    if (!data) return null
    const d = data.data
    const rev = d.rows.find((r) => r.indicator === '营业总收入'), np_ = d.rows.find((r) => r.indicator === '归母净利润')
    if (!rev || !np_) return null
    const ps = d.periods.slice(0, 12).reverse()
    const idx = ps.map((p) => d.periods.indexOf(p))
    return (p) => ({
      legend: { top: 0, textStyle: { color: p.text2 } }, tooltip: tooltip(p, { axisPointer: { type: 'shadow' }, valueFormatter: (v) => (v == null ? '—' : (v / 1e8).toFixed(2) + '亿') }),
      grid: { left: 60, right: 10, top: 30, bottom: 26 },
      xAxis: { type: 'category', data: ps, ...baseAxis(p) }, yAxis: { type: 'value', ...baseAxis(p), axisLabel: { color: p.text3, formatter: (v) => (v / 1e8).toFixed(0) + '亿' } },
      series: [
        { name: '营业总收入', type: 'bar', data: idx.map((i) => rev.values[i]), itemStyle: { color: p.s[0], borderRadius: [3, 3, 0, 0] }, barGap: '10%', barMaxWidth: 18 },
        { name: '归母净利润', type: 'bar', data: idx.map((i) => np_.values[i]), itemStyle: { color: p.s[1], borderRadius: [3, 3, 0, 0] }, barMaxWidth: 18 },
      ],
    })
  }, [data])
  if (loading) return <Loading />
  if (error) return <ErrorBox error={error} />
  const d = data.data
  const rows = showAll ? d.rows : d.rows.filter((r) => r.key)
  const show = (v) => (v == null ? '—' : Math.abs(v) >= 1e6 ? money(v) : fmt(v, 3))
  return (
    <div>
      {chart && <EChart option={chart} height={240} theme={theme} />}
      <div className="row mt"><label className="row faint"><input type="checkbox" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} />显示全部 {d.rows.length} 项指标</label></div>
      <div className="scroll mt"><table className="t"><thead><tr><th>指标</th>{d.periods.slice(0, 8).map((p) => <th key={p} className="r">{p}</th>)}</tr></thead>
        <tbody>{rows.map((r) => <tr key={r.indicator}><td>{r.indicator}</td>{r.values.slice(0, 8).map((v, i) => <td key={i} className="r">{show(v)}</td>)}</tr>)}</tbody></table></div>
      <div className="notice info mt">{d.pit_note}</div>
      <Meta meta={data.meta} />
      <PitTable code={code} />
    </div>
  )
}

function PitTable({ code }) {
  const [on, setOn] = useState(false)
  const { data, error, loading } = useApi(on ? '/stock/' + code + '/fundamentals-pit' : null, [on])
  if (!on) return <div className="mt"><button className="btn" onClick={() => setOn(true)}>查看“财务时点”表（按实际公告日对齐，首次约 30 秒）</button></div>
  if (error) return <ErrorBox error={error} />
  if (loading || !data) return <Loading />
  const d = data.data
  return (
    <div className="mt">
      <h3>财务时点表 <span className="sub">每期数据从“可用日”起才能被使用（公告日的下一个交易日）</span></h3>
      <div className="scroll" style={{ maxHeight: 420 }}><table className="t">
        <thead><tr><th>报告期</th><th>公告日</th><th>可用日</th><th>日期来源</th><th className="r">ROE%</th><th className="r">ROA%</th><th className="r">营收增长%</th><th className="r">净利增长%</th><th className="r">资产负债率%</th><th className="r">每股经营现金流</th><th className="r" title="经营活动现金流净额 ÷ 净利润（新浪“经营现金净流量与净利润的比率”，实为倍数）">经营现金/净利(倍)</th></tr></thead>
        <tbody>{d.rows.map((r) => (
          <tr key={r.period}><td>{r.period}</td><td>{r.disclosed}</td><td>{r.available_from}</td><td className={r.date_source === '实际披露日' ? 'faint' : 'down'}>{r.date_source}</td>
            <td className="r">{fmt(r.roe)}</td><td className="r">{fmt(r.roa)}</td><td className="r">{fmt(r.revenue_yoy)}</td><td className="r">{fmt(r.profit_yoy)}</td>
            <td className="r">{fmt(r.debt_ratio)}</td><td className="r">{fmt(r.ocf_ps, 3)}</td><td className="r">{fmt(r.ocf_to_profit, 2)}</td></tr>))}</tbody></table></div>
      <div className="faint mt">{d.note}</div>
      <div className="notice mt">{d.policy}</div>
      <Meta meta={data.meta} />
    </div>
  )
}

function FundFlow({ code, theme }) {
  const { data, error, loading } = useApi('/stock/' + code + '/fundflow')
  const opt = useMemo(() => {
    if (!data?.data?.length) return null
    const rows = data.data.slice(-60)
    return (p) => ({
      tooltip: tooltip(p, { axisPointer: { type: 'shadow' }, valueFormatter: (v) => (v / 1e4).toFixed(0) + '万' }), grid: { left: 60, right: 10, top: 12, bottom: 26 },
      xAxis: { type: 'category', data: rows.map((r) => r['日期']), ...baseAxis(p) },
      yAxis: { type: 'value', ...baseAxis(p), axisLabel: { color: p.text3, formatter: (v) => (v / 1e8).toFixed(1) + '亿' } },
      series: [{ name: '主力净流入', type: 'bar', data: rows.map((r) => { const v = parseFloat(r['主力净流入-净额']); return { value: v, itemStyle: { color: v >= 0 ? p.up : p.down } } }) }],
    })
  }, [data])
  if (loading) return <Loading />
  if (error) return <ErrorBox error={error} />
  return <div>{opt ? <EChart option={opt} height={260} theme={theme} /> : <div className="faint">暂无数据</div>}
    <div className="faint">主力 = 超大单 + 大单（按单笔成交金额划分，是数据源的统计口径，并非真实的“机构”身份）。</div><Meta meta={data.meta} /></div>
}

function Notices({ code }) {
  const { data, error, loading } = useApi('/stock/' + code + '/notices?days=365')
  if (loading) return <Loading />
  if (error) return <ErrorBox error={error} />
  return <div><div className="scroll" style={{ maxHeight: 460 }}><table className="t"><tbody>
    {data.data.map((n, i) => <tr key={i}><td className="faint" style={{ width: 96 }}>{n.date}</td><td style={{ whiteSpace: 'normal' }}><a href={n.url} target="_blank" rel="noreferrer">{n.title}</a></td></tr>)}
  </tbody></table></div><Meta meta={data.meta} /></div>
}

function Profile({ code }) {
  const { data, error, loading } = useApi('/stock/' + code + '/profile')
  if (loading) return <Loading />
  if (error) return <ErrorBox error={error} />
  const keys = ['公司名称', '所属市场', '所属行业', '成立日期', '上市日期', '法人代表', '注册资金', '官方网站', '主营业务', '经营范围', '机构简介']
  return <div><table className="t"><tbody>{keys.filter((k) => data.data[k]).map((k) => <tr key={k}><td className="faint" style={{ width: 90 }}>{k}</td><td style={{ whiteSpace: 'normal' }}>{data.data[k]}</td></tr>)}</tbody></table><Meta meta={data.meta} /></div>
}

export default function Stock({ arg, theme }) {
  const code = /^\d{6}$/.test(arg || '') ? arg : null
  const [tab, setTab] = useState('signals')
  if (!code) return (
    <div className="card"><h3>个股行情</h3><p className="muted">输入股票代码或名称：</p><StockSearch onPick={(s) => go('stock', s.symbol)} width={360} />
      <p className="faint mt">示例：<a href="#/stock/600519">600519 贵州茅台</a>　<a href="#/stock/300750">300750 宁德时代</a>　<a href="#/stock/000001">000001 平安银行</a></p></div>)
  const tabs = [['signals', '信号分析'], ['rules', '规则历史表现'], ['fin', '财务报表'], ['flow', '资金流向'], ['notice', '公司公告'], ['profile', '公司概况']]
  return (
    <div key={code}>
      <Quote code={code} />
      <Chart code={code} theme={theme} />
      <div className="card mt">
        <div className="tabs">{tabs.map(([k, l]) => <button key={k} className={tab === k ? 'on' : ''} onClick={() => setTab(k)}>{l}</button>)}</div>
        {tab === 'signals' && <Signals code={code} />}
        {tab === 'rules' && <RuleStats code={code} />}
        {tab === 'fin' && <Financials code={code} theme={theme} />}
        {tab === 'flow' && <FundFlow code={code} theme={theme} />}
        {tab === 'notice' && <Notices code={code} />}
        {tab === 'profile' && <Profile code={code} />}
      </div>
      <Disclaimer />
    </div>
  )
}
