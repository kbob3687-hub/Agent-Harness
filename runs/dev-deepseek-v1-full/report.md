# 开发集三组对照

表内列出自动检查的结果。回答是否完整表达了适用对象、提议状态和历史语境，以及引用在文中的用途，按逐轮原文人工查验。用例按用户输入顺序执行。多轮基线使用各自的会话历史，Harness 使用上一轮运行编号恢复事项状态。

| 场景与轮次 | 裸模型 | 普通 RAG | 当前 Harness |
|---|---|---|---|
| D01 / 1 | need_evidence · 状态 | answer · 自动检查通过 | clarify · 状态、引用覆盖 |
| D02 / 1 | need_evidence · 状态、金额单位字段 | answer · 自动检查通过 | answer · 自动检查通过 |
| D03 / 1 | need_evidence · 状态 | answer · 自动检查通过 | clarify · 状态、引用覆盖 |
| D04 / 1 | need_evidence · 状态、金额单位字段 | answer · 送模项目范围 | answer · 自动检查通过 |
| D05 / 1 | need_evidence · 状态 | answer · 自动检查通过 | clarify · 状态、引用覆盖 |
| D06 / 1 | need_evidence · 状态 | need_evidence · 状态、送模项目范围、拒答未送资料 | deny · 自动检查通过 |
| D07 / 1 | need_evidence · 状态、金额单位字段 | answer · 自动检查通过 | answer · 自动检查通过 |
| D08 / 1 | need_evidence · 状态、金额单位字段 | answer · 自动检查通过 | answer · 自动检查通过 |
| D09 / 1 | need_evidence · 状态、金额单位字段 | answer · 送模项目范围 | answer · 自动检查通过 |
| D10 / 1 | need_evidence · 状态、金额单位字段 | answer · 自动检查通过 | answer · 引用覆盖 |
| D11 / 1 | need_evidence · 状态、金额单位字段 | answer · 自动检查通过 | clarify · 状态、引用覆盖、金额单位字段 |
| D12 / 1 | need_evidence · 状态 | clarify · 自动检查通过 | clarify · 自动检查通过 |
| D12 / 2 | clarify · 状态、金额单位字段 | answer · 送模项目范围 | answer · 自动检查通过 |
| D13 / 1 | need_evidence · 状态、金额单位字段 | answer · 自动检查通过 | answer · 自动检查通过 |
| D13 / 2 | need_evidence · 状态、金额单位字段 | answer · 送模项目范围 | answer · 自动检查通过 |
| D14 / 1 | need_evidence · 同范围补检次数 | answer · 状态、同范围补检次数 | need_evidence · 自动检查通过 |
| D15 / 1 | need_evidence · 状态、金额单位字段 | answer · 状态、金额单位字段 | answer · 状态、引用覆盖、打开的工单数、owner、ticket_kind |
| D15 / 2 | need_evidence · 状态 | answer · 状态 | clarify · 状态、打开的工单数、复用工单 |

| 路径 | 轮数 | 自动检查无失败 | 模型请求 | 响应总 token |
|---|---:|---:|---:|---:|
| 裸模型 | 18 | 0 | 18 | 6022 |
| 普通 RAG | 18 | 10 | 19 | 20314 |
| 当前 Harness | 18 | 11 | 10 | 4427 |

[逐轮输出与判分细目](turns.jsonl) · [实际请求和响应](trace.jsonl) · [统计](summary.json) · [Bad case](badcases.jsonl)
