# AUTH-DETECTION-HOTFIX — BÁO CÁO TỔNG HỢP

**Trạng thái: `AUTH-DETECTION-HOTFIX VERIFIED`** — cả ba nhóm hotfix đạt tiêu chí
nghiệm thu và canonical CI hoàn toàn thành công.

| Nhóm | Trạng thái | Bằng chứng |
|---|---|---|
| IAM account lock & session revocation | VERIFIED | 34/34 focused test |
| BUG-02 — rate limit, detection, pre-token gate | VERIFIED | 10/10 OK, 0 BUG |
| BUG-03 — policy editor | VERIFIED | 16/16 unit + 1/1 E2E |
| CRITICAL enforcement evidence | VERIFIED | 7/7 official regression test |

> **Commit / tree / run ID của release candidate:** xem mục
> [12. RELEASE CANDIDATE](#12-release-candidate). Con số ở đầu file là của
> commit trung gian, không phải của ứng viên cuối cùng.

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

#### Mô tả CHÍNH XÁC last-admin guard (theo implementation thật)

`_guard_last_active_admin(db, target, role_id)` trong `app/iam.py` — bốn điều kiện,
theo đúng thứ tự:

1. `role_id != "SECURITY_ADMIN"` → guard **không** áp dụng, trả về im lặng.
2. Target **không** giữ role `SECURITY_ADMIN` (đọc từ bảng `user_roles` qua
   `_user_has_role`) → guard **không** áp dụng. Đây là điểm hotfix sửa: trước đây
   `lock_user` truyền literal `"SECURITY_ADMIN"` cho **mọi** target, nên khóa một
   tài khoản `USER` thường bị từ chối bằng 409.
3. Target **không** active (`status != "active"`) → guard **không** áp dụng: một admin
   đã bị khoá/suspend không phải là "admin active", nên thao tác không làm mất admin
   nào.
4. Đếm `user_roles` ⨝ `users` với `role_id = 'SECURITY_ADMIN'` **AND**
   `users.status = 'active'`. Nếu `count <= 1` → **409 "Cannot remove or lock the last
   active SECURITY_ADMIN"**.

Điểm cần nói rõ: phép đếm ở bước 4 là **toàn bộ admin đang active**, và target vẫn
được tính trong đó — nhưng ở bước 3 target đã phải là `active` và ở bước 2 phải
thực sự giữ role. Vì vậy khi `count == 1`, admin duy nhất đó **chính là target**, và
việc khóa target sẽ để lại 0 admin active → bị từ chối. Nói cách khác, điều kiện
"không còn admin active nào sau thao tác" được bảo đảm bằng cách kiểm tra
`count <= 1` **sau khi** đã xác nhận target là admin active.

### Ngữ nghĩa khóa tài khoản — KHÔNG cam kết push logout tức thời

Khi admin khóa một tài khoản (`POST /api/v1/admin/users/{id}/lock`):

- **Session đã cấp bị thu hồi ngay** trong database (`sessions.revoked_at` được set
  cho mọi session còn sống của target).
- **Token đang cầm trên trình duyệt mất hiệu lực ở request kế tiếp** — mọi request
  có `Authorization: Bearer` đều tra cứu session theo `revoked_at IS NULL`
  (`app/authz.py`) nên bị **401 "Invalid or expired session"**.
- **F5** trên trình duyệt sẽ thấy phiên không còn hợp lệ và bị đưa về màn hình đăng
  nhập.
- **Refresh token cũ cũng bị từ chối** sau khi unlock, vì session đã bị revoke.
- **Login mới bị từ chối** với **423 "Account is locked"** (`app/auth.py`).
- **MFA đang chờ** cũng không cấp được phiên: `app/auth.py` kiểm tra
  `user.status != "active"` ngay trước khi mint session.

**KHÔNG** cam kết rằng hệ thống đẩy logout tức thời qua WebSocket/push. Cơ chế
được triển khai là **thu hồi session + kiểm tra trạng thái ở request kế tiếp**, nên
một tab đã mở sẽ mất quyền khi gửi request tiếp theo hoặc khi F5, chứ không bị
đẩy ra khỏi màn hình ngay lập tức.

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
| Backend | 1120 passed, 1 failed, 89 skipped | `RUN_LOGIN_EVENT_DELIVERY=0` bị nhiễm từ `.ci/hotfix/hotfix.env` vào shell của phiên trước; biến môi trường bị `set -a` export rồi đọc lại bởi mọi con trình | **1631 passed, 0 failed, 0 skipped** |
| Frontend | 260 passed, 17 failed | Host Node **v24.22.1**: undici global `Request` kiểm tra `AbortSignal` theo Node global realm, không theo jsdom realm → React Router v7 navigation lỗi. CI dùng Node **22** | **293 passed, 0 failed** dưới Node 22 (`/usr/bin/node`) |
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

> **Nguồn bằng chứng:** một-off verification harness chạy trên **stack disposable**
> thật (API 59000, PG 55433, SMTP 51026). Harness này **không** còn nằm trong
> source release — xem mục [5. SAFETY](#5-safety). Output của lần chạy được lưu
> kèm evidence tại
> `_preserved-artifacts/hotfix-verification-harness/evidence/bug02-verification.txt`
> (ngoài repository). **Kết quả: `OK=10, BUGS=0`.**
>
> **Giới hạn của bằng chứng này:** đây là bằng chứng **một lần chạy** trên môi
> trường disposable, không phải regression test chạy trong CI. Những phần đã
> được đưa thành **regression test chính thức** nằm trong `tests/` và chạy trong
> canonical CI (xem mục 3.1 và mục 6).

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

### 3.1. Bằng chứng CRITICAL enforcement — đã nâng thành regression test chính thức

Bằng chứng một-lần ở hàng #9 trên **chưa đủ** theo yêu cầu: nó không chứng minh
assessment gắn với **đúng user/event**, không phân biệt được **audit row mới** với
**audit row lịch sử**, và không chứng minh **session của target thực sự bị revoke**.

Vì vậy phần evidence này đã được viết thành **regression test chính thức**:
`tests/test_critical_enforcement_evidence.py` — **7/7 PASS**, chạy trong canonical CI
matrix (Python 3.11 và 3.12). Test đi qua **đúng đường thật**:

```
POST /api/v1/internal/login-events   → Detection chấm điểm, persist risk_assessments
  → POST /api/v1/internal/actions    → Core thực thi REVOKE_SESSIONS
    → sessions.revoked_at được set
    → audit_logs "protective_action:REVOKE_SESSIONS"
```

Chỉ socket được thay bằng ASGI transport (`core_receiver` trong `tests/conftest.py`);
router Core thật, verify `X-Internal-Secret` thật và ghi database thật đều chạy.

| # | Câu hỏi của Technical Lead | Test | Kết quả |
|---|---|---|---|
| 1 | Assessment gắn với **đúng user/event** | `test_a_critical_login_revokes_the_target_sessions` | `risk_assessments.login_attempt_id` = attempt của event này; attempt đó có `user_id` = target; `policy_id` = policy active |
| 2 | **Đúng `REVOKE_SESSIONS` action mới**, không lấy nhầm audit row lịch sử | cùng test | Test cố tình tạo một audit row **stale** (`sessions_revoked: 7`, không có idempotency key) trước khi gửi event; sau đó khẳng định có **2** row, row mới mang `change_reason = idempotency:detection:{attempt_id}:REVOKE_SESSIONS` và `after_state.sessions_revoked = 1`, còn row stale **bị giữ nguyên** |
| 3 | **Phiên mục tiêu thực sự bị revoked** | `test_a_critical_login_revokes_the_target_sessions` + `test_the_revoked_session_no_longer_authenticates` | `sessions.revoked_at IS NOT NULL`; và query session sống theo `access_token_hash` trả **0** — token đã chết, không còn xác thực được |
| 4 | Bystander không bị đụng | `test_a_critical_login_revokes_the_target_sessions` | session của user khác vẫn `revoked_at IS NULL` |
| 5 | Replay cùng event không revoke lần hai | `test_a_replay_of_the_same_event_is_not_a_second_revocation` | gửi lại cùng `event_id` → đúng **1** Core call |
| 6 | Hai event khác nhau → hai enforcement khác nhau | `test_a_second_critical_event_does_not_double_revoke` | 2 idempotency key khác nhau; session cũ giữ nguyên `revoked_at` |
| 7 | **HIGH không revoke** (chỉ CRITICAL mới revoke) | `test_high_does_not_revoke_the_sessions` | action là `REQUIRE_MFA`; **không** có audit row `protective_action:REVOKE_SESSIONS` nào cho user |

**Mutation test** (để chứng minh test thật sự bắt lỗi, không pass theo may mắn):

| Mutation | Kết quả |
|---|---|
| `REVOKE_SESSIONS` không revoke gì (`sessions_revoked = 0`) | **3 test FAIL** |
| `RISK_ACTION_MAP["critical"] = "REQUIRE_MFA"` | **2 test FAIL** |

### 3.2. Ngữ nghĩa verdict MFA — HIGH sau MFA không revoke phiên mới, CRITICAL vẫn có thể revoke

Đây là điểm cần nói rõ vì hai hành vi **khác nhau** và dễ bị gộp làm một:

| Verdict | Action gửi đi | Phiên đã cấp trước đó | Phiên tạo **sau** MFA |
|---|---|---|---|
| `high` | `REQUIRE_MFA` | **bị cắt** (đây là điểm của `REQUIRE_MFA`: token cấp trước khi Detection chạy sẽ không còn dùng được) | **giữ nguyên** — Detection bỏ qua hẳn action khi `outcome = mfa_success` và `mfa_used = true` (`app/detection.py`) |
| `critical` | `REVOKE_SESSIONS` | **bị cắt** | **vẫn có thể bị revoke** — nhánh CRITICAL không bị bỏ qua sau MFA |

Nói cách khác: **HIGH sau MFA không revoke nhầm phiên mới**; nhưng **CRITICAL vẫn có
thể revoke**, kể cả phiên vừa tạo sau MFA. Cả hai đều được ghim bằng test chính thức:
`test_high_after_a_successful_mfa_does_not_revoke_the_new_session` (HIGH → 0 Core
call, session sống) và `test_a_critical_login_revokes_the_target_sessions` (CRITICAL →
session bị revoke).

### 3.3. ML V2 — CHƯA nằm trong verification lần này

**ML V2 thật chưa được verify trong lần chạy này.** ML Service không chạy trong hotfix
stack, nên mọi điểm số trong evidence đến từ **rule engine** và
`ml_status = "unavailable"` với `ml_score = NULL`. Điều này được ghi rõ trong test
`test_the_ml_service_is_not_part_of_this_evidence`, vốn khẳng định
`combined_score == rule_score`.

Trong lần verification này **không** retrain, **không** promote, **không** thay đổi
model nào. Vì vậy report **không** tuyên bố bất kỳ điều gì về đường ML V2.

### 3.4. `check_active_policy()` đọc DISPOSABLE DB — không phải owner DB

Hàm `check_active_policy()` trong harness đọc **database disposable** của hotfix
stack (`sentinel_detection_ci_demo`), **không** đọc database của owner. Vì vậy report
**không** tuyên bố "đã verify active policy của owner" dựa trên hàm này.

Bằng chứng riêng cho policy của owner là **read-only**: `GET /policies` trên môi
trường owner, `activated_at IS NULL` + `is_active = false` → editor hiện chế độ sửa;
mọi write lên policy đã từng active đều bị backend từ chối 409 *"Policy is
immutable"*. Nguồn bằng chứng này được nêu rõ ở mục 4.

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

### 4.1. Bảo toàn bản nháp (draft preservation)

Vòng review cuối phát hiện: `useEffect` re-seed **toàn bộ** form mỗi khi
`policy.updated_at` đổi. Một background refetch (invalidate cache) khi người dùng
đang có thay đổi chưa lưu sẽ **ghi đè âm thầm** những gì họ vừa gõ — và nếu token
concurrency cũng bị nâng theo, một bản nháp cũ sẽ **ghi đè thay đổi của người khác**
mà backend không hề biết.

Sửa trong `PolicyEditor.tsx`:

| Hành vi | Mô tả |
|---|---|
| **Theo dõi `isDirty`** | Draft được so với một **snapshot** (`DraftSnapshot`) — bản policy mà form được seed từ đó — chứ không so với `policy` prop. Nếu so với prop thì sau một refetch, prop đã mang bản server mới và mọi lúc cũng báo "dirty". |
| **Sạch → cho phép đồng bộ** | Khi `!isDirty`, form nhận nguyên bản server (kèm `expected_updated_at` mới). |
| **Dirty + refetch → giữ draft** | Khi `isDirty` và server trả `updated_at` mới: form **không** bị đụng, và **token concurrency cũ được giữ nguyên** — nhờ vậy backend vẫn là bên quyết định (409 "Policy was modified by someone else" nếu có người khác đã ghi). |
| **Thông báo có phiên bản mới** | Banner "Máy chủ có phiên bản mới hơn (…)" hiện lên, kèm nút **"Tải lại từ máy chủ"**. |
| **Tải lại là hành động chủ động** | Chỉ khi người dùng bấm nút, form mới nhận bản server và đặt lại `expected_updated_at` theo bản đó. Không có đường nào khác ghi đè draft. |
| **Sau own save → đồng bộ từ response** | `onSuccess` dùng **chính response của save** (`saved.updated_at` + `saved.rules` + `saved.config`) làm nguồn đồng bộ, không dựa vào lần đọc lại sau đó. |
| **Chỉnh thêm → thay thông báo success** | Khi `isDirty`, thông báo "Đã lưu thay đổi lúc …" bị **thay** bằng "CÓ THAY ĐỔI CHƯA LƯU". |
| **Cảnh báo trước Activate** | `PolicyDetailPage` nhận cờ `onDirtyChange`; hộp thoại xác nhận kích hoạt nói rõ thay đổi chưa lưu **sẽ không có hiệu lực** vì activation chỉ đưa bản **đã lưu** vào áp dụng. |

**Optimistic concurrency được giữ nguyên**: `expected_updated_at` vẫn là **chuỗi
thô** server trả về (mất độ chính xác microsecond nếu đi qua `Date`), và mọi lần
lưu đều gửi token của **phiên bản mà draft dựa trên**.

**Lifecycle của Activate theo contract Backend hiện hành** — frontend không tự chế
quy định mới:

- `POST /policies/{id}/activate` chỉ đọc policy đã lưu trong database và **không**
  mang nội dung draft. Đó là lý do cảnh báo "thay đổi chưa lưu không có hiệu lực" là
  chính xác, không phải một quy tắc tự đặt.
- Backend chỉ cho kích hoạt policy chưa từng active; `activated_at` không bao giờ bị
  xoá, nên policy đã từng active là **đóng băng vĩnh viễn**.
- `PUT` trên policy đã từng active trả **409 "Policy is immutable"** (kiểm tra bất biến
  chạy **trước** kiểm tra concurrency).
- Editor **read-only** khi frozen (`is_active || activated_at !== null`), và nút
  "Kích hoạt chính sách" không được đề nghị cho policy đã từng active.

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

`frontend/src/features/policies/policyEditorHotfix.test.tsx` — **16/16**:

- B03-1: save thành công được xác nhận
- B03-2: save thất bại được báo ngay cạnh nút lưu
- B03-3: structured `detail.message` / `detail.problems` hiển thị
- B03-4: draft theo server (kể cả sau refetch), `expected_updated_at` đúng
- B03-5: policy frozen giữ read-only
- **B03-6: draft sống sót qua background refetch** (nhóm mới, 5 test):
  - draft **không** bị ghi đè và token cũ **không** bị nâng khi server có bản mới;
  - bản server chỉ được nạp **khi** người dùng bấm "Tải lại từ máy chủ";
  - sau reload, lần lưu kế tiếp mang token của bản server vừa nạp;
  - thông báo success bị **thay** bằng indicator "có thay đổi chưa lưu" khi sửa thêm;
  - hộp thoại kích hoạt cảnh báo khi còn thay đổi chưa lưu.
- + các invariant sống sót qua fix

**Mutation test** trên nhóm B03-6: vô hiệu hoá nhánh "dirty → giữ draft"
(`if (false && dirtyRef.current)`) làm **3 test FAIL**, xác nhận test bắt đúng lỗi chứ
không pass theo may mắn.

---

## 5. SAFETY

### 5.0. Quyết định: hai script dùng một lần ĐÃ BỊ LOẠI khỏi source release

`scripts/hotfix_stack.sh` và `scripts/bug02_verification.py` là **verification harness
của đúng đợt hotfix này**, không phải công cụ vận hành và cũng không phải test.

Vì vậy chúng **đã bị `git rm` khỏi nhánh release**. Lý do nêu rõ:

- `hotfix_stack.sh` dùng **chung** một allowlist database cho Core, Detection và ML —
  vi phạm nguyên tắc context-specific mà chính script khác trong repo đã tuân thủ.
- Nó chỉ **parse authority của DSN**, chưa chứng minh được **effective driver
  destination** thực sự (driver suffix, `query overrides`, `libpq environment`).
- Volume guard chủ yếu dựa vào **tên** volume.
- `stop_process` tin **PID file** mà không kiểm tra **process ownership**.
- `bug02_verification.py` cần kiểm tra thực tế **đích kết nối** và các **URL có thể
  phát sinh thao tác ghi** — điều mà một script verification dùng một lần không nên
  mang theo trong một bản release.

**Không chạy lại** hai script này trên máy owner.

**Evidence KHÔNG bị xoá.** Toàn bộ script và output của lần chạy được lưu ngoài
repository, tại:

```
/run/media/thaus/Lab/1_Project/sentinel-auth/_preserved-artifacts/
    hotfix-verification-harness/
        scripts/
            hotfix_stack.sh
            bug02_verification.py
        evidence/
            bug02-verification.txt        ← output OK=10, BUGS=0
            hotfix.env
            before-fix-pytest.txt
            after-fix-pytest.txt
            after-fix-vitest.txt
            after-fix-e2e.txt
```

**Các regression test chính thức được giữ nguyên** trong repository và chạy trong
canonical CI:

| File | Nội dung |
|---|---|
| `tests/test_iam_lock_hotfix.py` | IAM lock & session revocation — 34 test |
| `tests/test_critical_enforcement_evidence.py` | CRITICAL enforcement evidence — 7 test (mục 3.1) |
| `frontend/src/features/policies/policyEditorHotfix.test.tsx` | Policy editor — 16 test |
| `frontend/src/features/admin/iamLockHotfix.test.tsx` | IAM lock (frontend) — 12 test |
| `frontend/e2e/e2e-10-iam-lock.spec.ts` | IAM lock E2E |
| `frontend/e2e/e2e-11-policy-editor.spec.ts` | Policy editor E2E |

Phần evidence **đã được nâng thành regression test chính thức** thì nằm trong `tests/`
và `frontend/src/**` — không nằm trong hai script đã loại.

### 5.1. Những gì script đã loại từng làm (lưu hành để audit)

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

### 5.2. `bug02_verification.py` — allowlist context-specific

Core và Detection có **entry riêng**; một script không thể dùng entry của Core để chạm
Detection DB. Refuse **trước khi** mở connection. Kiểm tra cả container publish port.

### 5.3. Write entrypoints khác (giữ nguyên trong repository)

| Script | Guard |
|---|---|
| `scripts/e2e_fixtures.py` | `scripts/e2e_fixtures_guard.py` — fail-closed, allowlist + marker + host + context ownership + `E2E_ALLOW_WRITE_TO` phải khớp target |
| `scripts/demo_seed_demo.py` | `assert_demo_database()` — marker `_demo`, kiểm tra **trước** khi chạm một row |
| `scripts/ci_bootstrap_postgres.sh` | allowlist hard-coded + marker `_test` |
| `scripts/ci_bootstrap_demo_databases.sh` | 5 lớp: allowlist, marker, no-overlap, server state, acknowledgement phải khớp allowlist |

### 5.4. Owner stack

| | Owner | Hotfix (disposable) |
|---|---|---|
| PostgreSQL | 55432 | **55433** |
| Redis | 56379 | **56380** |
| API | 58000 | **59000** |
| Vite | 55173 | **59173** |
| SMTP | 51025 | **51026** |
| Database | `*_demo` | `*_ci_demo` |

Owner stack **không bị chạm** trong suốt đợt hotfix.

### 5.5. Dọn dẹp

Các process disposable đã dừng sau khi kiểm thử: API/Vite/SMTP của hotfix stack, backend
+ SMTP sink của frontend-integration job. **Volume không bị xóa** (chưa được phê duyệt).

---

## 6. CANONICAL CI

Chạy đúng theo `.github/workflows/ci.yml`, trên PostgreSQL/Redis disposable, Node 22,
Python 3.11 và 3.12.

### 6.1. Số test case của MỘT backend matrix

| Bước | Lệnh | Kết quả |
|---|---|---|
| Backend | `scripts/ci_verify_tests.py` (zero failure **AND** zero skip) | **1631 passed, 0 failed, 0 skipped** |
| Backend | `scripts/m10_http_smoke.py` | **79 passed, 0 failed** |
| Frontend | `tsc -b --force` | PASS |
| Frontend | `npm run lint` | PASS |
| Frontend | `npm run test` | **293 passed, 0 failed** (20 files) |
| Frontend | `npm run build` | PASS |
| Frontend integration | `npm run test:integration` | **50 passed, 0 failed** (3 files) |
| Browser E2E | Playwright Chromium, real stack | **27 passed, 0 failed** |

Phép cộng cho **một** backend matrix:

```
1631 (pytest) + 79 (M10 smoke) + 293 (vitest) + 50 (integration) + 27 (E2E)
= 2080 test case
```

**Tổng: 2080 test case cho một backend matrix, 0 failed, 0 skipped.**

> Số liệu lấy từ log của run `47173784312` (xem mục 12):
> `[ci-verify] collected=1631 passed=1631 failed=0 skipped=0 error=0 xfailed=0`,
> `Tests 293 passed (293)`, `50 passed`, `27 passed`, `79 passed`.
> Run trước (`47167531578`) là `1624` + `288` = `2068`; release candidate này thêm
> **7** test evidence CRITICAL và **5** test draft preservation, nên `2080` là con số
> đúng của ứng viên này.

### 6.2. Phân biệt SỐ TEST CASE và SỐ LƯỢT CHẠY (test RUN)

`2080` là **số test case** của **một** backend matrix (Python 3.11 **hoặc** 3.12).

CI chạy **hai** backend matrix — Python 3.11 và Python 3.12 — mỗi matrix là một lần
chạy **độc lập** của **cùng bộ** test case đó. Vì vậy:

| | Số test case | Số lượt chạy (test run) |
|---|---|---|
| Backend pytest | 1631 | 1631 × 2 (py3.11 + py3.12) = **3262** |
| Backend M10 smoke | 79 | 79 × 2 = **158** |
| Frontend vitest | 293 | **293** (một lần) |
| Frontend integration | 50 | **50** (một lần) |
| Browser E2E | 27 | **27** (một lần) |
| **Tổng** | **2080** | **3790** lượt chạy |

Nói rõ để không nhầm: **2080 là số test case** (đây là con số nên báo cáo cho release
candidate). **3790 là số lượt chạy** qua cả hai phiên bản Python. Con số cũ **2058**
trong báo cáo trước là **sai** — nó thiếu 22 test so với release candidate này
(7 test evidence CRITICAL, 5 test draft preservation, và các điểm khác đã cân bằng ở
các commit trước).

### 6.3. Ma trận CI (5 job)

| Job | Python / Node | Kết quả |
|---|---|---|
| `Test & Smoke (py3.11)` | 3.11 | 1631 + 79 → PASS, 0 failed, 0 skipped |
| `Test & Smoke (py3.12)` | 3.12 | 1631 + 79 → PASS, 0 failed, 0 skipped |
| `Frontend (unit & build)` | Node 22 | 293 → PASS + tsc + lint + build OK |
| `Frontend (real HTTP integration)` | Node 22 | 50 → PASS |
| `Browser E2E (real Chromium)` | Node 22 | 27 → PASS |

Run ID của lần chạy cuối: xem mục 12.

---

## 7. GIT DIFF

Toàn bộ diff của PR #26 so với `dev` (base `b7b013d`) — xem mục 12 cho SHA và tree
chính xác của release candidate.

### 7.1. Backend

```
app/auth.py                     |  21 +
app/iam.py                      |  40 +-
tests/test_iam_lock_hotfix.py  | 893 +++++++++++++++++++++
tests/test_critical_enforcement_evidence.py | NEW (+~430)
```

### 7.2. Frontend

```
frontend/src/lib/errors.ts                                 |  95 ++-
frontend/src/features/policies/components/PolicyEditor.tsx | 379 ++++++++++++-
frontend/src/features/policies/pages/PolicyDetailPage.tsx  |  63 ++-
frontend/src/features/policies/policyEditorHotfix.test.tsx | 613 +++++++++++++++++++++
frontend/src/features/admin/iamLockHotfix.test.tsx         | 254 ++++++++++
frontend/e2e/e2e-10-iam-lock.spec.ts                       | 443 +++++++++++
frontend/e2e/e2e-11-policy-editor.spec.ts                  | 439 +++++++++++
frontend/e2e/support/{api,login,manifest,otp}.ts         |  70 +++--
frontend/e2e/e2e-01-user.spec.ts, e2e-04-actions.spec.ts   |  11 +-
```

### 7.3. Tài liệu

```
docs/AUTH-DETECTION-HOTFIX-REPORT.md
```

### 7.4. ĐÃ XOÁ khỏi release

```
scripts/hotfix_stack.sh        | 451 --------  (moved out, xem mục 5.0)
scripts/bug02_verification.py  | 1114 ----------  (moved out, xem mục 5.0)
```

Hai script này **không** bị xoá khỏi đời — chúng được lưu kèm evidence tại
`_preserved-artifacts/hotfix-verification-harness/` (ngoài repository).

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
3. Phiên của user đó bị thu hồi: **request kế tiếp** (hoặc **F5**) trả
   **401 "Invalid or expired session"** → trình duyệt quay về màn hình đăng nhập.
   *(Đây là cơ chế thu hồi session + kiểm tra ở request kế tiếp; KHÔNG phải push
   logout tức thời qua WebSocket.)*
4. User thử đăng nhập lại → **423 "Account is locked"**.
5. **Mở khóa** → user đăng nhập lại được; **refresh token cũ vẫn chết** (session đã bị
   revoke, không chỉ vì `status`).
6. Thử khóa chính admin cuối cùng → hệ thống **từ chối** với lý do rõ ràng.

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

### Bug 3b — BUG-03 bảo toàn bản nháp (admin)

1. Mở một policy **draft**, sửa một trường (ví dụ *Tên chính sách*) → banner
   **"CÓ THAY ĐỔI CHƯA LƯU"** hiện lên ngay cạnh nút lưu.
2. Để nguyên, đợi một background refetch (hoặc mở tab khác sửa policy đó) → banner
   **"Máy chủ có phiên bản mới hơn (…)"** hiện lên, kèm nút **"Tải lại từ máy chủ"**.
3. **Bản nháp của bạn vẫn còn nguyên** — không bị ghi đè.
4. Bấm **"Lưu thay đổi"** → backend trả **409 "Policy was modified by someone else"** nếu
   có người khác đã ghi (optimistic concurrency được giữ nguyên).
5. Bấm **"Tải lại từ máy chủ"** → form nhận bản server, banner biến mất, và lần lưu kế
   tiếp mang token của bản vừa nạp.
6. Nhấn **"Kích hoạt chính sách"** khi còn thay đổi chưa lưu → hộp thoại cảnh báo
   thay đổi chưa lưu **sẽ không có hiệu lực**.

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

Hai script verification một-lần (`scripts/hotfix_stack.sh`,
`scripts/bug02_verification.py`) cũng được **park ra ngoài repository** tại
`_preserved-artifacts/hotfix-verification-harness/` — lý do ở mục 5.0.

---

## 12. RELEASE CANDIDATE

| | |
|---|---|
| | |
|---|---|
| **PR** | [#26 — AUTH-DETECTION-HOTFIX](https://github.com/Albert-Tuan/sentinel-auth/pull/26) — target `dev` |
| **Base commit (`dev`)** | `b7b013d` |
| **Commit của release candidate (code)** | `0f7981003992f1c8b088bb2a3289c269e85b7abc` |
| **Tree của release candidate** | `f37fe8e77f8a2eac8f0b9c23b5aa5bafe695aa7a` |
| **GitHub Actions run ID (của commit trên)** | `47173784312` |
| **Trạng thái CI** | 5/5 job PASS, 0 failed, 0 skipped |
| **Số test case (một backend matrix)** | **2080** |
| **Số lượt chạy (py3.11 + py3.12)** | **3790** |

Run `47173784312` là run của **đúng** commit trên, đọc trực tiếp từ log:

```
[ci-verify] collected=1631 passed=1631 failed=0 skipped=0 error=0 xfailed=0
Tests  293 passed (293)
50 passed        (frontend integration)
27 passed        (browser E2E, Chromium thật)
79 passed        (M10 real-HTTP smoke)
```

Job của run: `Test & Smoke (py3.11)`, `Test & Smoke (py3.12)`,
`Frontend (unit & build)`, `Frontend (real HTTP integration)`,
`Browser E2E (real Chromium)` — 5/5 `success`, không job nào `skipped`, không job nào
`failure`.

> Nhánh `fix/admin-account-lock` có thêm **hai commit chỉ sửa báo cáo này** nằm trên
> commit code ở trên (`31dd083`, `9e34ae2`). Chúng không đổi một dòng code nào và
> không đổi hành vi nào; CI của chúng cũng xanh 5/5 — xem tab **Actions** trên PR #26.
> Ứng viên phát hành là commit **code** ở dòng trên, vì đó là commit mà evidence
> CRITICAL và các con số test trong báo cáo này được đo trên.
>
> Con số `43e9044…` ở đầu file là của commit trung gian và **không** phải release
> candidate.

### 12.1. Nội dung release candidate này

| # | Hạng mục | Kết quả |
|---|---|---|
| 1 | Policy Editor — bảo toàn bản nháp | `isDirty`, giữ draft + token cũ khi refetch, banner phiên bản mới, nút tải lại, đồng bộ từ response của own save, indicator "chưa lưu" thay success, cảnh báo trước Activate |
| 2 | Safety — loại script một-lần khỏi release | `hotfix_stack.sh` + `bug02_verification.py` đã `git rm`; evidence lưu ngoài repo; regression test chính thức giữ nguyên |
| 3 | Evidence CRITICAL | `tests/test_critical_enforcement_evidence.py` — 7 test: user/event correlation, audit row mới vs lịch sử, session thực sự bị revoke, HIGH không revoke, HIGH sau MFA không revoke phiên mới |
| 4 | Report correction | Số test 2080 (một backend matrix) + phân biệt 3790 lượt chạy; last-admin guard đúng implementation; ngữ nghĩa lock (request kế tiếp/F5); ngữ nghĩa MFA verdict; ranh giới ML V2 và `check_active_policy()` |

### 12.2. Ranh giới của release candidate

- **KHÔNG** thay đổi Detection logic — hành vi hiện tại là đúng, chỉ được **chứng minh**
  bằng regression test.
- **KHÔNG** verify ML V2 trong lần này; **không** retrain, **không** promote model.
- **KHÔNG** tuyên bố đã verify active policy của owner từ `check_active_policy()` — hàm
  này đọc disposable DB.
- **KHÔNG** đụng database owner, **KHÔNG** dừng stack của owner.
- **KHÔNG** merge PR, **KHÔNG** đổi tag `v3.3.0`.
