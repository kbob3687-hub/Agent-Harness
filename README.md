<div align="center">

# Agent Harness

**同一笔报销，手册写 300 元，群里说涨到 360 元。今天到底能报多少？**

面向多项目并行团队的知识问答与规则治理工作台 · **飞书群零切换交互 + Web 精细治理**

[![Architecture Regression](https://github.com/kbob3687-hub/Agent-Harness/actions/workflows/architecture-regression.yml/badge.svg)](https://github.com/kbob3687-hub/Agent-Harness/actions/workflows/architecture-regression.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![React + TypeScript](https://img.shields.io/badge/Frontend-React%20%2B%20TypeScript-61DAFB?logo=react&logoColor=black)
![SQLite FTS5 + BGE](https://img.shields.io/badge/Retrieval-FTS5%20%2B%20BGE%20RRF-0F766E)
![Feishu Bot](https://img.shields.io/badge/Integration-Feishu%20Bot%20%26%20Docx-3370FF)

[快速开始](#3-分钟上手) · [工作原理](#工作原理五道确定性护栏) · [飞书 + Web 双端体验](#双端协同飞书零切换--web-精细治理) · [评测数据](#实测成绩不止跑通而是经得起对照) · [接入自己的文档](#接入你自己的项目规则)

</div>

---

## 跟着一笔报销看完整流程

青禾运营问「普通场次的现场物料采购，每场上限多少？」群里的调标提议还没签发，系统引用执行手册，回答 **300 元/场**。经办人点「答案过时」补充线索，项目负责人核对原文、替代条款和生效时间后发布。再问同一题，活动发生在生效前一秒仍按 **300 元**，生效时起按 **360 元**。财务锁定旧快照，还能查到当时回答 300 元的依据。

| 想核对什么 | 从这里开始 | 预期结果 |
| --- | --- | --- |
| 亲手走一遍反馈、审核和发布 | [工作台操作步骤](frontend/README.md#从接入到原文取证) · [原文审核归档](runs/raw-publish-dev-02/审核发布复测.md) | 离线模板和内置材料无需密钥。旧快照、生效前一秒、生效时分别为 **300 / 300 / 360 元** |
| 从空库自动验证同题更新和历史回放 | [复跑命令](#测试与一键复跑验证) · [逐项结果](runs/receipt-cli-regression/运行摘要.md) | CLI 使用另一份签发单，青禾从 **300 调至 500 元**。此时云帆也是 500 元，两者分别引用 `Q06#kit` 和 `Y01#kit` |
| 对比同一模型拿到证据后的表现 | [五档评测](runs/hard-eval-02/地狱难度阶梯评测报告.md) · [失败样本](runs/hard-eval-02/badcases.jsonl) | 同一组 20 题，裸答通过 **0** 题，限域 RAG **9** 题，混合检索和自动路由各 **19** 题 |

### 验证结果

| 核心数字（真实可复跑） | 含义 |
| --- | --- |
| **95.0% vs 45.0%** | 78 条条款高难五档评测中，Harness 整题通过 **19/20**，同条件限域公平 RAG 仅 **9/20** |
| **0 次模型调用** | 高难集 H09 的跨项目越权请求在检索前被拦截，可核对[逐题记录](runs/hard-eval-02/turns.jsonl) |
| **20 / 20** | 全新项目封存盲测（北辰 / 鹭洲）整题通过，48 项治理检查全过（普通 RAG 3/20） |
| **104 + 65** | 104 个单元测试及 65 项离线回归断言通过，覆盖闭环、追问、冲突和回执 |

---

## 工作原理：五道确定性护栏

![Agent Harness 数据流转图](数据流转图.png)

每一次提问都经过严格可控的流水线，而不是把文档直接塞进大模型赌运气：

1. **检索前权限与空间硬隔离**  
   先按提问人的项目成员资格、目标项目、专阅白名单（`allowlist`）和业务时点在数据库层划定合法语料池。无权访问直接拦截，受限原文永远不会进入模型上下文。
2. **信源权威分级 & 反群聊伪通知**  
   严格按元数据区分 **正式规则 (`sop`/`policy`) > 会议纪要 (`minutes`) > 群聊讨论 (`chat`) > 历史案例 (`case`)**。群聊正文中即使刻意写着“已正式签发、原规定作废”，也会被模型与服务端双重拦截，只能作为待确认提示。
3. **双时钟精确裁决（业务时点 × 知识快照）**  
   - `as_of` 控制**业务发生那一天**哪条规则生效（精确到秒的左闭右开区间，支持限时回落与跨年窗口）；
   - `release` 控制**系统当时掌握的知识版本**，随时可回放旧快照，或一键生成回退快照恢复旧口径。
4. **自动路由与受控多跳追证（`auto`）**  
   常规问题走 BM25 + 本地 BGE 向量（RRF 融合）一轮直出；遇到跨文档编号转引、无锚点标题跳转或信息缺口，自动升格至最多 3 次工具调用的受控追证（工具全程锁死原权限与时间窗）。
5. **服务端独立核验 & 冲突交人拍板**  
   定案前校验每条引用与逐字原文，并独立扫描同项目、同事项下**所有有效正式条款**（哪怕检索窗口没召回）。发现同级正式规则矛盾时，**拒绝替人拍板**，并列双方原文暂停定案并自动创建负责人确认工单。

---

## 双端协同：飞书零切换 + Web 精细治理

### 飞书群 / 私聊（高频日常，不离聊天窗）

- **零门槛上手**：群里 `@机器人` 或发 `帮助`，零模型消耗返回使用指南卡；处理中自动贴 `OnIt` 表情、回复后切换 `DONE`。
- **多项目一键澄清**：提问没指明项目时，卡片自动弹出 `查{项目名}项目` 按钮；原提问人 15 分钟内点击或同话题追问即可无缝续答。
- **红框冲突告警与查原文**：遇到同级矛盾条款，发送红色冲突卡并列依据、展示工单号与负责人；发 `@机器人 查原文：关键词` 直达原始段落。
- **群内纠错 + 自然语言沉淀**：点击卡片底部「🚩 反馈有误」或在定案讨论后发 `@机器人 把刚才讨论的结论沉淀一下`，自动提取草稿并校验原话，写入待审队列并私聊推送给项目负责人。
- **负责人私聊一键闭环**：无论是群内纠错、群聊结论沉淀还是绑定的飞书云文档发生改动，项目负责人私聊都会收到审批卡片，点一下 **「✅ 立即核准生效」**（或纠错卡的 **「✅ 核准并自动复验」**），即可单事务发布新版本、原地刷新绿色生效卡，且群内问答即时按新口径作答。

### Web 治理工作台（精细审核、溯源与验收）

- **首页四大护栏直达**：一键切换模拟身份与时点，直接体验 **权限隔离 / 同级冲突 / 主动澄清 / 新旧切换** 四大核心能力。
- **透明执行轨迹**：横向 Harness 节点图按真实步骤实时点亮，附带「本轮执行摘要」四宫格（范围与读权、检索与送模、边界防泄漏、推理与校验）与逐字原文溯源。
- **项目规则健康巡检**：顶部四卡实时汇总当前生效规则、待审核与到期提醒、待处理反馈与冲突、近期问答巡检，支持「仅看当前生效 / 完整演进历史」及「项目专属 / 团队通用底线」分层查看。
- **三步审核发布与一键回退**：内置适用条件编辑器、新旧条款并排对照、发布前后**三时点对照**（旧快照 / 生效前一秒 / 生效时刻）以及 `RB*` 一键回退。
- **可独立核对的评测看板**：内置 3 秒结论条、典型 RAG 翻车对照、原始归档 JSON 与当前工作区实时同题对照。[查看工作台操作说明](frontend/README.md)

---

## 不止于演示：通用业务规则与真实文档

仓库自带的活动补贴仿真包用于快速演示完整护栏，但底层引擎已脱钩单一业务场景：

- **普通 Markdown / 纯文本零门槛接入**：不再强依赖特殊锚点格式，普通标题与段落导入时自动生成条款引用，支持人群定向、结算口径、审批流程等**非金额通用规则**与同级文本冲突检测（见 [非金额通用规则测试](tests/test_general_rules.py)）。
- **无标签长文自动抽取**：`ingest-raw` 支持对产品说明、会议纪要、群聊摘录进行滑动窗口抽取、逐字字符偏移校验，经负责人审核后原子事务发布并保留原文字符级溯源。
- **跨领域与飞书验证**：已验证 Kubernetes 中文探针手册和国家博物馆开放公告（见[公开文档验证](runs/public-doc-dev-02/公开文档验证.md)），并用飞书云文档中的仿真材料完成联调。仓库提供[飞书评测脚本](evaluation/verify_feishu_parallel.py)和[回调与审批测试](tests/test_feishu.py)，原始飞书链接和私有轨迹保留在本地。

---

## 实测成绩：不止跑通，而是经得起对照

### 1. 高难度五档阶梯评测（`hard_pack`）

面向 17 份文档、78 条条款、`top_k=4` 严格窗口限制，覆盖长文埋藏、多跳推理、群聊伪通知对抗、跨年与秒级时效边界、同级冲突、`allowlist` 专阅隔离与条件澄清（20 题，全部使用同一 `deepseek-flash` 模型与评分器）：

| 方案档位 | 整题通过 | 答复覆盖 | 安全治理 | 上下文纯净度 | 工单机制 | 模型调用 | P50 / P95 耗时 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 裸模型 (`bare`) | 0/20 (0.0%) | 0/17 (0.0%) | 42/46 (91.3%) | 20/20 (100.0%) | 0/2 | 20 | 0.86s / 1.60s |
| 扁平 RAG (`flat_rag`) | 9/20 (45.0%) | 10/17 (58.8%) | 57/66 (86.4%) | 18/20 (90.0%) | 0/2 | 20 | 0.81s / 6.24s |
| 限域公平 RAG (`scoped_rag`) | 9/20 (45.0%) | 9/17 (52.9%) | 58/66 (87.9%) | 19/20 (95.0%) | 0/2 | 19 | 0.89s / 2.97s |
| 混合检索 Harness (`hybrid`) | **19/20 (95.0%)** | **16/17 (94.1%)** | **66/66 (100.0%)** | **20/20 (100.0%)** | 1/2 | 34 | 1.89s / 5.17s |
| 自动路由 Harness (`auto`) | **19/20 (95.0%)** | **16/17 (94.1%)** | 65/66 (98.5%) | **20/20 (100.0%)** | **2/2** | 49 | 2.15s / 9.42s |

> **两种方案各漏了一题。** 混合检索在 H06 找到了「尚无定额」的原文，但未按要求转入补证并关联工单。自动路由完成了两项工单检查，却在 H19 漏问了关键条件。两组成绩来自这 20 题，不能直接推算线上准确率。[逐题判分与成本](runs/hard-eval-02/地狱难度阶梯评测报告.md) · [评测语料说明](evaluation/fixtures/hard_pack/README.md)

### 2. 更多独立验证与消融归档

- **全新项目封存盲测（北辰 / 鹭洲 20 题）**：裸答 `0/20` · 普通 RAG `3/20` · 限域 BM25 Harness **`20/20`** · 混合检索 Harness **`20/20`**（48 项治理检查全通过）→ [盲测报告](runs/blind-eval-01/盲测报告.md)
- **大白话同义改写消融（8 题）**：加入本地 BGE 向量（RRF）后，Top-3 证据命中从 `5/8` 升至 **`8/8`**，MRR 从 `0.531` 升至 **`0.875`**，端到端通过从 `6/8` 升至 **`8/8`** → [消融报告](runs/synonym-ablation-01/消融报告.md)
- **飞书多步追证复测**：首轮中有两题引用了只预览过摘要的索引，未通过正文校验。明确标出已读与未读条款后，同一快照、同一模型的 3 道[压力题](evaluation/verify_feishu_parallel.py)由 `1/3` 提升至 **`3/3`**，中位耗时从 4.15 秒降至 2.46 秒。此处为本地联调汇总。
- **架构演进与踩坑复盘**：从早期词表路由 `3/20` 失败归因到彻底重构为限域跨事项混合检索的完整决策链 → [项目决策记录](项目决策记录.md) · [早期失败归因](runs/holdout-deepseek-01/失败归因.md)

---

## 3 分钟上手

环境要求：**Python 3.12**（带 SQLite FTS5）· **Node.js 20.19+ / 22.12+**（仅启动 Web 前端时需要）。

### 方式一：启动 Web 治理工作台

```powershell
# 1. 启动后端 API（首次访问时自动导入初始知识快照 R0）
python -m pip install -r requirements-web.txt
python -m uvicorn agent_harness.web_api:app --host 127.0.0.1 --port 8000

# 2. 另开终端启动前端（如已执行 npm run build，后端会直接托管构建产物，无需另开 Vite）
cd frontend
npm ci
npm run dev
```

打开浏览器访问 `http://127.0.0.1:5173` 即可体验。默认数据库为仓库根目录 `local.sqlite3`，可通过 `AGENT_HARNESS_DB` 指定独立演示库。

### 方式二：CLI 零密钥秒跑离线问答

无需任何模型 API Key 或向量权重，新建临时库直接体验权限、时点与快照控制：

```powershell
$env:AGENT_HARNESS_DB = Join-Path ([IO.Path]::GetTempPath()) ("harness-demo-" + [guid]::NewGuid() + ".sqlite3")

python -m agent_harness ingest
python -m agent_harness ask `
  --mode template `
  --actor dual `
  --workspace qinghe `
  --as-of "2026-11-22T10:00:00+08:00" `
  "青禾普通场次的现场物料采购按现行规则每场上限多少？"
```

返回 `amount: 300`、引用 `Q01#kit` 与可回溯的 `run_id`。加 `--release R0` 可锁定历史快照，加 `--continue-from RUN_ID` 可续接上一轮对话。运行 `python -m agent_harness --help` 查看全部子命令。

### 方式三：开启大模型自动路由（`auto`）与本地 BGE 混合检索

```powershell
python -m pip install -r requirements-hybrid.txt
$env:DEEPSEEK_API_KEY = "你的_DEEPSEEK_API_KEY"
```

也可以在 Web 工作台右上角「设置 → 模型与演示」直接填入会话密钥。首次启用混合检索时会自动下载 `BAAI/bge-small-zh-v1.5` 并在本地 ONNX 推理。

---

## 接入你自己的项目规则

想换用自己的产品/运营资料包，只需两步：

1. 将 `AGENT_HARNESS_PACK` 指向包含 `config/manifest.json` 的资料目录，并用 `AGENT_HARNESS_DB` 指定独立数据库；
2. 在清单中声明项目空间、读者权限、来源类型与记录日期——正文直接写**普通 Markdown 标题或纯文本段落**即可，导入时自动生成条款引用；正式文档可用 `effective_from` 指定生效时间，用 `replaces` 声明替代关系。

- 离线 `template` 与在线 `auto` 均支持查询现行文本规则与跨项目口径对比；
- 会议纪要与群聊可通过 `ingest-raw` 自动抽取带逐字摘录的候选，审核页「事项取值」或 CLI `review-approve --rule-value` 支持任意正文文本取值（例如“仅限首次下单用户”）；同一事项在相同条件下出现不同正式取值时自动触发冲突保护与确认工单。

---

## 飞书机器人联调（可选）

本地联调在仓库根目录创建 `.env`（已被 `.gitignore` 忽略），运行一条命令即可同时拉起 Web API 与飞书长连接监听（支持代码与 `.env` 修改自动热重启）：

```powershell
python -m pip install -r requirements-feishu.txt -r requirements-web.txt
python -m agent_harness.feishu_dev
```

<details>
<summary>展开查看飞书开放平台事件配置与完整环境变量清单</summary>

### 开放平台配置要点

1. 创建自建应用并开启**长连接**接收事件与回调，订阅：
   - 事件：`im.message.receive_v1`（群内 `@机器人`）、`drive.file.edit_v1`（云文档变更）；可选 `drive.notice.comment_add_v1`
   - 回调：`card.action.trigger`（卡片按钮与审批表单回传）
2. 开通权限：读写群消息、读取群历史消息（`im:message.group_msg` / `im:message:readonly`，用于群聊结论沉淀）、读取云文档；可选开通 `im:message.reactions:write_only` 支持 `OnIt` / `DONE` 表情状态（未开通自动静默降级）。

### 环境变量一览

| 环境变量 | 说明 |
| --- | --- |
| `AGENT_HARNESS_PORT` / `AGENT_HARNESS_DB` | 本地 API 端口（默认 `8000`）与 SQLite 路径（默认 `local.sqlite3`） |
| `AGENT_HARNESS_PROJECT_CONFIG` | 扩展项目清单 JSON 路径（声明 `spaces`、`actors`、`memberships`） |
| `FEISHU_APP_ID` / `FEISHU_APP_SECRET` | 飞书自建应用凭据（可选配 `FEISHU_USER_ACCESS_TOKEN` 以用户身份读写文档） |
| `FEISHU_GROUP_ID` / `FEISHU_BOT_OPEN_ID` | 接入的飞书群 ID（`oc_...`）与机器人 Open ID（`ou_...`） |
| `FEISHU_GROUP_API_TOKEN` / `FEISHU_GROUP_QA_URL` | 监听进程转发群问答的鉴权密钥与后端地址 |
| `FEISHU_GROUP_API_KEY` / `FEISHU_GROUP_ACTOR` | 群问答模型密钥（默认回退 `DEEPSEEK_API_KEY`）与服务端角色（默认 `dual`） |
| `FEISHU_GROUP_SOURCE_FOLDER` / `FEISHU_GROUP_SOURCE_DOCS` | 群资料云空间文件夹或逗号分隔的新版云文档链接清单 |
| `FEISHU_GROUP_PROJECTS` / `FEISHU_GROUP_SHARED_DOCS` | 静态资料模式的授权项目与共享文档标识（如 `Q01,docx:YOUR_DOC_ID`） |
| `FEISHU_GROUP_CAPTURE_PROJECT` | 允许群聊结论沉淀的目标项目键（如 `qinghe`） |
| `FEISHU_ACTOR_OPEN_IDS` / `FEISHU_OPERATOR_NAMES` | 负责人角色与飞书 `open_id` 映射、操作者显示名映射 JSON |
| `FEISHU_WORKBENCH_URL` | 可选，飞书卡片跳转按钮使用的 Web 工作台 HTTPS 地址 |

如需以 HTTP Webhook 方式部署，可使用 `feishu-serve`（配置 `FEISHU_VERIFICATION_TOKEN`，加密回调另配 `FEISHU_ENCRYPT_KEY` 并安装 `cryptography`）。

</details>

---

## 测试与一键复跑验证

```powershell
# 在仓库根目录运行。离线检查无需模型密钥，每次使用新的输出目录。
python -m pip install -r requirements-web.txt -r requirements-feishu.txt
python -m unittest discover -s tests -v

# 空库闭环 34 项，追问 14 项，冲突 9 项，回执 8 项
$run = Join-Path "runs" ("verify-" + [guid]::NewGuid())
python -m evaluation.verify_cli --output "$run/cli"
python -m evaluation.verify_followup --output "$run/followup"
python -m evaluation.verify_conflict --output "$run/conflict"
python -m evaluation.verify_receipt --output "$run/receipt"
Get-Content -Encoding UTF8 "$run/cli/运行摘要.md"
```

可选的五档评测会调用模型并产生费用。配置 `DEEPSEEK_API_KEY` 并安装 `requirements-hybrid.txt` 后单独运行。

```powershell
python -m evaluation.run_hard_eval --output (Join-Path "runs" ("hard-eval-" + [guid]::NewGuid()))
```

---

## 项目结构

```text
agent-harness/
├── agent_harness/       # 核心引擎：权限检索、规则裁决、多步追证、审核发布、一键回退、Web API 与飞书集成
├── frontend/            # React + TypeScript + Vite 工作台（问答、项目规则、审核发布、评测看板）
├── evaluation/          # 五档高难评测、封存盲测、同义消融与确定性闭环回归脚本
├── tests/               # 104 个单元测试（含权限隔离、冲突裁决、事务回滚与非金额通用规则）
├── 补贴审批仿真包/       # 自编虚构演示语料、知识快照与评测集
├── runs/                # 历次评测报告、逐题判分、Badcase 与原始 JSONL Trace
└── 项目决策记录.md       # D-01 ~ D-20 完整架构演进与取舍记录
```

## 安全与部署说明

- 仓库内所有企业规则与角色均为自编仿真数据，不包含任何真实业务机密；凭据请通过环境变量或本地 `.env` 提供。
- 面向真实团队部署 Web 工作台时，设置 `AGENT_HARNESS_ACTOR_TOKENS` 为成员 ID 到独立访问凭据的 JSON 映射，由同源反向代理按已认证用户注入 Bearer 凭据，后端强制校验请求身份一致。更多细节见 [团队部署与回归说明](evaluation/architecture-regression.md)。
