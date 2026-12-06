import { useEffect, useState, type FormEvent } from 'react'
import { Play } from 'lucide-react'
import { api } from '../api'
import type { CompareResultItem, EvalSummaryResponse, MetaResponse } from '../types'
import { blindModes, clockInput, errorMessage, modeNames } from '../workbench'
import { BlindArchive, SupportingArchives } from './EvalArchive'
import './EvalWorkbench.css'

const modes = ['bare', 'rag', 'flat_rag', 'scoped_rag', 'scoped_bm25', 'hybrid', 'auto', 'template'] as const

export function EvalWorkbench({ actor, workspace, asOf, release, meta }: {
  actor: string; workspace: string; asOf: string; release: string; meta: MetaResponse | null;
}) {
  const [loaded, setLoaded] = useState<EvalSummaryResponse>()
  const [loadError, setLoadError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [runError, setRunError] = useState('')
  const [draft, setDraft] = useState<string>()
  const [selected, setSelected] = useState<string[]>()
  const [run, setRun] = useState<{ context: string; question: string; results: CompareResultItem[] }>()
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let live = true
    void api.getEvalSummary().then((summary) => { if (live) setLoaded(summary) })
      .catch((err) => { if (live) setLoadError(errorMessage(err)) })
    return () => { live = false }
  }, [attempt])

  const hasKey = meta?.has_api_key
  const project = meta?.spaces[workspace]?.name ?? workspace
  const actorName = meta?.actors[actor]?.label ?? actor
  const example = meta?.presets.find((item) => item.id === 'kit_rule_switch' && item.workspace === workspace)
    ?? meta?.presets.find((item) => item.workspace === workspace)
  const question = draft ?? example?.question ?? ''
  const context = [project, actorName, clockInput(asOf).replace('T', ' ') + '（北京时间）', release || '最新发布'].join(' · ')
  const available = (selected ?? (hasKey ? [...blindModes] : ['template'])).filter((mode) => hasKey || mode === 'template')

  async function compare(e: FormEvent) {
    e.preventDefault()
    if (busy || !meta || !asOf || !question.trim() || !available.length) return
    setBusy(true)
    setRunError('')
    setRun(undefined)
    try {
      const r = await api.runCompare({
        actor,
        workspace,
        as_of: asOf,
        release: release || null,
        question: question.trim(),
        modes: available,
      })
      setRun({ context, question: question.trim(), results: r.comparisons })
    } catch (err) { setRunError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  return (
    <section className="eval-page shell-width">
      <BlindArchive
        archive={loaded?.blind_eval}
        synonym={loaded?.synonym_ablation}
        loaded={Boolean(loaded)}
        error={loadError}
        onRetry={() => { setLoadError(''); setAttempt((value) => value + 1) }}
      />
      {loaded && <SupportingArchives archive={loaded} />}

      <section className="eval-section" id="eval-live" aria-labelledby="eval-live-title">
        <header className="eval-section-heading">
          <div>
            <h2 id="eval-live-title">实时同题对照</h2>
            <p>用当前查询条件运行同一个问题，查看回答、引用和执行轨迹。</p>
          </div>
        </header>
        <form className="eval-live-form form-stack" onSubmit={compare} aria-busy={busy}>
          {meta && <p className="eval-live-context tabular">{context}</p>}
          <label>
            业务问题
            <input
              value={question}
              onChange={(e) => setDraft(e.target.value)}
              placeholder="输入要对照的问题"
              required
              disabled={busy}
            />
          </label>
          <fieldset className="eval-live-modes">
            <legend>回答方案</legend>
            {modes.map((mode) => (
              <label className="check-label" key={mode}>
                <input
                  type="checkbox"
                  checked={available.includes(mode)}
                  disabled={!meta || busy || (!hasKey && mode !== 'template')}
                  onChange={(e) => setSelected(e.target.checked
                    ? modes.filter((item) => item === mode || available.includes(item))
                    : available.filter((item) => item !== mode))}
                />
                {modeNames[mode]}
              </label>
            ))}
          </fieldset>
          <div className="split">
            <span className="muted">
              {!meta
                ? '等待工作台连接'
                : !hasKey
                  ? '离线模板可直接运行。模型对照需要在设置中配置 DeepSeek。'
                  : ''}
            </span>
            <button
              type="submit"
              className="button primary eval-run-button"
              disabled={!meta || busy || !question.trim() || !asOf || !available.length}
            >
              <Play size={16} />{busy ? '正在运行' : '运行对照'}
            </button>
          </div>
          {runError && <p className="notice danger" role="alert">{runError}</p>}
        </form>

        {run && (
          <div className="eval-run-results" aria-live="polite">
            <h3>{run.question}</h3>
            <p className="eval-live-context tabular">{run.context}</p>
            <div className="compare-grid">
              {run.results.map((r) => {
                const duration = r.events?.at(-1)?.elapsed_ms
                const tokenCounts = r.events?.filter((e) => e.step === 'model_output')
                  .map((e) => (e.usage as { total_tokens?: number } | null)?.total_tokens)
                  .filter((count): count is number => typeof count === 'number') ?? []
                const validation = r.events?.filter((e) => e.step === 'model_validation').at(-1)
                return (
                  <article className="evidence-meta form-stack" key={r.mode}>
                    <h3>{modeNames[r.mode] ?? r.mode}</h3>
                    {r.error ? (
                      <p className="notice danger">{r.error}</p>
                    ) : (
                      <>
                        <p>{r.result?.answer ?? r.result?.status}</p>
                        <dl className="tabular">
                          <dt>耗时</dt><dd>{typeof duration === 'number' ? duration.toFixed(1) + 'ms' : '-'}</dd>
                          <dt>Token</dt><dd>{tokenCounts.length ? tokenCounts.reduce((a, b) => a + b, 0) : '-'}</dd>
                          <dt>实际送模</dt><dd>{r.model_scope ? r.model_scope.sent + ' 条证据' : '-'}</dd>
                          {!!r.model_scope?.calls && (
                            <>
                              <dt>读权越界 / 跨项目</dt>
                              <dd>{r.model_scope.unreadable} / {r.model_scope.outside_project ?? '-'}</dd>
                            </>
                          )}
                          <dt>引用</dt><dd>{r.result?.citations?.join(' / ') || '-'}</dd>
                          <dt>生成校验</dt><dd>{String(validation?.decision ?? '-')}</dd>
                        </dl>
                        <details className="trace-item">
                          <summary>执行轨迹 · {r.run_id?.slice(0, 8)}</summary>
                          <pre>{JSON.stringify(r.events, null, 2)}</pre>
                        </details>
                      </>
                    )}
                  </article>
                )
              })}
            </div>
          </div>
        )}
      </section>
    </section>
  )
}
