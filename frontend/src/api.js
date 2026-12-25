// 后端 API 封装 + 通用 Hook + 数字格式
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'

export async function api(path, opts = {}) {
  const init = { headers: { 'Content-Type': 'application/json' }, ...opts }
  if (opts.body && typeof opts.body !== 'string') init.body = JSON.stringify(opts.body)
  let r
  try { r = await fetch('/api' + path, init) } catch { throw new Error('连不上本机服务。请确认平台正在运行，然后刷新页面。') }
  let j = null
  try { j = await r.json() } catch { /* 非 JSON */ }
  if (!r.ok) {
    const d = j?.detail
    throw new Error((Array.isArray(d) ? d.map((x) => x.msg).join('；') : d) || `服务返回了错误（${r.status}）`)
  }
  return j
}
export const post = (p, body) => api(p, { method: 'POST', body })
export const put = (p, body) => api(p, { method: 'PUT', body })
export const del = (p) => api(p, { method: 'DELETE' })

const memory = new Map() // 看过的内容留在内存里：点“返回”时立刻显示，再在后台更新

/** 取数。live=true 时，后台还在更新就每 3 秒重取一次（最多 15 次），期间保留旧内容。 */
export function useApi(path, deps = [], { live = false } = {}) {
  const [state, set] = useState(() => ({ data: (live && memory.get(path)) || null, error: null, loading: !!path }))
  const seq = useRef(0)
  const timer = useRef(null)
  const load = useCallback((tries = 0) => {
    if (!path) return
    const id = ++seq.current
    clearTimeout(timer.current)
    if (!(tries > 0)) set((s) => ({ ...s, loading: true, error: null }))
    api(path).then((d) => {
      if (id !== seq.current) return
      if (live) memory.set(path, d)
      set({ data: d, error: null, loading: false })
      const n = tries > 0 ? tries : 0
      if (live && n < 15 && (d?.meta?.extra?.refreshing || d?.data?.refreshing)) timer.current = setTimeout(() => load(n + 1), 3000)
    }).catch((e) => id === seq.current && set((s) => ({ data: live ? s.data : null, error: e.message, loading: false })))
  }, [path, live])
  useEffect(() => { load(); return () => { seq.current++; clearTimeout(timer.current) } }, [load, ...deps])
  return { ...state, reload: () => load() }
}

/** 整个页面共用一份的数据（设置、词典）：第一次用到时取，改动后所有地方一起更新。 */
function shared(path) {
  let value = null, pending = null
  const subs = new Set()
  const store = {
    get: () => value,
    set: (v) => { value = v; subs.forEach((f) => f()) },
    load: () => value ? Promise.resolve(value) : (pending ||= api(path).then((r) => { store.set(r.data); return r.data }).finally(() => { pending = null })),
    sub: (f) => { subs.add(f); return () => subs.delete(f) },
    use: () => { const v = useSyncExternalStore(store.sub, store.get); useEffect(() => { store.load().catch(() => {}) }, []); return v },
  }
  return store
}
export const settings = shared('/settings')   // {budget, boards, onboarded}
export const glossary = shared('/glossary')   // {groups:[{terms:[…]}]}
export const saveSettings = (patch) => put('/settings', patch).then((r) => { settings.set(r.data); return r.data })

// 轮询后台任务
export async function waitJob(jobId, onProgress) {
  for (;;) {
    const j = await api('/jobs/' + jobId)
    onProgress && onProgress(j.progress)
    if (j.status === 'done') return j.result
    if (j.status === 'error') throw new Error(j.error)
    await new Promise((r) => setTimeout(r, 1200))
  }
}

// ---------- 页面跳转 ----------
export const to = (page, arg) => '#/' + page + (arg ? '/' + encodeURIComponent(arg) : '')
export const go = (page, arg) => { window.location.hash = to(page, arg).slice(1) }

// ---------- 格式化 ----------
const none = (v) => v === null || v === undefined || Number.isNaN(v)
export const fmt = (v, d = 2) => (none(v) ? '—' : Number(v).toFixed(d))
export const pct = (v, d = 2, sign = true) => (none(v) ? '—' : `${sign && v > 0 ? '+' : ''}${(v * 100).toFixed(d)}%`)
export const pctRaw = (v, d = 2) => (none(v) ? '—' : `${v > 0 ? '+' : ''}${Number(v).toFixed(d)}%`)
export const cls = (v) => (v > 0 ? 'up' : v < 0 ? 'down' : '')
export function money(v) {
  if (none(v)) return '—'
  const a = Math.abs(v)
  if (a >= 1e12) return (v / 1e12).toFixed(2) + '万亿'
  if (a >= 1e8) return (v / 1e8).toFixed(2) + '亿'
  if (a >= 1e4) return (v / 1e4).toFixed(2) + '万'
  return Number(v).toFixed(2)
}
export const num = (v) => (none(v) ? '—' : Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 2 }))
/** 整数元：1,234 元；带分的传 d=2。 */
export const yuan = (v, d = 0) => (none(v) ? '—' : Number(v).toLocaleString('zh-CN', { minimumFractionDigits: d, maximumFractionDigits: d }) + ' 元')
/** 盈亏：+12.30 元 / −4.00 元 */
export const gain = (v, d = 2) => (none(v) ? '—' : `${v > 0 ? '+' : v < 0 ? '−' : ''}${yuan(Math.abs(v), d)}`)
/** 交易所给的名字里常有空格和全角字母：“万  科Ａ” → “万科A” */
export const tidy = (name) => (name || '').normalize('NFKC').replace(/\s+/g, '')
export const when = (iso) => (iso ? iso.replace('T', ' ').slice(5, 16) : '')

export function css(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim()
}
