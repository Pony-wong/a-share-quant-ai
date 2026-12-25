import { useApi } from '../api'
import { Loading } from '../components/ui'

const SOURCES = [
  ['实时报价（自选/持仓/模拟交易/监控）', '腾讯财经 qt.gtimg.cn', '数秒', '免费公开网页行情，非交易所授权 Level-1'],
  ['全市场快照（选股/情绪）', '东方财富 → 腾讯财经 → 新浪财经（经 AKShare，自动回退）', '抓取耗时 5–60 秒', '交易时段缓存 3 分钟'],
  ['历史日 K（不复权 + 后复权）', '新浪财经 → 东方财富 → 腾讯财经（经 AKShare）', '收盘后约 15:30 更新', '前复权由后复权推导；复权因子做“分段常数”校验'],
  ['指数日线（基准）', '新浪财经 / 腾讯财经', '收盘后', '沪深300 为价格指数，不含分红'],
  ['财务摘要', '新浪财经（经 AKShare）', '按报告期', '报告期 ≠ 可用日期'],
  ['上市公司公告', '巨潮资讯网（证监会指定信息披露平台）', '发布即可得', ''],
  ['公司概况 / 行业分类', '巨潮资讯网', '—', ''],
  ['个股资金流', '东方财富（经 AKShare）', '盘后更新', '“主力”为大单统计口径'],
  ['行业板块 / 轮动', '同花顺行业（经 AKShare）', '盘中 1–3 分钟', ''],
  ['涨跌停池 / 连板 / 炸板', '东方财富（经 AKShare）', '盘中约 1 分钟', ''],
  ['人气榜', '东方财富人气榜 → 百度股市通热搜', '数分钟', ''],
  ['交易日历', '新浪财经', '—', ''],
]

export default function About() {
  const { data } = useApi('/status')
  return (
    <div>
      <div className="card">
        <h3>数据来源与延迟</h3>
        <table className="t"><thead><tr><th>数据</th><th>来源</th><th>延迟</th><th>备注</th></tr></thead>
          <tbody>{SOURCES.map((s) => <tr key={s[0]}>{s.map((c, i) => <td key={i} style={{ whiteSpace: 'normal' }}>{c}</td>)}</tr>)}</tbody></table>
        <p className="muted">所有数据均通过开源库 AKShare 或公开网页接口获取，免费、无需 VPN、无需注册。每个页面底部都标注了该数据的实际来源、抓取时间、是否来自缓存及延迟说明。
          当所有数据源都不可用时，平台会明确报错，<b>绝不使用模拟或虚构数据冒充真实行情</b>。免费数据源可能临时限流，平台内置了请求间隔、熔断冷却与 DuckDB 本地缓存。</p>
      </div>
      <div className="card mt">
        <h3>数据源实时状态</h3>
        {!data ? <Loading /> : <table className="t"><tbody>{data.sources.map((s) => <tr key={s.source}><td>{s.source}</td><td className={s.available ? 'up' : 'warn'}>{s.available ? '可用' : `冷却中（${s.cooldown_left_s} 秒）`}</td><td className="faint">连续失败 {s.fails} 次</td></tr>)}</tbody></table>}
      </div>
      <div className="card mt">
        <h3>免责声明</h3>
        <ul className="muted" style={{ lineHeight: 1.9 }}>
          <li>本平台为个人学习与研究工具，所有信号、评分、预测、回测结果均基于历史数据的统计规律，<b>不构成任何投资建议，不保证盈利</b>。</li>
          <li>平台<b>不连接任何真实证券账户，不会自动执行真实交易</b>；“模拟交易”仅修改本地数据库中的虚拟资金。</li>
          <li>回测结果不代表未来表现。即便已处理未来函数、T+1、涨跌停、停牌、费用与滑点，回测仍无法完全模拟真实成交（如冲击成本、排队成交）。</li>
          <li>免费数据源可能存在延迟、缺失或错误，请以交易所与上市公司官方披露为准。</li>
          <li>股市有风险，投资需谨慎。</li>
        </ul>
      </div>
    </div>
  )
}
