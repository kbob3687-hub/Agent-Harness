import { useEffect, useState } from 'react'
import { ArrowRight, CalendarClock, GitBranch, LockKeyhole, Search } from 'lucide-react'
import { api } from '../api'
import type { GovernanceHealth, KnowledgeItem, MetaResponse } from '../types'
import type { GovernanceSection } from './ReviewWorkbench'
import { PageHeading } from './WorkbenchUi'
import { errorMessage, families, timestamp } from '../workbench'

const ruleStates: Record<KnowledgeItem['state'], [string, string]> = {
  active: ['当前生效', 'success'],
  superseded: ['已被替代', 'neutral'],
  upcoming: ['尚未生效', 'info'],
  expired: ['已到期', 'neutral'],
  proposal: ['未核准参考', 'warning'],
  withdrawn: ['已撤回', 'neutral'],
}

export function RuleTimeline({
  actor,
  workspace,
  asOf,
  release,
  meta,
  onWorkspaceChange,
  onActorChange,
  onGoToGovernance,
  onAskRule,
}: {
  actor: string
  workspace: string
  asOf: string
  release: string
  meta: MetaResponse
  onWorkspaceChange: (id: string) => void
  onActorChange: (id: string) => void
  onGoToGovernance: (section: GovernanceSection) => void
  onAskRule: (question: string) => void
}) {
  const [viewMode, setViewMode] = useState<'active' | 'history'>('active')
  const [layer, setLayer] = useState<'all' | 'project' | 'team'>('all')
  const [filter, setFilter] = useState('')
  const [keyword, setKeyword] = useState('')
  const [loaded, setLoaded] = useState<{ key: string; items: KnowledgeItem[]; snapshot: string; error?: string }>()
  const [healthState, setHealthState] = useState<{ key: string; data?: GovernanceHealth }>()
  const key = JSON.stringify([actor, workspace, asOf, release])
  const allowed = meta.actors[actor]?.member.includes(workspace)
  const spaceName = meta.spaces[workspace]?.name ?? workspace

  useEffect(() => {
    let live = true
    if (asOf && allowed) {
      void api.getKnowledge(actor, asOf, release || null, workspace)
        .then((r) => { if (live) setLoaded({ key, items: r.items, snapshot: r.release.name }) })
        .catch((err) => { if (live) setLoaded({ key, items: [], snapshot: '', error: errorMessage(err) }) })
      void api.getGovernanceHealth(actor, workspace, asOf, release || null)
        .then((data) => { if (live) setHealthState({ key, data }) })
        .catch(() => { if (live) setHealthState({ key }) })
    }
    return () => { live = false }
  }, [actor, workspace, asOf, release, key, allowed])

  const ready = loaded?.key === key ? loaded : undefined
  const health = healthState?.key === key ? healthState.data : undefined
  const allItems = ready?.items ?? []
  const activeCount = allItems.filter((rule) => rule.state === 'active').length
  const scopedByViewAndLayer = allItems.filter((rule) => {
    if (viewMode === 'active' && rule.state !== 'active') return false
    if (layer === 'team') return rule.space === 'team'
    if (layer === 'project') return rule.space === workspace
    return true
  })
  const search = keyword.trim().toLowerCase()
  const visibleItems = scopedByViewAndLayer.filter((rule) => {
    if (!search) return true
    const familyLabel = families[rule.family] ?? ''
    const amountText = rule.amount !== null ? String(rule.amount) : ''
    return (
      rule.title.toLowerCase().includes(search) ||
      rule.body.toLowerCase().includes(search) ||
      rule.ref.toLowerCase().includes(search) ||
      rule.family.toLowerCase().includes(search) ||
      familyLabel.toLowerCase().includes(search) ||
      amountText.includes(search)
    )
  })

  const groups = new Map<string, KnowledgeItem[]>()
  for (const rule of visibleItems) {
    const group = groups.get(rule.family) ?? []
    group.push(rule)
    groups.set(rule.family, group)
  }
  const options = [...new Set(scopedByViewAndLayer.map((rule) => rule.family))]
  const selected = options.includes(filter) ? filter : ''
  const shownFamilies = [...groups.keys()].filter((id) => !selected || id === selected)

  const escalationRate = health && health.recent_runs.total > 0
    ? Math.round((health.recent_runs.escalated / health.recent_runs.total) * 100)
    : 0
  const readableSpaces = (meta.actors[actor]?.member ?? []).filter((id) => id !== workspace && Boolean(meta.spaces[id]))
  const ownerEntry = Object.entries(meta.actors).find(([, info]) => info.owner.includes(workspace))

  return (
    <section className="page shell-width">
      <PageHeading
        title="项目规则"
        aside={
          <div className="chip-row">
            {release && ready?.snapshot && <span className="badge info">历史快照 {ready.snapshot}</span>}
            <button type="button" className="button outline" onClick={() => onGoToGovernance('review')}>
              去审核 / 更新规则 <ArrowRight size={14} />
            </button>
          </div>
        }
      >
        查看「{spaceName}」当前正在生效的正式规则与历史演进，项目专属条款与团队通用底线一目了然。
      </PageHeading>

      {health && (
        <section className="health-strip" aria-label="知识健康巡检">
          <button
            type="button"
            className="health-card interactive"
            onClick={() => { setViewMode('active'); setLayer('all'); setFilter(''); setKeyword('') }}
          >
            <small>当前生效规则</small>
            <strong>{health.active_rules} 条</strong>
            <span>项目专属 {health.project_rules} · 团队通用 {health.team_rules}</span>
            <span className="health-hint">筛选生效中 →</span>
          </button>
          <button
            type="button"
            className="health-card interactive"
            onClick={() => onGoToGovernance('review')}
          >
            <small>待审核与到期提醒</small>
            <strong>{health.pending_candidates} 条待审</strong>
            <span>
              7 天内到期 {health.expiring_soon.length} 条
              {health.upcoming_rules > 0 && ` · 待生效 ${health.upcoming_rules}`}
            </span>
            <span className="health-hint">前往审核 →</span>
          </button>
          <button
            type="button"
            className="health-card interactive"
            onClick={() => onGoToGovernance('tickets')}
          >
            <small>待处理反馈与冲突</small>
            <strong>{health.open_tickets.total} 件</strong>
            <span>
              冲突 {health.open_tickets.conflict} · 补证 {health.open_tickets.supplement}
              {health.open_tickets.outdated > 0 && ` · 过时 ${health.open_tickets.outdated}`}
            </span>
            <span className="health-hint">查看工单 →</span>
          </button>
          <article className="health-card">
            <small>近期问答巡检</small>
            <strong>{health.recent_runs.total} 次问答</strong>
            <span>
              {health.recent_runs.total > 0
                ? `需人工确认 ${escalationRate}% · 其余均按规则直接答复`
                : '暂无近期问答记录'}
            </span>
          </article>
        </section>
      )}

      <section className="panel">
        <div className="panel-heading timeline-controls">
          <div className="chip-row">
            <div className="segmented" aria-label="查看范围">
              <button type="button" aria-pressed={viewMode === 'active'} onClick={() => setViewMode('active')}>
                仅看当前生效 ({ready ? activeCount : '…'})
              </button>
              <button type="button" aria-pressed={viewMode === 'history'} onClick={() => setViewMode('history')}>
                完整演进历史 ({ready ? allItems.length : '…'})
              </button>
            </div>
            <div className="segmented" aria-label="知识层级">
              {([['all', '全部规则'], ['project', '本项目专属'], ['team', '团队通用底线']] as const).map(([id, label]) => (
                <button key={id} type="button" aria-pressed={layer === id} onClick={() => setLayer(id)}>{label}</button>
              ))}
            </div>
          </div>
          <div className="chip-row">
            <label className="timeline-search">
              <Search size={14} aria-hidden />
              <input
                aria-label="搜索规则"
                placeholder="搜索标题、正文、金额或编号…"
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
              />
            </label>
            <label className="inline-label">
              事项
              <select value={selected} onChange={(e) => setFilter(e.target.value)}>
                <option value="">全部事项</option>
                {options.map((id) => <option key={id} value={id}>{families[id] ?? id}</option>)}
              </select>
            </label>
          </div>
        </div>

        <div className="panel-body form-stack">
          <div className="split">
            <p className="context-date">
              <CalendarClock size={16} />
              当前项目：{spaceName} · 查询日期：{timestamp(asOf).slice(0, 16)}
            </p>
            {viewMode === 'active' && (
              <span className="muted">
                默认只展示当前生效规则；想看旧版替换记录或参考草稿，请切到「完整演进历史」。
              </span>
            )}
          </div>

          {!asOf ? (
            <p className="notice warning">请选择业务时点。</p>
          ) : !allowed ? (
            <div className="notice warning form-stack">
              <p>
                当前身份「{meta.actors[actor]?.label ?? actor}」没有「{spaceName}」的查阅权限，因此无法显示该项目规则。
              </p>
              <div className="chip-row">
                {ownerEntry && (
                  <button type="button" className="button primary" onClick={() => onActorChange(ownerEntry[0])}>
                    切换为「{ownerEntry[1].label}」查看「{spaceName}」
                  </button>
                )}
                {readableSpaces.map((id) => (
                  <button key={id} type="button" className="button outline" onClick={() => onWorkspaceChange(id)}>
                    查看「{meta.spaces[id].name}」
                  </button>
                ))}
              </div>
            </div>
          ) : !ready ? (
            <p className="muted">正在读取规则…</p>
          ) : ready.error ? (
            <p className="notice danger" role="alert">{ready.error}</p>
          ) : !shownFamilies.length ? (
            <p className="muted">
              {search
                ? `没有找到包含“${keyword.trim()}”的规则，可清空搜索框或切到「完整演进历史」。`
                : viewMode === 'active'
                  ? '当前筛选下没有生效中的规则，可切换到「完整演进历史」或「全部规则」查看。'
                  : '当前筛选下没有可读条款。'}
            </p>
          ) : (
            shownFamilies.map((id) => {
              const sorted = [...(groups.get(id) ?? [])].sort((a, b) => {
                const x = a.win_starts ?? a.starts ?? a.recorded_on
                const y = b.win_starts ?? b.starts ?? b.recorded_on
                return x.localeCompare(y) || a.ref.localeCompare(b.ref)
              })
              return (
                <section className="timeline-family" key={id}>
                  <h2><GitBranch size={16} />{families[id] ?? id}</h2>
                  <ol className={viewMode === 'active' ? 'rule-grid' : 'rule-track'}>
                    {sorted.map((rule) => {
                      const [label, tone] = ruleStates[rule.state]
                      const askQuestion =
                        (rule.space === 'team' || workspace === 'team' ? '' : `${spaceName}的`) +
                        `${families[rule.family] ?? rule.title}现行规则是什么？`
                      return (
                        <li className={'rule-card ' + tone} key={rule.ref}>
                          <div className="split">
                            <h3>{rule.title}</h3>
                            <span className={'badge ' + tone}>{label}</span>
                          </div>
                          <div className="chip-row">
                            <span className={'badge ' + (rule.space === 'team' ? 'info' : 'neutral')}>
                              {rule.space === 'team' ? '团队通用底线' : '本项目专属'}
                            </span>
                            {rule.source_label && <span className="badge neutral">{rule.source_label}</span>}
                            {rule.visibility === 'allowlist' && (
                              <span className="badge warning">
                                <LockKeyhole size={11} aria-hidden />仅指定成员可见
                              </span>
                            )}
                          </div>
                          {rule.amount !== null && (
                            <div className="amount">
                              <strong>{rule.amount}</strong>
                              <span>元</span>
                            </div>
                          )}
                          <p>{rule.body}</p>
                          <div className="rule-dates">
                            {rule.state === 'proposal' ? (
                              <span>记录于 {rule.recorded_on}</span>
                            ) : (
                              <>
                                <span>生效于 {timestamp(rule.win_starts ?? rule.starts)}</span>
                                {rule.win_ends && <span>到期 {timestamp(rule.win_ends)}</span>}
                              </>
                            )}
                            {rule.replaces && (
                              <span className="arrow-label">
                                <ArrowRight size={13} />已替代旧规则 {rule.replaces}
                              </span>
                            )}
                          </div>
                          <div className="split">
                            <span className="muted mono">编号 {rule.ref} · {rule.release_name}</span>
                            <button type="button" className="text-link" onClick={() => onAskRule(askQuestion)}>
                              试问这条规则
                            </button>
                          </div>
                        </li>
                      )
                    })}
                  </ol>
                </section>
              )
            })
          )}
        </div>
      </section>
    </section>
  )
}
