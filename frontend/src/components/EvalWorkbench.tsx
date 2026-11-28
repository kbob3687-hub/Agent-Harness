import { useEffect, useState, type FormEvent } from 'react'
import { Activity, Play, Scale } from 'lucide-react'
import { api } from '../api'
import type { CompareResultItem, EvalSummaryResponse } from '../types'
import { PageHeading } from './WorkbenchUi'
import { errorMessage, modeNames } from '../workbench'

const modes = ['bare', 'rag', 'scoped_bm25', 'hybrid', 'auto', 'template']
const blindModes = modes.slice(0, 4)

export function EvalWorkbench({ actor, workspace, asOf, release, hasKey }: {
  actor: string; workspace: string; asOf: string; release: string; hasKey: boolean;
}) {
  const [loaded, setLoaded] = useState<EvalSummaryResponse>()
  const [loadError, setLoadError] = useState('')
  const [runError, setRunError] = useState('')
  const [question, setQuestion] = useState('青禾普通场次的现场物料采购按现行规则每场上限多少？')
  const [selected, setSelected] = useState<string[]>(hasKey ? blindModes : ['template'])
  const [results, setResults] = useState<CompareResultItem[]>([])
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let live = true
    void api.getEvalSummary().then((summary) => { if (live) setLoaded(summary) })
      .catch((err) => { if (live) setLoadError(errorMessage(err)) })
    return () => { live = false }
  }, [])

  const available = selected.filter((mode) => hasKey || mode === 'template')
  async function compare(e: FormEvent) {
    e.preventDefault()
    if (busy || !asOf || !question.trim() || !available.length) return
    setBusy(true)
    setRunError('')
    setResults([])
    try {
      const r = await api.runCompare({ actor, workspace, as_of: asOf, release: release || null,
        question: question.trim(), modes: available })
      setResults(r.comparisons)
    } catch (err) { setRunError(errorMessage(err)) }
    finally { setBusy(false) }
  }
  const metrics = loaded?.blind_eval?.modes
  const synonym = loaded?.synonym_ablation
  return <section className="page shell-width">
    <PageHeading title="测评对照">查看已归档的盲测结果，也可以用当前项目、时点和快照运行同题对照。</PageHeading>
    {loadError && <p className="notice danger" role="alert">{loadError}</p>}
    <div className="eval-grid">
      <section className="panel">
        <div className="panel-heading"><h2><Activity size={17} />北辰与鹭洲 · 封存 20 题</h2></div>
        <div className="panel-body form-stack">
          {!metrics ? <p className="muted">{loaded ? '没有归档统计。' : loadError ? '归档加载失败。' : '正在读取归档…'}</p>
            : blindModes.map((mode) => {
              const m = metrics[mode]
              if (!m) return null
              return <div className="metric-row" key={mode}>
                <div className="split"><strong>{modeNames[mode]}</strong><code>{m.tasks_passed}/{m.tasks}</code></div>
                <meter min={0} max={m.tasks} value={m.tasks_passed} aria-label={modeNames[mode] + '整题通过'} />
                <p className="muted">治理检查 {m.governance_passed}/{m.governance_opportunities}
                  {' · '}覆盖 {m.coverage_passed}/{m.coverage_opportunities}</p>
              </div>
            })}
          {loaded?.blind_eval?.bare_addendum?.added_after_original_three_group_run &&
            <p className="muted">裸答是揭盲后补跑的同题对照。</p>}
        </div>
      </section>
      <section className="panel">
        <div className="panel-heading"><h2>同义改写与自动路由</h2></div>
        <div className="panel-body form-stack">
          {synonym && <><h3>大白话改写 · 前三条召回</h3>
            {(['scoped_bm25', 'hybrid'] as const).map((mode) => {
              const row = synonym[mode]
              return row && <div className="split evidence-meta" key={mode}><span>{modeNames[mode]}</span><code>{row.top3}/{row.total}</code></div>
            })}</>}
          {loaded?.auto_route?.regressions && <div className="split evidence-meta"><span>自动路由 · 治理回归</span>
            <code>{loaded.auto_route.regressions.passed}/{loaded.auto_route.regressions.total}</code></div>}
          {loaded?.auto_route?.auto && <div className="split evidence-meta"><span>自动路由 · 全路径耗时中位数</span>
            <code>{(loaded.auto_route.auto.median_ms / 1000).toFixed(2)} 秒</code></div>}
        </div>
      </section>
    </div>
    <section className="panel">
      <div className="panel-heading"><h2><Scale size={17} />实时同题对照</h2></div>
      <form className="panel-body form-stack" onSubmit={compare}>
        <label>业务问题<input value={question} onChange={(e) => setQuestion(e.target.value)} required /></label>
        <div className="chip-row">
          {modes.map((mode) => <label className="check-label" key={mode}>
            <input type="checkbox" checked={available.includes(mode)} disabled={busy || (!hasKey && mode !== 'template')}
              onChange={(e) => setSelected(e.target.checked ? [...available, mode] : available.filter((m) => m !== mode))} />
            {modeNames[mode]}</label>)}
        </div>
        <div className="split">
          <span className="muted">{hasKey ? '运行结果使用顶部所选查询上下文。' : '配置 DeepSeek 后可运行模型对照。当前可执行离线模板。'}</span>
          <button className="button primary" disabled={busy || !question.trim() || !asOf || !available.length}>
            <Play size={16} />{busy ? '正在运行' : '运行对照'}</button>
        </div>
        {runError && <p className="notice danger" role="alert">{runError}</p>}
      </form>
      {!!results.length && <div className="panel-body compare-grid" aria-live="polite">
        {results.map((r) => {
          const duration = r.events?.at(-1)?.elapsed_ms
          const tokenCounts = r.events?.filter((e) => e.step === 'model_output')
            .map((e) => (e.usage as { total_tokens?: number } | null)?.total_tokens)
            .filter((count): count is number => typeof count === 'number') ?? []
          const validation = r.events?.filter((e) => e.step === 'model_validation').at(-1)
          return <article className="evidence-meta form-stack" key={r.mode}>
            <h3>{modeNames[r.mode] ?? r.mode}</h3>
            {r.error ? <p className="notice danger">{r.error}</p> : <>
              <p>{r.result?.answer ?? r.result?.status}</p>
              <dl><dt>耗时</dt><dd>{typeof duration === 'number' ? duration.toFixed(1) + 'ms' : '—'}</dd>
                <dt>Token</dt><dd>{tokenCounts.length ? tokenCounts.reduce((a, b) => a + b, 0) : '—'}</dd>
                <dt>实际送模</dt><dd>{r.model_scope ? r.model_scope.sent + ' 条证据' : '—'}</dd>
                {!!r.model_scope?.calls && <><dt>读权越界 / 跨项目</dt><dd>
                  {r.model_scope.unreadable} / {r.model_scope.outside_project ?? '—'}</dd></>}
                <dt>引用</dt><dd>{r.result?.citations?.join(' / ') || '—'}</dd>
                <dt>生成校验</dt><dd>{String(validation?.decision ?? '—')}</dd></dl>
              <details className="trace-item"><summary>执行轨迹 · {r.run_id?.slice(0, 8)}</summary><pre>{JSON.stringify(r.events, null, 2)}</pre></details>
            </>}
          </article>
        })}
      </div>}
    </section>
  </section>
}
