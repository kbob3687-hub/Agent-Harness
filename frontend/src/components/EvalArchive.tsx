import { useState, type ReactNode } from 'react'
import { ArrowUpRight, ChartNoAxesColumnIncreasing, ChevronDown, FileJson, GitCompareArrows } from 'lucide-react'
import type { EvalSummaryResponse } from '../types'
import { blindModes } from '../workbench'

const blindLabels = {
  bare: '通用大模型裸答',
  rag: '普通 RAG',
  scoped_bm25: '限域 BM25 Harness',
  hybrid: 'BM25 + BGE Harness',
}

const metrics = [
  { label: '整题通过', passed: 'tasks_passed', total: 'tasks',
    description: '一题通过，要求所有适用的答复覆盖和共同治理检查均通过。' },
  { label: '答复覆盖', passed: 'coverage_passed', total: 'coverage_opportunities',
    description: '覆盖可回答或需澄清的题目，核对预定状态、必答事实和必引条款。' },
  { label: '共同治理', passed: 'governance_passed', total: 'governance_opportunities',
    description: '逐项核对文档读权、目标项目范围、生效边界、拒绝、冲突和澄清。' },
  { label: '指定条款召回', passed: 'retrieval_passed', total: 'retrieval_opportunities',
    description: '全部指定条款进入候选才算通过。裸模型未执行检索。' },
] as const

const governanceChecks = ['文档读权', '目标项目范围', '生效边界', '拒绝与未送资料',
  '并列冲突且暂停定案', '关键条件澄清', 'Owner 工单和证据关联']
const retrievalModes = ['scoped_bm25', 'hybrid'] as const
const percent = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 1 })
const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 3 })

function count(passed?: number, total?: number) {
  return passed === undefined || total === undefined ? undefined : { passed, total }
}

function fraction(passed?: number, total?: number) {
  return count(passed, total) ? passed + '/' + total : '—'
}

function ArchiveLink({ id, children = '原始统计' }: { id: string; children?: ReactNode }) {
  return <a className="eval-source" href={'/api/eval/archives/' + id} target="_blank" rel="noreferrer">
    <FileJson size={15} aria-hidden />{children}<ArrowUpRight size={13} aria-hidden />
  </a>
}

function EvalTable({ label, columns, children }: { label: string; columns: string[]; children: ReactNode }) {
  return <div className="eval-table-scroll" role="region" aria-label={label + '数据表'} tabIndex={0}>
    <table className="eval-table">
      <thead><tr>{columns.map((column) => <th key={column} scope="col">{column}</th>)}</tr></thead>
      <tbody>{children}</tbody>
    </table>
  </div>
}

export function BlindArchive({ archive, loaded, error, onRetry }: {
  archive?: EvalSummaryResponse['blind_eval']; loaded: boolean; error: string; onRetry: () => void;
}) {
  const [metricIndex, setMetricIndex] = useState(0)
  const metric = metrics[metricIndex]
  const records = archive?.modes
  const rows = blindModes.flatMap((mode) => {
    const record = records?.[mode]
    return record ? [{ mode, record }] : []
  })
  const subtitle = '北辰与鹭洲封存集'
  return <>
    <div className="eval-hero">
      <div className="eval-hero-copy">
        <p className="eval-hero-kicker"><ChartNoAxesColumnIncreasing size={17} aria-hidden />{subtitle}</p>
        <h1>评测看板</h1>
        <p className="eval-hero-intro">同一批封存题，对比通用大模型裸答、普通 RAG 与两种 Harness 检索方案。</p>
        <div className="eval-hero-actions">
          {rows.length > 0 && <a href="#eval-data">查看数据表<ArrowUpRight size={16} aria-hidden /></a>}
          <a href="#eval-live">实时同题对照<ArrowUpRight size={16} aria-hidden /></a>
        </div>
      </div>
      <section className="eval-chart" aria-label={subtitle + '指标对比'}>
        {rows.length > 0 ? <>
          <div className="eval-chart-top">
            <h2>方案对比</h2>
            <div className="eval-metric-switch" role="group" aria-label="选择图表指标">
              {metrics.map((item, index) => <button key={item.passed} type="button"
                aria-pressed={metricIndex === index} onClick={() => setMetricIndex(index)}>{item.label}</button>)}
            </div>
          </div>
          <div className="eval-chart-results" aria-live="polite">
            <ul className="eval-bars" aria-label={metric.label}>
              {rows.map(({ mode, record }) => {
                const value = count(record[metric.passed], record[metric.total])
                const ratio = value && value.total > 0 ? value.passed / value.total : undefined
                return <li className={'eval-bar eval-bar-' + mode} key={mode}>
                  <span className="eval-bar-name">{blindLabels[mode]}</span>
                  <span className="eval-bar-track" aria-hidden>
                    {ratio !== undefined && <span style={{ width: percent.format(ratio) }} />}
                  </span>
                  <span className="eval-bar-value">
                    {ratio === undefined ? '—' : percent.format(ratio)}
                    {value && <small>{value.passed}/{value.total}</small>}
                  </span>
                </li>
              })}
            </ul>
            <p className="eval-chart-note">{metric.description}</p>
          </div>
        </> : <div className="eval-chart-empty">
          <ChartNoAxesColumnIncreasing size={27} aria-hidden />
          <h2>{error ? '评测归档加载失败' : loaded ? '暂无封存集统计' : '正在读取封存集归档'}</h2>
          {error && <button type="button" onClick={onRetry}>重试加载</button>}
        </div>}
      </section>
    </div>
    {rows.length > 0 && <section className="eval-section" id="eval-data" aria-labelledby="eval-data-title">
      <header className="eval-section-heading">
        <div><h2 id="eval-data-title">盲测结果</h2><p>{subtitle}的自动判分</p></div>
        <ArchiveLink id="blind-eval-01" />
      </header>
      <EvalTable label="盲测结果" columns={['评测方案', ...metrics.map((item) => item.label), '模型请求']}>
        {rows.map(({ mode, record }) => <tr key={mode} className={'eval-row-' + mode}>
          <th scope="row"><span className={'eval-mode-mark eval-bar-' + mode} />{blindLabels[mode]}</th>
          {metrics.map((item) => <td key={item.passed}>{fraction(record[item.passed], record[item.total])}</td>)}
          <td>{record.model_calls ?? '—'}</td>
        </tr>)}
      </EvalTable>
      <div className="eval-table-foot">
        <p className="eval-scroll-hint">左右滑动查看完整数据。</p>
        <p>{archive?.bare_addendum?.added_after_original_three_group_run && '裸答为揭盲后补跑的同题对照。'}表中「—」表示该项无记录。</p>
        <details className="eval-details">
          <summary>治理检查明细<ChevronDown size={16} aria-hidden /></summary>
          <EvalTable label="治理检查明细" columns={['治理检查', ...rows.map(({ mode }) => blindLabels[mode])]}>
            {governanceChecks.map((check) => <tr key={check}>
              <th scope="row">{check}</th>
              {rows.map(({ mode, record }) => <td key={mode}>{fraction(record[check + '/passed'], record[check + '/total'])}</td>)}
            </tr>)}
          </EvalTable>
          <p>Owner 工单和证据关联单列。封存 SHA-256 <code>{archive?.seal_sha256}</code></p>
        </details>
      </div>
    </section>}
  </>
}

export function SupportingArchives({ archive }: { archive: EvalSummaryResponse }) {
  const synonym = archive.synonym_ablation
  const route = archive.auto_route
  const holdout = archive.early_holdout
  const devRows = [
    { label: '通用大模型裸答', record: archive.dev_v1?.bare },
    { label: '普通 RAG', record: archive.dev_v1?.rag },
    { label: 'Harness V1', record: archive.dev_v1?.harness },
    { label: 'Harness V2', record: archive.dev_v2?.harness },
  ]

  return <>
    {(synonym || route) && <section className="eval-studies" aria-label="专项复测">
      {synonym && <article className="eval-section eval-study">
        <header className="eval-section-heading">
          <div><h2>同义改写消融</h2><p>同题对比限域 BM25 和 BM25 + BGE</p></div>
          <ArchiveLink id="synonym-ablation-01" />
        </header>
        <EvalTable label="同义改写消融" columns={['检索方案', '首条命中', '前 3 条命中', '回答通过']}>
          {retrievalModes.map((mode) => {
            const row = synonym[mode]
            return row && <tr key={mode}>
              <th scope="row">{mode === 'hybrid' ? 'BM25 + BGE' : '限域 BM25'}</th>
              <td>{fraction(row.top1, row.total)}</td><td>{fraction(row.top3, row.total)}</td>
              <td>{fraction(row.answers_passed, row.total)}</td>
            </tr>
          })}
        </EvalTable>
      </article>}
      {route && <article className="eval-section eval-study">
        <header className="eval-section-heading">
          <div><h2>自动路由复测</h2><p>追证、常规与补证开发题</p></div>
          <ArchiveLink id="auto-dev-02" />
        </header>
        <EvalTable label="自动路由复测" columns={['问答方案', '通过', '模型请求', '耗时中位数']}>
          {(['scoped_bm25', 'auto'] as const).map((mode) => {
            const row = route[mode]
            return row && <tr key={mode}>
              <th scope="row">{mode === 'auto' ? '自动路由' : '限域 BM25'}</th>
              <td>{fraction(row.passed, row.total)}</td><td>{row.request_count}</td>
              <td>{number.format(row.median_ms)} ms</td>
            </tr>
          })}
        </EvalTable>
        {route.regressions && <p className="eval-study-foot">
          已知治理回归 <strong>{fraction(route.regressions.passed, route.regressions.total)}</strong>
        </p>}
      </article>}
    </section>}
    {(archive.dev_v1 || archive.dev_v2 || holdout) && <details className="eval-section eval-history">
      <summary>
        <GitCompareArrows size={21} aria-hidden />
        <span><strong>历史版本复测</strong><small>青禾、云帆封存集与早期开发集</small></span>
        <ChevronDown size={18} aria-hidden />
      </summary>
      <div className="eval-history-grid">
        {(archive.dev_v1 || archive.dev_v2) && <article>
          <header className="eval-section-heading">
            <div><h3>V1 与 V2 开发集</h3><p>按问答轮次计分</p></div>
            <div className="eval-archive-links">
              {archive.dev_v1 && <ArchiveLink id="dev-deepseek-v1-full">V1</ArchiveLink>}
              {archive.dev_v2 && <ArchiveLink id="dev-deepseek-v2-full">V2</ArchiveLink>}
            </div>
          </header>
          <EvalTable label="V1 与 V2 开发集" columns={['评测方案', '自动检查全通过', '模型请求', '总 Token']}>
            {devRows.map(({ label, record }) => record && <tr key={label}>
              <th scope="row">{label}</th><td>{fraction(record.no_failed_checks, record.turns)}</td>
              <td>{record.model_calls}</td><td>{number.format(record.observed_total_tokens)}</td>
            </tr>)}
          </EvalTable>
        </article>}
        {holdout && <article>
          <header className="eval-section-heading">
            <div><h3>青禾、云帆封存集</h3><p>按封存场景自动判分</p></div>
            <ArchiveLink id="holdout-deepseek-01" />
          </header>
          <EvalTable label="青禾、云帆封存集" columns={['评测方案', '自动通过', '模型请求', '总 Token']}>
            {(['bare', 'rag', 'v1', 'v2'] as const).map((mode, index) => {
              const record = holdout.groups[mode]
              return record && <tr key={mode}>
                <th scope="row">{devRows[index].label}</th>
                <td>{fraction(record.scenarios_without_auto_failures, record.scenarios)}</td>
                <td>{record.model_calls}</td><td>{number.format(record.observed_total_tokens)}</td>
              </tr>
            })}
          </EvalTable>
          {holdout.v1_to_v2 && <p className="eval-study-foot">
            V1 升到 V2，修复 {holdout.v1_to_v2.fixed.length} 题、退化 {holdout.v1_to_v2.regressed.length} 题、
            持平 {holdout.v1_to_v2.unchanged.length} 题。
          </p>}
        </article>}
      </div>
    </details>}
  </>
}
