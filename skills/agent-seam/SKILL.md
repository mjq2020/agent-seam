---
name: agent-seam
description: >-
  跨模块接口与契约变更同步 Skill（零依赖、极省 Token）。用于：(1) 代码改动触及公共边界
  （API、Schema、事件、共享类型、错误码、必填配置、共享资源）需定向通知下游模块；
  (2) 查看并安全消化其他模块发来的未读变更通知；(3) 首次部署团队共享服务端或新成员一键接入；
  (4) 项目新增、拆分、重命名或废弃模块。纯模块内部实现改动禁止使用本 Skill。
---

# Agent Seam（跨模块契约同步）

本 Skill 通过“边界过滤 + 极简结构化摘要 + 防过度改动护栏”，在多人多模块、异构 AI 工具协作中以**最小 Token 消耗**同步跨模块接口变更。

## 场景路由（按需加载，平时禁止预读无关手册）

- **首次部署共享服务端 & 初始化项目** → 仅此时阅读 [deploy-server.md](./references/deploy-server.md)
- **新开发者本机接入（仅需服务器地址与 Token）** → 仅此时阅读 [onboard-dev.md](./references/onboard-dev.md)
- **新增 / 订阅 / 重命名 / 拆分 / 废弃模块** → 仅此时阅读 [module-evolution.md](./references/module-evolution.md)
- **字段详细规范与正反例** → 仅拿不准时阅读 [schema-and-examples.md](./references/schema-and-examples.md)
- **日常发布 / 消费跨模块变更** → 直接按下方流程执行，无需阅读其他手册。

CLI 工具路径位于**本 Skill 所在目录**的 `scripts/seam_cli.py`（项目内安装默认路径为 `.agents/skills/agent-seam/scripts/seam_cli.py`；以下示例记为 `$SEAM_CLI`，零第三方依赖，仅需 Python 3）。

---

## 一、发布与撤回流程（Producer）

### 1. 准入判断（严控噪音）
- **必须发布（任一满足）**：公共 API 路径/入参/出参/状态码/错误码变更；共享类型/Proto/表结构/MQ 事件变更；影响调用方的隐式行为契约变更（鉴权、幂等、默认值、分页、空值语义、限流）；新增必填环境变量/配置；共用表/Redis Key/Topic 等 `shared_resources` 变更。
- **严禁发布（直接跳过）**：模块内部重构、私有函数调整、注释/格式/单测调整、不改变对外契约的性能优化或常规内部 Bug 修复。若被 Hook 拦截但确认无外部影响，直接执行：
  `python3 .agents/skills/agent-seam/scripts/seam_cli.py skip --reason "<简短原因>"`

### 2. 提炼与发布（硬性字数约束）
1. 生成稳定的 `contract_key`（格式 `<type>:<identifier>`，如 `api:POST:/v1/orders`、`event:order.created`、`schema:orders.amount`），同一分支重复修改会自动覆写旧版本，不产生重复通知。
2. 保持极简：`summary` <= 60 字，`before`/`after`/`action` 各 <= 120 字，**严禁贴大段代码或敏感密钥**，只给 `file:line` 引用。
3. 尚未合入主分支时必须设 `--stage draft`；已合入或准备立即合入共享主干设 `--stage active`。
4. **人工确认门禁**：`breaking` 或 `behavior` 级别发布前，先向用户展示 5 行预览（Key、级别/阶段、影响模块、Before->After、建议动作），经用户确认后再执行：
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py publish \
     --from <my_module> --key "<contract_key>" \
     --severity <breaking|behavior|deprecation|additive> \
     --stage <draft|active> \
     --summary "..." --before "..." --after "..." --action "..." \
     --refs "path/to/file:line"
   ```
   *(目标模块会自动按服务端订阅关系路由，仅需额外通知未订阅模块时才传 `--to mod1,mod2`；若本人负责多个模块且省略 `--from`，CLI 会自动根据 `git diff` 推断来源模块。)*

### 3. 撤回已放弃的变更 & 处理下游争议
- **方案取消/PR 关闭**：立即撤回已发布的 `draft`（或作废通知），避免下游持续看到死预告：
  ```bash
  python3 .agents/skills/agent-seam/scripts/seam_cli.py retract <id> --reason "方案取消"
  ```
- **收到 `[DISPUTED-BY:<mod>]`**：说明下游对你的变更提出异议，先 `show <id>` 查看冲突原因并与对方人工对齐，再决定更新契约（重新 `publish` 同 `contract_key`）或 `retract`。

---

## 二、消费变更流程（Consumer）

1. **查看 L1 极简摘要**（若 `SessionStart` Hook 已注入则跳过此步；多模块负责人默认自动汇总全部名下模块）：
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py inbox --format compact
   ```
2. **按需拉取 L2 详情**（只拉与当前任务相关的 ID，不要一口气全拉）：
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py show <id>
   ```
   *(若 CLI 输出 `[WARNING]` 提示上游 commit 尚未合入本地分支，必须先提醒用户 `git pull`，严禁盲改。)*
3. **执行下方“防过度改动铁律”完成适配并验证测试**。
4. **提交 ACK（内置 Diff 预算与越界校验）**：
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py ack <id> --note "已在边界层完成适配"
   ```
   *(网页版 ChatGPT/Grok 协作用户可执行 `seam_cli.py prompt <id>` 生成带护栏的极简 Prompt。)*

---

## 三、消费端防过度改动铁律（禁止违背）

1. **Draft 只读禁改**：`stage=draft` 仅为风险预告，**严禁据此修改任何代码**。
2. **先评估、后授权、再动手**：拉取详情后，先只读扫描调用点并向用户输出《适配评估单》（涉及文件/函数、预计行数、边界层策略、明确不改的 Out-of-Scope），**未经用户明确确认严禁编辑任何文件**。
3. **优先防腐层 / 边界适配**：优先在 Client / Adapter / DTO Mapper 层完成字段或协议转换，**严禁将上游改名扩散重构到模块内部核心业务代码**。
4. **单次改动红线**：单条通知适配默认不得超过 `5 文件 / 100 行`，严禁修改本模块 `paths` 之外的文件，**严禁顺手修改本模块对外公共接口 `exports`（防止 A→B→C 级联雪崩）**。
5. **超限或冲突即熔断（Dispute）**：若无法在红线内安全适配、改动代价过大或存在业务设计分歧，**立即停止编码**，向用户说明冲突点并建议执行：
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py dispute <id> --reason "<冲突与代价说明>"
   ```
6. **脏工作区隔离**：若当前工作区存在未提交的其他功能改动，提醒用户先提交/stash，避免将同步适配混入正在开发的需求 diff。

---

## 四、新增隐式依赖提醒

开发过程中若发现当前模块首次引入了其他模块的接口/Client/Proto 调用，且该上游尚未写入本模块 `.seam-module.json` 的 `depends_on`，提醒用户确认后按 [module-evolution.md](./references/module-evolution.md) 更新订阅。
