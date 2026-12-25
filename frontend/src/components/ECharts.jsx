// ECharts 只打包用到的图形，并且只有打开带图表的页面时才下载
import { useEffect, useRef } from 'react'
import * as echarts from 'echarts/core'
import { BarChart, CandlestickChart, GaugeChart, HeatmapChart, LineChart, PieChart, ScatterChart } from 'echarts/charts'
import { DataZoomComponent, GridComponent, LegendComponent, MarkAreaComponent, MarkLineComponent, MarkPointComponent, TooltipComponent, VisualMapComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import { palette } from './ui'

echarts.use([BarChart, CandlestickChart, GaugeChart, HeatmapChart, LineChart, PieChart, ScatterChart, DataZoomComponent, GridComponent,
  LegendComponent, MarkAreaComponent, MarkLineComponent, MarkPointComponent, TooltipComponent, VisualMapComponent, CanvasRenderer])

/** 图表容器：自动适配尺寸与主题。option 可以是函数（接收主题色）。label 给看不见图的人念。 */
export default function ECharts({ option, height = 320, onClick, theme, label }) {
  const ref = useRef(null)
  const chart = useRef(null)
  useEffect(() => {
    chart.current = echarts.init(ref.current, null, { renderer: 'canvas' })
    const ro = new ResizeObserver(() => chart.current && chart.current.resize())
    ro.observe(ref.current)
    return () => { ro.disconnect(); chart.current.dispose(); chart.current = null }
  }, [])
  useEffect(() => {
    if (!chart.current || !option) return
    const o = typeof option === 'function' ? option(palette()) : option
    const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    chart.current.setOption({ ...o, ...(still ? { animation: false } : {}), textStyle: { fontFamily: getComputedStyle(document.body).fontFamily, ...o.textStyle } }, true)
  }, [option, theme])
  useEffect(() => {
    if (!chart.current || !onClick) return
    chart.current.on('click', onClick)
    return () => chart.current && chart.current.off('click', onClick)
  }, [onClick])
  return <div ref={ref} role="img" aria-label={label || '图表'} style={{ width: '100%', height }} />
}
