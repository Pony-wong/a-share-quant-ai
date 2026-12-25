import { useMemo } from 'react'
import katex from 'katex'
import 'katex/dist/katex.min.css'
import { go, to, useApi } from '../api'
import { ErrorBox, Loading, useTitle } from '../components/ui'
import './tools.css'

function Tex({ tex }) {
  const html = useMemo(() => {
    try { return katex.renderToString(tex, { displayMode: true, throwOnError: false, strict: false }) } catch { return null }
  }, [tex])
  return html ? <div className="tl-tex" tabIndex={0} role="group" aria-label="公式" dangerouslySetInnerHTML={{ __html: html }} /> : <pre className="code">{tex}</pre>
}

// 极简 Python 语法高亮（关键字 / 字符串 / 注释）
function highlight(src) {
  const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  const re = /(#[^\n]*)|("""[\s\S]*?"""|'''[\s\S]*?'''|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')|\b(def|return|for|in|if|elif|else|import|from|as|with|while|and|or|not|None|True|False|lambda|class|try|except|raise|continue|break|yield|is)\b|\b(\d+\.?\d*(?:e-?\d+)?)\b/g
  let out = '', last = 0, m
  while ((m = re.exec(src))) {
    out += esc(src.slice(last, m.index))
    const [t] = m
    const color = m[1] ? 'var(--text-3)' : m[2] ? 'var(--s3)' : m[3] ? 'var(--s7)' : 'var(--s2)'
    out += `<span style="color:${color}">${esc(t)}</span>`
    last = m.index + t.length
  }
  return out + esc(src.slice(last))
}

function Lesson({ id, list }) {
  const { data: l, error, loading, reload } = useApi('/learn/' + id)
  useTitle(l?.title || '量化教学')
  const at = list.findIndex((x) => x.id === id)
  const prev = list[at - 1], next = at >= 0 && list[at + 1]
  if (loading) return <Loading />
  if (error) return <ErrorBox error={error} onRetry={reload} />
  return (
    <article className="tl-lesson">
      <h1>{l.title}</h1>
      <p className="intuition">{l.intuition}</p>
      {l.formulas.length > 0 && <><h2>公式</h2>{l.formulas.map((f, i) => <Tex key={i} tex={f} />)}</>}
      {l.params.length > 0 && <><h2>参数</h2><dl>{l.params.map((p) => [<dt key={p.name}><span className="kbd">{p.name}</span></dt>, <dd key={p.name + '-'}>{p.desc}</dd>])}</dl></>}
      {l.pitfalls.length > 0 && <><h2>容易弄错的地方</h2><ul>{l.pitfalls.map((p, i) => <li key={i}>{p}</li>)}</ul></>}
      {l.exercise && <><h2>自己试试</h2><p style={{ lineHeight: 1.8 }}>{l.exercise}</p></>}
      {l.code.length > 0 && <><h2>平台里是怎么算的</h2>
        <p className="muted" style={{ marginBottom: 8 }}>下面就是平台正在用的代码，打开页面时现读出来的。</p>
        {l.code.map((c) => <details key={c.name} className="tl-more"><summary><span className="mono" style={{ fontWeight: 600, fontSize: 14, color: 'var(--text)' }}>{c.name}()</span><span className="mono" style={{ overflowWrap: 'anywhere' }}>{c.file}:{c.line}</span></summary>
          <pre className="code" tabIndex={0}><code dangerouslySetInnerHTML={{ __html: highlight(c.source) }} /></pre></details>)}</>}
      <nav className="tl-turn" aria-label="上一课和下一课">{prev && <a href={to('learn', prev.id)}><small>上一课</small>{prev.title}</a>}{next && <a href={to('learn', next.id)}><small>下一课</small>{next.title}</a>}</nav>
    </article>
  )
}

export default function Learn({ arg }) {
  const { data, error, reload } = useApi('/learn')
  const id = arg || 'ma'
  if (error) return <ErrorBox error={error} onRetry={reload} />
  if (!data) return <Loading />
  const groups = {}
  data.data.forEach((l) => (groups[l.category] ||= []).push(l))
  return (
    <div className="tl-page tl-side">
      <nav className="tl-stick tl-toc" aria-label="课程">
        {Object.entries(groups).map(([g, ls]) => <div key={g}><h2>{g}</h2>{ls.map((l) => <a key={l.id} href={to('learn', l.id)} aria-current={l.id === id ? 'page' : undefined}>{l.title}</a>)}</div>)}
        <p className="faint" style={{ padding: '0 12px' }}>建议的顺序：技术指标、信号系统、回测方法、过拟合、机器学习、风险管理。</p>
      </nav>
      <div style={{ minWidth: 0 }}>
        <label className="f tl-pick" style={{ marginBottom: 18 }}>选一课<select className="input" value={id} onChange={(e) => go('learn', e.target.value)}>{Object.entries(groups).map(([g, ls]) => <optgroup key={g} label={g}>{ls.map((l) => <option key={l.id} value={l.id}>{l.title}</option>)}</optgroup>)}</select></label>
        <Lesson id={id} key={id} list={data.data} />
      </div>
    </div>
  )
}
