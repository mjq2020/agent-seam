# 模块动态演进指南（新增 / 订阅 / 重命名 / 拆分 / 废弃）

> 仅在项目新增模块、调整跨模块依赖、重命名/拆分/废弃模块时阅读本文件。

## 设计原则：分布式自注册 + 游标防洪泛
- 每个模块在自己的目录下维护 `.seam-module.json`，**通过 `depends_on` 声明自己消费的上游模块**，新增模块无需修改其他模块的配置，Git 零冲突。
- 新模块向服务端注册订阅时，服务端自动记录 `subscribed_at` 游标：**不会把过去几个月的历史 `active` 通知灌给新模块**，仅推送游标之后的未来变更 + 当前进行中的 `draft` 预告。

---

## 场景 1：新增一个模块
当开发者新建模块目录（例如 `services/recommendation/`），或 `check_boundary.py` 提示发现未注册目录时：
1. 扫描新目录，与开发者确认：
   - 模块名（如 `recommendation`）
   - 对外公共边界 `exports`（如 `api/**,events/**`）
   - 依赖的上游模块 `depends_on`（如 `auth,order`）
   - 隐式共享资源 `shared_resources`（可选，如 `redis:rec:*`）
2. 执行注册命令（自动生成 `.seam-module.json` 并同步到服务端建立订阅游标）：
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py module register \
     --name recommendation \
     --dir services/recommendation \
     --exports "api/**,events/**" \
     --depends-on "auth,order"
   ```
3. 若新模块想主动了解上游最近几天的最新契约动态（按需，不污染收件箱）：
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py history --from order --days 7
   ```
4. 提醒开发者将新生成的 `.seam-module.json` 提交到 Git。

---

## 场景 2：现有模块新增或移除上游依赖
当开发过程中发现本模块首次调用了另一个模块的接口/Client/Proto：
1. 编辑本模块目录下的 `.seam-module.json`，将上游模块名加入（或移出）`depends_on`；
2. 执行拓扑同步：
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py module sync
   ```
   *(服务端保留原有订阅的游标，仅为新增依赖创建当前时间戳游标。)*

---

## 场景 3：模块重命名（Rename）
1. 修改模块目录 `.seam-module.json` 中的 `name`，并将旧名字写入 `aliases: ["old_name"]`；
2. 通知服务端平滑迁移订阅关系与未读状态：
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py module rename <old_name> <new_name>
   python3 .agents/skills/agent-seam/scripts/seam_cli.py module sync
   ```

---

## 场景 4：模块拆分（Split）
例如将 `order` 拆为 `order-core` 与 `order-fulfillment`：
1. 分别为两个新模块运行 `seam_cli.py module register ...`；
2. 查一下原模块是否有尚未合入的 `draft` 预警（`seam_cli.py inbox --module order`），提醒相关方评估迁移；
3. 下游消费方逐步将 `depends_on` 中的 `order` 切换为新模块名并执行 `seam_cli.py module sync`；
4. 原模块彻底下线后执行下方的废弃流程。

---

## 场景 5：模块废弃（Archive）
防止废弃模块残留永远无人 ACK 的“僵尸未读”：
1. 将模块 `.seam-module.json` 的 `status` 改为 `"archived"`（或删除目录）；
2. 通知服务端归档该模块：
   ```bash
   python3 .agents/skills/agent-seam/scripts/seam_cli.py module archive <module_name>
   ```
   服务端会立即停止向该模块路由新通知，并将其遗留未读标为 `ignored`。
