# Hướng dẫn chạy PhishGuard

Hệ thống gồm 4 dịch vụ Docker: `api` (pipeline A → D, mạng nội bộ), `bff` (cổng duy nhất cho UI,
`localhost:8080`), `ui` (web, `localhost:5173`) và `updater` (cập nhật blocklist mỗi giờ).

## 1. Chuẩn bị

- **Docker Desktop** (đang chạy) và **Chrome** hoặc **Edge** (cho cửa sổ desktop).
- Tạo file `.env` ở thư mục gốc dự án:

  ```ini
  API_KEY=<chuỗi ngẫu nhiên dài>          # bí mật chung giữa BFF và API, không gửi cho trình duyệt
  FE_ORIGINS=http://localhost:5173         # địa chỉ UI được phép gọi BFF
  OPENAI_API_KEY=sk-...                    # cho Layer D (LLM); thiếu thì URL chưa quyết định -> SUSPICIOUS
  LLM_BUDGET_USD=5                         # (tuỳ chọn) giới hạn chi phí LLM
  # USE_LLM=0                              # (tuỳ chọn) tắt Layer D, chỉ chạy A + B + C
  ```

## 2. Chạy toàn bộ hệ thống (khuyên dùng)

```bat
start.cmd          :: Windows
```
```bash
sh start.sh        # macOS
```

Script build và bật các dịch vụ (lần đầu mất vài phút), chờ API sẵn sàng rồi mở cửa sổ desktop.

| Giao diện | Địa chỉ |
|---|---|
| Web app | http://localhost:5173 |
| Cửa sổ desktop gọn | http://localhost:5173/desktop.html |
| Kiểm tra sức khoẻ BFF | http://localhost:8080/api/health |

Chạy thủ công: `docker compose up -d --build` · xem trạng thái: `docker compose ps` ·
log: `docker compose logs api` · **dừng:** `docker compose down`.

Kiểm tra nhanh: `https://www.vietcombank.com.vn/` → xanh (an toàn);
`http://vietcombamk-xacthuc.com/login` → đỏ (phishing).

## 3. Chạy không dùng Docker (phát triển)

Cần Python 3.12 và Node.js ≥ 22.12.

```bash
pip install -r requirements.txt

# Terminal 1 – API
API_KEY=k123 uvicorn api:app --app-dir src --port 8000

# Terminal 2 – BFF
API_URL=http://127.0.0.1:8000 API_KEY=k123 FE_ORIGINS=http://localhost:5173 \
  uvicorn app:app --app-dir bff --port 8080

# Terminal 3 – UI (hot reload, cổng 5173)
cd UI/web && npm ci && npm run dev
```

Trên PowerShell, đặt biến bằng `$env:API_KEY="k123"` trước mỗi lệnh thay cho cú pháp `API_KEY=k123 ...`.
UI gọi BFF tại `http://localhost:8080` (đổi bằng biến `VITE_BFF_URL`).

## 4. Dùng dòng lệnh

```bash
python src/pipeline.py "https://example.com/login"             # đủ 4 lớp A -> D
python src/pipeline.py "https://example.com/login" --no-llm    # chỉ A + B + C, không tốn phí
python src/pipeline.py "https://example.com/login" --explain --lang vi
python src/blocklist/updater.py                                # cập nhật blocklist thủ công
```

## 5. Kiểm thử

```bash
python -m pytest -q experiments/tests      # backend: 141 case (1 skip), không gọi API trả phí
cd UI/web && npx vitest run                # UI: 35 test
```

## 6. Lỗi thường gặp

| Hiện tượng | Cách xử lý |
|---|---|
| `API_KEY must be set` / `FE_ORIGINS must be set` | Thêm khoá còn thiếu vào `.env` |
| UI báo "Disconnected" | Mở UI qua `localhost` (không dùng 127.0.0.1), kiểm tra `FE_ORIGINS`, chạy `docker compose ps` |
| Nhiều kết quả "suspicious" | Kiểm tra `OPENAI_API_KEY`, `USE_LLM`, `LLM_BUDGET_USD` |
| Cổng 5173 / 8080 bị chiếm | Tắt chương trình đang dùng cổng đó |
| Linux: lỗi ghi vào `data/` | `chown -R 1000 data` (container chạy với uid 1000) |

Chi tiết hơn: `README.md` (tổng quan, kiến trúc) và `UI_RUNGUIDE.md` (hướng dẫn đầy đủ cho người dùng).
