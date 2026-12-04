# 新开发者本机一键接入（Runbook）

> 仅在开发者**首次在本机接入已部署好的 Agent Seam 项目**时阅读本文件。整个过程约 15 秒，完成后无需重复操作。

## Step 1：读取项目公共配置
先读取仓库根目录 `.agents/modules.json`（以及各模块 `.seam-module.json`）：
- 自动获取 `project`、`server_url` 以及可选的模块列表；
- 若用户直接提供了 `server_url`，则使用用户提供的值。

## Step 2：向开发者收集 3 项本机信息
只问必要问题（不要让用户手改配置文件）：
1. **你的署名（author）**：默认可取 `git config user.name`；
2. **你负责的模块（module）**：列出仓库已有模块供选择（若一人负责多个模块，支持逗号分隔如 `order,billing`；若正在创建全新模块，先按 [module-evolution.md](./module-evolution.md) 注册）；
3. **团队项目 Token（X-Project-Token）**：从项目负责人处获取。

## Step 3：自动执行初始化与校验
```bash
python3 .agents/skills/agent-seam/scripts/seam_cli.py init \
  --project "<project>" \
  --server "<server_url>" \
  --token "<token>" \
  --author "<author>" \
  --module "<module_or_comma_list>" \
  --install-hooks \
  --non-interactive
```
说明：
- 配置保存在本机 `~/.config/agent-seam/config.json`（权限 `0600`，不会进入 Git）；
- `--install-hooks` 会自动设置 `git config core.hooksPath .githooks`，使 Git `post-merge` / `pre-push` 门禁对所有 AI 工具生效；
- CLI 会自动调用 `/v1/ping` 验证连通性与 Token 正确性。

## Step 4：检查当前未读摘要
```bash
python3 .agents/skills/agent-seam/scripts/seam_cli.py inbox --format compact
```
- 若返回为空：告知开发者“接入成功，当前模块暂无未读跨模块变更”。
- 若有未读：仅展示单行摘要，**不要擅自开始修改代码**，由开发者决定何时处理。

## 网页版 AI（ChatGPT / Grok）开发者的额外提示
如果开发者平时在浏览器使用 ChatGPT / Grok：
1. 同样只需执行一次上述 `seam_cli.py init`（或省略参数进入交互式问答）；
2. 收到未读 ID 时运行 `python3 ./scripts/seam_cli.py prompt <id>`，自动生成并复制带防过度改动护栏的极简 Prompt，直接粘进网页对话；
3. 也可直接浏览器打开 `<server_url>/` 查看团队变更看板、复制 Prompt 或手动登记新变更。
