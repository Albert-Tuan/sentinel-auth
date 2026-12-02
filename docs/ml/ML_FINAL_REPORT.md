# Báo cáo ML cuối — Sentinel Auth

## Mục tiêu và dữ liệu

Đánh giá Isolation Forest V2 và XGBoost trên sáu tín hiệu tương thích với runtime Sentinel Auth. Thực nghiệm dùng 10 triệu dòng đầu của RBA v1.0.0 (Wiefling và cộng sự, CC BY 4.0). Sau khi sắp theo thời gian, chia train/validation/test 64/16/20 với 6,4 triệu / 1,6 triệu / 2 triệu dòng và 46 / 9 / 14 ATO. Giữ các sự kiện cùng timestamp trong một tập. Feature chỉ dùng lịch sử trước sự kiện hiện tại. User agent là tín hiệu thay thế cho device fingerprint. [Dataset](https://zenodo.org/records/6782156) · [Notebook V2](../../research/kaggle/sentinel_rba_isolation_forest_v2.ipynb) · [Metrics, tham số và provenance](../../research/kaggle/metrics_v2.json)

Thứ tự feature đã chốt.

1. `hour_of_day` — giờ UTC.
2. `fail_count_24h` — số lần thất bại trong 24 giờ trước.
3. `ip_change_rate_7d` — một trừ tỷ lệ IP hiện tại trong lịch sử 7 ngày. Trả 0 khi chưa có lịch sử.
4. `new_device` — UA mới trong cửa sổ 30 ngày.
5. `average_login_interval_seconds` — trung bình khoảng cách từ tối đa 10 lượt đăng nhập trước, tính bằng giây.
6. `deviation_score` — độ lệch tương đối theo trung bình chưa làm tròn, giới hạn trong [0, 1].

## Phương pháp và kết quả

IF V2 dùng mẫu tối đa 250.000 dòng train, seed 42, 100 cây và hai giá trị `max_samples` 512/2048. XGBoost dùng toàn bộ ATO train, tối đa 200.000 negative, trọng số lớp từ tỷ lệ negative/positive của mẫu fit, 100 cây với depth 2/3. Chọn cấu hình theo AP validation, sau đó chọn threshold tối đa F1 trên validation và lấy threshold cao hơn khi hòa. Đánh giá test với tỷ lệ lớp tự nhiên. Số dòng, cửa sổ và nhãn khớp V1 ở mức tổng hợp. Chưa có hash từng dòng để xác minh hai tập test giống hệt nhau.

| Model | AP | ROC-AUC | Recall | TP / FP / FN / TN |
|---|---:|---:|---:|---|
| Isolation Forest V1 | 1,28945e-5 | 0,448272 | 28,57% | 4 / 759.212 / 10 / 1.240.774 |
| Isolation Forest V2 | 1,20419e-5 | 0,453462 | 14,29% | 2 / 89.615 / 12 / 1.910.371 |
| XGBoost | 2,02841e-5 | 0,754540 | 0% | 0 / 3.092 / 14 / 1.996.894 |

IF V2 giảm **88,2% false positive** theo hai kết quả đã đo, đồng thời bắt 2/14 ATO so với 4/14 của V1. AP của V2 thấp hơn V1 và chỉ nhỉnh hơn mức no-skill 7e-6. XGBoost dẫn về AP và ROC-AUC, nhưng threshold đã khóa cho 0 TP. V2 được dùng trong demo vì tương thích với bundle inference hiện có: estimator, scaler fit trên train, feature order, version và ngưỡng đã khóa. Mỗi ATO làm thay đổi recall khoảng 7,14 điểm phần trăm, nên các số liệu này chỉ phục vụ nghiên cứu. Artifact V1 chưa được khôi phục.

## Tái lập hoặc nhận artifact

- Tái lập từ notebook V2 bằng môi trường Python riêng. Dùng các phiên bản ghi trong `dependencies` của metrics. Attach RBA CSV trên Kaggle hoặc đặt `RBA_CSV_PATH` đến CSV đã tải, đặt `ML_FINAL_OUT` đến thư mục kết quả nếu cần và chạy các cell theo thứ tự. Run gốc dùng prefix ZIP của nhà phát hành. Checksum prefix nằm trong metrics.
- Để trình diễn mà không cần train, nhận `v2-isolation-forest-rba-experimental.joblib` từ Khang qua kênh bàn giao của nhóm. So SHA-256 với trường `artifacts` trong metrics trước khi load và chỉ dùng bundle từ nguồn tin cậy. Artifact IF V2 và XGBoost được lưu bên ngoài GitHub. File XGBoost chỉ phục vụ đối chứng.

## Sandbox và inference

Dùng checkout riêng, Docker Compose, Python virtualenv và Node 22 theo hướng dẫn [M13](../M13-FULLSTACK-DEPLOYMENT.md). Trong checkout sandbox, tạo `.env.demo` từ mẫu, tạo mật khẩu PostgreSQL và internal secret riêng rồi cập nhật các DSN. Chọn tên Compose project `sentinel-auth-ml-research`, các DB có hậu tố `_demo` và cổng riêng. Ví dụ API 58001, frontend 55174, PostgreSQL 55434, Redis 56380 và SMTP 51026. Đồng bộ `CORE_APP_URL`, `DETECTION_URL`, `ML_SERVICE_URL` với API sandbox, DSN với PostgreSQL sandbox và Vite origin với frontend sandbox. Dùng các phiên bản scikit-learn/NumPy/SciPy/joblib trong metrics để nạp artifact. Ví dụ cấu hình đường dẫn từ thư mục gốc của sandbox.

```bash
ML_MODEL_PATH=./artifacts/v2-isolation-forest-rba-experimental.joblib
```

Đặt dòng trên vào `.env.demo` **của sandbox**, rồi chạy `COMPOSE_PROJECT_NAME=sentinel-auth-ml-research DEMO_CACHE_ROOT="$PWD/.ci/ml-research-cache" bash scripts/demo_stack.sh start`. Dừng bằng cùng lệnh với `stop`. Giữ `ML_MODEL_PATH` của canonical trống để demo fallback theo rule.

Sau khi sandbox sẵn sàng, chạy từ thư mục gốc sandbox. Đoạn kiểm tra đọc internal secret cục bộ và gửi sáu giá trị minh họa tới localhost.

```bash
(
  set +x
  set -a
  . ./.env.demo
  set +a
  python - <<'PY'
import json
import os
import urllib.request
from uuid import uuid4

base = os.environ["DETECTION_URL"].rstrip("/")
headers = {"X-Internal-Secret": os.environ["INTERNAL_SECRET"], "Content-Type": "application/json"}
features = dict(hour_of_day=3, fail_count_24h=6, ip_change_rate_7d=0.9, new_device=True,
                average_login_interval_seconds=28800, deviation_score=0.75)
req_id = str(uuid4())
for path, payload in (("health", None), ("score", {"request_id": req_id, "features": features})):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(f"{base}/api/v1/internal/ml/{path}", data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=10) as response:
        print(response.status, json.load(response))
PY
)
```

- Đối chiếu `request_id` của score với `inference_logs` trong ML DB. Với một login fixture sinh assessment, đối chiếu `login_attempts.request_id` trong Detection DB với cùng `request_id` ở `inference_logs`.
- Đăng nhập fixture Security Manager trong sandbox và mở `/manager/ml-stats`. Có thể kiểm tra thêm `GET /api/v1/manager/ml-stats` và `GET /api/v1/manager/dashboard` qua phiên đã xác thực. Dashboard hiển thị artifact runtime, còn registry phản ánh trạng thái promotion.
- Evidence thực nghiệm ghi HTTP score 200, điểm **0,752127** và sáu reason codes. Một lần login Core khác có rule **0,5000**, ML **0,6678**, fusion **0,6007** và correlation cùng request ID. Manager ML Stats trả 200, Dashboard báo V2 ready, registry có **0** model production active.

Trạng thái artifact **experimental**, chỉ nạp trong sandbox nghiên cứu.
