# Agent Harness

一个面向多项目运营团队的知识问答与审核工作台，支持规则和业务资料的检索、引用与版本治理。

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

在飞书开放平台给自建应用授权读取和订阅演示文档，启用长连接，添加 `drive.file.edit_v1` 并发布应用。设置 `FEISHU_APP_ID` 和 `FEISHU_APP_SECRET`。如果读取或订阅需要使用用户身份，再设置 `FEISHU_USER_ACCESS_TOKEN`。

```powershell
python -m pip install -r requirements-feishu.txt
python -m agent_harness ingest
python -m agent_harness feishu-listen
```

让监听进程和 Web 后端使用同一份数据库。以项目负责人身份进入「审核发布 → 飞书文档变更」，绑定一份有权限的文档。修改飞书文档后，工作台会显示段落变更的前后原文，可以选中段落送审并发布。

### 飞书群问答

飞书机器人可以受理指定群里明确 @ 它的文字问题，按群共享资料回答。添加 `im.message.receive_v1`，并开通接收群消息和以应用身份发送消息所需的权限。配置 `FEISHU_GROUP_ID`、`FEISHU_BOT_OPEN_ID` 和 `FEISHU_GROUP_API_TOKEN` 后，可以用 `FEISHU_GROUP_SOURCE_FOLDER` 指定共享资料文件夹。模型密钥可通过 `FEISHU_GROUP_API_KEY` 配置，默认读取 `DEEPSEEK_API_KEY`。本地联调可用 `python -m agent_harness.feishu_dev` 同时启动 API 和长连接监听。

团队部署可通过 `AGENT_HARNESS_PROJECT_CONFIG` 配置项目、角色和成员范围；Web 请求可用 `AGENT_HARNESS_ACTOR_TOKENS` 绑定已验证身份。群资料可使用 `FEISHU_GROUP_SOURCE_DOCS` 逐篇配置，也可使用 `FEISHU_GROUP_SOURCE_FOLDER` 指定文件夹。群检索只使用机器人当前可读、且在该群授权范围内的资料。详细配置见[回归与部署说明](evaluation/architecture-regression.md)。

#### 从群聊结论发起规则确认

在规则结论所在的群或话题发送「@机器人 沉淀上述结论」。先设置 `FEISHU_GROUP_CAPTURE_PROJECT` 为该群允许沉淀的项目，`FEISHU_GROUP_ACTOR` 须是该项目成员。用 `FEISHU_ACTOR_OPEN_IDS` 映射项目 Owner，设置 `FEISHU_WORKBENCH_URL` 可从通知卡片打开对应候选。

机器人通过[飞书会话历史接口](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/list)读取该话题或群最近的文本发言，需要机器人在群内并具备读取历史消息的权限。普通群聊读取最近 15 分钟，话题读取最新一页。每次只处理命令之前的发言。配置的群问答模型提取规则草稿，服务端核对逐字原文后保存待审核候选，并向 Owner 私发卡片。Owner 在「审核发布」核对条款、适用范围和生效时点后发布。

## 评测与测试

北辰和鹭洲的封存集有 20 道题，涵盖规则生效与到期、权限拒绝、冲突和澄清。整题通过要求该题所有适用的覆盖与治理检查均通过。多项目架构回归还会运行项目改名、编号和检索顺序变化等场景变体，见[回归与部署说明](evaluation/architecture-regression.md)。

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

项目使用虚构规则和仿真身份，供本地演示与回归测试使用。真实团队部署需要独立的身份认证与访问控制。
