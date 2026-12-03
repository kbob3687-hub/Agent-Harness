# 仓库开发指南

## 项目结构

- `agent_harness/` 包含 Python 命令行工具、FastAPI 后端、SQLite 数据库结构、检索与规则校验、审核发布，以及飞书集成。
- `frontend/` 包含基于 React 和 TypeScript 的工作台。页面与共享 UI 组件位于 `frontend/src/components/`，API 调用位于 `frontend/src/api.ts`，图片位于 `frontend/src/assets/`。
- `tests/` 存放单元测试。`evaluation/` 存放回归脚本、基准评测脚本和测试样例。`补贴审批仿真包/` 存放模拟项目文档和评分数据。`runs/` 存放评测报告、运行轨迹、失败案例和冻结快照。

## 构建、测试与开发

在仓库根目录运行 Python 命令。

- 运行 `python -m pip install -r requirements.txt` 安装核心依赖。按需使用 `requirements-web.txt`、`requirements-hybrid.txt` 或 `requirements-feishu.txt` 安装对应功能的依赖。
- 运行 `python -m agent_harness ingest` 导入初始知识快照。用 `python -m agent_harness --help` 查看命令行选项。
- 运行 `python -m uvicorn agent_harness.web_api:app --host 127.0.0.1 --port 8000` 启动 API。联调飞书时，运行 `python -m agent_harness.feishu_dev` 同时启动 API 和飞书事件监听器。配置方法见 [README.md](README.md)。
- 在 `frontend/` 目录运行 `npm ci` 安装依赖，运行 `npm run dev` 启动 Vite，运行 `npm run lint` 执行 Oxlint 检查，运行 `npm run build` 进行类型检查并打包。

## 编码与测试

Python 使用四空格缩进，模块和函数使用 `snake_case` 命名。TypeScript 遵循所在文件的风格，通常使用两空格缩进，组件使用 `PascalCase`，函数使用 `camelCase`。各入口应复用后端的鉴权与业务规则检查。

`unittest` 测试文件按 `test_*.py` 命名，测试方法按 `test_*` 命名。运行 `python -m unittest discover -s tests -v` 执行单元测试，运行 `python -m evaluation.verify_cli` 验证从知识导入到发布的回归流程。修改检索逻辑或飞书消息路由时，测试应覆盖允许访问和拒绝访问两种情况。每次评测将新结果写入独立的运行目录，保留原始轨迹和失败案例。
  写的代码尽可能高可用 易维护 不要编写死代码 
## 用户个人习惯 
 修复问题的时候，如果发现了问题的原因且你明确可以自己修复的，请直接修复，不要问我，不要给我描述问题，直接修复。除非用户明确指出，只回答我的问题，不需要修复和改动代码。
## 提交与拉取请求
不要用codex/xxx起分支名
提交标题要简短，并以动作开头，例如 `Fix direct navigation to pending review candidates`（修复直接跳转到待审核候选项的问题）。在 PR 中说明行为变更，列出验证命令和运行结果。有相关 Issue 时附上链接，涉及可见的界面变更时附上截图。

## 配置与数据

通过环境变量或本地安全配置提供凭据。密钥、真实业务文档、私有运行轨迹和本地 SQLite 数据库应留在 Git 仓库之外。保留冻结测试样例及快照的原始字节，因为评测会校验其哈希值。