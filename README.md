# Agent Harness

一个面向多项目运营团队的知识问答与审核工作台，支持规则和业务资料的检索、引用与版本治理。活动补贴规则用于演示。

## 技术栈

| 部分 | 技术 |
| --- | --- |
| Web 工作台 | React、TypeScript、Vite、Tailwind CSS |
| 后端与命令行 | Python 3.12、FastAPI、Uvicorn |
| 存储与检索 | SQLite、FTS5 / BM25、本地 BGE 向量检索 |
| 模型接入 | DeepSeek，通过 OpenAI Python SDK 调用 |
| 飞书集成 | 飞书开放平台、`lark-oapi`、长连接事件订阅 |

## 为什么做这个项目

报销单要交了，手里的 SOP 写着物料每场最多报 **300 元**，飞书里刚收到的材料又写着 **360 元**。你得知道新材料有没有核准、这场活动发生在哪个生效时点，以及财务问起来时该给哪一段原文。

多项目团队里，同一个问题还可能因项目和身份而有不同答案。Agent Harness 把这些条件带进每一次查询。你可以直接问「青禾普通场次的现场物料采购每场上限多少？」，也可以顺着答案查到原文，看看这条规则何时生效、后来被哪一条替换。

如果大家发现规则过时了，也能从这条答案提交反馈，由项目负责人核对并发布新版本。

## 项目亮点

### 1. 先确定查什么范围，再找答案

系统根据提问人的读权、目标项目、业务时间和知识快照查找资料。权限不足时，在检索前拦截。条件缺失时，会追问影响结果的那一项。比如问电子回执能不能用截图代替，系统可能先确认你要报的是餐费还是交通费。

### 2. 答案能查原文，执行过程也看得见

回答附有条款引用，点开就能核对原文。每轮问答还会展示一张横向的 Harness 执行图。后端执行到哪个节点，页面就点亮哪个节点。补检、模型调用和工单处置等环节只有触发时才会亮起。点击高亮节点可以查看对应事件，也可以打开完整轨迹。

### 3. 有足够依据就直接答，遇到冲突就交人确认

自动路由先做限域混合检索。服务端会检查拟答的引用和同事项下生效的正式依据，再独立核验引文是否回答用户所问。需要补证或转引时，可进入最多三次工具调用的追证流程。多条正式依据相互冲突且仍可能适用于同一对象时，系统会并列依据并交由项目负责人确认。

### 4. 从发现规则过时，到验证新规生效

成员可以在答案下标记「答案过时」。负责人在「审核发布」里核对反馈、审核候选条款，并指定新规生效时间。「项目规则」页可以按日期查看有效条款和版本替代关系。

以青禾的物料采购为例，发布上限为 **360 元/场**的新规后，生效前一秒仍按 **300 元/场**回答，到了生效时刻才切换到新金额。用旧快照也能复验当时的答案。飞书文档的变动段落同样可以送入这套审核流程。[查看完整演示](frontend/README.md)

### 5. 评测数据可以自己核对

「评测看板」可以切换整题通过、答复覆盖、共同治理和指定条款召回四项指标。图表和表格读取仓库里的运行归档，保留分子和分母，并提供原始 JSON。也可以用当前的身份、项目、时点和快照运行同题对照。

## 启动方式

### 启动 Web 工作台

需要 Python 3.12、支持 FTS5 的 SQLite，以及 Node.js 20.19+（20.x）或 22.12+。

从仓库根目录启动后端。

```powershell
python -m pip install -r requirements-web.txt
python -m uvicorn agent_harness.web_api:app --host 127.0.0.1 --port 8000
```

另开一个终端，从仓库根目录启动前端。

```powershell
cd frontend
npm ci
npm run dev
```

打开 [本地工作台](http://127.0.0.1:5173)，在「问答」里点击「物料报销上限」，就能看到回答、规则依据和本轮执行轨迹。首次访问 API 时，空库会自动导入初始快照 `R0`。默认数据库是仓库根目录的 `local.sqlite3`，可以用 `AGENT_HARNESS_DB` 指向独立演示库。

### 用 CLI 跑一次离线问答

以下命令在 PowerShell 中运行，会新建一份临时数据库。离线模板无需模型密钥或向量权重。

```powershell
$demoDb = 'agent-harness-demo-' + [guid]::NewGuid() + '.sqlite3'
$env:AGENT_HARNESS_DB = Join-Path ([IO.Path]::GetTempPath()) $demoDb

python -m agent_harness ingest

python -m agent_harness ask `
  --mode template `
  --actor dual `
  --workspace qinghe `
  --as-of "2026-11-22T10:00:00+08:00" `
  "青禾普通场次的现场物料采购按现行规则每场上限多少？"
```

这条命令会返回 `amount: 300`、引用 `Q01#kit` 和本轮 `run_id`。用 `--release R0` 可以固定知识快照，用 `--continue-from RUN_ID` 可以续接同一身份的上一轮问答。运行 `python -m agent_harness --help` 可查看完整命令列表。

### 启用模型问答

使用自动路由或混合检索时，安装检索依赖。

```powershell
python -m pip install -r requirements-hybrid.txt
```

CLI 默认使用 `auto`，在启动终端设置 `DEEPSEEK_API_KEY` 即可使用。Web 工作台也可以在「设置 → 模型与演示」中填入会话密钥，再切换回答模式。BGE 权重在首次使用时下载，向量在本地计算。

## 飞书接入（可选）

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

### 飞书群问答

添加 `im.message.receive_v1`，授权接收群聊 @机器人消息和以应用身份发送消息，将机器人加入配置的项目群。启动现有工作台和 `feishu-listen`（或 `feishu-serve`），两个进程使用同一数据库。机器人只受理配置的群内明确 @它的文字问题，调用现有的 `POST /api/ask`，通过 Harness 的 `auto` 路由检索群共享资料。服务端独立核验引用和所问事项。需要追证时最多调用三次工具。

| 环境变量 | 设置位置与用途 |
| --- | --- |
| `FEISHU_GROUP_ID` | 工作台与接收进程使用同一个飞书群 ID（`oc_…`），仅接收该群 @ 机器人消息 |
| `FEISHU_BOT_OPEN_ID` | 接收进程使用机器人的 Open ID（`ou_…`），以核对 @对象 |
| `FEISHU_GROUP_API_TOKEN` | 两个进程使用同一个随机密钥，对群问答转发鉴权 |
| `FEISHU_GROUP_API_KEY` | 普通群问答的服务端模型密钥，默认读取 `DEEPSEEK_API_KEY`。未配置时明确提示模型不可用 |
| `FEISHU_GROUP_ACTOR` | 群问答使用的服务端角色。角色必须具有相应项目的成员资格 |
| `AGENT_HARNESS_PROJECT_CONFIG` | 部署方维护的项目 JSON 路径，可声明 `spaces`、`actors` 和 `memberships` |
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

已有飞书文档绑定后，由资料 Owner 核对索引版本和签发日期，再用 `feishu-classify --actor <owner> --document <id> --revision <版本> --source-type <sop|policy|minutes|archived> --effective-from <带时区的生效时点>` 标注来源。纪要可作为事实或提议的依据，正式要求需要已签发的来源。归档来源可用「查原文」检索。

当群答复引用一条项目规则时，可以点「反馈有误」，填写新口径和出处。后端先核对共享飞书文档里能找到的证据，配置 `DEEPSEEK_API_KEY` 时会自动用模型核验。无法读取的聊天、会议或缺少模型配置的反馈会标记待人工核实。反馈和文档 Diff 共用审核列表。项目负责人可以驳回，或核准并发布。发布时校验新条款已进入有效索引，通知前通过群问答重跑原问题，并分别记录发布与群答复验的结果。两种处理结果都通过飞书私聊返回反馈人。飞书账号显示名来自 `FEISHU_OPERATOR_NAMES`。[团队部署与回归](evaluation/architecture-regression.md)

要在飞书审批，请在应用的「回调配置」启用长连接并添加卡片回传交互 `card.action.trigger`，然后发布应用版本。在接收进程设置 `FEISHU_ACTOR_OPEN_IDS`，例如 `{"q_owner":"ou_负责人在本应用中的ID"}`。系统向映射到的项目负责人私发卡片，只有该负责人可以点击「立即核准生效」。按钮以点击时刻为生效时点。飞书通知的操作者显示名可通过 `FEISHU_OPERATOR_NAMES` 配置。

也可用 `feishu-serve` 接收 HTTP 回调。设置 `FEISHU_VERIFICATION_TOKEN`，将飞书的 HTTPS 回调转发到本机 `127.0.0.1:8765` 的 `POST /webhooks/feishu`。启用加密回调时还需设置 `FEISHU_ENCRYPT_KEY` 并安装 `cryptography`。

#### 从群聊结论发起规则确认

在规则结论所在的群或话题发送「@机器人 沉淀上述结论」。先设置 `FEISHU_GROUP_CAPTURE_PROJECT` 为该群允许沉淀的项目，`FEISHU_GROUP_ACTOR` 须是该项目成员。用 `FEISHU_ACTOR_OPEN_IDS` 映射项目 Owner，设置 `FEISHU_WORKBENCH_URL` 可从通知卡片打开对应候选。

机器人通过[飞书会话历史接口](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/list)读取该话题或群最近的文本发言，需要机器人在群内并具备读取历史消息的权限。普通群聊读取最近 15 分钟，话题读取最新一页。每次只处理命令之前的发言。配置的群问答模型提取规则草稿，服务端核对逐字原文后保存待审核候选，并向 Owner 私发卡片。Owner 在「审核发布」核对条款、适用范围和生效时点后发布。

## 评测与测试

北辰和鹭洲的封存集有 20 道题，涵盖规则生效与到期、权限拒绝、冲突和澄清。整题通过要求该题所有适用的覆盖与治理检查均通过。 多项目架构回归还会运行项目改名、编号和检索顺序变化等场景变体。多项目架构回归还会运行项目改名、编号和检索顺序变化等场景变体，见[回归与部署说明](evaluation/architecture-regression.md)。

| 实验组 | 整题自动通过 |
| --- | ---: |
| 通用大模型裸答 | 0/20 |
| 普通 RAG | 3/20 |
| 限域 BM25 Harness | 20/20 |
| BM25 + BGE Harness | 20/20 |

裸答是在揭盲后用同一批题补跑的。两种 Harness 在这组题上的成绩相同。在另做的 8 道同义改写题里，前 3 条证据命中数分别为 **5/8** 和 **8/8**。更早的青禾、云帆封存集中，按必答事实复核后，普通 RAG 通过 **9/20**，当时的两个 Harness 版本均为 **3/20**。各轮结果对应各自的题集和版本。[新版盲测报告](runs/blind-eval-01/盲测报告.md) · [同义改写消融](runs/synonym-ablation-01/消融报告.md) · [早期封存集报告](runs/holdout-deepseek-01/验收结论.md)

```powershell
python -m unittest discover -s tests -v
python -m evaluation.verify_cli --output runs/architecture-cli-01
```

## 仓库导航

| 目录 | 内容 |
| --- | --- |
| `agent_harness/` | 问答、检索与规则裁决、审核发布、飞书集成和 CLI |
| `frontend/` | Web 工作台 |
| `tests/`、`evaluation/` | 单元测试、闭环回归和对照评测脚本 |
| `补贴审批仿真包/` | 虚构业务文档、知识快照、题目与评分材料 |
| `runs/` | 历史评测摘要、逐题结果和执行轨迹 |

项目使用虚构规则和仿真身份，供本地演示与回归测试使用。真实团队部署可使用 `AGENT_HARNESS_ACTOR_TOKENS` 绑定已验证身份。Trace 可能包含问题和证据原文，具体配置见[部署与回归说明](evaluation/architecture-regression.md)。
