import { useEffect, useState, type FormEvent } from 'react'
import { ArrowRight, FileUp, LockKeyhole, Scale, Ticket as TicketIcon } from 'lucide-react'
import { api } from '../api'
import type { AskResponse, MetaResponse, RawCandidate, RawSample, TicketItem } from '../types'
import { Dialog, DocumentExcerpt, PageHeading } from './WorkbenchUi'
import { FeishuChanges } from './FeishuChanges'
import { chinaTime, clockInput, errorMessage, families, timestamp } from '../workbench'

interface Props {
  actor: string
  workspace: string
  mode: string
  meta: MetaResponse
  tickets: TicketItem[]
  focusChange?: number
  focusCandidate?: number
  ticketError?: string
  onTicketsChanged: () => void
  onPublish: () => Promise<void>
}

const states = { pending: '待审核', approved: '已审核', published: '已发布', rejected: '已驳回' }
const signals: Record<string, string> = {
  signed_candidate: '正式签发线索', proposal: '待确认提议', pending_confirmation: '待确认提议',
}
const signalLabel = (signal?: string) => signal ? signals[signal] ?? '待核实' : '待核实'
function ensureStatus(result: Record<string, unknown>, status: string) {
  if (result.status !== status) throw new Error(String(result.answer ?? '操作未完成'))
}

function ComparePublication({ item, meta, actor, mode, onClose }: {
  item: RawCandidate; meta: MetaResponse; actor: string; mode: string; onClose: () => void;
}) {
  const approval = item.approval
  const next = 'H' + item.id
  const prior = meta.releases.filter((r) => r.seq < (meta.releases.find((r) => r.name === next)?.seq ?? Infinity)).at(-1)
  const [question, setQuestion] = useState(item.extraction.question ?? (
    approval?.family === 'kit' && item.space === 'qinghe'
      ? '青禾普通场次的现场物料采购按现行规则每场上限多少？' : ''))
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
      label, value: await api.ask({ actor, workspace: item.space, as_of, release, mode,
        question: question.trim(), continue_from: null }),
    })
    try {
      const oldSnapshot = await run('发布前快照 · ' + prior.name, prior.name, at)
      const beforeEffective = await run('新快照 · 生效前一秒', next, before)
      const afterEffective = await run('新快照 · 生效时刻', next, at)
      setData([oldSnapshot, beforeEffective, afterEffective])
    } catch (e) { setError(errorMessage(e)) }
    finally { setPending(false) }
  }

  return <Dialog title="用同一问题复验发布结果" onClose={onClose}>
    <form className="form-stack" onSubmit={compare}>
      <p className="muted">正式生效时点 <code>{timestamp(approval?.effective_from)}</code></p>
      <label>对照问题<input value={question} onChange={(e) => setQuestion(e.target.value)} required /></label>
      <div className="actions"><button className="button primary" disabled={pending || !prior || !question.trim()}>
        <Scale size={16} />{pending ? '正在复验' : '运行前后对照'}</button></div>
      {error && <p className="notice danger" role="alert">{error}</p>}
      {!!data.length && <div className="publication-comparison">
        {data.map(({ label, value }) => <article className="evidence-meta" key={label}><h3>{label}</h3>
          {typeof value.result.amount === 'number' && <div className="amount"><strong>{value.result.amount}</strong>
            <span>元 / {value.result.unit}</span></div>}
          <p>{value.result.answer}</p><p className="muted mono">{value.result.citations?.join(' / ')}</p>
        </article>)}
      </div>}
    </form>
  </Dialog>
}

function ReviewForm({ candidate, actor, canApprove, onDone }: {
  candidate: RawCandidate; actor: string; canApprove: boolean; onDone: () => Promise<void>;
}) {
  const a = candidate.approval
  const suggestedFamily = a?.family ?? candidate.extraction.suggested_family ?? ''
  const [family, setFamily] = useState(suggestedFamily)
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
  const [conditions, setConditions] = useState(a?.conditions ? JSON.stringify(a.conditions) : '')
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

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (busy || !canApprove) return
    setBusy(true)
    setError('')
    try {
      const { result } = await api.approveCandidate({ actor, candidate: candidate.id, family, effective_from: chinaTime(time),
        amount: amount ? Number(amount) : null, unit: unit || undefined, rule_text: body.trim(),
        replaces: operation === "parallel" ? undefined : replacement,
        operation, source_type: operation === "parallel" ? sourceType : "sop",
        conditions: operation !== "withdraw" && conditions.trim() ? JSON.parse(conditions) : undefined })
      ensureStatus(result, 'approved')
      await onDone()
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  return <form className="form-stack" onSubmit={submit}>
    <fieldset className="form-stack" disabled={busy || !canApprove || candidate.state === 'published'}>
      <div className="two-fields">
        <label>适用事项<select value={customFamily ? 'custom' : family} required
          onChange={(e) => {
            const manual = e.target.value === 'custom'
            setCustomFamily(manual); setFamily(manual ? '' : e.target.value); setReplacement(''); setOptions([])
          }}>
          <option value="">选择事项</option>
          {Object.entries(families).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          <option value="custom">其他事项</option>
        </select></label>
        <label>生效时间 UTC+8<input type="datetime-local" step="1" value={time} required
          onChange={(e) => { setTime(e.target.value); setReplacement(''); setOptions([]) }} /></label>
      </div>
      {customFamily && <label>自定义事项编码<input value={family} pattern="[a-z]+" required placeholder="使用小写英文字母"
        onChange={(e) => { setFamily(e.target.value); setReplacement(''); setOptions([]) }} /></label>}
      <label>知识变更<select value={operation} onChange={(event) =>
        setOperation(event.target.value as typeof operation)}>
        <option value="parallel">并行新增</option>
        <option value="replace">替代指定条款</option>
        <option value="withdraw">撤回指定条款</option>
      </select></label>
      {operation === 'parallel' && <label>来源类型<select value={sourceType} onChange={(event) =>
        setSourceType(event.target.value as typeof sourceType)}>
        <option value="sop">正式规则</option><option value="policy">正式政策</option>
        <option value="minutes">会议纪要</option><option value="chat">群聊记录</option>
        <option value="case">历史案例</option>
      </select></label>}
      {operation !== 'withdraw' && <>
      <div className="two-fields">
        <label>金额（元）<input type="number" min="0" step="1" value={amount} required={Boolean(unit)}
          onChange={(e) => setAmount(e.target.value)} /></label>
        <label>单位<input value={unit} maxLength={16} required={Boolean(amount)} placeholder="例如 场"
          onChange={(e) => setUnit(e.target.value)} /></label>
      </div>
      <label>核准正文<textarea value={body} maxLength={2000} rows={4} required={sourceType === "sop" || sourceType === "policy" || operation === "replace"}
        onChange={(e) => setBody(e.target.value)} /></label>
      <label>适用条件（JSON，可选）<input value={conditions} onChange={(event) => setConditions(event.target.value)} /></label>
      </>}
      {operation !== 'parallel' && <label>目标条款<select required value={replacement} onChange={(e) => setReplacement(e.target.value)}>
        <option value="">选择一条有效规则</option>
        {replacement && !options.some((opt) => opt.ref === replacement) &&
          <option value={replacement}>{replacement}</option>}
        {options.map((opt) => <option key={opt.ref} value={opt.ref}>{opt.ref} · {opt.body.slice(0, 46)}</option>)}
      </select></label>}
      {optionError && <p className="muted">旧规则列表加载失败：{optionError}</p>}
      {candidate.state !== 'published' && <div className="actions"><button className="button primary">
        {busy ? '正在审核' : '核准条款'}</button></div>}
    </fieldset>
    {error && <p role="alert" className="notice danger">{error}</p>}
  </form>
}

export function ReviewWorkbench({ actor, workspace, meta, mode, tickets, ticketError, focusChange, focusCandidate, onTicketsChanged, onPublish }: Props) {
  const [samples, setSamples] = useState<RawSample[]>([])
  const [candidates, setCandidates] = useState<RawCandidate[]>([])
  const [sampleId, setSampleId] = useState('')
  const [selected, setSelected] = useState(focusCandidate)
  const [inputTab, setInputTab] = useState<'sample' | 'manual'>('sample')
  const [source, setSource] = useState('')
  const [filename, setFilename] = useState('新材料.txt')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [publishConfirm, setPublishConfirm] = useState(false)
  const [ticketConfirm, setTicketConfirm] = useState<TicketItem>()
  const [compare, setCompare] = useState(false)
  const [selectedClaim, setSelectedClaim] = useState(0)
  const info = meta.actors[actor]
  const allowed = info?.member.includes(workspace)
  const ownerName = meta.spaces[workspace]?.owner
  const sample = samples.find((s) => s.name === sampleId) ?? samples[0]
  const item = candidates.find((c) => c.id === selected) ??
    candidates.find((c) => c.state === 'pending') ?? candidates[0]
  const hasFocusCandidate = focusCandidate !== undefined && item?.id === focusCandidate
  const canApprove = Boolean(item?.is_owner)
  const isFeedback = item?.extraction.signal === 'user_feedback'

  useEffect(() => {
    if (hasFocusCandidate) document.getElementById('rule-review-heading')?.focus()
  }, [hasFocusCandidate])

  async function load() {
    const c = await api.getReviewCandidates(actor, workspace)
    setCandidates(c.candidates)
  }

  async function openFeishuCandidate(candidate: number) {
    await load()
    setSelected(candidate)
    document.getElementById('rule-review-heading')?.focus()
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
        void api.getReviewCandidates(actor, workspace).then(({ candidates }) => {
          if (live) setCandidates(candidates)
        }).catch(() => {})
      }
    }, 10000)
    return () => { live = false; window.clearInterval(timer) }
  }, [actor, workspace])

  async function stage(e: FormEvent) {
    e.preventDefault()
    if (busy) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const { result } = inputTab === 'sample' && sample
        ? await api.stageSample({ actor, workspace, sample_name: sample.name })
        : await api.stageSource({ actor, workspace, filename, content: source })
      ensureStatus(result, 'imported')
      const ids = result.candidates as number[]
      if (ids.length) setSelected(ids[0])
      setNotice(ids.length ? '已导入 ' + ids.length + ' 条候选。请核对原文和适用规则。' : '材料中没有抽取到可复核候选。')
      await load()
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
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

  return <section className="page shell-width">
    <PageHeading title="审核发布">核对原始材料，由项目负责人确认新规则和生效日期。<span className="sr-only">当前项目 {meta.spaces[workspace]?.name}</span></PageHeading>
    {error && <p className="notice danger" role="alert">{error}</p>}
    {notice && <p className="notice success" role="status">{notice}</p>}
    {!allowed && <p className="notice warning"><LockKeyhole size={15} /> 当前身份没有该项目的操作权限。</p>}
    {allowed && <FeishuChanges actor={actor} workspace={workspace}
      focusChange={focusChange} actors={meta.actors}
      canBind={Boolean(info?.owner.includes(workspace))} onCandidate={openFeishuCandidate} />}
    <div className="review-grid">
      <section className="panel">
        <div className="panel-heading"><h2><FileUp size={17} />原始材料</h2></div>
        <form className="panel-body form-stack" onSubmit={stage}>
          <div className="segmented">
            <button type="button" aria-pressed={inputTab === 'sample'} onClick={() => setInputTab('sample')}>内置样例</button>
            <button type="button" aria-pressed={inputTab === 'manual'} onClick={() => setInputTab('manual')}>上传或粘贴</button>
          </div>
          {inputTab === 'sample' ? <>
            <label>样例材料<select value={sample?.name ?? ''} onChange={(e) => { setSampleId(e.target.value); setSelectedClaim(0) }}>
              {samples.map((s) => <option key={s.name}>{s.name}</option>)}</select></label>
            {sample && <><div className="chip-row">
              {sample.claims.map((claim, i) => <button className="pill-button" type="button" key={claim.ref}
                aria-pressed={selectedClaim === i} onClick={() => setSelectedClaim(i)}>{signalLabel(claim.signal)} {i + 1}</button>)}
            </div><DocumentExcerpt text={sample.content} start={sample.claims[selectedClaim]?.start}
              end={sample.claims[selectedClaim]?.end} quote={sample.claims[selectedClaim]?.quote} /></>}
          </> : <>
            <label>上传 TXT 或 Markdown<input type="file" accept=".txt,.md,text/plain,text/markdown" onChange={async (e) => {
              const f = e.target.files?.[0]
              if (!f) return
              if (f.size > 512 * 1024) { setError('材料大小不能超过 512 KiB。'); return }
              try { setSource(new TextDecoder('utf-8', { fatal: true }).decode(await f.arrayBuffer())); setFilename(f.name); setError('') }
              catch { setError('请上传有效的 UTF-8 文本。') }
            }} /></label>
            <label>文件名<input value={filename} onChange={(e) => setFilename(e.target.value)} required /></label>
            <label>原始材料<textarea rows={8} value={source} onChange={(e) => setSource(e.target.value)} required /></label>
            {!meta.has_api_key && <p className="notice info">自定义材料抽取需要先配置 DeepSeek。</p>}
          </>}
          <div className="actions"><button className="button primary" disabled={busy || !allowed ||
            (inputTab === 'sample' ? !sample : !source.trim() || !meta.has_api_key)}>
            {busy ? '正在处理' : inputTab === 'sample' ? '导入样例候选' : '抽取并导入候选'}<ArrowRight size={15} />
          </button></div>
        </form>
      </section>

      <section className="panel">
        <div className="panel-heading"><h2 id="rule-review-heading" tabIndex={-1}><Scale size={17} />待核对的规则</h2><span className="muted">{candidates.length} 条</span></div>
        <div className="panel-body form-stack">
          {loading ? <p className="muted">正在加载…</p> : !item ? <p className="notice neutral">导入材料后，此处会出现待复核候选。</p> : <>
            <label>审核候选<select value={item.id} onChange={(e) => setSelected(Number(e.target.value))}>
              {candidates.map((c) => <option key={c.id} value={c.id}>#{c.id} · {c.source} · {states[c.state]}</option>)}
            </select></label>
            <div className="chip-row"><span className={'badge ' + (item.state === 'pending' ? 'warning' : 'success')}>{states[item.state]}</span>
              <span className="badge neutral">{isFeedback ? '用户反馈' : signalLabel(item.extraction.signal)}</span></div>
            {!canApprove && <p className="notice warning"><LockKeyhole size={15} /> 由项目负责人 {ownerName} 核准和发布。</p>}
            <div className="review-detail">
              <div className="form-stack"><h3>候选原文</h3><DocumentExcerpt text={item.full_text} quote={item.quote}
                start={item.start_offset} end={item.end_offset} /></div>
              {isFeedback ? <div className="form-stack">
                <p><strong>原问题</strong> {item.extraction.question}</p>
                <p><strong>依据来源</strong> {item.extraction.evidence}</p>
                <p><strong>依据核验</strong> {item.extraction.verification?.status === 'supported' ? '找到支持材料'
                  : item.extraction.verification?.status === 'conflicting' ? '找到冲突材料' : '待人工核实'} · {item.extraction.verification?.text}</p>
                <p><strong>{item.approval ? '核准口径' : '待核准口径'}</strong> {item.approval?.body ?? item.extraction.suggested_rule}</p>
                {item.regression && <p className="notice success">原题自动复验通过 · {item.regression.answer}</p>}
                {canApprove && item.state === 'pending' && <div className="actions">
                  <button className="button outline" disabled={busy} onClick={() => void decideFeedback('reject')}>驳回</button>
                  <button className="button primary" disabled={busy} onClick={() => void decideFeedback('approve')}>核准更新</button>
                </div>}
                {canApprove && item.state === 'pending' && <details>
                  <summary>编辑核准口径与生效时间</summary>
                  <ReviewForm key={item.id + ':' + item.revision} candidate={item} actor={actor} canApprove={canApprove}
                    onDone={async () => { setNotice('条款已核准，可发布并自动复验。'); await load() }} />
                </details>}
              </div> : <ReviewForm key={item.id + ':' + item.revision} candidate={item} actor={actor} canApprove={canApprove}
                onDone={async () => { setNotice('条款已核准，可核对替代关系后发布。'); await load() }} />}
            </div>
            {(item.state === 'approved' || item.state === 'published') && <div className="notice info split">
              <span>{item.state === 'published' ? item.published_ref + ' · ' : '审核版本 ' + item.revision + ' · '}
                {item.approval?.replaces ? (item.approval.operation === 'withdraw' ? '撤回 ' : '替代 ') + item.approval.replaces : '并行新增'}</span>
              {item.state === 'approved' ? <button className="button primary" disabled={!canApprove || busy}
                onClick={() => setPublishConfirm(true)}>发布新快照</button>
                : <button className="button outline" onClick={() => setCompare(true)}>复验发布结果</button>}
            </div>}
          </>}
        </div>
      </section>
    </div>

    <section className="panel">
      <div className="panel-heading"><h2><TicketIcon size={17} />项目工单</h2><span className="muted">{tickets.filter((t) => t.status === 'open').length} 件待处理</span></div>
      <div className="panel-body ticket-list">
        {ticketError && <p className="notice danger" role="alert">{ticketError}</p>}
        {!ticketError && !tickets.length && <p className="muted">当前项目暂无工单。</p>}
        {tickets.map((t) => <article key={t.id} className="ticket-row">
          <div className="form-stack">
            <div className="chip-row"><code>#{t.id}</code><span className={'badge ' + (t.status === 'open' ? 'warning' : 'success')}>
              {t.status === 'open' ? '待处理' : t.status === 'dismissed' ? '原规则已核对' : '已处理'}</span>
              <span>{({ confirm: '规则冲突', supplement: '补证请求', change_request: '规则变更', outdated: '答案过时反馈' } as Record<string, string>)[t.kind] ?? t.kind}</span>
            </div><p>{t.proposal}</p>
            {t.evidence?.map((entry) => <details key={entry.ref} className="settings-details">
              <summary>{entry.title} · {entry.ref}</summary><p>{entry.body}</p>
            </details>)}
            {t.reports?.map((report) => <div key={report.run_id}>
              <small className="muted">{report.reporter} · {timestamp(clockInput(report.reported_at))}（北京时间）</small>
              <p className="feedback-note">{report.note}</p>
            </div>)}
            <div className="chip-row muted"><span>负责人 {t.owner}</span>
              {t.report_count !== undefined && <span>{t.report_count} 次反馈</span>}
              {t.evidence_refs.map((ref) => <code key={ref}>{ref}</code>)}
              {t.run_ids.map((id) => <code key={id} title={id}>运行 {id.slice(0, 8)}</code>)}</div>
          </div>
          {t.is_owner && t.status === 'open' && <div className="form-stack">
            {(t.kind === 'change_request' || t.kind === 'outdated') && meta.available_releases.includes('R1') &&
              <button className="button outline" disabled={busy} onClick={() => setTicketConfirm(t)}>核对 R1 签发单</button>}
            {t.kind === 'outdated' && <button className="button outline" disabled={busy}
              onClick={() => void dismissFeedback(t)}>原规则无误</button>}
          </div>}
        </article>)}
      </div>
    </section>

    {publishConfirm && item && <Dialog title="确认发布新快照" onClose={() => { if (!busy) setPublishConfirm(false) }}>
      <div className="form-stack">
        <p>{item.approval?.body}</p><p>生效时间 <code>{timestamp(item.approval?.effective_from)}</code></p>
        {item.approval?.replaces && <p>替代条款 <code>{item.approval.replaces}</code></p>}
        {error && <p className="notice danger" role="alert">{error}</p>}
        <div className="actions"><button className="button primary" disabled={busy} onClick={publish}>
          {busy ? '正在发布' : '确认发布'}</button></div>
      </div>
    </Dialog>}
    {ticketConfirm && <Dialog title={'发布签发单 R1 · 工单 #' + ticketConfirm.id} onClose={() => { if (!busy) setTicketConfirm(undefined) }}>
      <div className="form-stack"><p>{ticketConfirm.proposal}</p>
        <p className="muted">后端会核对 R1 签发单是否包含对应规则变更。</p>
        {error && <p className="notice danger" role="alert">{error}</p>}
        <div className="actions"><button className="button primary" disabled={busy} onClick={publishTicket}>确认发布 R1</button></div></div>
    </Dialog>}
    {compare && item?.state === 'published' &&
      <ComparePublication item={item} meta={meta} actor={actor} mode={mode} onClose={() => setCompare(false)} />}
  </section>
}
