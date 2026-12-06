import { useEffect, useState, type FormEvent } from 'react'
import { ExternalLink, FileDiff } from 'lucide-react'
import { api } from '../api'
import type { FeishuChange, FeishuFeed, MetaResponse } from '../types'
import { clockInput, errorMessage, timestamp } from '../workbench'

const kinds = { added: '新增段落', modified: '修改段落', deleted: '删除段落' }
const kindTones = { added: 'success', modified: 'info', deleted: 'danger' }
const reviewStates = { pending: '已送审', approved: '已核准', published: '已发布', rejected: '已驳回' }

function changedText(original: string, other: string) {
  const a = Array.from(original)
  const b = Array.from(other)
  let start = 0
  const shortest = Math.min(a.length, b.length)
  while (start < shortest && a[start] === b[start]) start++
  let suffix = 0
  while (suffix < shortest - start && a[a.length - 1 - suffix] === b[b.length - 1 - suffix]) suffix++
  return (
    <>
      {a.slice(0, start).join('')}
      <mark>{a.slice(start, a.length - suffix).join('')}</mark>
      {a.slice(a.length - suffix).join('')}
    </>
  )
}

function ParagraphDiff({ change }: { change: FeishuChange }) {
  const { before, after } = change
  return (
    <div className="feishu-diff">
      {before !== null && (
        <div className="diff-before">
          <h4>变更前</h4>
          <p>{changedText(before, after ?? '')}</p>
        </div>
      )}
      {after !== null && (
        <div className="diff-after">
          <h4>变更后</h4>
          <p>{changedText(after, before ?? '')}</p>
        </div>
      )}
    </div>
  )
}

export function FeishuChanges({ actor, workspace, canBind, onCandidate, focusChange, actors }: {
  actor: string
  workspace: string
  canBind: boolean
  onCandidate: (candidate: number) => Promise<void>
  focusChange?: number
  actors: MetaResponse['actors']
}) {
  const [feed, setFeed] = useState<FeishuFeed>()
  const [seenChange, setSeenChange] = useState<number>()
  const [url, setUrl] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [busy, setBusy] = useState(false)
  const [readError, setReadError] = useState('')
  const [actionError, setActionError] = useState('')
  const [notice, setNotice] = useState('')
  const newest = feed?.changes[0]?.id ?? 0
  const hasNewChange = seenChange !== undefined && newest !== seenChange && newest !== 0
  const focused = feed?.changes.find((change) => change.id === focusChange)?.id

  useEffect(() => {
    let active = true
    let loading = false
    async function load() {
      if (loading || document.hidden) return
      loading = true
      try {
        const next = await api.getFeishuChanges(actor, workspace, focusChange)
        if (active) {
          setFeed(next)
          setSeenChange((prior) => prior ?? next.changes[0]?.id ?? 0)
          setReadError('')
        }
      } catch (error) {
        if (active) setReadError(errorMessage(error))
      } finally { loading = false }
    }
    void load()
    const timer = window.setInterval(() => void load(), 3000)
    document.addEventListener('visibilitychange', load)
    return () => {
      active = false
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', load)
    }
  }, [actor, workspace, refresh, focusChange])

  useEffect(() => {
    if (focused === undefined) return
    const change = document.getElementById(`feishu-change-${focused}`)
    change?.scrollIntoView({ block: 'start' })
    change?.focus({ preventScroll: true })
  }, [focused])

  async function bindDocument(event: FormEvent) {
    event.preventDefault()
    if (busy || !url.trim()) return
    setBusy(true)
    setActionError('')
    setNotice('')
    try {
      const result = await api.bindFeishuDocument(actor, workspace, url.trim())
      setNotice(`已绑定《${result.title}》，${result.indexed_blocks} 段原文可检索。` +
        (result.subscribed ? `从飞书版本 ${result.revision} 开始记录变更。` : '变更订阅未成功，可重新绑定重试。'))
      setUrl('')
    } catch (error) { setActionError(errorMessage(error)) }
    finally { setBusy(false); setRefresh((value) => value + 1) }
  }

  async function stage(change: FeishuChange) {
    if (busy) return
    setBusy(true)
    setActionError('')
    setNotice('')
    try {
      const existing = change.review[0]?.candidate
      const candidate = existing ?? (await api.stageFeishuChange(actor, workspace, change.id)).result.candidates[0]
      if (candidate === undefined) throw new Error('未生成审核候选，请重试。')
      await onCandidate(candidate)
    } catch (error) { setActionError(errorMessage(error)) }
    finally { setBusy(false); setRefresh((value) => value + 1) }
  }

  return (
    <section className="panel feishu-panel" aria-labelledby="feishu-heading">
      <div className="panel-heading">
        <h2 id="feishu-heading"><FileDiff size={17} />飞书文档变更</h2>
        {focusChange !== undefined ? (
          <a className="text-link" href={'?' + new URLSearchParams({ tab: 'governance', workspace })}>
            查看全部变更
          </a>
        ) : (
          <span className="muted" role="status">
            {hasNewChange ? '收到新变更' : feed?.pending_events ? '正在读取新版文档…' : feed?.documents.length ? '每 3 秒刷新' : ''}
          </span>
        )}
      </div>
      <div className="panel-body form-stack">
        {canBind && (
          <form className="feishu-bind" onSubmit={(event) => void bindDocument(event)}>
            <label>
              飞书文档链接
              <input
                type="url"
                placeholder="https://…feishu.cn/docx/…"
                value={url}
                onChange={(event) => setUrl(event.target.value)}
                required
                maxLength={2048}
              />
            </label>
            <button type="submit" className="button outline" disabled={busy || !url.trim()}>绑定文档</button>
          </form>
        )}
        {actionError && <p className="notice danger" role="alert">{actionError}</p>}
        {notice && <p className="notice success" role="status">{notice}</p>}
        {readError && <p className="notice warning" role="alert">暂时无法刷新飞书变更。{readError}</p>}
        {Boolean(feed?.documents.length) && (
          <ul className="feishu-docs" aria-label="项目飞书文档">
            {feed?.documents.map((doc) => (
              <li key={doc.id}>
                <a href={doc.url} target="_blank" rel="noreferrer">
                  {doc.title} <ExternalLink size={14} aria-hidden />
                </a>
                <span className="muted tabular">版本 {doc.revision}</span>
              </li>
            ))}
          </ul>
        )}
        {feed && !feed.changes.length && (
          <p className="muted">
            {focusChange !== undefined
              ? '当前项目中找不到这条可读变更。'
              : feed.pending_events
                ? '正在计算段落差异。'
                : feed.documents.length
                  ? '保存飞书文档的修改后，变更会出现在这里。'
                  : '当前项目还没有绑定飞书文档。'}
          </p>
        )}
        {feed?.changes.map((change, index) => (
          <article
            key={change.id}
            id={`feishu-change-${change.id}`}
            tabIndex={change.id === focusChange ? -1 : undefined}
            className={'feishu-change' + (index === 0 && hasNewChange ? ' feishu-new' : '')}
          >
            <header>
              <div>
                <h3>{change.title}</h3>
                <p className="muted tabular">
                  版本 {change.from_revision} → {change.to_revision} · {timestamp(clockInput(change.to_observed))}
                </p>
              </div>
              <span className={'status-label ' + kindTones[change.kind]}>
                {kinds[change.kind]}
              </span>
            </header>
            <ParagraphDiff change={change} />
            {change.id === focusChange && change.review.map((review) => {
              const reviewer = review.published_by ?? review.approved_by
              return (
                <p key={review.candidate} className="muted tabular">
                  {reviewStates[review.state]} · 候选 #{review.candidate}
                  {reviewer ? ` · ${actors[reviewer]?.label ?? reviewer}` : ''}
                  {review.effective_from ? ` · 生效于 ${timestamp(clockInput(review.effective_from))}` : ''}
                </p>
              )
            })}
            <footer>
              <p className="muted">
                {change.operators.length > 0
                  ? `飞书通知中的操作者：${change.operators.map((op) => op.display).join('、')} · 段落归属待确认`
                  : '段落修改人待确认'}
              </p>
              {Boolean(change.after?.trim()) && (
                <button type="button" className="button outline" disabled={busy} onClick={() => void stage(change)}>
                  {change.review.length ? `${reviewStates[change.review[0].state]}，查看候选` : '送审此段'}
                </button>
              )}
            </footer>
          </article>
        ))}
      </div>
    </section>
  )
}
