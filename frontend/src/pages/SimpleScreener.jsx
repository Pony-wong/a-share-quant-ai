import { useState } from 'react'
import { post, fmt, pctRaw, cls } from '../api'
import { ErrorBox, Loading, Meta, Disclaimer } from '../components/ui'
import { go } from '../App'

const CHOICES = [
  ['quality_growth', '赚钱多、增长快', '利润高、负债不太重、价格不算离谱的公司'],
  ['value', '价格便宜', '按利润和资产算，价格相对低的公司'],
  ['momentum', '最近涨得好', '过去一段时间走势较强的公司，波动通常也更大'],
]

export default function SimpleScreener() {
  const [main, setMain] = useState(localStorage.getItem('asq-main-board') !== '0')
  const [res, setRes] = useState(null)
  const [cur, setCur] = useState(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)
  const run = async (k, m = main) => {
    setCur(k); setBusy(true); setErr(null); setRes(null)
    try { setRes(await post('/screener/run', { preset: k, top: 20, main_board_only: m })) } catch (e) { setErr(e.message) }
    setBusy(false)
  }
  const toggle = (v) => { setMain(v); localStorage.setItem('asq-main-board', v ? '1' : '0'); if (cur) run(cur, v) }
  return (
    <div className="simple">
      <div className="card">
        <h1>你想找什么样的公司？</h1>
        <div className="grid g3 mt">{CHOICES.map(([k, t, d]) => (
          <button key={k} disabled={busy} className={'card bigbtn' + (cur === k ? ' on' : '')} onClick={() => run(k)}><b>{t}</b><span className="muted">{d}</span></button>))}</div>
        <label className="row mt"><input type="checkbox" disabled={busy} checked={main} onChange={(e) => toggle(e.target.checked)} />只看我能买的（开户不满 2 年只能买沪深主板）</label>
      </div>
      {busy && <Loading text="正在从全市场里挑选…（最多约 1 分钟）" />}
      <ErrorBox error={err} />
      {res && <div className="card mt">
        <h3>符合条件的有 {res.passed_filters} 只，这里是排在前面的 {res.rows.length} 只</h3>
        <div className="notice">这是“现在符合条件”的名单，不是“接下来会涨”的名单。点一只看看大白话介绍。</div>
        {res.rows.map((r) => (
          <button key={r.symbol} className="watchrow" onClick={() => go('stock', r.symbol)}>
            <b>{r.name}</b><span className="faint mono">{r.symbol}</span><span className="spacer" />
            <span className="muted">买 100 股约 {Math.round(r.price * 100).toLocaleString('zh-CN')} 元</span>
            <span className={cls(r.pct_chg)} style={{ minWidth: 70, textAlign: 'right' }}>{pctRaw(r.pct_chg)}</span>
          </button>))}
        <div className="mt"><Meta meta={res.meta} /></div>
      </div>}
      <Disclaimer />
    </div>
  )
}
