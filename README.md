# Agent Harness 活动补贴问答

## 项目结构

```text
agent-harness/
├── agent_harness/                 # 后端运行代码
│   ├── __init__.py
│   ├── __main__.py                # python -m agent_harness
│   ├── cli.py                     # 接入、问答、反馈、发布、导出
│   ├── harness.py                 # 权限检索、规则裁决、工单和快照
│   ├── followup.py                # 多轮续答、项目切换和日期解析
│   ├── model_client.py            # DeepSeek 请求、输出解析和模型 trace
│   └── schema.sql                 # SQLite 表与检索索引
├── evaluation/                    # 对照测评与验收复跑
│   ├── __init__.py
│   ├── compare_d04.py             # 单场景真实模型对照
│   ├── compare_dev.py             # 开发集批跑与判分
│   ├── compare_holdout.py         # 四组封存集对照
│   ├── verify_cli.py              # 空库到发布回归
│   ├── verify_conflict.py         # 冲突工单和证据关联
│   └── verify_followup.py         # V3 续答、权限与时效验收
├── tests/
│   ├── __init__.py
│   └── test_badcases.py           # 单元回归测试
├── 补贴审批仿真包/                 # 仿真材料和测评输入
│   ├── README.md
│   ├── config/manifest.json       # 身份、空间、读权和快照清单
│   ├── corpus/R0/                 # 初始知识库
│   ├── fixtures/R1/Q06.md         # 变更发布材料
│   ├── eval/
│   │   ├── dev/                   # 开发集输入与标准答案
│   │   └── holdout/               # 封存集输入与标准答案
│   └── grading/ledger.jsonl       # 规则判分底稿
├── runs/                          # 各次运行的结果、trace 和 bad case
│   └── eval-frozen/               # V1/V2 冻结源码与校验哈希
├── 知识问答开发与验收约定.md
├── requirements.txt
├── .gitattributes
├── .gitignore
└── README.md
```

## 快速开始

在项目根目录用 Python 3.12 运行。标准库 SQLite 需要启用 FTS5。业务时间由带时区的 `--as-of` 显式指定，`--release` 可固定知识快照。

```powershell
python -m agent_harness ingest
python -m agent_harness ask --actor dual --workspace qinghe --as-of 2026-11-22T10:00:00+08:00 "青禾收场后两个人打一辆车，最高报多少？"
python -m evaluation.verify_cli
```

前两行在项目根目录创建并使用 local.sqlite3，第三行从独立空库执行四道开发题及更新回归，结果写入 runs 下的新目录。各命令可通过前置的 `--db 路径` 选择数据库。输入身份是本地演示参数。审计接口供本机操作者读取，含原始问题、授权候选锚点、最终证据及引用原文。

## 真实模型对照

```powershell
python -m pip install -r requirements.txt
python -m evaluation.compare_d04 --prompt-key
python -m evaluation.compare_dev --prompt-key
```

脚本用同一模型跑 D04 的裸模型、普通 RAG 和 Harness，从空库接入 R0，在 `runs/d04-*` 写入 `result.json` 和 `trace.jsonl`。凭据由终端提示或环境变量 `DEEPSEEK_API_KEY` 提供。默认请求 DeepSeek 的 `deepseek-flash`。可通过 `DEEPSEEK_MODEL` 指定模型。

`evaluation.compare_dev` 对 15 个开发场景运行相同的三组。每组的每个场景从同一份 R0 和空工单表开始。报告包含逐轮自动检查和调用汇总，`turns.jsonl` 保存实际回答、预期判据与工单状态，`trace.jsonl` 保存真实请求与响应。`badcases.jsonl` 保存自动检查失败或模型调用、校验异常的记录，可按 `run_id` 回查原始 trace。金额字段、引用覆盖、实际送模范围等可自动核对。适用对象、提议措辞及引用在文中的用途按原文检查。用 `--case D12 --case D14` 可复跑指定场景，复跑使用新目录。

配置环境变量后，在日常 CLI 的 `ask` 命令加上 `--mode bare`、`--mode rag` 或 `--mode harness`，即可复用对应路径。Harness 会核对模型返回的金额、单位和引用，校验失败最多重生成一次，最终可使用本地模板。查看 `model_status` 区分模型校验通过与回退。轨迹中的 `model_input` 保存实际请求内容，`model_output` 保存响应、耗时和 token 用量。

## 续答和补证

```powershell
$first = python -m agent_harness ask --actor dual --as-of 2026-11-22T10:00:00+08:00 "正式驻场员工午餐每天报多少？" | ConvertFrom-Json
python -m agent_harness ask --actor dual --as-of 2026-11-22T10:00:00+08:00 --continue-from $first.run_id "云帆。"
python -m agent_harness ask --actor q_reader --workspace qinghe --as-of 2026-11-22T10:00:00+08:00 "我是青禾志愿者，午餐怎么报？"
python -m unittest discover -s tests -v
python -m evaluation.verify_followup --output runs/v3-followup-replay
```

在模板和 Harness 模式中，`--continue-from` 根据同一用户、同一模式的上一轮运行恢复事项，然后按新项目和业务时点重新取证。V3 支持「换到云帆呢」「那生效之后呢」「再查青禾 11 月 22 日的上限」等省略事项的问法。显式日期优先，今天、昨天和明天以 `--as-of` 为参照。「生效之后」从当前快照查找事项的已签发生效时点。缺少生效依据或有多个候选时点时会追问。`resolve_as_of` 记录本轮最终采用的时点和选择原因。

志愿者午餐及加急物料问题会补检一次，说明已知条款的适用范围，并为需要专项核实的事项创建 Owner 补证单。SQLite 去重同一项目的同类待办。裸模型和普通 RAG 的输出无法解析时会重试一次，轨迹保留每次响应。

## 冲突工单和版本复测

```powershell
python -m evaluation.verify_conflict --output runs/conflict-replay
python -m evaluation.compare_holdout --prompt-key --output runs/holdout-replay
```

冲突验证使用独立的青禾午餐条款，保留双方金额、工单和证据关联。封存对照使用 `runs/eval-frozen` 里的 V1 与 V2 源码，启动时校验构建、模型配置源码和语料哈希。四组共用同一模型和逐轮输入，旧快照回放仍按原业务时点取证。每次运行使用新输出目录。

## 反馈与发布

```powershell
$q = python -m agent_harness ask --actor dual --workspace qinghe --as-of 2026-11-22T10:00:00+08:00 "普通场次现场物料上限？" | ConvertFrom-Json
$ticket = python -m agent_harness feedback --actor dual --run-id $q.run_id "请核实普通场次物料上调至500元的提议" | ConvertFrom-Json
python -m agent_harness publish --actor q_owner --ticket-id $ticket.ticket --release R1
python -m agent_harness ask --actor dual --workspace qinghe --as-of 2026-11-25T00:00:00+08:00 "普通场次现场物料上限？"
python -m agent_harness trace --run-id $q.run_id
```

R0 接入清单列出的 13 份模拟材料。问答在项目和文档权限范围内运行 FTS5，按事项补齐条款，检查签发、生效时点和替代链，最后从有效条款抽取额度并按业务单位渲染。运行时数据来自 corpus、config 和 Owner 发布的 fixture。判分文件仅供验证程序使用。当前实现使用本地词典识别事项和项目、日期及金额模式解析签发条款；扩展到新的业务条件需补充解析与验收用例。

## 如何读 trace

在运行摘要中找到对应题的 run_id，用它关联 trace.jsonl 中同名记录。每条记录含实际执行时间、业务时间（问答操作）、引擎版本、代码哈希与各步累计耗时。retrieve 给出实际 BM25 候选；rule_check 给出每条候选规则的处置原因；evidence 给出选中原文与文档 SHA-256；render 给出传给本地模板的证据。权限拒绝会记录 retrieval_skipped。反馈、拒绝发布、成功发布及重复操作各有独立轨迹。数据库内的反馈关联来源问答和工单，发布轨迹包含同一工单号。

复验目录的运行摘要、result.json、trace.jsonl 与 snapshot.sqlite3 分别用于阅读、核对逐项断言、检查轨迹与查询数据库终态。20 条封存题留待正式对照实验。
