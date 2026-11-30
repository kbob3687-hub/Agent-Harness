# Agent Harness · 活动补贴规则问答

Agent Harness 是一个面向多项目运营团队的知识问答原型。它根据**提问人的权限、目标项目和业务时点**查找适用的补贴规则，给出答案和原文引用。规则冲突时，系统会并列证据并交由项目负责人（Owner）确认。

以青禾项目的现场物料采购为例，初始规则上限为 **300 元/场**。运营成员可以反馈答案过时，也可以把飞书变动段落送审。Owner 核准并发布 **360 元/场**的新规后，同一个问题会从指定生效时刻起返回新金额，旧快照仍可回放。

## 快速开始

从仓库根目录运行。CLI 离线演示需要 Python 3.12 和支持 FTS5 的 SQLite，无需模型密钥或向量权重。

```powershell
$env:AGENT_HARNESS_DB = Join-Path ([System.IO.Path]::GetTempPath()) ("agent-harness-demo-" + [guid]::NewGuid() + ".sqlite3")
python -m agent_harness ingest
python -m agent_harness ask --mode template --actor dual --workspace qinghe --as-of 2026-11-22T10:00:00+08:00 "青禾普通场次的现场物料采购按现行规则每场上限多少？"
```

第一条 Python 命令接入初始快照 `R0`。问答返回 `status: answer`、`amount: 300`、引用 `Q01#kit` 和审计编号 `run_id`。未设置 `AGENT_HARNESS_DB` 时默认使用仓库根目录的 `local.sqlite3`。

- `--actor` 选择仿真身份，`--workspace` 指定目标项目，`--as-of` 接受带时区的业务时间。
- `--release R0` 固定快照，`--continue-from RUN_ID` 续接同一身份的上一轮问答。
- 运行 `python -m agent_harness --help` 查看接入、问答、反馈、发布和审计命令。

### Web 工作台

工作台使用 React、Vite 和 FastAPI，提供问答取证、过时反馈、Owner 审核发布、规则时间线和历史测评。需要 Python 3.12，以及满足前端锁文件要求的 Node.js（20.19+ 的 20.x，或 22.12+）。

在仓库根目录启动后端。沿用上面的终端可以复用演示库，空库在首次访问 API 时会自动接入 `R0`。

```powershell
python -m pip install -r requirements-web.txt
python -m uvicorn agent_harness.web_api:app --host 127.0.0.1 --port 8000
```

另开终端，从仓库根目录启动前端。

```powershell
cd frontend
npm ci
npm run dev
```

打开 [本地工作台](http://127.0.0.1:5173)，选择青禾项目和「离线模板」，查询上面的物料问题。接着可在工作台反馈过时、切换到青禾负责人林岚、核准并发布内置材料中的候选规则，再复验生效前一秒与生效时刻的答案。[完整工作台演示](frontend/README.md)

## 问答如何取证

| 环节 | 系统行为 |
| --- | --- |
| 限定检索范围 | 按身份读权、目标项目、通用空间、知识快照和业务时点过滤候选。 |
| 召回并核验 | 用 SQLite FTS5/BM25 和本地 BGE 召回候选，检查规则是否有效、引用是否来自当前候选，以及原文、金额和单位能否对应。 |
| 澄清与补证 | 条件不完整时追问。同级有效规则冲突且缺少替代关系时，暂停给出确定金额，并关联证据生成 Owner 确认工单。 |
| 提交变更 | 原始 TXT、Markdown 或飞书变动段落可生成待复核候选。Owner 核准正式规则和生效时间后发布新快照，保留原文依据与替代关系。 |

`ask` 默认使用 `auto`，先执行限域混合检索和一次模型问答。在证据不足、需要转引或出现规则冲突时，转入最多三次工具调用的追证流程。启用该模式需安装 `requirements-hybrid.txt` 并在当前终端设置 `DEEPSEEK_API_KEY`。BGE 权重首次使用时下载，向量在本地计算。原始文本的模型抽取使用 `ingest-raw`，生成的候选可通过 `review-import`、`review-approve`、`review-publish` 逐步发布。[抽取、审核和发布复测](runs/raw-publish-dev-02/审核发布复测.md)

### 飞书文档变更

1. 在飞书开放平台配置自建应用，授权读取和订阅演示文档。选择长连接接收事件，添加 `drive.file.edit_v1` 并发布应用版本。
2. 在接收进程所在终端设置 `FEISHU_APP_ID` 和 `FEISHU_APP_SECRET`。读取或订阅需要使用用户身份时，另设 `FEISHU_USER_ACCESS_TOKEN`。同时使用工作台时，让 FastAPI 使用同一数据库和飞书凭据。

   ```powershell
   python -m pip install -r requirements-feishu.txt
   python -m agent_harness ingest
   python -m agent_harness feishu-listen
   ```

3. 在工作台切换到项目 Owner，在「审核发布 → 飞书文档变更」绑定一份已授权的飞书新版文档。绑定时把已读取的文本段落写入问答索引。以前绑定的文档可以重新绑定一次补索引。用「查原文：关键词」核对段落和飞书链接。修改文档后，工作台会显示变动段落的前后原文。点击「送审此段」，再核准并发布。CLI 对应入口为 `feishu-bind`、`feishu-history` 和 `feishu-stage`。

变更历史保留飞书事件时间、文档链接、版本和段落差异。事件携带的操作者是通知证据，具体段落的修改人和修改时间仍需确认。评论与回复通知可订阅 `drive.notice.comment_add_v1`，查询时按 `FEISHU_ACTOR_OPEN_IDS` 匹配通知接收人。

### 青禾群聊问答

添加 `im.message.receive_v1`，授权接收群聊 @机器人消息和以应用身份发送消息，将机器人加入青禾演示群。启动现有工作台和 `feishu-listen`（或 `feishu-serve`），两个进程使用同一数据库。机器人只受理演示群内明确 @它的文字问题，调用现有的 `POST /api/ask`，通过 Harness 的 `auto` 路由检索群共享资料。直接证据通过校验时用一次模型调用总结。需要追证时最多调用三次工具。

| 环境变量 | 设置位置与用途 |
| --- | --- |
| `FEISHU_GROUP_ID` | 工作台与接收进程使用同一个飞书群 ID（`oc_…`），仅接收该群 @ 机器人消息 |
| `FEISHU_BOT_OPEN_ID` | 接收进程使用机器人的 Open ID（`ou_…`），以核对 @对象 |
| `FEISHU_GROUP_API_TOKEN` | 两个进程使用同一个随机密钥，对群问答转发鉴权 |
| `FEISHU_GROUP_API_KEY` | 普通群问答的服务端模型密钥，默认读取 `DEEPSEEK_API_KEY`。未配置时明确提示模型不可用 |
| `FEISHU_GROUP_ACTOR` | 群问答使用的服务端角色。角色必须具有相应项目的成员资格 |
| `AGENT_HARNESS_PROJECT_CONFIG` | 部署方维护的项目 JSON 路径，可声明 `spaces`、`actors` 和 `memberships`。结构见 `config/feishu_projects.json` |
| `FEISHU_GROUP_SOURCE_FOLDER` | 群资料的飞书云空间文件夹链接。配置后，每次问答以该文件夹及子文件夹中机器人当前可读的 Docx 为准，自动入库新文档，移除或失权的文档退出群检索 |
| `FEISHU_GROUP_SOURCE_DOCS` | 逗号分隔的飞书新版文档链接。适用于逐篇授予机器人权限的群。配置后，群问答只使用链接清单中机器人当前可读的文档，每次问答逐篇校验并索引新文档 |
| `FEISHU_GROUP_PROJECTS` | 静态资料模式的群授权项目列表，仅在文档链接清单和资料文件夹均未配置时使用 |
| `FEISHU_GROUP_SHARED_DOCS` | 静态资料标识列表，以逗号分隔，例如 `Q01,docx:YOUR_DOC_ID`。文件夹模式额外接受显式共享的内置资料，文档链接清单模式以清单为准 |
| `FEISHU_GROUP_QA_URL` | 接收进程的问答地址，默认 `http://127.0.0.1:8000/api/ask` |
| `FEISHU_GROUP_DEMO_PACK` | 可选。工作台加载独立的联展群问答索引。群里用「联展：」开头提问 |
| `FEISHU_GROUP_DEMO_API_KEY` | 可选。仅工作台的联展群问答使用，用于 DeepSeek Tool Calling |
| `FEISHU_WORKBENCH_URL` | 启用卡片的工作台跳转按钮时，填写演示群成员可以打开的工作台 HTTPS 首页 |

本地联调建议用 `python -m agent_harness.feishu_dev` 统一启动 API 和长连接监听。修改后端代码、数据库 schema 或清单配置会重启两个子进程。环境变量由启动进程继承，变更环境变量后重启启动器。启动前先停止先前独立运行的 API 和监听进程。

配置文档链接清单时使用清单划定群资料范围。未配置清单时，资料文件夹及其子文件夹划定发现范围。机器人使用自己的飞书权限逐份确认可读性。项目文档沿用已有绑定，或匹配同名项目子文件夹和标题中的唯一项目名。无明确归属的资料需要先绑定。建立新项目时先注册项目并授予群问答角色成员资格。未核准的快照随飞书修订更新，已核准规则的变更进入原有审核流程。

在多项目群里发送「@机器人 今天每场现场物料能报多少？」会先询问项目。指定项目后，Harness 先查该项目的生效规则。证据不足时，补检已共享的通用规则和项目纪要。明确提到本群未绑定的项目时，机器人会说明无法确认该项目的规则。需要查看文档段落时，发送「@机器人 查原文：关键词」。来自共享飞书文档的已发布规则可通过卡片上的工作台按钮查看变更和生效日期。

机器人提出澄清问题后，同一用户可在 15 分钟内继续 @机器人。项目澄清可直接回复项目名，其他信息可在同一话题中回复，或用「补充：」开头。机器人会带上原问题重新检查当前项目和资料权限。

[飞书接收群消息](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/server-side-sdk/nodejs-sdk/handling-events) · [查询机器人信息](https://open.feishu.cn/document/client-docs/bot-v3/bot-overview) · [飞书消息回复](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/reply)

绑定文档的新段落和更新段落会自动进入审核。群里问相关规则时，卡片会显示已生效口径，以及该群共享文档中的待核准正文，附上飞书文档名和原文链接。新增事项发布后可用条款中的关键词查询。工作台仍能查看和处理候选。

已有飞书文档绑定后，由资料 Owner 核对索引版本和签发日期，再用 `feishu-classify --actor <owner> --document <id> --revision <版本> --source-type <sop|policy|minutes|archived> --effective-from <带时区的生效时点>` 标注来源。纪要仅作参考，归档来源可用「查原文」检索。问答共享仍按 `FEISHU_GROUP_PROJECTS` 和 `FEISHU_GROUP_SHARED_DOCS` 配置生效。

当群答复引用一条项目规则时，可以点「反馈有误」，填写新口径和出处。后端先核对共享飞书文档里能找到的证据，配置 `DEEPSEEK_API_KEY` 时会自动用模型核验。无法读取的聊天、会议或缺少模型配置的反馈会标记待人工核实。反馈和文档 Diff 共用审核列表。项目负责人可以驳回，或核准并发布。发布时校验新条款已进入有效索引，通知前通过群问答重跑原问题，并分别记录发布与群答复验的结果。两种处理结果都通过飞书私聊返回反馈人。飞书账号显示名来自 `FEISHU_OPERATOR_NAMES`。[团队部署与回归](evaluation/architecture-regression.md)

要在飞书审批，请在应用的「回调配置」启用长连接并添加卡片回传交互 `card.action.trigger`，然后发布应用版本。在接收进程设置 `FEISHU_ACTOR_OPEN_IDS`，例如 `{"q_owner":"ou_负责人在本应用中的ID"}`。系统向映射到的项目负责人私发卡片，只有该负责人可以点击「立即核准生效」。按钮以点击时刻为生效时点。飞书通知的操作者显示名可通过 `FEISHU_OPERATOR_NAMES` 配置。

也可用 `feishu-serve` 接收 HTTP 回调。设置 `FEISHU_VERIFICATION_TOKEN`，将飞书的 HTTPS 回调转发到本机 `127.0.0.1:8765` 的 `POST /webhooks/feishu`。启用加密回调时还需设置 `FEISHU_ENCRYPT_KEY` 并安装 `cryptography`。

## 测试与评测

```powershell
python -m unittest discover -s tests -v
python -m evaluation.verify_cli
```

单元测试覆盖问答路由、权限边界、原文核验、审核发布和飞书回调。安装 `requirements-feishu.txt` 后可额外运行飞书 SDK 的事件分发测试。闭环回归会生成新的运行目录，保留结果和 trace。

北辰、鹭洲两个虚构项目的 20 题封存集包含有效期切换、权限拒绝、规则冲突和多轮澄清。以下为同一批题的整题自动通过结果。[封存集报告与逐题记录](runs/blind-eval-01/盲测报告.md)

| 实验组 | 整题通过 |
| --- | ---: |
| 通用大模型裸答 | 0/20 |
| 普通 RAG | 3/20 |
| 限域 BM25 Harness | 20/20 |
| BM25 + BGE Harness | 20/20 |

裸模型列在揭盲后补跑。两种 Harness 在这批题上得分相同。更早的青禾、云帆封存集上，普通 RAG 的复核结果为 9/20，当时两个 Harness 版本均为 3/20。两轮结果分别适用于各自的题集、代码和模型配置。[早期封存集验收结论](runs/holdout-deepseek-01/验收结论.md)

## 仓库导航

| 路径 | 内容 |
| --- | --- |
| [agent_harness/](agent_harness/) | Python CLI、检索与规则裁决、SQLite、审核发布和飞书集成 |
| [frontend/](frontend/) | React 工作台 |
| [tests/](tests/) · [evaluation/](evaluation/) | 单元测试、闭环回归和对照评测脚本 |
| [补贴审批仿真包/](补贴审批仿真包/) | 虚构文档、知识快照、题目和评分材料 |
| [runs/](runs/) | 历史运行摘要、逐题结果、trace 和冻结版本 |

更多背景见 [知识问答开发与验收约定](知识问答开发与验收约定.md) 和 [项目决策记录](项目决策记录.md)。

项目使用虚构补贴规则和仿真身份，适用于本地演示和回归测试。身份选择依赖调用方传入的仿真标识，部署到真实团队前需要独立的认证和访问控制。Trace 可能包含问题、原文和模型输入输出，请勿提交真实业务数据、凭据或本地数据库。
