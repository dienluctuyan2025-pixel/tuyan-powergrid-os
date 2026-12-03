/* Master TBA (SCD Type 2), Audit Logs, Sync, Backfill, Bronze Parquet, Failure Queue & Daily Scheduler */
async function startSync() {
  const start_date = document.getElementById('startDate').value;
  const end_date = document.getElementById('endDate').value;
  const res = await fetch('/api/sync/start', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ start_date, end_date, limit_points: null, quick: false }) });
  if (!res.ok) { const e = await res.json(); return alert(e.detail); }
  document.getElementById('progressBarWrap').classList.remove('hidden');
  pollSync();
}

async function startQuickSync() {
  const res = await fetch('/api/sync/smart-quick', { method: 'POST' });
  if (!res.ok) { const e = await res.json(); return alert(e.detail); }
  const wrap = document.getElementById('progressBarWrap');
  wrap.classList.remove('hidden', 'bg-rose-50', 'border-rose-300');
  wrap.classList.add('bg-sky-50', 'border-sky-200');
  document.getElementById('syncBar').classList.remove('bg-rose-600');
  document.getElementById('syncBar').classList.add('bg-[#0f2f52]');
  pollSync();
}

async function startBackfill(days) {
  if (!confirm(`Xác nhận nạp bù ${days} ngày lịch sử từ EVN vào Kho dữ liệu (lưu cả Bronze Parquet, chạy theo từng lát 15 ngày)?`)) return;
  const res = await fetch('/api/warehouse/backfill', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ days }) });
  if (!res.ok) { const e = await res.json(); return alert(e.detail); }
  document.getElementById('progressBarWrap').classList.remove('hidden');
  pollSync();
}

let _syncStartTs = 0;
async function pollSync() {
  const s = await fetch('/api/sync/status').then(x => x.json());
  const wrap = document.getElementById('progressBarWrap');
  const bar = document.getElementById('syncBar');
  const msgEl = document.getElementById('syncMsg');
  const abortBtn = document.getElementById('abortSyncBtn');
  if (abortBtn) abortBtn.classList.toggle('hidden', !s.running);
  wrap.classList.remove('hidden');
  if (s.running && !_syncStartTs) _syncStartTs = Date.now();
  if (!s.running) _syncStartTs = 0;
  let etaTxt = '';
  if (s.running && s.progress > 3 && s.progress < 99 && _syncStartTs) {
    const elapsed = (Date.now() - _syncStartTs) / 1000;
    const eta = Math.max(1, Math.round(elapsed * (100 - s.progress) / s.progress));
    etaTxt = ` (Ước tính còn ~${eta >= 60 ? Math.floor(eta / 60) + ' phút ' + (eta % 60) + 's' : eta + ' giây'})`;
  }
  msgEl.textContent = (s.message || '') + etaTxt;
  document.getElementById('syncPct').textContent = s.progress + '%';
  bar.style.width = s.progress + '%';
  if (s.phase === 'error' || s.phase === 'aborted') {
    wrap.classList.remove('bg-sky-50', 'border-sky-200');
    wrap.classList.add('bg-rose-50', 'border-rose-300');
    msgEl.classList.remove('text-sky-900'); msgEl.classList.add('text-rose-800');
    bar.classList.remove('bg-[#0f2f52]'); bar.classList.add('bg-rose-600');
  } else {
    wrap.classList.remove('bg-rose-50', 'border-rose-300');
    wrap.classList.add('bg-sky-50', 'border-sky-200');
    msgEl.classList.remove('text-rose-800'); msgEl.classList.add('text-sky-900');
    bar.classList.remove('bg-rose-600'); bar.classList.add('bg-[#0f2f52]');
  }
  if (s.running) setTimeout(pollSync, 1200);
  else {
    await loadSystemStatus();
    await loadWarehouseData();
    loadMasterTba();
    if (currentTab === 'sync') loadSyncOpsPanel();
  }
}

async function resumeSyncIfRunning() {
  try {
    const s = await fetch('/api/sync/status').then(x => x.json());
    if (s.running) pollSync();
  } catch {}
}

let opsGuideChapter = 1;

function setGuideChapter(ch) {
  opsGuideChapter = ch;
  document.querySelectorAll('.guide-ch-btn').forEach(b => {
    const on = Number(b.dataset.ch) === ch;
    b.className = `guide-ch-btn px-2.5 py-1 rounded-lg cursor-pointer ${on ? 'bg-[#164397] text-white' : 'bg-white text-slate-700 border border-amber-300 hover:bg-amber-100'}`;
  });
  renderOpsGuide();
}

function renderOpsGuide() {
  const el = document.getElementById('opsGuideBody');
  if (!el) return;
  const chapters = {
    1: `
      <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
        <div>
          <div class="font-bold text-[#164397] mb-1">A. Dữ liệu chạy từ Doxa2 về các Tab báo cáo như thế nào?</div>
          <ul class="list-disc pl-4 space-y-1">
            <li><b>Bước 1 — Kéo dữ liệu thô (Kho gốc Parquet):</b> Máy chủ đăng nhập Doxa2 kéo 3 luồng số đo từng 15–30 phút gồm: <i>Vận hành DSPM</i> (dòng điện, điện áp, P, Q, cosφ), <i>Sản lượng DSPM A30</i> (kWh, kVarh giao/nhận) và <i>RF SPIDER</i> (công tơ đầu nguồn / trạm RF).</li>
            <li><b>Bước 2 — Tính toán lưu kho ngày (SQLite):</b> Từ số đo 15–30 phút, hệ thống tính sẵn đỉnh tải Smax, quá tải cuộn dây Imax, lệch pha Io%, quá áp, đứt chì tụ, Đêm/Nắng/Tối... lưu theo từng ngày.</li>
            <li><b>Bước 3 — Hiển thị tức thì:</b> Toàn bộ Tab 1 → Tab 6 chỉ đọc bảng đã tính sẵn nên mở lên rất nhanh, không phụ thuộc tốc độ mạng Doxa2.</li>
          </ul>
        </div>
        <div>
          <div class="font-bold text-[#164397] mb-1">B. Ý nghĩa Bản tin Sáng &amp; Chấm đỏ trên Menu</div>
          <ul class="list-disc pl-4 space-y-1">
            <li><b>Bản tin Sáng (dòng đầu trang):</b> Cho biết ngày mới nhất đã có dữ liệu, số công tơ DSPM/RF đã nhận được trên tổng số trạm đang hoạt động, độ đủ mẫu trung bình (%), số công tơ mất tín hiệu ≥3 ngày và số ngày bị thiếu trong 45 ngày.</li>
            <li><b>Số màu đỏ trên Menu "Đồng bộ &amp; Kho dữ liệu":</b> Là tổng số vấn đề đang cần chú ý (công tơ lỗi đồng bộ + công tơ mất tín hiệu ≥3 ngày + mã bị trùng + có ngày thiếu). Khi hết lỗi, chấm đỏ tự biến mất.</li>
          </ul>
        </div>
      </div>`,
    2: `
      <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
        <div class="space-y-1">
          <div class="font-bold text-[#164397]">A. Các nút công cụ phía trên cùng</div>
          <ul class="list-disc pl-4 space-y-1">
            <li><b>🩺 Kiểm tra Sức khỏe Hệ thống:</b> Bấm khi nghi mạng lỗi hoặc không đồng bộ được. Máy kiểm tra 5 điểm trong vài giây: CSDL SQLite, dung lượng ổ đĩa, đăng nhập tự động Doxa2, cổng API DSPM và cổng API RF SPIDER.</li>
            <li><b>💬 Chép Phiếu Tổ Đo Đếm:</b> Tự động gom danh sách công tơ mất tín hiệu ≥3 ngày và các ca nghi sai lệch số liệu thành 1 tin nhắn chuẩn để dán thẳng vào nhóm Zalo Tổ đo đếm.</li>
            <li><b>📥 Xuất Kiểm toán (.csv):</b> Tải về file bảng tính mở bằng Excel chứa toàn bộ lỗi đo xa, sai lệch sản lượng, lệch giờ và trùng mã để lưu hồ sơ hoặc giao việc.</li>
            <li><b>⏹ Dừng an toàn:</b> Chỉ hiện khi đang chạy đồng bộ/tải bù. Bấm để dừng sạch sẽ sau khi hoàn tất đợt hiện tại mà không làm hỏng dữ liệu.</li>
          </ul>
        </div>
        <div class="space-y-1">
          <div class="font-bold text-[#164397]">B. Các nút Tải bù &amp; Đồng bộ Phạm vi (Mục 1)</div>
          <ul class="list-disc pl-4 space-y-1">
            <li><b>Tải bù 30 / 90 / 180 / 365 ngày:</b> Dùng khi cần kéo lại dữ liệu quá khứ dài ngày (hệ thống tự chia từng đợt 15 ngày; với gói ≥90 ngày sẽ tự động sao lưu CSDL trước khi chạy).</li>
            <li><b>⚡ Tự quét &amp; Bù ngày thiếu:</b> Nút thông minh nhất — tự tìm các ngày bị hụt mẫu trong 45 ngày gần nhất (trừ ngày hôm nay chưa hết ngày) và chỉ kéo bù đúng những ngày đó.</li>
            <li><b>Tải khoảng này:</b> Kéo lại dữ liệu đúng từ <i>Ngày bắt đầu → Ngày kết thúc</i> bạn chọn (hoặc vừa bấm từ Lịch nhiệt).</li>
            <li><b>Kéo riêng 1 Công tơ / 1 Tuyến:</b> Dùng ngay khi vừa thay công tơ mới cho 1 trạm hoặc vừa chỉnh kết lưới 1 xuất tuyến (chỉ mất vài giây, không phải chạy lại cả 500 trạm).</li>
          </ul>
        </div>
      </div>`,
    3: `
      <div class="grid grid-cols-1 md:grid-cols-3 gap-3">
        <div>
          <div class="font-bold text-[#164397] mb-1">Mục 2 — Lịch Nhiệt 45 Ngày</div>
          <ul class="list-disc pl-4 space-y-1">
            <li><b>Ô Xanh lá:</b> Ngày đó đã nhận đủ ≥80% công tơ DSPM, có đủ RF và độ đủ mẫu ≥85%.</li>
            <li><b>Ô Vàng:</b> Có dữ liệu nhưng bị hụt công tơ, thiếu luồng RF, hoặc độ đủ mẫu trung bình &lt;85%.</li>
            <li><b>Ô Xám:</b> Ngày đó chưa có dữ liệu trong kho.</li>
            <li><b>Cách dùng:</b> Di chuột vào ô để xem chi tiết số trạm; <b>bấm thẳng vào ô vàng/xám</b> để điền sẵn ngày đó vào ô "Khoảng ngày" phía trên rồi bấm <b>Tải khoảng này</b>.</li>
          </ul>
        </div>
        <div>
          <div class="font-bold text-[#164397] mb-1">Mục 3 — Kho Gốc &amp; Tính lại Offline</div>
          <ul class="list-disc pl-4 space-y-1">
            <li>Hiển thị riêng số dòng và MB của 3 luồng: <i>Vận hành DSPM</i>, <i>Sản lượng A30</i> và <i>RF SPIDER</i>.</li>
            <li><b>Khi nào bấm "🔄 Tính lại toàn bộ chỉ số":</b> Khi bạn vừa sửa công suất định mức Sđm, hệ số nhân HSN, hoặc đổi Xuất tuyến trong tab <b>Master DU LIEU TBA</b>. Hệ thống sẽ đọc lại kho gốc ở ổ cứng để tính lại toàn bộ % mang tải, % dòng điện trong vài giây <b>mà không cần tải lại từ Doxa2</b>.</li>
          </ul>
        </div>
        <div>
          <div class="font-bold text-[#164397] mb-1">Mục 4 &amp; 5 — Sao lưu &amp; Lịch Tự động</div>
          <ul class="list-disc pl-4 space-y-1">
            <li><b>Sao lưu (+ Sao lưu ngay):</b> Tạo bản chụp an toàn CSDL (tự giữ tối đa 5 bản mới nhất để không đầy ổ cứng).</li>
            <li><b>Khôi phục:</b> Nếu lỡ xóa nhầm/sửa nhầm dữ liệu, bấm <b>Khôi phục</b> ở bản trước đó (hệ thống cũng tự chụp thêm 1 bản dự phòng trước khi ghi đè).</li>
            <li><b>Lịch tự động:</b> Tích <i>Bật tự động chạy</i>, chọn giờ (khuyên dùng <code>06:00</code>) và bấm <b>Lưu lịch chạy tự động</b>.</li>
          </ul>
        </div>
      </div>`,
    4: `
      <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
        <ul class="list-disc pl-4 space-y-1">
          <li><b>1. Mất tín hiệu ≥3 ngày:</b> Lọc các công tơ đang bật trong Master nhưng 3 ngày liền trở lên không có số liệu (nghi hỏng modem, mất sóng 4G, cắt điện). Bấm <b>Kéo lại</b> để thử tải riêng trạm đó; nếu trạm đang tạm ngừng vận hành, bấm <b>Tạm bỏ qua</b> để không báo đỏ nữa.</li>
          <li><b>2. Sai lệch số liệu &amp; Giờ:</b> Bắt 4 lỗi: <i>Lệch TSVH ↔ A30 (&gt;30%)</i> (thường do sai HSN hoặc treo bộ nhớ), <i>Có Pmax nhưng P_giao = 0</i>, <i>Lệch giờ công tơ</i> (hết pin đồng hồ), và <i>Tụt về 0 giữa tháng / Thiếu mẫu &lt;85%</i>.</li>
          <li><b>3. Đối soát Master &amp; Trùng mã:</b> Tìm công tơ có trên Doxa2 nhưng thiếu trong Master, mã sai không có trên Doxa2, trạm trống mã, và cảnh báo 2 trạm dùng trùng 1 mã (gây cộng dồn sai phụ tải). Bấm trực tiếp vào <b>Mã điểm đo</b> để nhảy sang tab Master sửa ngay.</li>
        </ul>
        <ul class="list-disc pl-4 space-y-1">
          <li><b>4. Thay đổi từ Doxa2:</b> So sánh danh mục mới nhất từ Doxa2 với Master để biết công tơ nào mới lắp hoặc vừa đổi tên/địa chỉ trên Doxa2.</li>
          <li><b>5. Công tơ lỗi đồng bộ:</b> Gom các công tơ bị nghẽn mạng khi đồng bộ toàn lưới và phân loại nguyên nhân (Timeout, Hết phiên SSO, Công tơ rỗng). Bấm <b>Tải bù công tơ lỗi ngay</b> để chỉ tải lại đúng những mã bị lỗi đó.</li>
          <li><b>6. Lịch sử đồng bộ &amp; 7. Nhật ký thao tác:</b> Kiểm tra các đợt đồng bộ đã chạy lúc mấy giờ, được bao nhiêu điểm đo, và tra cứu 50 thao tác sửa chữa/sao lưu gần nhất của người dùng.</li>
        </ul>
      </div>`,
    5: `
      <div class="grid grid-cols-1 md:grid-cols-3 gap-3">
        <div class="bg-slate-50 rounded p-2 border border-slate-200">
          <div class="font-bold text-rose-700">Tình huống 1: Đồng bộ báo lỗi SSO / Timeout</div>
          <p class="mt-1">Bấm <b>🩺 Kiểm tra Sức khỏe Hệ thống</b> ở góc trên. Nếu mục <i>Đăng nhập Doxa2</i> hoặc <i>API</i> báo đỏ, kiểm tra lại kết nối mạng nội bộ EVN hoặc mật khẩu cấu hình trong <code>.env</code>. Nếu xanh trở lại, vào Tab con <b>5. Công tơ lỗi đồng bộ</b> bấm <b>Tải bù công tơ lỗi ngay</b>.</p>
        </div>
        <div class="bg-slate-50 rounded p-2 border border-slate-200">
          <div class="font-bold text-amber-800">Tình huống 2: Sửa Sđm/HSN nhưng biểu đồ chưa đổi</div>
          <p class="mt-1">Sau khi sửa ở tab <b>Master DU LIEU TBA</b>, quay lại đây bấm nút <b>🔄 Tính lại toàn bộ chỉ số (Offline)</b> ở Mục 3. Hệ thống sẽ tính lại toàn bộ chỉ số theo Sđm/HSN mới trong vài giây mà không cần tải lại từ Doxa2.</p>
        </div>
        <div class="bg-slate-50 rounded p-2 border border-slate-200">
          <div class="font-bold text-[#164397]">Tình huống 3: Cần giao việc kiểm tra đo đếm</div>
          <p class="mt-1">Bấm <b>💬 Chép Phiếu Tổ Đo Đếm</b> để dán ngay danh sách trạm mất tín hiệu/sai lệch vào Zalo, hoặc bấm <b>📥 Xuất Kiểm toán (.csv)</b> để mở toàn bộ danh sách chi tiết bằng Excel.</p>
        </div>
      </div>`,
  };
  el.innerHTML = chapters[opsGuideChapter] || chapters[1];
}

let opsSubTab = 'dead';
let opsOverviewData = null;
let opsFailuresData = { pending_count: 0, items: [] };
let opsLogsData = { items: [] };
let opsDiffData = null;

function setAuditTab(m) {
  audMode = m;
  renderOpsSubTable();
}

function renderAudit() {
  const s = auditData.summary || {};
  const setTxt = (id, v) => { const e = document.getElementById(id); if (e) e.textContent = v ?? '—'; };
  setTxt('a-dspm', s.tong_dspm);
  setTxt('a-rf', s.tong_rf);
  setTxt('a-thieu', s.so_thieu_tong_hop);
  setTxt('a-ao', s.so_ma_ao);
  setTxt('a-trong', s.so_trong_ma);
  if (opsSubTab === 'audit') renderOpsSubTable();
}

function setOpsSubTab(sub) {
  opsSubTab = sub;
  document.querySelectorAll('.ops-sub-btn').forEach(b => {
    const on = b.dataset.sub === sub;
    b.className = `ops-sub-btn px-2.5 py-1.5 rounded-lg cursor-pointer ${on ? 'bg-[#164397] text-white' : 'bg-white text-slate-700 border border-slate-200 hover:bg-slate-100'}`;
  });
  if (sub === 'diff' && !opsDiffData) {
    fetch('/api/data-ops/catalog-diff').then(r => r.json()).then(d => { opsDiffData = d; renderOpsSubTable(); });
  }
  renderOpsSubTable();
}

function pickCalendarDate(d) {
  const sEl = document.getElementById('syncRangeStart');
  const eEl = document.getElementById('syncRangeEnd');
  if (sEl) sEl.value = d;
  if (eEl) eEl.value = d;
}

async function loadSyncOpsPanel() {
  const [ov, fl, sc, logs] = await Promise.all([
    fetch('/api/data-ops/overview?days=45').then(r => r.json()),
    fetch('/api/warehouse/failures').then(r => r.json()),
    fetch('/api/scheduler/status').then(r => r.json()),
    fetch('/api/audit/logs?limit=50').then(r => r.json()),
  ]);
  opsOverviewData = ov;
  opsFailuresData = fl;
  opsLogsData = logs;

  // Sidebar alert badge
  const navBadge = document.getElementById('syncNavAlertBadge');
  if (navBadge) {
    const ac = ov.alert_count || 0;
    navBadge.textContent = ac;
    navBadge.classList.toggle('hidden', ac <= 0);
  }

  // Default range inputs
  const sEl = document.getElementById('syncRangeStart');
  const eEl = document.getElementById('syncRangeEnd');
  if (sEl && !sEl.value) sEl.value = document.getElementById('startDate')?.value || '';
  if (eEl && !eEl.value) eEl.value = document.getElementById('endDate')?.value || '';

  // Digest banner
  const dg = ov.digest || {};
  const digEl = document.getElementById('opsDigestBanner');
  if (digEl) {
    digEl.innerHTML = `Ngày mới nhất trong kho: <b class="text-[#164397] num">${fmtDt(dg.latest_date)}</b> • Đã nhận <b class="num">${dg.latest_dspm_cnt}/${dg.active_master_count}</b> công tơ DSPM &amp; <b class="num">${dg.latest_rf_cnt}</b> RF • Đủ mẫu TB: <b class="text-emerald-700 num">${dg.avg_completeness}%</b> • Mất tín hiệu ≥3n: <b class="${dg.dead_count > 0 ? 'text-rose-600' : 'text-emerald-700'} num">${dg.dead_count}</b> • Chờ bù lỗi: <b class="num">${dg.pending_failures}</b> • Ngày thiếu (45n): <b class="num">${dg.gap_days_count}</b>`;
  }

  // KPIs
  const setTxt = (id, v) => { const e = document.getElementById(id); if (e) e.textContent = v ?? '—'; };
  setTxt('opsAvgComp', `${ov.quality?.avg_completeness ?? 0}%`);
  setTxt('opsDeadCnt', ov.quality?.dead_meters?.length ?? 0);
  setTxt('failPendingBadge', fl.pending_count ?? 0);

  // 45-day heatmap
  const hm = document.getElementById('opsCalendarHeatmap');
  if (hm) {
    hm.innerHTML = (ov.calendar || []).map(c => {
      const cls = c.status === 'good'
        ? 'bg-emerald-500 text-white hover:bg-emerald-600'
        : (c.status === 'warn' ? 'bg-amber-400 text-slate-900 hover:bg-amber-500' : 'bg-slate-200 text-slate-500 hover:bg-slate-300');
      const tip = `${fmtDt(c.date)} • DSPM: ${c.dspm_cnt} | A30: ${c.a30_cnt} | RF: ${c.rf_cnt} | Đủ mẫu: ${c.avg_comp}% (Bấm để chọn tải bù)`;
      return `<button type="button" onclick="pickCalendarDate('${c.date}')" title="${tip}" class="py-1.5 rounded text-[10px] font-bold num text-center cursor-pointer transition ${cls}">${c.date.slice(8, 10)}/${c.date.slice(5, 7)}</button>`;
    }).join('');
  }

  // Storage & 3 bronze streams
  const st = ov.storage || {};
  const br = st.bronze || {};
  const streams = br.streams || {};
  setTxt('storageDiskBadge', `Trống ${st.free_gb ?? '—'} GB • DB ${st.db_size_mb ?? 0} MB`);
  const bEl = document.getElementById('bronzeSummary');
  if (bEl) {
    const line = (lbl, obj) => `<div class="flex justify-between items-center bg-slate-50 border border-slate-200 rounded px-2.5 py-1.5"><span class="font-semibold text-slate-700">${lbl}</span><span class="num text-slate-600"><b>${fmt(obj?.rows || 0, 0)}</b> dòng (${obj?.size_mb || 0} MB)</span></div>`;
    bEl.innerHTML =
      line('Vận hành DSPM (30 phút)', streams.tsvh_dspm) +
      line('Sản lượng DSPM A30', streams.a30_dspm) +
      line('Công tơ RF SPIDER', streams.tsvh_rf) +
      `<div class="text-[11px] text-slate-500 pt-1">Các tháng đã lưu: <span class="font-mono font-semibold text-slate-700">${(br.months || []).join(', ') || 'Chưa có'}</span></div>`;
  }

  // Backups
  const bkWrap = document.getElementById('backupListWrap');
  if (bkWrap) {
    const bks = st.backups || [];
    bkWrap.innerHTML = bks.length ? bks.map(b => `
      <div class="py-1.5 flex items-center justify-between gap-2">
        <div class="min-w-0">
          <div class="font-mono font-semibold text-slate-700 truncate">${b.filename}</div>
          <div class="text-[10px] text-slate-400">${fmtDt(b.created_at)} • ${b.size_mb} MB</div>
        </div>
        <button type="button" onclick="restoreBackupNow('${b.filename}')" class="px-2 py-0.5 rounded border border-amber-300 bg-amber-50 hover:bg-amber-100 text-amber-800 font-semibold cursor-pointer shrink-0" data-tip="Khôi phục CSDL SQLite về bản sao lưu tại thời điểm này.">Khôi phục</button>
      </div>`).join('') : '<div class="text-slate-400 py-4 text-center">Chưa có bản sao lưu nào</div>';
  }

  // Scheduler
  const scEn = document.getElementById('schedEnabled');
  const scTime = document.getElementById('schedTime');
  const scStatus = document.getElementById('schedStatus');
  if (scEn && scTime) {
    scEn.checked = !!sc.enabled;
    scTime.value = `${String(sc.hour ?? 6).padStart(2, '0')}:${String(sc.minute ?? 0).padStart(2, '0')}`;
    const stMap = { waiting: 'Chờ đến giờ chạy', ok: 'Thành công', error: 'Có lỗi' };
    if (scStatus) scStatus.textContent = `Lần cuối: ${sc.last_run_date || 'Chưa chạy'} (${stMap[sc.last_status] || sc.last_status || 'Chờ chạy'})`;
  }

  renderOpsGuide();
  renderOpsSubTable();
}

function renderOpsSubTable() {
  const head = document.getElementById('opsSubHead');
  const body = document.getElementById('opsSubBody');
  const bar = document.getElementById('opsSubToolbar');
  const act = document.getElementById('opsSubActions');
  const guide = document.getElementById('opsSubGuide');
  if (!head || !body || !opsOverviewData) return;

  const guides = {
    dead: '<b>1. Công tơ mất tín hiệu ≥ 3 ngày:</b> <i>Ý nghĩa:</i> Công tơ đang bật trong Master nhưng ≥ 3 ngày liền không gửi được dữ liệu (nghi mất sóng 4G, hỏng modem hoặc trạm cắt điện). <i>Cách xử lý:</i> Bấm <b>Kéo lại</b> để thử lấy lại số liệu; nếu trạm đang tạm ngừng vận hành thì bấm <b>Tạm bỏ qua</b>; nếu mất tín hiệu thật thì bấm <b>💬 Chép Phiếu Tổ Đo Đếm</b> để giao kiểm tra hiện trường.',
    quality: '<b>2. Sai lệch số liệu &amp; Giờ:</b> <i>Ý nghĩa:</i> Bắt công tơ có sản lượng TSVH lệch &gt;30% so với A30 (nghi sai HSN), có Pmax nhưng P_giao = 0, lệch giờ đồng hồ công tơ, tụt về 0 giữa tháng, hoặc thiếu mẫu &lt;85%. <i>Cách xử lý:</i> Bấm vào <b>Mã điểm đo</b> để mở Master kiểm tra lại Hệ số nhân (HSN) hoặc giao Tổ đo đếm kiểm tra bộ nhớ/pin công tơ.',
    audit: '<b>3. Đối soát Master &amp; Trùng mã:</b> <i>Ý nghĩa:</i> So chéo danh sách công tơ trên Doxa2 với Master TBA để bắt trạm thiếu, mã gõ sai, trạm trống mã, hoặc 2 trạm dùng trùng 1 mã. <i>Cách xử lý:</i> Bấm trực tiếp vào <b>Mã điểm đo</b> để nhảy sang Master sửa ngay; với mã tạm ngừng có thể bấm <b>Tạm bỏ qua</b>.',
    diff: '<b>4. Thay đổi từ Doxa2:</b> <i>Ý nghĩa:</i> Liệt kê các công tơ mới xuất hiện hoặc vừa đổi tên/địa chỉ trên hệ thống Doxa2 so với tên đang lưu trong Master. <i>Cách xử lý:</i> Đối chiếu và cập nhật lại tên chuẩn trong Master nếu cần.',
    failures: '<b>5. Công tơ lỗi đồng bộ:</b> <i>Ý nghĩa:</i> Gom các công tơ bị rớt mạng/timeout lúc tải dữ liệu kèm nhóm nguyên nhân lỗi. <i>Cách xử lý:</i> Bấm <b>Tải bù công tơ lỗi ngay</b> (chỉ tải lại đúng các mã lỗi, rất nhanh).',
    runs: '<b>6. Lịch sử đồng bộ:</b> <i>Ý nghĩa:</i> Theo dõi 12 lần chạy đồng bộ gần nhất (Thủ công / Tự động sáng / Tải bù), thời điểm bắt đầu – kết thúc, số điểm đo nạp được và trạng thái thành công/lỗi.',
    logs: '<b>7. Nhật ký thao tác:</b> <i>Ý nghĩa:</i> Lưu vết 50 thao tác gần nhất (thêm/sửa/xóa TBA, sao lưu/khôi phục CSDL, cập nhật xử lý tụ bù) để dễ dàng kiểm tra lại khi số liệu thay đổi.',
  };
  if (guide) guide.innerHTML = guides[opsSubTab] || '';

  const esc = (v) => String(v ?? '').replace(/&/g, '&amp;').replace(/'/g, '&#39;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
  bar.classList.add('hidden');
  act.innerHTML = '';

  if (opsSubTab === 'dead') {
    const list = opsOverviewData.quality?.dead_meters || [];
    head.innerHTML = '<tr><th class="p-2.5">Mã điểm đo</th><th>Tên Trạm biến áp</th><th>Xuất tuyến</th><th>Ngày có dữ liệu cuối</th><th class="text-right">Số ngày mất tín hiệu</th><th class="text-right">Thao tác</th></tr>';
    body.innerHTML = list.map(x => `
      <tr class="hover:bg-slate-50">
        <td class="p-2.5 font-mono font-semibold text-[#164397] cursor-pointer hover:underline" onclick="jumpToMasterCode('${esc(x.ma_diem_do)}')">${x.ma_diem_do}</td>
        <td class="font-semibold text-slate-800">${x.ten_tba || '—'}</td>
        <td>${x.xt || '—'}</td>
        <td class="num text-slate-600">${x.last_date}</td>
        <td class="text-right num font-bold text-rose-600">${x.days_missing} ngày</td>
        <td class="text-right whitespace-nowrap space-x-1">
          <button onclick="quickSyncSingleCode('${esc(x.ma_diem_do)}')" class="px-2 py-0.5 rounded bg-sky-50 border border-sky-200 text-sky-800 font-semibold cursor-pointer" data-tip="Kéo bù dữ liệu Doxa2 riêng cho mã điểm đo này.">Kéo lại</button>
          <button onclick="ignoreAuditCode('${esc(x.ma_diem_do)}')" class="px-2 py-0.5 rounded bg-slate-100 border border-slate-200 text-slate-600 cursor-pointer" data-tip="Bỏ qua cảnh báo đối soát cho mã điểm đo này trong danh sách kiểm toán.">Tạm bỏ qua</button>
        </td>
      </tr>`).join('') || '<tr><td colspan="6" class="p-6 text-center text-emerald-700 font-semibold">Tuyệt vời! Toàn bộ công tơ đang hoạt động đều có tín hiệu đầy đủ.</td></tr>';
  } else if (opsSubTab === 'quality') {
    const q = opsOverviewData.quality || {};
    const rows = [
      ...(q.integrity_anomalies || []).map(x => ({ kind: x.kind, cls: 'bg-rose-100 text-rose-800', ...x })),
      ...(q.clock_drift_meters || []).map(x => ({ kind: 'Lệch giờ công tơ', cls: 'bg-purple-100 text-purple-800', stat_date: '', ...x })),
      ...(q.mid_month_drops || []).map(x => ({ kind: 'Tụt về 0 giữa tháng', cls: 'bg-amber-100 text-amber-800', ...x })),
      ...(q.peak_sla_gaps || []).map(x => ({ kind: 'Thiếu mẫu (<85%)', cls: 'bg-sky-100 text-sky-800', detail: `Chỉ đạt ${x.completeness_pct}% mẫu`, ...x })),
    ];
    head.innerHTML = '<tr><th class="p-2.5">Loại cảnh báo</th><th>Mã điểm đo</th><th>Tên Trạm biến áp</th><th>Xuất tuyến</th><th>Ngày</th><th>Chi tiết</th></tr>';
    body.innerHTML = rows.map(x => `
      <tr class="hover:bg-slate-50">
        <td class="p-2.5"><span class="px-2 py-0.5 rounded text-[11px] font-bold ${x.cls}">${x.kind}</span></td>
        <td class="font-mono font-semibold text-[#164397] cursor-pointer hover:underline" onclick="jumpToMasterCode('${esc(x.ma_diem_do)}')">${x.ma_diem_do}</td>
        <td class="font-semibold text-slate-800">${x.ten_tba || '—'}</td>
        <td>${x.xt || '—'}</td>
        <td class="num">${x.stat_date ? fmtDt(x.stat_date) : '—'}</td>
        <td class="text-slate-700">${x.detail}</td>
      </tr>`).join('') || '<tr><td colspan="6" class="p-6 text-center text-emerald-700 font-semibold">Không phát hiện sai lệch số liệu hay lệch giờ công tơ.</td></tr>';
  } else if (opsSubTab === 'audit') {
    const d = auditData.details || {};
    const mc = opsOverviewData.master_checks || {};
    bar.classList.remove('hidden');
    bar.classList.add('flex');
    const audBtn = (k, lbl) => `<button onclick="setAuditTab('${k}')" class="px-2.5 py-1 rounded ${audMode === k ? 'bg-[#164397] text-white font-bold' : 'bg-slate-100 text-slate-700'} cursor-pointer" data-tip="Chuyển nhóm danh sách kiểm toán mã điểm đo (thiếu / mã ảo / trống mã / bỏ qua).">${lbl}</button>`;
    bar.innerHTML = `<div class="flex flex-wrap gap-1.5">${audBtn('thieu', `Thiếu trong Master (${(d.thieu_tong_hop || []).length})`)}${audBtn('ao', `Mã sai / Không có Doxa2 (${(d.tba_khong_co_ma || []).length})`)}${audBtn('trong', `Trạm chưa nhập mã (${(d.tba_trong_ma || []).length})`)}${audBtn('dup', `Trùng mã (${(mc.duplicate_codes || []).length + (mc.duplicate_phu || []).length})`)}${audBtn('ignored', `Đã tạm bỏ qua (${(mc.ignored_codes || []).length})`)}</div>`;
    if (audMode === 'thieu') {
      head.innerHTML = '<tr><th class="p-2.5">Mã điểm đo</th><th>Tên điểm đo trên Doxa2</th><th>Hệ thống</th></tr>';
      body.innerHTML = (d.thieu_tong_hop || []).map(x => `<tr class="hover:bg-slate-50"><td class="p-2.5 font-mono font-semibold">${x.ma_diem_do}</td><td>${x.ten_diem_do || ''}</td><td>${badge(x.he_thong)}</td></tr>`).join('') || '<tr><td colspan="3" class="p-5 text-center text-slate-400">Không có công tơ thiếu</td></tr>';
    } else if (audMode === 'ao') {
      head.innerHTML = '<tr><th class="p-2.5">Mã điểm đo</th><th>Tên TBA</th><th>Mã phụ</th><th>Trạng thái</th><th class="text-right">Thao tác</th></tr>';
      body.innerHTML = (d.tba_khong_co_ma || []).map(x => `<tr class="hover:bg-slate-50"><td class="p-2.5 font-mono font-semibold text-[#164397] cursor-pointer hover:underline" onclick="jumpToMasterCode('${esc(x.ma_diem_do)}')">${x.ma_diem_do}</td><td>${x.ten_tba || ''}</td><td class="font-mono">${x.ma_phu || ''}</td><td>${badge(x.trang_thai)}</td><td class="text-right"><button onclick="ignoreAuditCode('${esc(x.ma_diem_do)}')" class="px-2 py-0.5 rounded bg-slate-100 border border-slate-200 text-slate-600 cursor-pointer" data-tip="Bỏ qua cảnh báo đối soát cho mã điểm đo này trong danh sách kiểm toán.">Tạm bỏ qua</button></td></tr>`).join('') || '<tr><td colspan="5" class="p-5 text-center text-slate-400">Không có mã sai</td></tr>';
    } else if (audMode === 'trong') {
      head.innerHTML = '<tr><th class="p-2.5">Tên TBA</th><th>Mã phụ</th><th>Trạng thái</th></tr>';
      body.innerHTML = (d.tba_trong_ma || []).map(x => `<tr class="hover:bg-slate-50"><td class="p-2.5 font-medium">${x.ten_tba || ''}</td><td class="font-mono">${x.ma_phu || ''}</td><td>${badge(x.trang_thai)}</td></tr>`).join('') || '<tr><td colspan="3" class="p-5 text-center text-slate-400">Không có trạm trống mã</td></tr>';
    } else if (audMode === 'dup') {
      const dups = [
        ...(mc.duplicate_codes || []).map(x => ({ kind: 'Trùng Mã điểm đo', key: x.code, info: x.names.join(' • ') })),
        ...(mc.duplicate_phu || []).map(x => ({ kind: 'Trùng Mã phụ', key: x.ma_phu, info: x.names.join(' • ') })),
      ];
      head.innerHTML = '<tr><th class="p-2.5">Loại trùng</th><th>Mã bị trùng</th><th>Các trạm đang dùng chung</th></tr>';
      body.innerHTML = dups.map(x => `<tr class="hover:bg-slate-50"><td class="p-2.5 font-bold text-rose-700">${x.kind}</td><td class="font-mono font-semibold">${x.key}</td><td>${x.info}</td></tr>`).join('') || '<tr><td colspan="3" class="p-5 text-center text-emerald-700 font-semibold">Không có mã điểm đo hay mã phụ nào bị trùng!</td></tr>';
    } else {
      head.innerHTML = '<tr><th class="p-2.5">Mã điểm đo</th><th>Lý do bỏ qua</th><th>Ngày đánh dấu</th><th class="text-right">Thao tác</th></tr>';
      body.innerHTML = (mc.ignored_codes || []).map(x => `<tr class="hover:bg-slate-50"><td class="p-2.5 font-mono font-semibold">${x.ma_diem_do}</td><td>${x.reason || ''}</td><td class="num">${fmtDt(x.updated_at)}</td><td class="text-right"><button onclick="unignoreAuditCode('${esc(x.ma_diem_do)}')" class="px-2 py-0.5 rounded bg-rose-50 border border-rose-200 text-rose-700 cursor-pointer" data-tip="Bỏ qua cảnh báo đối soát cho mã điểm đo này trong danh sách kiểm toán.">Bỏ đánh dấu</button></td></tr>`).join('') || '<tr><td colspan="4" class="p-5 text-center text-slate-400">Chưa có mã nào được tạm bỏ qua</td></tr>';
    }
  } else if (opsSubTab === 'diff') {
    const df = opsDiffData || { new_items: [], renamed_items: [] };
    head.innerHTML = '<tr><th class="p-2.5">Phân loại</th><th>Mã điểm đo</th><th>Tên trong Master</th><th>Tên mới trên Doxa2</th><th>Địa chỉ Doxa2</th></tr>';
    const rows = [
      ...(df.new_items || []).map(x => ({ kind: 'Công tơ mới trên Doxa2', cls: 'bg-emerald-100 text-emerald-800', ma: x.ma_diem_do, tm: 'Chưa có', td: x.ten_doxa, addr: x.dia_chi })),
      ...(df.renamed_items || []).map(x => ({ kind: 'Khác tên Doxa2', cls: 'bg-amber-100 text-amber-800', ma: x.ma_diem_do, tm: x.ten_master, td: x.ten_doxa, addr: x.dia_chi })),
    ];
    body.innerHTML = rows.map(x => `<tr class="hover:bg-slate-50"><td class="p-2.5"><span class="px-2 py-0.5 rounded text-[11px] font-bold ${x.cls}">${x.kind}</span></td><td class="font-mono font-semibold text-[#164397] cursor-pointer hover:underline" onclick="jumpToMasterCode('${esc(x.ma)}')">${x.ma}</td><td>${x.tm}</td><td class="font-semibold">${x.td}</td><td class="text-slate-500">${x.addr || '—'}</td></tr>`).join('') || '<tr><td colspan="5" class="p-5 text-center text-slate-400">Danh mục Master đang khớp 100% với Doxa2.</td></tr>';
  } else if (opsSubTab === 'failures') {
    const bd = opsOverviewData.failure_breakdown || [];
    bar.classList.remove('hidden');
    bar.classList.add('flex');
    bar.innerHTML = `<div class="flex flex-wrap items-center gap-2">${bd.map(b => `<span class="px-2 py-0.5 rounded bg-amber-50 border border-amber-200 text-amber-800 font-semibold">${b.reason}: <b class="num">${b.count}</b></span>`).join('') || '<span class="text-emerald-700 font-semibold">Không có lỗi chờ bù</span>'}</div><button onclick="retrySyncFailures()" class="px-3 py-1 rounded bg-[#F58220] hover:bg-orange-600 text-white font-semibold cursor-pointer" data-tip="Thử kéo lại ngay toàn bộ các công tơ đang nằm trong hàng đợi lỗi mạng (sync_failures).">Tải bù công tơ lỗi ngay</button>`;
    head.innerHTML = '<tr><th class="p-2.5">Trạng thái</th><th>Mã điểm đo</th><th>Loại dữ liệu</th><th>Khoảng ngày</th><th class="text-right">Số lần thử</th><th>Chi tiết lỗi</th></tr>';
    body.innerHTML = (opsFailuresData.items || []).map(x => `<tr class="hover:bg-slate-50"><td class="p-2.5">${x.status === 'pending' ? badge('Cảnh báo') : badge('Tốt')}</td><td class="font-mono font-semibold text-[#164397]">${x.ma_diem_do}</td><td>${x.stream_type}</td><td class="num">${fmtDt(x.start_date)} → ${fmtDt(x.end_date)}</td><td class="text-right num">${x.attempts}</td><td class="text-[11px] text-rose-700">${x.error_msg || '—'}</td></tr>`).join('') || '<tr><td colspan="6" class="p-6 text-center text-slate-400">Không có công tơ lỗi nào — đồng bộ sạch 100%</td></tr>';
  } else if (opsSubTab === 'runs') {
    const runs = opsOverviewData.sync_runs || [];
    head.innerHTML = '<tr><th class="p-2.5">ID</th><th>Chế độ</th><th>Khoảng ngày</th><th>Bắt đầu</th><th>Kết thúc</th><th>Trạng thái</th><th class="text-right">Số điểm đo</th><th>Ghi chú</th></tr>';
    body.innerHTML = runs.map(r => `<tr class="hover:bg-slate-50"><td class="p-2.5 num font-mono">#${r.id}</td><td class="font-semibold">${r.mode}</td><td class="num">${fmtDt(r.start_date)} → ${fmtDt(r.end_date)}</td><td class="num text-[11px]">${fmtDt(r.started_at)}</td><td class="num text-[11px]">${r.finished_at ? fmtDt(r.finished_at) : '—'}</td><td>${r.status === 'completed' || r.status === 'success' ? badge('Tốt') : badge(r.status)}</td><td class="text-right num font-bold">${r.total_points ?? '—'}</td><td class="text-[11px] text-rose-700">${r.error_msg || '—'}</td></tr>`).join('') || '<tr><td colspan="8" class="p-6 text-center text-slate-400">Chưa có lịch sử chạy đồng bộ</td></tr>';
  } else if (opsSubTab === 'logs') {
    const actorMap = { ui_admin: 'Quản trị viên', scheduler: 'Lịch tự động', sync_job: 'Tác vụ đồng bộ' };
    const actMap = {
      CSPK_TBA_ACTION: 'Cập nhật xử lý tụ bù', UPDATE_MASTER_TBA: 'Sửa thông tin TBA',
      CREATE_MASTER_TBA: 'Thêm mới TBA', DELETE_MASTER_TBA: 'Xóa TBA',
      SYNC_COMPLETE: 'Hoàn tất đồng bộ', RECOMPUTE_FROM_BRONZE: 'Tính lại từ kho gốc',
      UPDATE_SCHEDULER: 'Cập nhật lịch tự động', DB_BACKUP: 'Sao lưu CSDL', DB_RESTORE: 'Khôi phục CSDL',
      SYSTEM_SELF_CHECK: 'Kiểm tra hệ thống', AUDIT_IGNORE_CODE: 'Tạm bỏ qua cảnh báo',
    };
    const fmtDetail = (raw) => {
      if (!raw) return '—';
      try {
        const o = JSON.parse(raw);
        return Object.entries(o).map(([k, v]) => `${k}: ${v}`).join(' • ');
      } catch { return raw; }
    };
    head.innerHTML = '<tr><th class="p-2.5">Thời gian</th><th>Người / Tác vụ</th><th>Thao tác</th><th>Đối tượng</th><th>Chi tiết thay đổi</th></tr>';
    body.innerHTML = (opsLogsData.items || []).map(l => `<tr class="hover:bg-slate-50"><td class="p-2.5 num text-[11px] text-slate-500 whitespace-nowrap">${fmtDt(l.created_at)}</td><td class="font-semibold text-slate-700">${actorMap[l.actor] || l.actor}</td><td class="text-[11px] text-[#164397] font-bold">${actMap[l.action] || l.action}</td><td class="font-mono text-[11px]">${l.target_id || '—'}</td><td class="text-[11px] text-slate-600 whitespace-normal">${fmtDetail(l.details_json)}</td></tr>`).join('') || '<tr><td colspan="5" class="p-4 text-center text-slate-400">Chưa có nhật ký thay đổi</td></tr>';
  }
}

async function runSelfCheck(btn) {
  const strip = document.getElementById('selfCheckStrip');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Đang kiểm tra 5 điểm...'; }
  try {
    const res = await fetch('/api/data-ops/self-check', { method: 'POST' }).then(r => r.json());
    if (strip) {
      strip.classList.remove('hidden');
      strip.innerHTML = (res.checks || []).map(c => `
        <div class="p-2 rounded-lg border ${c.ok ? 'bg-emerald-50 border-emerald-200 text-emerald-900' : 'bg-rose-50 border-rose-200 text-rose-900'}">
          <div class="font-bold flex items-center justify-between"><span>${c.ok ? '✅' : '❌'} ${c.name}</span><span class="num text-[10px]">${c.latency_ms}ms</span></div>
          <div class="text-[10px] opacity-85 mt-0.5 truncate" title="${c.detail}">${c.detail}</div>
        </div>`).join('');
    }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '🩺 Kiểm tra Sức khỏe Hệ thống'; }
  }
}

async function abortActiveSync() {
  await fetch('/api/sync/abort', { method: 'POST' });
  alert('Đã gửi lệnh dừng an toàn! Hệ thống sẽ dừng ngay sau khi ghi xong đợt hiện tại.');
}

async function startTargetedSync(mode) {
  const start_date = document.getElementById('syncRangeStart')?.value || document.getElementById('startDate').value;
  const end_date = document.getElementById('syncRangeEnd')?.value || document.getElementById('endDate').value;
  const payload = { start_date, end_date };
  if (mode === 'meter') {
    const c = (document.getElementById('syncSingleCode')?.value || '').trim();
    if (!c) return alert('Vui lòng nhập Mã điểm đo cần kéo dữ liệu.');
    payload.ma_diem_do = c;
  } else if (mode === 'xt') {
    const x = (document.getElementById('syncSingleXt')?.value || '').trim();
    if (!x) return alert('Vui lòng nhập tên Xuất tuyến (VD: 476/AMY).');
    payload.xt = x;
  }
  const res = await fetch('/api/warehouse/sync-range', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
  if (!res.ok) { const e = await res.json(); return alert(e.detail); }
  document.getElementById('progressBarWrap').classList.remove('hidden');
  pollSync();
}

async function quickSyncSingleCode(code) {
  const e = document.getElementById('endDate').value;
  const s = document.getElementById('startDate').value;
  const res = await fetch('/api/warehouse/sync-range', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ start_date: s, end_date: e, ma_diem_do: code }) });
  if (!res.ok) { const err = await res.json(); return alert(err.detail); }
  document.getElementById('progressBarWrap').classList.remove('hidden');
  pollSync();
}

async function startAutoGapFill() {
  const gaps = opsOverviewData?.gap_dates || [];
  if (!gaps.length) return alert('Không có ngày nào bị thiếu dữ liệu trong 45 ngày gần nhất!');
  if (!confirm(`Phát hiện ${gaps.length} ngày thiếu/hụt dữ liệu. Bạn muốn tự động tải bù ngay?`)) return;
  const s = gaps[0], e = gaps[gaps.length - 1];
  const res = await fetch('/api/warehouse/sync-range', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ start_date: s, end_date: e, auto_fill_gaps: true }) });
  if (!res.ok) { const err = await res.json(); return alert(err.detail); }
  document.getElementById('progressBarWrap').classList.remove('hidden');
  pollSync();
}

async function createBackupNow(btn) {
  if (btn) { btn.disabled = true; btn.textContent = 'Đang sao lưu...'; }
  try {
    await fetch('/api/data-ops/backup', { method: 'POST' });
    await loadSyncOpsPanel();
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '+ Sao lưu ngay'; }
  }
}

async function restoreBackupNow(filename) {
  if (!confirm(`Xác nhận khôi phục CSDL từ bản sao lưu "${filename}"?\n(Hệ thống sẽ tự tạo thêm 1 bản dự phòng trước khi khôi phục)`)) return;
  const res = await fetch('/api/data-ops/restore', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ filename }) });
  if (!res.ok) { const e = await res.json(); return alert(e.detail || 'Lỗi khôi phục'); }
  alert('Đã khôi phục CSDL thành công! Đang tải lại số liệu.');
  await loadWarehouseData();
  loadSyncOpsPanel();
}

async function ignoreAuditCode(code) {
  const reason = prompt(`Nhập lý do tạm bỏ qua cảnh báo cho mã ${code} (VD: Trạm tạm ngừng / Đang sửa chữa):`, 'Tạm ngừng vận hành');
  if (reason === null) return;
  await fetch('/api/data-ops/audit-ignore', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ma_diem_do: code, reason }) });
  loadSyncOpsPanel();
}

async function unignoreAuditCode(code) {
  await fetch(`/api/data-ops/audit-ignore/${encodeURIComponent(code)}`, { method: 'DELETE' });
  loadSyncOpsPanel();
}

function copyTelemetryZalo(btn) {
  if (!opsOverviewData) return;
  const dg = opsOverviewData.digest || {};
  const dead = (opsOverviewData.quality?.dead_meters || []).slice(0, 10);
  const anom = (opsOverviewData.quality?.integrity_anomalies || []).slice(0, 5);
  const lines = [
    `[PHIẾU KIỂM TRA ĐO XA] Ngày số liệu: ${fmtDt(dg.latest_date)}`,
    `• Tỷ lệ đủ mẫu: ${dg.avg_completeness}% | DSPM: ${dg.latest_dspm_cnt}/${dg.active_master_count} | RF: ${dg.latest_rf_cnt}`,
    dead.length ? `• Công tơ mất tín hiệu ≥3 ngày (${dg.dead_count} trạm):` : '• Tín hiệu công tơ: Đầy đủ 100%',
    ...dead.map(x => `  - ${x.ten_tba} (${x.ma_diem_do}, XT ${x.xt || '—'}): mất ${x.days_missing} ngày (cuối: ${x.last_date})`),
    anom.length ? `• Nghi sai lệch số liệu (${anom.length} trạm):` : null,
    ...anom.map(x => `  - ${x.ten_tba} (${x.ma_diem_do}): ${x.kind} — ${x.detail}`),
  ].filter(Boolean).join('\n');
  navigator.clipboard.writeText(lines).then(() => {
    if (btn) {
      const old = btn.textContent;
      btn.textContent = '✓ Đã chép Phiếu Zalo';
      setTimeout(() => { btn.textContent = old; }, 2000);
    }
  });
}

async function recomputeFromBronze() {
  const s = document.getElementById('startDate').value;
  const e = document.getElementById('endDate').value;
  if (!confirm(`Tính lại toàn bộ dữ liệu ngày & điểm sức khỏe kỳ ${fmtDt(s)} → ${fmtDt(e)} trực tiếp từ kho dữ liệu gốc đã lưu (tự động sao lưu trước khi chạy)?`)) return;
  const d = await fetch('/api/warehouse/recompute', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ start_date: s, end_date: e }) }).then(r => r.json());
  alert(d.recomputed ? `Tính lại thành công ${d.daily_rows} bản ghi Trạm biến áp & ${d.feeder_daily_rows} bản ghi Xuất tuyến từ kho dữ liệu gốc!` : (d.message || 'Chưa có dữ liệu gốc trong kho.'));
  await loadWarehouseData();
  loadSyncOpsPanel();
}

async function retrySyncFailures() {
  const res = await fetch('/api/warehouse/retry-failures', { method: 'POST' });
  if (!res.ok) { const e = await res.json(); return alert(e.detail); }
  document.getElementById('progressBarWrap').classList.remove('hidden');
  pollSync();
}

async function saveSchedulerConfig() {
  const enabled = document.getElementById('schedEnabled').checked;
  const [hh, mm] = (document.getElementById('schedTime').value || '06:00').split(':').map(n => parseInt(n, 10) || 0);
  const res = await fetch('/api/scheduler/config', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled, hour: hh, minute: mm }) }).then(r => r.json());
  alert(`Đã lưu lịch tự động: ${res.enabled ? 'BẬT' : 'TẮT'} lúc ${String(res.hour).padStart(2, '0')}:${String(res.minute).padStart(2, '0')} hằng ngày!`);
  loadSyncOpsPanel();
}

let selectedMasterIds = new Set();
let masterReqSeq = 0;

let allMasterCache = null;

async function loadMasterTba(forceRefresh = true) {
  if (!forceRefresh && allMasterCache) {
    renderMasterTable();
    return;
  }
  const reqId = ++masterReqSeq;
  const pi = document.getElementById('mPageInfo');
  if (pi && !allMasterCache) pi.textContent = 'Đang tải dữ liệu...';
  const d = await fetch('/api/master/tba').then(r => r.json());
  if (reqId !== masterReqSeq) return;
  allMasterCache = d.items || [];
  masterItems = allMasterCache;
  const c = d.counts || {};
  document.getElementById('m-total').textContent = c.total ?? 0;
  document.getElementById('m-new').textContent = c.auto_new ?? 0;
  document.getElementById('m-miss').textContent = c.missing_info ?? 0;
  if (document.getElementById('m-empty')) document.getElementById('m-empty').textContent = c.empty_code ?? 0;
  const afEl = document.getElementById('mAuditFilter');
  if (afEl) {
    const prevAf = afEl.value;
    afEl.innerHTML = `
      <option value="">Kiểm toán: Tất cả (${c.total ?? 0})</option>
      <option value="missing">1. Thiếu XT / Sđm (${c.missing_info ?? 0})</option>
      <option value="empty_code">2. Trống Mã ĐĐ (${c.empty_code ?? 0})</option>
      <option value="name_diff">3. Sai khác Tên TBA (${c.audit_name ?? 0})</option>
      <option value="sdm_xt_diff">4. Sai khác Sđm / XT (${c.audit_sdm_xt ?? 0})</option>
      <option value="tai_san_diff">5. Sai phân loại Tài sản (${c.audit_tai_san ?? 0})</option>
      <option value="not_in_evn">6. Không còn trên Doxa2 (${c.not_in_evn ?? 0})</option>`;
    afEl.value = prevAf;
  }
  document.getElementById('m-inact').textContent = c.inactive_on_evn ?? 0;
  const nb = document.getElementById('navMasterNewBadge');
  nb.textContent = c.auto_new ?? 0;
  nb.classList.toggle('hidden', !(c.auto_new > 0));
  const xtOpts = (d.xt_options || []).map(x => `<option value="${x}">`).join('');
  document.getElementById('xtDatalist').innerHTML = xtOpts;
  const mXtEl = document.getElementById('mFilterXt');
  if (mXtEl) {
    const prevXt = mXtEl.value;
    mXtEl.innerHTML = '<option value="">Tất cả Xuất tuyến</option>' + (d.xt_options || []).map(x => `<option value="${x}">${x}</option>`).join('');
    mXtEl.value = prevXt;
  }
  document.getElementById('sdmDatalist').innerHTML = (d.sdm_options || []).map(x => `<option value="${x}">`).join('');
  updateBulkBarState();
  renderMasterTable();
}

function updateBulkBarState() {
  const bar = document.getElementById('masterBulkBar');
  const cntEl = document.getElementById('mSelCount');
  if (!bar) return;
  bar.classList.toggle('hidden', selectedMasterIds.size === 0);
  if (cntEl) cntEl.textContent = selectedMasterIds.size;
}

function toggleMasterRowSelect(id, checked) {
  if (checked) selectedMasterIds.add(id);
  else selectedMasterIds.delete(id);
  updateBulkBarState();
}

function toggleSelectAllMaster(masterCb) {
  const checked = masterCb.checked;
  const rows = window._lastMasterFiltered || masterItems;
  const slice = rows.slice((mPage - 1) * mPageSize, mPage * mPageSize);
  slice.forEach(r => { if (checked) selectedMasterIds.add(r.id); else selectedMasterIds.delete(r.id); });
  updateBulkBarState();
  renderMasterTable();
}

function clearMasterSelection() {
  selectedMasterIds.clear();
  const cb = document.getElementById('mSelectAll');
  if (cb) cb.checked = false;
  updateBulkBarState();
  renderMasterTable();
}

function renderMasterTable() {
  const st = document.getElementById('mFilterStatus')?.value || '';
  const ts = document.getElementById('mFilterTs')?.value || '';
  const xt = document.getElementById('mFilterXt')?.value || '';
  const af = document.getElementById('mAuditFilter')?.value || '';
  const q = document.getElementById('mSearch').value;
  const base = (allMasterCache || masterItems).filter(r => {
    if (st && r.status !== st) return false;
    if (ts && r.tai_san !== ts) return false;
    if (xt && r.xt !== xt) return false;
    if (af === 'missing' && (r.tai_san === 'Đầu nguồn' || (r.xt && r.sdm))) return false;
    if (af === 'empty_code' && (r.ma_diem_do || '').trim()) return false;
    if (af === 'name_diff' && !r.name_mismatch) return false;
    if (af === 'sdm_xt_diff' && !r.audit_sdm_xt) return false;
    if (af === 'tai_san_diff' && !r.tai_san_mismatch) return false;
    if (af === 'not_in_evn' && !r.is_not_in_evn) return false;
    return true;
  });
  const parsed = typeof parseSmartQuery === 'function' ? parseSmartQuery(q) : null;
  const rows = parsed
    ? base.filter(r => matchSmartRow(r, parsed))
    : base.filter(r => !q || `${r.ma_diem_do} ${r.ten_tba} ${r.evn_ten || ''} ${r.ma_phu} ${r.xt}`.toLowerCase().includes(q.toLowerCase()));
  window._lastMasterFiltered = rows;
  if (typeof updateSmartSearchBadge === 'function') updateSmartSearchBadge('mSearch', rows.length, masterItems.length);
  const totalPages = Math.max(1, Math.ceil(rows.length / mPageSize));
  mPage = Math.max(1, Math.min(mPage, totalPages));
  const slice = rows.slice((mPage - 1) * mPageSize, mPage * mPageSize);
  const selAllCb = document.getElementById('mSelectAll');
  if (selAllCb) selAllCb.checked = slice.length > 0 && slice.every(r => selectedMasterIds.has(r.id));
  document.getElementById('mPageInfo').textContent = `Hiển thị ${slice.length}/${rows.length} • Trang ${mPage}/${totalPages}`;
  const statusBadge = (s) => s === 'auto_new' ? '<span class="px-2 py-0.5 rounded bg-blue-50 text-blue-700 border border-blue-200 font-semibold whitespace-nowrap">Mới</span>' : s === 'inactive_on_evn' ? '<span class="px-2 py-0.5 rounded bg-rose-50 text-rose-700 border border-rose-200 font-semibold whitespace-nowrap">Ngừng Doxa2</span>' : '<span class="px-2 py-0.5 rounded bg-emerald-50 text-emerald-700 border border-emerald-200 font-semibold whitespace-nowrap">Chuẩn</span>';
  const esc = (v) => String(v ?? '').replace(/"/g, '&quot;');
  const auditCell = (r) => {
    if (!r.evn_found) return '<td class="pr-2 py-2 text-[11px] text-rose-600 font-semibold whitespace-nowrap">⚠ Không còn trên Doxa2</td>';
    if (r.proposed_label) {
      const cls = r.audit_kind === 'sdm_xt_diff' ? 'bg-rose-50 text-rose-700 border-rose-200' : 'bg-purple-50 text-purple-800 border-purple-200';
      return `<td class="pr-2 py-2 text-[11px] min-w-[190px] max-w-[260px] whitespace-normal"><span class="inline-block px-2 py-0.5 rounded border font-semibold ${cls}">${esc(r.proposed_label)}</span></td>`;
    }
    const sdnlOk = r.sdnl_found ? ` <span class="text-[10px] text-slate-400">• SĐNL ${r.sdnl_sdm ?? '—'}kVA</span>` : '';
    return `<td class="pr-2 py-2 text-[11px] text-emerald-700 font-medium whitespace-nowrap">✓ Khớp chuẩn${sdnlOk}</td>`;
  };
  document.getElementById('masterBody').innerHTML = slice.map(r => `
    <tr class="hover:bg-sky-50/60 ${selectedMasterIds.has(r.id) ? 'bg-blue-50/50' : ''}">
      <td class="p-2.5 text-center"><input type="checkbox" ${selectedMasterIds.has(r.id) ? 'checked' : ''} onchange="toggleMasterRowSelect(${r.id}, this.checked)" /></td>
      <td class="p-2">${statusBadge(r.status)}</td>
      <td class="pr-2 font-mono font-semibold text-[#164397] whitespace-nowrap">${esc(r.ma_diem_do || '—')}</td>
      <td class="pr-2 font-semibold text-slate-800 min-w-[160px]">${esc(r.ten_tba || '—')}</td>
      ${auditCell(r)}
      <td class="pr-2 font-mono text-slate-600 whitespace-nowrap">${esc(r.ma_phu || '—')}</td>
      <td class="pr-2 font-medium whitespace-nowrap">${esc(r.xt || '—')}</td>
      <td class="pr-2 text-slate-600 whitespace-nowrap">${esc(r.tai_san || '—')}</td>
      <td class="pr-2 text-right num font-semibold whitespace-nowrap">${r.sdm ?? '—'}</td>
      <td class="pr-2 text-right num text-slate-600 whitespace-nowrap">${r.hsn ?? 1}</td>
      <td class="text-center pr-2">${r.has_bu_ha ? '<span class="text-emerald-700 font-bold">✓</span>' : '<span class="text-slate-300">—</span>'}</td>
      <td class="py-2 pr-2 text-[11px] text-slate-500 min-w-[180px] max-w-xs whitespace-normal leading-snug">${esc(r.note || '')}</td>
      <td class="p-2 text-center whitespace-nowrap"><button onclick="openMasterModal(${r.id})" class="px-3 py-1 rounded-lg bg-[#164397] hover:bg-blue-800 text-white font-semibold cursor-pointer shadow-sm" data-tip="Mở hộp thoại chỉnh sửa thông số kỹ thuật (Tên, XT, Sđm, HSN, Tài sản) cho TBA này.">Xử lý</button></td>
    </tr>`).join('') || '<tr><td colspan="13" class="p-6 text-center text-slate-400">Không có dữ liệu</td></tr>';
}

async function verifyMasterFlag(id, flag, btn) {
  if (btn) btn.textContent = '...';
  const res = await fetch(`/api/master/tba/${id}/verify`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ flag }),
  });
  if (!res.ok) return alert('Lỗi xác nhận Master TBA');
  await loadMasterTba();
}

async function applyBulkEvnNames() {
  if (!selectedMasterIds.size) return;
  if (!confirm(`Đồng bộ Tên TBA theo EVN Doxa2 cho ${selectedMasterIds.size} trạm đang chọn?`)) return;
  const res = await fetch('/api/master/tba/bulk-evn-names', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ row_ids: Array.from(selectedMasterIds) }),
  });
  if (!res.ok) return alert('Lỗi đồng bộ tên EVN hàng loạt');
  const d = await res.json();
  clearMasterSelection();
  await loadMasterTba();
  if (typeof loadPeriod === 'function') loadPeriod();
  alert(`Đã cập nhật tên theo EVN cho ${d.updated} trạm.`);
}

function openMasterModal(rowId) {
  const m = document.getElementById('masterModal');
  const today = new Date().toISOString().slice(0, 10);
  const recBox = document.getElementById('mmReconcileBox');
  const navGrp = document.getElementById('mmNavGroup');
  const verBtn = document.getElementById('mmVerifyBtn');
  const delBtn = document.getElementById('mmDeleteBtn');
  const histBtn = document.getElementById('mmHistBtn');

  if (rowId === null) {
    window._mmRow = null;
    recBox?.classList.add('hidden');
    navGrp?.classList.add('hidden'); navGrp?.classList.remove('flex');
    verBtn?.classList.add('hidden');
    delBtn?.classList.add('hidden');
    histBtn?.classList.add('hidden');
    document.getElementById('mmTitle').textContent = '+ Thêm mới Trạm Biến Áp thủ công';
    document.getElementById('mmRowId').value = '';
    document.getElementById('mmCode').value = '';
    document.getElementById('mmTen').value = '';
    document.getElementById('mmMaPhu').value = '';
    document.getElementById('mmXt').value = '';
    document.getElementById('mmTaiSan').value = 'Ngành điện';
    document.getElementById('mmSdm').value = '';
    document.getElementById('mmHsn').value = '1';
    document.getElementById('mmEffDate').value = today;
    document.getElementById('mmStatus').value = 'active';
    document.getElementById('mmBuHa').checked = false;
    document.getElementById('mmReason').value = 'Thêm mới TBA thủ công';
    document.getElementById('mmNote').value = '';
  } else {
    const r = masterItems.find(x => x.id === rowId);
    if (!r) return;
    window._mmRow = r;
    document.getElementById('mmTitle').textContent = `Xử lý & Chuẩn hóa: ${r.ten_tba || r.ma_diem_do}`;
    document.getElementById('mmRowId').value = String(r.id);
    document.getElementById('mmCode').value = r.ma_diem_do || '';
    document.getElementById('mmTen').value = r.ten_tba || '';
    document.getElementById('mmMaPhu').value = r.ma_phu || '';
    document.getElementById('mmXt').value = r.xt || '';
    document.getElementById('mmTaiSan').value = r.tai_san || 'Ngành điện';
    document.getElementById('mmSdm').value = r.sdm ?? '';
    document.getElementById('mmHsn').value = r.hsn ?? 1;
    document.getElementById('mmEffDate').value = today;
    document.getElementById('mmStatus').value = r.status || 'active';
    document.getElementById('mmBuHa').checked = !!r.has_bu_ha;
    document.getElementById('mmReason').value = '';
    document.getElementById('mmNote').value = r.note || '';

    delBtn?.classList.remove('hidden');
    histBtn?.classList.toggle('hidden', !r.ma_diem_do);
    verBtn?.classList.toggle('hidden', !r.verify_flag);

    const list = window._lastMasterFiltered || masterItems;
    const idx = list.findIndex(x => x.id === rowId);
    if (idx >= 0 && list.length > 1 && navGrp) {
      window._mmIdx = idx;
      navGrp.classList.remove('hidden'); navGrp.classList.add('flex');
      document.getElementById('mmNavPos').textContent = `${idx + 1}/${list.length}`;
      document.getElementById('mmPrevBtn').disabled = idx <= 0;
      document.getElementById('mmNextBtn').disabled = idx >= list.length - 1;
    } else if (navGrp) {
      navGrp.classList.add('hidden'); navGrp.classList.remove('flex');
    }

    if (recBox) {
      recBox.classList.remove('hidden');
      const sumEl = document.getElementById('mmAuditSummary');
      if (r.proposed_label) sumEl.innerHTML = `<span class="text-rose-700">⚠ ${r.proposed_label}</span>`;
      else if (!r.evn_found) sumEl.innerHTML = '<span class="text-rose-700">⚠ Không còn trên danh mục Doxa2</span>';
      else sumEl.innerHTML = '<span class="text-emerald-700">✓ Dữ liệu đã khớp chuẩn</span>';

      document.getElementById('mmEvnInfo').innerHTML = r.evn_found
        ? `<div><b>${r.evn_ten || '—'}</b></div><div class="text-[11px] text-slate-500 mt-0.5">${r.evn_dia_chi || 'Chưa có địa chỉ'} • HSN Doxa2: <b>${r.evn_hsn ?? '—'}</b>${r.evn_tchat ? ` • Tchat: <b>${r.evn_tchat}</b>` : ''}</div>${r.tai_san_mismatch ? '<div class="text-[11px] text-rose-700 font-bold mt-0.5">⚠ Lệch phân loại Tài sản so với TchatDdo Doxa2</div>' : ''}`
        : '<span class="text-rose-600">Không tìm thấy trên danh mục Doxa2</span>';
      document.getElementById('mmCopyEvnBtn')?.classList.toggle('hidden', !r.evn_found || !r.evn_ten);

      document.getElementById('mmSdnlInfo').innerHTML = r.sdnl_found
        ? `<div><b>${r.sdnl_t_code}</b> • <b>${r.sdnl_sdm ?? '—'} kVA</b> • <b>${r.sdnl_xt}</b></div><div class="text-[11px] text-slate-500 mt-0.5">Tên bản vẽ: ${r.sdnl_ten || '—'}${r.real_s_max > 0 ? ` • Tải thực max: <b>${r.real_s_max} kVA</b>` : ''}</div>`
        : '<span class="text-slate-400">Chưa khớp được trên 10 file SĐNL PDF</span>';
      document.getElementById('mmCopySdnlBtn')?.classList.toggle('hidden', !r.sdnl_found);

      const gEl = document.getElementById('mmGuideBox');
      if (gEl) {
        let g = '';
        if (!r.ma_diem_do && r.merge_code) g = `<b>💡 Hướng dẫn:</b> Trạm trống Mã ĐĐ nhưng đã có mã mới <b>${r.merge_code}</b> từ Doxa2. Nếu mã mới đã đủ thông tin, hãy bấm <b>✕ Xóa trạm</b> (góc dưới trái) để bỏ dòng trống mã bị trùng này, hoặc điền mã rồi lưu.`;
        else if (!r.ma_diem_do) g = `<b>💡 Hướng dẫn:</b> Trạm chưa có Mã ĐĐ Doxa2 nên chưa ghép được số đo. Hãy nhập <b>Mã điểm đo Doxa2</b> rồi bấm <b>✓ Lưu cập nhật</b>, hoặc bấm <b>✕ Xóa trạm</b> nếu là dòng rác/không còn vận hành.`;
        else if (r.is_not_in_evn) g = `<b>💡 Hướng dẫn:</b> Mã <b>${r.ma_diem_do}</b> không còn trên Doxa2 (có thể đã thay công tơ hoặc ngừng vận hành). Chọn Trạng thái <b>Ngừng Doxa2</b> rồi lưu, hoặc bấm <b>✕ Xóa trạm</b> nếu là mã ảo.`;
        else if (r.audit_sdm_xt) g = `<b>💡 Hướng dẫn:</b> Có sai khác <b>Sđm / XT</b>. Nếu <b>SĐNL 10/2026</b> đúng → bấm <b>Chép Sđm &amp; XT ↓</b> rồi bấm <b>✓ Lưu cập nhật (SCD2)</b>. Nếu số liệu Master hiện tại mới đúng → bấm <b>✓ Giữ hiện tại &amp; Tắt cảnh báo</b>.`;
        else if (r.name_mismatch) g = `<b>💡 Hướng dẫn:</b> Tên Master khác với Doxa2. Nếu tên Doxa2 chuẩn hơn → bấm <b>Chép Tên Doxa2 ↓</b> rồi <b>✓ Lưu cập nhật</b>. Nếu muốn giữ tên hiện tại → bấm <b>✓ Giữ hiện tại &amp; Tắt cảnh báo</b>.`;
        else if (r.tai_san_mismatch) g = `<b>💡 Hướng dẫn:</b> Doxa2 ghi <b>Tchat=${r.evn_tchat}</b> khác Phân loại Tài sản hiện tại. Chọn lại <b>Phân loại Tài sản</b> cho khớp (CC = Ngành điện; CD/KH = Khách hàng) rồi bấm <b>✓ Lưu cập nhật</b>.`;
        else if (r.audit_missing) g = `<b>💡 Hướng dẫn:</b> Trạm còn thiếu <b>XT</b> hoặc <b>Sđm</b>. Nếu ô SĐNL bên trên có sẵn thông tin → bấm <b>Chép Sđm &amp; XT ↓</b>, hoặc tự nhập tay rồi bấm <b>✓ Lưu cập nhật (SCD2)</b>.`;
        else g = `<b>💡 Hướng dẫn:</b> Thông tin đã khớp chuẩn. Bạn có thể sửa thông số (chọn Ngày hiệu lực SCD2 nếu thay đổi theo thời gian) rồi bấm <b>✓ Lưu cập nhật (SCD2)</b>.`;
        gEl.innerHTML = g;
      }
    }
  }
  m.classList.remove('hidden');
}

function stepMasterModal(delta) {
  const list = window._lastMasterFiltered || masterItems;
  if (!list.length || window._mmIdx === undefined) return;
  const ni = window._mmIdx + delta;
  if (ni >= 0 && ni < list.length) openMasterModal(list[ni].id);
}

function copyEvnToModal() {
  const r = window._mmRow;
  if (!r) return;
  if (r.evn_clean_name) document.getElementById('mmTen').value = r.evn_clean_name;
  if (r.evn_ma_phu && !document.getElementById('mmMaPhu').value.trim()) document.getElementById('mmMaPhu').value = r.evn_ma_phu;
  document.getElementById('mmReason').value = 'Chuẩn hóa Tên TBA theo EVN Doxa2';
}

function copySdnlToModal() {
  const r = window._mmRow;
  if (!r) return;
  if (r.sdnl_sdm) document.getElementById('mmSdm').value = r.sdnl_sdm;
  if (r.sdnl_xt) document.getElementById('mmXt').value = r.sdnl_xt;
  if (r.sdnl_t_code && !document.getElementById('mmMaPhu').value.trim()) document.getElementById('mmMaPhu').value = r.sdnl_t_code;
  document.getElementById('mmReason').value = 'Chuẩn hóa Sđm & XT theo Sơ đồ nguyên lý 10/2026';
}

async function verifyFromModal() {
  const r = window._mmRow;
  if (!r || !r.verify_flag) return;
  await verifyMasterFlag(r.id, r.verify_flag, document.getElementById('mmVerifyBtn'));
  closeMasterModal();
}

function openHistoryFromModal() {
  const r = window._mmRow;
  if (!r || !r.ma_diem_do) return;
  closeMasterModal();
  openAssetHistoryDrawer(r.ma_diem_do, r.ten_tba);
}

async function deleteFromModal() {
  const r = window._mmRow;
  if (!r) return;
  closeMasterModal();
  await deleteMasterRow(r.id);
}

function closeMasterModal() {
  document.getElementById('masterModal').classList.add('hidden');
}

document.addEventListener('keydown', (ev) => {
  const mm = document.getElementById('masterModal');
  if (!mm || mm.classList.contains('hidden')) return;
  if (ev.key === 'Escape') closeMasterModal();
  else if (ev.key === 'ArrowLeft' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) stepMasterModal(-1);
  else if (ev.key === 'ArrowRight' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) stepMasterModal(1);
});

async function submitMasterModal() {
  const rowId = document.getElementById('mmRowId').value;
  const code = document.getElementById('mmCode').value.trim();
  const ten = document.getElementById('mmTen').value.trim();
  if (!code || !ten) return alert('Vui lòng nhập đầy đủ Mã điểm đo EVN và Tên TBA!');
  const sdmRaw = document.getElementById('mmSdm').value;
  const hsnRaw = document.getElementById('mmHsn').value;
  const payload = {
    ma_diem_do: code,
    ten_tba: ten,
    ma_phu: document.getElementById('mmMaPhu').value.trim(),
    xt: document.getElementById('mmXt').value.trim(),
    tai_san: document.getElementById('mmTaiSan').value,
    sdm: sdmRaw ? parseFloat(sdmRaw) : null,
    hsn: hsnRaw ? parseFloat(hsnRaw) : 1.0,
    has_bu_ha: document.getElementById('mmBuHa').checked,
    status: document.getElementById('mmStatus').value,
    effective_from: document.getElementById('mmEffDate').value || null,
    reason: document.getElementById('mmReason').value.trim() || null,
    note: document.getElementById('mmNote').value.trim() || null,
  };
  const url = rowId ? `/api/master/tba/${rowId}` : '/api/master/tba';
  const method = rowId ? 'PUT' : 'POST';
  const res = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
  if (!res.ok) { const e = await res.json(); return alert(e.detail || 'Lỗi lưu thông tin TBA'); }
  closeMasterModal();
  await loadMasterTba();
  loadSystemStatus();
  if (typeof loadPeriod === 'function') loadPeriod();
}

async function applyBulkMasterUpdate() {
  if (!selectedMasterIds.size) return alert('Chưa tích chọn trạm nào!');
  const xtVal = document.getElementById('bulkXt').value.trim();
  const tsVal = document.getElementById('bulkTs').value;
  const sdmRaw = document.getElementById('bulkSdm').value;
  const buRaw = document.getElementById('bulkBuHa').value;
  const eff = document.getElementById('bulkEffDate').value || null;
  if (!xtVal && !tsVal && !sdmRaw && !buRaw) return alert('Vui lòng chọn ít nhất 1 thông số muốn cập nhật hàng loạt!');
  const res = await fetch('/api/master/tba/bulk-update', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      row_ids: [...selectedMasterIds],
      xt: xtVal || null,
      tai_san: tsVal || null,
      sdm: sdmRaw ? parseFloat(sdmRaw) : null,
      has_bu_ha: buRaw === '' ? null : (buRaw === 'true'),
      effective_from: eff,
      reason: 'Cập nhật hàng loạt trên Web',
    }),
  });
  const d = await res.json();
  if (!res.ok) return alert(d.detail || 'Lỗi cập nhật hàng loạt');
  alert(`Đã cập nhật thành công ${d.updated} TBA và ghi nhận lịch sử SCD Type 2!`);
  clearMasterSelection();
  await loadMasterTba();
  if (typeof loadPeriod === 'function') loadPeriod();
}

async function deleteMasterRow(id) {
  if (!confirm('Xác nhận xóa?')) return;
  await fetch(`/api/master/tba/${id}`, { method: 'DELETE' });
  await loadMasterTba();
  if (typeof loadPeriod === 'function') loadPeriod();
}

async function syncMasterFromEvn(btn) {
  btn.disabled = true; btn.textContent = 'Đang quét Doxa2...';
  try {
    const d = await fetch('/api/master/sync-evn', { method: 'POST' }).then(r => r.json());
    alert(`Đã quét Doxa2!\n• Thêm mới: ${d.added}\n• Ngừng Doxa2: ${d.marked_inactive}\n• Tổng: ${d.total}`);
    await loadMasterTba(); loadSystemStatus();
  } finally { btn.disabled = false; btn.textContent = 'Quét Doxa2 & Tự cập nhật'; }
}
