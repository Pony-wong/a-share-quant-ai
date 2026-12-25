import { useEffect, useMemo, useRef, useState } from 'react'
import { Check, ShieldCheck, ShieldX, X } from 'lucide-react'
import { cls, fmt, num, pct, post, to, tidy, useApi, waitJob } from '../api'
import { Disclaimer, EChart, ErrorBox, Loading, Meta, Seg, baseAxis, toast, tooltip, useTitle } from '../components/ui'
import { RawPrice } from './Backtest'
import { StockField, Who, useName } from './Portfolio'
import './tools.css'

const DAYS = [1, 3, 5, 10, 20]
const MODELS = { logistic: '逻辑回归', random_forest: '随机森林', gbdt: '梯度提升树（HistGBDT）', lightgbm: 'LightGBM', xgboost: 'XGBoost' }
const keep = { res: null, cmp: null, form: { symbol: '600519', horizon: 5, model: 'gbdt' } } // 点进别的页面再回来，结果还在


/** 0 到 100% 的横条：深色点是估计值，浅色段是模型自己拿不准的范围，虚线是一半对一半。 */
const Prob = ({ p, lo, hi }) => (
  <div>
    <div className="tl-prob" role="img" aria-label={`上涨概率 ${pct(p, 0, false)}，大致在 ${pct(lo, 0, false)} 到 ${pct(hi, 0, false)} 之间`}>
      <i className="track" /><i className="band" style={{ left: lo * 100 + '%', width: (hi - lo) * 100 + '%' }} /><i className="mid" /><i className="dot" style={{ left: p * 100 + '%' }} />
    </div>
    <div className="tl-ends" aria-hidden><span>0%</span><span>一半对一半</span><span>100%</span></div>
  </div>
)

// ---------- 真实成绩 ----------
function Score({ d, onEvaluate }) {
  const st = d.stats, n = st.evaluated, hit = Math.round((st.hit_rate || 0) * n)
  // 每次一个圆：同一只、同一天、同一周期的重复预测只看第一次，和后端的计分口径一致
  const seen = new Set()
  const done = [...d.records].sort((a, b) => a.id - b.id).filter((r) => {
    const k = [r.symbol, r.as_of, r.horizon, r.model].join()
    if (!r.eligible || r.up == null || seen.has(k)) return false
    return seen.add(k)
  })
  const naive = Math.max(st.actual_up_rate || 0, 1 - (st.actual_up_rate || 0))
  const lucky = 0.5 + 1.96 * Math.sqrt(0.25 / Math.max(n, 1)) // 超过这条线，才不太像是蒙的
  return (
    <section aria-label="真实成绩">
      {n === 0 ? <><p className="tl-say">还没有到期的预测，成绩要再等几天</p><p className="tl-lead">{st.note}</p></> : <>
        <p className="tl-say">到现在猜了 {n} 次，猜对 {hit} 次{n < 30 ? '，次数太少，看不出本事' : st.hit_rate > lucky ? '，比瞎猜好一些' : '，看不出比瞎猜强'}</p>
        <p className="tl-lead">这 {n} 次里，股票实际涨了 {Math.round(st.actual_up_rate * n)} 次。就算每次都闭着眼猜“{st.actual_up_rate >= 0.5 ? '涨' : '跌'}”，也能对 {Math.round(naive * n)} 次。
          {n < 30 && '至少攒到 30 次再看才有点意义。'}每次预测都在开盘前记下来，到期自动对答案，事后改不了。</p>
        {done.length > 0 && <div className="mt"><ul className="tl-hits">{done.slice(-60).map((r) => { const ok = (r.prob_up > 0.5) === r.up; return (
          <li key={r.id} className={ok ? 'ok' : ''} title={`${r.symbol}，${r.as_of} 收盘后预测 ${r.horizon} 日上涨概率 ${pct(r.prob_up, 0, false)}，实际 ${pct(r.realized_ret)}`}>{ok ? <Check size={17} strokeWidth={3} aria-hidden /> : <X size={16} strokeWidth={2.6} aria-hidden />}<span className="sr">{r.symbol} {r.as_of} {ok ? '猜对' : '猜错'}</span></li>) })}</ul>
          <p className="faint mt-s">实心是猜对，空心是猜错，从左到右由早到晚。</p></div>}
      </>}
      <details className="tl-more mt-s"><summary>更细的成绩，和记录有没有被改过</summary><div className="tl-gap">
        <p className="row" style={{ gap: 8 }}>{d.chain.intact ? <><ShieldCheck size={18} aria-hidden />{d.chain.records} 条记录都对得上，没有被改过。</> : <><ShieldX size={18} className="up" aria-hidden /><b className="up">有记录被改过：第 {d.chain.broken_ids.join('、')} 条，成绩不可信。</b></>}</p>
        <p className="faint" style={{ marginTop: -8 }}>每条记录都带着上一条的指纹（哈希链），改动任何一条，后面的全都对不上。最新指纹：<span className="mono" style={{ overflowWrap: 'anywhere' }}>{d.chain.head_hash || '还没有记录'}</span></p>
        <div className="scroll"><table className="t tl-defs"><tbody>{[
          ['记录 / 可计分 / 已到期', `${st.logged} / ${st.eligible} / ${n}`, `开盘以后才生成的预测来不及照做，不计分。${st.duplicates > 0 ? `重复预测的 ${st.duplicates} 条也不另外算` : ''}`],
          ...(n ? [['猜对的比例', pct(st.hit_rate, 1, false), '概率大于 50% 算猜涨，否则算猜跌'], ['实际上涨的比例', pct(st.actual_up_rate, 1, false), '这些股票到期时真的涨了的占多少'],
            ['误差分（Brier）', `${fmt(st.brier, 4)}，每次都说 50% 是 ${fmt(st.brier_always_half, 2)}`, '越低越准。比 0.25 高，说明还不如每次都说“不知道”'],
            ['说会涨时的平均收益', pct(st.mean_return_when_prob_gt_half), '概率大于 50% 的那些，实际平均涨跌'], ['说会跌时的平均收益', pct(st.mean_return_when_prob_le_half), '概率不到 50% 的那些，实际平均涨跌'],
            ...(st.auc != null ? [['真实 AUC', fmt(st.auc, 3), '0.5 等于瞎猜，1 是全对']] : [])] : [])].map(([k, v, t]) => <tr key={k}><td>{k}</td><td className="r">{v}</td><td>{t}</td></tr>)}</tbody></table></div>
        {n > 0 && st.note && <p className="faint">{st.note}</p>}
        <div><button className="btn sm" onClick={onEvaluate}>现在就对一次答案</button></div>
      </div></details>
    </section>
  )
}

function LogTable({ records }) {
  const names = useApi('/quote?symbols=' + [...new Set(records.map((r) => r.symbol))].slice(0, 60).join(','))
  const q = names.data?.data || {}
  return (
    <div className="card mt"><h3>每一次预测 <span className="sub">最近 {records.length} 条。自选股每个交易日收盘后自动预测一次</span></h3>
      <div className="scroll" style={{ maxHeight: 460 }}><table className="t tl-pin">
        <thead><tr><th>股票</th><th className="r">说会涨的概率</th><th>结果</th><th className="r">实际涨跌</th><th>用到哪天的数据</th><th>看几天</th><th>买入日</th><th>到期日</th><th>计分</th><th>模型</th><th>生成时间</th><th>编号和指纹</th></tr></thead>
        <tbody>{records.map((r) => (
          <tr key={r.id}><td><Who symbol={r.symbol} name={q[r.symbol]?.name} /></td><td className="r"><b>{pct(r.prob_up, 1, false)}</b></td>
            <td>{r.up == null ? <span className="muted">等到期</span> : (r.prob_up > 0.5) === r.up ? <b>猜对</b> : '猜错'}</td><td className={'r ' + cls(r.realized_ret)}>{r.realized_ret != null ? pct(r.realized_ret) : '—'}</td>
            <td>{r.as_of}</td><td>{r.horizon} 个交易日</td><td>{r.entry_date}</td><td>{r.exit_date || '—'}</td><td>{r.eligible ? '计' : <span className="faint" title="开盘以后才生成，来不及照做">不计</span>}</td>
            <td>{MODELS[r.model] || r.model}</td><td>{String(r.created_at).slice(0, 16).replace('T', ' ')}</td><td className="mono faint">#{r.id} {r.hash.slice(0, 10)}</td></tr>))}</tbody>
      </table></div>
    </div>
  )
}

// ---------- 单次预测的结果 ----------
function MetricTable({ rows, showEdge }) {
  return (
    <div className="scroll"><table className="t tl-pin">
      <thead><tr><th>模型或对照</th><th className="r">AUC</th><th>AUC 95% 区间</th><th className="r">猜对比例</th><th className="r">误差分 Brier</th><th className="r">Brier 技能分</th><th className="r">精确率</th><th className="r">召回率</th><th className="r">F1</th>{showEdge && <th>比瞎猜强吗</th>}</tr></thead>
      <tbody>{rows.map((m) => (
        <tr key={m.model}><td><b>{m.name}</b></td><td className="r">{fmt(m.auc, 3)}</td><td>{m.auc_ci95 ? `${fmt(m.auc_ci95[0], 3)} 到 ${fmt(m.auc_ci95[1], 3)}` : '—'}</td><td className="r">{pct(m.accuracy, 1, false)}</td>
          <td className="r">{fmt(m.brier, 4)}</td><td className="r">{fmt(m.brier_skill, 3)}</td><td className="r">{pct(m.precision, 1, false)}</td><td className="r">{pct(m.recall, 1, false)}</td><td className="r">{fmt(m.f1, 3)}</td>
          {showEdge && <td>{m.has_edge === undefined ? <span className="faint">对照组</span> : !m.has_edge ? '看不出' : m.brier_skill > 0 ? <b>有一点</b> : '有一点，但概率不准'}</td>}</tr>))}</tbody>
    </table></div>
  )
}

function Outcome({ res, theme }) {
  const d = res.data, p = d.prediction, name = tidy(res.name) || res.symbol
  const dist = useMemo(() => (c) => {
    const bins = Array.from({ length: 20 }, () => 0) // 每 5% 一格
    p.distribution.forEach((x) => { bins[Math.min(19, Math.floor(x * 20 + 1e-9))]++ })
    return {
      grid: { left: 34, right: 8, top: 12, bottom: 28 }, tooltip: tooltip(c, { axisPointer: { type: 'shadow' }, formatter: ([x]) => `${x.dataIndex * 5}% 到 ${x.dataIndex * 5 + 5}%：<b>${x.value}</b> 个模型` }),
      xAxis: { type: 'category', data: bins.map((_, i) => i * 5 + '%'), ...baseAxis(c) }, yAxis: { type: 'value', minInterval: 1, ...baseAxis(c) },
      series: [{ type: 'bar', name: '说这个概率的', data: bins.map((n, i) => ({ value: n, itemStyle: { color: i >= 10 ? c.s[0] : c.text3 } })), itemStyle: { borderRadius: [4, 4, 0, 0] }, barCategoryGap: '18%' }],
    }
  }, [d])
  const calib = useMemo(() => (c) => ({
    grid: { left: 46, right: 26, top: 14, bottom: 44 },
    tooltip: { trigger: 'item', confine: true, backgroundColor: c.panel, borderColor: c.border, borderRadius: 12, textStyle: { color: c.text, fontSize: 13 }, formatter: (x) => x.seriesName === '实际' ? `它说 ${(x.value[0] * 100).toFixed(0)}% 的时候<br/>实际涨了 <b>${(x.value[1] * 100).toFixed(0)}%</b>（${x.value[2]} 次）` : '' },
    xAxis: { type: 'value', min: 0, max: 1, name: '模型说的概率', nameLocation: 'middle', nameGap: 28, nameTextStyle: { color: c.text3, fontSize: 13 }, ...baseAxis(c), axisLabel: { color: c.text3, fontSize: 12, formatter: (v) => v * 100 + '%' } },
    yAxis: { type: 'value', min: 0, max: 1, ...baseAxis(c), axisLabel: { color: c.text3, fontSize: 12, formatter: (v) => v * 100 + '%' } },
    series: [
      { name: '说多少就是多少', type: 'line', data: [[0, 0], [1, 1]], showSymbol: false, silent: true, lineStyle: { type: 'dashed', color: c.text3, width: 1.5 }, itemStyle: { color: c.text3 } },
      { name: '实际', type: 'scatter', data: d.calibration.map((x) => [x.predicted, x.actual, x.n]), symbolSize: (v) => Math.max(9, Math.min(28, Math.sqrt(v[2]) * 1.1)), itemStyle: { color: c.s[0], borderColor: c.panel, borderWidth: 2 } },
    ],
  }), [d])
  // 柱子从 0.5（瞎猜）那条线长出来：往上是比瞎猜好，往下是比瞎猜差
  const folds = useMemo(() => (c) => ({
    grid: { left: 40, right: 8, top: 14, bottom: 24 }, tooltip: tooltip(c, { axisPointer: { type: 'shadow' }, formatter: (ps) => { const f = d.folds[ps[0].dataIndex]; return `${f.test_start} 到 ${f.test_end}<br/>AUC <b>${fmt(f.auc, 3)}</b>（0.5 等于瞎猜）` } }),
    xAxis: { type: 'category', data: d.folds.map((f) => f.test_start.slice(0, 7)), ...baseAxis(c), axisLine: { show: false } },
    yAxis: { type: 'value', min: -0.2, max: 0.2, interval: 0.1, ...baseAxis(c), axisLabel: { color: c.text3, fontSize: 12, formatter: (v) => (v + 0.5).toFixed(1) } },
    series: [{ name: 'AUC', type: 'bar', data: d.folds.map((f) => ({ value: f.auc == null ? null : f.auc - 0.5, itemStyle: { borderRadius: f.auc >= 0.5 ? [4, 4, 0, 0] : [0, 0, 4, 4] }, label: { show: true, position: f.auc >= 0.5 ? 'top' : 'bottom', color: c.text2, fontSize: 12, formatter: fmt(f.auc) } })), itemStyle: { color: c.s[0] }, barMaxWidth: 30,
      markLine: { symbol: 'none', silent: true, data: [{ yAxis: 0 }], lineStyle: { color: c.text2, type: 'solid', width: 1.5 }, label: { show: false } } }],
  }), [d])
  const over = p.distribution.filter((x) => x >= 0.5).length
  const lead = Math.max(...d.importance.map((f) => f.importance), 1e-6)
  const log = d.logged
  const today = new Date().toLocaleDateString('sv') // 2026-12-25 这种写法
  return (
    <div>
      <RawPrice meta={res.meta} what="这次的结果" />
      <p className="tl-say">模型说{name}未来 {d.horizon} 个交易日上涨的概率是 {pct(p.prob_up, 0, false)}，{d.beats_baselines ? '它过去比瞎猜好一点' : d.has_edge ? '但它过去说的概率不准' : '但它过去并不比瞎猜准'}</p>
      <p className="tl-lead"><b>{d.beats_baselines ? '优势很小，不要只看它做决定。' : '别拿来决定买卖。'}</b>{d.has_edge && !d.beats_baselines && '它分得出一点高低，但误差比笨办法还大。'}拿过去的数据考了 {num(d.oos.n)} 天，猜对 {pct(d.oos.accuracy, 1, false)}；如果每天都猜同一个方向，也能对 {pct(d.oos.baseline_accuracy, 1, false)}。</p>
      {log && <p className="faint mt-s">{log.duplicate ? `${String(log.created_at).slice(0, 10) === today ? '今天已经预测过了' : `用 ${d.as_of} 的数据已经预测过了`}，用的还是那一条记录（#${log.id}），不会重复计分。` : `已记下，编号 #${log.id}。${log.eligible ? `${log.entry_date} 开盘买入算起，到期后自动对答案。` : '因为是开盘以后才生成的，来不及照做，这条不计入成绩。'}`}</p>}
      <div className="grid g2" style={{ marginTop: 20 }}>
        <div className="card"><h3>上涨概率 <span className="sub">用 {d.as_of} 收盘的数据</span></h3>
          <p style={{ fontSize: 40, fontWeight: 600, lineHeight: 1.1 }}>{pct(p.prob_up, 1, false)}</p>
          <Prob p={p.prob_up} lo={p.p05} hi={p.p95} />
          <p className="muted mt">换着数据训练 {p.ensemble_size} 遍，答案大多落在 {pct(p.p05, 0, false)} 到 {pct(p.p95, 0, false)} 之间。范围越宽，说明它自己越拿不准。{p.empirical_hit_rate != null ? `过去它给出差不多的概率时，实际涨了 ${pct(p.empirical_hit_rate, 0, false)}。` : '过去很少给出这样的概率，没法比较。'}</p>
          <details className="tl-more mt-s"><summary>{p.ensemble_size} 个模型各自怎么说</summary><EChart option={dist} height={180} theme={theme} label="各个模型给出的上涨概率分布" /><p className="faint">{over} 个说超过一半（蓝色），{p.distribution.length - over} 个说不到一半（灰色）。</p></details>
        </div>
        <div className="card"><h3>它过去考得怎么样 <span className="sub">中间的横线等于瞎猜，柱子越高越好</span></h3>
          <EChart option={folds} height={210} theme={theme} label={'每一段时间的 AUC：' + d.folds.map((f) => fmt(f.auc, 2)).join('、')} />
          <p className="muted mt">把历史切成 {d.folds.length} 段，每次只用更早的数据学，再去考后面一段。总的 AUC 是 {fmt(d.oos.auc, 3)}，95% 的把握在 {fmt(d.oos.auc_ci95[0], 3)} 到 {fmt(d.oos.auc_ci95[1], 3)} 之间{d.oos.auc_ci95[0] <= 0.5 && d.oos.auc_ci95[1] >= 0.5 ? '，包含 0.5，也就是分不清是不是蒙的' : ''}。</p>
        </div>
      </div>
      <div className="card tl-folds mt">
      <details className="tl-more"><summary>和几种笨办法比 <span>同样的 {num(d.oos.n)} 天</span></summary>
        <MetricTable rows={[{ model: d.model, name: d.model_name, ...d.oos }, ...Object.entries(d.baselines).map(([k, b]) => ({ model: k, ...b }))]} />
        <p className="faint mt-s">随机预测是乱猜。历史平均概率是永远回答“过去平均有多少天会涨”。简单动量只看最近 20 天涨没涨。模型的误差分要比它们都低，才算有用。技能分大于 0 才表示比“历史平均概率”强。这段时间实际上涨的比例是 {pct(d.oos.up_rate, 1, false)}，对数损失 {fmt(d.oos.log_loss, 4)}。</p></details>
      <details className="tl-more"><summary>它说的概率靠谱吗 <span>说 60% 的时候，是不是真有 60% 涨了</span></summary>
        <EChart option={calib} height={300} theme={theme} label="校准图：模型说的概率和实际上涨比例" /><p className="faint">虚线表示说多少就是多少。点越靠近虚线，说的概率越可信。点越大，次数越多。</p></details>
      <details className="tl-more"><summary>它主要看什么 <span>打乱某项数据后，成绩会差多少</span></summary>
        <div className="scroll"><table className="t"><tbody>{d.importance.map((f) => <tr key={f.feature}><td>{f.label}</td><td style={{ width: '45%' }}><div className="tl-mini"><i style={{ width: Math.max(0, (f.importance / lead) * 100) + '%' }} /></div></td><td className="r">{fmt(f.importance, 4)}</td><td className="mono faint">{f.feature}</td></tr>)}</tbody></table></div>
        <p className="faint mt-s">接近 0 或者是负数，说明这项数据没帮上忙。</p></details>
      <details className="tl-more"><summary>考试的细节 <span>每一段时间的成绩、数据范围、方法</span></summary>
        <div className="scroll"><table className="t"><thead><tr><th>第几段</th><th>学到哪天</th><th>考试时间</th><th className="r">天数</th><th className="r">AUC</th><th className="r">猜对</th><th className="r">只猜一个方向</th><th className="r">误差分</th><th className="r">对照误差分</th><th className="r">实际上涨</th></tr></thead>
          <tbody>{d.folds.map((f) => <tr key={f.fold}><td>{f.fold}</td><td>{f.train_end}</td><td>{f.test_start} 到 {f.test_end}</td><td className="r">{f.test_n}</td><td className="r">{fmt(f.auc, 3)}</td><td className="r">{pct(f.accuracy, 1, false)}</td><td className="r">{pct(f.baseline_accuracy, 1, false)}</td><td className="r">{fmt(f.brier, 4)}</td><td className="r">{fmt(f.brier_baseline, 4)}</td><td className="r">{pct(f.up_rate, 1, false)}</td></tr>)}</tbody></table></div>
        <p className="faint mt">预测的是：{d.method.label}。{d.method.cv}，前后各空出 {d.method.purge} 天和 {d.method.embargo} 天，防止偷看答案。数据从 {d.dataset.start} 到 {d.dataset.end}，{num(d.dataset.samples)} 个样本，{d.dataset.features} 项特征。{d.dataset.label_overlap_note}。</p>
        <p className="faint mt-s">{d.verdict}</p></details>
      </div>
      <p className="faint mt">{d.disclaimer}</p>
      <div className="mt-s"><Meta meta={res.meta} /></div>
    </div>
  )
}

const code = (a) => (/^\d{6}$/.test(a || '') ? a : null)
export default function Predict({ arg, theme }) {
  useTitle('AI 概率预测')
  const other = code(arg) && keep.form.symbol !== arg
  const [form, setFormRaw] = useState(() => ({ ...keep.form, ...(code(arg) ? { symbol: arg } : {}) }))
  const [res, setResRaw] = useState(other ? null : keep.res)
  const [cmp, setCmpRaw] = useState(other ? null : keep.cmp)
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(null) // one / all
  const out = useRef(null)
  const log = useApi('/ml/predictions?limit=50')
  const models = useApi('/ml/models').data?.data?.models
  const name = useName(form.symbol)
  const setForm = (patch) => setFormRaw((f) => (keep.form = { ...f, ...patch }))
  const setRes = (r) => { keep.res = r; setResRaw(r) }
  const setCmp = (r) => { keep.cmp = r; setCmpRaw(r) }
  useEffect(() => { keep.form = form }, [])
  const run = async (kind) => {
    setBusy(kind); setErr(null)
    setTimeout(() => out.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }), 60)
    const body = { symbol: form.symbol, horizon: +form.horizon }
    try {
      if (kind === 'one') { setRes(null); setRes({ ...(await post('/ml/predict', { ...body, model: form.model })), symbol: form.symbol, name }); log.reload() }
      else { setCmp(null); const { job_id } = await post('/ml/compare', body); setCmp({ ...(await waitJob(job_id)), name }) }
    } catch (e) { setErr(e.message) }
    setBusy(null)
  }
  const evaluate = () => post('/ml/predictions/evaluate', {}).then((r) => { toast(r.data.evaluated ? `对了 ${r.data.evaluated} 条答案` : '现在没有新到期的预测'); log.reload() }).catch((e) => toast(e.message, 'err'))
  const d = res?.data, L = log.data?.data
  return (
    <div className="tl-page">
      <header className="tl-head"><div><h1>AI 概率预测</h1><p>让模型从过去的数据里估计涨跌的可能性。它经常不准，所以每次都记下来，到期对答案。</p></div></header>
      {log.loading && !L ? <Loading /> : log.error ? <ErrorBox error={log.error} onRetry={log.reload} /> : <Score d={L} onEvaluate={evaluate} />}

      <form className="card" style={{ marginTop: 24 }} onSubmit={(e) => { e.preventDefault(); run('one') }}>
        <h3>自己试一次</h3>
        <div className="grid g3" style={{ alignItems: 'start' }}>
          <StockField value={form.symbol} onPick={(s) => setForm({ symbol: s.symbol })} />
          <div className="tl-f"><span>看几个交易日以后</span><Seg label="看几个交易日以后" value={+form.horizon} onChange={(v) => setForm({ horizon: v })} options={DAYS.map((n) => [n, n + ' 天'])} /></div>
          <label className="f">用哪个模型<select className="input" value={form.model} onChange={(e) => setForm({ model: e.target.value })}>{Object.entries(models || MODELS).map(([k, v]) => <option key={k} value={k}>{MODELS[k] || v}</option>)}</select></label>
        </div>
        <div className="row mt"><button className="btn primary" disabled={!!busy || !form.symbol}>{busy === 'one' ? <><span className="spin" />训练和考试中…</> : '开始预测'}</button>
          <button type="button" className="btn" disabled={!!busy || !form.symbol} onClick={() => run('all')}>{busy === 'all' ? <><span className="spin" />正在比较…</> : '几个模型都比一比'}</button>
          <span className="faint">{busy === 'one' ? '一般要 5 到 30 秒' : busy === 'all' ? '要半分钟到两分钟' : '每次预测都会留下记录'}</span></div>
        <details className="tl-more mt-s"><summary>我们检验过：没发现可靠的预测能力</summary>
          <p className="muted">2026 年 12 月，用 600519、000001、300750 三只股票，预测 5 天和 20 天后的涨跌。5 种模型的 AUC 95% 区间全部包含 0.5，误差分全部比“历史平均概率”还差。也就是说，没有一个能稳定地比瞎猜准。这一页适合用来学方法，不适合用来决定买卖。</p></details>
      </form>

      <div ref={out} style={{ scrollMarginTop: 76 }}>
        {err && <div className="notice err mt" role="alert"><b>没算成：</b>{err}</div>}
        {d && <div style={{ marginTop: 26 }}>{d.error ? <div className="notice"><b>算不了：</b>{d.error}</div> : <Outcome res={res} theme={theme} />}</div>}
        {cmp && (cmp.error ? <div className="notice mt"><b>比不了：</b>{cmp.error}</div> : (
          <div className="card" style={{ marginTop: 20 }}><h3>几个模型比一比 <span className="sub">{tidy(cmp.name) || cmp.symbol}，看 {cmp.horizon} 天</span></h3>
            <p style={{ marginBottom: 12 }}>{cmp.summary}</p>
            <MetricTable rows={[...cmp.models, ...cmp.baselines]} showEdge />
            <p className="faint mt-s">考试时间 {cmp.dataset.oos_start} 到 {cmp.dataset.oos_end}，共 {num(cmp.dataset.oos_samples)} 天，分 {cmp.dataset.folds} 段，前后各空出 {cmp.dataset.purge} 天和 {cmp.dataset.embargo} 天。</p></div>))}
      </div>
      {L?.records.length > 0 && <LogTable records={L.records} />}
      <Disclaimer />
    </div>
  )
}
