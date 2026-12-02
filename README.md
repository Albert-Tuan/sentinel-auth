# Sentinel Auth v3.3

**Hệ thống xác thực thích ứng theo rủi ro và quản lý cảnh báo đăng nhập bất thường.**

[![CI](https://github.com/Albert-Tuan/sentinel-auth/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Albert-Tuan/sentinel-auth/actions/workflows/ci.yml)

Sentinel Auth là đồ án xây dựng hệ thống xác thực, phát hiện rủi ro đăng nhập và hỗ trợ điều tra an ninh. Phiên bản này tích hợp M13, ML-DEMO-FINAL và SESSION-LITE. Hệ thống đã được kiểm thử cho môi trường demo cục bộ; **chưa được chứng nhận production-ready**.

## 1. Chức năng

| Vai trò | Chức năng |
| --- | --- |
| USER | Đăng ký, đăng nhập, MFA email OTP, quản lý hồ sơ, phiên và thiết bị tin cậy |
| SOC_ANALYST | Theo dõi cảnh báo, lịch sử đăng nhập, bằng chứng, timeline, phân công và xử lý cảnh báo; thực hiện protective actions |
| SECURITY_ADMIN | Quản lý người dùng, vai trò, khóa/mở khóa tài khoản, MFA, audit log và security policy |
| SECURITY_MANAGER | Dashboard, xu hướng rủi ro, thống kê cảnh báo, SOC KPI và ML Stats; truy cập SOC/policy theo RBAC |

Các quyền được kiểm tra tại backend. Trusted Device không bỏ qua MFA bắt buộc. SESSION-LITE giữ phiên qua F5 bằng refresh token trong sessionStorage; access token chỉ ở RAM. Phiên bị thu hồi hoặc hết hạn không được khôi phục.

## 2. Kiến trúc

Backend là **FastAPI modular monolith**, gồm ba bounded context, không phải ba tiến trình microservice độc lập.

```mermaid
flowchart TD
    UI["React / TypeScript / Vite"] --> API["FastAPI modular monolith"]
    subgraph API["FastAPI modular monolith"]
      C["Core: Auth, IAM, MFA, Sessions"]
      D["Detection: Rules, Risk, SOC"]
      M["ML: Inference, Model Registry"]
      A["Manager Analytics"]
      C -->|Pre-token check / login event| D
      D -->|Protective actions| C
      D -->|Six features| M
      A --> C
      A --> D
      A --> M
    end
    C --> CD[("Core PostgreSQL")]
    D --> DD[("Detection PostgreSQL")]
    M --> MD[("ML PostgreSQL")]
    C --> SMTP["SMTP sink / Email OTP"]
    MODEL["Optional verified ML artifact"] --> M
```

| Context | Database demo | Schema |
| --- | --- | --- |
| Core | sentinel_core_demo | [13 bảng](infra/postgres/schema-core-v3.3.sql) |
| Detection | sentinel_detection_demo | [7 bảng](infra/postgres/schema-detection-v3.3.sql) |
| ML | sentinel_ml_demo | [3 bảng và view](infra/postgres/schema-ml-service-v3.3.sql) |

Các context giao tiếp qua internal HTTP contracts có xác thực bằng `X-Internal-Secret`; không dùng cross-database foreign key. PostgreSQL quản lý phiên và dữ liệu nghiệp vụ. Redis được provision trong hạ tầng, chưa thay thế session store hay rate limiter.

**Stack:** Python 3.11/3.12, FastAPI, SQLAlchemy, PostgreSQL 16, React, TypeScript, Vite, TanStack Query, Docker Compose, pytest, Vitest và Playwright.

## 3. Quick start — local demo

Yêu cầu Linux hoặc WSL2, Python 3.11/3.12, Node.js 22, npm, Docker Compose (hoặc Podman được cấu hình tương thích). PostgreSQL client hữu ích để kiểm tra kết nối.

```bash
git clone https://github.com/Albert-Tuan/sentinel-auth.git
cd sentinel-auth
git switch main
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
(cd frontend && npm ci)
cp .env.demo.example .env.demo
```

Tạo hai secret riêng bằng `python -c 'import secrets; print(secrets.token_urlsafe(32))'`. Chỉnh `.env.demo`: thay INTERNAL_SECRET, POSTGRES_PASSWORD và mật khẩu trong **cả ba DATABASE_URL** cho khớp. Giữ ba database khác nhau, không sử dụng database có dữ liệu thật. Giữ ML_MODEL_PATH trống cho demo rule-only; ML_SERVICE_URL trống sẽ dùng DETECTION_URL. Mặc định DEMO_API_MODE=proxy.

```bash
bash scripts/demo_stack.sh start
bash scripts/demo_stack.sh status
```

| Thành phần | Địa chỉ mặc định |
| --- | --- |
| Frontend | http://127.0.0.1:55173 |
| API | http://127.0.0.1:58000 |
| Swagger | http://127.0.0.1:58000/docs |
| Liveness | http://127.0.0.1:58000/health |
| Readiness | http://127.0.0.1:58000/ready |
| PostgreSQL | 127.0.0.1:55432 |
| Redis | 127.0.0.1:56379 |
| SMTP sink | 127.0.0.1:51025 |

/health kiểm tra tiến trình; /ready kiểm tra các database và trạng thái dependency. Thiếu artifact ML có thể degraded nhưng vẫn ready, trong khi database bắt buộc không khả dụng sẽ trả 503.

### Dữ liệu demo (chỉ trên stack mới, dùng một lần)

**Cảnh báo:** seed, cleanup, scenarios, verify và E2E có thể thay đổi dữ liệu. Seed lại có thể ghi đè trạng thái fixture cũ. Hậu tố _demo không đủ chứng minh database thuộc stack được phép ghi. Trước khi chạy, kiểm tra file cấu hình tuyệt đối, cả ba DSN, host, port, driver destination, libpq overrides, database name thực tế và container/volume riêng; tuyệt đối không trỏ vào stack đang sử dụng.

Sau khi xác minh đúng stack mới:

```bash
DEMO_ENV_FILE="$PWD/.env.demo" python scripts/demo_seed_demo.py --seed --manifest-out .ci/demo/fixture-manifest.json
```

| Tài khoản fixture | Vai trò |
| --- | --- |
| demo_user | USER |
| demo_analyst | SOC_ANALYST + USER |
| demo_admin | SECURITY_ADMIN + USER |
| demo_manager | SECURITY_MANAGER + USER |

Mật khẩu fixture mặc định: `DemoPass!2026` (chỉ dành cho local demo, không dùng ở nơi khác). Admin luôn cần OTP khi đăng nhập mới; các vai trò khác có thể bị challenge theo risk policy. Đọc OTP cục bộ:

```bash
tail -n 30 "$(cat .ci/demo/otp-log.path)"
```

Không chia sẻ log chứa OTP hoặc token. Dùng profile/tab đăng nhập độc lập khi demo nhiều vai trò; tab duplicate có thể gặp refresh rotation conflict.

### Lifecycle

```bash
bash scripts/demo_stack.sh status
bash scripts/demo_stack.sh logs
bash scripts/demo_stack.sh logs-all
bash scripts/demo_stack.sh stop
bash scripts/demo_stack.sh restart
```

stop giữ volume. reset phá hủy volume và không nên dùng trên môi trường đang sử dụng. Backend-only deployment sử dụng scripts/deploy_local.sh và .env riêng; xem [hướng dẫn deployment](docs/DEPLOYMENT-v3.3.md).

## 4. Risk-based authentication

Core xác thực mật khẩu, gọi pre-token risk gate khi được bật, thực hiện MFA nếu cần và gửi login event để Detection lưu assessment. Detection dựng feature từ lịch sử, chấm rule, gọi ML nếu khả dụng, hợp nhất điểm, tạo cảnh báo và áp dụng protective actions theo policy.

Với policy demo mặc định: combined = 0.4 × rule_score + 0.6 × ml_score. Khi ML không khả dụng, combined = rule_score, ML score không được bịa hoặc thay bằng zero.

| Điểm mặc định | Risk | Decision label |
| --- | --- | --- |
| 0 đến dưới 0.25 | LOW | ALLOW |
| 0.25 đến dưới 0.50 | MEDIUM | ALLOW_LOG |
| 0.50 đến dưới 0.75 | HIGH | REQUIRE_MFA |
| 0.75 đến 1 | CRITICAL | BLOCK_ALERT |

Nhãn decision không đồng nghĩa khóa tài khoản vĩnh viễn. Pre-token gate có thể giữ token chờ MFA; enforcement tự động HIGH yêu cầu MFA và CRITICAL thu hồi phiên. MFA đã hoàn thành không bị yêu cầu lặp lại chỉ vì HIGH. SOC có thể yêu cầu MFA, thu hồi phiên, buộc đăng xuất hoặc khóa tài khoản thông qua action; Admin có thể mở khóa tài khoản. Policy có thể cấu hình lại trọng số/ngưỡng.

## 5. Machine learning — experimental

Isolation Forest V2 dùng sáu feature: hour_of_day, fail_count_24h, ip_change_rate_7d, new_device, average_login_interval_seconds, deviation_score. Nghiên cứu trên 10 triệu dòng [RBA v1.0.0](https://zenodo.org/records/6782156), chia theo thời gian 64/16/20; user agent là proxy cho device fingerprint.

| Model | ROC-AUC | Recall ATO | TP / FP |
| --- | ---: | ---: | ---: |
| Isolation Forest V1 | 0.4483 | 28.57% | 4 / 759212 |
| Isolation Forest V2 | 0.4535 | 14.29% | 2 / 89615 |
| XGBoost | 0.7545 | 0% | 0 / 3092 |

V2 giảm số false positive offline 88.2% so với kết quả tham chiếu V1 nhưng giảm recall; chỉ 14 ATO trong test và chưa xác minh từng dòng V1/V2 giống nhau. Không diễn giải thành giảm 88.2% cảnh báo của pipeline thực tế. ML có thể làm tăng hoặc giảm điểm hợp nhất so với rule-only. XGBoost chỉ dùng đối chứng, không tích hợp runtime.

### Demo với model thật

Artifact không nằm trong Git. Nhận bundle tin cậy từ nhóm hoặc tái lập notebook; kiểm tra SHA-256 trước khi deserialize joblib.

```text
v2-isolation-forest-rba-experimental.joblib
6d264898289e700d94666bed97fb391ad33a9d2e15bbebeedb68dea716bb7037
```

Tạo checkout, venv, compose project, cache, ports, DB và .env.demo riêng. Dùng các dependency ghi trong metrics (Python 3.12, scikit-learn 1.9.1, numpy 2.5.5, scipy 1.18.1, joblib 1.6.0). Đặt ML_MODEL_PATH tới đường dẫn tuyệt đối của bundle và ML_SERVICE_URL tới API sandbox. Không nâng cấp môi trường canonical để chạy model.

Kiểm tra /api/v1/internal/ml/health và /api/v1/internal/ml/score với internal secret của sandbox; đối chiếu request_id, model version và normalized score giữa Detection và ML database. Mở /manager/ml-stats bằng Security Manager. Artifact chạy trong sandbox không đồng nghĩa registry đã promote production model. Khi không có artifact, inference trả lỗi và Detection dùng rule-only.

Chi tiết: [ML Final Report](docs/ml/ML_FINAL_REPORT.md) · [Notebook V2](research/kaggle/sentinel_rba_isolation_forest_v2.ipynb) · [Metrics và checksum](research/kaggle/metrics_v2.json).

## 6. Kiểm thử

Frontend unit/build không cần live database:

```bash
cd frontend
npm test
npm run typecheck
npm run lint
npm run build
```

Backend CI chạy Python 3.11 và 3.12 với PostgreSQL disposable và chính sách zero failure/skip/xfail. Dùng [CI workflow](.github/workflows/ci.yml) làm chuẩn cấu hình. Không chạy bootstrap, smoke, integration hoặc browser tests vào database của người dùng.

Trên stack test độc lập đã xác minh đúng target, cài Chromium bằng `npx playwright install chromium` trong frontend và dùng [M13 browser E2E guide](docs/M13-BROWSER-E2E-REPORT.md) cùng [demo scenarios](docs/M13-DEMO-SCENARIOS.md). Bộ E2E bao gồm bốn vai trò, MFA, RBAC, protective actions, policy, analytics và reload/session revocation.

Baseline chức năng đã nghiệm thu: [4c429af](https://github.com/Albert-Tuan/sentinel-auth/commit/4c429afcf66de33164bb464b2c69f4b0c1a61b59). [Post-merge CI](https://github.com/Albert-Tuan/sentinel-auth/actions/runs/46892471347): 5/5 jobs PASS. ML sandbox với model thật được báo cáo 24/24 Chromium E2E PASS.

## 7. Repository map

```text
app/                  FastAPI contexts và internal contracts
frontend/             React UI, unit/integration/browser tests
infra/postgres/       Canonical schemas và bootstrap
scripts/              Deployment, CI, demo, fixtures và research helpers
tests/                Backend regression và PostgreSQL tests
research/kaggle/      Notebook, benchmark, metrics
docs/                 Đặc tả, thiết kế, audit, tài liệu demo
.github/workflows/    CI
```

## 8. Tài liệu

- [Full-stack deployment](docs/M13-FULLSTACK-DEPLOYMENT.md)
- [Demo fixtures](docs/M13-DEMO-FIXTURES.md) và [demo scenarios](docs/M13-DEMO-SCENARIOS.md)
- [Kịch bản bảo vệ](docs/M13-DEFENSE-SCRIPT.md)
- [Frontend architecture](docs/frontend/M12-ARCHITECTURE.md) và [API inventory](docs/frontend/M12-API-INVENTORY.md)
- [Detection Engine](docs/GUIDE-DETECTION-ENGINE.md)
- [ERD](docs/diagrams/ERD_v3.3.md) và [workflow diagrams](docs/diagrams/README.md)
- [ML research](docs/ml/ML_FINAL_REPORT.md)

Các tài liệu milestone/diagram cũ được giữ để truy vết thiết kế; nếu có khác biệt, source, canonical schema và README hiện tại là chuẩn mô tả bản release.

## 9. Giới hạn và an toàn

- Local demo, không dùng tài khoản thật hoặc expose ra Internet.
- Refresh token trong sessionStorage có rủi ro XSS; không phải HttpOnly-cookie authentication.
- Redis chưa tích hợp nghiệp vụ. Transactional outbox, poller và recovery scheduler chưa hoàn thiện.
- Model V2 experimental, không có chứng nhận hiệu quả production; chưa promote.
- Các thao tác khóa tài khoản, MFA, revoke và rate limiting phải được kiểm tra khi mở rộng triển khai; chưa chứng nhận load test hoặc cross-browser.
- Không commit .env, secrets, OTP logs, tokens, database dumps hoặc model artifact không tin cậy.

## 10. Phát triển

`main` là bản ổn định phục vụ đồ án; `dev` là nhánh tích hợp. Thay đổi mới qua PR và CI; không merge lại các nhánh milestone cũ đã tích hợp. Giữ lịch sử và tài liệu nghiên cứu để truy vết đóng góp của nhóm.

**Sentinel Auth — đồ án hệ thống xác thực và quản lý cảnh báo đăng nhập bất thường.**
