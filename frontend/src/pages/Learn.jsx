import { useMemo, useState } from 'react'
import katex from 'katex'
import { useApi } from '../api'
import { ErrorBox, Loading } from '../components/ui'
import { go } from '../App'

function Tex({ tex }) {
  const html = useMemo(() => {
    try { return katex.renderToString(tex, { displayMode: true, throwOnError: false }) } catch { return tex }
  }, [tex])
  return <div className="formula" dangerouslySetInnerHTML={{ __html: html }} />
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

function Lesson({ id }) {
  const { data, error, loading } = useApi('/learn/' + id)
  if (loading) return <Loading />
  if (error) return <ErrorBox error={error} />
  const l = data
  return (
    <div className="lesson">
      <div className="faint">{l.category}</div>
      <h2 style={{ margin: '2px 0 10px' }}>{l.title}</h2>
      <h4>💡 直觉理解</h4><p>{l.intuition}</p>
      <h4>📐 数学公式</h4>{l.formulas.map((f, i) => <Tex key={i} tex={f} />)}
      {l.params.length > 0 && <><h4>⚙️ 参数</h4><ul>{l.params.map((p) => <li key={p.name}><span className="kbd">{p.name}</span> {p.desc}</li>)}</ul></>}
      {l.pitfalls.length > 0 && <><h4>⚠️ 常见误区</h4><ul>{l.pitfalls.map((p, i) => <li key={i}>{p}</li>)}</ul></>}
      {l.exercise && <div className="notice info">✍️ 练习：{l.exercise}</div>}
      <h4>🧑‍💻 平台源代码 <span className="faint">（运行时直接读取，和实际计算用的代码完全一致）</span></h4>
      {l.code.map((c) => (
        <div key={c.name} style={{ marginBottom: 12 }}>
          <div className="faint mono">{c.file}:{c.line} · {c.name}()</div>
          <pre className="code"><code dangerouslySetInnerHTML={{ __html: highlight(c.source) }} /></pre>
        </div>
      ))}
    </div>
  )
}

export default function Learn({ arg }) {
  const { data, error } = useApi('/learn')
  const [id, setId] = useState(arg || 'ma')
  if (error) return <ErrorBox error={error} />
  if (!data) return <Loading />
  const groups = {}
  data.data.forEach((l) => { (groups[l.category] = groups[l.category] || []).push(l) })
  return (
    <div className="grid" style={{ gridTemplateColumns: '220px minmax(0,1fr)' }}>
      <div className="card" style={{ alignSelf: 'start', position: 'sticky', top: 0 }}>
        <h3>🎓 量化教学中心</h3>
        {Object.entries(groups).map(([g, ls]) => (
          <div key={g} style={{ marginBottom: 8 }}>
            <div className="faint">{g}</div>
            {ls.map((l) => <div key={l.id} className={'nav-item' + (l.id === id ? ' active' : '')} style={{ padding: '5px 10px' }} onClick={() => { setId(l.id); go('learn', l.id) }}>{l.title}</div>)}
          </div>
        ))}
        <div className="faint" style={{ marginTop: 10 }}>推荐学习路径：技术指标 → 信号系统 → 回测方法 → 过拟合 → 机器学习 → 风险管理。</div>
      </div>
      <div className="card"><Lesson id={id} key={id} /></div>
    </div>
  )
}
