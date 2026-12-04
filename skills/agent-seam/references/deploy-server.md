# 首次部署共享服务端与初始化项目（Runbook）

> 仅在项目**第一次启用 Agent Seam**（部署共享服务端并生成仓库配置）时阅读本文件。完成后由负责人将非敏感配置提交到 Git，其他开发者仅需走 [onboard-dev.md](./onboard-dev.md)。

## 服务端特点
- 源码位于 `../resources/server/app.py`（**纯 Python 3 标准库 + SQLite，零 pip 依赖**）。
- 内置 HTTP API + 单页只读/手动登记 Web 看板（访问 `http://<host>:<port>/`）。
- 内存占用 < 30MB，适合内网任意 Linux 服务器、开发机或 Docker 容器。

## Step 1：与用户确认部署目标（执行前必须确认）
向用户询问并确认：
1. 部署方式：
   - **方式 A（推荐，Docker Compose）**：目标机已装 Docker，最省心且数据自动持久化；
   - **方式 B（原生 Python + systemd）**：无 Docker 的内网 Linux 服务器；
   - **方式 C（本机/临时试用）**：直接 `python3 app.py` 后台运行。
2. 部署位置（本机还是远程 SSH 机器，如 `user@192.168.1.50`）、监听端口（默认 `8787`）、项目名（如 `mall-platform`）。

## Step 2：生成强随机项目 Token
使用 Python 生成高熵 Token（切勿使用弱口令，**切勿提交到 Git**）：
```bash
python3 -c "import secrets; print('seam_' + secrets.token_urlsafe(24))"
```

## Step 3：执行部署

### 方式 A：Docker Compose（推荐）
将 `../resources/server/` 目录复制到目标机器（例如 `/opt/agent-seam`），写入 `.env` 并启动：
```bash
cat > /opt/agent-seam/.env <<'EOF'
SEAM_PORT=8787
SEAM_BOOTSTRAP_PROJECT=<project_name>
SEAM_BOOTSTRAP_TOKEN=<generated_token>
SEAM_TTL_DAYS=14
EOF
cd /opt/agent-seam && docker compose up -d --build
```
*(数据自动持久化在 `/opt/agent-seam/data/agent_seam.db`。)*

### 方式 B：纯 Python + systemd（零容器依赖）
1. 将 `../resources/server/app.py` 复制到目标机 `/opt/agent-seam/app.py`；
2. 基于 `../resources/server/agent-seam.service.tmpl` 替换 `__INSTALL_DIR__`、`__PORT__`、`__PROJECT__`、`__TOKEN__`，写入 `/etc/systemd/system/agent-seam.service`；
3. 启动并设为开机自启：
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now agent-seam
   ```

### 方式 C：单机快速启动
```bash
SEAM_PORT=8787 SEAM_BOOTSTRAP_PROJECT=<project_name> SEAM_BOOTSTRAP_TOKEN=<generated_token> \
  nohup python3 /path/to/app.py > /tmp/agent-seam.log 2>&1 &
```

## Step 4：验证服务端健康状态
```bash
curl -fsS http://<server_host>:8787/health
```
期望返回：`{"ok": true, "version": "1.0.0"}`。

## Step 5：初始化当前项目仓库配置

> **存量中大型项目 / 多仓库（Multi-repo）适配原则（重要）：**
> 1. **禁止全仓深扫**：只查看 2~3 层目录树与包配置（`package.json`/`go.mod`/`pyproject.toml`），不要逐文件读取旧代码，避免初始化就消耗大量 Token。
> 2. **渐进式接入（切忌一步到位）**：先只注册当前最常发生接口碰撞的 **2~4 个核心模块**；初期将 `.agents/modules.json` 中的 `module_roots` 留空 `[]`（避免对剩余几十个未接入老目录报“未注册”提醒），等团队跑顺后再逐步补充模块。
> 3. **零历史补录**：基于 `subscribed_at` 游标，存量老项目从今天起生效即可，无需补写历史变更。
> 4. **多仓库微服务/前后端分离**：多个 Git 仓库只需在各自 `.agents/modules.json` 中填写**相同的 `project` 和 `server_url`**，各自运行 `seam_cli.py module sync`（服务端按模块增量合并，不会覆盖其他仓库的模块）。

1. 扫描项目目录结构，识别优先接入的业务模块、对外接口边界（`api/`、`proto/`、`schema/`、`events/`、`shared/` 或具体文件 glob 如 `routes/*.py`、`src/types/*.ts`）以及初步依赖关系。
2. 基于 `../resources/templates/modules.json.tmpl` 创建项目根目录 `.agents/modules.json`：
   - 填入 `project`、`server_url`（团队内网可达地址）、`module_roots`（如 `["services", "packages"]`，用于自动发现新模块）；
   - **严禁将 `token` 写入 `.agents/modules.json` 或任何 Git 追踪文件！**
3. 为每个业务模块在模块目录下创建 `.seam-module.json`（模板见 `../resources/templates/seam-module.json.tmpl`），声明各自 `exports` 与 `depends_on`。
4. 配置钩子与异构 Agent 桥接：
   - 复制 `../resources/templates/hooks.json.tmpl` 到 `.agents/hooks.json`（Antigravity 自动收件箱 & 边界检查）；
   - 复制 `../resources/templates/githooks/post-merge` 和 `pre-push` 到仓库 `.githooks/` 并 `chmod +x`（全工具通用）；
   - 按需将 `../resources/templates/bridges/` 下的 3 行桥接片段加入 `CLAUDE.md` / `.cursor/rules/`。
5. 初始化负责人本机配置并同步模块拓扑到服务端：
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py init \
     --project <project_name> --server http://<server_host>:8787 \
     --token <generated_token> --module <your_module> --install-hooks --non-interactive
   python3 .agents/skills/agent-seam/scripts/seam_cli.py module sync
   ```
6. **交付物提醒**：
   - 将 `.agents/`、`.githooks/`、各模块 `.seam-module.json` 提交到 Git；
   - 将 **Server URL + Project Token** 通过安全渠道（IM/密码库）发给团队成员。

## 可选：接入 Git CI 自动把 `draft` 升为 `active`
在 PR 合入 `dev/main` 的 CI Job 中添加一条请求即可（无需额外依赖）：
```bash
curl -fsS -X POST "$AGENT_SEAM_URL/v1/notices/promote" \
  -H "Content-Type: application/json" \
  -H "X-Project: $AGENT_SEAM_PROJECT" \
  -H "X-Project-Token: $AGENT_SEAM_TOKEN" \
  -d "{\"branch\":\"$PR_SOURCE_BRANCH\",\"target_branch\":\"$PR_TARGET_BRANCH\",\"commit_sha\":\"$MERGE_COMMIT_SHA\"}"
```
