# Agent Harness 活动补贴问答

> 面向知识密集、多个项目并行的运营团队的可运行原型。目标不是让模型“记住所有制度”，而是让系统能指出当前项目、当前时点适用的规则，展示证据，并在规则不确定时把确认任务交还给 Owner。
>
> 当前数据均为青禾、云帆虚构样例。不要将其视为真实报销政策。项目密钥通过环境变量或终端输入提供，不要提交密钥、真实业务资料或本机数据库。

## 目录结构

```text
agent-harness/
├── agent_harness/                 # 产品运行时
│   ├── __init__.py
│   ├── __main__.py                # python -m agent_harness 入口
│   ├── cli.py                     # 接入、问答、反馈、发布、trace 命令
│   ├── harness.py                 # 授权检索、条款裁决、回答校验、工单
│   ├── hybrid.py                  # 限域混合检索、候选证据校验、治理
│   ├── embeddings.py              # 本地中文 BGE 向量
│   ├── followup.py                # 续答、事项恢复、项目/日期解析
│   ├── model_client.py            # DeepSeek API 客户端、响应和模型 trace
│   └── schema.sql                 # SQLite 表结构和 FTS5 索引
├── evaluation/                    # 对照实验及回归验收入口
│   ├── compare_d04.py             # D04 单题三路对照
│   ├── compare_dev.py             # 15 个开发场景批测
│   ├── compare_holdout.py         # 四组封存集对照及冻结版校验
│   ├── run_blind_bare.py          # 同一盲测题集的无检索裸答基线
│   ├── merge_blind_bare.py        # 校验封存哈希并补齐四组报告
│   ├── verify_synonyms.py         # 8 题 BM25/BGE 同义改写消融
│   ├── verify_public_docs.py      # 异领域公开文档接入验证
│   ├── verify_cli.py              # 接入到更新的闭环回归
│   ├── verify_conflict.py         # 同级冲突和 Owner 工单验证
│   ├── verify_followup.py         # 多轮续答验证
│   ├── verify_receipt.py          # 电子回执、权限和补证验证
│   └── verify_hybrid.py           # 混合检索开发对照与治理回归
├── tests/                          # 单元回归
│   └── test_badcases.py
├── 补贴审批仿真包/                 # 虚构材料、清单和测试数据
│   ├── config/manifest.json
│   ├── corpus/R0/                  # 初始知识快照
│   ├── fixtures/R1/Q06.md          # 青禾规则更新材料
│   ├── eval/dev/                   # 开发集题目与判分数据
│   ├── eval/holdout/               # 封存集题目与判分数据
│   └── grading/ledger.jsonl        # 评测程序使用的判分底稿
├── runs/                           # 保留的运行结果、trace、badcase
│   └── eval-frozen/{v1,v2}/        # V1/V2 冻结源码和版本校验信息
├── README.md
├── 知识问答开发与验收约定.md        # 业务、验收细则和参赛规划
├── requirements.txt
├── requirements-hybrid.txt        # 向量模型的本地运行依赖
├── .gitignore
└── .gitattributes
```

## 业务问题与原型边界

演示问题：**“青禾今天执行哪条物料规则？群里说改了，系统凭什么改答案？”** 青禾与云帆都有项目专属规则；普通成员可提出变更，但只有对应 Owner 能确认发布。回答需区分待确认提议、已签发但未生效规则、当前规则及历史规则。

本原型重点处理项目空间、身份读权限、规则时效、版本替代、来源引用、同级冲突、主动澄清、Owner 工单、更新回归和运行审计。知识解析采用面向仿真语料的 Python 规则/词典逻辑；它不是面向任意文件的通用知识管理平台，也没有生产级身份认证或并发部署能力。

## 技术实现

| 层 | 当前实现 | 边界/说明 |
|---|---|---|
| 运行与命令 | Python 3.12、`argparse`、显式 Harness 流程 | CLI 是正式验收入口；Web 工作台通过 FastAPI 调用同一套逻辑 |
| 存储 | SQLite、事务、FTS5、JSON/JSONL 测评记录 | 单机原型，不含服务端并发和备份运维 |
| 检索 | Harness 模式按 ACL、目标项目及通用空间、知识快照和有效区间过滤，再做 BM25 + 本地 BGE 余弦召回，用 RRF 合并 | 使用当前候选让模型区分事项。已替代、未来生效或已到期条款正文不参与检索和送模 |
| 规则治理 | 文档/条款原文锚点、项目、权限、签批、生效时点、替代关系、Owner 与发布快照 | 条款抽取适配当前合成资料，任意新格式需人工补解析和回归题 |
| 模型 | 可选 DeepSeek Chat Completions；用模型生成结构化输出，Python 核验条款、数值、单位和引用 | 本地模板可作为回退；API 依赖网络、凭据、模型可用性和调用费用 |
| 可观测性 | 以 `run_id` 关联步骤、实际候选/证据、模型输入输出、耗时、token、工单和发布 | trace 可能含问题和业务原文；仅用于本地/参赛虚构数据，勿上传真实敏感内容 |
| 测评 | CLI 闭环、冲突、续答回归；开发集与四组封存集对照 | 小样本结果只对当前样例和模型配置成立，不能外推生产效果 |

## 安装与运行

要求 Python 3.12，SQLite FTS5 可用。所有命令从仓库根目录运行。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-hybrid.txt
$env:DEEPSEEK_API_KEY = "你的个人 API Key"
python -m agent_harness ingest
python -m agent_harness ask --actor dual --workspace qinghe --as-of 2026-11-22T10:00:00+08:00 "青禾收场后两个人打一辆车，最高报多少？"
```

`ingest` 和日常问答默认使用根目录 `local.sqlite3`。可在子命令前加 `--db <路径>` 使用指定数据库。`--actor`、`--workspace` 是本地仿真身份，不构成生产认证。`--as-of` 必须显式指定带时区的业务时间；可用 `--release` 固定知识快照。接入清单和仿真材料位于 `补贴审批仿真包/`。

默认问答使用 `auto`。需离线演示时，可显式加 `--mode template`。

### Web 工作台

React、Vite 和 Tailwind CSS 提供知识问答、接入与 Owner 审核、规则时间线和测评对照四个工作区。启动命令和青禾物料规则发布演示见 [前端运行说明](frontend/README.md)。

### 调用模型

```powershell
$env:DEEPSEEK_API_KEY = "你的个人 API Key"
$env:DEEPSEEK_MODEL = "deepseek-flash"
python -m evaluation.compare_d04 --prompt-key
```

也可不设置密钥环境变量，让脚本在终端安全提示输入。不要把密钥写进代码、Markdown、trace 或提交记录。`compare_d04` 执行裸模型、普通 RAG 和 Harness 的同题对照；每次实验写入新的 `runs/` 子目录。

### 常用命令

```powershell
# 空库闭环回归，生成新运行目录
python -m evaluation.verify_cli

# 冲突工单和证据关联回归
python -m evaluation.verify_conflict --output runs/conflict-replay

# 续答、日期、切项目回归
python -m evaluation.verify_followup --output runs/followup-replay

# 电子回执常规问答和异常补证，不调用模型
python -m evaluation.verify_receipt --mode harness --output runs/receipt-replay

# 开发集三组对照；每次运行保留新记录
python -m evaluation.compare_dev --prompt-key

# 冻结版四组封存集对照
python -m evaluation.compare_holdout --prompt-key --output runs/holdout-replay

# 单元回归
python -m unittest discover -s tests -v
```

评测脚本运行结果以本次生成的目录和摘要为准；不要覆盖旧目录。`runs/` 中已纳入版本管理的历史运行作为证据归档。API 凭据和数据库文件由 `.gitignore` 排除。

### 混合检索 Harness

```powershell
python -m pip install -r requirements-hybrid.txt
python -m agent_harness ask --mode harness --actor dual --workspace qinghe --as-of 2026-11-20T00:00:00+08:00 "青禾把冷链样品和活动物料一起寄，一单最高报多少？"
python -m evaluation.verify_hybrid --prompt-key --compare-bm25 --output runs/hybrid-replay
```

`--mode hybrid` 和 `--mode harness` 等效。首次运行下载固定版本的中文 BGE ONNX 权重，向量在本机计算。开发评测中的 `scoped_bm25` 与混合路径使用同样的 ACL、项目、时点和生成校验，用于测量向量检索的增量。[BGE ONNX 模型](https://huggingface.co/Xenova/bge-small-zh-v1.5)

模型根据当前候选选择事项与原文片段。Python 核对候选引用、逐字引文和金额，并保留可执行规则与非正式线索的区分。问句省略事项时只继承上一轮用户问题，再按当前项目、时点和快照取证。现有数据的生效区间来自正式条款格式及签发元数据。新增文档格式需要核对接入时抽取的开始、结束和替代关系。测试报告分别列出覆盖、范围过滤和指定治理回归的结果。

开发复测中，限域 BM25 和混合检索的答复覆盖均为 14/14，候选与送模范围治理均为 14/14，混合检索的重点回归为 16/16。[混合检索开发复测与 trace](runs/hybrid-dev-05/开发复测.md)

北辰、鹭洲新 20 题同一封存集补齐了四组对照：通用大模型裸答整题 0/20、普通 RAG 3/20、限域 BM25 Harness 20/20、BM25+BGE Harness 20/20。裸答没有收到内部知识材料；其覆盖为 0/17、共同治理 44/48。普通 RAG 为 13/17、24/48；两个 Harness 都是 17/17、48/48。该题集在首轮三组运行后已揭盲，裸答属于同题补列，不是独立新盲测。 [四组盲测报告](runs/blind-eval-01/盲测报告.md) · [裸答逐题记录](runs/blind-bare-02/裸答基线.md)

### 自动选择快慢路径

`auto` 先按权限、项目、时点和快照限定范围，再用 BM25 + BGE 混搜并请求一次模型。正式条款、引用和金额校验通过，且引用中没有转引或待确认线索时直接作答。首轮缺证、引用指向其他文件、需要补证或出现规则冲突时，进入 `tool_agent`，最多执行三次工具调用。现有权限拦截在检索之前执行。trace 中的 `auto_route` 记录路径和触发原因。首轮耗时受本地检索、模型启动及网络影响。

```powershell
python -m evaluation.verify_tool_agent --mode auto --output runs/auto-replay --prompt-key
```

复测通过 6/6 道开发题和 16/16 步治理回归，快路径的耗时中位数为 0.80 秒。 [快慢路由复测](runs/auto-dev-02/快慢路由复测.md)

### 多步工具实验

使用 `--mode tool_agent` 试跑模型主动追证。模型最多发起三次可执行工具调用，最多完成四次模型请求。搜索给出编号和摘录，阅读工具开放授权且有效的条款全文，换词搜索复用限域 BM25。替代链只附有读权的历史元数据。补证工具先返回待提交的提议，程序校验最终回答后登记去重工单。trace 包含工具请求、返回证据、每次新增的引用编号和结束原因。

```powershell
python -m agent_harness ingest
python -m agent_harness ask --mode tool_agent --actor dual --workspace qinghe --as-of 2026-11-22T10:00:00+08:00 "青禾场地可退押金找谁批？"
python -m evaluation.verify_tool_agent --output runs/tool-agent-replay --prompt-key
```

对照脚本从盲测冻结目录加载限域 BM25，使用新编的追证题和已揭盲的权限、冲突、续答、发布、电子回执回归。6 道开发题从冻结基线的 1/6 提升到 6/6。重点回归 16/16，回执 8/8。[多步工具实验报告](runs/tool-agent-03/实验报告.md)

## 从原始文本生成待复核候选

`ingest-raw` 接受无标签 UTF-8 TXT 和 Markdown，使用 DeepSeek 查找项目、签发或提议信号、发言人和生效时间。结果保留原文摘录、字符位置和文件哈希，缺少明确依据的字段留空，拟生效时间单独标记。命令在指定目录生成待复核 JSON，再由下方的审核发布流程进入正式快照。 [长文、纪要和群聊验证](runs/raw-ingest-dev-02/验证报告.md)

```powershell
python -m agent_harness ingest-raw evaluation/fixtures/raw-ingest/巡展工作台产品说明.md evaluation/fixtures/raw-ingest/周五复盘随记.txt evaluation/fixtures/raw-ingest/撤场群聊摘录.txt --output runs/raw-ingest-replay --prompt-key
```

### 审核与发布

`review-import` 用原文复核抽取 JSON 的哈希、摘录和字符位置，导入指定且有读权的项目。 `review-list` 输出待复核、已审核和已发布的候选。审批只能由对应项目 Owner 操作，可填写正式正文、事项、生效时点和金额单位。若同事项只有一条有效旧规则，程序会记录替代关系，若有多条则要求指定 `--replaces`。发布要求当前审核版本，事务内更新快照、索引和候选终态。

```powershell
python -m agent_harness ingest
$draft = python -m agent_harness review-import --actor dual --workspace qinghe --source evaluation/fixtures/raw-ingest/巡展工作台产品说明.md --artifact runs/raw-ingest-dev-02/001-44c3eb698ec7.json | ConvertFrom-Json
python -m agent_harness review-list --actor q_owner --workspace qinghe
$approval = python -m agent_harness review-approve --actor q_owner --candidate $draft.candidates[0] --family kit --effective-from 2026-11-29T09:30:00+08:00 --amount 360 --unit 场 | ConvertFrom-Json
python -m agent_harness review-publish --actor q_owner --candidate $approval.candidate --revision $approval.revision
python -m agent_harness ask --actor dual --workspace qinghe --as-of 2026-11-29T09:30:00+08:00 "青禾普通场次的现场物料采购按现行规则每场上限多少？"
```

默认 `auto` 答复的 `sources` 提供原文件名、SHA-256、原文和从零开始的字符区间 `[start,end)`。原始提议和 Owner 修订的正式规则分别保存，修订后的正式正文可能与原文摘录不同。要一键验证完整流程和 16 步治理回归，可运行 `python -m evaluation.verify_raw_publish --output runs/raw-publish-replay --prompt-key`。 [审核发布复测](runs/raw-publish-dev-02/审核发布复测.md)

### 飞书文档变更

1. 在飞书开放平台创建自建应用，为它开通文档读取和文件编辑事件权限。给应用授予演示文档的访问和订阅权限，或者使用具备该文档权限的用户凭据。长连接进程使用 `FEISHU_APP_ID` 和 `FEISHU_APP_SECRET`。文档读取和订阅需要使用用户身份时，另配 `FEISHU_USER_ACCESS_TOKEN`。
2. 运行下方的长连接进程。在开发者后台选择「使用长连接接收事件」，添加文件编辑事件 `drive.file.edit_v1`，并发布已配置的应用版本。长连接接收无需公网回调地址。 [飞书事件订阅](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/event-subscription-guide/event-subscriptions) · [文件编辑事件](https://open.feishu.cn/document/server-docs/docs/drive-v1/event/list/file-edited)
3. 启动 [Web 工作台](frontend/README.md)，切换到青禾负责人林岚，在「审核发布 → 飞书文档变更」绑定一份飞书新版文档。绑定时保存基线并订阅该文档。保持页面打开，再到飞书修改段落。接收进程按事件 ID 去重，只读取事件对应的文档，网页每 3 秒刷新已保存的 Diff。点击「送审此段」后，沿用现有核准和生效时点流程。

```powershell
python -m pip install -r requirements-feishu.txt
python -m agent_harness ingest
python -m agent_harness feishu-listen
# 可在另一个终端查看或绑定，两边使用同一数据库和应用配置
python -m agent_harness feishu-bind --actor q_owner --workspace qinghe --url https://YOUR_TENANT.feishu.cn/docx/YOUR_DOC_ID
python -m agent_harness feishu-history --actor dual --workspace qinghe --document YOUR_DOC_ID --from 2026-11-28T12:00:00+08:00 --to 2026-11-28T18:00:00+08:00
python -m agent_harness ask --actor dual --workspace qinghe --as-of 2026-11-29T10:00:00+08:00 "昨天下午青禾补贴通知谁改了哪一段？"
```

工作台和 CLI 默认共用仓库根目录的 `local.sqlite3`，也可以在两边设置同一个 `AGENT_HARNESS_DB`。通过工作台绑定文档时，启动 FastAPI 的终端也需要同一套飞书凭据。

群聊问答复用同一个长连接。在飞书后台为应用添加「接收消息」事件 `im.message.receive_v1`，开通接收群聊 @机器人消息及以应用身份发送消息的权限，发布应用后把机器人加入测试群。启动接收进程前设置 `FEISHU_GROUP_ID` 为该群的 chat_id，机器人使用青禾项目和青禾执行身份，以离线模板回答并引用当前规则。未设置群 ID 时，首次收到群消息会在接收进程日志中显示群 ID，设置后重启接收进程即可。

需要 HTTP 回调时，使用 `feishu-serve` 代替 `feishu-listen`，设置 `FEISHU_VERIFICATION_TOKEN`，并将公网 HTTPS 的 `POST /webhooks/feishu` 转发到默认本机地址 `127.0.0.1:8765`。飞书后台启用事件加密时，另设 `FEISHU_ENCRYPT_KEY` 并安装 `cryptography`。

变更记录包含前后版本、段落 ID、前后原文、文档链接和飞书事件时间。事件携带的操作者显示为通知证据，段落归属与修改时间显示为未确认。可选的 `FEISHU_OPERATOR_NAMES` 是 ID 到显示名的 JSON 映射。评论和回复通知 `drive.notice.comment_add_v1` 按文档保存通知元数据，可用 `FEISHU_ACTOR_OPEN_IDS` 配置项目成员到飞书 Open ID 的 JSON 映射。查询只向匹配的通知接收人返回该讨论记录。按用户身份接收评论通知时，还需在飞书侧开通对应的用户云文档事件订阅。 [飞书事件订阅](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/event-subscription-guide/event-subscriptions) · [文档及块 API](https://open.feishu.cn/document/ukTMukTMukTM/uUDN04SN0QjL1QDN/docs) · [飞书官方 SDK 事件字段](https://github.com/larksuite/oapi-sdk-go/blob/v3_main/service/drive/v1/model.go)

下列命令将需要更新规则的段落送审。可选的 `--extract` 仅将变化后的段落和相邻上下文发给抽取模型，并核对候选摘录位于变化后的段落中。演示中的变更 ID 和候选 ID 从上一条命令输出取得。

```powershell
python -m agent_harness feishu-stage --actor dual --change CHANGE_ID
python -m agent_harness review-approve --actor q_owner --candidate CANDIDATE_ID --family kit --effective-from 2026-11-29T09:30:00+08:00 --amount 360 --unit 场 --rule-text "青禾普通场次的现场物料采购，每场上限 360 元。加急场次单独核准，本条不规定其金额。"
python -m agent_harness review-publish --actor q_owner --candidate CANDIDATE_ID --revision 1
python -m agent_harness ask --mode template --actor dual --workspace qinghe --as-of 2026-11-29T09:30:00+08:00 "今天每场能报多少？"
```

本地复验用 `python -m unittest tests.test_feishu -v`。测试通过 HTTP 投递模拟飞书回调，验证发布前仍回答 300 元，发布后从指定生效时刻起回答 360 元。

## 已完成的最小闭环

| 环节 | 当前行为 | 可检查证据 |
|---|---|---|
| 接入 | 从清单将 R0 文档及条款锚点写入 SQLite；重复接入回归检查幂等性 | `evaluation/verify_cli.py`、`runs/cli-conflict-regression/` |
| 问答 | 先按身份和项目限域检索，再按事项检查条款、版本和业务时间；答案关联原文证据 | 每轮 `trace.jsonl` 和 `result.json` |
| 反馈 | 根据问答运行创建补证/确认工单，并关联来源运行和争议证据；重复问题复用待处理工单 | `evaluation/verify_conflict.py`、`runs/conflict-dev-v1/` |
| 更新 | Owner 确认后发布新快照；生效前后按业务时间选规则，可回放旧快照 | `evaluation/verify_cli.py`、`runs/cli-02/` |
| 回归 | 更新前后运行断言，保留回答、证据、trace、badcase 和 SQLite 终态 | `runs/` 中各次回归与测评目录 |

同项目同事项的同级有效规则金额冲突、没有替代关系时，当前实现并列证据、暂停给出确定金额并建立 Owner 确认工单。续答可恢复上一轮事项，在切换项目或业务日期后重新授权检索与取证；“生效之后”查找可用的签发/生效信息，无法唯一确定时转为澄清。

## 已有测评记录（不是未来承诺）

- **8 道大白话同义词题**。限域 BM25 前三条召回 5/8、回答通过 6/8，加 BGE 后分别为 8/8 和 8/8。 [消融报告](runs/synonym-ablation-01/消融报告.md)
- **公开文档**。用 Kubernetes 完整中文手册和国家博物馆开放公告节选验证抽取、审核、发布和默认 `auto` 问答。两条预定证据均能回到原文字符位置。 [公开文档复测](runs/public-doc-dev-02/公开文档验证.md)

以下均是已保存的历史运行，不是对未来运行结果的保证：

- 本地闭环回归：34/34 项断言通过；独立冲突场景回归：9/9 项检查通过。
- 15 个开发场景：V1 全量逐轮自动通过 11/18；V2 只针对 D10 增加“提议金额作为次级证据”的机制后为 12/18。
- 冻结后的 20 个封存场景四组实验：裸模型、普通 RAG、Harness V1、Harness V2 的整题自动通过数经复核分别为 1/20、9/20、3/20、3/20。V2 相较 V1 未新增通过，也未出现新的退化场景。该结果说明当前 Harness 在该封存集上没有超过普通 RAG；不能用开发集提升替代这一结论。
- V3 续答新用例：本地模板运行记录 14/14，真实模型记录 15/15；旧 T20 的 mock 回归记录 10/10 步。

报告和逐题轨迹：[`runs/dev-deepseek-v1-full/`](runs/dev-deepseek-v1-full/) · [`runs/dev-deepseek-v2-full/`](runs/dev-deepseek-v2-full/) · [`runs/holdout-deepseek-01/`](runs/holdout-deepseek-01/) · [`runs/v3-followup-deepseek/`](runs/v3-followup-deepseek/) · [`runs/v3-t20-regression/`](runs/v3-t20-regression/)。判分与统计限于这些运行时保存的规则和自动检查；语义判断须阅读题目、回答及引用原文。

## 评测设计与复验原则

| 组别 | 实验路径 | 主要对照问题 |
|---|---|---|
| 裸模型 | 同模型直接回答，不提供内部知识材料 | 是否猜测内部规则、能否承认信息缺口 |
| 普通 RAG | 在该身份可读材料中全局检索，给模型原文 | 是否混淆项目、时效版本和来源权威度 |
| Harness V1 | 空间/权限过滤、规则裁决、证据约束与异常处置 | 治理机制对正确性、越权、追问和成本的影响 |
| Harness V2 | 固定 V1，只加入由开发集失败支持的一项变化 | 同题修复是否有效，是否引入回归 |

四组应固定模型及参数、题目、业务时间和评分规则；每题使用可比较的知识快照。报告整题成功数/分母、项目/权限泄露、时效与引用正确性、澄清/补证/冲突动作、错误引用、时延、token、调用次数和人工确认数。任务需要引用但组别不提供引用时，相关指标记 `N/A`。逐题保留实际输入、回答、证据、trace 和坏例，不因失败而删除。

35 个场景按常规问答、跨项目与权限、版本时效、权威冲突与例外、多轮澄清、补证与更新分布于开发集和封存集；题面及判分细则见 [`补贴审批仿真包/README.md`](补贴审批仿真包/README.md)。封存集只用于冻结版本后的比较，不据其调参；如重新优化，应新建版本并重新生成或另行封存验证集。

电子回执是新增的常规业务场景。系统按项目权限和业务日期读取已签发的通用条款，回答附件栏、纸本与受理编号问题。回执遗失或询问替代凭证时，系统说明缺证并登记可复用的 Owner 补证单。定向复测从 2/8 提升至 8/8，Harness 模式也通过 8/8。[失败分析与复测](runs/receipt-dev-after/复测报告.md)

## 待办与排期

下表是接下来要完成的事项。完成状态以代码、运行记录和交付件为证；未完成项不会被描述成已实现。日期是原型冲刺的建议执行窗口，可按实际开发进度调整。

| 优先级/窗口 | 待办 | 验收产物/完成标准 | 当前状态 |
|---|---|---|---|
| P0 · 11/28–11/29 | 补齐电子回执流程（D01、D03） | 复用已签发条款，增加正常提交、遗失补证、读权和日期定向用例，复跑已有闭环、冲突、续答 | 已完成本地定向复测 |
| P0 · 11/30–12/01 | 跑新增用例并定位失败，完善自动判分与 badcase 根因记录 | 新的开发集报告、逐轮 trace、保留所有失败记录；明确指出失败来自检索、规则裁决、生成或工单 | 待办 |
| P1 · 12/02–12/03 | 从真实开发失败中选一个问题做单项改进 | 先同题复现，再只改一个机制；提交改动前后对照和旧用例回归，不触碰封存题调优 | 待办 |
| P1 · 12/04 | 冻结候选版本并做新一轮可复验评测 | 固定源码、模型配置与知识快照哈希；保留评测命令、逐题结果、trace、badcase 和运行摘要 | 已完成北辰、鹭洲新题盲测，结果见上文 |
| P1 · 12/05 | 从干净数据库重放接入—问答—反馈—Owner 发布—时点切换—回归 | 新运行目录可从命令复现；检查旧快照、重复反馈/发布、权限隔离和工单终态 | 待办；已有闭环证据，需交付前再重放 |
| P1 · 12/05–12/06 | 整理参赛交付文档 | 一份 Markdown 收录业务方案、架构、关键 Prompt/配置、仿真材料说明、运行记录、测评结果、限制、排期及 AI/本人贡献；于 12/06 23:59 前提交 | 待办 |
| P2 · 演示界面 | React 工作台 | 复用 Python 服务展示问答取证、Owner 审核发布、规则时间线与测评 | 已实现，见前端运行说明 |
| P2 · 新题盲测后 | 决定是否长期保留向量召回 | 固定治理与生成逻辑，对比限域 BM25 和混合检索的召回增益、答复覆盖及运行成本 | 已实现并完成开发对照，待盲测决定 |
| P3 · 原型后 | 生产化身份认证、审计访问控制、并发与备份、真实文档接入治理 | 独立上线设计、威胁分析、权限审计和运维计划 | 本次 10 天原型不实现 |

### 执行约束

1. 每次能力修改先加独立失败用例，运行后记录新目录；禁止覆盖历史 runs 或删 badcase。
2. 优化只根据开发集选择；封存集冻结后仅用于报告，不作为反复调参集。
3. 每次正式测评记录模型 ID/参数、源码版本、知识快照、判分口径及是否有重试；模型服务差异需显式标注。
4. 出现效果回退时保留失败现场，先定位根因再决定回滚；不要通过放宽判分掩盖问题。
5. 参赛演示优先保证一条可现场复验的业务闭环和真实对照数据，界面只在关键验收稳定后投入。

## 文档导航

- [项目决策记录](项目决策记录.md)：从立项到混合检索的关键取舍、备选方案、实测依据和改选条件。

- [`知识问答开发与验收约定.md`](知识问答开发与验收约定.md)：完整业务需求、五步流程图、验收标准、现场操作和测评细则。
- [`补贴审批仿真包/README.md`](补贴审批仿真包/README.md)：虚构语料、35 道场景和判分说明。
- [`runs/`](runs/)：保留的执行记录、原始 trace、badcase、冻结版本和历史报告。
