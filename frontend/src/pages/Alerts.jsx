import { useEffect, useState } from 'react'
import { BellRing, Send, Trash2 } from 'lucide-react'
import { api, del, fmt, go, post, tidy, to, useApi, when } from '../api'
import { Disclaimer, Empty, ErrorBox, Loading, Sheet, toast, useTitle } from '../components/ui'
import { StockField, Undo, useName } from './Portfolio'
import './tools.css'

const HELP = {
  feishu: '飞书群 → 设置 → 群机器人 → 添加“自定义机器人” → 复制 Webhook 地址',
  dingtalk: '钉钉群 → 设置 → 智能群助手 → 添加机器人 → 自定义（安全设置选“自定义关键词”，填写“行情提醒”）',
  wecom: '企业微信群 → 右上角 … → 添加群机器人 → 复制 Webhook 地址（个人也可免费注册企业微信）',
  bark: 'iPhone 在 App Store 安装 Bark（免费）→ 打开后复制推送 URL 中的 key；服务器留空使用官方服务器',
  pushplus: '访问 pushplus.plus 用微信扫码登录 → 复制 token（免费额度，推送到微信）',
  serverchan: '访问 sct.ftqq.com 微信扫码登录 → 复制 SendKey（免费版每天 5 条）',
  email: 'QQ 邮箱：设置 → 账户 → 开启 SMTP 服务并生成授权码；服务器填 smtp.qq.com，端口填 465，授权码填刚生成的那一串',
}
const FIELD = { webhook: 'Webhook 地址', key: '推送 key', server: '服务器（可不填）', token: 'token', sendkey: 'SendKey', host: '发信服务器', port: '端口', user: '发信邮箱', password: '授权码（不是邮箱密码）', to: '收信邮箱' }
const SECRET = ['password', 'token', 'sendkey', 'key']
// 要填数字的条件：[名字, 单位, 默认比较方式, 默认数值]
const NUMERIC = { price: ['价格', '元', '>=', ''], pct_chg: ['当天涨跌幅', '%', '>=', 5], volume_ratio: ['量比', '倍', '>=', 2], turnover_rate: ['换手率', '%', '>=', 10], rsi14: ['RSI14', '', '<=', 30] }
const HAPPEN = { signal_buy: '出现偏多信号', signal_sell: '出现偏空信号', risk: '出现风险提示', limit_up: '涨停', limit_down: '跌停' }
const HINT = {
  pct_chg: '跌了多少就填负数，比如“达到或低于 -5”。', volume_ratio: '今天平均每分钟的成交量，是过去 5 天的几倍。大于 2 算明显放量。', turnover_rate: '今天有百分之几的股票换了人拿着。',
  rsi14: '0 到 100。低于 30 说明最近跌得急，高于 70 说明最近涨得急。', signal_buy: '按技术指标的规则判断，不代表会涨。', signal_sell: '按技术指标的规则判断，不代表会跌。', risk: '比如从高点跌了很多，或跌破了止损线。',
}
const OP = { '>=': '达到或高于', '>': '高于', '<=': '达到或低于', '<': '低于' }
const says = (r) => {
  const n = NUMERIC[r.kind]
  return n ? `${n[0].replace(/(\w)$/, '$1 ')}${OP[r.op] || r.op}\u00a0${r.value}${n[1] === '%' ? '%' : n[1] && '\u00a0' + n[1]}` : HAPPEN[r.kind] || r.kind
}
const wait = (m) => (m % 1440 === 0 ? m / 1440 + ' 天' : m % 60 === 0 ? m / 60 + ' 小时' : m + ' 分钟')
const err = (e) => toast(e.message, 'err')
const NEW = { symbol: '', kind: 'pct_chg', op: '>=', value: 5, cooldown_minutes: 60, note: '' }

function Rules({ a, first }) {
  const [rule, setRule] = useState({ ...NEW, symbol: first })
  const [gone, setGone] = useState(null)
  const [busy, setBusy] = useState(null)
  useEffect(() => { if (first) setRule((r) => ({ ...r, symbol: first })) }, [first])
  const name = useName(rule.symbol)
  const quote = useApi(rule.symbol && rule.kind === 'price' ? '/quote?symbols=' + rule.symbol : null).data?.data?.[rule.symbol]
  const set = (patch) => setRule((r) => ({ ...r, ...patch }))
  const spec = NUMERIC[rule.kind]
  const ready = rule.symbol && rule.cooldown_minutes > 0 && (!spec || (rule.value !== '' && Number.isFinite(+rule.value)))
  const body = (r) => ({ symbol: r.symbol, kind: r.kind, op: r.op, value: +r.value || 0, cooldown_minutes: +r.cooldown_minutes, note: r.note || '' })
  const add = async (e) => {
    e.preventDefault(); setBusy('add')
    try { await post('/alerts', body(rule)); toast('规则加好了'); setRule({ ...NEW, symbol: rule.symbol }); a.reload() } catch (x) { err(x) }
    setBusy(null)
  }
  const check = async () => {
    setBusy('run')
    try { const r = await post('/alerts/run-now'); toast(r.errors?.length ? '有规则没查成：' + r.errors.join('；') : `查了 ${r.checked} 条规则，${r.triggered ? `触发了 ${r.triggered} 条` : '都没有触发'}`, r.errors?.length ? 'err' : ''); a.reload() } catch (x) { err(x) }
    setBusy(null)
  }
  const toggle = (r) => post(`/alerts/${r.id}/toggle`).then(a.reload).catch(err)
  const remove = (r) => del('/alerts/' + r.id).then(() => { setGone(r); a.reload() }).catch(err)
  const undo = async () => {
    await post('/alerts', body(gone))
    if (!gone.enabled) { // 原来是停用的：新建的默认启用，再关掉
      const id = Math.max(...(await api('/alerts')).rules.map((r) => r.id))
      await post(`/alerts/${id}/toggle`)
    }
    setGone(null); a.reload()
  }
  const { rules, runs, scheduler: sch } = a.data
  return (
    <section aria-label="规则" className="tl-side">
      <form className={'card tl-gap' + (rules.length ? ' tl-later' : '')} onSubmit={add}>
        <h3 style={{ margin: 0 }}>加一条规则</h3>
        <StockField value={rule.symbol} onPick={(s) => set({ symbol: s.symbol })} />
        <label className="f">什么情况提醒我<select className="input" value={rule.kind} onChange={(e) => { const n = NUMERIC[e.target.value]; set({ kind: e.target.value, op: n?.[2] || '>=', value: n ? n[3] : 0 }) }}>
          <optgroup label="到了某个数">{Object.entries(NUMERIC).map(([k, v]) => <option key={k} value={k}>{v[0]}</option>)}</optgroup><optgroup label="发生某件事">{Object.entries(HAPPEN).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</optgroup></select></label>
        {spec && <div className="tl-two"><label className="f">怎么比<select className="input" value={rule.op} onChange={(e) => set({ op: e.target.value })}>{a.meta.ops.map((o) => <option key={o} value={o}>{OP[o] || o}</option>)}</select></label>
          <label className="f">{`数值${spec[1] && `（${spec[1]}）`}`}<input className="input" type="number" step="any" inputMode="decimal" required value={rule.value} onChange={(e) => set({ value: e.target.value })} /></label></div>}
        {rule.kind === 'price' && quote?.price && <p className="faint">现在是 {fmt(quote.price)} 元。</p>}
        {HINT[rule.kind] && <p className="faint">{HINT[rule.kind]}</p>}
        <details className="tl-more"><summary>更多设置 <span>隔多久再提醒、备注</span></summary><div className="tl-gap">
          <label className="f">提醒过后，多少分钟内不再重复<input className="input" type="number" min="1" max="10080" step="1" inputMode="numeric" value={rule.cooldown_minutes} onChange={(e) => set({ cooldown_minutes: e.target.value })} /></label>
          <label className="f">备注<input className="input" maxLength={60} value={rule.note} onChange={(e) => set({ note: e.target.value })} /></label></div></details>
        {ready && <p className="muted" role="status">{name || rule.symbol}{says(rule)}时提醒你，之后 {wait(+rule.cooldown_minutes)}内不重复。</p>}
        <button className="btn primary tl-wide" disabled={!ready || busy === 'add'}>{busy === 'add' ? '保存中…' : '加上'}</button>
      </form>
      <div className="tl-gap">
        <div className="row"><div style={{ flex: 1, minWidth: 220 }}>{sch.running ? <><b>自动检查开着</b><p className="muted">开盘时间每 {sch.interval_minutes} 分钟查一次{sch.next_run && `，下次 ${when(sch.next_run)}`}。模拟交易的挂单也会一起处理。</p></>
          : <><b className="warn">自动检查没有开</b><p className="muted">现在不会自动提醒。重新启动平台后会恢复，也可以手动查一次。</p></>}</div>
          <button className="btn" disabled={busy === 'run'} onClick={check}>{busy === 'run' ? <><span className="spin" />检查中…</> : '现在查一次'}</button></div>
        {gone && <div><Undo onUndo={undo}>已删除：{tidy(gone.name) || gone.symbol}{says(gone)}</Undo></div>}
        <div className="card">{rules.length === 0 ? <Empty icon={BellRing} title="还没有规则">比如“当天涨跌幅达到 5%”“出现风险提示”。到了条件，这里会提醒你。</Empty>
          : <ul className="tl-list">{rules.map((r) => (
            <li key={r.id}><button type="button" className="tl-switch" role="switch" aria-checked={!!r.enabled} aria-label={`${tidy(r.name)}${says(r)}`} onClick={() => toggle(r)} />
              <div className={'main' + (r.enabled ? '' : ' muted')}><a className="who" style={{ color: 'inherit', fontWeight: 600 }} href={to('stock', r.symbol)}>{tidy(r.name) || r.symbol}</a>　{says(r)}
                <div className="faint">{!r.enabled && '已停用，'}{wait(r.cooldown_minutes)}内不重复，{r.last_triggered ? `上次提醒 ${when(String(r.last_triggered))}` : '还没触发过'}{r.note && `，${r.note}`}</div></div>
              <button className="btn icon quiet" aria-label={`删除：${tidy(r.name)}${says(r)}`} title="删除" onClick={() => remove(r)}><Trash2 size={16} /></button></li>))}</ul>}
        </div>
        {runs.length > 0 && <details className="tl-more"><summary>最近的检查记录</summary><div className="scroll" style={{ maxHeight: 320 }}><table className="t"><thead><tr><th>时间</th><th className="r">查了几条</th><th className="r">触发</th><th>说明</th></tr></thead>
          <tbody>{runs.map((r) => <tr key={r.id}><td>{when(String(r.started_at))}</td><td className="r">{r.checked}</td><td className="r">{r.triggered}</td><td className="wrap muted">{r.message || '正常'}</td></tr>)}</tbody></table></div></details>}
      </div>
    </section>
  )
}

function Events({ a }) {
  const [asking, setAsking] = useState(false)
  const { events } = a.data
  const unread = events.filter((e) => !e.read).length
  const clear = () => post('/alerts/events/clear').then(() => { setAsking(false); toast('已清空'); a.reload() }).catch(err)
  if (!events.length) return <div className="card"><Empty icon={BellRing} title="还没有提醒">规则触发以后，会记在这里。<a href={to('alerts')}>去加一条规则</a></Empty></div>
  return (
    <section aria-label="提醒记录">
      <div className="row" style={{ marginBottom: 14 }}><b>{unread ? `${unread} 条没看` : '都看过了'}</b><span className="spacer" />{unread > 0 && <button className="btn" onClick={() => post('/alerts/events/read').then(a.reload).catch(err)}>全部标为看过</button>}<button className="btn quiet" onClick={() => setAsking(true)}>清空</button></div>
      <div className="card"><ul className="tl-list">{events.map((e) => {
        const [head, ...rest] = String(e.message).split('\n').filter((x) => !x.startsWith('提示：')) // 页面底部已经有同样的声明
        const sent = String(e.delivered || '').split('、').filter((x) => x && x !== '站内')
        return (
          <li key={e.id} style={{ alignItems: 'flex-start' }}><span className={'tl-new' + (e.read ? ' off' : '')}><span className="sr">{e.read ? '看过' : '没看'}</span></span>
            <div className="main"><a style={{ color: 'inherit', fontWeight: e.read ? 400 : 600 }} href={to('stock', e.symbol)}>{head}</a>{rest.length > 0 && <div className="muted" style={{ whiteSpace: 'pre-wrap' }}>{rest.join('\n')}</div>}
              {(sent.length > 0 || !/^时间：/m.test(e.message)) && <div className="faint">{[!/^时间：/m.test(e.message) && when(String(e.triggered_at)), sent.length > 0 && `也发到了${sent.join('、')}`].filter(Boolean).join('，')}</div>}</div></li>)
      })}</ul></div>
      {asking && <Sheet title="清空提醒记录" onClose={() => setAsking(false)}><p>这 {events.length} 条提醒会删掉，找不回来。规则不受影响。</p><div className="row mt" style={{ justifyContent: 'flex-end' }}><button className="btn quiet" onClick={() => setAsking(false)}>不清空</button><button className="btn danger" onClick={clear}>清空</button></div></Sheet>}
    </section>
  )
}

function Channels({ meta }) {
  const ch = useApi('/channels')
  const [form, setForm] = useState({ kind: 'feishu', name: '', config: {} })
  const [busy, setBusy] = useState(null)
  const [res, setRes] = useState({})
  const [asking, setAsking] = useState(null)
  const fields = meta.channels[form.kind].fields
  const optional = (f) => f === 'server'
  const add = async (e) => {
    e.preventDefault(); setBusy('add')
    try { await post('/channels', form); toast('存好了，发一条测试看看'); setForm({ ...form, config: {} }); ch.reload() } catch (x) { err(x) }
    setBusy(null)
  }
  const test = async (c) => {
    setBusy(c.id); setRes((r) => ({ ...r, [c.id]: null }))
    let text
    try { const r = await post(`/channels/${c.id}/test`); text = r.ok ? { ok: true, t: '发出去了，看看有没有收到。' } : { t: '没发出去。看看地址或密钥有没有抄错，网络通不通。', why: r.error } } catch (x) { text = { t: '没发出去。', why: x.message } }
    setRes((r) => ({ ...r, [c.id]: text })); setBusy(null)
  }
  const list = ch.data?.data || []
  return (
    <section aria-label="通知渠道" className="tl-side">
      <form className={'card tl-gap' + (list.length ? ' tl-later' : '')} onSubmit={add}>
        <h3 style={{ margin: 0 }}>加一个渠道</h3>
        <label className="f">发到哪里<select className="input" value={form.kind} onChange={(e) => setForm({ kind: e.target.value, name: '', config: {} })}>{Object.entries(meta.channels).map(([k, v]) => <option key={k} value={k}>{v.name}</option>)}</select></label>
        <p className="muted">{HELP[form.kind]}</p>
        {fields.map((f) => <label className="f" key={f}>{FIELD[f] || f}<input className="input" type={SECRET.includes(f) ? 'password' : 'text'} autoComplete="off" spellCheck={false} inputMode={f === 'port' ? 'numeric' : undefined} required={!optional(f)} value={form.config[f] || ''}
          onChange={(e) => setForm({ ...form, config: { ...form.config, [f]: e.target.value.trim() } })} /></label>)}
        <button className="btn primary tl-wide" disabled={busy === 'add' || fields.some((f) => !optional(f) && !form.config[f])}>{busy === 'add' ? '保存中…' : '保存'}</button>
        <p className="faint">这些信息只存在这台电脑里，存好后页面上只显示一部分。</p>
      </form>
      <div className="tl-gap">
        <p className="muted">不用设置也会在这个平台里提醒你。想在手机上收到，再加一个渠道，都是免费的。加上以后，提醒内容会发给那个服务。</p>
        {ch.loading && !ch.data ? <Loading /> : ch.error ? <ErrorBox error={ch.error} onRetry={ch.reload} /> : <div className="card">{list.length === 0 ? <Empty icon={Send} title="还没有加渠道">选一个你平时在用的，按说明把地址或密钥填进来。</Empty>
          : <ul className="tl-list">{list.map((c) => (
            <li key={c.id} className="many"><div className="main"><b>{c.kind_name}</b><div className="faint">{Object.entries(c.config).filter(([, v]) => v).map(([k, v]) => `${(FIELD[k] || k).replace(/（.*/, '')} ${v}`).join('，')}</div>
              {res[c.id] && <div className={res[c.id].ok ? '' : 'warn'} role="status">{res[c.id].t}{res[c.id].why && <div className="faint">报错内容：{res[c.id].why}</div>}</div>}</div>
              <button className="btn sm" disabled={busy === c.id} onClick={() => test(c)}>{busy === c.id ? '发送中…' : '发条测试'}</button>
              <button className="btn icon quiet" aria-label={'删除' + c.kind_name} title="删除" onClick={() => setAsking(c)}><Trash2 size={16} /></button></li>))}</ul>}</div>}
      </div>
      {asking && <Sheet title={'删除' + asking.kind_name} onClose={() => setAsking(null)}><p>删掉以后，提醒不会再发到这里。地址和密钥要重新填。</p><div className="row mt" style={{ justifyContent: 'flex-end' }}><button className="btn quiet" onClick={() => setAsking(null)}>不删</button>
        <button className="btn danger" onClick={() => del('/channels/' + asking.id).then(() => { setAsking(null); toast('已删除'); ch.reload() }).catch(err)}>删除</button></div></Sheet>}
    </section>
  )
}

export default function Alerts({ arg }) {
  useTitle('监控与通知')
  const meta = useApi('/alerts/meta')
  const a = useApi('/alerts')
  const tab = ['events', 'channels'].includes(arg) ? arg : 'rules'
  const unread = (a.data?.events || []).filter((e) => !e.read).length
  const bad = meta.error || (!a.data && a.error)
  return (
    <div className="tl-page">
      <header className="tl-head"><div><h1>监控与通知</h1><p>定好条件，到了就提醒你。只提醒，不会替你买卖。</p></div></header>
      <nav className="tabs" aria-label="监控与通知">{[['rules', '规则'], ['events', '提醒记录'], ['channels', '通知渠道']].map(([k, l]) => (
        <button key={k} aria-current={tab === k ? 'page' : undefined} className={tab === k ? 'on' : ''} onClick={() => go('alerts', k === 'rules' ? '' : k)}>{l}{k === 'events' && unread > 0 && <span className="tl-count">{unread}<span className="sr">条没看</span></span>}</button>))}</nav>
      {bad ? <ErrorBox error={bad} onRetry={() => { meta.reload(); a.reload() }} /> : !meta.data || !a.data ? <Loading />
        : tab === 'rules' ? <Rules a={{ ...a, meta: meta.data }} first={/^\d{6}$/.test(arg || '') ? arg : ''} /> : tab === 'events' ? <Events a={a} /> : <Channels meta={meta.data} />}
      <Disclaimer />
    </div>
  )
}
