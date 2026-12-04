# 契约通知字段规范与正反例

## 1. `contract_key` 命名规范（确保同接口修改自动覆写去重）
采用 `<type>:<stable_identifier>` 格式：
- HTTP API：`api:<METHOD>:<path>`，如 `api:POST:/v1/orders`
- RPC / gRPC：`rpc:<Service>.<Method>`，如 `rpc:AuthService.VerifyToken`
- 消息队列 / 事件：`event:<topic_or_name>`，如 `event:order.paid`
- 数据库表 / 字段：`schema:<table>.<column>` 或 `schema:<table>`，如 `schema:orders.amount_cents`
- 共享类型 / SDK：`type:<Package>.<Symbol>`，如 `type:shared.UserProfile`
- 配置 / 环境变量：`config:<ENV_NAME>`，如 `config:PAYMENT_WEBHOOK_SECRET`
- 共享缓存 Key：`cache:<key_pattern>`，如 `cache:auth:session:*`

## 2. 严重级别（`severity`）与推送策略
| 级别 | 含义 | 是否主动进入下游收件箱 |
| :--- | :--- | :--- |
| `breaking` | 破坏性变更（删改字段、改类型、改必填、改路由/错误码），不适配必挂 | **是（高优）** |
| `behavior` | 隐式行为变化（鉴权规则、默认值、排序、幂等、空值含义变化） | **是** |
| `deprecation` | 废弃预告（当前兼容，未来移除） | 否（静默入库，按需查询） |
| `additive` | 向后兼容的新增接口或可选字段 | 否（静默入库，按需查询） |

## 3. 好通知 vs 坏通知

### ✅ 好例子（约 90 字，高信号、低 Token）
- **Key**: `api:POST:/v1/orders`
- **Severity / Stage**: `breaking` / `draft`
- **Summary**: `POST /v1/orders 金额字段由元(float)改为分(int)`
- **Before**: `amount: number (单位元, 如 12.5)`
- **After**: `amount_cents: integer (单位分, 如 1250)`
- **Action**: `调用方在 OrderClient 边界层换算传 amount_cents 整型`
- **Refs**: `services/order/api/create.py:48`

### ❌ 坏例子（禁止出现）
- **噪音型**：“重构了 OrderService 的内部 calculate_discount 函数，代码更优雅了”（纯内部改动，禁止发布！）
- **灌水型**：把整个 150 行 `OrderCreateRequest` 文件全文贴进 `after`（浪费 Token，只写变更字段 + `file:line`！）
- **泄密型**：在 `action` 里贴真实内网数据库密码或测试 JWT Token（会被 CLI 安全拦截！）

## 4. 网页 AI 输出 JSON 模板（用于 `seam_cli.py publish --from-json -`）
```json
{
  "from_module": "order",
  "contract_key": "api:POST:/v1/orders",
  "severity": "breaking",
  "stage": "draft",
  "summary": "POST /v1/orders 金额字段由元(float)改为分(int)",
  "before": "amount: number (元)",
  "after": "amount_cents: integer (分)",
  "action_required": "调用方在 Client 边界层改传 amount_cents 整型",
  "refs": ["services/order/api/create.py:48"]
}
```
