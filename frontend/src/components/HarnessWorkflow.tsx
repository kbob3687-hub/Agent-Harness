import {
  ArrowUpRight, BadgeCheck, Check, CircleDashed, FileSearch, GitFork,
  ListFilter, MessageSquareText, ScanText, ShieldCheck, Ticket, Workflow,
} from 'lucide-react'
import type { TraceEvent } from '../types'
import { modeNames } from '../workbench'
import './HarnessWorkflow.css'

const lanes = [
  {
    name: '查询范围',
    nodes: [
      { label: '项目与权限', icon: ShieldCheck, steps: ['scope'] },
      { label: '事项识别', icon: ScanText, steps: ['intent', 'resume_intent'] },
    ],
  },
  {
    name: '查找依据',
    nodes: [
      { label: '证据检索', icon: FileSearch, steps: ['retrieve', 'feishu_baseline_lookup', 'feishu_history_lookup'] },
      { label: '补检与追证', icon: GitFork, steps: ['scope_retry', 'tool_step', 'tool_rejected'] },
    ],
  },
  {
    name: '裁决与生成',
    nodes: [
      { label: '规则与证据', icon: ListFilter, steps: ['rule_check', 'resolve_as_of', 'evidence', 'advisory_evidence'] },
      { label: '模型与校验', icon: BadgeCheck, steps: ['model_input', 'model_output', 'model_error', 'model_validation', 'model_json_repair'] },
    ],
  },
  {
    name: '输出与处置',
    nodes: [
      { label: '返回结果', icon: MessageSquareText, steps: ['render', 'finish'] },
      { label: '工单处置', icon: Ticket, steps: ['conflict_ticket', 'supplement_ticket'] },
    ],
  },
]

export interface WorkflowSelection {
  label: string
  indexes: number[]
}

function eventStage(event: TraceEvent) {
  return event.step === 'retrieve' && event.scope_retry === true ? 'scope_retry' : event.step
}

export function HarnessWorkflow({ events, mode, running = false, onInspect }: {
  events: TraceEvent[]
  mode: string
  running?: boolean
  onInspect?: (selection?: WorkflowSelection) => void
}) {
  const indexed = events.map((event, index) => ({ event, index, step: eventStage(event) }))
  const elapsed = events.at(-1)?.elapsed_ms
  const finished = events.some(({ step }) => step === 'finish')
  const route = events.find(({ step }) => step === 'auto_route')?.path

  return (
    <section className="harness-workflow" aria-label="Harness 执行轨迹">
      <header className="workflow-header">
        <div className="workflow-heading">
          <Workflow size={18} aria-hidden />
          <div>
            <h2>Harness 执行轨迹</h2>
            <p>
              {modeNames[mode] ?? mode}
              {route === 'fast' && ' · 快路径'}
              {route === 'tool_agent' && ' · 多步追证路径'}
            </p>
          </div>
        </div>
        <div className="workflow-meta">
          <span className="workflow-run-state" data-running={running} role="status">
            {running ? '正在执行' : finished ? '本轮已结束' : '轨迹已返回'}
          </span>
          {typeof elapsed === 'number' && (
            <span className="workflow-runtime" title="从本轮轨迹起点累计的时间">
              {elapsed} ms
            </span>
          )}
          {onInspect && (
            <button type="button" className="workflow-raw" onClick={() => onInspect()}>
              原始轨迹<ArrowUpRight size={14} aria-hidden />
            </button>
          )}
        </div>
      </header>

      <div className="workflow-body">
        <div className="workflow-lanes">
          {lanes.map((lane) => (
            <section className="workflow-lane" key={lane.name}>
              <h3>{lane.name}</h3>
              <ul>
                {lane.nodes.map(({ label, icon: Icon, steps }) => {
                  const hits = indexed.filter(({ step }) => steps.includes(step))
                  const last = hits.at(-1)
                  const active = Boolean(last)
                  const recent = running && last?.index === events.length - 1
                  const state = active ? '已触发' : running ? '等待事件' : '未触发'
                  const description = last ? (
                    <>
                      {hits.length} 条事件
                      {typeof last.event.elapsed_ms === 'number' && (
                        <> <span>+{last.event.elapsed_ms} ms</span></>
                      )}
                    </>
                  ) : state

                  const info = (
                    <>
                      <span className="workflow-node-title">
                        <Icon size={15} aria-hidden />{label}
                      </span>
                      <span className="workflow-node-status">
                        {active ? <Check size={14} aria-hidden /> : <CircleDashed size={14} aria-hidden />}
                        <span>{description}</span>
                      </span>
                    </>
                  )

                  return (
                    <li className="workflow-node" key={label} data-active={active} data-recent={recent}>
                      {onInspect && active ? (
                        <button
                          type="button"
                          aria-label={label + '，已触发，查看 ' + hits.length + ' 条事件'}
                          onClick={() => onInspect({ label, indexes: hits.map(({ index }) => index) })}
                        >
                          {info}
                        </button>
                      ) : (
                        <div>{info}</div>
                      )}
                    </li>
                  )
                })}
              </ul>
            </section>
          ))}
        </div>
      </div>

      <footer className="workflow-foot">
        <span><Check size={14} aria-hidden />已触发</span>
        <span><CircleDashed size={14} aria-hidden />{running ? '等待事件' : '未触发'}</span>
      </footer>
    </section>
  )
}
