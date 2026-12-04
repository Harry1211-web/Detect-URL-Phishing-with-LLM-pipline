# Hướng dẫn chạy E1 hằng tuần: snapshot OpenPhish (phản hồi mục 3 của Reviewer 1)

## 1. Mục đích
Reviewer cho rằng kết quả "LLM không gọi trang phishing mới nào là an toàn" mới chỉ dựa trên **một** snapshot ngày 04/11/2026. Ta cần lặp lại thí nghiệm này mỗi tuần để có nhiều snapshot độc lập theo thời gian.

Mỗi lần chạy, script làm các việc sau:
1. Tải lại feed OpenPhish.
2. Lấy tối đa 200 URL phishing nằm trên tên miền chưa từng xuất hiện trong dữ liệu huấn luyện, tối đa 2 URL cho mỗi tên miền.
3. Bỏ các URL và tên miền đã dùng ở những tuần trước.
4. Lấy thêm 200 URL sạch từ các trang phổ biến.
5. Cho tất cả đi qua toàn bộ pipeline, có bỏ qua lớp A (blocklist).

Script **tự mở** các trang phishing bên trong Docker container. Người chạy **không** mở các URL này bằng trình duyệt.

## 2. Lịch chạy
- Mỗi tuần chạy **một lần**, cố định một ngày, ví dụ thứ Hai. Chạy liên tiếp ít nhất **6 tuần**.
- Mỗi ngày chỉ chạy một lần. Tên file kết quả và seed ngẫu nhiên đều lấy theo ngày UTC, nên chạy lần hai trong cùng ngày sẽ ghi đè lần một.
- Lỡ một tuần thì chạy bù vào ngày gần nhất và ghi rõ trong nhật ký. Không chạy hai lần trong một tuần để bù.

## 3. Chuẩn bị (chỉ làm một lần)
1. Máy chạy cần có Docker và mã nguồn đầy đủ của dự án, bao gồm thư mục `dataset/` nằm ngang hàng với `Source code/`.
2. File `Source code/.env` phải có khoá API của LLM. Xin thầy file này. **Không** gửi khoá qua chat nhóm và không commit lên git.
3. Build image:
   ```
   cd "Source code"
   docker compose build api
   ```
4. Kiểm tra trong `Source code/reports/paper_experiments/results/` đã có file `e1_live.json`. Script dùng file này để loại các URL đã dùng trong lần chạy đầu.

## 4. Lệnh chạy mỗi tuần
Chạy từ thư mục `Source code`:
```
docker run --rm --user root \
  --env-file .env \
  -v "$PWD/.env:/app/.env:ro" \
  -v "$PWD/data:/app/data" \
  -v "$PWD/../dataset:/app/dataset:ro" \
  -v "$PWD/experiments/evaluation:/app/evaluation:ro" \
  -v "$PWD/experiments/reports/paper_experiments/scripts:/exp/scripts:ro" \
  -v "$PWD/experiments/reports/paper_experiments/results:/exp/out" \
  -w /exp/scripts phishing-api python e1_weekly.py \
  2>&1 | tee -a experiments/reports/paper_experiments/results/e1_weekly.log
```
Mỗi lần chạy mất khoảng 10–30 phút. Chi phí LLM rất nhỏ: lần chạy ngày 04/11 tốn 0,0092 USD.

## 5. Kiểm tra ngay sau khi chạy
Mở phần cuối của `e1_weekly.log` và kiểm tra bốn điểm:
1. **Dòng đầu tiên** có dạng `2026-11-23 feed ... known-domain ... earlier-snapshot ... phish N clean M`.
   - Nếu `phish` dưới 100 thì vẫn giữ kết quả nhưng phải ghi vào nhật ký. Feed nhỏ trong tuần đó là chuyện bình thường.
   - Nếu `clean` dưới 150 thì ghi nhật ký và báo thầy.
2. **Dòng `clean ...`**: phần `Counter(...)` của `decided_by` **không được** chứa `error:`. Lần chạy đầu tiên từng lỗi toàn bộ phía URL sạch vì đúng lỗi này. Lỗi đó đã được sửa trong `e1_weekly.py`, nhưng mỗi tuần vẫn phải kiểm tra lại.
3. **Dòng `phishing ...`**: nếu có trên 10 dòng mang `error:` thì báo thầy, vì có thể đã hết hạn mức API hoặc mất mạng.
4. Trong `results/` đã có file mới `e1_weekly_<ngày>.json`.

**Lần chạy đầu tiên:** gửi log và file json cho thầy kiểm tra trước, rồi mới chạy định kỳ.

## 6. Những điều không được làm
- Không sửa `e1_weekly.py`. Nếu cần sửa thì báo thầy trước, vì mọi snapshot phải dùng cùng một quy trình.
- Không xoá hay đổi tên các file `e1_live.json` và `e1_weekly_*.json` cũ. Script đọc chúng để không lấy lại URL đã dùng.
- Không chạy lại một ngày đã có kết quả chỉ vì kết quả "trông không đẹp". Mọi snapshot đều được báo cáo.
- Không mở các URL phishing bằng tay.

## 7. Nhật ký
Sau mỗi lần chạy, thêm một dòng vào `results/nhat_ky_e1_hang_tuan.md`:
```
| Ngày (UTC) | Người chạy | phish | clean | Chi phí USD | Lỗi / ghi chú |
```

## 8. Tổng hợp
Bất cứ lúc nào cũng có thể xem bảng tổng hợp của tất cả các snapshot:
```
python experiments/reports/paper_experiments/scripts/e1_weekly_an.py
```
Lệnh này chạy được ngoài Docker, chỉ cần Python 3. Khi kết thúc đợt 6 tuần, gửi thầy toàn bộ output của lệnh này.
