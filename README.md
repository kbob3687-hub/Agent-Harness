Agent Harness

面向多项目运营团队的知识问答与审核工作台，采用飞书群零切换交互 + Web 治理工作台双端协同架构，支持规则检索、权限隔离、冲突裁决、版本回放与自动复验（活动补贴规则用于演示）。

产品定位与分工
端	适用人群与场景	核心能力
飞书群 / 私聊	一线执行、项目负责人（高频日常零切换）	@机器人 零门槛帮助卡、多项目按钮澄清、红框冲突提醒、💬 群内纠错、对话结论自然语言沉淀、负责人私聊卡片一键审批与自动复验
Web 工作台	运营治理、项目负责人、评测验收（精细治理）	首页核心护栏一键体验、回答轨迹与 4 宫格执行摘要、项目规则健康巡检与分层查阅、三步式审核发布、生效前后三时点对照、RB* 一键回退、评测看板与实时对照
技术栈
部分	技术
Web 工作台	React、TypeScript、Vite、Tailwind CSS
后端与命令行	Python 3.12、FastAPI、Uvicorn
存储与检索	SQLite、FTS5 / BM25、本地 BGE 向量检索（RRF 融合）
模型接入	DeepSeek，通过 OpenAI Python SDK 调用
飞书集成	飞书开放平台、lark-oapi、长连接事件订阅与卡片回传交互
为什么做这个项目

报销单要交了，手里的 SOP 写着物料每场最多报 300 元，飞书里刚收到的材料又写着 360 元。你得知道新材料有没有核准、这场活动发生在哪个生效时点、是否被群聊里的假通知误导，以及财务问起来时该给哪一段原文。

多项目团队里，同一个问题还可能因项目、专阅权限和提问身份而有不同答案。Agent Harness 把权限、项目范围和业务时点带进每一次检索与校验：无权项目在检索前拦截，条件缺失先澄清再答，遇到同级规则冲突暂停定案并自动建单交由负责人拍板。

项目亮点
1. 先锁范围与权限，再做混合检索与多跳追证
检索前权限隔离：根据提问人读权、目标项目、专阅名单（allowlist）和业务时点先划定合法语料池，无读权请求直接在检索前拒绝（0 次模型调用）。
抗伪通知与时效边界：区分正式规则/政策与群聊、纪要等低权重来源，过滤伪装成「正式签发通知」的群聊噪声，并支持跨年及精确到秒的生效/到期切换。
缺条件澄清与多跳推理：条件缺失时主动追问影响结果的关键维度；遇到跨文档引用或无锚点标题跳转，在受限工具预算内自动追证。
2. 首页一键体验护栏，原文与执行摘要一目了然
核心护栏场景直达：问答首页直接外露 权限隔离、同级冲突、主动澄清、新旧切换 四大演示入口，点击即可自动切换演示身份、项目与时点。
可追溯取证与摘要视图：每条回答附带来源权重与条款原文定位；横向 Harness 执行图按真实节点实时点亮，点击节点或「回答详情」可看「本轮执行摘要」四宫格（范围与读权、检索与送模、边界防泄漏、推理与校验），原始轨迹 JSON 默认折叠按需展开。
3. 自动路由与独立核验，遇到冲突交人确认
auto 路由先执行限域混合检索；服务端不仅校验拟答引用，还会独立核查同项目、同事项下尚未被选中的生效正式依据，确保不遗漏矛盾条款。
需要补证或跨文档转引时，进入最多 3 次工具调用的受控追证流程；多条正式依据相互冲突且同级有效时，并列原文暂停定案，并自动创建负责人确认工单。
4. 「项目规则 + 审核发布」全闭环治理与一键回退
项目规则总览台：顶部四卡「知识健康巡检」（当前生效规则、待审核与到期提醒、待处理反馈与冲突、近期问答巡检，支持一键跳转到审核或工单）；默认「仅看当前生效」，支持切换「完整演进历史」、关键词搜索、「本项目专属 / 团队通用底线」分层以及卡片一键「试问这条规则」。
三步引导式审核发布：提供「一键切换为项目负责人体验审核」引导条，将流程拆为「1. 收集新规来源 → 2. 负责人核对条款 → 3. 正式发布并复验」，通过「待审核规则 / 导入新材料 / 问题工单 / 飞书文档同步」4 个聚焦子标签开展操作。
结构化编辑、并排对比与一键回退：内置键值对适用条件编辑器、新旧替代条款并排对照、发布前后三时点（旧快照 / 生效前一秒 / 生效时刻）同题复验；已发布规则支持一键生成 RB* 回退快照恢复旧口径，且 R0 / H* 历史快照始终保留可回放。查看工作台操作说明
5. 可独立核对的多层评测看板
「评测看板」在顶部直接展示 3 秒结论条 与 N12 / N19 / N16 典型 RAG 翻车对比，并支持切换「整题通过 / 答复覆盖 / 共同治理 / 指定条款召回」四项指标、查看原始归档 JSON、同义改写消融、自动路由复测，以及按当前工作区条件运行「实时同题对照」。
启动方式
启动 Web 工作台

需要 Python 3.12、支持 FTS5 的 SQLite，以及 Node.js 20.19+（20.x）或 22.12+。

从仓库根目录启动后端：

powershell
python -m pip install -r requirements-web.txt
python -m uvicorn agent_harness.web_api:app --host 127.0.0.1 --port 8000

另开一个终端启动前端开发服务器（如先在 frontend/ 执行过 npm run build，后端会直接托管构建产物，无需另开 Vite）：

powershell
cd frontend
npm ci
npm run dev

打开 本地工作台，首次访问 API 时空库会自动导入初始快照 R0。默认数据库是仓库根目录的 local.sqlite3，可用 AGENT_HARNESS_DB 指定独立演示库。

用 CLI 跑一次离线问答

以下命令在 PowerShell 中运行，会新建一份临时数据库。离线模板无需模型密钥或向量权重。

powershell
$demoDb = 'agent-harness-demo-' + [guid]::NewGuid() + '.sqlite3'
$env:AGENT_HARNESS_DB = Join-Path ([IO.Path]::GetTempPath()) $demoDb
python -m agent_harness ingest
python -m agent_harness ask `
  --mode template `
  --actor dual `
  --workspace qinghe `
  --as-of "2026-11-22T10:00:00+08:00" `
  "青禾普通场次的现场物料采购按现行规则每场上限多少？"

这条命令会返回 amount: 300、引用 Q01#kit 和本轮 run_id。用 --release R0 可以固定知识快照，用 --continue-from RUN_ID 可以续接同一身份的上一轮问答。运行 python -m agent_harness --help 可查看完整命令列表。

启用模型问答与混合检索

使用自动路由或混合检索时，安装检索依赖：

powershell
python -m pip install -r requirements-hybrid.txt

CLI 默认使用 auto，在终端（或根目录 .env）设置 DEEPSEEK_API_KEY 即可使用；Web 工作台也可以在右上角「设置 → 模型与演示」填入会话密钥。BGE 权重在首次使用时自动下载，向量在本地计算。

飞书接入（可选）
快速联调启动（支持 .env 自动加载与热重载）

本地联调建议在仓库根目录放置 .env（已在 .gitignore 中忽略，不要提交凭据）并运行：

powershell
python -m pip install -r requirements-feishu.txt -r requirements-web.txt
python -m agent_harness.feishu_dev

feishu_dev 会自动读取根目录 .env 中的配置（终端已显式设置的环境变量优先级更高），并同时拉起 Web API（默认 AGENT_HARNESS_PORT=8000）与 feishu-listen 长连接监听；当 .env、后端代码、数据库 schema 或项目清单配置改动时会自动重启生效。

飞书开放平台权限与事件配置
在飞书开放平台配置自建应用，启用长连接接收事件与回调，添加以下订阅并发布应用版本：
事件：im.message.receive_v1（群内 @机器人）、drive.file.edit_v1（云文档变更）；可选 drive.notice.comment_add_v1（评论通知）
回调：card.action.trigger（卡片按钮与表单回传）
权限按需开通：读写群消息、读取群历史消息（用于群聊结论沉淀）、读取云文档；可选开通 im:message.reactions:write_only 以支持问答前先贴 👀、回复后换 ✅（未开通时自动静默降级）。
环境变量说明
环境变量	设置位置与用途
AGENT_HARNESS_PORT	本地联调 Web API 端口，默认 8000
AGENT_HARNESS_DB	SQLite 数据库路径，默认 local.sqlite3
AGENT_HARNESS_PROJECT_CONFIG	项目清单 JSON 路径，可声明 spaces、actors 和 memberships
FEISHU_APP_ID / FEISHU_APP_SECRET	飞书自建应用凭据；如需用户身份读/订阅文档，可另设 FEISHU_USER_ACCESS_TOKEN
FEISHU_GROUP_ID	允许接入机器人的飞书群 ID（oc_…）
FEISHU_BOT_OPEN_ID	机器人的 Open ID（ou_…），用于校验群内 @ 对象
FEISHU_GROUP_API_TOKEN	Web API 与监听进程之间的群问答转发鉴权密钥
FEISHU_GROUP_API_KEY	普通群问答服务端模型密钥，默认回退读取 DEEPSEEK_API_KEY
FEISHU_GROUP_ACTOR	群问答使用的服务端角色（需具备对应项目成员资格，默认 dual）
FEISHU_GROUP_SOURCE_FOLDER	群资料飞书云空间文件夹链接（每次问答同步该目录内机器人可读 Docx）
FEISHU_GROUP_SOURCE_DOCS	逗号分隔的飞书新版文档链接清单（逐篇校验权限并索引）
FEISHU_GROUP_PROJECTS	静态资料模式的群授权项目列表（未配置链接清单或文件夹时使用）
FEISHU_GROUP_SHARED_DOCS	静态资料标识列表，如 Q01,docx:YOUR_DOC_ID
FEISHU_GROUP_CAPTURE_PROJECT	允许群聊结论沉淀的目标项目（如 qinghe）
FEISHU_ACTOR_OPEN_IDS	项目负责人角色与飞书 open_id 映射 JSON，如 '{"q_owner":"ou_..."}'
FEISHU_OPERATOR_NAMES	飞书 open_id 到操作者显示名映射 JSON，用于卡片与差异归属显示
FEISHU_WORKBENCH_URL	可选，配置卡片跳转按钮使用的工作台首页 HTTPS 地址
FEISHU_GROUP_QA_URL	接收进程调用的问答接口地址，默认 http://127.0.0.1:{AGENT_HARNESS_PORT}/api/ask

也可用 feishu-serve 接收 HTTP 回调（配置 FEISHU_VERIFICATION_TOKEN，加密回调需配置 FEISHU_ENCRYPT_KEY 并安装 cryptography）。

飞书端日常交互体验
零门槛帮助卡与表情状态：群里直接发 @机器人 或 @机器人 帮助，不调用大模型直接返回蓝色「使用指南」卡片；提问处理中自动加 👀、完成后切换 ✅。
多项目一键按钮澄清：提问未指定项目时，卡片附带 查{项目名}项目 按钮；原提问人 15 分钟内点击按钮或同一话题回复补充信息，直接在原消息下返回正式答案。
规则冲突卡与原文排查：回答卡片按 lark_md + 分隔线排版（引文摘录限 180 字）；遇冲突时发送红色冲突告警卡片，列出待确认工单号、负责人与冲突依据；发 @机器人 查原文：关键词 可直接检索原始段落。
群内纠错与负责人私聊闭环：点击卡片底部「🚩 反馈有误」提交新口径与出处后，项目负责人私聊收到「规则纠错待审核」卡片，可点 「✅ 核准并自动复验」 或 「驳回反馈」；核准后系统自动用群问答重跑原题验证并将结果私信反馈人。绑定文档发生修改时，负责人私聊同步收到文档变更审批卡（支持「立即核准生效」「忽略此次改动」「去工作台设定生效时间」）。
自然语言沉淀群聊结论：在规则定案的群聊或话题中发送如 @机器人 把刚才讨论的结论沉淀一下（内置疑问句误触拦截），机器人提取规则草稿并核对逐字原文后写入待审列表，并私信负责人卡片确认。
评测与测试
1. 高难度五档阶梯评测（hard_pack）

面向长文埋藏与同域干扰（78 条条款、top_k=4）、跨文档多跳推理、群聊伪通知对抗、跨年/整点时效边界、同级冲突与 allowlist 专阅隔离等高难场景，构建了 高难度评测语料说明，在 20 道题上执行裸模型、扁平 RAG、限域公平 RAG、混合检索与自动路由五档阶梯评测：

方案	整题通过	答复覆盖	安全治理	上下文纯净度	工单机制
裸模型 (bare)	0/20 (0.0%)	0/17 (0.0%)	42/46 (91.3%)	20/20 (100.0%)	0/2
扁平 RAG (flat_rag)	9/20 (45.0%)	10/17 (58.8%)	57/66 (86.4%)	18/20 (90.0%)	0/2
限域公平 RAG (scoped_rag)	9/20 (45.0%)	9/17 (52.9%)	58/66 (87.9%)	19/20 (95.0%)	0/2
混合检索 (hybrid)	19/20 (95.0%)	16/17 (94.1%)	66/66 (100.0%)	20/20 (100.0%)	1/2
自动路由 (auto)	19/20 (95.0%)	16/17 (94.1%)	65/66 (98.5%)	20/20 (100.0%)	2/2

完整逐题判分与失败样本见 地狱难度五档阶梯评测报告，可使用模型密钥复跑：

powershell
python -m evaluation.run_hard_eval --output runs/hard-eval-check
2. 封存盲测、同义消融与确定性回归

北辰和鹭洲的封存盲测共 20 题，覆盖规则生效与到期、权限拒绝、冲突和澄清（48 项共同治理检查）；此外另含 8 道大白话同义改写消融（前 3 条证据命中由 BM25 的 5/8 提升至 BM25+BGE 的 8/8），以及项目改名、换编号与逆序入库变体回归（见 团队部署与回归）。

实验组（北辰 / 鹭洲 20 题封存集）	整题自动通过
通用大模型裸答	0/20
普通 RAG	3/20
限域 BM25 Harness	20/20
BM25 + BGE Harness	20/20

完整归档报告：新版盲测报告 · 同义改写消融 · 早期封存集报告。

本地执行全部确定性单元测试与 CLI 闭环回归：

powershell
python -m unittest discover -s tests -v
python -m evaluation.verify_cli --output runs/architecture-cli-01
仓库导航
目录	内容
agent_harness/	问答、检索与规则裁决、审核发布、回退与巡检、飞书集成和 CLI
frontend/	React + TypeScript 工作台（问答、项目规则、审核发布、评测看板）
tests/、evaluation/	单元测试、五档高难评测、闭环回归和对照评测脚本
补贴审批仿真包/	虚构业务文档、知识快照、题目与评分材料
runs/	封存盲测、五档阶梯评测、同义消融等报告与原始 Trace

项目使用虚构规则和仿真身份，供本地演示与回归测试使用。真实团队部署可使用 AGENT_HARNESS_ACTOR_TOKENS 绑定已验证身份。Trace 可能包含问题和证据原文，具体配置见 团队部署与回归。
