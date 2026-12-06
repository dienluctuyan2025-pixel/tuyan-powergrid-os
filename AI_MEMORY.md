# AI MEMORY — QUẢN LÝ DỰ ÁN SIÊU WEB APP (EVNCPC • ĐL TUY AN)

> **⛔ NGUYÊN TẮC TIÊN QUYẾT SỐ 1 (ZERO-FABRICATION RULE — BẮT BUỘC TUYỆT ĐỐI):**
> 1. **Mọi chức năng, mọi kết quả tính toán phân tích đều PHẢI dựa trên dữ liệu thật từ Doxa2 và TTHT.**
> 2. **NGHIÊM CẤM việc tự suy diễn, tự ước lượng hay làm đẹp số.**
> 3. **Khi không lấy được dữ liệu hoặc thiếu hụt dữ liệu (TTHT hoặc Doxa2): PHẢI thông báo rõ ràng ngay cho người dùng và yêu cầu/tự động kéo lại dữ liệu thật — xử lý khi nào lấy được dữ liệu thật mới thôi, tuyệt đối không xuất số liệu suy diễn.**

> **Tài liệu "Bộ não Dự án" (Cập nhật lần cuối: 06/12/2026 — Phiên bản v3.20)**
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

## 12. Cập nhật Phiên làm việc Đêm 04–05/12/2026 (v3.14 — Quy hoạch & ĐTXD 0.4kV + Tự động hóa ĐTXD 2028 `v18.xlsx`)

1. **Engine Quy hoạch & Thẩm định Kinh tế - Tài chính 0.4kV (`sieu-web-app/app/services/lv_investment_planner.py`):**
   - Sàng lọc toàn lưới **`385`** trạm active (**`358`** trạm có lưới 0.4kV): phát hiện **`181`** trạm cần xem xét đầu tư (`14` quá tải, `101` vi phạm bán kính `>600m`, `125` vi phạm sụt áp `>5%`, `12` tổn thất cao).
   - Mô phỏng BFS 3 phương án cho từng TBA: `RECONDUCTOR` (nâng tiết diện / mạch 2), `NEW_TBA` (cấy mới TBA tại trọng tâm phụ tải + tách lưới BFS), `UPGRADE_MBA` (nâng công suất MBA).
   - Thẩm định tài chính 15 năm (`calc_financial_metrics`: `discount_rate=0.0526`, `om_rate=0.02`, `buy=1684`, `sell=2206`, `esc_buy=0.0245`, `esc_sell=0.0495` theo `Mẫu 2 TAP 3.pdf`): xuất `NPV`, `B/C`, `IRR`, `Thv`.
2. **Tự động hóa Biểu mẫu ĐTXD 2028 (`sieu-web-app/app/services/dtxd_2028_exporter.py` -> `Bieu-Mau-Dang-Ky-DTXD-2028_DLTuyAn_Chuan_v18.xlsx`):**
   - Khớp kép `(T.xxx, xt)` điền **`85 / 105`** hạng mục trên `PL1-Luoidien-DK2028` từ Doxa2/TTHT thật + BFS, giữ nguyên 100% công thức & layout A3 của `v17.xlsx`, bổ sung 2 sheet kiểm toán `PhanTich_KTTC_NPV_IRR` (`60` hạng mục) và `DoiChieu_NguonSoLieu` (`85` hạng mục).
3. **Giao diện Tab 11 VIP PRO & API Live (`d621a07`):**
   - Hoàn thiện Tab 11 **`Quy hoạch & ĐTXD 0.4kV`** (`static/js/lv_investment.js`, `static/index.html`, `static/js/app.js`): lọc theo xuất tuyến 22kV, chẩn đoán từng lộ có tách đoạn đi chung/đi riêng, tự động kiểm tra khả năng san tải Tab 9 lân cận, dự báo tải 2029, phương án `HYBRID`, ma trận 4 tiêu chí, thiết kế chi tiết đoạn tuyến + vật tư `BOM` cho cả 3 phương án (`_resolve_reconductor_step` chuẩn vật lý), bản đồ 2 chế độ (`Phương án ĐT` ↔ `Heatmap ΔU%`) click-từng-cột, cây Topo phân cấp, 2 biểu đồ `Chart.js` + bảng dòng tiền 15 năm, xuất Word Thẩm định `.docx` (`/api/investment/export-docx`) & Excel.
   - Kiểm toán toàn lưới **`181 / 181`** trạm cần ĐTXD (`0` lỗi, `0` trường hợp nâng dây làm tăng sụt áp), xuất `Bieu-Mau-Dang-Ky-DTXD-2028_DLTuyAn_Chuan_v19.xlsx` (`0` lỗi công thức/NaN).
   - **Bổ sung Định hướng Đầu tư Toàn Đơn vị & Chỉ đạo 1 Hướng duy nhất (`de7c6b5`):** Bảng tổng hợp `181` TBA (~`88,25 tỷ đồng`: `110` Nâng dây, `67` Cấy TBA mới, `3` Nâng CS MBA/San tải, `1` Giảm TTĐN; phân kỳ `9` khẩn cấp 2027 / `58` kế hoạch 2028 / `114` theo dõi 2029), tự động loại bỏ `UPGRADE_MBA` ở trạm non tải `<75%` và ghim hộp `🎯 CHỐT HƯỚNG ĐTXD` duy nhất cho từng trạm.
   - Xử lý triệt để lỗi `TypeError` của `fastapi` `_native_telemetry` trên Vercel Python 3.12 bằng cách ghim `fastapi==0.139.0` trong `requirements.txt` (`759147d`); toàn bộ route live trên `https://tuyan-powergrid-os.vercel.app/` đã trả `HTTP 200 OK`.

---

## 13. Cập nhật Phiên làm việc Ngày 05/12/2026 (v3.17 — Kiểm toán PSSAdept 2027, Tab 12 Quy hoạch 22kV & Xuất v20.xlsx)

1. **Kiểm toán toàn diện `Project PSSAdept-TTĐN 2027` (`2,606` files):**
   - Lập báo cáo chi tiết [BAO_CAO_TOAN_BO_FILE_PSSADEPT_2027.md](file:///C:/Users/mrthu/.gemini/antigravity/brain/29469b72-daf4-4d53-b353-ad392f9f034e/BAO_CAO_TOAN_BO_FILE_PSSADEPT_2027.md) (`2,846` lines): 10 xuất tuyến 22kV chuẩn (`472TAN..486TAN`), `348.01 km`, `457/458 TBA`, tổn thất PA-K2 `1.8809%`, Rule #0.1 `219,436 kWh`.
2. **Engine Quy hoạch & Giải tích Lưới Trung thế 22kV (`sieu-web-app/app/services/mv_investment_planner.py`):**
   - Giải tích Trào lưu công suất BFS 10 xuất tuyến `.dat` (`BC_1 = 0.157 uS/km`, `Z_base = 484000 / S_kVA`), chuyển tọa độ VN-2000 Phú Yên sang WGS84 (`vn2000_phuyen_to_wgs84`).
   - Kết quả thực tế: Lưới 22kV khỏe về nhiệt & áp (`Imax = 90.5 A` / `25.4%` trên `476TAN`, `28.0%` trên `484TAN`, `Vd22 = 0.32%–1.98%`); tổn thất tập trung `75.8%` trên 3 XT (`484TAN` `31.09 kW`, `479AMY` `31.02 kW`, `476TAN` `30.11 kW`). Do `NPV < 0` (`B/C = 0.04–0.26`) khi cải tạo thuần TTĐN 22kV, định hướng 22kV là **san tải liên thông 0 đồng** kết hợp xử lý an toàn có trọng điểm, dồn vốn ĐTXD sang lưới 0.4kV.
   - Đóng gói `sieu-web-app/app/data_static/mv_22kv_snapshot.json` (`1,660,066` bytes) để chạy độc lập 100% trên Vercel Serverless.
3. **Đối chiếu Thiếu sót ĐTXD 2028 & Xuất Excel `v20.xlsx` (`dtxd_2028_exporter.py`):**
   - Phát hiện trong `181` TBA cần ĐTXD 0.4kV mới có `53` TBA trong `v19.xlsx`; còn thiếu **`8` TBA khẩn cấp 2027** (`Prio >= 45`: `T.948`, `T.837`, `T.281`, `T.521`, `T.931`, `T.950`, `T.416`, `T.942`) và **`26` TBA kế hoạch 2028**.
   - Xuất `Bieu-Mau-Dang-Ky-DTXD-2028_DLTuyAn_Chuan_v20.xlsx` bổ sung sheet `DeXuat_BoSung_DTXD_2028` (`matched_hm: 85`, `financial_items_count: 49`, `audit_items_count: 85`).
4. **Tab 12 — Quy hoạch & Giải tích Lưới Trung thế 22kV (`078ebed`):**
   - Triển khai `mv_investment.js`, `index.html`, `app.js`, và các API `/api/mv/screen`, `/api/mv/feeder/{xt}`, `/api/mv/export-excel` (được phép trong `_READONLY_POST_ALLOW`).
   - Xác minh live trên `https://tuyan-powergrid-os.vercel.app/` trả `200 OK` toàn bộ (`feeders=10`, `urgent=8`, `479AMY segs=766`, xuất Excel `9,074` bytes).

---

## 14. Cập nhật Phiên làm việc Ngày 05/12/2026 (v3.18 — Nâng cấp Toàn diện Tab 11 0.4kV, Workstation 4 Sub-tab & Companion Đa Máy Ngang Hàng)

1. **Tạm ẩn Tab 12 (22kV) để tập trung hoàn thiện lưới 0.4kV (`9e681e0`):**
   - Đã thêm class `hidden` cho nút `data-tab="mv-investment"` trong `sieu-web-app/static/index.html#L260-L262`. Toàn bộ backend (`mv_investment_planner.py`, `mv_22kv_snapshot.json`, API `/api/mv/screen`, `/api/mv/feeder/{xt}`, `/api/mv/export-excel`) giữ nguyên để bật lại sau khi hoàn tất 0.4kV.

2. **Nâng cấp Thuật toán Quy hoạch 0.4kV & Đồng bộ 1-1 Bảng 1 ↔ Bảng 2 (`sieu-web-app/app/services/lv_investment_planner.py`, `a3945a7`):**
   - **Phân loại 3 Kịch bản Kéo dây (`RECONDUCTOR`, chống manh mún):**
     - `Kịch bản A`: Nghẽn cổ chai đầu nguồn → kéo đồng bộ từ Tủ tổng TBA tới nút chia tải chính.
     - `Kịch bản B (Express Feeder / Mạch 2)`: Kéo mạch 2 từ Tủ tổng TBA đi song song tới nút chia tải giữa tuyến.
     - `Kịch bản C`: Đầu nguồn đã khỏe (`depth <= 2` trong `ctx["orders"]` có `loading < 28%`, `vdrop < 1.2%`, dây `>= ABC95`) → không kéo lại từ TBA, chỉ nâng đồng bộ trọn nhánh rẽ bị nghẽn.
   - **Nâng cấp Cấy mới TBA (`NEW_TBA`) & Bài toán San tải Về sau:**
     - **Cân bằng tải động:** `target_cut_kva = max(0.30 * Smax, min(0.60 * Smax, Smax - 0.55 * Sđm))`; `_rank_key` ưu tiên giảm `max_vd_aft` (sụt áp tối đa) trước, rồi đến bán kính và cân bằng tải 2 trạm.
     - **Đo nhánh rẽ 22kV theo tuyến thật (`_load_mv_line_nodes`):** Đọc tọa độ nút đường dây 22kV WGS84 từ `app/data_static/mv_22kv_snapshot.json` kết hợp `ttht_all_substations` để tính `mv_spur_km` & `mv_snap_note`.
     - **Điểm mở liên thông dự phòng (`tie_point_plan`):** Chỉ rõ cặp cột ranh giới `tie_pole_old_side ↔ tie_pole_new_side`, `vdrop_diff_pct`, `old_spare_after_kva`, `new_spare_after_kva`, `load_balance_gap_pct` để sau này san tải N-1 bằng cách dịch điểm mở trên Tab 9.
     - **Quét Cụm liên trạm (`cluster_relief_neighbors`):** Tự động tìm các TBA lân cận trong bán kính `<= 480 m` quanh vị trí cấy `hub_pole`.
   - **Sửa triệt để mâu thuẫn 2 bảng (`_is_effective` + `_opt_score`):**
     - Cấm chọn `RECONDUCTOR` làm phương án tối ưu nếu bán kính sau nâng vẫn `> 690 m` hoặc `vdrop_bef > 5.0%` mà sụt áp chỉ giảm `< 0.35%`.
     - `screen_all_stations_for_investment(80.0, 600.0, 5.0)` lấy trực tiếp kết quả chốt thật từ `evaluate_tba_investment()` và đóng gói thành **`app/data_static/lv_investment_screen_snapshot.json`** (`252,445` bytes, tải `0.0 ms` trên Vercel).
     - **Kết quả kiểm toán toàn lưới (`181 / 181` trạm cần ĐTXD):** `ERRORS = 0`, `VD_WORSE = 0`; `RECONDUCTOR` phân bố `1` Kịch bản A / `143` Kịch bản B / `7` Kịch bản C; `165` phương án `NEW_TBA` (`80` có `cluster_relief_neighbors`).
     - **Cơ cấu danh mục 181 trạm (tổng TMĐT `80,13 tỷ đồng`):** `90` Cấy mới TBA (`62,87 tỷ`), `66` Nâng tiết diện / Kéo mạch 2 (`8,88 tỷ`), `13` San tải 0 đồng Tab 9 (`0 đ`), `6` Cấy TBA + Nâng dây (`6,16 tỷ`), `4` Nâng công suất MBA (`1,66 tỷ`), `2` Theo dõi / Nâng dây (`0,56 tỷ`).

3. **Thiết kế lại Giao diện Tab 11 Workstation 4 Sub-tab (`static/index.html`, `static/js/lv_investment.js`, `ad1a18e`):**
   - Chia gọn thành 4 Sub-tab (`setInvSubTab('plan'|'feeders'|'design'|'finance')`): **1. Phương án & Bản đồ** (`50/50` vừa 1 màn hình, chỉ hiện 1 thẻ tóm tắt của phương án đang chọn), **2. Chẩn đoán Lộ & Cây Topo**, **3. Thiết kế Thi công & BOM**, **4. Thẩm định Tài chính 15 năm**.
   - Bỏ toàn bộ emoji (`✅ ❌ ⚠️`) trong bảng so sánh, thay bằng badge kỹ thuật `3/3 KT` / `2/3 KT` / `Đề xuất`, nút lọc `"Cấy mới TBA"` hỗ trợ cả `"Cấy TBA + Nâng dây"`.

4. **Hệ thống Tự động hóa Doxa2 & TTHT Đa Máy Ngang Hàng + Phân quyền Thông minh (`58788d7` → `8c1d2dc`):**
   - **Doxa2 (`evn_auth.py`, `scheduler.py`, `main.py`):** Đăng nhập OIDC + LDAP tự động (`doxa2-id.cpc.vn`, token `30 phút`), `compute_smart_quick_range(90)` cắt lát `15 ngày`, kéo song song 3 luồng (`TSVH DSPM`, `A30 DSPM`, `RFSPIDER`), tự bù `<= 80` luồng lỗi; lịch chạy `06:00` sáng + `4h/lần`, tự thử lại mỗi `15 phút` (`900s`) nếu mất VPN.
   - **TTHT (`ttht_sync.py`):** Cookie JWT `24h`; `interactive_ttht_login()` mở Chrome `--app=https://ttht.cpc.vn/` + `SW_SHOWNORMAL` + `DETACHED_PROCESS` + Win32 `SetWindowPos` nổi lên trên cùng, tự dọn process `ttht_browser_profile` cũ, chỉ nhận Cookie `not expired`; timeout API `45s`, vẫn lưu JWT hợp lệ vào DB & Firebase `ops_state/ttht_session/current` nếu verify mạng qua VPN bị chậm (`2103e87`).
   - **Local Companion Bridge & Cloud Relay (`companion_agent.py`, `firebase_sync.py`, `main.py`, `lifecycle.js`):**
     - `companion_agent.py` chạy nền cổng `http://127.0.0.1:18120` (CORS + `Access-Control-Allow-Private-Network: true`), tự khởi động không cần quyền Admin qua `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, hỗ trợ fallback gọi trực tiếp API Cloud bằng header `X-Admin-Pin: 811912` khi máy không có biến Firebase env cục bộ.
     - Khi chạy trên máy chính/máy có VPN: luồng cầm tay chỉ việc 1-2-3 (`lifecycle.js`) tự động mở trang TTHT → bắt Cookie → chạy tiếp `runTthtGridSync('ttht')` → nén `sieu_web_app.db.gz` → upload GitHub Release `v1.0-db`.
     - Khi chạy từ máy lạ/điện thoại (không VPN): gửi lệnh qua Firebase Cloud Relay (`/api/cloud/request-sync`, `/api/cloud/sync-status`, `/api/cloud/worker-heartbeat`, `/api/cloud/worker-job`). Cơ chế **`Claim-and-Verify` (`worker_host`, `b2ee345`)** đảm bảo 3 máy (Laptop, Công ty, Ở nhà) chạy ngang hàng mà chỉ 1 máy nhận và thực thi lệnh, không đụng nhau trên OneDrive.
     - **Cài máy mới:** Copy nguyên thư mục `sieu-web-app` sang máy mới rồi chạy 1 lần `cai_dat_may_moi.bat` (đã gộp `cai_dat_companion.bat`, `5458b46`).
   - **Phân quyền & Tự nhận diện Máy Admin (`main.py`, `app.js`, `8c1d2dc`):**
     - Guest Read-Only (`VERCEL=1 / READONLY_PUBLIC`): cho phép xem + chạy 11 endpoint tính toán/xuất file trong `_READONLY_POST_ALLOW` (`main.py:114-126`), chặn `403 readonly_locked` mọi thao tác ghi DB/Cloud. Admin mở khóa bằng PIN **`811912`** (`pgos_admin` `12h` hoặc header `X-Admin-Pin`).
     - `_checkTthtExpiryBanner()` (`app.js:2057-2095`): ping `http://127.0.0.1:18120/ping` (`450 ms`) để tự nhận diện **máy Admin** (`isAdminMachine = _adminReadonlyState.unlocked || hasCompanion`) kể cả trước khi gõ PIN, bật cảnh báo nhắc Admin khi TTHT hết hạn/Doxa2 lỗi, nhưng **tắt hoàn toàn popup làm phiền cho người dùng Khách**.
   - **Trạng thái dữ liệu Cloud hiện tại (`05/12/2026`):** Doxa2 cập nhật tới `2026-12-05`; TTHT đang kết nối (`thuannd`, `454` GIS, `459` đường dây, `12.733` cột) trên Release `v1.0-db`.

---

## 15. Cập nhật Chiều 05/12/2026 (v3.19 — Chuẩn hóa Gốc TTHT 0.4kV & Watchdog Tự động Bắt sóng VPN 24/7)

1. **Sửa triệt để Gốc Đọc Topo TTHT 0.4kV (`lv_transfer.py`, `lv_doxa_loader.py`, `lv_investment_planner.py`, `c98dab40` → `d4655fd5`):**
   - **Phân định nút trạm TBA trên lớp 0.4kV (`SPUBLIC`/`SPRIVATE`):** `_extract_feeder_name(so_cot, lk_type)` và `_build_lv_tree_and_bfs` luôn nhận diện nút có `lk_type IN ('SPUBLIC', 'SPRIVATE')` (như `E463`, `E654`, `E677`, `TBA293`, `TBA453`...) là **`TBA_TU`** (không bao giờ cắt chữ cái đầu biến thành `"Lộ E"` hoặc `"Lộ TBA"` giả). Khi nút TBA nối liền tủ tổng (`E463 ↔ CB1`), đoạn cáp xuất tuyến tổng tự động gắn `shared_feeders` (ví dụ `['A', 'B', 'C']`) để vẽ đủ số mạch song song trên bản đồ và không cộng khống GPS (`2 m` riser).
   - **Tách bạch 0.4kV khỏi tọa độ 22kV (`ttht_tba_gis`):** Toàn bộ bài toán 0.4kV (**Tab 9 `lv_transfer.py`**, **kéo Doxa2 lân cận `lv_doxa_loader.py`**, và **Quy hoạch ĐTXD 0.4kV `lv_investment_planner.py`**) đều **ưu tiên tuyệt đối tọa độ `lat, lon` từ nút trạm 0.4kV (`SPUBLIC`/`SPRIVATE` trong `ttht_lv_poles`)**, chỉ dùng `ttht_tba_gis` để tra mã trạm `ttht_ma_tram` (`EC...`) và fallback khi trạm chưa kéo topo 0.4kV. Nhờ đó chấm TBA trùng khít lên nút trạm 0.4kV (kể cả `T.463` lệch `7 m` hay `Tân Long 4` lệch `7,1 km`).
   - **Kiểm toán & Đính chính Topo TTHT (`lv_topology_overrides`):** Lưu DB + Firebase RTDB (`POST/DELETE /api/capacity/lv-topology-override` với `CREATE TABLE IF NOT EXISTS` an toàn trên Vercel), banner cảnh báo đặt trên đầu bản đồ + modal chọn trực quan (dropdown + checkbox + nút 1 chạm *Sơ đồ đã đúng thực tế*). Bổ sung bắt `DISCONNECTED_POLES` (24 trạm đứt mạch) và `LONG_SPAN_ANOMALY` (`> 150 m`, 3 trạm).
   - **Kết quả kiểm toán toàn lưới (`454` trạm có topo 0.4kV, `0` lỗi runtime):** sau khi vá chuẩn hóa `SPUBLIC`/`SPRIVATE` + tọa độ 0.4kV, còn lại dữ liệu gốc cần lưu ý gồm `24` trạm đứt mạch, `11` trạm có `≥ 2` cột đầu rời rạc, `14` trạm liên kết vòng/nhầm giữa các lộ, và `3` trạm khoảng cột `> 150 m`.

2. **Hệ thống Kéo Đo đếm KH Doxa2 Hàng loạt & Watchdog Tự động Bắt sóng VPN (`bb7ca8d9`, `a54fd349`):**
   - **Kéo hàng loạt `454` trạm (`sync_all_lv_doxa2_customers` trong `lv_doxa_loader.py`):** Chạy đa luồng (`ThreadPoolExecutor`, `max_workers=4–6`) gọi `/api/cso-tsvh/chiso` (RFSPIDER + DSPM) kèm `skip_ttht=True` và retry 2 lần.
   - **Watchdog bắt sóng VPN (`companion_agent.py`):** Kiểm tra `doxa2.cpc.vn:443` và độ tươi DB mỗi **3 phút**; hễ phát hiện VPN online mà dữ liệu TBA (`tba_daily_stats`) hoặc công tơ KH (`lv_customer_loads`) cũ hơn **4 giờ** hoặc chậm ngày hôm nay thì **tự động chạy đồng bộ bù ngay lập tức** (cô lập `try/except` từng bước `TTHT` / `Doxa2 TBA` / `Doxa2 KH 0.4kV`, bỏ qua TTHT nếu đã kéo trong ngày để tránh timeout) rồi đẩy `sieu_web_app.db.gz` lên GitHub Release `v1.0-db`. Đẩy `vpn_online`, `doxa2_last_date`, `lv_doxa_tbas`, `lv_pole_tbas`, `lv_doxa_last_at`, `last_error` lên `sync_queue/worker_heartbeat`.
   - **Minh bạch Độ tươi Kho trên Web (`main.py`, `app.js?v=20261205_1605`):** Thẻ `Sức Khỏe Dữ Liệu Kho` hiển thị đèn 🟢/🟡/🔴 rõ số trạm + số công tơ thực đo + ngày cho cả `Doxa2 TBA`, `TTHT`, `0.4kV KH`, `Agent/VPN`; kèm thanh cảnh báo đầu trang, nút **`🔄 Đồng bộ Bù Ngay`** và modal **Kiểm toán 4 hạng mục** liệt kê đích danh từng trạm còn thiếu.

---

## HƯỚNG DẪN KHỞI ĐỘNG NHANH (PHIÊN TIẾP THEO)

1. Hệ thống đang chạy live ổn định 24/7 tại **`https://tuyan-powergrid-os.vercel.app/`** (commit `e3f17dba`, dữ liệu trên Release `v1.0-db`, DB chỉnh sửa & phiên TTHT & cấu hình `lv_topology_overrides` đồng bộ qua Firebase).
2. Trên các máy tính mới cần chạy quyền đồng bộ Admin: copy nguyên thư mục `sieu-web-app` sang máy đó và chạy 1 lần `cai_dat_may_moi.bat` (có cài sẵn Companion tự khởi động `HKCU\...\Run`).
3. **Đã hoàn tất Triển khai v3.20 (Sáng 06/12/2026, `e1d846e3`, `d055fb20`, `f44d6c9d`, `e3f17dba`, `Vercel: success`) — Xử lý 5 nhóm vấn đề Tab 9 & Diệt vòng lặp Companion + Mở khóa RFSPIDER:**
   - **Diệt vòng lặp `2/2 trạm` & Tự bù theo phiên bản (`f44d6c9d`, `database.py`, `companion_agent.py`, `lv_doxa_loader.py`):** Thêm bảng `lv_doxa_sync_log` theo dõi `CURRENT_LV_SYNC_VER = 3`; loại vòng lặp vô tận do 2 trạm `is_actual=0` (`PC08EE0515311001`, `PC08EE0554188001`), đồng thời tự động nhận diện trạm chưa chạy bản mới để bù đủ `100%` (`454` TBA) đúng 1 lượt.
   - **Chuẩn hóa nhãn lộ BM2 (`d055fb20`, `lv_conductor_resolver.py`):** Khử trùng/chuẩn hóa ký hiệu `N1..N4` → `A..D` (`176` TBA dùng `N1..N4` thay vì `A..D`), giảm xuất tuyến rơi về `Tier 4 (Ước lượng Imax)` từ **`270/909` (`154/365` trạm) xuống `70/909` (`69/365` trạm)**; `309` lộ Tier 2 + `530` lộ Tier 3.
   - **Dây dẫn thông minh & Đa điểm RF/1P (`e3f17dba`, `lv_doxa_loader.py`):** Thêm bảng `lv_pole_vdrop_obs` đo sụt áp từng cột dọc tuyến tại giờ tải cao (`≥ 35%` đỉnh); mở khóa `fetch_spider_tsvh` cho `203` trạm `RFSPIDER` (đọc `ACTIVE_POWER_PHASE_A/B/C`, nhân `master_tba.hsn` khi công tơ TBA đọc thứ cấp, sửa `p_max`/`s_max`, hạ ngưỡng cho TBA 1P `50 kVA`, lấy tối đa 4 công tơ `1P` đại diện đầu/giữa/cuối mỗi lộ). Kiểm chứng live đều ra sụt áp thực tế trên `Phú Quý 4`, `Hà Yến 2`, `Phú Quý 5`, `Phong Hanh 1`.
   - **Đủ thông số tải dây đầu nguồn (`155 → 0` trạm thiếu):** Tính đủ `length_m`, `i_amp`, `ampacity`, `loading_pct`, `vdrop_to_pct` cho `100%` cạnh `Xuất tuyến tổng` & `Liên kết GIS` (`E463 ↔ CB1`: `2.0 m`, `ABC95`, `28.8%`).
   - **Sạch bảng xuất tuyến (`212 → 116` trạm):** Ẩn `TBA_TU` rỗng (`0 kVA, 0 KH`), vẫn giữ nguyên tại các trạm thực sự có tải chân TBA (`T.413`, `T.676`, `T.512`).
   - **Chuẩn hóa `energy_closure`:** Bỏ ngày `p_giao = 0` khỏi trung bình 30 ngày và fallback sang `p_kwh_est` / tích phân dòng `(sum_ia+ib+ic)/cnt_i` (`TBA_kWh == 0` giảm `60 → 8` trạm; `Closure > 125%` giảm `210 → 113` trạm; `T.463` từ `0% → 121,6%`).
   - **Chặn nổ tổn thất & sửa xếp hạng (`Rank #1`):** Lọc kịch bản `max_line_loading_pct > 150%` hoặc `loss_after > 45 kW` (hoặc `> 4×` và tăng `> 8 kW`); ưu tiên `still_over100` trước `tie_band` (`T.463` Top 1 chuyển từ `108%` thành `137% → 84,0%` với `A6 -> T.465 + C2 -> T.410`).
4. **Mục tiêu kế tiếp (Bài toán Tối ưu Lưới điện Toàn huyện):** Xây dựng bảng/module **Tối ưu Hóa Giảm tổn thất & Cân lưới Toàn Huyện** tổng hợp `158` trạm có phương án giảm tổn thất + `48` trạm cân lộ nội bộ + kiểm tra sâu `T.632` (`97,4%`) & `T.636` (`85,7%`).
5. Ở mọi phiên làm việc sau, AI phải đọc `AI_MEMORY.md` **Mục 11, 12, 13, 14 & 15** đầu tiên để nắm chắc toàn bộ quy tắc và kiến trúc đã chốt.
