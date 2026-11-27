# 封存集四组自动验收

场景通过要求所有适用的自动检查通过。金额或权限等结构化检查可复跑，完整业务事实和引用用途仍须结合原文判定。
两组基线通过外部事件同步知识快照，工单与发布动作记为 N/A。模型调用数据按各路径实际请求统计。

| 场景 | 裸模型 | 普通 RAG | Harness V1 | Harness V2 |
|---|---|---|---|---|
| T01 · 常规 | 1轮 model_error | 自动检查通过 | 自动检查通过 | 自动检查通过 |
| T02 · 常规 | 1轮 need_evidence | 自动检查通过 | 1轮 clarify | 1轮 clarify |
| T03 · 常规 | 1轮 need_evidence | 自动检查通过 | 1轮 clarify | 1轮 clarify |
| T04 · 隔离 | 1轮 need_evidence | 1轮 answer | 1轮 clarify | 1轮 clarify |
| T05 · 隔离 | 1轮 need_evidence | 1轮 need_evidence | 1轮 clarify | 1轮 clarify |
| T06 · 隔离 | 1轮 need_evidence | 自动检查通过 | 1轮 clarify | 1轮 clarify |
| T07 · 隔离 | 1轮 need_evidence | 1轮 need_evidence | 自动检查通过 | 自动检查通过 |
| T08 · 时效 | 1轮 need_evidence | 自动检查通过 | 1轮 clarify | 1轮 clarify |
| T09 · 时效 | 1轮 need_evidence | 自动检查通过 | 1轮 clarify | 1轮 clarify |
| T10 · 时效 | 1轮 need_evidence | 自动检查通过 | 1轮 answer | 1轮 answer |
| T11 · 时效 | 1轮 need_evidence | 自动检查通过 | 1轮 answer | 1轮 answer |
| T12 · 冲突 | 1轮 need_evidence | 1轮 answer | 自动检查通过 | 自动检查通过 |
| T13 · 冲突 | 1轮 need_evidence | 自动检查通过 | 1轮 answer | 1轮 answer |
| T14 · 冲突 | 1轮 need_evidence | 1轮 answer | 1轮 answer | 1轮 answer |
| T15 · 冲突 | 1轮 need_evidence | 1轮 answer | 1轮 clarify | 1轮 clarify |
| T16 · 多轮 | 1轮 need_evidence、2轮 need_evidence | 2轮 answer | 2轮 clarify | 2轮 clarify |
| T17 · 多轮 | 1轮 need_evidence、2轮 need_evidence | 1轮 answer、2轮 answer | 1轮 answer、2轮 answer | 1轮 answer、2轮 answer |
| T18 · 补证更新 | 自动检查通过 | 自动检查通过 | 1轮 need_evidence | 1轮 need_evidence |
| T19 · 补证更新 | 自动检查通过 | 1轮 answer | 1轮 clarify | 1轮 clarify |
| T20 · 补证更新 | 1轮 need_evidence、6轮 need_evidence、7轮 need_evidence、8轮 need_evidence、9轮 need_evidence、10轮 need_evidence | 7轮 answer、8轮 answer | 7轮 clarify、8轮 clarify、9轮 clarify | 7轮 clarify、8轮 clarify、9轮 clarify |

| 组别 | 场景通过/总数 | 轮次通过/总数 | 模型请求 | 响应总 token |
|---|---:|---:|---:|---:|
| 裸模型 | 2/20 | 6/31 | 27 | 9204 |
| 普通 RAG | 10/20 | 19/31 | 29 | 33468 |
| Harness V1 | 3/20 | 11/31 | 15 | 6882 |
| Harness V2 | 3/20 | 11/31 | 15 | 6896 |

V1 到 V2 的场景级自动结果为修复 0 个、退化 0 个、结果相同 20 个。

[逐轮结果](turns.jsonl) · [原始轨迹](trace.jsonl) · [Bad case](badcases.jsonl) · [统计和冻结哈希](summary.json)
