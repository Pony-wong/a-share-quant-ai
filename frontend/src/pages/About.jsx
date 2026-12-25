import { useApi } from '../api'
import { ErrorBox, Loading, useTitle } from '../components/ui'
import './tools.css'

// [数据, 从哪来（按先后顺序，前一个取不到才用下一个）, 多久更新, 说明]
const SOURCES = [
  ['实时报价', '腾讯财经', '几秒', '自选、持仓、模拟交易和监控都用它。公开网页行情，不是交易所授权的行情'],
  ['全市场快照', '腾讯财经 → 东方财富 → 新浪财经', '抓一次约 10 秒，慢的时候 1 分钟', '选股和市场情绪用。开盘时间缓存 3 分钟'],
  ['每日行情（日 K）', '新浪财经 → 东方财富 → 腾讯财经', '收盘后约 15:30', '回测和预测用后复权。会检查复权数据对不对，不对就退回原始价格并提醒'],
  ['大盘指数', '新浪财经 → 腾讯财经', '收盘后', '价格指数，不含分红'],
  ['回测里比较用的大盘', '中证指数公司（沪深300全收益）', '收盘后', '含分红。取不到时退回价格指数，并在结果里写明'],
  ['财务数据（选股）', '东方财富业绩报表和资产负债表', '按报告期', '只用于今天的选股，不进入历史回测'],
  ['财务数据（单只股票）', '新浪财经，披露日期来自巨潮资讯', '按报告期', '从实际公告的下一个交易日起才算可用'],
  ['公司公告', '巨潮资讯网（证监会指定的披露平台）', '发布后就有', ''],
  ['公司概况和行业分类', '巨潮资讯网', '不定期', ''],
  ['个股资金流', '东方财富', '盘后', '“主力”是按大单统计的，不是真的知道谁在买'],
  ['行业涨跌和轮动', '同花顺行业', '盘中 1–3 分钟', ''],
  ['涨停、跌停、连板、炸板', '东方财富', '盘中约 1 分钟', ''],
  ['热门股票', '东方财富人气榜 → 百度股市通热搜 → 按成交活跃程度排', '几分钟', '反映有多少人在看，不代表好坏'],
  ['交易日历', '新浪财经，2027 年按上交所公告补全', '每年', ''],
]
const LIMITS = [
  ['信号和预测经常不准', '它们来自过去的统计规律。我们检验过，五种模型都没有稳定地比瞎猜准。'],
  ['回测比真实交易乐观', '已经算上当天买的不能当天卖、涨跌停、停牌、手续费和滑点，但算不出大单对价格的影响，也算不出排队能不能买到。'],
  ['已经退市的股票不全', '免费数据里缺少它们，所以多股回测的结果会偏好看。'],
  ['免费数据会延迟、缺失或出错', '重要的数字请以交易所和上市公司的公告为准。'],
]
// [名字, 用来做什么, 许可证]，许可证以安装包里自带的声明为准
const LICENSES = [
  ['AKShare', '获取公开行情', 'MIT'], ['DuckDB', '本机数据库', 'MIT'], ['Polars', '数据计算', 'MIT'], ['NumPy', '数值计算', 'BSD-3-Clause'], ['pandas', '数据表', 'BSD-3-Clause'], ['SciPy', '统计计算', 'BSD-3-Clause'],
  ['FastAPI', '后端接口', 'MIT'], ['Pydantic', '检查输入', 'MIT'], ['Uvicorn', '网页服务', 'BSD-3-Clause'], ['Starlette', '网页服务', 'BSD-3-Clause'], ['httpx', '网络请求', 'BSD-3-Clause'], ['APScheduler', '定时检查', 'MIT'],
  ['scikit-learn', '机器学习', 'BSD-3-Clause'], ['LightGBM', '机器学习', 'MIT'], ['XGBoost', '机器学习', 'Apache-2.0'],
  ['React', '页面', 'MIT'], ['Apache ECharts', '图表', 'Apache-2.0'], ['ZRender', '图表绘制', 'BSD-3-Clause'], ['KaTeX', '公式排版', 'MIT'], ['Lucide', '图标', 'ISC'], ['Barlow', '数字和英文字体', 'OFL-1.1'], ['Vite', '打包工具', 'MIT'],
]

export default function About() {
  useTitle('数据与声明')
  const s = useApi('/status')
  const bad = s.data?.sources.filter((x) => !x.available) || []
  return (
    <div className="tl-page">
      <header className="tl-head"><div><h1>数据与声明</h1><p>数据从哪来，哪些地方不准，用了哪些开源软件。</p></div></header>

      <p className="tl-say" style={{ maxWidth: '30em' }}>全部是免费公开的真实数据，取不到就直说，不会编一个顶替</p>
      <p className="tl-lead mt-s">数据通过开源库 AKShare 或公开网页取得，不用付费，不用注册，也不用 VPN。每个页面下面都写着这份数据来自哪里、什么时候取的、是不是旧的。</p>

      <h2 className="tl-sub">数据来源 <span>箭头表示前一个取不到时，换下一个</span></h2>
      <div className="card"><div className="scroll"><table className="t tl-stack"><thead><tr><th>数据</th><th>来源</th><th>多久更新</th><th>说明</th></tr></thead>
        <tbody>{SOURCES.map(([k, a, b, c]) => <tr key={k}><td><b>{k}</b></td><td className="wrap">{a}</td><td className="wrap" data-label="更新" style={{ minWidth: 130 }}>{b}</td><td className="wrap muted" style={{ minWidth: 220 }}>{c}</td></tr>)}</tbody></table></div></div>

      <h2 className="tl-sub">现在能不能用 {s.data && <span>{bad.length ? `${bad.length} 个正在休息` : '都能用'}</span>}</h2>
      {s.loading && !s.data ? <Loading /> : s.error ? <ErrorBox error={s.error} onRetry={s.reload} /> : (
        <div className="card"><ul className="tl-srcs">{s.data.sources.map((x) => <li key={x.source}><b>{x.source}</b>{x.available ? <span className="muted">能用{x.fails > 0 && `，刚才失败过 ${x.fails} 次`}</span> : <span className="warn">休息中，约 {Math.max(1, Math.ceil(x.cooldown_left_s / 60))} 分钟后再试（连续失败 {x.fails} 次）</span>}</li>)}</ul>
          <p className="faint mt">免费数据源有时会限制访问。连续失败后平台会先停一会儿，用存在电脑里的旧数据，并标明是旧的。</p></div>)}

      <h2 className="tl-sub">哪些地方不准</h2>
      <dl className="tl-facts">{LIMITS.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>

      <h2 className="tl-sub">声明</h2>
      <ul className="tl-plain">
        <li>这是个人学习和研究用的工具。所有信号、评分、预测和回测<b>都不是投资建议，也不保证赚钱</b>。</li>
        <li>平台<b>不连接任何证券账户，也不会自动买卖</b>。“模拟交易”里的钱是假的。</li>
        <li>自选、持仓、模拟账户都只存在这台电脑里。只有你自己加了通知渠道，提醒内容才会发给那个服务。</li>
        <li>股市有风险，投资需谨慎。</li>
      </ul>

      <h2 className="tl-sub">开源许可 <span>本平台用 MIT 许可证公开</span></h2>
      <div className="card"><ul className="tl-lic">{LICENSES.map(([n, u, l]) => <li key={n}><b>{n}</b><span className="muted">{u}</span><span className="faint">{l}</span></li>)}</ul>
        <p className="faint mt">感谢这些项目的作者。每个项目的许可证全文都在它自己的安装包里。</p></div>
    </div>
  )
}
