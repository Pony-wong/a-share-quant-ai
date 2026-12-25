import { ChevronDown, CircleCheck, CircleDashed, CircleX, LoaderCircle, X } from 'lucide-react'
import { fmt, useApi, when } from '../../api'
import { Disclaimer, ErrorBox, Skeleton, useTitle } from '../../components/ui'
import './simple.css'

// [是什么, 来自哪里, 多久更新, 要留意什么]
const DATA = [
  ['现在的股价', '腾讯财经的公开网页行情', '打开页面时现取，一般比交易所慢几秒', '不是交易所授权的行情。真要买卖时，价格以券商软件为准。'],
  ['全市场涨跌、找股票', '腾讯财经；取不到时自动换东方财富、新浪财经', '交易时间里约 3 分钟更新一次，收盘后就不变了', '五千多只要分几批取，每只的时间会差几秒。'],
  ['过去的走势', '新浪财经；取不到时换东方财富、腾讯财经', '每天收盘后，大约 15:30 以后', '除权除息已经折算好了，所以图上很早以前的价格会和当年真实成交价不同。'],
  ['大家在搜什么', '东方财富人气榜；取不到时换百度股市通热搜，再不行就按成交活跃程度排', '约 15 分钟一次', '热搜只说明关注的人多，不说明好坏。'],
  ['涨停和跌停名单', '东方财富', '交易时间里约 2 分钟一次', '盘中随时会变，收盘后才算数。'],
  ['公司赚不赚钱', '东方财富和新浪财经整理的财报', '公司发了新财报以后，每季度一次', '财报说的是几个月前的事，公司事后也可能更正。'],
  ['公司公告', '巨潮资讯网，证监会指定的公告平台', '公司发出来就能查到', '这里只列标题，点开是原文。'],
  ['哪天开市', '新浪财经的交易日历，加上交易所公布的休市安排', '每天检查一次', '临时休市以交易所通知为准。'],
]
const CANNOT = [
  '不知道哪只股票会涨。它只能告诉你过去发生过什么。',
  '看不到你的证券账户，也不会替你下单。',
  '突发消息、公司没公开的事，它都不知道。',
  '免费数据偶尔会缺、会错。重要的数字，去公司公告或交易所网站再核对一遍。',
  '电脑关机或睡眠时什么都不会更新，要等开机以后再补。',
]
const cnDay = (iso) => (iso ? `${+iso.slice(5, 7)} 月 ${+iso.slice(8, 10)} 日` : '—')

function Job({ j }) {
  const [I, color, word] = j.finished_at === null && j.started_at ? [LoaderCircle, 'var(--text-3)', '正在运行'] : j.ok === null || j.ok === undefined ? [CircleDashed, 'var(--text-3)', '还没运行过']
    : j.ok ? [CircleCheck, 'var(--text-2)', '正常'] : [CircleX, 'var(--warn)', '没成功']
  return (
    <li className="sr-job"><I size={19} color={color} aria-hidden />
      <div><b>{j.label}</b><div className="faint">{j.ok === false ? '没成功：' : ''}{j.message || word}</div></div>
      <span className="faint num">{j.started_at ? when(j.started_at) : ''}</span></li>
  )
}

/** 平时只说一句“都做成了”；没做成的直接列出来，其余的点开才看。 */
function Jobs({ jobs }) {
  const bad = jobs.filter((j) => j.ok === false), ran = jobs.filter((j) => j.started_at)
  const rest = jobs.filter((j) => j.ok !== false)
  return (
    <div className="sp-panel">
      {bad.length > 0 && <ul className="sp-list">{bad.map((j) => <Job key={j.name} j={j} />)}</ul>}
      <details className="sr-more"><summary><span>{ran.length === 0 ? `一共 ${jobs.length} 件，平台刚开起来，还没轮到` : bad.length ? `另外 ${rest.length} 件没问题` : `${ran.length} 件最近一次都做成了`}</span><ChevronDown size={18} aria-hidden /></summary>
        <ul className="sp-list">{rest.map((j) => <Job key={j.name} j={j} />)}</ul></details>
    </div>
  )
}

function Calendar({ c }) {
  if (!c) return null
  const y = (a) => a.map((x) => `${x} 年`).join('、')
  return <p>开市日历排到了 {c.until?.slice(0, 4)} 年底。{c.official_years?.length > 0 && `${y(c.official_years)}按交易所公布的休市安排。`}{c.approx_years?.length > 0 && `${y(c.approx_years)}还没公布，先按周一到周五估，公布后要更新。`}</p>
}

function Record({ p }) {
  const s = p?.stats
  if (!s) return null
  const n = s.evaluated || 0, right = Math.round((s.hit_rate || 0) * n)
  return (
    <>
      <p style={{ fontSize: 22, fontWeight: 600, lineHeight: 1.4 }}>{n ? `有结果的 ${n} 次里，对了 ${right} 次` : '还没有一次等到结果'}</p>
      <p className="muted mt-s">{n === 0 ? '每次预测都要等好几个交易日，才知道对不对。' : n < 30 ? '次数太少，说明不了什么，跟抛硬币分不出来。攒到 30 次以上再看才有点意义。'
        : `同一段时间里，本来就有 ${fmt(s.actual_up_rate * 100, 0)}% 的时候是涨的。对的比例是 ${fmt(s.hit_rate * 100, 0)}%，没有明显高过它就等于没用。`}</p>
      <p className="muted mt-s">一共记了 {s.logged} 次。只有赶在开盘前留下的才算成绩，共 {s.eligible} 次。{p.chain?.intact ? '每次都当场存档，检查过，没有被改动。' : <b className="warn">存档检查没通过，这份成绩先别信。</b>}</p>
    </>
  )
}

export default function Sources() {
  useTitle('数据从哪来')
  const sys = useApi('/system', [], { live: true })
  const st = useApi('/status', [], { live: true })
  const ml = useApi('/ml/predictions?limit=1', [], { live: true })
  const d = sys.data?.data, s = st.data
  const down = (d?.sources || s?.sources || []).filter((x) => !x.available)
  const b = d?.backup
  return (
    <>
      <header className="sp-head"><h1>数据从哪来</h1><p>都是网上公开、免费的数据，抓下来存在你这台电脑里。取不到就直说，不编数字。</p></header>
      {s && <p style={{ fontSize: 19 }}><b>现在{s.session}，走势更新到 {cnDay(s.last_bar_date)}。</b>{down.length === 0 ? '所有来源都正常。' : <>有 {down.length} 个来源暂时不让访问：{down.map((x) => `${x.source}（约 ${Math.max(1, Math.round(x.cooldown_left_s / 60))} 分钟后再试）`).join('、')}，期间会用别的来源或上一次的数据。</>}</p>}
      {!s && <ErrorBox error={st.error} onRetry={st.reload} />}

      <div className="sec"><h2>每种数据的来历</h2></div>
      <div className="sp-panel"><ul className="sp-list">{DATA.map(([what, from, often, care]) => (
        <li key={what} className="sr-row"><b>{what}</b><div><p>{from}</p><p className="muted">{often}。{care}</p></div></li>))}</ul></div>

      <div className="sec"><h2>AI 预测到底准不准</h2></div>
      <div className="card">{ml.data ? <Record p={ml.data.data} /> : ml.error ? <ErrorBox error={ml.error} onRetry={ml.reload} /> : <Skeleton rows={2} height={30} />}</div>

      <div className="sec"><h2>它自己在后台做的事</h2><span className="sub">不用你管，出了问题这里能看到</span></div>
      <ErrorBox error={sys.error} onRetry={sys.reload} />
      {!d && sys.loading && <Skeleton rows={4} height={52} />}
      {d?.jobs?.length > 0 && <Jobs jobs={d.jobs} />}

      {d && <><div className="sec"><h2>你的记录</h2></div>
        <div className="card stack" style={{ gap: 10 }}>
          <p>关注的股票、记下的买卖、练手的成绩，都只存在这台电脑里，没有上传到任何地方。</p>
          {b && <p>{b.last ? `每天自动备份一次。最近一次是 ${when(b.last)}，留着 ${b.count} 份${b.dir_label ? `，放在平台文件夹的 ${b.dir_label} 里` : ''}。` : '还没有备份过，开着平台等到收盘后就会自动做第一次。'}</p>}
          <Calendar c={d.calendar} />
          {d.errors?.length > 0 && <p className="notice">有些状态没读到：{d.errors.join('；')}</p>}
        </div></>}

      <div className="sec"><h2>它做不到的事</h2></div>
      <ul className="sr-no">{CANNOT.map((t) => <li key={t}><X size={20} strokeWidth={2.4} aria-hidden /><span>{t}</span></li>)}</ul>
      <Disclaimer />
    </>
  )
}
