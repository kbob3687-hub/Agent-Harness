import { useEffect, useRef, useState } from 'react'
import {
  ArrowDownRight, ArrowLeft, ArrowUp, ArrowUpRight, BookOpen, ChevronDown, FileText,
  MoreHorizontal, Plus, ReceiptText, Ticket, Wallet,
} from 'lucide-react'
import { api } from '../api'
import type { AskResponse, DemoPreset, MetaResponse, ResolvedCitation, TraceEvent } from '../types'
import { HarnessWorkflow, type WorkflowSelection } from './HarnessWorkflow'
import { Dialog, DocumentExcerpt } from './WorkbenchUi'
import { errorMessage, modeNames, queryDateLabel, timestamp } from '../workbench'

interface Context { actor: string; workspace: string; asOf: string; release: string; mode: string }
interface Turn { question: string; context: Context; response: AskResponse }
interface Props extends Context {
  meta: MetaResponse | null
  draftAsk?: { id: number; question: string }
  showHome: boolean
  onGoHome: () => void
  onOpenConversation: () => void
  onSyncContext: (context: Omit<Context, 'release'>) => void
  onGoToGovernance: (workspace: string) => void
  onFeedback: () => void
}

const statuses: Record<string, [string, string]> = {
  conflict: ['规则有冲突，待负责人确认', 'warning'],
  clarify: ['需要补充信息', 'info'],
  deny: ['没有访问权限', 'danger'],
  need_evidence: ['需要补充依据', 'warning'],
  missing: ['需要补充依据', 'warning'],
  abstain: ['暂时查不到依据', 'neutral'],
  model_error: ['查询失败', 'danger'],
}

const steps: Record<string, string> = {
  scope: '检查项目与读权', authorize: '检查权限', intent: '识别事项', retrieve: '检索候选',
  model_input: '实际模型输入', model_output: '模型输出', model_validation: '校验模型输出',
  model_error: '模型调用出错', model_json_repair: '修复模型 JSON 格式',
  tool_step: '调用取证工具', tool_rejected: '拒绝工具请求', auto_route: '选择推理路径',
  rule_check: '检查条款', resolve_as_of: '确定业务时点', resume_intent: '沿用上一轮事项',
  evidence: '记录依据', advisory_evidence: '记录参考依据', conflict_ticket: '登记冲突工单',
  supplement_ticket: '登记补证工单', feishu_baseline_lookup: '检索飞书规则',
  feishu_history_lookup: '查询飞书历史',
  retrieval_skipped: '跳过检索', render: '生成回答', finish: '完成',
}

const frequent = [
  { title: '物料报销上限', icon: Wallet, question: '普通场次的现场物料采购按现行规则每场上限多少？' },
  { title: '夜间返程报销', icon: ArrowDownRight, question: '收场后两个人打一辆车，最高报多少？' },
  { title: '电子回执遗失', icon: ReceiptText, question: '交通报销的电子回执找不到了，可以用截图代替吗？' },
]

const showcaseOrder = ['cross_project_deny', 'conflict_ticket', 'receipt_clarify', 'kit_rule_switch'] as const
const showcaseTones: Record<string, string> = {
  cross_project_deny: 'danger',
  conflict_ticket: 'warning',
  receipt_clarify: 'info',
  kit_rule_switch: 'success',
}

const CASUAL_QUERY_RE = /^(?:你好|您好|hi|hello|hey|哈喽|嗨|早上好|早安|上午好|下午好|晚上好|晚安|在吗|有人吗|谢谢|感谢|拜拜|再见)[!！。.?？\s]*$|^(?:你是谁|你叫什么|能做什么|怎么用|如何使用|有什么功能|帮我介绍|帮助|今天周几|今天星期几|现在几点|天气)/i
const DOMAIN_QUERY_RE = /(?:规则|规定|制度|条款|政策|标准|上限|限额|报销|补贴|餐费|午餐|打车|返程|车费|物料|场地|押金|印刷|回执|发票|截图|寄件|快递|审批|权限|飞书|版本|生效|到期|冲突|工单|青禾|云帆|松果|北辰|鹭洲)/

function isCasualQuestion(text: string): boolean {
  const trimmed = text.trim()
  if (!trimmed) return false
  return CASUAL_QUERY_RE.test(trimmed) || (trimmed.length <= 16 && !DOMAIN_QUERY_RE.test(trimmed))
}

function readableTime(value: string | null) {
  return value ? timestamp(value).replace(/\.\d+(?=[+-]|Z|$)/, '') : ''
}

function CitationDetail({ citation }: { citation: ResolvedCitation }) {
  const raw = citation.raw_source
  const content = citation.document?.content ?? citation.body
  const heading = '## ' + citation.ref
  const headingStart = content.indexOf(heading)
  const headingEnd = content.indexOf('\n## ', headingStart + heading.length)
  const start = raw?.start_offset ?? (headingStart >= 0 ? Array.from(content.slice(0, headingStart)).length : undefined)
  const end = raw?.end_offset ?? (headingStart >= 0
    ? Array.from(headingEnd < 0 ? content : content.slice(0, headingEnd)).length : undefined)

  return (
    <div className="citation-detail form-stack">
      <header>
        <span className="source-space"><FileText size={15} />{citation.space_name}</span>
        <h3>{raw?.source ?? citation.title}</h3>
        <p className="citation-meta-line">{citation.source_label} · 权重 {citation.source_weight}/4</p>
        {citation.feishu_url && (
          <p>
            <a className="text-link" href={citation.feishu_url} target="_blank" rel="noreferrer">打开飞书原文</a>
            {citation.feishu_revision !== null && citation.feishu_revision !== undefined && (
              <> · 索引版本 {citation.feishu_revision}</>
            )}
          </p>
        )}
        <p>
          {citation.source_weight === 4 ? (
            <>
              {citation.starts && <>生效于 {readableTime(citation.starts)}</>}
              {citation.ends && <> · 截止 {readableTime(citation.ends)}</>}
            </>
          ) : (
            <>记录于 {citation.recorded_on} · 参考线索</>
          )}
        </p>
      </header>
      <DocumentExcerpt
        text={content}
        start={start}
        end={end}
        quote={raw?.quote ?? (start === undefined ? citation.body : undefined)}
      />
      {raw && raw.quote !== citation.body && (
        <div className="approved-copy">
          <strong>负责人核准的条款</strong>
          <p>{citation.body}</p>
        </div>
      )}
      <details className="settings-details">
        <summary>查看出处信息</summary>
        <dl className="source-metadata">
          <dt>条款编号</dt><dd>{citation.ref}</dd>
          {citation.replaces && <><dt>替代条款</dt><dd>{citation.replaces}</dd></>}
          {raw && (
            <>
              <dt>原文字数位置</dt><dd className="tabular">[{raw.start_offset}, {raw.end_offset})</dd>
              <dt>审核人</dt><dd>{raw.approved_by}</dd>
            </>
          )}
          <dt>SHA-256</dt><dd className="mono-code">{citation.digest}</dd>
        </dl>
      </details>
    </div>
  )
}

function TraceSummary({ response, mode, meta }: {
  response: AskResponse; mode: string; meta: MetaResponse | null;
}) {
  const scopeEvent = response.events.find((e) => e.step === 'scope')
  const retrieveEvents = response.events.filter((e) => e.step === 'retrieve')
  const routeEvent = response.events.find((e) => e.step === 'auto_route')
  const validationEvent = response.events.filter((e) => e.step === 'model_validation').at(-1)
  const finishEvent = response.events.at(-1)
  const projectKey = typeof scopeEvent?.project === 'string' ? scopeEvent.project : response.result.space
  const projectLabel = projectKey ? (meta?.spaces[projectKey]?.name ?? projectKey) : '未锁定'
  const scopeDecision = scopeEvent?.decision === 'ok' ? '已授权'
    : scopeEvent?.decision === 'deny' ? '已拦截' : scopeEvent?.decision === 'clarify' ? '待澄清' : '-'
  const candidateCount = retrieveEvents.reduce((total, event) => (
    total + (Array.isArray(event.candidates) ? event.candidates.length : 0)
  ), 0)
  const routeLabel = routeEvent?.path === 'fast' ? '快路径直答'
    : routeEvent?.path === 'tool_agent' ? '多步追证路径' : (modeNames[mode] ?? mode)
  const validationLabel = validationEvent?.decision === 'accepted' ? '通过'
    : validationEvent?.decision === 'rejected' ? '未通过' : (response.model_scope.calls ? '已执行' : '离线规则直出')
  const totalMs = typeof finishEvent?.elapsed_ms === 'number' ? `${finishEvent.elapsed_ms.toFixed(1)} ms` : '-'

  return (
    <dl className="trace-summary-grid tabular">
      <div><dt>范围与读权</dt><dd>{projectLabel} · {scopeDecision}</dd></div>
      <div><dt>检索与送模</dt><dd>召回 {candidateCount} 条 · 送模 {response.model_scope.sent} 条</dd></div>
      <div><dt>边界防泄漏</dt><dd>越权 {response.model_scope.unreadable} · 跨项目 {response.model_scope.outside_project ?? 0}</dd></div>
      <div><dt>推理与校验</dt><dd>{routeLabel} · {validationLabel} · {totalMs}</dd></div>
    </dl>
  )
}

function AnswerText({ result }: { result: AskResponse['result'] }) {
  if (result.status !== 'answer' || typeof result.amount !== 'number') {
    return <p className="answer-text">{result.answer}</p>
  }
  const match = new RegExp(
    '(?<![0-9.])' + String(result.amount).replace('.', '\\.') + '\\s*元(?:\\s*[/／]\\s*[^，。；、\\s]+)?',
  ).exec(result.answer)
  if (!match) return <p className="answer-text">{result.answer}</p>
  return (
    <p className="answer-text">
      {result.answer.slice(0, match.index)}
      <strong>{match[0]}</strong>
      {result.answer.slice(match.index + match[0].length)}
    </p>
  )
}

export function QaWorkbench({
  meta, actor, workspace, asOf, release, mode, draftAsk, showHome, onGoHome, onOpenConversation,
  onSyncContext, onGoToGovernance, onFeedback,
}: Props) {
  const [turns, setTurns] = useState<Turn[]>([])
  const [inspector, setInspector] = useState<{ id: string; ref?: string; kind: 'source' | 'trace'; selection?: WorkflowSelection }>()
  const [question, setQuestion] = useState('')
  const [previous, setPrevious] = useState<string | null>(null)
  const [pending, setPending] = useState<{ question: string; context: Context }>()
  const [pendingEvents, setPendingEvents] = useState<TraceEvent[]>([])
  const [error, setError] = useState('')
  const [feedbackId, setFeedbackId] = useState('')
  const [feedback, setFeedback] = useState('')
  const [reported, setReported] = useState<Record<string, 'open' | 'closed'>>({})
  const [sendingFeedback, setSendingFeedback] = useState(false)
  const [notice, setNotice] = useState('')
  const input = useRef<HTMLInputElement>(null)
  const latest = useRef<HTMLDivElement>(null)
  const handledDraft = useRef(0)
  const triggerDraftRef = useRef<(q: string) => void>(() => {})
  const inline = turns.filter((t) => t.context.actor === actor)
  const inspectedTurn = inline.find((t) => t.response.run_id === inspector?.id)
  const sources = inspectedTurn?.response.resolved_citations ?? []
  const selectedSource = sources.find((c) => c.ref === inspector?.ref) ?? sources[0]
  const last = inline.at(-1)
  const continuation = inline.find((t) => t.response.run_id === previous) ??
    (last?.context.workspace === workspace && last.response.result.status === 'clarify' ? last : undefined)
  const project = meta?.spaces[workspace]?.name ?? workspace
  const context = { actor, workspace, asOf, release, mode }
  const loading = Boolean(pending)
  const hasConversation = inline.length > 0 || pending?.context.actor === actor
  const inConversation = hasConversation && !showHome

  useEffect(() => {
    if (inline.length > 1) {
      latest.current?.scrollIntoView({ block: 'end' })
    }
  }, [pending, inline.length])
  useEffect(() => {
    triggerDraftRef.current = (q: string) => {
      setPrevious(null)
      void ask(q, context)
    }
  })
  useEffect(() => {
    if (!draftAsk || !meta || loading || handledDraft.current === draftAsk.id) return
    handledDraft.current = draftAsk.id
    triggerDraftRef.current(draftAsk.question)
  }, [draftAsk, meta, loading])

  async function ask(text: string, ctx = context, continueFrom: string | null = null) {
    const trimmed = text.trim()
    if (!meta || !trimmed || loading) return
    if (!ctx.asOf) { setError('请先选择要查询的日期。'); return }
    onOpenConversation()
    setPending({ question: trimmed, context: ctx })
    setPendingEvents([])
    setError('')
    setNotice('')
    try {
      const response = await api.askStream({
        actor: ctx.actor, workspace: ctx.workspace, as_of: ctx.asOf, release: ctx.release || null,
        mode: ctx.mode, question: trimmed, continue_from: continueFrom,
      }, (event) => setPendingEvents((events) => [...events, event]))
      setTurns((items) => [...items, { question: trimmed, context: ctx, response }])
      setQuestion('')
      setPrevious(null)
    } catch (err) { setError(errorMessage(err)); setQuestion(trimmed) }
    finally { setPending(undefined) }
  }

  function preset(item: DemoPreset) {
    const ctx = { ...context, actor: item.actor, workspace: item.workspace, asOf: item.as_of, mode: item.mode ?? mode }
    setPrevious(null)
    onSyncContext(ctx)
    void ask(item.question, ctx)
  }

  function returnHome() {
    setInspector(undefined)
    onGoHome()
  }

  function newConversation() {
    setTurns((items) => items.filter((t) => t.context.actor !== actor))
    setQuestion('')
    setPrevious(null)
    setFeedbackId('')
    setError('')
    setNotice('')
    returnHome()
    requestAnimationFrame(() => input.current?.focus())
  }

  async function sendFeedback(id: string, note = '') {
    if (sendingFeedback) return
    setSendingFeedback(true)
    setError('')
    try {
      const response = await api.feedback({ actor, run_id: id, kind: 'outdated', proposal: note.trim() })
      if (typeof response.result.ticket !== 'number') throw new Error(String(response.result.answer ?? '反馈未送达'))
      const closed = response.result.status === 'ticket_closed'
      setReported((items) => ({ ...items, [id]: closed ? 'closed' : 'open' }))
      setNotice(closed ? '项目负责人已处理这条反馈。' : note ? '已补充线索。' : '已标记答案过时，并通知项目负责人核对。')
      setFeedbackId('')
      setFeedback('')
      onFeedback()
    } catch (err) { setError(errorMessage(err)) }
    finally { setSendingFeedback(false) }
  }

  const composer = (
    <div className="ask-composer">
      {error && <p className="notice danger" role="alert">{error}</p>}
      {notice && <p className="notice success" role="status">{notice}</p>}
      {inConversation && previous && continuation && (
        <div className="follow-up-label">
          <span>接着问「{continuation.question}」</span>
          <button type="button" className="text-link" onClick={() => setPrevious(null)}>取消</button>
        </div>
      )}
      <form
        className="query-field"
        onSubmit={(e) => {
          e.preventDefault()
          void ask(question, context, inConversation ? continuation?.response.run_id ?? null : null)
        }}
      >
        <input
          ref={input}
          aria-label="输入你的问题"
          placeholder={inConversation ? '继续提问…' : '输入你想查的规则，例如：青禾普通场次物料采购上限是多少？'}
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          disabled={loading}
        />
        <button
          type="submit"
          className="send-button"
          aria-label="发送问题"
          disabled={!meta || loading || !question.trim()}
        >
          <ArrowUp size={20} />
        </button>
      </form>
    </div>
  )

  const demoMenu = (
    <details className="qa-menu">
      <summary title="演示场景" aria-label="演示场景">
        {inConversation ? <MoreHorizontal size={18} /> : <>演示场景<ChevronDown size={14} aria-hidden /></>}
      </summary>
      <div className="qa-menu-content">
        <strong>演示场景</strong>
        {meta?.presets.map((item) => (
          <button
            type="button"
            key={item.id}
            className="menu-item"
            disabled={loading || (!!item.mode && !meta.has_api_key)}
            onClick={(e) => {
              e.currentTarget.closest('details')?.removeAttribute('open')
              preset(item)
            }}
          >
            {item.title}
          </button>
        ))}
      </div>
    </details>
  )

  const showcasePresets = showcaseOrder.flatMap((id) => {
    const found = meta?.presets.find((item) => item.id === id)
    return found ? [found] : []
  })

  return (
    <section className={'qa-page shell-width ' + (inConversation ? 'reading-view' : 'landing-view')}>
      {!inConversation ? (
        <>
          <div className="qa-command-stage">
            <h1>多项目知识治理中枢</h1>
            <p className="qa-command-lead">
              日常在飞书群内零切换问答、沉淀与轻审批；工作台用于多版本核对、时效回放与评测回归（当前以活动执行规则演示）。
            </p>
            {composer}
            <div className="qa-context-line tabular">
              <span>
                当前范围：{project} · {queryDateLabel(asOf)} · {modeNames[mode] ?? mode} · {release ? '快照 ' + release : '最新生效'}
              </span>
              {hasConversation && (
                <button type="button" className="text-link" onClick={onOpenConversation}>返回当前对话</button>
              )}
            </div>
          </div>

          <section className="qa-section-block" aria-labelledby="qa-suggestions-title">
            <div className="qa-section-head">
              <h2 id="qa-suggestions-title">常用查询</h2>
              {demoMenu}
            </div>
            <div className="frequent-grid">
              {frequent.map(({ title, icon: Icon, question: example }) => (
                <button
                  key={title}
                  type="button"
                  className="frequent-item"
                  disabled={!meta || loading}
                  onClick={() => void ask((workspace === 'team' ? '' : project) + example)}
                >
                  <span className="frequent-item-label">
                    <Icon size={17} aria-hidden />
                    {title}
                  </span>
                  <ArrowUpRight size={16} aria-hidden />
                </button>
              ))}
            </div>
          </section>

          {showcasePresets.length > 0 && (
            <section className="qa-section-block" aria-labelledby="qa-showcase-title">
              <div className="qa-section-head">
                <h2 id="qa-showcase-title">核心护栏场景</h2>
                <p>点击任意场景将自动切换演示身份、项目与业务时点。</p>
              </div>
              <div className="showcase-grid">
                {showcasePresets.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className="showcase-card"
                    disabled={!meta || loading || (Boolean(item.mode) && !meta.has_api_key)}
                    onClick={() => preset(item)}
                  >
                    <div className="showcase-card-top">
                      <span className={'showcase-tag ' + (showcaseTones[item.id] ?? 'neutral')}>{item.tag}</span>
                      <ArrowUpRight size={15} aria-hidden />
                    </div>
                    <strong>{item.title}</strong>
                    <p>{item.question}</p>
                  </button>
                ))}
              </div>
            </section>
          )}
        </>
      ) : (
        <>
          <div className="reading-heading">
            <h1>项目问答</h1>
            <div className="reading-tools">
              <button type="button" className="button outline" onClick={returnHome}>
                <ArrowLeft size={16} aria-hidden />返回首页
              </button>
              {demoMenu}
              <button type="button" className="button outline" onClick={newConversation} disabled={loading}>
                <Plus size={16} />新对话
              </button>
            </div>
          </div>

          <div className="reading-stream">
            {inline.map((t) => {
              const { result, run_id, resolved_citations } = t.response
              const state = statuses[result.status]
              const turnProject = meta?.spaces[t.context.workspace]?.name ?? t.context.workspace
              const showFriendlyGuide =
                (result.status === 'need_evidence' || result.status === 'missing' || result.status === 'abstain') &&
                resolved_citations.length === 0 &&
                !result.ticket &&
                isCasualQuestion(t.question)
              return (
                <article className="user-turn" key={run_id}>
                  <header className="turn-query">
                    <small className="tabular">
                      {turnProject} · {queryDateLabel(t.context.asOf)}
                    </small>
                    <p>{t.question}</p>
                  </header>

                  <HarnessWorkflow
                    events={t.response.events}
                    mode={t.context.mode}
                    onInspect={(selection) => setInspector({ id: run_id, kind: 'trace', selection })}
                  />

                  <div className="answer">
                    {showFriendlyGuide ? (
                      <>
                        <p className="answer-text">
                          你好！我是项目知识库助手，专门帮你查「{turnProject}」的现行规则、报销标准与条款依据。你可以这样问我：
                        </p>
                        <div className="chip-row">
                          {frequent.map(({ title, question: example }) => {
                            const fullQuestion = (t.context.workspace === 'team' ? '' : turnProject) + example
                            return (
                              <button
                                key={title}
                                type="button"
                                className="pill-button"
                                disabled={loading}
                                onClick={() => void ask(fullQuestion, t.context)}
                              >
                                {fullQuestion}
                              </button>
                            )
                          })}
                        </div>
                      </>
                    ) : (
                      <>
                        {state && <div className={'status-label ' + state[1]}>{state[0]}</div>}
                        <AnswerText result={result} />
                      </>
                    )}

                    {result.status === 'clarify' && result.family === 'receipt' && result.answer.includes('费用类型') && (
                      <div className="chip-row">
                        {['餐费', '交通费'].map((kind) => (
                          <button
                            type="button"
                            key={kind}
                            className="pill-button"
                            disabled={loading}
                            onClick={() => void ask('是' + kind + '报销，电子回执可以用截图代替吗？', context, run_id)}
                          >
                            {kind}
                          </button>
                        ))}
                      </div>
                    )}

                    {result.status === 'conflict' && (
                      <div className="conflict-quotes">
                        {resolved_citations.map((c) => (
                          <button
                            type="button"
                            className="quote-preview"
                            key={c.ref}
                            onClick={() => setInspector({ id: run_id, ref: c.ref, kind: 'source' })}
                          >
                            <strong>{c.title}</strong>
                            <span>{c.body}</span>
                          </button>
                        ))}
                      </div>
                    )}

                    {!!resolved_citations.length && (
                      <div className="answer-sources">
                        <button
                          type="button"
                          className="source-button"
                          onClick={() => setInspector({ id: run_id, kind: 'source' })}
                        >
                          <BookOpen size={15} />
                          <span>查看规则依据</span>
                          {resolved_citations.length > 1 && <small className="tabular">{resolved_citations.length} 条</small>}
                          <ArrowUpRight size={14} />
                        </button>
                      </div>
                    )}

                    {result.ticket && (
                      <div className="ticket-callout">
                        <Ticket size={16} />
                        <span>已交给 {result.owner || '项目负责人'} 处理</span>
                        <button type="button" className="text-link" onClick={() => onGoToGovernance(t.context.workspace)}>
                          查看工单
                        </button>
                      </div>
                    )}

                    <div className="answer-actions">
                      <button
                        type="button"
                        className="text-link"
                        onClick={() => { setPrevious(run_id); input.current?.focus() }}
                        disabled={loading}
                      >
                        接着问
                      </button>
                      {result.status === 'answer' && result.family && Boolean(result.citations?.length) && (
                        reported[run_id] === 'closed' ? (
                          <span className="muted">反馈已处理</span>
                        ) : reported[run_id] === 'open' ? (
                          <button
                            type="button"
                            className="text-link"
                            aria-expanded={feedbackId === run_id}
                            onClick={() => { setFeedbackId(feedbackId === run_id ? '' : run_id); setFeedback('') }}
                          >
                            补充线索
                          </button>
                        ) : (
                          <button
                            type="button"
                            className="text-link"
                            disabled={sendingFeedback}
                            onClick={() => void sendFeedback(run_id)}
                          >
                            答案过时
                          </button>
                        )
                      )}
                      <details className="answer-more">
                        <summary>更多</summary>
                        <div className="answer-more-content">
                          <button type="button" className="menu-item" disabled={loading} onClick={() => void ask(t.question)}>
                            按当前设置重查
                          </button>
                          <button type="button" className="menu-item" onClick={() => setInspector({ id: run_id, kind: 'trace' })}>
                            回答详情
                          </button>
                        </div>
                      </details>
                    </div>

                    {feedbackId === run_id && (
                      <form className="input-row" onSubmit={(e) => { e.preventDefault(); void sendFeedback(run_id, feedback) }}>
                        <input
                          aria-label="补充线索"
                          placeholder="可填写新规则、生效日期或原文链接"
                          value={feedback}
                          onChange={(e) => setFeedback(e.target.value)}
                          maxLength={2000}
                        />
                        <button type="submit" className="button primary" disabled={sendingFeedback || !feedback.trim()}>
                          提交线索
                        </button>
                      </form>
                    )}
                  </div>
                </article>
              )
            })}

            {pending?.context.actor === actor && (
              <article className="user-turn">
                <header className="turn-query">
                  <small className="tabular">
                    {meta?.spaces[pending.context.workspace]?.name ?? pending.context.workspace} · {queryDateLabel(pending.context.asOf)}
                  </small>
                  <p>{pending.question}</p>
                </header>
                <HarnessWorkflow events={pendingEvents} mode={pending.context.mode} running />
              </article>
            )}
            <div ref={latest} className="reading-bottom-anchor" />
          </div>

          <div className="reading-composer">{composer}</div>
        </>
      )}

      {inConversation && inspector && inspectedTurn && (
        <Dialog
          title={inspector.kind === 'trace' ? inspector.selection?.label ?? '回答详情' : '规则依据'}
          onClose={() => setInspector(undefined)}
        >
          {inspector.kind === 'source' && selectedSource ? (
            <div className="form-stack">
              {sources.length > 1 && (
                <div className="source-options" aria-label="引用条款">
                  {sources.map((source) => (
                    <button
                      type="button"
                      className="pill-button"
                      key={source.ref}
                      aria-pressed={selectedSource.ref === source.ref}
                      onClick={() => setInspector({ ...inspector, ref: source.ref })}
                    >
                      {source.title} · {source.source_label} {source.source_weight}/4
                    </button>
                  ))}
                </div>
              )}
              <CitationDetail key={selectedSource.ref} citation={selectedSource} />
            </div>
          ) : (
            <div className="form-stack">
              <p className="muted">
                回答方式 {modeNames[inspectedTurn.context.mode]} · 运行编号{' '}
                <code className="mono-code">{inspectedTurn.response.run_id}</code>
              </p>
              <TraceSummary response={inspectedTurn.response} mode={inspectedTurn.context.mode} meta={meta} />
              <details className="settings-details" open={Boolean(inspector.selection)}>
                <summary>
                  底层执行事件 JSON（{inspector.selection ? inspector.selection.indexes.length : inspectedTurn.response.events.length} 条）
                </summary>
                <div className="form-stack">
                  {inspectedTurn.response.events.map((event, index) => (
                    (!inspector.selection || inspector.selection.indexes.includes(index)) && (
                      <details className="trace-item" key={index}>
                        <summary>
                          {steps[event.step] ?? event.step}
                          <small className="tabular">
                            {typeof event.elapsed_ms === 'number' ? event.elapsed_ms.toFixed(1) + 'ms' : '-'}
                          </small>
                        </summary>
                        <pre>{JSON.stringify(event, null, 2)}</pre>
                      </details>
                    )
                  ))}
                </div>
              </details>
            </div>
          )}
        </Dialog>
      )}
    </section>
  )
}
