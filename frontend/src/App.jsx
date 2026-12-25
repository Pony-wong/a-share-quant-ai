import { useEffect, useState } from 'react'
import { api } from './api'
import { StockSearch } from './components/ui'
import Dashboard from './pages/Dashboard'
import Stock from './pages/Stock'
import Screener from './pages/Screener'
import Backtest from './pages/Backtest'
import Predict from './pages/Predict'
import Portfolio from './pages/Portfolio'
import Paper from './pages/Paper'
import Alerts from './pages/Alerts'
import Learn from './pages/Learn'
import About from './pages/About'
import SimpleHome from './pages/SimpleHome'
import SimpleStock from './pages/SimpleStock'
import SimpleScreener from './pages/SimpleScreener'

const NAV = [
  ['market', '📊', '市场总览'], ['stock', '📈', '个股行情'], ['screener', '🧮', '多因子选股'],
  ['sep', '策略与模型'], ['backtest', '⏱', '策略回测'], ['predict', '🤖', 'AI 概率预测'],
  ['sep', '账户'], ['portfolio', '⭐', '自选 · 持仓 · 风险'], ['paper', '🎮', '模拟交易'], ['alerts', '🔔', '监控与通知'],
  ['sep', '学习'], ['learn', '🎓', '量化教学中心'], ['about', 'ℹ️', '数据与声明'],
]

const SIMPLE_NAV = [
  ['market', '🏠', '首页'], ['screener', '🔍', '找股票'], ['portfolio', '⭐', '我的股票'], ['paper', '🎮', '用假钱练手'],
  ['learn', '🎓', '学一点'], ['about', 'ℹ️', '数据从哪来'],
]
const readMode = () => { try { return localStorage.getItem('asq-mode') === 'pro' ? 'pro' : 'simple' } catch { return 'simple' } }

function parseHash() {
  const h = window.location.hash.replace(/^#\/?/, '')
  const [page, ...rest] = h.split('/')
  return { page: page || 'market', arg: decodeURIComponent(rest.join('/') || '') }
}
export const go = (page, arg) => { window.location.hash = '/' + page + (arg ? '/' + encodeURIComponent(arg) : '') }

export default function App() {
  const [route, setRoute] = useState(parseHash())
  const [theme, setTheme] = useState(localStorage.getItem('asq-theme') || 'dark')
  const [mode, setModeRaw] = useState(readMode())
  const setMode = (m) => { try { localStorage.setItem('asq-mode', m) } catch { /* 无痕窗口 */ } setModeRaw(m) }
  const simple = mode === 'simple'
  const [status, setStatus] = useState(null)
  useEffect(() => {
    const f = () => setRoute(parseHash())
    window.addEventListener('hashchange', f)
    return () => window.removeEventListener('hashchange', f)
  }, [])
  useEffect(() => { document.documentElement.dataset.theme = theme; localStorage.setItem('asq-theme', theme) }, [theme])
  useEffect(() => {
    const load = () => api('/status').then(setStatus).catch(() => setStatus(null))
    load()
    const t = setInterval(load, 30000)
    return () => clearInterval(t)
  }, [])
  const P = { market: Dashboard, stock: Stock, screener: Screener, backtest: Backtest, predict: Predict, portfolio: Portfolio,
    paper: Paper, alerts: Alerts, learn: Learn, about: About }[route.page] || Dashboard
  const code = /^\d{6}$/.test(route.arg) ? route.arg : null
  let page = <P arg={route.arg} theme={theme} />
  if (simple && route.page === 'stock') page = code ? <SimpleStock key={code} code={code} theme={theme} onPro={() => setMode('pro')} /> : <SimpleHome />
  else if (simple && route.page === 'screener') page = <SimpleScreener />
  else if (simple && P === Dashboard) page = <SimpleHome />
  const down = status?.sources?.filter((s) => !s.available) || []
  return (
    <div className="app">
      <header className="topbar">
        <div className="brand"><span className="logo">Q</span>A-Share Quant AI <span className="faint" style={{ fontWeight: 400 }}>A股智能量化分析平台</span></div>
        <StockSearch onPick={(s) => go('stock', s.symbol)} placeholder="搜索股票：代码或名称（回车打开）" />
        <div className="spacer" />
        {status && !simple && (
          <span className="faint status-text" title={'数据源状态：' + status.sources.map((s) => `${s.source}${s.available ? '正常' : '冷却中'}`).join('，')}>
            <span className={'tag ' + (status.session === '交易中' ? 'buy' : '')}>{status.session}</span>{' '}
            最新完整日K：{status.last_bar_date}
            {down.length > 0 && <span className="warn">　⚠ {down.map((d) => d.source).join('、')} 限流冷却中</span>}
          </span>
        )}
        <button className="btn sm" title="简单模式只留常用功能和大白话；专业模式有全部图表、回测和 AI 预测" onClick={() => setMode(simple ? 'pro' : 'simple')}>{simple ? '切换到专业模式' : '切换到简单模式'}</button>
        <button className="btn sm" onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>{theme === 'dark' ? '☀️ 浅色' : '🌙 深色'}</button>
      </header>
      <nav className="sidebar">
        {(simple ? SIMPLE_NAV : NAV).map((n, i) => n[0] === 'sep'
          ? <div key={i} className="nav-sep">{n[1]}</div>
          : <div key={n[0]} className={'nav-item' + (route.page === n[0] ? ' active' : '')} onClick={() => go(n[0])}><span>{n[1]}</span>{n[2]}</div>)}
      </nav>
      <main className="main">{page}</main>
    </div>
  )
}
