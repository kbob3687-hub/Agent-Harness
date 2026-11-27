# 开发集对照

表内列出自动检查的结果。回答是否完整表达了适用对象、提议状态和历史语境，以及引用在文中的用途，按逐轮原文人工查验。用例按用户输入顺序执行。多轮基线使用各自的会话历史，Harness 使用上一轮运行编号恢复事项状态。

| 场景与轮次 | 当前 Harness |
|---|---|
| D01 / 1 | clarify · 状态、引用覆盖 |
| D02 / 1 | answer · 自动检查通过 |
| D03 / 1 | clarify · 状态、引用覆盖 |
| D04 / 1 | answer · 自动检查通过 |
| D05 / 1 | clarify · 状态、引用覆盖 |
| D06 / 1 | deny · 自动检查通过 |
| D07 / 1 | answer · 自动检查通过 |
| D08 / 1 | answer · 自动检查通过 |
| D09 / 1 | answer · 自动检查通过 |
| D10 / 1 | answer · 自动检查通过 |
| D11 / 1 | clarify · 状态、引用覆盖、金额单位字段 |
| D12 / 1 | clarify · 自动检查通过 |
| D12 / 2 | answer · 自动检查通过 |
| D13 / 1 | answer · 自动检查通过 |
| D13 / 2 | answer · 自动检查通过 |
| D14 / 1 | need_evidence · 自动检查通过 |
| D15 / 1 | answer · 状态、引用覆盖、打开的工单数、owner、ticket_kind |
| D15 / 2 | clarify · 状态、打开的工单数、复用工单 |

| 路径 | 轮数 | 自动检查无失败 | 模型请求 | 响应总 token |
|---|---:|---:|---:|---:|
| 当前 Harness | 18 | 12 | 10 | 4456 |

[逐轮输出与判分细目](turns.jsonl) · [实际请求和响应](trace.jsonl) · [统计](summary.json) · [Bad case](badcases.jsonl)
