import { useEffect, useState } from 'react'
import { ArrowRight, CalendarClock, GitBranch } from 'lucide-react'
import { api } from '../api'
import type { KnowledgeItem, MetaResponse } from '../types'
import { PageHeading } from './WorkbenchUi'
import { errorMessage, families, timestamp } from '../workbench'

const ruleStates: Record<KnowledgeItem['state'], [string, string]> = {
  active: ['当前生效', 'success'], superseded: ['已被替代', 'neutral'],
  upcoming: ['尚未生效', 'info'], expired: ['已到期', 'neutral'], proposal: ['参考记录', 'warning'],
  withdrawn: ['已撤回', 'neutral'],
}

export function RuleTimeline({ actor, workspace, asOf, release, meta, onWorkspaceChange }: {
  actor: string; workspace: string; asOf: string; release: string; meta: MetaResponse; onWorkspaceChange: (id: string) => void;
}) {
  const [filter, setFilter] = useState('')
  const [loaded, setLoaded] = useState<{ key: string; items: KnowledgeItem[]; snapshot: string; error?: string }>()
  const key = JSON.stringify([actor, workspace, asOf, release])
  useEffect(() => {
    let live = true
    if (asOf) void api.getKnowledge(actor, asOf, release || null, workspace)
      .then((r) => { if (live) setLoaded({ key, items: r.items, snapshot: r.release.name }) })
      .catch((err) => { if (live) setLoaded({ key, items: [], snapshot: '', error: errorMessage(err) }) })
    return () => { live = false }
  }, [actor, workspace, asOf, release, key])

  const ready = loaded?.key === key ? loaded : undefined
  const inScope = ready?.items ?? []
  const groups = new Map<string, KnowledgeItem[]>()
  for (const rule of inScope) {
    const group = groups.get(rule.family) ?? []
    group.push(rule)
    groups.set(rule.family, group)
  }
  const options = [...groups.keys()]
  const allowed = meta.actors[actor]?.member.includes(workspace)
  const selected = options.includes(filter) ? filter : ''
  return <section className="page shell-width">
    <PageHeading title="项目规则" aside={release && ready?.snapshot && <span className="badge info">历史版本 {ready.snapshot}</span>}>
      查阅当前执行的条款和历次变更。
    </PageHeading>
    <section className="panel">
      <div className="panel-heading timeline-controls">
        <div className="segmented">{Object.entries(meta.spaces).map(([id, info]) => (
          <button key={id} aria-pressed={workspace === id} onClick={() => { onWorkspaceChange(id); setFilter('') }}>{info.name}</button>
        ))}</div>
        <label className="inline-label">事项 <select value={selected} onChange={(e) => setFilter(e.target.value)}>
          <option value="">全部事项</option>
          {options.map((id) => <option key={id} value={id}>{families[id] ?? id}</option>)}</select></label>
      </div>
      <div className="panel-body form-stack">
        <p className="context-date"><CalendarClock size={16} />查询日期 {timestamp(asOf).slice(0, 19)}</p>
        {!asOf ? <p className="notice warning">请选择业务时点。</p>
          : !allowed ? <p className="notice warning">当前演示身份没有此项目的读权。</p>
          : !ready ? <p className="muted">正在读取规则…</p>
          : ready.error ? <p className="notice danger" role="alert">{ready.error}</p>
          : !options.length ? <p className="muted">当前快照没有可读条款。</p>
          : options.filter((id) => !selected || id === selected).map((id) => {
            const sorted = [...(groups.get(id) ?? [])].sort((a, b) => {
              const x = a.win_starts ?? a.starts ?? a.recorded_on
              const y = b.win_starts ?? b.starts ?? b.recorded_on
              return x.localeCompare(y) || a.ref.localeCompare(b.ref)
            })
            return <section className="timeline-family" key={id}>
              <h2><GitBranch size={16} />{families[id] ?? id}</h2>
              <ol className="rule-track">{sorted.map((rule) => {
                const [label, tone] = ruleStates[rule.state]
                return <li className={'rule-card ' + tone} key={rule.ref}>
                  <div className="split"><code>{rule.ref}</code><span className={'badge ' + tone}>{label}</span></div>
                  <h3>{rule.title}</h3>
                  {rule.amount !== null && <div className="amount"><strong>{rule.amount}</strong><span>元</span></div>}
                  <p>{rule.body}</p>
                  <div className="rule-dates mono">
                    {rule.state === 'proposal' ? <span>记录 {rule.recorded_on}</span>
                      : <><span>生效 {timestamp(rule.win_starts ?? rule.starts)}</span>
                        {rule.win_ends && <span>到期 {timestamp(rule.win_ends)}</span>}</>}
                  </div>
                  <div className="split"><span className="badge neutral">{rule.release_name}</span>
                    {rule.replaces && <span className="mono arrow-label"><ArrowRight size={14} />替代 {rule.replaces}</span>}</div>
                </li>
              })}</ol>
            </section>
          })}
      </div>
    </section>
  </section>
}
