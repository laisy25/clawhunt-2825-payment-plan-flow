# CRM 回款计划切片（S2-CRM-024）

「会员空间平台」CRM 核心对象模块的一个可独立运行切片：**回款计划期次合计校验、回款状态派生、核销、开票状态流转**。
技术栈 FastAPI + SQLAlchemy 2 + Alembic + PostgreSQL 16，金额一律整数分，错误统一信封 `{"detail": {"code", "message", "details"}}`。

- 交付物主页：`crm/validation/payment_plan.py`（校验 + 纯函数 `derive_payment_status`）
- 状态表：见下方「状态派生表」「开票状态表」
- 验收用例：`tests/test_derive_status.py` / `test_plan_sum.py` / `test_write_off.py` / `test_invoice.py`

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
`issue` 额外校验：`invoice_no` 必须是 **8 位或 20 位纯数字**（否则 422 `CRM_INVOICE_NO_INVALID`，details 带 `allowed_lengths`、`received_length`）；
`invoice_date` 不晚于今天（否则 422 `CRM_INVOICE_DATE_INVALID`），省略时取今天。

## 4. 校验规则与错误码

同一合同「未删除期次」的 `amount_due_fen` 之和必须等于合同 `amount_fen`；批量建期次、修改应收金额、删除期次三处都校验。
校验顺序（固定，便于定位）：金额类型 → 合计 → 期次号 → 日期窗口/顺序。

| 场景 | HTTP | code | details 关键字段 |
| --- | --- | --- | --- |
| 合计不等于合同金额 | 422 | `CRM_PAYMENT_SUM_MISMATCH` | `contract_amount_fen` `plan_total_fen` `diff_fen`（绝对值）`diff_signed_fen` `direction` |
| 期次号不是 1..N 连续 | 422 | `CRM_PAYMENT_SEQ_NOT_CONTINUOUS` | `expected_seq` `actual_seq` `missing_seq` `duplicated_seq` |
| `due_date` 随期次号递减 | 422 | `CRM_PAYMENT_DUE_DATE_ORDER` | `seq_no` `previous_seq_no` |
| `due_date` 超出 `[start-30d, end+90d]` | 422 | `CRM_PAYMENT_DUE_DATE_RANGE` | `min_date` `max_date` |
| 金额非整数/≤0 | 422 | `CRM_PAYMENT_AMOUNT_NOT_INTEGER` / `CRM_PAYMENT_AMOUNT_INVALID` / `CRM_VALIDATION_ERROR` | `field` `seq_no` |
| 非 overdue 期次核销 | 409 | `CRM_WRITE_OFF_NOT_ALLOWED` | `current_status` `required_status` |
| 重复核销 | 409 | `CRM_WRITE_OFF_NOT_ALLOWED` | `current_status=written_off` |
| 开票非法流转 | 409 | `CRM_INVOICE_INVALID_TRANSITION` | `from_status` `allowed_actions` |
| 10 位等非法发票号 | 422 | `CRM_INVOICE_NO_INVALID` | `allowed_lengths` `received_length` |
| 收款超过应收 | 422 | `CRM_PAYMENT_OVERPAY` | `outstanding_fen` |

`diff_fen` 取绝对值（「相差 1 分」两个方向都返回 1），方向由 `direction` / `diff_signed_fen` 表达。

## 5. 接口

| 方法 | 路径 | 权限码 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/crm/contracts` | `crm.contract.write` | 建合同 |
| GET | `/api/crm/contracts/{id}` | `crm.payment.read` | 合同 + 期次 + 合计 |
| POST | `/api/crm/contracts/{id}/payment-plans` | `crm.contract.write` | 批量建期次（合计校验） |
| POST | `/api/crm/contracts/{id}/payment-plans/refresh-statuses` | `crm.payment.read` | 批量刷新（日终任务对接点） |
| GET | `/api/crm/payment-plans?contract_id=&status=` | `crm.payment.read` | 列表 |
| GET | `/api/crm/payment-plans/{id}` / `/events` | `crm.payment.read` | 详情 / 事件流水 |
| PATCH | `/api/crm/payment-plans/{id}` | `crm.contract.write` | 改应收金额或 `due_date`，重校验并重派生 |
| DELETE | `/api/crm/payment-plans/{id}` | `crm.contract.write` | 软删除并重校验（有实收则 409） |
| POST | `/api/crm/payment-plans/{id}/receipts` | `crm.payment.receive` | 登记到账，立即重派生 |
| POST | `/api/crm/payment-plans/{id}/write-off` | `crm.payment.write_off` | 仅 overdue 可核销 |
| POST | `/api/crm/payment-plans/{id}/invoice` | `crm.payment.invoice` | 开票状态机 |
| POST | `/api/crm/payment-plans/{id}/refresh-status` | 无（`get_principal`） | 单期次派生 |

IAM 对接点：`crm/deps.py`。生产由网关注入 `X-Actor-Id` / `X-Org-Id` / `X-Actor-Permissions`；当前为接口桩，
`CRM_REQUIRE_AUTH=0` 时无头调用视为本地操作员并授予全部 `crm.*` 权限（仅为演示/联调方便），生产必须设为 `1`。

## 6. 设计取舍与已知边界

- 批量建期次按「已有未删除期次 + 本批」合并后的完整集合校验：重复 `seq_no` 触发期次号错误，新增期次导致合计超出返回 422；单条改期次走 PATCH。
- 期次有实收后禁止删除（409 `CRM_PAYMENT_PLAN_HAS_RECEIPTS`），避免合计校验与已收款事实冲突。
- 软删除的期次不计入合计；`DELETE` 后会以剩余期次重校验，因此删除中间期次会因期次号不连续被拒。
- `amount_due_fen` 必须为正整数（pydantic `StrictInt` + 数据库 CHECK）；纯函数不接受浮点金额。
- 明细与状态同事务落库；非法流转不产生部分写入（PATCH/DELETE 校验失败即 rollback）。
- 事件表 `crm_payment_plan_events` 只追加，记录建期次、改期、到账、核销、开票、批量刷新。

## 7. 目录

```
crm/
  validation/payment_plan.py   # 校验 + derive_payment_status（核心交付物）
  api.py  services.py  models.py  schemas.py  deps.py  errors.py  main.py  config.py  db.py
migrations/versions/0001_payment_plan.py
tests/        # 78 个用例，按验收标准分文件
scripts/demo_http.py
```
