# Contract Notice Schema & Examples

## 1. `contract_key` Naming Convention (Enables Deduplication / Superseding)
Use `<type>:<stable_identifier>`:
- HTTP API: `api:<METHOD>:<path>`, e.g., `api:POST:/v1/orders`
- RPC / gRPC: `rpc:<Service>.<Method>`, e.g., `rpc:AuthService.VerifyToken`
- Queue / Event: `event:<topic_or_name>`, e.g., `event:order.paid`
- DB Schema: `schema:<table>.<column>` or `schema:<table>`, e.g., `schema:orders.amount_cents`
- Shared Type / SDK: `type:<Package>.<Symbol>`, e.g., `type:shared.UserProfile`
- Env / Config: `config:<ENV_NAME>`, e.g., `config:PAYMENT_WEBHOOK_SECRET`
- Shared Cache Key: `cache:<key_pattern>`, e.g., `cache:auth:session:*`

## 2. Severity Levels & Inbox Routing Policy
| Severity | Meaning | Actively Pushed to Consumer Inbox? |
| :--- | :--- | :--- |
| `breaking` | Incompatible contract change (removed/renamed field, type change, route/error-code break) | **Yes (high priority)** |
| `behavior` | Implicit semantic change (auth rule, default value, ordering, idempotency, nullability) | **Yes** |
| `deprecation` | Advance deprecation notice (still backward-compatible) | No (stored silently; queryable via `history`) |
| `additive` | Backward-compatible new endpoint or optional field | No (stored silently; queryable via `history`) |

## 3. Good vs. Bad Notices

### Good Example (~50 words, high signal, minimal tokens)
- **Key**: `api:POST:/v1/orders`
- **Severity / Stage**: `breaking` / `draft`
- **Summary**: `POST /v1/orders amount (float) replaced by amount_cents (int)`
- **Before**: `amount: number (dollars, e.g., 12.5)`
- **After**: `amount_cents: integer (cents, e.g., 1250)`
- **Action**: `Convert to integer amount_cents in OrderClient boundary adapter`
- **Refs**: `services/order/api/create.py:48`

### Bad Examples (Never Publish)
- **Noise**: "Refactored OrderService.calculate_discount for cleaner readability" (internal only — skip!)
- **Token bloat**: pasting an entire 150-line DTO file into `after` (write only the changed field + `file:line`!)
- **Secret leak**: including real passwords, API keys, or JWTs (automatically blocked by the CLI security guard!)

## 4. JSON Payload Template (for `seam_cli.py publish --from-json -`)
```json
{
  "from_module": "order",
  "contract_key": "api:POST:/v1/orders",
  "severity": "breaking",
  "stage": "draft",
  "summary": "POST /v1/orders amount (float) replaced by amount_cents (int)",
  "before": "amount: number (dollars)",
  "after": "amount_cents: integer (cents)",
  "action_required": "Convert to integer amount_cents in OrderClient boundary adapter",
  "refs": ["services/order/api/create.py:48"]
}
```
