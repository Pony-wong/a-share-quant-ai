import { useMemo, useState } from 'react'
import { useApi, post, fmt, pct, pctRaw, cls, money } from '../api'
import { EChart, ErrorBox, Loading, Meta, Stat, Disclaimer, Seg, baseAxis, tooltip } from '../components/ui'

const STATUS = { pending: '待成交', filled: '已成交', rejected: '已拒绝', cancelled: '已撤单' }

export default function Paper({ arg, theme }) {
  const s = useApi('/paper')
  const [form, setForm] = useState({ symbol: /^\d{6}$/.test(arg || '') ? arg : '', side: 'buy', shares: 100, order_type: 'market', limit_price: '' })
  const [msg, setMsg] = useState(null)
  const q = useApi(/^\d{6}$/.test(form.symbol) ? '/quote?symbols=' + form.symbol : null)
  const quote = q.data?.data?.[form.symbol]
  const submit = async () => {
    setMsg(null)
    try {
      const o = await post('/paper/order', { ...form, shares: +form.shares, limit_price: form.limit_price ? +form.limit_price : null })
      setMsg({ ok: o.status !== 'rejected', text: `订单 #${o.id} ${STATUS[o.status]}：${o.reason || ''}` })
      s.reload()
    } catch (e) { setMsg({ ok: false, text: e.message }) }
  }
  const reset = async () => {
    const v = prompt('重置模拟账户（清空所有持仓与记录）。请输入初始资金：', '1000000')
    if (!v) return
    await post('/paper/reset', { initial_cash: +v }); s.reload()
  }
  const d = s.data
  const curve = useMemo(() => d && d.curve.length > 1 ? (p) => ({
    grid: { left: 70, right: 10, top: 10, bottom: 24 }, tooltip: tooltip(p, { valueFormatter: (v) => money(v) }),
    xAxis: { type: 'category', data: d.curve.map((c) => c.date), ...baseAxis(p) }, yAxis: { type: 'value', scale: true, ...baseAxis(p) },
    series: [{ name: '账户净值', type: 'line', data: d.curve.map((c) => c.equity), showSymbol: false, lineStyle: { width: 2, color: p.s[0] }, itemStyle: { color: p.s[0] } }],
  }) : null, [d])
  if (s.loading && !d) return <Loading />
  if (s.error) return <ErrorBox error={s.error} onRetry={s.reload} />
  const est = quote?.price ? quote.price * form.shares : null
  return (
    <div>
      <div className="notice info">🎮 模拟交易使用虚拟资金，仅修改本地数据库；<b>不连接任何证券账户，不会产生真实交易</b>。按实时报价撮合，遵循 T+1、涨跌停、申报数量规则（主板/创业板 100 股整数倍；科创板 200 股起、北交所 100 股起，1 股递增；零股一次卖出）、当日有效与真实费率。</div>
      <div className="grid g-2-1 mt">
        <div className="card">
          <h3>{d.account.name} <span className="sub">创建于 {String(d.account.created_at).slice(0, 10)}</span><span className="spacer" /><button className="btn sm" onClick={s.reload}>刷新</button><button className="btn sm danger" onClick={reset}>重置账户</button></h3>
          <div className="stats">
            <Stat k="总资产" v={money(d.equity)} /><Stat k="可用资金" v={money(d.cash)} /><Stat k="持仓市值" v={money(d.market_value)} />
            <Stat k="累计收益率" v={pct(d.total_return)} c={cls(d.total_return)} /><Stat k="已实现盈亏" v={money(d.realized_pnl)} c={cls(d.realized_pnl)} />
            <Stat k="累计费用" v={money(d.total_fees)} /><Stat k="卖出胜率" v={d.win_rate != null ? pct(d.win_rate, 0, false) : '—'} title={`${d.closed_trades} 笔卖出`} />
            <Stat k="最大回撤(日)" v={pct(d.max_drawdown, 1, false)} c="down" />
          </div>
          {curve ? <EChart option={curve} height={200} theme={theme} /> : <div className="faint mt">净值曲线按日记录，使用几天后即可看到。</div>}
        </div>
        <div className="card">
          <h3>下单</h3>
          <div className="row"><Seg value={form.side} onChange={(v) => setForm({ ...form, side: v })} options={[['buy', '买入'], ['sell', '卖出']]} />
            <Seg value={form.order_type} onChange={(v) => setForm({ ...form, order_type: v })} options={[['market', '市价'], ['limit', '限价']]} /></div>
          <div className="row mt">
            <label className="f">代码<input className="input" style={{ width: 90 }} value={form.symbol} onChange={(e) => setForm({ ...form, symbol: e.target.value.trim() })} /></label>
            <label className="f">数量（股）<input className="input" style={{ width: 90 }} type="number" step={100} value={form.shares} onChange={(e) => setForm({ ...form, shares: e.target.value })} /></label>
            {form.order_type === 'limit' && <label className="f">限价<input className="input" style={{ width: 80 }} type="number" step="0.01" value={form.limit_price} onChange={(e) => setForm({ ...form, limit_price: e.target.value })} /></label>}
          </div>
          {quote && <div className="faint mt">{quote.name} 现价 <b className={cls(quote.pct_chg)}>{fmt(quote.price)}</b>（{pctRaw(quote.pct_chg)}）　涨停 {fmt(quote.limit_up)} / 跌停 {fmt(quote.limit_down)}{est ? `　预估金额 ${money(est)}` : ''}</div>}
          <button className={'btn mt ' + (form.side === 'buy' ? 'primary' : '')} style={{ width: '100%' }} onClick={submit} disabled={!form.symbol}>{form.side === 'buy' ? '模拟买入' : '模拟卖出'}</button>
          {msg && <div className={'notice mt ' + (msg.ok ? 'info' : 'err')}>{msg.text}</div>}
          <details className="faint mt"><summary>撮合规则</summary><pre className="code" style={{ whiteSpace: 'pre-wrap' }}>{d.rules}</pre></details>
        </div>
      </div>
      <div className="card mt"><h3>持仓</h3>
        <table className="t"><thead><tr><th>代码</th><th>名称</th><th className="r">持仓</th><th className="r">可卖(T+1)</th><th className="r">成本价</th><th className="r">现价</th><th className="r">市值</th><th className="r">浮动盈亏</th><th className="r">收益率</th><th /></tr></thead>
          <tbody>{d.holdings.map((h) => <tr key={h.symbol}><td className="mono"><a href={'#/stock/' + h.symbol}>{h.symbol}</a></td><td>{h.name}</td><td className="r">{h.shares}</td><td className="r">{h.sellable}</td>
            <td className="r">{fmt(h.cost_price, 3)}</td><td className={'r ' + cls(h.pct_chg)}>{fmt(h.price)}</td><td className="r">{money(h.market_value)}</td><td className={'r ' + cls(h.unrealized_pnl)}>{money(h.unrealized_pnl)}</td>
            <td className={'r ' + cls(h.unrealized_pct)}>{pct(h.unrealized_pct)}</td><td><button className="btn sm" onClick={() => setForm({ ...form, symbol: h.symbol, side: 'sell', shares: h.sellable })}>卖出</button></td></tr>)}</tbody></table>
        {d.holdings.length === 0 && <div className="faint">暂无持仓</div>}
        {d.quote_meta && <Meta meta={d.quote_meta} />}
      </div>
      <div className="grid g2 mt">
        <div className="card"><h3>委托记录</h3><div className="scroll" style={{ maxHeight: 340 }}><table className="t"><thead><tr><th>#</th><th>时间</th><th>代码</th><th>方向</th><th className="r">数量</th><th>类型</th><th>状态</th><th>说明</th><th /></tr></thead>
          <tbody>{d.orders.map((o) => <tr key={o.id}><td>{o.id}</td><td className="faint">{String(o.created_at).slice(5, 16).replace('T', ' ')}</td><td>{o.name || o.symbol}</td><td className={o.side === 'buy' ? 'up' : 'down'}>{o.side === 'buy' ? '买' : '卖'}</td>
            <td className="r">{o.shares}</td><td>{o.order_type === 'limit' ? '限价 ' + o.limit_price : '市价'}</td><td>{STATUS[o.status]}</td><td className="faint" style={{ whiteSpace: 'normal', minWidth: 160 }}>{o.reason}</td>
            <td>{o.status === 'pending' && <button className="btn sm" onClick={() => post('/paper/cancel/' + o.id).then(s.reload)}>撤单</button>}</td></tr>)}</tbody></table></div></div>
        <div className="card"><h3>成交记录</h3><div className="scroll" style={{ maxHeight: 340 }}><table className="t"><thead><tr><th>时间</th><th>名称</th><th>方向</th><th className="r">价格</th><th className="r">数量</th><th className="r">费用</th><th className="r">实现盈亏</th></tr></thead>
          <tbody>{d.trades.map((t) => <tr key={t.id}><td className="faint">{String(t.traded_at).slice(5, 16).replace('T', ' ')}</td><td>{t.name || t.symbol}</td><td className={t.side === 'buy' ? 'up' : 'down'}>{t.side === 'buy' ? '买' : '卖'}</td>
            <td className="r">{fmt(t.price)}</td><td className="r">{t.shares}</td><td className="r">{fmt(t.commission + t.stamp_tax + t.transfer_fee)}</td><td className={'r ' + cls(t.realized_pnl)}>{t.side === 'sell' ? fmt(t.realized_pnl) : ''}</td></tr>)}</tbody></table></div></div>
      </div>
      <Disclaimer />
    </div>
  )
}
