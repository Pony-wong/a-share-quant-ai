import { Component, Suspense, lazy, useEffect, useRef, useState } from 'react'
import { Bell, BookOpen, ChartCandlestick, Coins, Database, Ellipsis, FlaskConical, GraduationCap, House, LayoutDashboard, ListFilter, Percent, Search, Settings, Star, Wallet } from 'lucide-react'
import { api, go, saveSettings, settings, to } from './api'
import { Loading, Seg, Sheet, StockSearch, Toasts, toast } from './components/ui'
import Home from './pages/simple/Home'

export { go } from './api'

// 其余页面打开时才下载
const S = {
  stock: lazy(() => import('./pages/simple/StockPage')), screener: lazy(() => import('./pages/simple/Finder')), portfolio: lazy(() => import('./pages/simple/Mine')),
  paper: lazy(() => import('./pages/simple/Practice')), learn: lazy(() => import('./pages/simple/Words')), about: lazy(() => import('./pages/simple/Sources')),
}
const P = {
  market: lazy(() => import('./pages/Dashboard')), stock: lazy(() => import('./pages/Stock')), screener: lazy(() => import('./pages/Screener')), backtest: lazy(() => import('./pages/Backtest')),
  predict: lazy(() => import('./pages/Predict')), portfolio: lazy(() => import('./pages/Portfolio')), paper: lazy(() => import('./pages/Paper')), alerts: lazy(() => import('./pages/Alerts')),
  learn: lazy(() => import('./pages/Learn')), about: lazy(() => import('./pages/About')),
}
const SIMPLE_NAV = [['market', House, '首页'], ['screener', Search, '找股票'], ['portfolio', Star, '我的'], ['paper', Coins, '练手'], ['learn', BookOpen, '学一点']]
const PRO_NAV = [
  ['market', LayoutDashboard, '市场总览'], ['stock', ChartCandlestick, '个股行情'], ['screener', ListFilter, '多因子选股'],
  [null, null, '策略与模型'], ['backtest', FlaskConical, '策略回测'], ['predict', Percent, 'AI 概率预测'],
  [null, null, '账户'], ['portfolio', Wallet, '自选和持仓'], ['paper', Coins, '模拟交易'], ['alerts', Bell, '监控与通知'],
  [null, null, '学习'], ['learn', GraduationCap, '量化教学'], ['about', Database, '数据与声明'],
]
const PRO_TABS = ['market', 'stock', 'screener', 'backtest']

const store = { get: (k, d) => { try { return localStorage.getItem(k) ?? d } catch { return d } }, set: (k, v) => { try { localStorage.setItem(k, v) } catch { /* 无痕窗口 */ } } }

function parseHash() {
  const [page, ...rest] = window.location.hash.replace(/^#\/?/, '').split('/')
  let arg = rest.join('/')
  try { arg = decodeURIComponent(arg) } catch { /* 地址里有写错的 % */ }
  return { page: page || 'market', arg }
}

/** 点“返回”时回到原来滚动到的位置；打开新页面则从顶部开始。 */
function useRoute() {
  const [route, setRoute] = useState(parseHash)
  useEffect(() => {
    const pos = new Map()
    let n = Date.now(), key = history.state?.k || n
    history.scrollRestoration = 'manual'
    if (!history.state?.k) history.replaceState({ k: key }, '')
    const onHash = () => {
      pos.set(key, window.scrollY) // 此时旧页面还在，记下它滚到了哪里
      const k = history.state?.k
      const y = k ? pos.get(k) || 0 : 0
      key = k || ++n
      if (!k) history.replaceState({ k: key }, '')
      setRoute(parseHash())
      let left = 20, steady = 0 // 新页面还没画完时高度不够，会滚不到位：连着三次都在位置上才算好
      const settle = () => {
        if (Math.abs(window.scrollY - y) > 2) { window.scrollTo(0, y); steady = 0 } else steady++
        if (y && steady < 3 && left-- > 0) setTimeout(settle, 50)
      }
      setTimeout(settle, 0)
    }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])
  return route
}

/** look: auto / light / dark；auto 跟随系统，系统一变立刻跟着变。 */
function useTheme() {
  const [look, setLook] = useState(() => store.get('asq-look', 'auto'))
  const [sys, setSys] = useState(() => window.matchMedia('(prefers-color-scheme: dark)').matches)
  useEffect(() => {
    const m = window.matchMedia('(prefers-color-scheme: dark)'), f = () => setSys(m.matches)
    m.addEventListener('change', f)
    return () => m.removeEventListener('change', f)
  }, [])
  const theme = look === 'auto' ? (sys ? 'dark' : 'light') : look
  // 渲染时就改，子组件里的图表才能读到新颜色
  if (document.documentElement.dataset.theme !== theme) document.documentElement.dataset.theme = theme
  useEffect(() => { store.set('asq-look', look); document.querySelector('meta[name=theme-color]').content = theme === 'dark' ? '#101012' : '#f4f4f1' }, [look, theme])
  return { look, setLook, theme }
}

class Boundary extends Component {
  state = { error: null }
  static getDerivedStateFromError(error) { return { error } }
  render() {
    if (!this.state.error) return this.props.children
    return <div className="card"><h3>这一页出错了</h3><p className="muted">{String(this.state.error.message || this.state.error)}</p><button className="btn primary mt" onClick={() => window.location.reload()}>刷新页面</button></div>
  }
}

const BOARDS = ['主板', '创业板', '科创板', '北交所']
function SettingsSheet({ onClose, look, setLook, mode, setMode }) {
  const s = settings.use()
  const [budget, setBudget] = useState(null)
  const value = budget ?? (s?.budget ?? '')
  const save = (patch, msg) => saveSettings(patch).then(() => toast(msg)).catch((e) => toast(e.message, 'err'))
  const flip = (b) => { const next = s.boards.includes(b) ? s.boards.filter((x) => x !== b) : [...s.boards, b]; next.length ? save({ boards: next }, '已保存') : toast('至少要留一个板块', 'err') }
  return (
    <Sheet title="设置" onClose={onClose}>
      <div className="stack" style={{ gap: 26 }}>
        <form onSubmit={(e) => { e.preventDefault(); save({ budget: value === '' ? null : Number(value) }, '预算已保存') }}>
          <label htmlFor="budget"><b>打算拿多少钱买股票</b></label>
          <p className="muted">填了以后，找股票时会先排除一手都买不起的。只存在这台电脑里。</p>
          <div className="row nowrap mt-s"><input id="budget" className="input" style={{ flex: 1 }} type="number" min="1" inputMode="numeric" placeholder="例如 3000" value={value} onChange={(e) => setBudget(e.target.value)} /><span>元</span><button className="btn primary" disabled={!s}>保存</button></div>
        </form>
        <div>
          <b>你的账户能买哪些板块</b>
          <p className="muted">刚开户只能买主板。其他板块要满足交易经验和资产要求，以券商为准。</p>
          <div className="row mt-s">{BOARDS.map((b) => <button key={b} type="button" className={'btn' + (s?.boards.includes(b) ? ' on' : '')} aria-pressed={!!s?.boards.includes(b)} disabled={!s} onClick={() => flip(b)}>{b}</button>)}</div>
        </div>
        <div><b>外观</b><div className="mt-s"><Seg label="外观" value={look} options={[['auto', '跟随系统'], ['light', '浅色'], ['dark', '深色']]} onChange={setLook} /></div></div>
        <div><b>模式</b><p className="muted">简单模式只有常用功能和大白话。专业模式多了完整图表、回测和 AI 预测。</p>
          <div className="mt-s"><Seg label="模式" value={mode} options={[['simple', '简单'], ['pro', '专业']]} onChange={(m) => { setMode(m); onClose() }} /></div></div>
        <a href={to('about')} onClick={onClose}>数据从哪来、备份和运行情况</a>
      </div>
    </Sheet>
  )
}

const Mark = () => <svg width="30" height="30" viewBox="0 0 32 32" aria-hidden><rect width="32" height="32" rx="9" fill="var(--ink)" /><g fill="var(--on-ink)"><rect x="7" y="13" width="4" height="12" rx="2" /><rect x="14" y="7" width="4" height="18" rx="2" /></g><rect x="21" y="10" width="4" height="9" rx="2" fill="#f0564a" /></svg>

export default function App() {
  const route = useRoute()
  const { look, setLook, theme } = useTheme()
  const [mode, setModeRaw] = useState(() => (store.get('asq-mode') === 'pro' ? 'pro' : 'simple'))
  const setMode = (m) => { store.set('asq-mode', m); setModeRaw(m) }
  const [panel, setPanel] = useState(null)
  const [status, setStatus] = useState(null)
  const main = useRef(null)
  const simple = mode === 'simple'
  const { page, arg } = route
  useEffect(() => {
    if (simple) return
    const load = () => api('/status').then(setStatus).catch(() => setStatus(null))
    load()
    const t = setInterval(load, 30000)
    return () => clearInterval(t)
  }, [simple])
  useEffect(() => { setPanel(null) }, [route])

  const code = /^\d{6}$/.test(arg) ? arg : null
  let body
  if (simple) {
    const Page = page === 'stock' && !code ? null : S[page]
    body = Page ? <Page key={page === 'stock' ? code : page} code={code} arg={arg} theme={theme} onPro={() => setMode('pro')} />
      : P[page] && page !== 'market' && page !== 'stock' ? <ProOnly page={page} onPro={() => setMode('pro')} /> : <Home theme={theme} />
  } else {
    const Page = P[page] || P.market
    body = <Page key={page === 'stock' ? 'stock' + arg : page} arg={arg} theme={theme} />
  }
  const cur = (k) => (page === k || (k === 'market' && !(simple ? { ...S, ...P } : P)[page]) ? 'page' : undefined)
  const down = status?.sources?.filter((s) => !s.available) || []
  return (
    <div className={'shell' + (simple ? '' : ' pro')}>
      <a className="skip" href="#main" onClick={(e) => { e.preventDefault(); main.current.focus() }}>跳到正文</a>
      <header className="topbar"><div className="in">
        <a className="brand" href={to('market')} aria-label="A-Share Quant AI，回到首页"><Mark /><span className="full">A-Share Quant AI</span></a>
        {simple && <nav className="topnav" aria-label="主要页面">{SIMPLE_NAV.map(([k, , t]) => <a key={k} href={to(k)} aria-current={cur(k)}>{t}</a>)}</nav>}
        {!simple && status && <span className="faint topnav" title={'数据源：' + status.sources.map((s) => s.source + (s.available ? '正常' : '暂停中')).join('，')}>{status.session}　最新完整日线 {status.last_bar_date}{down.length > 0 && <span className="warn">　{down.map((d) => d.source).join('、')}限流，稍后自动恢复</span>}</span>}
        <div className="spacer" />
        <StockSearch onPick={(s) => go('stock', s.symbol)} />
        <button className="btn icon quiet" aria-label="设置" title="设置" onClick={() => setPanel('settings')}><Settings size={21} /></button>
      </div></header>
      {simple ? <main id="main" ref={main} tabIndex={-1} className="page" style={{ outline: 'none' }}><Boundary key={page + arg}><Suspense fallback={<Loading />}>{body}</Suspense></Boundary></main> : (
        <div className="cols">
          <nav className="sidebar" aria-label="主要页面">{PRO_NAV.map(([k, I, t]) => k ? <a key={k} href={to(k)} aria-current={cur(k)}><I size={18} aria-hidden />{t}</a> : <div key={t} className="sep">{t}</div>)}
            <div className="sep">切换</div><a href={window.location.hash || '#/market'} onClick={(e) => { e.preventDefault(); setMode('simple') }}><House size={18} aria-hidden />回到简单模式</a></nav>
          <main id="main" ref={main} tabIndex={-1} className="page" style={{ outline: 'none' }}><Boundary key={page + arg}><Suspense fallback={<Loading />}>{body}</Suspense></Boundary></main>
        </div>
      )}
      <nav className="tabbar" aria-label="主要页面">
        {(simple ? SIMPLE_NAV : PRO_NAV.filter(([k]) => PRO_TABS.includes(k))).map(([k, I, t]) => <a key={k} href={to(k)} aria-current={cur(k)}><I size={22} aria-hidden />{t.replace('多因子', '')}</a>)}
        {!simple && <button aria-current={PRO_TABS.includes(page) ? undefined : 'page'} onClick={() => setPanel('more')}><Ellipsis size={22} aria-hidden />更多</button>}
      </nav>
      {panel === 'settings' && <SettingsSheet onClose={() => setPanel(null)} {...{ look, setLook, mode, setMode }} />}
      {panel === 'more' && <Sheet title="全部功能" onClose={() => setPanel(null)}><div className="menu">{PRO_NAV.filter(([k]) => k && !PRO_TABS.includes(k)).map(([k, I, t]) => <a key={k} href={to(k)} aria-current={cur(k)} onClick={() => setPanel(null)}><I size={20} aria-hidden />{t}</a>)}<a href="#/market" onClick={() => setMode('simple')}><House size={20} aria-hidden />回到简单模式</a></div></Sheet>}
      <Toasts />
    </div>
  )
}

const PRO_TEXT = { backtest: ['策略回测', '拿过去的行情检验一个买卖规则：如果当年照做，结果会怎样。'], predict: ['AI 概率预测', '用历史数据估计涨跌的可能性。经常不准，所以每次预测都会留下记录，事后对答案。'], alerts: ['监控与通知', '股价到了你设的条件，就给你发提醒。'] }
function ProOnly({ page, onPro }) {
  const [t, d] = PRO_TEXT[page] || ['这个页面', '']
  return <div className="card" style={{ maxWidth: 620, margin: '40px auto' }}><h1 style={{ fontSize: 26 }}>{t}</h1><p className="muted mt-s">{d}</p><p className="mt-s">它在专业模式里，术语比较多。随时可以从左侧或“更多”切回来。</p><div className="row mt"><button className="btn primary" onClick={onPro}>打开专业模式</button><a className="btn" href="#/market">回首页</a></div></div>
}
