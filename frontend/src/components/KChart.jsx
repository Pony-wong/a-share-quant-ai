import { useMemo } from 'react'
import { EChart, baseAxis, tooltip } from './ui'

/**
 * 专业 K 线图：主图（K 线 + 均线/EMA/布林带 + 信号标记）+ 成交量 + 一个副图指标（MACD/KDJ/RSI/ATR）。
 * 一个坐标轴只放一种量纲（价格 / 成交量 / 指标各自独立网格），不使用双 Y 轴。
 */
export default function KChart({ data, overlay = 'ma', sub = 'macd', showMarkers = true, theme, height = 620 }) {
  const option = useMemo(() => (p) => {
    const c = data.columns
    const n = c.date.length
    const ohlc = c.date.map((_, i) => [c.open[i], c.close[i], c.low[i], c.high[i]])
    const up = p.up, down = p.down
    const lines = []
    const line = (name, arr, color, extra = {}) => lines.push({
      name, type: 'line', data: arr, showSymbol: false, smooth: false, lineStyle: { width: 1.2, color }, itemStyle: { color }, xAxisIndex: 0, yAxisIndex: 0, ...extra,
    })
    if (overlay === 'ma') { line('MA5', c.ma5, p.s[3]); line('MA10', c.ma10, p.s[4]); line('MA20', c.ma20, p.s[0]); line('MA60', c.ma60, p.s[6]) }
    if (overlay === 'ema') { line('EMA12', c.ema12, p.s[3]); line('EMA26', c.ema26, p.s[0]) }
    if (overlay === 'boll') {
      line('BOLL上轨', c.boll_up, p.s[1]); line('BOLL中轨', c.boll_mid, p.s[0], { lineStyle: { width: 1, type: 'dashed', color: p.s[0] } }); line('BOLL下轨', c.boll_low, p.s[2])
    }
    const markers = showMarkers && data.markers ? data.markers.map((m) => ({
      coord: [m.date, m.price], value: m.kind === 'buy' ? 'B' : 'S', name: m.name,
      itemStyle: { color: m.kind === 'buy' ? up : down }, symbol: m.kind === 'buy' ? 'arrow' : 'arrow', symbolRotate: m.kind === 'buy' ? 0 : 180,
      symbolSize: 9, symbolOffset: [0, m.kind === 'buy' ? 10 : -10], label: { show: false },
    })) : []
    const volColor = c.date.map((_, i) => (c.close[i] >= c.open[i] ? up : down))
    const subSeries = []
    const sline = (name, arr, color) => subSeries.push({ name, type: 'line', data: arr, showSymbol: false, lineStyle: { width: 1.2, color }, itemStyle: { color }, xAxisIndex: 2, yAxisIndex: 2 })
    if (sub === 'macd') {
      subSeries.push({ name: 'MACD', type: 'bar', data: c.macd.map((v) => ({ value: v, itemStyle: { color: v >= 0 ? up : down } })), xAxisIndex: 2, yAxisIndex: 2, barMaxWidth: 6 })
      sline('DIF', c.dif, p.s[3]); sline('DEA', c.dea, p.s[0])
    }
    if (sub === 'kdj') { sline('K', c.kdj_k, p.s[3]); sline('D', c.kdj_d, p.s[0]); sline('J', c.kdj_j, p.s[4]) }
    if (sub === 'rsi') {
      sline('RSI6', c.rsi6, p.s[3]); sline('RSI14', c.rsi14, p.s[0])
      subSeries[subSeries.length - 1].markLine = { silent: true, symbol: 'none', lineStyle: { color: p.text3, type: 'dashed' }, label: { color: p.text3 }, data: [{ yAxis: 70 }, { yAxis: 30 }] }
    }
    if (sub === 'atr') sline('ATR14', c.atr, p.s[1])
    if (sub === 'obv') sline('OBV', c.obv, p.s[2])
    const start = Math.max(0, 100 - (180 / n) * 100)
    const ax = baseAxis(p)
    return {
      animation: false,
      legend: { top: 0, left: 8, textStyle: { color: p.text2, fontSize: 11 }, itemWidth: 14, itemHeight: 8, data: [...lines.map((l) => l.name), ...subSeries.map((s) => s.name)] },
      tooltip: tooltip(p, {
        formatter: (ps) => {
          const i = ps[0].dataIndex
          const chg = i > 0 ? (c.close[i] / c.close[i - 1] - 1) * 100 : null
          let s = `<b>${c.date[i]}</b>${data.partial_last && i === n - 1 ? ' <span style="color:' + p.warn + '">盘中临时</span>' : ''}<br/>`
          s += `开 ${c.open[i]}　收 <b>${c.close[i]}</b><br/>高 ${c.high[i]}　低 ${c.low[i]}<br/>`
          if (chg !== null) s += `涨跌 <span style="color:${chg >= 0 ? up : down}">${chg >= 0 ? '+' : ''}${chg.toFixed(2)}%</span><br/>`
          s += `成交量 ${(c.volume[i] / 1e4).toFixed(0)}万股　额 ${(c.amount[i] / 1e8).toFixed(2)}亿<br/>`
          ps.filter((x) => x.seriesType === 'line' || x.seriesName === 'MACD').forEach((x) => {
            const v = Array.isArray(x.value) ? x.value[1] : (x.value?.value ?? x.value)
            if (v !== null && v !== undefined) s += `${x.marker}${x.seriesName} ${Number(v).toFixed(3)}<br/>`
          })
          const mk = (data.markers || []).filter((m) => m.date === c.date[i])
          mk.forEach((m) => { s += `<span style="color:${m.kind === 'buy' ? up : down}">▲ ${m.name}</span><br/>` })
          return s
        },
      }),
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      grid: [{ left: 60, right: 16, top: 28, height: '52%' }, { left: 60, right: 16, top: '63%', height: '12%' }, { left: 60, right: 16, top: '79%', height: '15%' }],
      xAxis: [0, 1, 2].map((gi) => ({ type: 'category', data: c.date, gridIndex: gi, boundaryGap: true, ...ax, axisLabel: { ...ax.axisLabel, show: gi === 2 }, splitLine: { show: false } })),
      yAxis: [
        { scale: true, gridIndex: 0, ...ax, splitNumber: 5 },
        { scale: true, gridIndex: 1, ...ax, splitNumber: 2, axisLabel: { ...ax.axisLabel, formatter: (v) => (v / 1e4).toFixed(0) + '万' } },
        { scale: true, gridIndex: 2, ...ax, splitNumber: 2 },
      ],
      dataZoom: [{ type: 'inside', xAxisIndex: [0, 1, 2], start, end: 100 }, { type: 'slider', xAxisIndex: [0, 1, 2], start, end: 100, bottom: 4, height: 16, borderColor: p.border, textStyle: { color: p.text3 } }],
      series: [
        { name: 'K线', type: 'candlestick', data: ohlc, itemStyle: { color: up, color0: down, borderColor: up, borderColor0: down },
          markPoint: { data: markers, animation: false } },
        ...lines,
        { name: '成交量', type: 'bar', data: c.volume.map((v, i) => ({ value: v, itemStyle: { color: volColor[i], opacity: 0.75 } })), xAxisIndex: 1, yAxisIndex: 1, barMaxWidth: 8 },
        { name: 'VOL MA5', type: 'line', data: c.vol_ma5, xAxisIndex: 1, yAxisIndex: 1, showSymbol: false, lineStyle: { width: 1, color: p.s[3] }, itemStyle: { color: p.s[3] } },
        ...subSeries,
      ],
    }
  }, [data, overlay, sub, showMarkers])
  return <EChart option={option} height={height} theme={theme} />
}
