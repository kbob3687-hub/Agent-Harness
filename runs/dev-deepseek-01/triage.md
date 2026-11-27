# 开发集失败分析

`deepseek-flash` 首轮执行 15 个场景、每组 18 轮，共 54 条 trace。下表的三条失败在相同模型设置和 R0 快照下复现。按 `run_id` 可找到原始请求、响应或本地执行步骤。[首轮逐题对照](report.md) · [首轮 bad case](badcases.jsonl) · [复跑 bad case](../dev-deepseek-replay/badcases.jsonl) · [复跑原始 trace](../dev-deepseek-replay/trace.jsonl)

| 场景与路径 | 实际失败和原因 | 首轮 run_id | 复跑 run_id |
|---|---|---|---|
| D12 第 2 轮 · Harness | 用户先问午餐额度，项目澄清后回复“云帆”。`request.history` 里有首轮问答，`scope` 已解析为 `yunfan`，但 `intent.matched_families` 为空。事项识别只处理当前轮文本，导致重复追问。 | `f24748bb8818419aa37557315a4b64d2` | `f2c47c0aad7744de9a0037204b2cae78` |
| D14 第 1 轮 · Harness | 用户问青禾志愿者能否报午餐。已识别青禾和午餐，随后 `retrieval_skipped` 的原因是 `special_rule_required`。流程直接返回缺证提示，无引用、无补检，SQLite 工单查询为空。 | `0c0731135c134b84a896b48385930d37` | `3c316fc8e3304abfa44f5d0dcfcfec3b` |
| D04 第 1 轮 · 普通 RAG | 检索已返回 `Q02#meal`。模型在原始响应中给出 40 元/人/日，但 JSON 的若干字段名缺少双引号，解析结果为 `invalid_json`。 | `4cca85fb29694165919416b508035629` | `f080cafb534c4d89ad0bfa41ff05196c` |

**V1 复测条件。** D12 补充“云帆”后，应接续午餐意图，答 50 元/人/日并引用 `Y01#meal`。同时复测 D13 的切换项目续问。D14 应在青禾授权范围内补检一次，引 `Q02#meal` 说明正式驻场员工口径，缺少志愿者依据时由系统创建一张指派给林岚的补证单。D04 应验证一次有上限的结构化输出重试，保留每次原始响应。
