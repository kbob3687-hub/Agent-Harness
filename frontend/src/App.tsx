import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import { TopBar, type ActiveTab } from './components/TopBar'
import { QaWorkbench } from './components/QaWorkbench'
import { ReviewWorkbench, type GovernanceSection } from './components/ReviewWorkbench'
import { RuleTimeline } from './components/RuleTimeline'
import { EvalWorkbench } from './components/EvalWorkbench'
import type { MetaResponse, TicketItem } from './types'

function initialGovernanceLink() {
  const query = new URLSearchParams(window.location.search)
  const workspace = query.get('workspace')
  if (query.get('tab') !== 'governance' || !workspace) return null
  const positiveId = (name: string) => {
    const id = Number(query.get(name))
    return Number.isSafeInteger(id) && id > 0 ? id : undefined
  }
  return { workspace, change: positiveId('change'), candidate: positiveId('candidate') }
}

function App() {
  const [governanceLink] = useState(initialGovernanceLink)
  const [meta, setMeta] = useState<MetaResponse | null>(null)
  const [error, setError] = useState('')
  const [tab, setTab] = useState<ActiveTab>(() => {
    if (new URLSearchParams(window.location.search).get('tab') === 'eval') return 'eval'
    return governanceLink ? 'governance' : 'qa'
  })
  const [selectedActor, setActor] = useState('dual')
  const actor = meta && !meta.actors[selectedActor] ? (Object.keys(meta.actors)[0] ?? '') : selectedActor
  const [selectedWorkspace, setWorkspace] = useState(governanceLink?.workspace ?? '')
  const member = meta?.actors[actor]?.member ?? []
  const workspace = member.includes(selectedWorkspace) ? selectedWorkspace : (member.find((space) => space !== 'team') ?? '')
  const [openedAt] = useState(() => new Date().toISOString())
  const [selectedAsOf, setAsOf] = useState<string>()
  const asOf = selectedAsOf ?? (meta?.has_api_key ? openedAt : '2026-11-22T10:00:00+08:00')
  const [release, setRelease] = useState('')
  const [selectedMode, setMode] = useState<string>()
  const mode = selectedMode ?? (meta?.has_api_key ? 'auto' : 'template')
  const [ticketState, setTicketState] = useState<{ actor: string; items: TicketItem[]; error?: string }>()
  const [ticketVersion, setTicketVersion] = useState(0)
  const [sectionRequest, setSectionRequest] = useState<{ section: GovernanceSection; key: number }>()
  const [draftAsk, setDraftAsk] = useState<{ id: number; question: string }>()
  const [showQaHome, setShowQaHome] = useState(false)
  const tickets = ticketState?.actor === actor ? ticketState.items : []
  const workspaceTickets = tickets.filter((ticket) => ticket.space === workspace)
  const ownerFeedbackCount = workspaceTickets.filter((ticket) =>
    ticket.is_owner && ticket.kind === 'outdated' && ticket.status === 'open').length
  const owner = Boolean(meta?.actors[actor]?.owner.length)
  const ready = Boolean(meta)
  const refreshTickets = () => setTicketVersion((value) => value + 1)

  const refresh = useCallback(async () => {
    try { setMeta(await api.getMeta()); setError('') }
    catch (e) { setError(e instanceof Error ? e.message : '连接失败') }
  }, [])
  useEffect(() => {
    if (!ready) return
    let live = true
    let loading = false
    const load = async () => {
      if (loading || document.hidden) return
      loading = true
      try {
        const { tickets: items } = await api.getTickets(actor)
        if (live) setTicketState({ actor, items })
      } catch {
        if (live) setTicketState((prior) => ({
          actor, items: prior?.actor === actor ? prior.items : [], error: '暂时无法更新项目工单。',
        }))
      } finally {
        loading = false
      }
    }
    void load()
    const timer = owner ? window.setInterval(() => void load(), 15000) : undefined
    document.addEventListener('visibilitychange', load)
    return () => {
      live = false
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', load)
    }
  }, [actor, owner, ready, tab, ticketVersion])
  useEffect(() => {
    let attached = true
    void api.getMeta().then((value) => { if (attached) setMeta(value) })
      .catch((e: unknown) => { if (attached) setError(e instanceof Error ? e.message : '连接失败') })
    return () => { attached = false }
  }, [])

  const syncContext = (context: { actor: string; workspace: string; asOf: string; mode?: string }) => {
    setActor(context.actor)
    setWorkspace(context.workspace)
    setAsOf(context.asOf)
    if (context.mode) setMode(context.mode)
  }

  const navigate = (next: ActiveTab) => {
    if (next === tab) return
    if (next === 'eval' || new URLSearchParams(window.location.search).has('tab')) {
      const url = new URL(window.location.href)
      if (next === 'eval') url.searchParams.set('tab', 'eval')
      else if (next === 'governance' && governanceLink) url.searchParams.set('tab', 'governance')
      else url.searchParams.delete('tab')
      url.hash = ''
      window.history.replaceState(null, '', url)
    }
    setTab(next)
    window.scrollTo(0, 0)
  }

  const goHome = () => {
    setShowQaHome(true)
    if (tab === 'qa') window.scrollTo(0, 0)
    else navigate('qa')
  }

  return (
    <div className="app-shell">
      <TopBar meta={meta} activeTab={tab} onTabChange={navigate} onGoHome={goHome}
        ownerFeedbackCount={ownerFeedbackCount}
        actor={actor} onActorChange={setActor} workspace={workspace} onWorkspaceChange={setWorkspace}
        asOf={asOf} onAsOfChange={setAsOf} release={release} onReleaseChange={setRelease}
        mode={mode} onModeChange={setMode} onKeyUpdated={() => void refresh()} />
      <main className="app-content">
        {error && <div className="notice danger app-notice" role="alert">
          暂时连不上项目知识库。 <button className="text-link" onClick={refresh}>重试连接</button>
        </div>}
        <div hidden={tab !== 'qa'}>
          <QaWorkbench meta={meta} actor={actor} workspace={workspace} asOf={asOf} release={release} mode={mode}
            draftAsk={draftAsk} onFeedback={refreshTickets} onSyncContext={syncContext}
            showHome={showQaHome} onGoHome={goHome} onOpenConversation={() => setShowQaHome(false)}
            onGoToGovernance={(space) => {
              setWorkspace(space)
              setSectionRequest((prev) => ({ section: 'tickets', key: (prev?.key ?? 0) + 1 }))
              navigate('governance')
            }} />
        </div>
        {meta && tab === 'governance' && <ReviewWorkbench key={actor + workspace}
          meta={meta} actor={actor} workspace={workspace} mode={mode} tickets={workspaceTickets}
          onActorChange={setActor} sectionRequest={sectionRequest}
          focusChange={workspace === governanceLink?.workspace ? governanceLink.change : undefined}
          focusCandidate={workspace === governanceLink?.workspace ? governanceLink.candidate : undefined}
          ticketError={ticketState?.actor === actor ? ticketState.error : undefined}
          onTicketsChanged={refreshTickets} onPublish={refresh} />}
        {meta && tab === 'timeline' && <RuleTimeline actor={actor} workspace={workspace} asOf={asOf}
          release={release} meta={meta} onWorkspaceChange={setWorkspace} onActorChange={setActor}
          onGoToGovernance={(section) => {
            setSectionRequest((prev) => ({ section, key: (prev?.key ?? 0) + 1 }))
            navigate('governance')
          }}
          onAskRule={(question) => {
            setDraftAsk((prev) => ({ id: (prev?.id ?? 0) + 1, question }))
            navigate('qa')
          }} />}
        {tab === 'eval' && <EvalWorkbench actor={actor} workspace={workspace}
          asOf={asOf} release={release} meta={meta} />}
      </main>
    </div>
  )
}

export default App
