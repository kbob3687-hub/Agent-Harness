# 多项目知识问答回归

回归运行使用独立目录和临时数据库。已有专项审查、冻结题目、历史 Trace 和评分结果保留原样。

## 运行

```powershell
python -m pip install -r requirements-web.txt -r requirements-feishu.txt
python -m unittest discover -s tests -v
python -m evaluation.verify_cli --output runs/architecture-cli-01
```

配置 `DEEPSEEK_API_KEY` 并安装 `requirements-hybrid.txt` 后，可执行真实 Agent 探针。已有本地 BGE 权重时可保持离线加载。首次下载权重需设置 `HF_HUB_OFFLINE=0`。

```powershell
python -m evaluation.architecture_probe runs/architecture-live-01
python -m evaluation.architecture_probe runs/architecture-live-02 --variant original
```

批处理默认分别运行原始场景、编号互换及逆序入库、项目和业务名称替换。三组均有独立 Trace、工单证据和终态。评分器从固定判据读取必需和禁止事实、可接受引用及工单条件。生产问答接收场景资料和问题。汇总只记录决定失败的首个环节。GitHub Actions 在提交和 PR 时执行确定性回归，真实模型回归通过手动工作流按需运行。

```powershell
python -m evaluation.architecture_grade runs/architecture-audit-20261130/live --archive
```

归档评分用 `not_run` 标记当时尚未运行的变体。真实探针里的缺失轨迹会导致失败。评分依据采用出处、终态、相反断言及必要事实，语义问题仍需复核原文和答复。

## 部署和审核约定

- 团队 Web 部署可设置 `AGENT_HARNESS_ACTOR_TOKENS` 为成员 ID 到互不重复访问凭据的 JSON 映射。同源反向代理按已验证用户注入相应 Bearer 凭据，接口要求请求身份匹配。飞书群桥接继续按服务端群 ID 和凭据验证，并与实时共享清单求交集。本机未配置团队身份凭据时保留演示角色切换。
- 通用问答按现行依据、事实记录和经验或提议分别引用原句。记录带来源日期。定案前会独立核验用途和引文与问题的相关性。服务端也会检查同项目、同事项下的有效正式依据，包含此次检索未命中的条款。发现分歧时，后续问答可以沿上一轮运行状态继续核对。
- 审核支持并行新增、替代和撤回。后两种操作必须指定同项目的有效条款。可填适用条件映射，例如 `{"岗位":"值班交接员"}`。条件值应出现在已签发正文中。证据类型可选择会议纪要、群聊记录或历史案例。
- 已有发布记录按当时批准的信息回放。飞书分类和段落撤回使用新快照和生效时点。群反馈在发布时校验索引，在通知阶段走实际群问答验证。
