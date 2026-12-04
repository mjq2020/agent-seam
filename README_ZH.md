# Agent Seam

> **只在模块接缝处对齐，不搅动内部代码。**  
> 面向多人多模块 AI 协同开发的零依赖跨模块契约同步总线与 Agent Skill —— 高信号摘要、极低 Token 开销、内置防 Agent 过度改动护栏。

[English](./README.md) | [简体中文](./README_ZH.md)

---

## 为什么做 Agent Seam？

在多人分模块使用 AI Agent（Antigravity、Claude Code、Codex、Cursor、ChatGPT/Grok 等）协作开发大型项目时，经常遇到三个痛点：
1. **接口变动同步耗时**：Agent 写代码极快，修改了 API、Schema、事件或隐式约定后，其他模块开发者要反复人工沟通对齐。
2. **上下文灌水费 Token**：把全量 diff、长文档或群聊记录直接喂给每个 Agent，既浪费 Token 又稀释注意力。
3. **Agent 容易过度改动**：看到上游改了一个字段，下游 Agent 常常“热心过度”，顺手把内部 20 个业务文件全重构了。

**Agent Seam** 用一套极轻的自托管契约总线 + 渐进式披露 Skill 解决这些问题：
- **极低 Token 开销**：纯内部改动不触发 Skill（0 开销）；无未读通知时 0 Token 注入；有未读时仅注入 1 行 L1 摘要，按需拉取 L2 详情。
- **零第三方依赖**：服务端与客户端 CLI 全部基于 **Python 3 标准库 + SQLite**，无需 `pip install`，支持 Docker / systemd / 直接 `python3 app.py` 一键启动。
- **全工具兼容**：支持 Antigravity、Claude Code、Codex、Cursor，并通过通用 Git Hooks + 网页 Prompt 导出 + 内置单页看板无缝兼容 **ChatGPT / Grok 网页版**。
- **防过度改动护栏**：`Draft` 只读禁改 → 先输出《适配评估单》人工审批 → 优先防腐层/边界层适配 → `ack` 前自动做 `git diff` 预算与越界卡点（防级联雪崩）→ 支持 `dispute` 争议熔断。
- **支持存量老项目与多仓库（Multi-repo）**：按模块渐进接入、分布式 `.seam-module.json` 零冲突、新增模块游标防历史消息洪泛。

---

## 架构总览

```text
上游开发者 A                              共享服务器 (Python3 + SQLite)                 下游开发者 B
┌───────────────────────────┐          ┌─────────────────────────────────────┐         ┌───────────────────────────┐
│ 1. 修改代码                │          │  Agent Seam Server (零 pip 依赖)     │         │ 1. SessionStart / git pull│
│ 2. 边界门禁 (0 Token)      │          │  - 基于 depends_on 反向定向路由      │         │    0未读 -> 0 Token       │
│    └─ 仅改内部? 直接跳过    │          │  - 按 contract_key 覆写去重          │         │    有未读 -> 注入1行摘要   │
│    └─ 碰公共边界? 激活Skill │─publish─>│  - 按(模块,分支)维护 ACK/Dispute     │─digest─>│ 2. 与当前任务相关时        │
│ 3. 5行预览确认 -> 发布      │          │  - 支持 CI 自动 draft -> active      │─detail─>│    show <id> -> 只读评估   │
└───────────────────────────┘          │  - 内置单页 Web 看板 (/)             │         │ 3. 审批后边界层最小适配     │
                                       └─────────────────────────────────────┘         │ 4. ack (Diff 预算护栏)     │
                                                                                       └───────────────────────────┘
```

---

## 快速开始

### 1. 安装 Skill 到项目仓库

通过 `skills` CLI 安装：
```bash
npx skills add mjq2020/agent-seam
```

或直接复制到项目的 `.agents/skills/` 目录：
```bash
git clone https://github.com/mjq2020/agent-seam.git /tmp/agent-seam
mkdir -p <你的项目路径>/.agents/skills
cp -r /tmp/agent-seam/skills/agent-seam <你的项目路径>/.agents/skills/
```

### 2. 首次部署与初始化（项目负责人执行一次）

直接对 Agent 说：
> “使用 `agent-seam` Skill 帮我把共享服务端部署到 `<服务器IP或本机>`，并初始化当前项目配置。”

Agent 会按需加载 [deploy-server.md](./skills/agent-seam/references/deploy-server.md)（平时日常开发不加载，0 Token）自动完成：
1. 在目标机部署零依赖服务端（Docker Compose / systemd / 原生 Python 三选一）并生成强随机 Token；
2. 生成 `.agents/modules.json`（只含非敏感的 `server_url` 与 `project`）、各模块 `.seam-module.json`、`.agents/hooks.json` 与通用 `.githooks/`；
3. 将模块拓扑同步至共享服务器。

### 3. 其他开发者接入（每人 15 秒）

拉取项目代码后，对 Agent 说：
> “使用 `agent-seam` 接入本项目。”

或直接运行一条命令：
```bash
python3 .agents/skills/agent-seam/scripts/seam_cli.py init \
  --token <团队项目Token> --author <你的名字> --module <你负责的模块> --install-hooks
```

---

## 异构 AI 工具兼容方案

| 开发者工具 | 接入方式 |
| :--- | :--- |
| **Antigravity (AGY)** | 原生 `.agents/skills/agent-seam/` + `.agents/hooks.json`（`SessionStart` & `Stop`） |
| **Claude Code** | 软链 `.claude/skills/agent-seam` 或将 `bridges/CLAUDE.md.snippet` 加入 `CLAUDE.md` + 通用 Git Hooks |
| **Codex CLI** | 原生 `.agents/skills/agent-seam/` + 通用 Git Hooks |
| **Cursor** | 复制 `bridges/agent-seam.mdc` 到 `.cursor/rules/` + 通用 Git Hooks |
| **ChatGPT / Grok 网页版** | 运行 `seam_cli.py prompt <id>` 一键复制带防过度改动护栏的极简 Prompt，或访问共享服务端 Web 看板（`http://<server>:8787/`） |

---

## 内置防过度改动 5 道铁律

1. **Draft 只读禁改**：`stage=draft` 仅为风险预告，严禁据此修改代码。
2. **先评估、后授权、再动手**：拉取详情后先只读输出《适配评估单》（涉及文件、函数、预计行数、Out-of-Scope），用户确认后才允许编辑文件。
3. **优先边界层适配（防腐层）**：优先在 Client / Adapter / DTO Mapper 层转换，禁止将上游改名扩散重构到核心业务层。
4. **ACK 前 Diff 预算卡点**：`seam_cli.py ack` 自动校验 `git diff`，超出 `max_files` / `max_lines`、修改本模块外文件、或顺手修改自身 `exports`（防 A→B→C 雪崩）时自动拦截。
5. **允许拒绝适配（Dispute）**：适配代价过高或逻辑冲突时严禁硬改，直接 `seam_cli.py dispute <id> --reason "..."` 升级人工对齐。

---

## 存量老项目 & 多仓库项目建议

* **渐进接入**：先挑最常发生接口碰撞的 2~4 个模块配置 `.seam-module.json`，初期把 `module_roots` 留空 `[]`，不打扰其余老目录。
* **多仓库微服务 / 前后端分离**：多个 Git 仓库在各自 `.agents/modules.json` 填写相同的 `project` 与 `server_url` 即可共享同一依赖路由图。
* **多模块负责人与双向闭环**：`init --module "order,billing"` 支持一人绑定多个模块；上游发出的通知若被下游标为 `dispute`，会自动以 `[DISPUTED-BY:...]` 回到上游收件箱；方案取消可用 `seam_cli.py retract <id>` 一键撤回。
* **兼容 Git Worktree & 防误拦截**：本地标记基于导出文件内容哈希持久化，`publish/skip -> git commit -> git push` 全流程零误报；`SessionStart` 支持可配置 `session_start_max_lines`（默认 20，设 0 不折叠），超出部分自动压缩为极简 ID+Key 索引并通过 `user_markdown` 完整呈现给用户，做到**既省 Token 又不漏看任何一条摘要**；`Stop` Hook 按 `conversationId` 去重防止问答会话反复打扰。
* **动态增删模块**：新增模块执行 `seam_cli.py module register ...` 自动创建订阅游标，不会灌入历史旧通知；支持 `module rename` 与 `module archive`。

---

## 本地端到端自测

仓库内置零依赖端到端测试脚本，一键验证服务端、CLI、Hook、脱敏、去重、游标、Diff 护栏与模块生命周期：

```bash
python3 skills/agent-seam/scripts/test_e2e.py
```

---

## License

[MIT](./LICENSE)
