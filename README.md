# CRM 回款计划切片（S2-CRM-024）

「会员空间平台」CRM 核心对象模块的一个可独立运行切片：**回款计划期次合计校验、回款状态派生、核销、开票状态流转**。
技术栈 FastAPI + SQLAlchemy 2 + Alembic + PostgreSQL 16，金额一律整数分，错误统一信封 `{"detail": {"code", "message", "details"}}`。

- 交付物主页：`crm/validation/payment_plan.py`（校验 + 纯函数 `derive_payment_status`）
- 状态表：见下方「状态派生表」「开票状态表」
- 验收用例：`tests/test_derive_status.py` / `test_plan_sum.py` / `test_write_off.py` / `test_invoice.py`
  （另有 `test_validation_rules.py` 覆盖领域层错误码与校验顺序、`test_api_misc.py` 覆盖错误信封/刷新/IAM 桩、
  `test_robustness.py` 覆盖 BIGINT / `VARCHAR(64)` / 日历边界等存储边界，确保极端输入不会变成 500）

## 1. 安装、建库、迁移、测试、演示（自包含命令块）

```bash
# 0) 依赖（Python 3.11+，本仓库在 3.14.0 上实测）
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 1) 建库（PostgreSQL 16；本机示例端口 5459，按实际改）
createdb -h 127.0.0.1 -p 5459 -U postgres crm2825
export CRM_DATABASE_URL="postgresql+psycopg://postgres@127.0.0.1:5459/crm2825"
# Windows PowerShell: $env:CRM_DATABASE_URL="postgresql+psycopg://postgres@127.0.0.1:5459/crm2825"

# 2) 迁移（三步：upgrade → downgrade -1 → upgrade）
python -m alembic upgrade head
python -m alembic downgrade -1
python -m alembic upgrade head

# 3) 测试（另建一个专用测试库，套件会 TRUNCATE 四张表）
createdb -h 127.0.0.1 -p 5459 -U postgres crm2825_test
export CRM_TEST_DATABASE_URL="postgresql+psycopg://postgres@127.0.0.1:5459/crm2825_test"
python -m pytest -v

# 4) HTTP 演示（另开一个终端先起服务）
export CRM_DATABASE_URL="postgresql+psycopg://postgres@127.0.0.1:5459/crm2825"
python -m uvicorn crm.main:app --host 127.0.0.1 --port 8125
python scripts/demo_http.py
```

环境变量一览（只从环境变量读取，代码中无密钥）：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `CRM_DATABASE_URL` / `DATABASE_URL` | `postgresql+psycopg://postgres@127.0.0.1:5432/crm` | 数据库 DSN |
| `CRM_PAYMENT_GRACE_DAYS` | `7` | 逾期宽限天数，每次派生时读取 |
| `CRM_REQUIRE_AUTH` | `0` | `1` 时缺少 `X-Actor-Id` 返回 401 |
| `CRM_DEFAULT_ORG_ID` / `CRM_DEFAULT_SITE_ID` | 固定 UUID | IAM 桩的默认租户 |
| `CRM_TEST_DATABASE_URL` | 见 `tests/conftest.py` | pytest 专用库 |
| `CRM_DEMO_BASE_URL` | `http://127.0.0.1:8125` | 演示脚本目标 |

## 2. 状态派生表（`derive_payment_status(plan, today)`，按顺序判定）

| 顺序 | 条件 | 结果 |
| --- | --- | --- |
| 1 | `plan.status == written_off` | `written_off`（粘性，后接任何条件都不变） |
| 2 | `amount_paid_fen >= amount_due_fen` | `paid` |
| 3 | `today > due_date + CRM_PAYMENT_GRACE_DAYS` 且未结清 | `overdue` |
| 4 | `0 < amount_paid_fen < amount_due_fen` | `partial` |
| 5 | `today >= due_date` 且 `amount_paid_fen == 0` | `due` |
| 6 | 其余 | `pending` |

边界：宽限 7 天时，到期日当天至 `due_date + 7` 都是 `due`，`due_date + 8` 才是 `overdue`（严格大于）。
调用时机：每次到账登记、修改 `due_date` 后立即调用并落库；日终批量刷新调用同一个函数（`POST /api/crm/payment-plans/{id}/refresh-status`、
`POST /api/crm/contracts/{id}/payment-plans/refresh-statuses`），另一单可直接 import `crm.validation.payment_plan.derive_payment_status`。

## 3. 开票状态表

| 当前状态 | 允许动作 | 下一状态 |
| --- | --- | --- |
| `not_invoiced` | `apply` | `applied` |
| `applied` | `issue` | `invoiced` |
| `invoiced` | `red_reverse` | `red_reversed` |
| `red_reversed` | `apply` | `applied`（开始新一轮，清空 invoice_no） |

其他组合一律 409 `CRM_INVOICE_INVALID_TRANSITION`（details 带 `from_status` / `action` / `allowed_actions`）。
`issue` 额外校验：`invoice_no` 必须是 **8 位或 20 位纯数字**（省略 → 422 `CRM_INVOICE_NO_REQUIRED`；长度/字符不合法 → 422 `CRM_INVOICE_NO_INVALID`，details 带 `invoice_no`、`allowed_lengths`、`received_length`）；
`invoice_date` 不晚于今天（否则 422 `CRM_INVOICE_DATE_INVALID`），省略时取今天。
`red_reverse` 可以不传 `invoice_no`；传了就必须与已开票号一致，否则 422 `CRM_INVOICE_NO_MISMATCH`。

## 4. 校验规则与错误码

同一合同「未删除期次」的 `amount_due_fen` 之和必须等于合同 `amount_fen`；批量建期次、修改应收金额、删除期次三处都校验。
校验顺序（固定，便于定位）：金额类型 → 合计 → 期次号 → 日期窗口/顺序。

| 场景 | HTTP | code | details 关键字段 |
| --- | --- | --- | --- |
| 合计不等于合同金额 | 422 | `CRM_PAYMENT_SUM_MISMATCH` | `contract_amount_fen` `plan_total_fen` `diff_fen`（绝对值）`diff_signed_fen` `direction` |
| 期次号不是 1..N 连续 | 422 | `CRM_PAYMENT_SEQ_NOT_CONTINUOUS` | `expected_seq` `actual_seq` `missing_seq` `duplicated_seq` |
| `due_date` 随期次号递减 | 422 | `CRM_PAYMENT_DUE_DATE_ORDER` | `seq_no` `previous_seq_no` `previous_due_date` |
| `due_date` 超出 `[start-30d, end+90d]` | 422 | `CRM_PAYMENT_DUE_DATE_RANGE` | `seq_no` `min_date` `max_date` |
| 期次集合为空（如删掉唯一期次） | 422 | `CRM_PAYMENT_PLANS_EMPTY` | — |
| PATCH 既没给 `amount_due_fen` 也没给 `due_date` | 422 | `CRM_PAYMENT_PLAN_NO_CHANGES` | — |
| 请求体金额不是整数 / ≤0（HTTP 层） | 422 | `CRM_VALIDATION_ERROR` | `errors[].loc`（如 `["body","plans","0","amount_due_fen"]`） |
| 请求体金额超过 BIGINT 上限（> 9223372036854775807 分） | 422 | `CRM_VALIDATION_ERROR` | `errors[].loc`（`le` 约束） |
| 领域层金额非整数 / ≤0 | 422 | `CRM_PAYMENT_AMOUNT_NOT_INTEGER` / `CRM_PAYMENT_AMOUNT_INVALID` | `NOT_INTEGER`：`field` `seq_no` `value_repr`；`INVALID`（≤0 / 负数已收）：`seq_no` `amount_due_fen` |
| 领域层金额超过 BIGINT 上限 | 422 | `CRM_PAYMENT_AMOUNT_INVALID` | `field` `seq_no` `value_repr` `max_amount_fen` |
| 并发写入同一 `seq_no` | 409 | `CRM_PAYMENT_SEQ_CONFLICT` | `contract_id` |
| 删除有实收的期次 | 409 | `CRM_PAYMENT_PLAN_HAS_RECEIPTS` | `plan_id` `amount_paid_fen` |
| 非 overdue 期次核销 | 409 | `CRM_WRITE_OFF_NOT_ALLOWED` | `current_status` `required_status` |
| 重复核销 | 409 | `CRM_WRITE_OFF_NOT_ALLOWED` | `current_status=written_off` |
| 核销缺 reason / reason 全空白 | 422 | `CRM_WRITE_OFF_REASON_REQUIRED`（空白在 HTTP 层即 `CRM_VALIDATION_ERROR`） | — |
| 对 written_off 期次登记到账 | 409 | `CRM_PAYMENT_PLAN_WRITTEN_OFF` | `plan_id` |
| 开票非法流转 | 409 | `CRM_INVOICE_INVALID_TRANSITION` | `from_status` `action` `allowed_actions` |
| issue 缺 `invoice_no` | 422 | `CRM_INVOICE_NO_REQUIRED` | — |
| 10 位等非法发票号 | 422 | `CRM_INVOICE_NO_INVALID` | `invoice_no` `allowed_lengths` `received_length` |
| `red_reverse` 传了与已开票号不一致的 `invoice_no` | 422 | `CRM_INVOICE_NO_MISMATCH` | `issued_invoice_no` `invoice_no` |
| 开票日期晚于今天 | 422 | `CRM_INVOICE_DATE_INVALID` | `invoice_date` `today` |
| 收款超过应收 | 422 | `CRM_PAYMENT_OVERPAY` | `outstanding_fen` `amount_due_fen` `amount_paid_fen` |
| 缺少权限码 | 403 | `CRM_PERMISSION_DENIED` | `required` |

`diff_fen` 取绝对值（「相差 1 分」两个方向都返回 1），方向由 `direction` / `diff_signed_fen` 表达。

其它（非字段校验）错误码，同样使用统一信封：

| 场景 | HTTP | code | details 关键字段 |
| --- | --- | --- | --- |
| 合同不存在 | 404 | `CRM_CONTRACT_NOT_FOUND` | `contract_id` |
| 期次不存在 | 404 | `CRM_PAYMENT_PLAN_NOT_FOUND` | `plan_id` |
| 同一租户内 `contract_no` 重复 | 409 | `CRM_CONTRACT_NO_DUPLICATE` | `contract_no` |
| 未带 `X-Actor-Id` 且 `CRM_REQUIRE_AUTH=1` | 401 | `CRM_UNAUTHENTICATED` | — |
| `X-Org-Id` 不是 UUID | 401 | `CRM_INVALID_TENANT_HEADER` | — |
| `X-Actor-Id` 超过 64 字符（审计列 `VARCHAR(64)`） | 422 | `CRM_ACTOR_ID_INVALID` | `max_length` `received_length` |
| 路由层错误（未知路径 / 方法不允许） | 404 / 405 | `CRM_HTTP_ERROR` | — |
| 领域层 `seq_no` 不是整数（直接调用纯函数） | 422 | `CRM_PAYMENT_SEQ_INVALID` | `seq_no_repr` |

注：HTTP 层用 pydantic `StrictInt` 挡浮点（`100.0` 也拒绝），所以请求体层面的非整数走
`CRM_VALIDATION_ERROR`，定位在 `details.errors[].loc`；`CRM_PAYMENT_AMOUNT_NOT_INTEGER` /
`CRM_PAYMENT_AMOUNT_INVALID` 由 `crm.validation.payment_plan` 在直接调用时抛出（日终批量、脚本等复用场景），
两条路径都在测试里断言。

## 5. 接口

| 方法 | 路径 | 权限码 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/crm/contracts` | `crm.contract.write` | 建合同 |
| GET | `/api/crm/contracts/{id}` | `crm.payment.read` | 合同 + 期次 + 合计 |
| POST | `/api/crm/contracts/{id}/payment-plans` | `crm.contract.write` | 批量建期次（合计校验） |
| POST | `/api/crm/contracts/{id}/payment-plans/refresh-statuses` | `crm.payment.read` | 批量刷新（日终任务对接点） |
| GET | `/api/crm/payment-plans?contract_id=&status=` | `crm.payment.read` | 列表 |
| GET | `/api/crm/payment-plans/{id}` / `/events` | `crm.payment.read` | 详情 / 事件流水 |
| PATCH | `/api/crm/payment-plans/{id}` | `crm.contract.write` | 改应收金额或 `due_date`，重校验并重派生（金额变更受 §6 不变量约束） |
| DELETE | `/api/crm/payment-plans/{id}` | `crm.contract.write` | 软删除并重校验（有实收则 409；受 §6 不变量约束，实际只返回 422） |
| POST | `/api/crm/payment-plans/{id}/receipts` | `crm.payment.receive` | 登记到账，立即重派生 |
| POST | `/api/crm/payment-plans/{id}/write-off` | `crm.payment.write_off` | 仅 overdue 可核销 |
| POST | `/api/crm/payment-plans/{id}/invoice` | `crm.payment.invoice` | 开票状态机 |
| POST | `/api/crm/payment-plans/{id}/refresh-status` | 无（`get_principal`） | 单期次派生 |

IAM 对接点：`crm/deps.py`。生产由网关注入 `X-Actor-Id` / `X-Org-Id` / `X-Actor-Permissions`；当前为接口桩，
`CRM_REQUIRE_AUTH=0` 时无头调用视为本地操作员并授予全部 `crm.*` 权限（仅为演示/联调方便），生产必须设为 `1`。

## 6. 设计取舍与已知边界

- 批量建期次按「已有未删除期次 + 本批」合并后的完整集合校验；单条改期次走 PATCH。
- 校验顺序是**金额 → 合计 → 期次号 → 日期**，所以同一请求里合计和期次号同时不合法时，先返回
  `CRM_PAYMENT_SUM_MISMATCH`。例如已有 1 期 100000 分、再批量建一条 `seq_no=1` 且金额 100000 分的期次，
  合计变成 200000 分，此时报的是合计错误而不是重复期次号；只有合计刚好仍然相等（如 50000+50000 两条都用
  `seq_no=1`）才会看到 `CRM_PAYMENT_SEQ_NOT_CONTINUOUS`。两条路径都有测试。
- 期次有实收后禁止删除（409 `CRM_PAYMENT_PLAN_HAS_RECEIPTS`），避免合计校验与已收款事实冲突。
- 软删除的期次不计入合计；`DELETE` 后会以剩余期次重校验。
- **结构性限制（重要）**：因为「合计恒等于合同金额」是硬不变量、且 `amount_due_fen > 0`，任何单条金额变更或
  删除都会让合计偏离合同金额：
  - `PATCH amount_due_fen` 改成新值必然 422 `CRM_PAYMENT_SUM_MISMATCH`（只有改成原值这种幂等调用返回 200）；
  - `DELETE` 唯一期次 → 422 `CRM_PAYMENT_PLANS_EMPTY`；`DELETE` 任一期次 → 422
    `CRM_PAYMENT_SUM_MISMATCH`（合计校验先于期次号校验）。因此本切片的 DELETE 在合同金额不可变的前提下只会返回 422。
  - 真正「重排期次金额/期数」需要一次请求内提交完整期次集合或同步改合同金额，属合同编辑 / 期次重排工单；
    本切片按工单要求只提供「整集合校验 + 不一致即 422」，未扩展该接口。这两条限制有回归测试固定行为。
- `amount_due_fen` 必须为正整数（pydantic `StrictInt` + 数据库 CHECK）；纯函数不接受浮点金额。
- 金额上限 `9223372036854775807` 分（PostgreSQL BIGINT）：HTTP 层由 pydantic `le` 拦成 422
  `CRM_VALIDATION_ERROR`，领域层（直接调用纯函数，如日终批量）抛 `CRM_PAYMENT_AMOUNT_INVALID` 并带
  `max_amount_fen`；不会把驱动的 `bigint out of range` 变成 500。
- `X-Actor-Id` 最长 64 字符（`created_by` / `actor_id` / `written_off_by` 都是 `VARCHAR(64)`），超过返回 422
  `CRM_ACTOR_ID_INVALID`，不会被静默截断，也不会因超长 INSERT 报 500。
- 日历边界：合同 `start_date` / `end_date` 取 `0001-01-01` / `9999-12-31` 时，`[start-30d, end+90d]` 窗口按
  `date.min` / `date.max` 截断；状态派生用 `(today - due_date).days > grace` 比较，两端都不会 `OverflowError`。
- 因为「未删除期次合计恒等于合同金额」，在已有完整期次集合上**再次批量新增期次必然 422**
  `CRM_PAYMENT_SUM_MISMATCH`（与 PATCH/DELETE 同一结构性原因，测试固定该行为）。
- 合同创建时 `site_id` 可显式传入（UUID），不传则用 IAM 桩的默认站点；传错类型返回 422 而不是被忽略。
- 明细与状态同事务落库；非法流转不产生部分写入（PATCH/DELETE 校验失败即 rollback）。
- 事件表 `crm_payment_plan_events` 只追加，记录建期次、改期、到账、核销、开票、批量刷新。

## 7. 目录

```
crm/
  validation/payment_plan.py   # 校验 + derive_payment_status（核心交付物）
  api.py  services.py  models.py  schemas.py  deps.py  errors.py  main.py  config.py  db.py
migrations/versions/0001_payment_plan.py
tests/        # 107 个用例，按验收标准分文件（26/20/10/15/14/10/12）
scripts/demo_http.py
```
