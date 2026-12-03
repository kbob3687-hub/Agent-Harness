import { useState } from 'react'
import { CalendarDays, ChartNoAxesColumnIncreasing, ChevronDown, Folder, Layers3, Settings2 } from 'lucide-react'
import type { MetaResponse } from '../types'
import { getSessionApiKey, setSessionApiKey } from '../api'
import { Dialog } from './WorkbenchUi'
import { chinaTime, clockInput, modeNames, queryDateLabel } from '../workbench'

export type ActiveTab = 'qa' | 'governance' | 'timeline' | 'eval'

interface TopBarProps {
  meta: MetaResponse | null
  activeTab: ActiveTab
  ownerFeedbackCount: number
  onTabChange: (tab: ActiveTab) => void
  actor: string
  onActorChange: (actor: string) => void
  workspace: string
  onWorkspaceChange: (workspace: string) => void
  asOf: string
  onAsOfChange: (asOf: string) => void
  release: string
  onReleaseChange: (release: string) => void
  mode: string
  onModeChange: (mode: string) => void
  onKeyUpdated: () => void
}

const tabs = [
  { id: 'qa', label: '问答' },
  { id: 'timeline', label: '项目规则' },
  { id: 'governance', label: '审核发布' },
  { id: 'eval', label: '评测看板' },
] as const

const demoDates = [
  { label: '基准快照', time: '2026-11-22T10:00:00+08:00', snapshot: 'R0' },
  { label: '新规生效前', time: '2026-11-29T09:29:59+08:00', snapshot: '' },
  { label: '新规生效时', time: '2026-11-29T09:30:00+08:00', snapshot: '' },
]

export function TopBar({
  meta, activeTab, ownerFeedbackCount, onTabChange, actor, onActorChange, workspace, onWorkspaceChange,
  asOf, onAsOfChange, release, onReleaseChange, mode, onModeChange, onKeyUpdated,
}: TopBarProps) {
  const [dialog, setDialog] = useState<'date' | 'settings' | null>(null)
  const [keyInput, setKeyInput] = useState('')
  const [date, setDate] = useState('')
  const spaces = meta?.spaces ?? {}

  return (
    <header className="workbench-header">
      <div className="header-main shell-width">
        <button className="brand" onClick={() => onTabChange('qa')} aria-label="项目知识库首页">
          <span className="brand-icon"><Layers3 size={20} aria-hidden /></span>
          <strong>项目知识库</strong>
        </button>
        <nav aria-label="主导航" className="workbench-nav">
          {tabs.map(({ id, label }) => <button key={id} aria-current={activeTab === id ? 'page' : undefined}
            onClick={() => onTabChange(id)}>{id === 'eval' && <ChartNoAxesColumnIncreasing size={15} aria-hidden />}{label}
            {id === 'governance' && ownerFeedbackCount > 0 && <span className="badge warning nav-feedback-count">
              <span className="sr-only">答案过时待核实 </span>{ownerFeedbackCount}
            </span>}
          </button>)}
        </nav>
        <div className="header-actions">
          <label className="project-select">
            <Folder size={16} aria-hidden />
            <select aria-label="当前项目" value={workspace} onChange={(e) => onWorkspaceChange(e.target.value)} disabled={!meta}>
              {!meta && <option value={workspace}>青禾</option>}
              {Object.entries(spaces).map(([id, info]) => {
                const readable = !meta || (meta.actors[actor]?.member ?? []).includes(id)
                return <option key={id} value={id} disabled={!readable}>
                  {info.name}{readable ? '' : '（无读权）'}
                </option>
              })}
            </select>
            <ChevronDown size={12} aria-hidden className="project-chevron" />
          </label>
          <button className="icon-button header-settings" aria-label="设置" title="设置"
            onClick={() => { setKeyInput(getSessionApiKey()); setDialog('settings') }}><Settings2 size={19} /></button>
        </div>
      </div>
      <div className="shell-width view-context">
        <span className="view-positioning">飞书群内零切换问答 · 工作台用于规则治理、回放与评测</span>
        <div className="view-pills">
          <button type="button" className="view-date"
            onClick={() => { setKeyInput(getSessionApiKey()); setDialog('settings') }}
            title="点击切换身份或回答模式">
            {meta?.actors[actor]?.label ?? actor} · {modeNames[mode] ?? mode}
          </button>
          <button type="button" className="view-date" aria-label={'查询日期 ' + queryDateLabel(asOf)}
            onClick={() => { setDate(clockInput(asOf)); setDialog('date') }}>
            <CalendarDays size={14} />{queryDateLabel(asOf)}<ChevronDown size={11} />
          </button>
          <span className="view-version">{release ? `历史版本 ${release}` : '最新生效快照'}</span>
        </div>
      </div>
      {dialog === 'date' && <Dialog title="按日期查询" onClose={() => setDialog(null)}>
        <form className="form-stack settings-form" onSubmit={(e) => {
          e.preventDefault()
          if (date) { onAsOfChange(chinaTime(date)); setDialog(null) }
        }}>
          <p>查看指定时刻有效的项目规定。</p>
          <label>日期和时间（北京时间）<input type="datetime-local" step="1" required
            value={date} onChange={(e) => setDate(e.target.value)} /></label>
          <div className="actions"><button className="button primary">应用日期</button></div>
        </form>
      </Dialog>}
      {dialog === 'settings' && <Dialog title="工作区设置" onClose={() => setDialog(null)}>
        <div className="form-stack settings-form">
          <div className="two-fields">
            <label>当前身份<select value={actor} onChange={(e) => onActorChange(e.target.value)} disabled={!meta}>
              {Object.entries(meta?.actors ?? {}).map(([id, info]) => <option key={id} value={id}>{info.label}</option>)}
            </select></label>
            <label>规则版本<select value={release} onChange={(e) => onReleaseChange(e.target.value)}>
              <option value="">最新发布</option>
              {meta?.releases.map((r) => <option key={r.name}>{r.name}</option>)}
            </select></label>
          </div>
          {meta?.actors[actor] && <p className="muted">可查阅 {meta.actors[actor].member.map((id) => spaces[id]?.name ?? id).join('、')}
            {meta.actors[actor].owner.length > 0 && '，可审核 ' + meta.actors[actor].owner.map((id) => spaces[id]?.name ?? id).join('、')}</p>}
          <details className="settings-details">
            <summary>模型与演示</summary>
            <form className="form-stack" onSubmit={(e) => {
              e.preventDefault(); setSessionApiKey(keyInput); onKeyUpdated(); setDialog(null)
            }}>
              <label>回答模式<select value={mode} onChange={(e) => onModeChange(e.target.value)}>
                {Object.entries(modeNames).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
              </select></label>
              <label>DeepSeek API Key<input type="password" autoComplete="off" value={keyInput}
                onChange={(e) => setKeyInput(e.target.value)} /></label>
              <p className="muted">密钥只在当前页面会话中使用。</p>
              <div className="actions"><button className="button outline">应用密钥</button></div>
            </form>
            <div className="demo-dates"><span>物料规则演示</span>
              {demoDates.map((item) => <button className="pill-button" key={item.label} onClick={() => {
                onAsOfChange(item.time); onReleaseChange(item.snapshot); setDialog(null)
              }}>{item.label}</button>)}
            </div>
          </details>
        </div>
      </Dialog>}
    </header>
  )
}
