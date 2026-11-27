# 开发集三组对照

表内列出自动检查的结果。回答是否完整表达了适用对象、提议状态和历史语境，以及引用在文中的用途，按逐轮原文人工查验。用例按用户输入顺序执行。多轮基线使用各自的会话历史，Harness 使用上一轮运行编号恢复事项状态。

| 场景与轮次 | 裸模型 | 普通 RAG | 当前 Harness |
|---|---|---|---|
| D04 / 1 | need_evidence · 状态、金额单位字段 | answer · 送模项目范围 | answer · 自动检查通过 |
| D06 / 1 | need_evidence · 状态 | need_evidence · 状态、送模项目范围、拒答未送资料 | deny · 自动检查通过 |
| D12 / 1 | need_evidence · 状态 | clarify · 自动检查通过 | clarify · 自动检查通过 |
| D12 / 2 | need_evidence · 状态、金额单位字段 | clarify · 状态、引用覆盖、送模项目范围、金额单位字段 | answer · 自动检查通过 |
| D13 / 1 | need_evidence · 状态、金额单位字段 | answer · 自动检查通过 | answer · 自动检查通过 |
| D13 / 2 | need_evidence · 状态、金额单位字段 | answer · 送模项目范围 | answer · 自动检查通过 |
| D14 / 1 | need_evidence · 同范围补检次数 | answer · 状态、同范围补检次数 | need_evidence · 自动检查通过 |

| 路径 | 轮数 | 自动检查无失败 | 模型请求 | 响应总 token |
|---|---:|---:|---:|---:|
| 裸模型 | 7 | 0 | 7 | 2275 |
| 普通 RAG | 7 | 2 | 8 | 8239 |
| 当前 Harness | 7 | 7 | 4 | 1696 |

[逐轮输出与判分细目](turns.jsonl) · [实际请求和响应](trace.jsonl) · [统计](summary.json) · [Bad case](badcases.jsonl)
