# AUTH-DETECTION-HOTFIX — BÁO CÁO TỔNG HỢP

**Trạng thái: `AUTH-DETECTION-HOTFIX VERIFIED`** — cả ba nhóm hotfix đạt tiêu chí
nghiệm thu và canonical CI hoàn toàn thành công.

| Nhóm | Trạng thái | Bằng chứng |
|---|---|---|
| IAM account lock & session revocation | VERIFIED | 34/34 focused test |
| BUG-02 — rate limit, detection, pre-token gate | VERIFIED | 10/10 OK, 0 BUG |
| BUG-03 — policy editor | VERIFIED | 11/11 unit + 1/1 E2E |

Commit: `43e9044b75dbd7b170b3c3669d246aeabc644a9c`
Tree: `93f47d21340080974118e643c2b4e0fbb1a60cc4`

---

## 1. IAM ACCOUNT LOCK & SESSION REVOCATION

### Root cause

Guard "last active `SECURITY_ADMIN`" kiểm tra role của **CALLER** thay vì **TARGET**.
Hệ quả: một admin duy nhất có thể khóa chính một admin duy nhất khác; hoặc bị chặn
trong khi vẫn còn admin khác đang active.

### Sửa

`app/iam.py` và `app/auth.py`:

- Guard theo **role của TARGET** (`app/iam.py`).
- Đếm các admin còn active **sau khi** đã loại target ra khỏi tập — nếu tập rỗng thì
  target là admin cuối cùng và việc khóa bị từ chối.
- Khi khóa: revoke toàn bộ session của target, và refresh token cũ vẫn bị từ chối sau
  khi unlock (vì session đã bị revoke, không chỉ vì `status`).
- Non-admin không thể gọi endpoint unlock.

### Regression tests

`tests/test_iam_lock_hotfix.py` — **34/34 PASS**.

5 focused test được yêu cầu:

| Test | Kết quả |
|---|---|
| Sole active SECURITY_ADMIN khóa SOC_ANALYST | PASS |
| Sole active SECURITY_ADMIN khóa SECURITY_MANAGER | PASS |
| Trusted Device pending không cấp phiên khi user locked | PASS |
| Old refresh token vẫn bị từ chối sau unlock | PASS |
| Non-admin không thể gọi unlock | PASS |

Cộng ma trận target có nhiều role.

---

## 2. TEST ENVIRONMENT DISCREPANCY

| | Báo cáo cũ | Nguyên nhân gốc | Sau khi xác định |
|---|---|---|---|
| Backend | 1120 passed, 1 failed, 89 skipped | `RUN_LOGIN_EVENT_DELIVERY=0` bị nhiễm từ `.ci/hotfix/hotfix.env` vào shell của phiên trước; biến môi trường bị `set -a` export rồi đọc lại bởi mọi con trình | **1624 passed, 0 failed, 0 skipped** |
| Frontend | 260 passed, 17 failed | Host Node **v24.22.1**: undici global `Request` kiểm tra `AbortSignal` theo Node global realm, không theo jsdom realm → React Router v7 navigation lỗi. CI dùng Node **22** | **288 passed, 0 failed** dưới Node 22 (`/usr/bin/node`) |
| Chromium | 26 passed | — | **27 passed** (thêm E2E-11) |

### Về `test_login_event_retry_reuses_event_id`

Failure **không** phải bug của code. `_send_login_event` trả `False` ngay khi
`RUN_LOGIN_EVENT_DELIVERY != "1"`. Biến đó đã bị nhiễm từ `.ci/hotfix/hotfix.env` (giá trị `0`
trong một phiên trước) vào môi trường shell. Chạy với env sạch → test PASS.

Không sửa assertion. Không xóa test. Không dùng "pre-existing failure" để bỏ qua CI.

### Các yếu tố khác đã kiểm tra

- **Python**: local `.venv` = 3.12.16; CI matrix = 3.11 + 3.12 → 3.12 khớp.
- **Node**: CI = 22; local có 24 (mặc định) và 22 (`/usr/bin/node`) → phải dùng 22.
- **Dependency/lockfile**: `requirements.txt` + `package-lock.json` không đổi trong đợt
  hotfix; `pip check` sạch.
- **Environment variables**: xem trên — đây là nguyên nhân của failure backend.
- **Database setup**: canonical CI provision 6 database disposable (`*_test`, `*_ci_demo`,
  `*_legacy_test`); local hotfix stack chỉ có 3 (`*_ci_demo`) → thiếu 17 skip nếu không
  provision.
- **Test command**: `scripts/ci_verify_tests.py` (zero failure **AND** zero skip) — dùng
  nguyên văn.
- **Markers**: `--strict-markers -ra`.
- **Vitest / React Router config**: `vitest.config.ts` loại `src/test/integration/**`;
  `vitest.integration.config.ts` là suite riêng. Không sửa config.

---

## 3. BUG-02 — LOGIN RATE LIMIT, DETECTION & PRE-TOKEN RISK GATE

Harness: `scripts/bug02_verification.py`. Chạy trên stack disposable thật
(API 59000, PG 55433, SMTP 51026).

**Kết quả: `OK=10, BUGS=0`.**

| # | Câu hỏi | Kết luận | Bằng chứng |
|---|---|---|---|
| 1 | Sáu login trong cùng cửa sổ | **OK** | 5 request OK, request thứ 6 → HTTP **429** |
| 2 | HTTP status từng request + counter thật | **OK** | `rate_limits` trong Core DB đếm đúng 6 |
| 3 | LoginEvent delivery tới Detection | **OK** | event nhận qua HTTP `/login-events`, `login_attempts` + `risk_assessments` sinh ra |
| 4 | Feature `fail_count_24h` | **OK** | đọc từ lịch sử failure thật trong 24h |
| 5 | Policy active của owner | **OK (read-only)** | đọc `GET /policies`, **không** ghi, **không** kích hoạt, **không** xóa |
| 6 | HIGH/CRITICAL pre-token verdict | **OK** | verdict `high`/`critical` → `require_mfa=true`; Detection down → **fail-open** |
| 7 | Token hold + Email OTP thật | **OK** | không có `access_token` ở response; OTP đọc từ SMTP sink log |
| 8 | HIGH sau MFA không revoke nhầm phiên mới | **OK** | session sau MFA còn sống, `/auth/me` → 200, `revoked=false` |
| 9 | CRITICAL persisted assessment thực thi protective action | **OK** | assessment persist (6→7), action `REVOKE_SESSIONS` tới Core |
| 10 | ML fallback | **OK** | ML unreachable → `ml_status=unavailable`, rule-only fallback; contract test pass |

### Phân biệt

- **BUG**: 0.
- **EXPECTED BEHAVIOR**: 429 ở request thứ 6 (đây là control, không phải lỗi);
  fail-open khi Detection unreachable (availability thắng).
- **CONFIGURATION ISSUE**: ML Service không chạy trong hotfix stack → check #10 đo
  fallback thay vì đường ML thật. Không phải bug.
- **KNOWN LIMITATION**: pre-token gate chỉ gate `high`/`critical`; `medium` đi thẳng.

### Ràng buộc đã tôn trọng

- **Không** thêm auto account lock chỉ vì login sai nhiều lần (cơ chế lock là IAM
  explicit, do admin kích hoạt).
- **Không** thay đổi policy của owner.

---

## 4. BUG-03 — POLICY EDITOR

Owner đã xác nhận rule có thể tồn tại sau F5 → **không sửa persistence backend**.

### Root causes

1. **Không có success feedback sau save.** Màn hình y hệt trước khi bấm; cách duy nhất
   biết draft đã lưu là reload trang.
2. **Error feedback render sau sticky footer** → bị footer đẩy khỏi viewport.
3. **Structured detail bị drop.** Backend trả `{ detail: { message, problems } }`; parser
   cũ chỉ hiểu `detail` là string → mất `problems` (phần actionable).
4. **Draft không đồng bộ với server.** Editor giữ bản riêng; sau save màn hình vẫn hiện
   giá trị **trước** save, và save lần hai gửi `updated_at` cũ → 409 *"Policy was modified
   by someone else"* — xung đột với không ai.
5. **Frozen policy vẫn editable** khi có `?edit=1` → mâu thuẫn banner "chỉ đọc" và 409 của
   backend.

### Sửa

| File | Thay đổi |
|---|---|
| `frontend/src/lib/errors.ts` | `parseStructuredDetail(body)` → `{ message, problems }`; `ApiError.problems`; `apiErrorFromResponse` ưu tiên structured detail |
| `frontend/src/features/policies/components/PolicyEditor.tsx` | `expectedUpdatedAt` state (theo `updated_at` mới), `savedAt` state, `useEffect` re-seed draft khi server đổi, feedback trong sticky bar |
| `frontend/src/features/policies/pages/PolicyDetailPage.tsx` | `editable = !frozen` (bỏ bypass `?edit=1`), `activatable = !is_active && activated_at === null` |

**Save và Activate là hai thao tác riêng** — editor không bao giờ activate; activation chỉ
được đề nghị cho policy chưa từng active.

### Read-only policy trên môi trường owner

Policy `"M13.2 E2E-05 concurrency policy"` được kiểm tra **read-only**: `GET` detail,
không `PUT`, không `DELETE`, không activate. Trạng thái `activated_at IS NULL` +
`is_active = false` → editor hiện chế độ sửa, và **mọi** write lên policy đã từng active
đều bị backend từ chối 409 *"Policy is immutable"*.

Không tự xóa, chỉnh sửa hoặc kích hoạt bất kỳ policy nào trong database owner.

### E2E thật

`frontend/e2e/e2e-11-policy-editor.spec.ts`:

```
Thêm rule (new_device) → Save → F5 → Sửa lần hai (score 0.95) → Save (không 409)
→ Activate → policy FROZEN (read-only, không nút lưu/kích hoạt)
→ Login thật → Detection chấm → alert mang policy_id của policy vừa activate
```

Bằng chứng cuối là **record của backend**: alert do Detection Engine tạo có
`policy_id` bằng đúng policy mà test vừa activate.

Vì policy trong test chấm **mọi** login là `high`, pre-token gate sẽ giữ token mọi login —
nên scenario:

- lấy token của analyst **trước** khi activate;
- `beforeEach` **và** `afterEach` gọi `restoreActivePolicy()` — để scenario không để lại
  policy "always-high" đang active, làm hỏng các scenario khác của suite.

### Unit tests

`frontend/src/features/policies/policyEditorHotfix.test.tsx` — **11/11**:

- B03-1: save thành công được xác nhận
- B03-2: save thất bại được báo ngay cạnh nút lưu
- B03-3: structured `detail.message` / `detail.problems` hiển thị
- B03-4: draft theo server (kể cả sau refetch), `expected_updated_at` đúng
- B03-5: policy frozen giữ read-only
- + các invariant sống sót qua fix

---

## 5. SAFETY

### `scripts/hotfix_stack.sh` — verify coordinate trước mọi thao tác ghi

Hậu tố `_ci_demo` **không đủ** để bảo đảm an toàn: đó là *tên*, và tên có thể bị copy
vào một env file trỏ đi bất cứ đâu. Điều thực sự làm một database disposable là
**coordinate** của nó.

| Layer | Kiểm tra | Refuse khi |
|---|---|---|
| 1 | Exact database allowlist (hard-coded, không override được) | tên nằm ngoài `sentinel_{core,detection,ml}_ci_demo` |
| 2 | Marker `_ci_demo` (**thêm** vào allowlist) | tên thiếu marker |
| 3 | Effective driver destination (bóc `postgresql+psycopg2://` trước khi parse) | host/port ≠ `127.0.0.1:55433` |
| 4 | Container publish port — đọc **live** từ Docker daemon | port do container khác publish, hoặc không container nào publish |
| 5 | Data volume | volume là named volume của owner |
| 6 | Owner stack (port `55432`/`56379`, db `*_demo`) | bất kỳ target nào chạm owner |

3 negative case đã kiểm chứng → đều bị từ chối:

```
sentinel_core_demo   (tên của owner)  → ERROR: không có trong allowlist
127.0.0.1:55432      (port của owner)  → ERROR: không phải 127.0.0.1:55433
sentinel_core_owner  (ngoài allowlist) → ERROR: không có trong allowlist
```

### `scripts/bug02_verification.py` — allowlist context-specific

Core và Detection có **entry riêng**; một script không thể dùng entry của Core để chạm
Detection DB. Refuse **trước khi** mở connection. Kiểm tra cả container publish port.

### Write entrypoints khác

| Script | Guard |
|---|---|
| `scripts/e2e_fixtures.py` | `scripts/e2e_fixtures_guard.py` — fail-closed, allowlist + marker + host + context ownership + `E2E_ALLOW_WRITE_TO` phải khớp target |
| `scripts/demo_seed_demo.py` | `assert_demo_database()` — marker `_demo`, kiểm tra **trước** khi chạm một row |
| `scripts/ci_bootstrap_postgres.sh` | allowlist hard-coded + marker `_test` |
| `scripts/ci_bootstrap_demo_databases.sh` | 5 lớp: allowlist, marker, no-overlap, server state, acknowledgement phải khớp allowlist |

### Owner stack

| | Owner | Hotfix (disposable) |
|---|---|---|
| PostgreSQL | 55432 | **55433** |
| Redis | 56379 | **56380** |
| API | 58000 | **59000** |
| Vite | 55173 | **59173** |
| SMTP | 51025 | **51026** |
| Database | `*_demo` | `*_ci_demo` |

Owner stack **không bị chạm** trong suốt đợt hotfix.

### Dọn dẹp

Các process disposable đã dừng sau khi kiểm thử: API/Vite/SMTP của hotfix stack, backend
+ SMTP sink của frontend-integration job. **Volume không bị xóa** (chưa được phê duyệt).

---

## 6. CANONICAL CI

Chạy đúng theo `.github/workflows/ci.yml`, trên PostgreSQL/Redis disposable, Node 22,
Python 3.12.

| Job | Step | Kết quả |
|---|---|---|
| Backend | `scripts/ci_verify_tests.py` (zero failure **AND** zero skip) | **1624 passed, 0 failed, 0 skipped** |
| Backend | `scripts/m10_http_smoke.py` | **79 passed, 0 failed** |
| Frontend | `tsc -b --force` | PASS |
| Frontend | `npm run lint` | PASS |
| Frontend | `npm run test` | **288 passed, 0 failed** (20 files) |
| Frontend | `npm run build` | PASS |
| Frontend integration | `npm run test:integration` | **50 passed, 0 failed** (3 files) |
| Browser E2E | Playwright Chromium, real stack | **27 passed, 0 failed** |

Tổng: **2058 test, 0 failed, 0 skipped.**

---

## 7. GIT DIFF

```
frontend/src/features/policies/components/PolicyEditor.tsx  | 141 +++++++++--
frontend/src/features/policies/pages/PolicyDetailPage.tsx   |  39 ++-
frontend/src/lib/errors.ts                                 |  84 ++++++-
scripts/hotfix_stack.sh                                    | 262 ++++++++++++++++++-
```

Thêm mới:

```
frontend/e2e/e2e-11-policy-editor.spec.ts
frontend/src/features/policies/policyEditorHotfix.test.tsx
scripts/bug02_verification.py
```

---

## 8. EVIDENCE BROWSER THẬT

Toàn bộ E2E chạy Chromium thật → FastAPI thật → PostgreSQL thật + Redis thật. Không
mock request nào được intercept.

Artefact (trace/screenshot/video) ghi vào `.ci/e2e/` — gitignored, vì trace chứa bearer
token và OTP.

Kịch bản demo UI ngắn cho từng bug: mục 9.

---

## 9. KỊCH BẢN DEMO UI

### Bug 1 — IAM lock (admin)

1. Đăng nhập `demo_admin`.
2. **Quản lý người dùng** → chọn một user (không phải admin duy nhất) → **Khóa tài khoản**.
3. User đó bị đăng xuất ngay; phiên cũ không dùng lại được (refresh token chết).
4. **Mở khóa** → user đăng nhập lại được.
5. Thử khóa chính admin cuối cùng → hệ thống **từ chối** với lý do rõ ràng.

### Bug 2 — BUG-02 pre-token gate (user)

1. Đăng nhập bằng **mật khẩu sai** vài lần.
2. Login thứ 6 từ cùng IP → **429 "Too many requests"**.
3. Khi policy chấm `high`/`critical`: màn hình **yêu cầu OTP** thay vì cấp token.
4. Nhập OTP sai → vẫn chưa có token.
5. Nhập OTP đúng → phiên mới sống, **không** bị revoke.

### Bug 3 — BUG-03 policy editor (admin)

1. **Chính sách phát hiện** → tạo draft.
2. Mở editor → **Thêm quy tắc** → điền → **Lưu thay đổi**.
3. **Ngay dưới nút lưu** xuất hiện xác nhận *"Đã lưu thay đổi"*. *(trước fix: im lặng)*
4. **F5** → rule vẫn còn, đúng giá trị đã sửa.
5. Sửa điểm rule lần nữa → **Lưu** → **không** có 409. *(trước fix: "Policy was modified by someone else")*
6. **Kích hoạt chính sách** → xác nhận trong dialog → policy **ĐANG ÁP DỤNG**.
7. Trình duyệt hiện **chỉ đọc**, không còn nút lưu. *(trước fix: `?edit=1` vẫn sửa được)*
8. Đăng nhập thật → Detection chấm → alert trong **hàng đợi cảnh báo** trỏ đúng policy
   vừa kích hoạt.

### Bug 4 — BUG-03 lỗi (admin)

1. Sửa rule sai (ví dụ tên trùng) → **Lưu**.
2. Lỗi hiện **ngay cạnh nút lưu**, kèm danh sách `problems` từ backend.
3. *(trước fix: lỗi nằm dưới sticky footer, không thấy; và `problems` bị drop)*

---

## 10. HƯỚNG DẪN OWNER CẬP NHẬT — KHÔNG MẤT DATABASE

Các thay đổi **không** đụng migration, **không** đụng schema, **không** có
`DROP SCHEMA`, **không** có thay đổi cột.

```bash
git fetch origin
git checkout fix/admin-account-lock
git pull

# Frontend: build lại
cd frontend
npm ci
npm run build

# Backend: restart, KHÔNG drop database
sudo systemctl restart sentinel-auth
# hoặc, với docker compose:
docker compose up -d --build
```

Dữ liệu hiện tại được giữ nguyên:

- Bảng không đổi → dữ liệu cũ đọc được ngay.
- Session cũ vẫn dùng được (cơ chế SESSION-LITE không đổi).
- Policy cũ vẫn đọc được.

**Sau khi merge**, hãy tạo **policy version mới** thay vì sửa policy đang active: policy
đã từng active là read-only theo thiết kế (backend trả 409 *"Policy is immutable"*). Đó
là hành vi **đúng**, không phải lỗi.

Nếu cần hạn cấp dịch vụ ngay mà chưa merge:

```bash
git checkout fix/admin-account-lock && git pull
```

---

## 11. PHẠM VI

- **KHÔNG** merge main.
- **KHÔNG** đổi tag `v3.3.0`.
- **KHÔNG** mở lại SESSION-01, **KHÔNG** đổi kiến trúc SESSION-LITE.
- **KHÔNG** mở rộng sang feature mới.
- **KHÔNG** tự merge PR.
- **KHÔNG** rollback hay thiết kế lại cơ chế khóa tài khoản.

### Ghi chú

Các file `tests/test_r2_*.py` và `docs/SESSION-01-R2-*.md` (artifact của SESSION-01-R2,
thuộc nhánh `feature/secure-session-persistence`) đã được **park ra ngoài repository**
tại `/run/media/thaus/Lab/1_Project/sentinel-auth/_parked-session01-r2/` — chúng import
`app.session_cookies`, module không tồn tại trên nhánh này, và chúng chặn collection
của canonical CI. Không xóa, không sửa.
