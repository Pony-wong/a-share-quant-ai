// 后端 API 封装 + 通用 Hook
import { useCallback, useEffect, useRef, useState } from 'react'

export async function api(path, opts = {}) {
  const init = { headers: { 'Content-Type': 'application/json' }, ...opts }
  if (opts.body && typeof opts.body !== 'string') init.body = JSON.stringify(opts.body)
  const r = await fetch('/api' + path, init)
  let j = null
  try { j = await r.json() } catch { /* 非 JSON */ }
  if (!r.ok) throw new Error((j && (j.detail?.toString?.() || j.detail)) || `HTTP ${r.status}`)
  return j
}
export const post = (p, body) => api(p, { method: 'POST', body })
export const del = (p) => api(p, { method: 'DELETE' })

export function useApi(path, deps = []) {
  const [state, set] = useState({ data: null, error: null, loading: !!path })
  const seq = useRef(0)
  const load = useCallback(() => {
    if (!path) return
    const id = ++seq.current
    set((s) => ({ ...s, loading: true, error: null }))
    api(path).then((d) => id === seq.current && set({ data: d, error: null, loading: false }))
      .catch((e) => id === seq.current && set({ data: null, error: e.message, loading: false }))
  }, [path])
  useEffect(load, [load, ...deps])
  return { ...state, reload: load }
}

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

// ---------- 格式化 ----------
export const fmt = (v, d = 2) => (v === null || v === undefined || Number.isNaN(v) ? '—' : Number(v).toFixed(d))
export const pct = (v, d = 2, sign = true) => (v === null || v === undefined ? '—' : `${sign && v > 0 ? '+' : ''}${(v * 100).toFixed(d)}%`)
export const pctRaw = (v, d = 2) => (v === null || v === undefined ? '—' : `${v > 0 ? '+' : ''}${Number(v).toFixed(d)}%`)
export const cls = (v) => (v > 0 ? 'up' : v < 0 ? 'down' : '')
export function money(v) {
  if (v === null || v === undefined || Number.isNaN(v)) return '—'
  const a = Math.abs(v)
  if (a >= 1e12) return (v / 1e12).toFixed(2) + '万亿'
  if (a >= 1e8) return (v / 1e8).toFixed(2) + '亿'
  if (a >= 1e4) return (v / 1e4).toFixed(2) + '万'
  return Number(v).toFixed(2)
}
export const num = (v) => (v === null || v === undefined ? '—' : Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 2 }))

export function css(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim()
}
