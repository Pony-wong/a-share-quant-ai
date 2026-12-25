import { useEffect, useMemo, useRef, useState } from 'react'
import * as echarts from 'echarts/core'
import './ECharts' // 注册用到的图形
import { money, pctRaw } from '../api'
import { Pct, baseAxis, palette } from './ui'

/**
 * 专业 K 线图：主图（K 线 + 均线 / EMA / 布林带 + 条件触发标记）、成交量、一个副图指标。
 * 每块各有自己的坐标轴，不把两种单位画在一起。
 * 读数固定写在图的上方和每块的左上角，不用浮动提示框，手指或鼠标不会挡住 K 线。
 */
const WEEK = '日一二三四五六'
// [列名, 显示名, 颜色序号]：颜色跟着指标走，切换时不会变
const OVERLAYS = {
  ma: [['ma5', 'MA5', 3], ['ma10', 'MA10', 4], ['ma20', 'MA20', 0], ['ma60', 'MA60', 6]],
  ema: [['ema12', 'EMA12', 3], ['ema26', 'EMA26', 0]],
  boll: [['boll_up', '上轨', 1], ['boll_mid', '中轨', 0], ['boll_low', '下轨', 2]],
  none: [],
}
const SUBS = {
  macd: { name: 'MACD', arg: '(12, 26, 9)', lines: [['dif', 'DIF', 3], ['dea', 'DEA', 0]], bar: ['macd', '柱'], digits: 3 },
  kdj: { name: 'KDJ', arg: '(9, 3, 3)', lines: [['kdj_k', 'K', 3], ['kdj_d', 'D', 0], ['kdj_j', 'J', 4]], digits: 1, guides: [20, 80] },
  rsi: { name: 'RSI', lines: [['rsi6', 'RSI6', 3], ['rsi14', 'RSI14', 0]], digits: 1, guides: [30, 70] },
  atr: { name: 'ATR', arg: '(14)', lines: [['atr', 'ATR14', 1]], digits: 3 },
  obv: { name: 'OBV', lines: [['obv', 'OBV', 2]], show: (v) => money(v).replace('.00', '') },
}
const MANY = 500 // 图里超过这么多根，条件标记就会糊成一片，不画了
const MIN = 15    // 最少看这么多根
const ok = (v) => v !== null && v !== undefined && !Number.isNaN(v)
const short = (v) => (Math.abs(v) >= 1e8 ? +(v / 1e8).toFixed(1) + '亿' : Math.abs(v) >= 1e4 ? +(v / 1e4).toFixed(0) + '万' : String(+v.toFixed(2)))

// 横轴刻度：标在每周（或每月、每季、每年）的第一根上，个数按图宽来定，不重复也不挤
const weekNo = (d) => Math.floor((Date.parse(d) / 864e5 + 3) / 7)
const monthNo = (d) => +d.slice(0, 4) * 12 + +d.slice(5, 7) - 1
function pickTick({ w, m }, a, b, room) {
  const fit = (span, steps) => steps.find((s) => span / s <= room)
  const months = m[b] - m[a] + 1, byWeek = months <= 4 && fit(w[b] - w[a] + 1, [1, 2, 4])
  return byWeek ? ['w', byWeek] : ['m', fit(months, [1, 2, 3, 6, 12, 24, 36, 60]) || 120]
}

function layout(height, compact) {
  const top = compact ? 44 : 28, gap = 28, bottom = compact ? 70 : 58
  const room = height - top - gap * 2 - bottom
  const main = Math.round(room * 0.66), vol = Math.round(room * 0.14)
  return { top, main, volTop: top + main + gap, vol, subTop: top + main + vol + gap * 2, sub: room - main - vol, bottom, right: compact ? 50 : 62 }
}

const Key = ({ color, children, dash }) => <span className="mk-key"><i className={dash ? 'dash' : ''} style={{ '--c': `var(--s${color + 1})` }} />{children}</span>

export default function KChart({ data, overlay = 'ma', sub = 'macd', showMarkers = true, theme, height = 620, compact = false, range = 'all', onRange, label, raw, children }) {
  const box = useRef(null)
  const chart = useRef(null)
  const view = useRef({})          // 当前看的是第几根到第几根；切换指标、深浅色时保持不变
  const cb = useRef(null)
  cb.current = onRange
  const [at, setAt] = useState(null) // 十字线停在哪一根；没停就显示最后一根
  const [win, setWin] = useState(null)
  const c = data.columns
  const n = c.date.length
  const dims = layout(height, compact)

  const id = data.symbol + data.period
  if (view.current.id !== id || view.current.n !== n || (range && view.current.range !== range)) {
    const span = range === 'all' || !range ? n : Math.min(n, +range)
    view.current = { id, n, range, a: Math.max(0, n - span), b: n - 1 }
  }

  const cal = useMemo(() => ({ w: c.date.map(weekNo), m: c.date.map(monthNo) }), [data])
  const retick = useRef(null)
  retick.current = () => { // 重新挑刻度，返回和之前比有没有变
    const v = view.current, old = String(v.tick)
    v.tick = pickTick(cal, v.a, v.b, (box.current.clientWidth - dims.right) / (compact ? 50 : 66))
    return String(v.tick) !== old
  }

  // 同一天同一方向的几条规则合成一个标记
  const marks = useMemo(() => {
    const pos = new Map(c.date.map((d, i) => [d, i]))
    const out = new Map()
    for (const m of data.markers || []) {
      const i = pos.get(m.date)
      if (i === undefined) continue
      const k = i + m.kind
      if (!out.has(k)) out.set(k, { i, kind: m.kind, price: m.price, names: [] })
      out.get(k).names.push(m.name)
    }
    return [...out.values()]
  }, [data])

  const points = (kind) => (showMarkers && view.current.b - view.current.a < MANY ? marks.filter((m) => m.kind === kind).map((m) => [m.i, m.price]) : [])
  const redraw = useRef(null)
  redraw.current = () => { // 看的范围变了：刻度、条件标记跟着变
    const few = view.current.b - view.current.a < MANY, changed = few !== view.current.few
    view.current.few = few
    if (retick.current() || changed) chart.current.setOption({ series: ['buy', 'sell'].map((k) => ({ id: k, data: points(k) })) })
  }

  const option = useMemo(() => (p) => {
    const { top, main, volTop, vol, subTop, sub: subH, right } = dims
    const ax = baseAxis(p)
    const last = n - 1
    const rise = (i) => c.close[i] >= c.open[i]
    const line = (gi) => ([key, name, color], extra) => ({
      name, type: 'line', data: c[key], xAxisIndex: gi, yAxisIndex: gi, showSymbol: false, silent: true, z: 3,
      lineStyle: { width: 1.5, color: p.s[color], ...extra }, itemStyle: { color: p.s[color] },
    })
    const S = SUBS[sub]
    const subSeries = S.lines.map((l) => line(2)(l))
    if (S.bar) subSeries.unshift({ name: S.bar[1], type: 'bar', data: c[S.bar[0]].map((v) => ({ value: v, itemStyle: { color: v >= 0 ? p.up : p.down } })), xAxisIndex: 2, yAxisIndex: 2, barMaxWidth: 6, silent: true })
    if (S.guides) subSeries[subSeries.length - 1].markLine = { silent: true, symbol: 'none', animation: false, lineStyle: { color: p.text3, type: [3, 4], width: 1 }, label: { show: false }, data: S.guides.map((v) => ({ yAxis: v })) }
    const candle = c.date.map((_, i) => [c.open[i], c.close[i], c.low[i], c.high[i]])
    const dim = data.partial_last ? { opacity: 0.55 } : null
    if (dim) candle[last] = { value: candle[last], itemStyle: dim }
    const lastUp = last < 1 || c.close[last] >= c.close[last - 1]
    const scatter = (kind) => ({
      id: kind, name: kind === 'buy' ? '偏多条件' : '偏空条件', type: 'scatter', xAxisIndex: 0, yAxisIndex: 0, silent: true, z: 4, symbol: 'triangle', symbolSize: compact ? 7 : 8,
      symbolRotate: kind === 'buy' ? 0 : 180, symbolOffset: [0, kind === 'buy' ? 11 : -11], itemStyle: { color: kind === 'buy' ? p.up : p.down },
      data: points(kind),
    })
    retick.current(); view.current.few = view.current.b - view.current.a < MANY
    const isTick = (i) => { const [u, s] = view.current.tick, k = cal[u]; return i > 0 && Math.floor(k[i] / s) !== Math.floor(k[i - 1] / s) }
    const tickText = (v) => { const [u, s] = view.current.tick, m = +v.slice(5, 7); return u === 'w' ? v.slice(5) : m <= s ? v.slice(0, 4) + '年' : m + '月' }
    return {
      animation: false,
      textStyle: { fontFamily: getComputedStyle(document.body).fontFamily },
      tooltip: { trigger: 'axis', showContent: false, axisPointer: { type: 'cross', lineStyle: { color: p.text3, type: 'solid', width: 1 }, crossStyle: { color: p.text3, type: 'solid', width: 1 }, label: { backgroundColor: p.text2, color: p.panel, fontSize: 12, padding: [3, 6] } } },
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      grid: [{ left: 6, right, top, height: main }, { left: 6, right, top: volTop, height: vol }, { left: 6, right, top: subTop, height: subH }],
      xAxis: [0, 1, 2].map((gi) => ({
        type: 'category', data: c.date, gridIndex: gi, boundaryGap: true, ...ax, splitLine: { show: false },
        axisLabel: { ...ax.axisLabel, show: gi === 2, hideOverlap: true, interval: isTick, formatter: tickText },
        axisPointer: { label: { show: gi === 2 } },
      })),
      yAxis: [
        { scale: true, position: 'right', gridIndex: 0, ...ax, axisLine: { show: false }, splitNumber: 5, axisLabel: { ...ax.axisLabel, showMinLabel: false, formatter: (v) => +v.toFixed(2) }, axisPointer: { label: { formatter: (x) => Number(x.value).toFixed(2) } } },
        { min: 0, position: 'right', gridIndex: 1, ...ax, axisLine: { show: false }, splitNumber: 2, splitLine: { show: false }, axisLabel: { ...ax.axisLabel, showMinLabel: false, formatter: short }, axisPointer: { label: { formatter: (x) => short(Math.max(0, x.value)) } } },
        { scale: true, position: 'right', gridIndex: 2, ...ax, axisLine: { show: false }, splitNumber: 2, splitLine: { show: false }, axisLabel: { ...ax.axisLabel, formatter: short }, axisPointer: { label: { formatter: (x) => short(x.value) } } },
      ],
      dataZoom: [
        // 滚轮由下面的 onWheel 处理；手指上下滑不拦截，页面才滚得动
        { type: 'inside', xAxisIndex: [0, 1, 2], startValue: view.current.a, endValue: view.current.b, minValueSpan: MIN, zoomOnMouseWheel: false, moveOnMouseMove: true, moveOnMouseWheel: false, preventDefaultMouseMove: false },
        { type: 'slider', xAxisIndex: [0, 1, 2], startValue: view.current.a, endValue: view.current.b, minValueSpan: MIN, left: 6, right, bottom: 6, height: compact ? 30 : 22, showDetail: false, brushSelect: false,
          borderColor: 'transparent', backgroundColor: p.grid, fillerColor: 'rgba(128,128,140,.22)', dataBackground: { lineStyle: { color: p.text3, width: 1 }, areaStyle: { opacity: 0 } }, selectedDataBackground: { lineStyle: { color: p.text2, width: 1 }, areaStyle: { opacity: 0 } },
          handleStyle: { color: p.panel, borderColor: p.text3 }, moveHandleSize: 0, handleSize: compact ? '90%' : '80%' },
      ],
      series: [
        { name: 'K线', type: 'candlestick', data: candle, barMaxWidth: 14, itemStyle: { color: p.panel, color0: p.down, borderColor: p.up, borderColor0: p.down },
          markLine: { symbol: 'none', silent: true, animation: false, lineStyle: { color: lastUp ? p.up : p.down, type: [2, 4], width: 1 }, data: [{ yAxis: c.close[last] }],
            label: { position: 'end', distance: 4, formatter: c.close[last].toFixed(2), backgroundColor: lastUp ? p.up : p.down, color: p.panel, padding: [3, 5], borderRadius: 5, fontSize: 12, fontWeight: 600 } } },
        ...OVERLAYS[overlay].map((l) => line(0)(l, l[0] === 'boll_mid' ? { type: [4, 3] } : undefined)),
        scatter('buy'), scatter('sell'),
        { name: '成交量', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, barMaxWidth: 10, silent: true, data: c.volume.map((v, i) => ({ value: v, itemStyle: { color: rise(i) ? p.up : p.down, opacity: dim && i === last ? 0.4 : 0.72 } })) },
        line(1)(['vol_ma5', '5日均量', 3]),
        ...subSeries,
      ],
    }
  }, [data, overlay, sub, showMarkers, marks, height, compact, range])

  /** 换成看第 a 到第 b 根，超出两头就贴边。 */
  const show = (a, span) => {
    if (view.current.n <= MIN) return // 刚上市，没几根，不用缩放
    const s = Math.max(MIN, Math.min(view.current.n - 1, Math.round(span))), from = Math.max(0, Math.min(view.current.n - 1 - s, Math.round(a)))
    chart.current.dispatchAction({ type: 'dataZoom', startValue: from, endValue: from + s })
  }

  useEffect(() => {
    const ch = echarts.init(box.current, null, { renderer: 'canvas' })
    chart.current = ch
    // ECharts 会吞掉图上所有的滚轮，网页就滚不动了，所以在它之前接管：
    // 上下滚留给网页；按住 Ctrl 或 ⌘（触控板双指张合也算）缩放；触控板左右滑是平移
    let rest = 0
    const onWheel = (e) => {
      e.stopPropagation()
      const { a, b } = view.current, span = b - a
      if (e.ctrlKey || e.metaKey) {
        e.preventDefault()
        const k = Math.min(1.25, Math.max(0.8, Math.exp(e.deltaY * 0.01))), next = k > 1 ? Math.ceil(span * k) : Math.floor(span * k)
        const x = Math.min(1, Math.max(0, (ch.convertFromPixel({ xAxisIndex: 0 }, e.clientX - el.getBoundingClientRect().left) - a) / span))
        show(a + (span - Math.max(MIN, next)) * x, next)
      } else if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
        e.preventDefault()
        rest += (e.deltaX * span) / (el.clientWidth || 1)
        const step = Math.trunc(rest)
        if (step) { rest -= step; show(a + step, span) }
      }
    }
    const el = box.current
    el.addEventListener('wheel', onWheel, { capture: true, passive: false })
    const ro = new ResizeObserver(() => { ch.resize(); redraw.current() })
    ro.observe(box.current)
    ch.on('updateAxisPointer', (e) => { const x = e.axesInfo?.find((a) => a.axisDim === 'x'); setAt(x ? x.value : null) })
    ch.getZr().on('globalout', () => setAt(null))
    ch.on('datazoom', () => {
      const z = ch.getOption().dataZoom[0]
      const v = view.current
      v.a = Math.max(0, Math.round(z.startValue)); v.b = Math.min(v.n - 1, Math.round(z.endValue)); v.range = ''
      setWin([v.a, v.b])
      cb.current && cb.current('')
      redraw.current()
    })
    return () => { el.removeEventListener('wheel', onWheel, { capture: true }); ro.disconnect(); ch.dispose(); chart.current = null }
  }, [])
  useEffect(() => { chart.current.setOption(option(palette()), true); setWin([view.current.a, view.current.b]) }, [option, theme])
  useEffect(() => { setAt(null) }, [id, n])

  // 键盘：左右键逐根看，加减号缩放
  const onKey = (e) => {
    const { a, b } = view.current, i = at ?? b
    const zoom = (k) => { const span = Math.max(MIN, Math.min(n - 1, Math.round((b - a) * k))); show(b - span, span) }
    const step = { ArrowLeft: -1, ArrowRight: 1, PageUp: -20, PageDown: 20 }[e.key]
    if (step) { e.preventDefault(); chart.current.dispatchAction({ type: 'showTip', seriesIndex: 0, dataIndex: Math.min(b, Math.max(a, i + step)) }) }
    else if (e.key === 'Home' || e.key === 'End') { e.preventDefault(); chart.current.dispatchAction({ type: 'showTip', seriesIndex: 0, dataIndex: e.key === 'Home' ? a : b }) }
    else if (e.key === '+' || e.key === '=') zoom(0.6)
    else if (e.key === '-') zoom(1.6)
    else if (e.key === 'Escape') { chart.current.dispatchAction({ type: 'hideTip' }); setAt(null) }
  }

  const i = at !== null && at < n ? at : n - 1
  const chg = i > 0 && c.close[i - 1] ? (c.close[i] / c.close[i - 1] - 1) * 100 : null
  const S = SUBS[sub]
  const val = (key, digits = 2) => (ok(c[key][i]) ? Number(c[key][i]).toFixed(digits) : '—')
  const subVal = (key) => (ok(c[key][i]) ? (S.show ? S.show(c[key][i]) : Number(c[key][i]).toFixed(S.digits)) : '—')
  const crowded = view.current.b - view.current.a >= MANY
  const hit = showMarkers && !crowded ? marks.filter((m) => m.i === i) : []
  const live = data.partial_last && i === n - 1
  const [a, b] = win || [view.current.a, view.current.b]
  let hi = a, lo = a
  for (let k = a; k <= Math.min(b, n - 1); k++) { if (c.high[k] > c.high[hi]) hi = k; if (c.low[k] < c.low[lo]) lo = k }
  const first = a > 0 ? c.close[a - 1] : c.open[a]
  const unit = { daily: '日', weekly: '周', monthly: '月' }[data.period]
  const edge = compact ? 0 : dims.right // 手机窄，图例可以伸到价格轴上面
  return (
    <div className="mk-k">
      <div className="mk-read num">
        <b>{c.date[i]}{data.period === 'daily' && ' 周' + WEEK[new Date(c.date[i] + 'T00:00').getDay()]}</b>
        {live && <span className="tag t-warn">盘中，还没收盘</span>}
        <span>开 <b>{val('open')}</b></span><span>高 <b>{val('high')}</b></span><span>低 <b>{val('low')}</b></span><span>收 <b>{val('close')}</b></span>
        <Pct value={chg} size={14} />
        <span>量 <b>{money(c.volume[i])}股</b></span><span>额 <b>{money(c.amount[i])}元</b></span>
        {ok(c.turnover?.[i]) && <span>换手 <b>{val('turnover')}%</b></span>}
      </div>
      <div className="mk-canvas" style={{ height }} tabIndex={0} role="group" onKeyDown={onKey}
        aria-label={`${label || data.symbol} ${unit}K 线图，${c.date[a]} 到 ${c.date[Math.min(b, n - 1)]}。按左右方向键逐根查看，按加号减号缩放。`}>
        <div ref={box} style={{ height, width: '100%' }} />
        <div className="mk-legend num" style={{ top: 0, right: edge }}>
          {OVERLAYS[overlay].map(([k, t, color]) => <Key key={k} color={color} dash={k === 'boll_mid'}>{t} {val(k)}</Key>)}
          {hit.map((m) => <span key={m.kind} className={'mk-hit ' + (m.kind === 'buy' ? 'up' : 'down')}>{m.kind === 'buy' ? '偏多' : '偏空'}条件触发：{m.names.join('、')}</span>)}
          {showMarkers && crowded && marks.length > 0 && <span className="faint">范围缩到两年以内，才标出条件触发</span>}
        </div>
        <div className="mk-legend num" style={{ top: dims.volTop - 23, right: edge }}><span>成交量</span><Key color={3}>5{unit}均量 {ok(c.vol_ma5[i]) ? money(c.vol_ma5[i]) + '股' : '—'}</Key></div>
        <div className="mk-legend num" style={{ top: dims.subTop - 23, right: edge }}><span>{S.name}{!compact && S.arg && ' ' + S.arg}</span>{S.lines.map(([k, t, color]) => <Key key={k} color={color}>{t} {subVal(k)}</Key>)}{S.bar && <span>柱 {subVal(S.bar[0])}</span>}</div>
      </div>
      <div className="mk-foot">{children}<p className="num">图中这一段：{c.date[a]} 至 {c.date[Math.min(b, n - 1)]}，{pctRaw((c.close[Math.min(b, n - 1)] / first - 1) * 100)}；最高 {c.high[hi]?.toFixed(2)}（{c.date[hi]}），最低 {c.low[lo]?.toFixed(2)}（{c.date[lo]}）{raw && '。没有把分红送股算进去'}</p></div>
    </div>
  )
}
