import { useEffect, useState, type FormEvent } from 'react'
import {
  ArrowRight, CheckCircle2, FileDiff, FileUp, LockKeyhole, RotateCcw,
  Scale, Ticket as TicketIcon, UserCheck,
} from 'lucide-react'
import { api } from '../api'
import type { AskResponse, MetaResponse, RawCandidate, RawSample, TicketItem } from '../types'
import { Dialog, DocumentExcerpt, PageHeading } from './WorkbenchUi'
import { FeishuChanges } from './FeishuChanges'
import { chinaTime, clockInput, errorMessage, families, timestamp } from '../workbench'

export type GovernanceSection = 'review' | 'import' | 'tickets' | 'feishu'

interface Props {
  actor: string
  workspace: string
  mode: string
  meta: MetaResponse
  tickets: TicketItem[]
  focusChange?: number
  focusCandidate?: number
  sectionRequest?: { section: GovernanceSection; key: number }
  ticketError?: string
  onActorChange: (actor: string) => void
  onTicketsChanged: () => void
  onPublish: () => Promise<void>
}

const stateLabels: Record<RawCandidate['state'], string> = {
  pending: '待核对',
  approved: '待发布',
  published: '已生效',
  rejected: '已驳回',
}
const stateTones: Record<RawCandidate['state'], string> = {
  pending: 'warning',
  approved: 'info',
  published: 'success',
  rejected: 'neutral',
}
const signals: Record<string, string> = {
  signed_candidate: '正式签发线索',
  proposal: '待确认提议',
  pending_confirmation: '待确认提议',
}
const operationOptions: Array<{ id: 'replace' | 'parallel' | 'withdraw'; title: string; desc: string }> = [
  { id: 'replace', title: '替换旧规则', desc: '新规替代原有某一条有效规则' },
  { id: 'parallel', title: '新增一条规则', desc: '作为独立条款与现有规则并行生效' },
  { id: 'withdraw', title: '废止旧规则', desc: '直接停用一条不再适用的规则' },
]

const signalLabel = (signal?: string) => (signal ? signals[signal] ?? '待核实' : '待核实')
function ensureStatus(result: Record<string, unknown>, status: string) {
  if (result.status !== status) throw new Error(String(result.answer ?? '操作未完成'))
}

function ComparePublication({ item, meta, actor, mode, onClose }: {
  item: RawCandidate; meta: MetaResponse; actor: string; mode: string; onClose: () => void;
}) {
  const approval = item.approval
  const next = 'H' + item.id
  const prior = meta.releases.filter((r) => r.seq < (meta.releases.find((r) => r.name === next)?.seq ?? Infinity)).at(-1)
  const spaceLabel = meta.spaces[item.space]?.name ?? item.space
  const familyLabel = approval?.family ? (families[approval.family] ?? approval.family) : ''
  const defaultQuestion = item.extraction.question ?? (
    approval?.family === 'kit' && item.space === 'qinghe'
      ? '青禾普通场次的现场物料采购按现行规则每场上限多少？'
      : familyLabel ? `${spaceLabel}的${familyLabel}现行规则是什么？`
        : `${spaceLabel}关于「${item.source}」的现行规则是什么？`
  )
  const [question, setQuestion] = useState(defaultQuestion)
  const [data, setData] = useState<Array<{ label: string; value: AskResponse }>>([])
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)

  async function compare(e: FormEvent) {
    e.preventDefault()
    if (!approval?.effective_from || !prior || !question.trim()) return
    setPending(true)
    setError('')
    setData([])
    const at = approval.effective_from
    const before = new Date(Date.parse(at) - 1000).toISOString()
    const run = async (label: string, release: string, as_of: string) => ({
      label,
      value: await api.ask({
        actor,
        workspace: item.space,
        as_of,
        release,
        mode,
        question: question.trim(),
        continue_from: null,
      }),
    })
    try {
      const oldSnapshot = await run('发布前快照 · ' + prior.name, prior.name, at)
      const beforeEffective = await run('新快照 · 生效前一秒', next, before)
      const afterEffective = await run('新快照 · 生效时刻', next, at)
      setData([oldSnapshot, beforeEffective, afterEffective])
    } catch (e) { setError(errorMessage(e)) }
    finally { setPending(false) }
  }

  return (
    <Dialog title="对比发布前后的问答结果" onClose={onClose}>
      <form className="form-stack" onSubmit={compare}>
        <p className="muted tabular">正式生效时点 <code>{timestamp(approval?.effective_from)}</code></p>
        <label>
          对照问题
          <input value={question} onChange={(e) => setQuestion(e.target.value)} required />
        </label>
        <div className="actions">
          <button type="submit" className="button primary" disabled={pending || !prior || !question.trim()}>
            <Scale size={16} />{pending ? '正在复验' : '运行前后对照'}
          </button>
        </div>
        {error && <p className="notice danger" role="alert">{error}</p>}
        {!!data.length && (
          <div className="publication-comparison">
            {data.map(({ label, value }) => (
              <article className="evidence-meta" key={label}>
                <h3>{label}</h3>
                {typeof value.result.amount === 'number' && (
                  <div className="amount tabular">
                    <strong>{value.result.amount}</strong>
                    <span>元 / {value.result.unit}</span>
                  </div>
                )}
                <p>{value.result.answer}</p>
                <p className="muted tabular">{value.result.citations?.join(' / ')}</p>
              </article>
            ))}
          </div>
        )}
      </form>
    </Dialog>
  )
}

function ReviewForm({ candidate, actor, canApprove, onDone }: {
  candidate: RawCandidate; actor: string; canApprove: boolean; onDone: () => Promise<void>;
}) {
  const a = candidate.approval
  const suggestedFamily = a?.family ?? candidate.extraction.suggested_family ?? ''
  const [family, setFamily] = useState(suggestedFamily)
  const [ruleValue, setRuleValue] = useState(a ? (a.rule_value ?? '') : (candidate.extraction.suggested_value ?? ''))
  const [customFamily, setCustomFamily] = useState(Boolean(suggestedFamily && !Object.hasOwn(families, suggestedFamily)))
  const [time, setTime] = useState(clockInput(a?.effective_from ?? (
    candidate.extraction.signal === 'signed_candidate' ? candidate.extraction.effective_candidate : null
  )))
  const [amount, setAmount] = useState(String(a?.amount ?? candidate.extraction.suggested_amount ?? ''))
  const [unit, setUnit] = useState(a?.unit ?? candidate.extraction.suggested_unit ?? '')
  const [body, setBody] = useState(a?.body ?? candidate.extraction.suggested_rule ??
    (candidate.extraction.signal === 'signed_candidate' ? candidate.quote : ''))
  const [replacement, setReplacement] = useState(a?.replaces ?? candidate.extraction.target_ref ?? '')
  const [operation, setOperation] = useState<'parallel' | 'replace' | 'withdraw'>(a?.operation ??
    (candidate.extraction.signal === 'withdrawal' ? 'withdraw' :
      a?.replaces || candidate.extraction.target_ref ? 'replace' : 'parallel'))
  const [sourceType, setSourceType] = useState(a?.source_type ?? 'sop')
  const [condRows, setCondRows] = useState<Array<{ key: string; value: string }>>(() => (
    Object.entries(a?.conditions ?? {}).map(([key, value]) => ({ key, value }))
  ))
  const [options, setOptions] = useState<Array<{ ref: string; body: string }>>([])
  const [optionError, setOptionError] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let live = true
    if (time && family && canApprove) {
      void api.getKnowledge(actor, chinaTime(time), null, candidate.space).then(({ items }) => {
        if (live) {
          setOptionError('')
          setOptions(items.filter((i) => i.space === candidate.space && i.family === family && i.state === 'active'))
        }
      }).catch((err) => { if (live) { setOptions([]); setOptionError(errorMessage(err)) } })
    }
    return () => { live = false }
  }, [actor, time, family, candidate.space, canApprove])

  const selectedTarget = options.find((opt) => opt.ref === replacement)

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (busy || !canApprove) return
    setBusy(true)
    setError('')
    try {
      const parsedConditions: Record<string, string> = {}
      if (operation !== 'withdraw') {
        for (const row of condRows) {
          const k = row.key.trim()
          const v = row.value.trim()
          if ((k && !v) || (!k && v)) {
            throw new Error('适用条件请同时填写维度和条件值。')
          }
          if (k && v) parsedConditions[k] = v
        }
      }
      const { result } = await api.approveCandidate({
        actor,
        candidate: candidate.id,
        family,
        effective_from: chinaTime(time),
        amount: amount ? Number(amount) : null,
        unit: unit || undefined,
        rule_text: body.trim(),
        rule_value: operation !== 'withdraw' && ruleValue.trim() ? ruleValue.trim() : undefined,
        replaces: operation === 'parallel' ? undefined : replacement,
        operation,
        source_type: operation === 'parallel' ? sourceType : 'sop',
        conditions: operation !== 'withdraw' && Object.keys(parsedConditions).length > 0 ? parsedConditions : undefined,
      })
      ensureStatus(result, 'approved')
      await onDone()
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  return (
    <form className="form-stack" onSubmit={submit}>
      <fieldset className="form-stack" disabled={busy || !canApprove || candidate.state === 'published'}>
        <div className="two-fields">
          <label>
            归属事项
            <select
              value={customFamily ? 'custom' : family}
              required
              onChange={(e) => {
                const manual = e.target.value === 'custom'
                setCustomFamily(manual)
                setFamily(manual ? '' : e.target.value)
                setReplacement('')
                setOptions([])
              }}
            >
              <option value="">选择事项</option>
              {Object.entries(families)
                .filter(([key]) => key !== 'mail' || family === 'mail')
                .map(([key, label]) => <option key={key} value={key}>{label}</option>)}
              <option value="custom">其他事项</option>
            </select>
          </label>
          <label>
            生效时间（北京时间）
            <input
              type="datetime-local"
              step="1"
              value={time}
              required
              onChange={(e) => { setTime(e.target.value); setReplacement(''); setOptions([]) }}
            />
          </label>
        </div>

        {customFamily && (
          <label>
            自定义事项名称
            <input
              value={family}
              maxLength={80}
              required
              placeholder="例如 人群定向"
              onChange={(e) => { setFamily(e.target.value); setReplacement(''); setOptions([]) }}
            />
          </label>
        )}

        <div className="form-stack">
          <span className="field-caption">变更方式</span>
          <div className="operation-picker" role="radiogroup" aria-label="变更方式">
            {operationOptions.map((opt) => (
              <button
                key={opt.id}
                type="button"
                role="radio"
                aria-checked={operation === opt.id}
                onClick={() => setOperation(opt.id)}
              >
                <strong>{opt.title}</strong>
                <span>{opt.desc}</span>
              </button>
            ))}
          </div>
        </div>

        {operation === 'parallel' && (
          <label>
            材料来源性质
            <select value={sourceType} onChange={(event) => setSourceType(event.target.value as typeof sourceType)}>
              <option value="sop">正式规则</option>
              <option value="policy">正式政策</option>
              <option value="minutes">会议纪要</option>
              <option value="chat">群聊记录</option>
              <option value="case">历史案例</option>
            </select>
          </label>
        )}

        {operation !== 'withdraw' && (
          <>
            <div className="two-fields">
              <label>
                金额（元，无金额可留空）
                <input
                  type="number"
                  min="0"
                  step="1"
                  value={amount}
                  required={Boolean(unit)}
                  onChange={(e) => setAmount(e.target.value)}
                />
              </label>
              <label>
                单位（如：场 / 人 / 次）
                <input
                  value={unit}
                  maxLength={16}
                  required={Boolean(amount)}
                  placeholder="例如 场"
                  onChange={(e) => setUnit(e.target.value)}
                />
              </label>
            </div>
            <label>
              对外生效的规则正文
              <textarea
                value={body}
                maxLength={2000}
                rows={4}
                required={sourceType === 'sop' || sourceType === 'policy' || operation === 'replace'}
                onChange={(e) => setBody(e.target.value)}
              />
            </label>
            <label>
              事项取值（可选，须逐字来自正文）
              <input value={ruleValue} onChange={(e) => setRuleValue(e.target.value)} />
            </label>
            <details className="settings-details" open={condRows.length > 0}>
              <summary>高级：适用条件（可选{condRows.length > 0 ? `，已填 ${condRows.length} 项` : ''}）</summary>
              <div className="form-stack">
                <p className="muted">仅当该规则只针对特定人群或场景时填写（如：岗位 = 实习生）</p>
                {condRows.map((row, idx) => (
                  <div className="condition-row" key={idx}>
                    <input
                      aria-label="条件维度"
                      placeholder="维度（如 岗位）"
                      value={row.key}
                      onChange={(e) => setCondRows((prev) => prev.map((r, i) => i === idx ? { ...r, key: e.target.value } : r))}
                    />
                    <input
                      aria-label="条件值"
                      placeholder="条件值（须出现在正文中）"
                      value={row.value}
                      onChange={(e) => setCondRows((prev) => prev.map((r, i) => i === idx ? { ...r, value: e.target.value } : r))}
                    />
                    <button
                      type="button"
                      className="button outline"
                      onClick={() => setCondRows((prev) => prev.filter((_, i) => i !== idx))}
                    >
                      删除
                    </button>
                  </div>
                ))}
                <div>
                  <button
                    type="button"
                    className="button outline"
                    onClick={() => setCondRows((prev) => [...prev, { key: '', value: '' }])}
                  >
                    + 添加适用条件
                  </button>
                </div>
              </div>
            </details>
          </>
        )}

        {operation !== 'parallel' && (
          <label>
            {operation === 'withdraw' ? '要废止哪条旧规则' : '要替代哪条旧规则'}
            <select required value={replacement} onChange={(e) => setReplacement(e.target.value)}>
              <option value="">选择一条有效规则</option>
              {replacement && !options.some((opt) => opt.ref === replacement) && (
                <option value={replacement}>{replacement}</option>
              )}
              {options.map((opt) => (
                <option key={opt.ref} value={opt.ref}>{opt.ref} · {opt.body.slice(0, 46)}</option>
              ))}
            </select>
          </label>
        )}

        {operation === 'replace' && selectedTarget && (
          <div className="replace-preview">
            <div>
              <small className="muted">原生效条款 · {selectedTarget.ref}</small>
              <p>{selectedTarget.body}</p>
            </div>
            <div>
              <small className="muted">拟发布新条款</small>
              <p>{body.trim() || '（待填写）'}</p>
            </div>
          </div>
        )}

        {optionError && <p className="muted">旧规则列表加载失败：{optionError}</p>}

        {candidate.state !== 'published' && (
          <div className="actions">
            <button type="submit" className="button primary">
              {busy ? '正在核准…' : '确认条款，进入下一步发布'}
            </button>
          </div>
        )}
      </fieldset>
      {error && <p role="alert" className="notice danger">{error}</p>}
    </form>
  )
}

export function ReviewWorkbench({
  actor,
  workspace,
  meta,
  mode,
  tickets,
  ticketError,
  focusChange,
  focusCandidate,
  sectionRequest,
  onActorChange,
  onTicketsChanged,
  onPublish,
}: Props) {
  const [samples, setSamples] = useState<RawSample[]>([])
  const [candidates, setCandidates] = useState<RawCandidate[]>([])
  const [sampleId, setSampleId] = useState('')
  const [selected, setSelected] = useState(focusCandidate)
  const activeRequestKey = sectionRequest?.key ?? 0
  const [subTabState, setSubTabState] = useState<{ requestKey: number; tab: GovernanceSection }>(() => ({
    requestKey: activeRequestKey,
    tab: sectionRequest?.section ?? (focusChange !== undefined ? 'feishu' : 'review'),
  }))
  const subTab: GovernanceSection =
    sectionRequest && activeRequestKey !== subTabState.requestKey
      ? sectionRequest.section
      : subTabState.tab
  const setSubTab = (tab: GovernanceSection) => {
    setSubTabState({ requestKey: activeRequestKey, tab })
  }
  const [inputTab, setInputTab] = useState<'sample' | 'manual'>('sample')
  const [source, setSource] = useState('')
  const [filename, setFilename] = useState('新材料.txt')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [publishConfirm, setPublishConfirm] = useState(false)
  const [rollbackConfirm, setRollbackConfirm] = useState(false)
  const [ticketConfirm, setTicketConfirm] = useState<TicketItem>()
  const [compare, setCompare] = useState(false)
  const [selectedClaim, setSelectedClaim] = useState(0)

  const info = meta.actors[actor]
  const allowed = info?.member.includes(workspace)
  const spaceName = meta.spaces[workspace]?.name ?? workspace
  const ownerName = meta.spaces[workspace]?.owner ?? '项目负责人'
  const ownerEntry = Object.entries(meta.actors).find(([, a]) => a.owner.includes(workspace))
  const sample = samples.find((s) => s.name === sampleId) ?? samples[0]
  const item = candidates.find((c) => c.id === selected) ??
    candidates.find((c) => c.state === 'pending' || c.state === 'approved') ??
    candidates[0]
  const hasFocusCandidate = focusCandidate !== undefined && item?.id === focusCandidate
  const canApprove = Boolean(item?.is_owner)
  const isWorkspaceOwner = Boolean(info?.owner.includes(workspace))
  const isFeedback = item?.extraction.signal === 'user_feedback'

  const reviewPendingCount = candidates.filter((c) => c.state === 'pending' || c.state === 'approved').length
  const openTicketsCount = tickets.filter((t) => t.status === 'open').length

  useEffect(() => {
    if (hasFocusCandidate && subTab === 'review') {
      document.getElementById('rule-review-heading')?.focus()
    }
  }, [hasFocusCandidate, subTab])

  async function load() {
    const c = await api.getReviewCandidates(actor, workspace)
    setCandidates(c.candidates)
  }

  async function openFeishuCandidate(candidate: number) {
    await load()
    setSelected(candidate)
    setSubTab('review')
    requestAnimationFrame(() => document.getElementById('rule-review-heading')?.focus())
  }

  async function decideFeedback(decision: 'approve' | 'reject') {
    if (!item || !canApprove || busy) return
    setBusy(true)
    setError('')
    try {
      const { result } = await api.decideFeedback({ actor, candidate: item.id, revision: item.revision, decision })
      ensureStatus(result, decision === 'approve' ? 'published' : 'rejected')
      setNotice(decision === 'approve'
        ? '新口径已生效，原题自动复验通过。请将核准口径补写进飞书文档。'
        : '反馈已驳回并存档，处理结果将发给反馈人。')
      onTicketsChanged()
      await Promise.all([load(), onPublish()])
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  useEffect(() => {
    let live = true
    void Promise.all([api.getReviewSamples(), api.getReviewCandidates(actor, workspace)])
      .then(([s, c]) => {
        if (!live) return
        setSamples(s.samples)
        setCandidates(c.candidates)
      }).catch((err) => { if (live) setError(errorMessage(err)) })
      .finally(() => { if (live) setLoading(false) })
    const timer = window.setInterval(() => {
      if (!document.hidden) {
        void api.getReviewCandidates(actor, workspace).then(({ candidates: nextCandidates }) => {
          if (live) setCandidates(nextCandidates)
        }).catch(() => {})
      }
    }, 10000)
    return () => { live = false; window.clearInterval(timer) }
  }, [actor, workspace])

  async function runStage(useSample: boolean, targetSample?: RawSample) {
    if (busy || !allowed) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const { result } = useSample && targetSample
        ? await api.stageSample({ actor, workspace, sample_name: targetSample.name })
        : await api.stageSource({ actor, workspace, filename, content: source })
      ensureStatus(result, 'imported')
      const ids = result.candidates as number[]
      if (ids.length) {
        setSelected(ids[0])
        setSubTab('review')
        setNotice(`已导入 ${ids.length} 条新规候选，请在下方核对条款与生效时间。`)
      } else {
        setNotice('材料中没有抽取到可复核候选。')
      }
      await load()
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function stage(e: FormEvent) {
    e.preventDefault()
    await runStage(inputTab === 'sample', sample)
  }

  async function publish() {
    if (!item || busy) return
    setBusy(true)
    setError('')
    try {
      const { result } = await api.publishCandidate({ actor, candidate: item.id, revision: item.revision })
      ensureStatus(result, 'published')
      setSelected(item.id)
      setPublishConfirm(false)
      setNotice(result.regression ? '新口径已发布，原题自动复验通过。请将核准口径补写进飞书文档。'
        : '已发布快照 ' + result.release + ' · ' + result.ref)
      onTicketsChanged()
      await Promise.all([load(), onPublish()])
      setCompare(true)
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function rollback() {
    if (!item || busy) return
    setBusy(true)
    setError('')
    try {
      const { result } = await api.rollbackCandidate({ actor, candidate: item.id })
      ensureStatus(result, 'rolled_back')
      setRollbackConfirm(false)
      setNotice(`已发布回退快照 ${String(result.release)}` +
        (result.restored_ref ? `，恢复条款 ${String(result.restored_ref)}` : '，已撤回该发布条款'))
      onTicketsChanged()
      await Promise.all([load(), onPublish()])
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function publishTicket() {
    if (!ticketConfirm || busy) return
    setBusy(true)
    setError('')
    try {
      const { result } = await api.publishTicket({ actor, ticket_id: ticketConfirm.id, release: 'R1' })
      ensureStatus(result, 'published')
      setTicketConfirm(undefined)
      setNotice('已发布快照 ' + result.release + '，并更新工单状态。')
      onTicketsChanged()
      await onPublish()
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function dismissFeedback(ticket: TicketItem) {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      await api.dismissFeedback(actor, ticket.id)
      setNotice('已确认原规则，关闭待核实提示。')
      onTicketsChanged()
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  const step1State = item?.state === 'published' || item?.state === 'approved' || (subTab === 'review' && item)
    ? 'done' : 'active'
  const step2State = item?.state === 'published' || item?.state === 'approved'
    ? 'done' : (subTab === 'review' && item) ? 'active' : 'pending'
  const step3State = item?.state === 'published'
    ? 'done' : item?.state === 'approved' ? 'active' : 'pending'

  const stepsInfo = [
    { title: '1. 收集新规来源', desc: '导入演示材料、文档、飞书修改或成员纠错', state: step1State },
    { title: '2. 负责人核对条款', desc: '确认规则正文、金额、生效时间及替换关系', state: step2State },
    { title: '3. 正式发布并复验', desc: '生成新版本快照，对照发布前后回答，随时可回退', state: step3State },
  ]

  return (
    <section className="page shell-width">
      <PageHeading title="审核发布">
        把文档更新、群聊纠错和飞书修改统一走完「核对条款、定时生效、发布对照」三步闭环。
        <span className="sr-only">当前项目 {spaceName}</span>
      </PageHeading>

      {error && <p className="notice danger" role="alert">{error}</p>}
      {notice && <p className="notice success" role="status">{notice}</p>}

      {!allowed ? (
        <div className="owner-switch-banner">
          <p><LockKeyhole size={15} /> 当前身份「{info?.label ?? actor}」没有「{spaceName}」的操作权限。</p>
          {ownerEntry && (
            <button type="button" className="button primary" onClick={() => onActorChange(ownerEntry[0])}>
              <UserCheck size={15} />切换为负责人（{ownerName}）体验审核
            </button>
          )}
        </div>
      ) : (!isWorkspaceOwner || (item && !canApprove)) && (
        <div className="owner-switch-banner">
          <p>当前身份「{info?.label ?? actor}」仅可查看或导入材料；核准与正式发布需由项目负责人「{ownerName}」操作。</p>
          {ownerEntry && (
            <button type="button" className="button primary" onClick={() => onActorChange(ownerEntry[0])}>
              <UserCheck size={15} />切换为负责人（{ownerName}）体验审核
            </button>
          )}
        </div>
      )}

      <ol className="workflow-stepper" aria-label="规则审核发布流程">
        {stepsInfo.map((step) => (
          <li key={step.title} className={`step-card ${step.state}`}>
            <strong>{step.state === 'done' && <CheckCircle2 size={15} />}{step.title}</strong>
            <span>{step.desc}</span>
          </li>
        ))}
      </ol>

      <div className="sub-tabs" role="tablist" aria-label="审核工作区功能">
        <button type="button" role="tab" aria-selected={subTab === 'review'} onClick={() => setSubTab('review')}>
          <Scale size={15} />待审核规则
          {reviewPendingCount > 0 && <span className="tab-count tabular">{reviewPendingCount}</span>}
        </button>
        <button type="button" role="tab" aria-selected={subTab === 'import'} onClick={() => setSubTab('import')}>
          <FileUp size={15} />导入新材料
        </button>
        <button type="button" role="tab" aria-selected={subTab === 'tickets'} onClick={() => setSubTab('tickets')}>
          <TicketIcon size={15} />问题工单
          {openTicketsCount > 0 && <span className="tab-count tabular">{openTicketsCount}</span>}
        </button>
        <button type="button" role="tab" aria-selected={subTab === 'feishu'} onClick={() => setSubTab('feishu')}>
          <FileDiff size={15} />飞书文档同步
        </button>
      </div>

      {subTab === 'review' && (
        <section className="panel">
          <div className="panel-heading">
            <h2 id="rule-review-heading" tabIndex={-1}><Scale size={17} />待审核规则</h2>
            <div className="chip-row">
              <span className="muted tabular">共 {candidates.length} 条</span>
              <button type="button" className="button outline" onClick={() => setSubTab('import')}>
                + 导入更多材料
              </button>
            </div>
          </div>
          <div className="panel-body form-stack">
            {loading ? (
              <p className="muted">正在加载候选列表…</p>
            ) : !item ? (
              <div className="empty-guide">
                <strong>当前还没有待审核的新规候选</strong>
                <p>
                  当成员在群里反馈过时、修改飞书文档，或你在「导入新材料」中提交新文档时，规则候选就会自动进入这里等待负责人核对。
                </p>
                <div className="chip-row">
                  <button
                    type="button"
                    className="button primary"
                    disabled={!allowed || !sample || busy}
                    onClick={() => void runStage(true, sample)}
                  >
                    {busy ? '正在导入…' : '一键导入演示样例并开始审核'}
                    <ArrowRight size={15} />
                  </button>
                  <button type="button" className="button outline" onClick={() => setSubTab('import')}>
                    上传或粘贴自己的材料
                  </button>
                </div>
              </div>
            ) : (
              <>
                <div className="review-master-detail">
                  <div className="candidate-list" role="listbox" aria-label="审核队列">
                    {candidates.map((c) => {
                      const preview = c.approval?.body || c.extraction.suggested_rule || c.quote
                      return (
                        <button
                          key={c.id}
                          type="button"
                          className="candidate-item"
                          aria-pressed={item.id === c.id}
                          onClick={() => setSelected(c.id)}
                        >
                          <div className="split">
                            <strong className="tabular">#{c.id} · {c.source}</strong>
                            <span className={'status-label ' + stateTones[c.state]}>
                              {stateLabels[c.state]}{c.rolled_back ? ' · 已回退' : ''}
                            </span>
                          </div>
                          {preview && <span className="candidate-preview">{preview}</span>}
                          <span className="muted">
                            {c.extraction.signal === 'user_feedback' ? '用户纠错' : signalLabel(c.extraction.signal)}
                          </span>
                        </button>
                      )
                    })}
                  </div>

                  <div className="review-detail-pane">
                    <div className="form-stack">
                      <h3>候选原文</h3>
                      <DocumentExcerpt
                        text={item.full_text}
                        quote={item.quote}
                        start={item.start_offset}
                        end={item.end_offset}
                      />
                    </div>
                    {isFeedback ? (
                      <div className="form-stack">
                        <p><strong>原问题</strong> {item.extraction.question}</p>
                        <p><strong>依据来源</strong> {item.extraction.evidence}</p>
                        <p>
                          <strong>依据核验</strong>{' '}
                          {item.extraction.verification?.status === 'supported'
                            ? '找到支持材料'
                            : item.extraction.verification?.status === 'conflicting'
                              ? '找到冲突材料'
                              : '待人工核实'}
                          {' · '}{item.extraction.verification?.text}
                        </p>
                        <p>
                          <strong>{item.approval ? '核准口径' : '待核准口径'}</strong>{' '}
                          {item.approval?.body ?? item.extraction.suggested_rule}
                        </p>
                        {item.regression && <p className="notice success">原题自动复验通过 · {item.regression.answer}</p>}
                        {canApprove && item.state === 'pending' && (
                          <div className="actions">
                            <button type="button" className="button outline" disabled={busy} onClick={() => void decideFeedback('reject')}>
                              驳回
                            </button>
                            <button type="button" className="button primary" disabled={busy} onClick={() => void decideFeedback('approve')}>
                              核准更新
                            </button>
                          </div>
                        )}
                        {canApprove && item.state === 'pending' && (
                          <details className="settings-details">
                            <summary>编辑核准口径与生效时间</summary>
                            <ReviewForm
                              key={item.id + ':' + item.revision}
                              candidate={item}
                              actor={actor}
                              canApprove={canApprove}
                              onDone={async () => {
                                setNotice('条款已核准，可点击下方按钮正式发布生效。')
                                await load()
                              }}
                            />
                          </details>
                        )}
                      </div>
                    ) : (
                      <ReviewForm
                        key={item.id + ':' + item.revision}
                        candidate={item}
                        actor={actor}
                        canApprove={canApprove}
                        onDone={async () => {
                          setNotice('条款已核准，请点击下方「正式发布生效」使其对外生效。')
                          await load()
                        }}
                      />
                    )}
                  </div>
                </div>

                {item.state === 'approved' && (
                  <div className="notice info split publish-callout">
                    <span>条款已核准，尚未正式对外生效 → 点击右侧按钮正式发布（版本 {item.revision}）</span>
                    <button
                      type="button"
                      className="button primary"
                      disabled={!canApprove || busy}
                      onClick={() => setPublishConfirm(true)}
                    >
                      正式发布生效
                    </button>
                  </div>
                )}

                {item.state === 'published' && (
                  <div className="notice success split publish-callout">
                    <span className="tabular">
                      已作为快照 <code>H{item.id}</code> 正式发布（条款 <code>{item.published_ref}</code>）
                      {item.rolled_back && ' · 已回退'}
                    </span>
                    <div className="chip-row">
                      {canApprove && !item.rolled_back && item.approval?.operation !== 'withdraw' && (
                        <button
                          type="button"
                          className="button outline"
                          disabled={busy}
                          onClick={() => setRollbackConfirm(true)}
                        >
                          <RotateCcw size={14} />一键回退此次发布
                        </button>
                      )}
                      <button type="button" className="button outline" onClick={() => setCompare(true)}>
                        对比发布前后回答
                      </button>
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        </section>
      )}

      {subTab === 'import' && (
        <section className="panel">
          <div className="panel-heading"><h2><FileUp size={17} />导入新材料</h2></div>
          <form className="panel-body form-stack" onSubmit={stage}>
            <div className="segmented">
              <button type="button" aria-pressed={inputTab === 'sample'} onClick={() => setInputTab('sample')}>
                内置演示样例（零配置体验）
              </button>
              <button type="button" aria-pressed={inputTab === 'manual'} onClick={() => setInputTab('manual')}>
                上传或粘贴自己的材料
              </button>
            </div>
            {inputTab === 'sample' ? (
              <>
                <label>
                  选择样例材料
                  <select value={sample?.name ?? ''} onChange={(e) => { setSampleId(e.target.value); setSelectedClaim(0) }}>
                    {samples.map((s) => <option key={s.name}>{s.name}</option>)}
                  </select>
                </label>
                {sample && (
                  <>
                    <div className="chip-row">
                      {sample.claims.map((claim, i) => (
                        <button
                          className="pill-button"
                          type="button"
                          key={claim.ref}
                          aria-pressed={selectedClaim === i}
                          onClick={() => setSelectedClaim(i)}
                        >
                          {signalLabel(claim.signal)} {i + 1}
                        </button>
                      ))}
                    </div>
                    <DocumentExcerpt
                      text={sample.content}
                      start={sample.claims[selectedClaim]?.start}
                      end={sample.claims[selectedClaim]?.end}
                      quote={sample.claims[selectedClaim]?.quote}
                    />
                  </>
                )}
              </>
            ) : (
              <>
                <label>
                  上传 TXT 或 Markdown
                  <input
                    type="file"
                    accept=".txt,.md,text/plain,text/markdown"
                    onChange={async (e) => {
                      const f = e.target.files?.[0]
                      if (!f) return
                      if (f.size > 512 * 1024) { setError('材料大小不能超过 512 KiB。'); return }
                      try {
                        setSource(new TextDecoder('utf-8', { fatal: true }).decode(await f.arrayBuffer()))
                        setFilename(f.name)
                        setError('')
                      } catch {
                        setError('请上传有效的 UTF-8 文本。')
                      }
                    }}
                  />
                </label>
                <label>文件名<input value={filename} onChange={(e) => setFilename(e.target.value)} required /></label>
                <label>原始材料正文<textarea rows={8} value={source} onChange={(e) => setSource(e.target.value)} required /></label>
                {!meta.has_api_key && <p className="notice info">自定义材料抽取需要先在右上角设置中配置 DeepSeek 密钥。</p>}
              </>
            )}
            <div className="actions">
              <button
                type="submit"
                className="button primary"
                disabled={busy || !allowed || (inputTab === 'sample' ? !sample : !source.trim() || !meta.has_api_key)}
              >
                {busy ? '正在导入…' : '导入并进入审核'}<ArrowRight size={15} />
              </button>
            </div>
          </form>
        </section>
      )}

      {subTab === 'tickets' && (
        <section className="panel">
          <div className="panel-heading">
            <h2><TicketIcon size={17} />问题工单</h2>
            <span className="muted tabular">{openTicketsCount} 件待处理</span>
          </div>
          <div className="panel-body ticket-list">
            <p className="muted">
              当成员在问答中遇到规则冲突、材料缺失或点击「答案过时」反馈时，系统会自动登记工单交由项目负责人核处。
            </p>
            {ticketError && <p className="notice danger" role="alert">{ticketError}</p>}
            {!ticketError && !tickets.length && <p className="muted">当前项目暂无工单。</p>}
            {tickets.map((t) => (
              <article key={t.id} className="ticket-row">
                <div className="form-stack">
                  <div className="chip-row">
                    <code className="tabular">#{t.id}</code>
                    <span className={'status-label ' + (t.status === 'open' ? 'warning' : 'success')}>
                      {t.status === 'open' ? '待处理' : t.status === 'dismissed' ? '原规则已核对' : '已处理'}
                    </span>
                    <span className="muted">
                      {({ confirm: '规则冲突', supplement: '补证请求', change_request: '规则变更', outdated: '答案过时反馈' } as Record<string, string>)[t.kind] ?? t.kind}
                    </span>
                  </div>
                  <p>{t.proposal}</p>
                  {t.evidence?.map((entry) => (
                    <details key={entry.ref} className="settings-details">
                      <summary>{entry.title} · {entry.ref}</summary>
                      <p>{entry.body}</p>
                    </details>
                  ))}
                  {t.reports?.map((report) => (
                    <div key={report.run_id}>
                      <small className="muted tabular">{report.reporter} · {timestamp(clockInput(report.reported_at))}（北京时间）</small>
                      <p className="feedback-note">{report.note}</p>
                    </div>
                  ))}
                  <div className="chip-row muted tabular">
                    <span>负责人 {t.owner}</span>
                    {t.report_count !== undefined && <span>{t.report_count} 次反馈</span>}
                    {t.evidence_refs.map((ref) => <code key={ref}>{ref}</code>)}
                    {t.run_ids.map((id) => <code key={id} title={id}>运行 {id.slice(0, 8)}</code>)}
                  </div>
                </div>
                {t.is_owner && t.status === 'open' && (
                  <div className="form-stack">
                    {(t.kind === 'change_request' || t.kind === 'outdated') && meta.available_releases.includes('R1') && (
                      <button type="button" className="button outline" disabled={busy} onClick={() => setTicketConfirm(t)}>
                        按签发单发布新版 (R1)
                      </button>
                    )}
                    {t.kind === 'outdated' && (
                      <button type="button" className="button outline" disabled={busy} onClick={() => void dismissFeedback(t)}>
                        原规则无误
                      </button>
                    )}
                  </div>
                )}
              </article>
            ))}
          </div>
        </section>
      )}

      {subTab === 'feishu' && (allowed ? (
        <FeishuChanges
          actor={actor}
          workspace={workspace}
          focusChange={focusChange}
          actors={meta.actors}
          canBind={Boolean(info?.owner.includes(workspace))}
          onCandidate={openFeishuCandidate}
        />
      ) : (
        <section className="panel">
          <div className="panel-body">
            <p className="muted">切换为有权限的身份后，即可查看和同步当前项目的飞书文档变更。</p>
          </div>
        </section>
      ))}

      {publishConfirm && item && (
        <Dialog title="确认正式发布生效" onClose={() => { if (!busy) setPublishConfirm(false) }}>
          <div className="form-stack">
            <p>{item.approval?.body}</p>
            <p className="tabular">生效时间 <code>{timestamp(item.approval?.effective_from)}</code></p>
            {item.approval?.replaces && <p>替代条款 <code>{item.approval.replaces}</code></p>}
            {error && <p className="notice danger" role="alert">{error}</p>}
            <div className="actions">
              <button type="button" className="button primary" disabled={busy} onClick={publish}>
                {busy ? '正在发布' : '确认发布'}
              </button>
            </div>
          </div>
        </Dialog>
      )}

      {rollbackConfirm && item && (
        <Dialog title="确认回退此次发布" onClose={() => { if (!busy) setRollbackConfirm(false) }}>
          <div className="form-stack">
            <p>
              将生成新快照 <code>RB{item.id}</code> 以撤回 <code>{item.published_ref}</code>
              {item.approval?.replaces ? <>，并恢复原条款 <code>{item.approval.replaces}</code></> : '（仅撤回本次新增条款）'}。
            </p>
            <p className="muted">历史快照 <code>H{item.id}</code> 仍将保留并可随时回放对照。</p>
            {error && <p className="notice danger" role="alert">{error}</p>}
            <div className="actions">
              <button type="button" className="button primary" disabled={busy} onClick={rollback}>
                {busy ? '正在回退' : '确认回退'}
              </button>
            </div>
          </div>
        </Dialog>
      )}

      {ticketConfirm && (
        <Dialog title={'按签发单发布新版 R1 · 工单 #' + ticketConfirm.id} onClose={() => { if (!busy) setTicketConfirm(undefined) }}>
          <div className="form-stack">
            <p>{ticketConfirm.proposal}</p>
            <p className="muted">后端会核对 R1 签发单是否包含对应规则变更。</p>
            {error && <p className="notice danger" role="alert">{error}</p>}
            <div className="actions">
              <button type="button" className="button primary" disabled={busy} onClick={publishTicket}>确认发布 R1</button>
            </div>
          </div>
        </Dialog>
      )}

      {compare && item?.state === 'published' && (
        <ComparePublication item={item} meta={meta} actor={actor} mode={mode} onClose={() => setCompare(false)} />
      )}
    </section>
  )
}
