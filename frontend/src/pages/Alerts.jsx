import { useState } from 'react'
import { useApi, post, del } from '../api'
import { ErrorBox, Loading, Disclaimer } from '../components/ui'

const HELP = {
  feishu: '飞书群 → 设置 → 群机器人 → 添加“自定义机器人” → 复制 Webhook 地址',
  dingtalk: '钉钉群 → 设置 → 智能群助手 → 添加机器人 → 自定义（安全设置选“自定义关键词”，填写“行情提醒”）',
  wecom: '企业微信群 → 右上角 … → 添加群机器人 → 复制 Webhook 地址（个人也可免费注册企业微信）',
  bark: 'iPhone 在 App Store 安装 Bark（免费）→ 打开后复制推送 URL 中的 key；server 留空使用官方服务器',
  pushplus: '访问 pushplus.plus 用微信扫码登录 → 复制 token（免费额度，推送到微信）',
  serverchan: '访问 sct.ftqq.com 微信扫码登录 → 复制 SendKey（免费版每天 5 条）',
  email: 'QQ 邮箱：设置 → 账户 → 开启 SMTP 服务并生成授权码；host=smtp.qq.com，port=465，password 填授权码',
}

export default function Alerts({ arg }) {
  const meta = useApi('/alerts/meta')
  const a = useApi('/alerts')
  const ch = useApi('/channels')
  const [rule, setRule] = useState({ symbol: /^\d{6}$/.test(arg || '') ? arg : '', kind: 'pct_chg', op: '>=', value: 5, cooldown_minutes: 60, note: '' })
  const [chf, setChf] = useState({ kind: 'feishu', name: '', config: {} })
  const [runMsg, setRunMsg] = useState(null)
  if (!meta.data || !a.data) return a.error ? <ErrorBox error={a.error} /> : <Loading />
  const M = meta.data
  const numeric = ['price', 'pct_chg', 'volume_ratio', 'turnover_rate', 'rsi14'].includes(rule.kind)
  const addRule = () => post('/alerts', { ...rule, value: +rule.value }).then(a.reload).catch((e) => alert(e.message))
  const addCh = () => post('/channels', chf).then(() => { setChf({ ...chf, name: '', config: {} }); ch.reload() }).catch((e) => alert(e.message))
  const sch = a.data.scheduler
  return (
    <div>
      <div className="card">
        <h3>后台监控服务 <span className="sub">随 Web 服务自动运行 · 交易时段每 {sch.interval_minutes} 分钟检查一次 · 同时撮合模拟交易挂单</span></h3>
        <div className="row">
          <span className={'tag ' + (sch.running ? 'buy' : 'risk')}>{sch.running ? '运行中' : '未运行'}</span>
          <span className="faint">下次检查：{sch.next_run ? sch.next_run.replace('T', ' ').slice(0, 19) : '—'}（非交易时段会自动跳过）</span>
          <span className="spacer" />
          <button className="btn" onClick={() => { setRunMsg('检查中…'); post('/alerts/run-now').then((r) => { setRunMsg(`已检查 ${r.checked} 条规则，触发 ${r.triggered} 条${r.errors?.length ? '；错误：' + r.errors.join('；') : ''}`); a.reload() }) }}>立即检查一次</button>
        </div>
        {runMsg && <div className="notice info mt">{runMsg}</div>}
      </div>
      <div className="grid g2 mt">
        <div className="card">
          <h3>预警规则</h3>
          <div className="row">
            <input className="input" style={{ width: 80 }} placeholder="代码" value={rule.symbol} onChange={(e) => setRule({ ...rule, symbol: e.target.value.trim() })} />
            <select className="input" value={rule.kind} onChange={(e) => setRule({ ...rule, kind: e.target.value })}>{Object.entries(M.kinds).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>
            {numeric && <><select className="input" value={rule.op} onChange={(e) => setRule({ ...rule, op: e.target.value })}>{M.ops.map((o) => <option key={o}>{o}</option>)}</select>
              <input className="input" style={{ width: 70 }} type="number" value={rule.value} onChange={(e) => setRule({ ...rule, value: e.target.value })} /></>}
            <span className="faint">冷却</span><input className="input" style={{ width: 54 }} type="number" value={rule.cooldown_minutes} onChange={(e) => setRule({ ...rule, cooldown_minutes: +e.target.value })} /><span className="faint">分钟</span>
            <input className="input" style={{ width: 110 }} placeholder="备注" value={rule.note} onChange={(e) => setRule({ ...rule, note: e.target.value })} />
            <button className="btn primary sm" disabled={!rule.symbol} onClick={addRule}>添加</button>
          </div>
          <table className="t mt"><thead><tr><th>股票</th><th>条件</th><th>冷却</th><th>上次触发</th><th>状态</th><th /></tr></thead>
            <tbody>{a.data.rules.map((r) => <tr key={r.id}><td>{r.name || r.symbol}</td><td>{M.kinds[r.kind]} {['signal_buy', 'signal_sell', 'risk', 'limit_up', 'limit_down'].includes(r.kind) ? '' : `${r.op} ${r.value}`}</td>
              <td>{r.cooldown_minutes}分</td><td className="faint">{r.last_triggered ? String(r.last_triggered).slice(5, 16).replace('T', ' ') : '—'}</td>
              <td><button className="btn sm" onClick={() => post(`/alerts/${r.id}/toggle`).then(a.reload)}>{r.enabled ? '✅ 启用' : '⏸ 停用'}</button></td>
              <td><button className="btn sm danger" onClick={() => del('/alerts/' + r.id).then(a.reload)}>删除</button></td></tr>)}</tbody></table>
          {a.data.rules.length === 0 && <div className="faint">暂无规则。示例：涨跌幅 ≥ 5、出现偏多条件、出现风险预警、RSI14 ≤ 30。</div>}
        </div>
        <div className="card">
          <h3>免费通知渠道 <span className="sub">站内通知始终开启；可额外配置以下任意渠道</span></h3>
          <div className="row">
            <select className="input" value={chf.kind} onChange={(e) => setChf({ kind: e.target.value, name: '', config: {} })}>{Object.entries(M.channels).map(([k, v]) => <option key={k} value={k}>{v.name}</option>)}</select>
            {M.channels[chf.kind].fields.map((f) => <input key={f} className="input" style={{ width: f === 'webhook' ? 260 : 120 }} placeholder={f} type={f === 'password' ? 'password' : 'text'}
              value={chf.config[f] || ''} onChange={(e) => setChf({ ...chf, config: { ...chf.config, [f]: e.target.value } })} />)}
            <button className="btn primary sm" onClick={addCh}>保存</button>
          </div>
          <div className="faint mt">📘 {HELP[chf.kind]}</div>
          {ch.data && <table className="t mt"><tbody>{ch.data.data.map((c) => <tr key={c.id}><td>{c.kind_name}</td><td className="mono faint">{Object.entries(c.config).map(([k, v]) => `${k}=${v}`).join('  ')}</td>
            <td><button className="btn sm" onClick={() => post(`/channels/${c.id}/test`).then((r) => alert(r.ok ? '测试消息已发送' : '发送失败：' + r.error))}>发送测试</button></td>
            <td><button className="btn sm danger" onClick={() => del('/channels/' + c.id).then(ch.reload)}>删除</button></td></tr>)}</tbody></table>}
          <div className="faint mt">密钥仅保存在本机数据库，页面上脱敏显示。</div>
        </div>
      </div>
      <div className="card mt">
        <h3>站内通知 <span className="spacer" /><button className="btn sm" onClick={() => post('/alerts/events/read').then(a.reload)}>全部已读</button>
          <button className="btn sm danger" onClick={() => confirm('清空全部站内通知？预警规则不受影响。') && post('/alerts/events/clear').then(a.reload)}>清空</button></h3>
        <div className="scroll" style={{ maxHeight: 360 }}><table className="t"><tbody>{a.data.events.map((e) => (
          <tr key={e.id}><td className="faint" style={{ width: 130 }}>{String(e.triggered_at).slice(0, 19).replace('T', ' ')}</td><td style={{ whiteSpace: 'pre-wrap', fontWeight: e.read ? 400 : 600 }}>{e.message}</td><td className="faint">{e.delivered}</td></tr>))}</tbody></table>
          {a.data.events.length === 0 && <div className="faint">暂无通知</div>}</div>
      </div>
      <div className="card mt"><h3>最近运行记录</h3><table className="t"><tbody>{a.data.runs.map((r) => <tr key={r.id}><td className="faint">{String(r.started_at).slice(0, 19).replace('T', ' ')}</td><td>检查 {r.checked} 条</td><td>触发 {r.triggered}</td><td className="faint">{r.message}</td></tr>)}</tbody></table></div>
      <Disclaimer />
    </div>
  )
}
