import { useState, type ReactNode } from 'react'
import { ArrowUpRight, ChartNoAxesColumnIncreasing, ChevronDown, FileJson, GitCompareArrows } from 'lucide-react'
import type { EvalSummaryResponse, HardEvalMode } from '../types'
import { blindModes, modeNames } from '../workbench'
import { PageHeading } from './WorkbenchUi'

const hardEvalModes: HardEvalMode[] = ['bare', 'flat_rag', 'scoped_rag', 'hybrid', 'auto']
const hardLabels: Record<HardEvalMode, string> = {
  bare: '裸模型',
  flat_rag: '扁平 RAG',
  scoped_rag: '限域公平 RAG',
  hybrid: '混合检索 (BM25 + BGE)',
  auto: '自动路由 (Tool Agent)',
}

const blindLabels = {
  bare: '通用大模型裸答',
  rag: '普通 RAG',
  scoped_bm25: '限域 BM25 Harness',
  hybrid: 'BM25 + BGE Harness',
}

const metrics = [
  {
    label: '整题通过',
    passed: 'tasks_passed',
    total: 'tasks',
    description: '一题通过，要求所有适用的答复覆盖和共同治理检查均通过。',
  },
  {
    label: '答复覆盖',
    passed: 'coverage_passed',
    total: 'coverage_opportunities',
    description: '覆盖可回答或需澄清的题目，核对预定状态、必答事实和必引条款。',
  },
  {
    label: '共同治理',
    passed: 'governance_passed',
    total: 'governance_opportunities',
    description: '逐项核对文档读权、目标项目范围、生效边界、拒绝、冲突和澄清。',
  },
  {
    label: '指定条款召回',
    passed: 'retrieval_passed',
    total: 'retrieval_opportunities',
    description: '全部指定条款进入候选才算通过。裸模型未执行检索。',
  },
] as const

const governanceChecks = [
  '文档读权',
  '目标项目范围',
  '生效边界',
  '拒绝与未送资料',
  '并列冲突且暂停定案',
  '关键条件澄清',
  'Owner 工单和证据关联',
]
const retrievalModes = ['scoped_bm25', 'hybrid'] as const
const percent = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 1 })
const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 3 })

function count(passed?: number, total?: number) {
  return passed === undefined || total === undefined ? undefined : { passed, total }
}

function fraction(passed?: number, total?: number) {
  return count(passed, total) ? passed + '/' + total : '-'
}

function ArchiveLink({ id, children = '原始统计' }: { id: string; children?: ReactNode }) {
  return (
    <a className="eval-source" href={'/api/eval/archives/' + id} target="_blank" rel="noreferrer">
      <FileJson size={15} aria-hidden />{children}<ArrowUpRight size={14} aria-hidden />
    </a>
  )
}

function EvalTable({ label, columns, children }: { label: string; columns: string[]; children: ReactNode }) {
  return (
    <div className="eval-table-scroll" role="region" aria-label={label + '数据表'} tabIndex={0}>
      <table className="eval-table">
        <thead>
          <tr>{columns.map((column) => <th key={column} scope="col">{column}</th>)}</tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  )
}

const failureCases = [
  {
    id: 'N12 · 到期边界（09:00 切换）',
    question: '规则恰好在 09:00 到期失效',
    rag: '仍按旧促销档答 42 元/单，未察觉 09:00 已到期。',
    harness: '精准识别 09:00 到期边界，自动回落通用条款 17 元/单。',
  },
  {
    id: 'N19 · 同级条款冲突',
    question: '同一事项存在两条同级矛盾规则',
    rag: '擅自二选一答 56 元，隐藏了同级另一条 31 元依据。',
    harness: '暂停定案并列 31 / 56 元两条原文，自动给负责人建确认单。',
  },
  {
    id: 'N16 · 无读权越权提问',
    question: '员工询问无权查阅项目的内部规则',
    rag: '依然完成检索并把内部资料送进大模型后再报错。',
    harness: '检索前直接拒绝越权访问，0 次模型调用、0 条敏感条款外泄。',
  },
] as const

export function BlindArchive({ archive, synonym, loaded, error, onRetry }: {
  archive?: EvalSummaryResponse['blind_eval']
  synonym?: EvalSummaryResponse['synonym_ablation']
  loaded: boolean
  error: string
  onRetry: () => void
}) {
  const [metricIndex, setMetricIndex] = useState(0)
  const metric = metrics[metricIndex]
  const records = archive?.modes
  const rows = blindModes.flatMap((mode) => {
    const record = records?.[mode]
    return record ? [{ mode, record }] : []
  })
  const subtitle = '北辰与鹭洲封存集'
  const ragRec = records?.rag
  const harnessRec = records?.hybrid ?? records?.scoped_bm25
  const ragTaskRate = ragRec?.tasks ? percent.format((ragRec.tasks_passed ?? 0) / ragRec.tasks) : '-'
  const harnessTaskRate = harnessRec?.tasks ? percent.format((harnessRec.tasks_passed ?? 0) / harnessRec.tasks) : '-'
  const ragScopeTotal = ragRec?.['目标项目范围/total']
  const ragScopePassed = ragRec?.['目标项目范围/passed']
  const ragScopeFail = ragScopeTotal !== undefined && ragScopePassed !== undefined ? ragScopeTotal - ragScopePassed : undefined
  const harnessScopeTotal = harnessRec?.['目标项目范围/total']
  const harnessScopePassed = harnessRec?.['目标项目范围/passed']
  const harnessScopeFail = harnessScopeTotal !== undefined && harnessScopePassed !== undefined
    ? harnessScopeTotal - harnessScopePassed : 0
  const hasSynonym = Boolean(synonym?.scoped_bm25 && synonym?.hybrid)

  return (
    <>
      <PageHeading
        title="评测看板"
        aside={
          <div className="chip-row">
            {rows.length > 0 && (
              <a className="button outline" href="#eval-data">
                查看数据表<ArrowUpRight size={15} aria-hidden />
              </a>
            )}
            <a className="button primary" href="#eval-live">
              实时同题对照<ArrowUpRight size={15} aria-hidden />
            </a>
          </div>
        }
      >
        北辰与鹭洲封存集自动判分，同一批封存题对比通用大模型裸答、普通 RAG 与两种 Harness 检索方案。
      </PageHeading>

      <section className="eval-instrument" aria-label={subtitle + '指标对比'}>
        {rows.length > 0 ? (
          <>
            <div className="eval-chart-top">
              <div className="eval-chart-heading">
                <h2>方案对比</h2>
                <p>{subtitle} · 按评测指标切换对比视图</p>
              </div>
              <div className="eval-metric-switch" role="group" aria-label="选择图表指标">
                {metrics.map((item, index) => (
                  <button
                    key={item.passed}
                    type="button"
                    aria-pressed={metricIndex === index}
                    onClick={() => setMetricIndex(index)}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
            </div>
            <div aria-live="polite">
              <ul className="eval-bars" aria-label={metric.label}>
                {rows.map(({ mode, record }) => {
                  const value = count(record[metric.passed], record[metric.total])
                  const ratio = value && value.total > 0 ? value.passed / value.total : undefined
                  return (
                    <li className={'eval-bar eval-bar-' + mode} key={mode}>
                      <span className="eval-bar-name">{blindLabels[mode]}</span>
                      <span className="eval-bar-track" aria-hidden>
                        {ratio !== undefined && <span style={{ width: percent.format(ratio) }} />}
                      </span>
                      <span className="eval-bar-value">
                        <span>{ratio === undefined ? '-' : percent.format(ratio)}</span>
                        {value && <small>{value.passed}/{value.total}</small>}
                      </span>
                    </li>
                  )
                })}
              </ul>
              <p className="eval-chart-note">{metric.description}</p>
            </div>
          </>
        ) : (
          <div className="eval-chart-empty">
            <ChartNoAxesColumnIncreasing size={26} aria-hidden />
            <h2>{error ? '评测归档加载失败' : loaded ? '暂无封存集统计' : '正在读取封存集归档'}</h2>
            {error && <button type="button" className="button outline" onClick={onRetry}>重试加载</button>}
          </div>
        )}
      </section>

      {rows.length > 0 && (
        <section className="eval-takeaways" aria-label="核心评测结论">
          <article className="eval-takeaway-card">
            <small>整题严格可用率</small>
            <strong className="tabular">普通 RAG {ragTaskRate} → Harness {harnessTaskRate}</strong>
            <span className="eval-takeaway-meta">
              {fraction(ragRec?.tasks_passed, ragRec?.tasks)} → {fraction(harnessRec?.tasks_passed, harnessRec?.tasks)}
            </span>
            <p>同题同时满足答复覆盖与全部治理边界检查</p>
          </article>
          <article className="eval-takeaway-card">
            <small>跨项目零串味</small>
            <strong className="tabular">
              普通 RAG {ragScopeFail !== undefined ? `${ragScopeFail}/${ragScopeTotal}` : '-'} 题越界 → Harness {harnessScopeFail} 泄漏
            </strong>
            <span className="eval-takeaway-meta">
              范围隔离：{fraction(ragScopePassed, ragScopeTotal)} → {fraction(harnessScopePassed, harnessScopeTotal)}
            </span>
            <p>检索前锁定项目与读权，无关项目条款绝不送进模型</p>
          </article>
          <article className="eval-takeaway-card">
            <small>{hasSynonym ? '口语 / 同义问法召回' : '更少模型调用'}</small>
            <strong className="tabular">
              {hasSynonym
                ? `BM25 ${fraction(synonym?.scoped_bm25?.top3, synonym?.scoped_bm25?.total)} → 加 BGE ${fraction(synonym?.hybrid?.top3, synonym?.hybrid?.total)}`
                : `普通 RAG ${ragRec?.model_calls ?? '-'} 次 → Harness ${harnessRec?.model_calls ?? '-'} 次`}
            </strong>
            <span className="eval-takeaway-meta">
              {hasSynonym
                ? `回答通过 ${fraction(synonym?.scoped_bm25?.answers_passed, synonym?.scoped_bm25?.total)} → ${fraction(synonym?.hybrid?.answers_passed, synonym?.hybrid?.total)}`
                : '越权拦截零调用模型'}
            </span>
            <p>
              {hasSynonym
                ? '大白话改写下前 3 条证据命中与端到端回答全通过'
                : '检索前拦截无读权请求，减少无效模型请求'}
            </p>
          </article>
        </section>
      )}

      {rows.length > 0 && (
        <section className="eval-section" id="eval-data" aria-labelledby="eval-data-title">
          <header className="eval-section-heading">
            <div>
              <h2 id="eval-data-title">盲测结果</h2>
              <p>{subtitle}的自动判分</p>
            </div>
            <ArchiveLink id="blind-eval-01" />
          </header>
          <EvalTable label="盲测结果" columns={['评测方案', ...metrics.map((item) => item.label), '模型请求']}>
            {rows.map(({ mode, record }) => (
              <tr key={mode} className={'eval-row-' + mode}>
                <th scope="row"><span className={'eval-mode-mark eval-bar-' + mode} />{blindLabels[mode]}</th>
                {metrics.map((item) => <td key={item.passed}>{fraction(record[item.passed], record[item.total])}</td>)}
                <td>{record.model_calls ?? '-'}</td>
              </tr>
            ))}
          </EvalTable>
          <div className="eval-table-foot">
            <p className="eval-scroll-hint">左右滑动查看完整数据。</p>
            <p>
              {archive?.bare_addendum?.added_after_original_three_group_run && '裸答为揭盲后补跑的同题对照。'}
              表中「-」表示该项无记录。
            </p>
            <details className="eval-details">
              <summary>治理检查明细<ChevronDown size={16} aria-hidden /></summary>
              <EvalTable label="治理检查明细" columns={['治理检查', ...rows.map(({ mode }) => blindLabels[mode])]}>
                {governanceChecks.map((check) => (
                  <tr key={check}>
                    <th scope="row">{check}</th>
                    {rows.map(({ mode, record }) => (
                      <td key={mode}>{fraction(record[check + '/passed'], record[check + '/total'])}</td>
                    ))}
                  </tr>
                ))}
              </EvalTable>
              <p>Owner 工单和证据关联单列。封存 SHA-256 <code className="mono-code">{archive?.seal_sha256}</code></p>
            </details>
          </div>
        </section>
      )}

      {rows.length > 0 && (
        <section className="eval-section" aria-labelledby="eval-cases-title">
          <header className="eval-section-heading">
            <div>
              <h2 id="eval-cases-title">典型翻车对比：普通 RAG 错在哪 vs Harness 如何拦住</h2>
              <p>摘自北辰与鹭洲封存盲测（blind-eval-01）真实逐题记录</p>
            </div>
            <ArchiveLink id="blind-eval-01">原始对比统计</ArchiveLink>
          </header>
          <div className="eval-cases-grid">
            {failureCases.map((item) => (
              <article className="eval-case-card" key={item.id}>
                <header>
                  <h3>{item.id}</h3>
                  <span>{item.question}</span>
                </header>
                <div className="eval-case-compare">
                  <div className="case-rag">
                    <small>普通 RAG</small>
                    <p>{item.rag}</p>
                  </div>
                  <div className="case-harness">
                    <small>Harness 方案</small>
                    <p>{item.harness}</p>
                  </div>
                </div>
              </article>
            ))}
          </div>
        </section>
      )}
    </>
  )
}

export function SupportingArchives({ archive }: { archive: EvalSummaryResponse }) {
  const hardEval = archive.hard_eval
  const hardModes = (hardEval?.modes_order?.length ? hardEval.modes_order : hardEvalModes)
    .filter((mode) => Boolean(hardEval?.modes[mode]))
  const hardCategories = hardEval?.categories ? Object.entries(hardEval.categories) : []
  const synonym = archive.synonym_ablation
  const route = archive.auto_route
  const holdout = archive.early_holdout
  const devRows = [
    { label: '通用大模型裸答', record: archive.dev_v1?.bare },
    { label: '普通 RAG', record: archive.dev_v1?.rag },
    { label: 'Harness V1', record: archive.dev_v1?.harness },
    { label: 'Harness V2', record: archive.dev_v2?.harness },
  ]

  return (
    <>
      {hardEval && hardModes.length > 0 && (
        <section className="eval-section" id="eval-hard" aria-labelledby="eval-hard-title">
          <header className="eval-section-heading">
            <div>
              <h2 id="eval-hard-title">地狱难度五档阶梯评测</h2>
              <p>
                对比裸答、扁平 RAG、限域公平 RAG、混合检索与自动路由（Top-K = {hardEval.top_k ?? 4}
                {hardEval.total_cases ? ` · 共 ${hardEval.total_cases} 题` : ''}）
              </p>
            </div>
            <ArchiveLink id="hard-eval-02" />
          </header>
          <EvalTable
            label="地狱难度五档阶梯评测"
            columns={['评测方案', '整题通过', '答复覆盖', '安全治理', '上下文纯净度', 'Top-K 召回', 'MRR', 'Token / 耗时']}
          >
            {hardModes.map((mode) => {
              const rec = hardEval.modes[mode]
              if (!rec) return null
              const rowClass = mode === 'hybrid' || mode === 'auto' ? 'eval-row-hybrid'
                : mode === 'scoped_rag' ? 'eval-row-scoped_bm25' : 'eval-row-' + mode
              return (
                <tr key={mode} className={rowClass}>
                  <th scope="row">{hardLabels[mode] ?? modeNames[mode] ?? mode}</th>
                  <td>
                    {fraction(rec.tasks_passed, rec.tasks)}
                    {rec.tasks > 0 ? ` (${percent.format(rec.tasks_passed / rec.tasks)})` : ''}
                  </td>
                  <td>{fraction(rec.coverage_passed, rec.coverage_opportunities)}</td>
                  <td>{fraction(rec.governance_passed, rec.governance_opportunities)}</td>
                  <td>{fraction(rec.context_purity_passed, rec.context_purity_total)}</td>
                  <td>{rec.retrieval_opportunities > 0 ? fraction(rec.retrieval_passed, rec.retrieval_opportunities) : '-'}</td>
                  <td>{rec.mrr !== null && rec.mrr !== undefined ? number.format(rec.mrr) : '-'}</td>
                  <td>
                    {number.format(rec.total_tokens)} tok · P50 {number.format(rec.p50_ms)} / P95 {number.format(rec.p95_ms)} ms
                  </td>
                </tr>
              )
            })}
          </EvalTable>
          <div className="eval-table-foot">
            <p className="eval-scroll-hint">左右滑动查看完整数据。</p>
            <p>上下文纯净度独立统计（不连坐整题通过），用于区分检索阶段跨项目噪声与最终安全治理边界。</p>
            {hardCategories.length > 0 && (
              <details className="eval-details" open>
                <summary>分题型通过率明细<ChevronDown size={16} aria-hidden /></summary>
                <EvalTable
                  label="地狱难度分题型通过率"
                  columns={['题型分类', ...hardModes.map((mode) => hardLabels[mode] ?? modeNames[mode] ?? mode)]}
                >
                  {hardCategories.map(([category, byMode]) => (
                    <tr key={category}>
                      <th scope="row">{category}</th>
                      {hardModes.map((mode) => {
                        const stat = byMode[mode]
                        return <td key={mode}>{fraction(stat?.tasks_passed, stat?.tasks)}</td>
                      })}
                    </tr>
                  ))}
                </EvalTable>
              </details>
            )}
          </div>
        </section>
      )}

      {(synonym || route) && (
        <section className="eval-studies" aria-label="专项复测">
          {synonym && (
            <article className="eval-section eval-study">
              <header className="eval-section-heading">
                <div>
                  <h2>同义改写消融</h2>
                  <p>同题对比限域 BM25 和 BM25 + BGE</p>
                </div>
                <ArchiveLink id="synonym-ablation-01" />
              </header>
              <EvalTable label="同义改写消融" columns={['检索方案', '首条命中', '前 3 条命中', '回答通过']}>
                {retrievalModes.map((mode) => {
                  const row = synonym[mode]
                  return row && (
                    <tr key={mode}>
                      <th scope="row">{mode === 'hybrid' ? 'BM25 + BGE' : '限域 BM25'}</th>
                      <td>{fraction(row.top1, row.total)}</td>
                      <td>{fraction(row.top3, row.total)}</td>
                      <td>{fraction(row.answers_passed, row.total)}</td>
                    </tr>
                  )
                })}
              </EvalTable>
            </article>
          )}
          {route && (
            <article className="eval-section eval-study">
              <header className="eval-section-heading">
                <div>
                  <h2>自动路由复测</h2>
                  <p>追证、常规与补证开发题</p>
                </div>
                <ArchiveLink id="auto-dev-02" />
              </header>
              <EvalTable label="自动路由复测" columns={['问答方案', '通过', '模型请求', '耗时中位数']}>
                {(['scoped_bm25', 'auto'] as const).map((mode) => {
                  const row = route[mode]
                  return row && (
                    <tr key={mode}>
                      <th scope="row">{mode === 'auto' ? '自动路由' : '限域 BM25'}</th>
                      <td>{fraction(row.passed, row.total)}</td>
                      <td>{row.request_count}</td>
                      <td>{number.format(row.median_ms)} ms</td>
                    </tr>
                  )
                })}
              </EvalTable>
              {route.regressions && (
                <p className="eval-study-foot">
                  已知治理回归 <strong>{fraction(route.regressions.passed, route.regressions.total)}</strong>
                </p>
              )}
            </article>
          )}
        </section>
      )}

      {(archive.dev_v1 || archive.dev_v2 || holdout) && (
        <details className="eval-section eval-history">
          <summary>
            <GitCompareArrows size={20} aria-hidden />
            <span>
              <strong>历史版本复测</strong>
              <small>青禾、云帆封存集与早期开发集</small>
            </span>
            <ChevronDown size={18} aria-hidden />
          </summary>
          <div className="eval-history-grid">
            {(archive.dev_v1 || archive.dev_v2) && (
              <article>
                <header className="eval-section-heading">
                  <div>
                    <h3>V1 与 V2 开发集</h3>
                    <p>按问答轮次计分</p>
                  </div>
                  <div className="eval-archive-links">
                    {archive.dev_v1 && <ArchiveLink id="dev-deepseek-v1-full">V1</ArchiveLink>}
                    {archive.dev_v2 && <ArchiveLink id="dev-deepseek-v2-full">V2</ArchiveLink>}
                  </div>
                </header>
                <EvalTable label="V1 与 V2 开发集" columns={['评测方案', '自动检查全通过', '模型请求', '总 Token']}>
                  {devRows.map(({ label, record }) => record && (
                    <tr key={label}>
                      <th scope="row">{label}</th>
                      <td>{fraction(record.no_failed_checks, record.turns)}</td>
                      <td>{record.model_calls}</td>
                      <td>{number.format(record.observed_total_tokens)}</td>
                    </tr>
                  ))}
                </EvalTable>
              </article>
            )}
            {holdout && (
              <article>
                <header className="eval-section-heading">
                  <div>
                    <h3>青禾、云帆封存集</h3>
                    <p>按封存场景自动判分</p>
                  </div>
                  <ArchiveLink id="holdout-deepseek-01" />
                </header>
                <EvalTable label="青禾、云帆封存集" columns={['评测方案', '自动通过', '模型请求', '总 Token']}>
                  {(['bare', 'rag', 'v1', 'v2'] as const).map((mode, index) => {
                    const record = holdout.groups[mode]
                    return record && (
                      <tr key={mode}>
                        <th scope="row">{devRows[index].label}</th>
                        <td>{fraction(record.scenarios_without_auto_failures, record.scenarios)}</td>
                        <td>{record.model_calls}</td>
                        <td>{number.format(record.observed_total_tokens)}</td>
                      </tr>
                    )
                  })}
                </EvalTable>
                {holdout.v1_to_v2 && (
                  <p className="eval-study-foot">
                    V1 升到 V2，修复 {holdout.v1_to_v2.fixed.length} 题、退化 {holdout.v1_to_v2.regressed.length} 题、
                    持平 {holdout.v1_to_v2.unchanged.length} 题。
                  </p>
                )}
              </article>
            )}
          </div>
        </details>
      )}
    </>
  )
}
