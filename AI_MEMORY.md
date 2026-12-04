# AI MEMORY — QUẢN LÝ DỰ ÁN SIÊU WEB APP (EVNCPC • ĐL TUY AN)

> **⛔ NGUYÊN TẮC TIÊN QUYẾT SỐ 1 (ZERO-FABRICATION RULE — BẮT BUỘC TUYỆT ĐỐI):**
> 1. **Mọi chức năng, mọi kết quả tính toán phân tích đều PHẢI dựa trên dữ liệu thật từ Doxa2 và TTHT.**
> 2. **NGHIÊM CẤM việc tự suy diễn, tự ước lượng hay làm đẹp số.**
> 3. **Khi không lấy được dữ liệu hoặc thiếu hụt dữ liệu (TTHT hoặc Doxa2): PHẢI thông báo rõ ràng ngay cho người dùng và yêu cầu/tự động kéo lại dữ liệu thật — xử lý khi nào lấy được dữ liệu thật mới thôi, tuyệt đối không xuất số liệu suy diễn.**

> **Tài liệu "Bộ não Dự án" (Cập nhật lần cuối: 04/12/2026 — Phiên bản v3.13)**
> Dùng cho Quản lý Dự án, kỹ sư vận hành và bất kỳ AI nào tiếp quản ở các phiên sau.
> Toàn bộ thông số, tên hàm, đường dẫn file đã được xác nhận trực tiếp trên mã nguồn và CSDL SQLite (`WAL`). *(Lưu ý: nếu cần khôi phục các mục 3–7 trước đó, có thể mở Version History của file này trên OneDrive).*

---

## BẢN ĐỒ HỆ THỐNG (KIẾN TRÚC TỔNG THỂ)

Thư mục gốc `Project siêu web app` gồm **3 dự án tiền thân (giữ nguyên làm tham chiếu)** và **1 sản phẩm hợp nhất (`sieu-web-app/`)**:

1. **`Getdatadoxa2 - GOC/`** *(Tiền thân 1 - Flutter)*: App cũ dùng để dán Bearer Token thủ công, gọi API EVN (`doxa2-api.cpc.vn:8081`) và xuất ra nhiều file Excel thô.
2. **`phantichdulieudoxa2 - Ok/`** *(Tiền thân 2 - Python Flask)*: App cũ nhận upload các file Excel từ bước 1, chạy 5 Function tính toán và đẩy lên Google Sheet `TỔNG HỢP` (`1zZXbDtC6CsBbD-x2O5-FBFp8vW_QHyBUnr-Ov2FnhJ4`).
3. **`XU LY DATA MA DIEM DO/`** *(Tiền thân 3 - Python Desktop)*: App cũ dùng để đối chiếu chéo 5 file Excel nhằm tìm mã thiếu, mã ảo, sai HSN để cập nhật cho sheet `DU LIEU TBA`.
4. **`sieu-web-app/`** *(SẢN PHẨM HỢP NHẤT — FastAPI + Bronze Parquet + SQLite WAL + SmartGrid BI EVN Theme + Cloud Vercel 24/7)*.

---

## 8. Cập nhật Phiên làm việc Ngày 02/12/2026 (v3.9)
- Áp dụng **Zero-Fabrication Rule** cho `lv_doxa_loader.py` & `data_gate` trong `lv_transfer.py` / `lv_transfer.js`.
- Đồng bộ `315 / 316` trạm công cộng có cột TTHT (`≥ 5` cột) với Doxa2 thật (`309` trạm `data_gate_ready = True`).
- Nâng cấp Domino `B → C → A → B`, Split BFS 2 chiều (`new_substation_hint`), Greedy Marginal Cost-Benefit (`conductor_upgrade_hint`), ma trận quyết định & cảnh báo 1 ngày.

## 9. Cập nhật Phiên làm việc Đêm 02–03/12/2026 (v3.10–v3.11)
- Backfill Doxa2 thực tế cho **`331 / 332`** trạm công cộng (`PC08EE0515311001` - Xóm Lớn An Lĩnh bị HTTP 403 `PC08EC`), backfill **`5.352`** dòng `p_giao` cho **`182`** trạm `RF_DAUNGUON`.
- Nâng cấp toàn diện bài toán sự cố hỏng hẳn MBA (`mode == "emergency_100"`): cô lập MBA A về `0 kVA / 0 kW`, cầu nối `≤ 65 m`, ngưỡng lân cận `95%` Sđm, Bước 3 lấy máy kho `warehouse_spare_mba` hoặc mượn TBA non tải `≤ 35%` (`donor_mba_candidates`).

---

## 10. Cập nhật Phiên làm việc Ngày 03–04/12/2026 (v3.12 — Cloud Vercel 24/7, Sức Khỏe Dữ Liệu Kho & Điều tra 27 TBA bị sót TTHT)

1. **Triển khai Cloud 24/7 (Vercel + GitHub Release + Firebase RTDB):**
   - Đã đưa hệ thống lên **`https://tuyan-powergrid-os.vercel.app/`** (GitHub `dienluctuyan2025-pixel/tuyan-powergrid-os`), dùng `data/sieu_web_app.db.gz` trên GitHub Release `v1.0-db` + Firebase Realtime Database (`kpi-qlkt`, `firebase_sync.py`).
   - Đã cài Windows Task Scheduler **`PowerGridOS_AutoSync`** và bổ sung **`cai_dat_may_moi.bat`** (để cài nhanh trên máy có VPN khác).
   - Đã nâng cấp **`#view-exec`** thành Executive Command Center (ma trận `11` xuất tuyến + bảng ưu tiên `7` cột), sửa Drawer 360° (`drawers.js?v=20261203_02`), chuẩn hóa thương hiệu **`PC Đắk Lắk • ĐL Tuy An` / `PowerGrid Operating System`**, cho phép gia hạn **Cookie TTHT trực tiếp trên Cloud** (`c755c1e`), và nâng cấp thẻ **Sức Khỏe Dữ Liệu Kho** trên Sidebar (`353b7d9`: hiện ngày TTHT, số trạm có GPS, cột 0.4kV, KH Doxa2 và độ phủ trên `379` trạm active).

2. **Thu hồi 27 trạm bị sót TTHT (đã hoàn tất 100% ở v3.13):**
   - Phát hiện `sync_ttht_grid()` cũ chỉ quét cột trung thế nên bỏ sót trạm mới; bổ sung quét `/api/HATHE_getDMTram_byMadviqly/PC08EE` để thu hồi đủ `27 / 41` trạm (bao gồm `EC530451 - Trạm E4102/474/TAN Hải Dương`).

---

## 11. Cập nhật Phiên làm việc Chiều 04/12/2026 (v3.13 — Read-Only Cloud & Chuẩn hóa Khoa học 100% Thuật toán 0.4kV)

1. **Hoàn tất 100% dữ liệu Cloud + Read-Only Guest + Bản đồ mạch kép/mạch 3:**
   - Thu hồi đủ **`454`** TBA có GIS / **`454`** TBA có cột 0.4kV / **`452`** TBA có dữ liệu `lv_customer_loads` Doxa2 thực tế, nén đẩy lên GitHub Release `v1.0-db` và chạy live tại **`https://tuyan-powergrid-os.vercel.app/`**.
   - Tách rạch ròi 2 dòng đỉnh trong `warehouse_engine.py` & `app.js`: **Quá tải** dùng đỉnh từng pha 30 ngày (`ia_max`, `ib_max`, `ic_max`), **Lệch pha** dùng dòng đồng thời (`ia_sim`, `ib_sim`, `ic_sim` tại thời điểm `Io đỉnh`).
   - Triển khai **Chế độ Xem (Read-Only Guest Guard) + PIN Quản trị (`811912`) + Mô phỏng sửa dây trong RAM (`span_wires`)**: `21/21` API ghi trả `403`, bản đồ Tab 9 vẽ song song nhiều đường lộ (`shared_feeders`) cho cột chung 2–3 lộ (`Hội Tín 3`, `Phú Hội 1`, `Phú Lương 6`).

2. **⛔ QUY TẮC KỸ THUẬT BẮT BUỘC ĐÃ CHỐT VỚI NGƯỜI DÙNG (TUYỆT ĐỐI KHÔNG QUÊN HAY LÀM NGƯỢC Ở CÁC PHIÊN SAU):**
   1. **`ma_lo` trên CMIS/TTHT KHÔNG TIN CẬY ĐƯỢC** (chỉ nhập cho có — ví dụ `Hội Tín 3` 142/143 KH đều ghi `EC5302881`, `Phú Lương 6` toàn bộ KH cột `ABC1–ABC2` ghi `EC5303621`): tuyệt đối không dùng `ma_lo` để chia lộ trên cột đi chung.
   2. **Phương án đã chốt cho cột đi chung 2–3 lộ (`AB`, `CA`, `CB`, `ABC`...): CẮT TRỌN CỤM 100%**
      - Khi tính lưới nền trước cắt: chia tải cột chung đều theo đúng số lộ đi qua cột (`len(shared_poles_map[sc])`, dùng `len >= 2`).
      - Khi **cắt tại cột đi chung**: **cắt hết tất cả các lộ đi qua cột đó**, chuyển **100% phụ tải trên thân cột chung** (không chia `50/50`) + **100% toàn bộ nhánh hạ lưu của mọi lộ đi qua cột đó** sang Trạm Nhận B (sai số = `0 kVA`, an toàn thao tác lưới), hiển thị rõ `A+C` / `B+C` / `A+B+C` kèm lưu ý kiểm tra đấu lèo liên thông phía sau nếu có nhánh rẽ riêng.
      - Nếu Trạm Nhận không gánh nổi cả cụm thì lùi ra cắt tại **nhánh đơn lộ phía sau**.
   3. **Ý nghĩa thật của ký hiệu cột có dấu `/` (ví dụ `A2/1`, `B3/2` — `4.567 / 12.733` cột toàn lưới):**
      - Dấu `/` chỉ là **quy ước đánh số nhánh rẽ theo topo**, KHÔNG phải dây 1 pha 2 dây. Bảng dây BM2 2027 trong DB xác nhận 100% cáp bọc là cáp 4 ruột (`ABC4x95`, `ABC4x70`, `ABC4x120`, `ABC4x50`). Tuyệt đối không suy diễn `"/" in so_cot` thành lưới 1 pha `230V`.
   4. **Phân định MBA 1 pha vs MBA 3 pha từ dữ liệu đo 3 pha thực tế (`_detect_is_1p_from_currents`, `_is_station_1p`, `_load_station_1p_map`):**
      - Xác định bằng dòng đo thực tế `tba_daily_stats`: chỉ đúng `1` pha mang dòng `≥ 2 A` (với `sdm ≤ 50 kVA`) → `is_single_phase_station = True` (tính chuẩn **1P 2 dây `230V`**, hệ số tổn thất `2.0`, khóa `k_kcb = 1.0`, `k_phase_worst = 1.0`).
      - MBA 3 pha → toàn bộ nhánh rẽ (kể cả có `/`) và cầu nối tính chuẩn **3P 4 dây `400V`**, và **cấm chuyển nhánh 3 pha sang Trạm Nhận 1 pha** (chiều 1P → 3P hợp lệ).

3. **Tổng kết chuẩn hóa `sieu-web-app/app/services/lv_transfer.py` & Kiểm chứng (`commit db0ae30a063efc98681d19bffe1dfe005528ce41`):**
   - Đã sửa triệt để 11+2 lỗi trong `lv_transfer.py`: nhận diện cột 3 lộ `ABC` trong `shared_poles_map`, khử trùng `children`, khóa `(fd, cur)` và `f"{fd}::{cur}"` cho `span_i_seg` / `span_r_coeff` (VT-12), `pole_subtree_by_fd`, khử cạnh trùng `_attach_rerooted_subtree`, đồng bộ `k_kcb` / `v_root_pu` / dây cầu nối `spec` ngay từ vòng lọc `cut_options`, `_load_neighbor_phase_info` ưu tiên dòng đồng thời `ia_at_iomax...`, đồng nhất ngưỡng `100%` Sđm cho `emergency_100`, tra đúng `ttht_ma_tram` thật của Trạm B trong `evaluate_lv_scenario_detail`.
   - **Kiểm toán toàn lưới (`sieu_web_app.db`):** Quét **`358 / 358`** trạm công cộng có lưới 0.4kV (`34` trạm 1P + `117` trạm có cột đi chung) → **`anomalies = 0`**, sai số cân bằng công suất `bal_err = 0.0000`, khớp tính tay tới 6 chữ số thập phân trên `Hội Tín 3`, `Phú Hội 1`, `Phú Lương 6`, `Khu TĐC An Hoà`, `Xóm Dòng Sắc`.
   - **Đã deploy & verify Production live (`200 OK`):** `POST https://tuyan-powergrid-os.vercel.app/api/capacity/lv-transfer-plan` trả đúng số liệu cho `Phú Lương 6` (`shared_feeders = ['A','B','C']`), `Hội Tín 3` (`shared_feeders = ['A','C']`, `shared_cuts = 12`), `Xóm Dòng Sắc` (`k_kcb = 1.0`, `max_vd = worst_vd = 6.73%`).

4. **Ghi chú quy trình Deploy trên máy làm việc chính:**
   - Máy không cài `git.exe` và không có `.git` cục bộ; cập nhật code trực tiếp lên GitHub `dienluctuyan2025-pixel/tuyan-powergrid-os` (nhánh `main`) thông qua GitHub CLI (`"C:\Program Files\GitHub CLI\gh.exe" api -X PUT repos/dienluctuyan2025-pixel/tuyan-powergrid-os/contents/...`) để Vercel tự build deploy. Cập nhật DB chạy `dong_bo_len_vercel.bat` (đẩy `data/sieu_web_app.db.gz` lên Release `v1.0-db`).

---

## HƯỚNG DẪN KHỞI ĐỘNG NHANH (PHIÊN TIẾP THEO)

1. Hệ thống đang chạy live ổn định 24/7 tại **`https://tuyan-powergrid-os.vercel.app/`** (commit `db0ae30`, dữ liệu `454` TBA / `452` Doxa2 trên Release `v1.0-db`, DB chỉnh sửa đồng bộ qua Firebase).
2. Nếu cần cập nhật số liệu Doxa2 mới khi ngồi máy có **VPN nội bộ EVNCPC**, chạy `sieu-web-app/dong_bo_len_vercel.bat`.
3. Ở mọi phiên làm việc sau, AI phải đọc `AI_MEMORY.md` **Mục 11** đầu tiên để nắm chắc toàn bộ các quy tắc đã chốt (`ma_lo` không dùng chia lộ, cột chung cắt trọn cụm 100%, dấu `/` không phải 1 pha, phân định MBA 1P/3P từ dòng đo thực tế).
