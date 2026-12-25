import { useMemo, useState } from 'react'
import { post, fmt, pct, cls, useApi, waitJob } from '../api'
import { EChart, ErrorBox, Meta, Seg, Stat, Disclaimer, StockSearch, baseAxis, tooltip } from '../components/ui'

export default function Predict({ arg, theme }) {
  const [symbol, setSymbol] = useState(/^\d{6}$/.test(arg || '') ? arg : '600519')
  const [horizon, setHorizon] = useState(5)
  const [model, setModel] = useState('gbdt')
  const [res, setRes] = useState(null)
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(false)
  const [cmp, setCmp] = useState(null)
  const [cmpBusy, setCmpBusy] = useState(false)
  const log = useApi('/ml/predictions?limit=50')
  const run = async () => {
    setBusy(true); setErr(null); setRes(null)
    try { setRes(await post('/ml/predict', { symbol, horizon: +horizon, model })); log.reload() } catch (e) { setErr(e.message) }
    setBusy(false)
  }
  const compare = async () => {
    setCmpBusy(true); setErr(null); setCmp(null)
    try { const { job_id } = await post('/ml/compare', { symbol, horizon: +horizon }); setCmp(await waitJob(job_id)) } catch (e) { setErr(e.message) }
    setCmpBusy(false)
  }
  const evaluate = async () => { try { await post('/ml/predictions/evaluate', {}); log.reload() } catch (e) { setErr(e.message) } }
  const d = res?.data
  const dist = useMemo(() => d && !d.error ? (p) => {
    const bins = Array.from({ length: 20 }, (_, i) => i * 0.05)
    const counts = bins.map((b) => d.prediction.distribution.filter((x) => x >= b && x < b + 0.05).length)
    return {
      grid: { left: 36, right: 10, top: 12, bottom: 30 }, tooltip: tooltip(p, { axisPointer: { type: 'shadow' } }),
      xAxis: { type: 'category', data: bins.map((b) => (b * 100).toFixed(0) + '%'), ...baseAxis(p) }, yAxis: { type: 'value', minInterval: 1, ...baseAxis(p) },
      series: [{ type: 'bar', name: '模型数', data: counts, itemStyle: { color: p.s[0], borderRadius: [3, 3, 0, 0] },
        markLine: { symbol: 'none', silent: true, data: [{ xAxis: '50%' }], lineStyle: { color: p.text3, type: 'dashed' }, label: { formatter: '50%', color: p.text3 } } }],
    }
  } : null, [d])
  const calib = useMemo(() => d && !d.error ? (p) => ({
    grid: { left: 44, right: 10, top: 24, bottom: 34 }, legend: { top: 0, textStyle: { color: p.text2 } },
    tooltip: { trigger: 'item', backgroundColor: p.panel, borderColor: p.border, textStyle: { color: p.text }, formatter: (x) => x.seriesName === '实际' ? `预测均值 ${(x.value[0] * 100).toFixed(1)}%<br/>实际上涨 ${(x.value[1] * 100).toFixed(1)}%<br/>样本 ${x.value[2]}` : '' },
    xAxis: { type: 'value', min: 0.2, max: 0.8, name: '预测概率', nameLocation: 'middle', nameGap: 22, nameTextStyle: { color: p.text3 }, ...baseAxis(p) },
    yAxis: { type: 'value', min: 0.2, max: 0.8, name: '实际频率', nameTextStyle: { color: p.text3 }, ...baseAxis(p) },
    series: [
      { name: '完美校准', type: 'line', data: [[0.2, 0.2], [0.8, 0.8]], showSymbol: false, lineStyle: { type: 'dashed', color: p.text3 }, itemStyle: { color: p.text3 } },
      { name: '实际', type: 'scatter', data: d.calibration.map((c) => [c.predicted, c.actual, c.n]), symbolSize: (v) => Math.max(8, Math.min(26, Math.sqrt(v[2]) * 1.5)), itemStyle: { color: p.s[0], borderColor: p.panel, borderWidth: 2 } },
    ],
  }) : null, [d])
  const folds = useMemo(() => d && !d.error ? (p) => ({
    grid: { left: 44, right: 10, top: 24, bottom: 26 }, legend: { top: 0, textStyle: { color: p.text2 } }, tooltip: tooltip(p, { axisPointer: { type: 'shadow' } }),
    xAxis: { type: 'category', data: d.folds.map((f) => `第${f.fold}折\n${f.test_start.slice(0, 7)}`), ...baseAxis(p) },
    yAxis: { type: 'value', min: 0.3, max: 0.7, ...baseAxis(p) },
    series: [{ name: '样本外 AUC', type: 'bar', data: d.folds.map((f) => f.auc), itemStyle: { color: p.s[0], borderRadius: [3, 3, 0, 0] }, barMaxWidth: 26,
      markLine: { symbol: 'none', silent: true, data: [{ yAxis: 0.5 }], lineStyle: { color: p.text3, type: 'dashed' }, label: { formatter: '随机=0.5', color: p.text3 } } }],
  }) : null, [d])
  return (
    <div>
      <div className="card">
        <h3>AI 走势概率预测 <span className="sub">5 种模型 · Purged Walk-Forward 样本外验证（禁止随机切分）· 与 3 个朴素基线比较 · 预测记录不可篡改</span></h3>
        <div className="notice" style={{ marginBottom: 10 }}>实测结论（2026-12 审计）：在 600519、000001、300750 的 5 日与 20 日预测上，5 种模型的样本外 AUC 95% 置信区间<b>全部包含 0.5</b>，
          Brier 分数<b>全部劣于</b>“历史平均概率”基线 —— 即<b>没有发现可靠的预测能力</b>。本页用于学习与检验方法，请勿据此交易。</div>
        <div className="row">
          <label className="f">股票<div className="row"><input className="input" style={{ width: 90 }} value={symbol} onChange={(e) => setSymbol(e.target.value)} /><StockSearch width={180} onPick={(s) => setSymbol(s.symbol)} placeholder="搜索…" /></div></label>
          <label className="f">预测周期<Seg value={horizon} onChange={setHorizon} options={[[1, '1日'], [3, '3日'], [5, '5日'], [10, '10日'], [20, '20日']]} /></label>
          <label className="f">模型<Seg value={model} onChange={setModel} options={[['logistic', '逻辑回归'], ['random_forest', '随机森林'], ['gbdt', 'HistGBDT'], ['lightgbm', 'LightGBM'], ['xgboost', 'XGBoost']]} /></label>
          <button className="btn primary" style={{ alignSelf: 'flex-end' }} disabled={busy} onClick={run}>{busy ? <><span className="spin" /> 训练与验证中…</> : '开始预测'}</button>
          <button className="btn" style={{ alignSelf: 'flex-end' }} disabled={cmpBusy} onClick={compare}>{cmpBusy ? <><span className="spin" /> 5 个模型对比中…</> : '全部模型对比'}</button>
        </div>
      </div>
      {err && <div className="mt"><ErrorBox error={err} /></div>}
      {d && d.error && <div className="notice mt">{d.error}</div>}
      {d && !d.error && (
        <>
          <div className={'notice mt ' + (d.has_edge ? 'info' : '')} style={{ fontSize: 13.5 }}><b>{d.has_edge ? '⚖️ 有微弱统计证据' : '⚠️ 没有可靠预测力'}</b>：{d.verdict}</div>
          <div className="grid g2 mt">
            <div className="card">
              <h3>预测结果 <span className="sub">基于 {d.as_of} 收盘数据 · {d.method.label}</span></h3>
              <div className="row" style={{ gap: 26, alignItems: 'flex-end' }}>
                <div><div className="faint">上涨概率（集成均值）</div><div className="big" style={{ fontSize: 34 }}>{pct(d.prediction.prob_up, 1, false)}</div></div>
                <div><div className="faint">90% 区间（模型不确定性）</div><div className="big">{pct(d.prediction.p05, 0, false)} – {pct(d.prediction.p95, 0, false)}</div></div>
                <div><div className="faint">历史同概率区间实际命中</div><div className="big">{d.prediction.empirical_hit_rate != null ? pct(d.prediction.empirical_hit_rate, 0, false) : '样本不足'}</div></div>
              </div>
              <div className="faint mt">{d.prediction.ensemble_size} 个模型在分块 bootstrap 重采样数据上训练的预测分布：分布越宽，模型越不确定。</div>
              {dist && <EChart option={dist} height={180} theme={theme} />}
            </div>
            <div className="card">
              <h3>样本外检验 <span className="sub">{d.oos.n} 个样本外预测</span></h3>
              <div className="stats">
                <Stat k="AUC" v={fmt(d.oos.auc, 3)} title="0.5 = 随机猜测" />
                <Stat k="AUC 95% 置信区间" v={`${fmt(d.oos.auc_ci95[0], 3)}–${fmt(d.oos.auc_ci95[1], 3)}`} />
                <Stat k="准确率" v={pct(d.oos.accuracy, 1, false)} />
                <Stat k="多数类基线准确率" v={pct(d.oos.baseline_accuracy, 1, false)} />
                <Stat k="Brier 分数" v={fmt(d.oos.brier, 4)} />
                <Stat k="Brier 技能分" v={fmt(d.oos.brier_skill, 3)} c={d.oos.brier_skill > 0 ? 'up' : 'down'} title=">0 表示优于用历史上涨频率做预测" />
                <Stat k="Log Loss" v={fmt(d.oos.log_loss, 4)} />
                <Stat k="样本外上涨频率" v={pct(d.oos.up_rate, 1, false)} />
              </div>
              {folds && <EChart option={folds} height={200} theme={theme} />}
            </div>
          </div>
          <div className="card mt"><h3>与朴素基线比较 <span className="sub">完全相同的 {d.oos.n} 个样本外日期 · 训练数据 {d.dataset.start} ~ {d.dataset.end}（{d.dataset.samples} 个样本，{d.dataset.features} 个特征）· {d.dataset.label_overlap_note}</span></h3>
            <MetricTable rows={[{ model: d.model, name: d.model_name + '（本模型）', ...d.oos }, ...Object.entries(d.baselines).map(([k, b]) => ({ model: k, ...b }))]} />
            <div className="faint">随机预测 = 均匀随机概率；历史平均概率 = 训练期上涨比例；简单动量 = 按 20 日收益正/负分组的训练期上涨比例。模型的 Brier 必须低于这些基线才算有用。</div>
          </div>
          <div className="grid g2 mt">
            <div className="card"><h3>校准曲线 <span className="sub">点越靠近虚线，概率越可信</span></h3>{calib && <EChart option={calib} height={280} theme={theme} />}</div>
            <div className="card"><h3>特征重要性 <span className="sub">置换重要性：打乱该特征后样本外 AUC 的下降</span></h3>
              <table className="t"><tbody>{d.importance.map((f) => (
                <tr key={f.feature}><td>{f.label}</td><td className="mono faint">{f.feature}</td><td style={{ width: '40%' }}><div className="bar-bg"><div className="bar-fg" style={{ width: Math.max(0, Math.min(100, f.importance / Math.max(d.importance[0].importance, 1e-6) * 100)) + '%' }} /></div></td><td className="r">{fmt(f.importance, 4)}</td></tr>))}</tbody></table>
              <div className="faint">重要性为负或接近 0 说明该特征在样本外没有帮助。</div></div>
          </div>
          <div className="card mt"><h3>各折明细 <span className="sub">{d.method.cv}，purge {d.method.purge} 天 + embargo {d.method.embargo} 天</span></h3>
            <table className="t"><thead><tr><th>折</th><th>训练截止</th><th>测试区间</th><th className="r">样本</th><th className="r">AUC</th><th className="r">准确率</th><th className="r">基线准确率</th><th className="r">Brier</th><th className="r">Brier基线</th><th className="r">上涨频率</th></tr></thead>
              <tbody>{d.folds.map((f) => <tr key={f.fold}><td>{f.fold}</td><td>{f.train_end}</td><td>{f.test_start} ~ {f.test_end}</td><td className="r">{f.test_n}</td><td className="r">{fmt(f.auc, 3)}</td><td className="r">{pct(f.accuracy, 1, false)}</td><td className="r">{pct(f.baseline_accuracy, 1, false)}</td><td className="r">{fmt(f.brier, 4)}</td><td className="r">{fmt(f.brier_baseline, 4)}</td><td className="r">{pct(f.up_rate, 1, false)}</td></tr>)}</tbody></table>
            <div className="notice mt">{d.disclaimer}</div>
            <div className="mt"><Meta meta={res.meta} /></div>
          </div>
        </>
      )}
      {cmp && !cmp.error && (
        <div className="card mt"><h3>多模型对比 <span className="sub">{cmp.symbol} · {cmp.horizon} 日 · 样本外 {cmp.dataset.oos_start} ~ {cmp.dataset.oos_end}（{cmp.dataset.oos_samples} 个）· {cmp.dataset.folds} 折，purge {cmp.dataset.purge} + embargo {cmp.dataset.embargo}</span></h3>
          <MetricTable rows={[...cmp.models, ...cmp.baselines]} showEdge />
          <div className="notice mt">{cmp.summary}</div></div>)}
      {cmp && cmp.error && <div className="notice mt">{cmp.error}</div>}
      <PredictionLog log={log} onEvaluate={evaluate} />
      <Disclaimer />
    </div>
  )
}

function MetricTable({ rows, showEdge }) {
  return (
    <div className="scroll"><table className="t">
      <thead><tr><th>模型 / 基线</th><th className="r">Accuracy</th><th className="r">Precision</th><th className="r">Recall</th><th className="r">F1</th><th className="r">ROC-AUC</th><th>AUC 95% 区间</th><th className="r">Brier</th><th className="r">Brier 技能分</th>{showEdge && <th>预测力</th>}</tr></thead>
      <tbody>{rows.map((m) => (
        <tr key={m.model}><td>{m.name}</td><td className="r">{pct(m.accuracy, 1, false)}</td><td className="r">{pct(m.precision, 1, false)}</td><td className="r">{pct(m.recall, 1, false)}</td><td className="r">{fmt(m.f1, 3)}</td>
          <td className="r">{fmt(m.auc, 3)}</td><td className="faint">{m.auc_ci95 ? `${fmt(m.auc_ci95[0], 3)}–${fmt(m.auc_ci95[1], 3)}` : ''}</td><td className="r">{fmt(m.brier, 4)}</td>
          <td className={'r ' + (m.brier_skill > 0 ? 'up' : 'down')}>{fmt(m.brier_skill, 3)}</td>
          {showEdge && <td>{m.has_edge === undefined ? <span className="faint">基线</span> : m.has_edge ? '有（区间 > 0.5）' : <span className="faint">无</span>}</td>}</tr>))}</tbody>
    </table></div>
  )
}

function PredictionLog({ log, onEvaluate }) {
  const d = log.data?.data
  if (!d) return null
  const st = d.stats, ch = d.chain
  return (
    <div className="card mt">
      <h3>历史预测记录 <span className="sub">只追加、哈希链防篡改 · 每次“开始预测”与每个交易日 18:30 的自选股预测都会记录 · 到期后自动对照真实走势</span></h3>
      <div className="row">
        <span className={ch.intact ? 'up' : 'down'}>{ch.intact ? `✓ 哈希链完整（${ch.records} 条）` : `✗ 发现被修改的记录：${ch.broken_ids.join(', ')}`}</span>
        <span className="faint">已记录 {st.logged} · 可计分 {st.eligible} · 已到期评估 {st.evaluated}</span>
        <button className="btn sm" onClick={onEvaluate}>立即评估到期预测</button>
      </div>
      {st.evaluated > 0 ? (
        <div className="stats mt">
          <Stat k="真实命中率" v={pct(st.hit_rate, 1, false)} /><Stat k="实际上涨比例" v={pct(st.actual_up_rate, 1, false)} />
          <Stat k="Brier" v={fmt(st.brier, 4)} /><Stat k="Brier（恒报 50%）" v={fmt(st.brier_always_half, 4)} />
          <Stat k="概率>50% 时平均收益" v={pct(st.mean_return_when_prob_gt_half)} /><Stat k="概率≤50% 时平均收益" v={pct(st.mean_return_when_prob_le_half)} />
          {st.auc != null && <Stat k="真实 AUC" v={fmt(st.auc, 3)} />}
        </div>) : <div className="faint mt">{st.note}</div>}
      {st.note && st.evaluated > 0 && <div className="faint">{st.note}</div>}
      <div className="scroll mt"><table className="t">
        <thead><tr><th>#</th><th>生成时间</th><th>股票</th><th>数据截至</th><th>周期</th><th>模型</th><th className="r">上涨概率</th><th>入场日</th><th>计分</th><th>结束日</th><th className="r">实际收益</th><th>哈希</th></tr></thead>
        <tbody>{d.records.map((r) => (
          <tr key={r.id}><td>{r.id}</td><td className="faint">{String(r.created_at).slice(0, 16).replace('T', ' ')}</td><td>{r.symbol}</td><td>{r.as_of}</td><td>{r.horizon}日</td><td>{r.model}</td>
            <td className="r">{pct(r.prob_up, 1, false)}</td><td>{r.entry_date}</td><td>{r.eligible ? '是' : <span className="faint" title="入场日开盘后才生成，无法据此在开盘交易">否</span>}</td>
            <td>{r.exit_date || <span className="faint">待到期</span>}</td><td className={'r ' + cls(r.realized_ret)}>{r.realized_ret != null ? pct(r.realized_ret) : ''}</td><td className="mono faint">{r.hash.slice(0, 10)}…</td></tr>))}</tbody>
      </table></div>
    </div>
  )
}
