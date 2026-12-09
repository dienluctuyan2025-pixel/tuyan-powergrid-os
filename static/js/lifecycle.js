/**
 * Tab 8: Comprehensive Transformer (MBA) Lifecycle & Operation History Module
 */

const lifecycleState = {
  data: null,
  search: '',
  assetFilter: 'all',
  statusFilter: 'all',
  sortKey: 'health_score',
  sortAsc: true,
  page: 1,
  pageSize: 40,
  detailCode: null,
  detailData: null,
  timelineFilter: 'all',
};

let _lcSearchTimer = null;

function _lcEsc(str) {
  if (typeof escapeHtml === 'function') return escapeHtml(str);
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

async function loadMbaLifecycle(forceRefresh = false) {
  const wrap = document.getElementById('lifecycleTableWrap');
  const kpiWrap = document.getElementById('lifecycleKpiGrid');
  if (!forceRefresh && lifecycleState.data) {
    renderLifecycleKpis(kpiWrap, lifecycleState.data.summary);
    renderLifecycleTable();
    return;
  }
  if (wrap) wrap.innerHTML = '<div class="p-8 text-center text-slate-500 text-xs">⏳ Đang tổng hợp hồ sơ &amp; lịch sử vận hành toàn bộ MBA trên lưới...</div>';
  try {
    const res = await fetch('/api/mba/lifecycle/overview');
    if (!res.ok) throw new Error('Không tải được dữ liệu hồ sơ MBA');
    lifecycleState.data = await res.json();
    lifecycleState.page = 1;
    renderLifecycleKpis(kpiWrap, lifecycleState.data.summary);
    renderLifecycleTable();
  } catch (err) {
    if (wrap) wrap.innerHTML = `<div class="p-8 text-center text-rose-600 text-xs">❌ ${_lcEsc(err.message || String(err))}</div>`;
  }
}

function renderLifecycleKpis(el, s) {
  if (!el || !s) return;
  el.innerHTML = `
    <div class="bg-white rounded-xl border border-slate-200 p-3.5 shadow-sm">
      <div class="text-[11px] font-semibold text-slate-500">Tổng số MBA đang vận hành</div>
      <div class="text-xl font-extrabold text-[#164397] num mt-1">${s.total_stations}</div>
      <div class="text-[11px] text-slate-500 mt-0.5">Ngành điện: <b>${s.nganh_dien_count}</b> • Khách hàng: <b>${s.khach_hang_count}</b></div>
    </div>
    <div class="bg-white rounded-xl border border-amber-200 p-3.5 shadow-sm">
      <div class="text-[11px] font-semibold text-amber-700">Đang mượn máy Công ty</div>
      <div class="text-xl font-extrabold text-amber-700 num mt-1">${s.loaned_count}</div>
      <div class="text-[11px] text-slate-500 mt-0.5">Máy lắp tạm thay sự cố chờ trả</div>
    </div>
    <div class="bg-white rounded-xl border border-blue-200 p-3.5 shadow-sm">
      <div class="text-[11px] font-semibold text-blue-700">TBA đã từng Hoán đổi / Nâng máy</div>
      <div class="text-xl font-extrabold text-blue-700 num mt-1">${s.swapped_upgraded_count}</div>
      <div class="text-[11px] text-slate-500 mt-0.5">Tổng <b>${s.total_asset_versions}</b> đời máy đã ghi nhận</div>
    </div>
    <div class="bg-white rounded-xl border border-emerald-200 p-3.5 shadow-sm">
      <div class="text-[11px] font-semibold text-emerald-700">Nhật ký Vận hành &amp; Thí nghiệm</div>
      <div class="text-xl font-extrabold text-emerald-700 num mt-1">${s.total_op_logs}</div>
      <div class="text-[11px] text-slate-500 mt-0.5">Sự cố, bảo dưỡng, đo cách điện</div>
    </div>
    <div class="bg-white rounded-xl border border-rose-200 p-3.5 shadow-sm">
      <div class="text-[11px] font-semibold text-rose-700">MBA Nguy cơ cao (&lt;70 điểm)</div>
      <div class="text-xl font-extrabold text-rose-600 num mt-1">${s.high_risk_count}</div>
      <div class="text-[11px] text-slate-500 mt-0.5">Từng mang tải cao hoặc sự cố</div>
    </div>`;
}

function setLifecycleFilters() {
  clearTimeout(_lcSearchTimer);
  _lcSearchTimer = setTimeout(() => {
    lifecycleState.search = (document.getElementById('lcSearchInput')?.value || '').trim().toLowerCase();
    lifecycleState.assetFilter = document.getElementById('lcAssetFilter')?.value || 'all';
    lifecycleState.statusFilter = document.getElementById('lcStatusFilter')?.value || 'all';
    lifecycleState.page = 1;
    renderLifecycleTable();
  }, 100);
}

function setLifecyclePage(p) {
  lifecycleState.page = Math.max(1, p);
  renderLifecycleTable();
}

function setLifecyclePageSize(sz) {
  lifecycleState.pageSize = Number(sz) || 40;
  lifecycleState.page = 1;
  renderLifecycleTable();
}

function sortLifecycleBy(key) {
  if (lifecycleState.sortKey === key) lifecycleState.sortAsc = !lifecycleState.sortAsc;
  else {
    lifecycleState.sortKey = key;
    lifecycleState.sortAsc = key === 'health_score' || key === 'ten_tba';
  }
  renderLifecycleTable();
}

function _healthBadge(score) {
  if (score >= 85) return `<span class="px-2 py-0.5 rounded-full bg-emerald-50 border border-emerald-200 text-emerald-700 font-bold num">${score}/100</span>`;
  if (score >= 70) return `<span class="px-2 py-0.5 rounded-full bg-amber-50 border border-amber-200 text-amber-700 font-bold num">${score}/100</span>`;
  return `<span class="px-2 py-0.5 rounded-full bg-rose-50 border border-rose-200 text-rose-700 font-bold num">${score}/100</span>`;
}

function renderLifecycleTable() {
  const wrap = document.getElementById('lifecycleTableWrap');
  const countEl = document.getElementById('lcCountLabel');
  if (!wrap || !lifecycleState.data) return;

  let rows = [...(lifecycleState.data.items || [])];
  const q = lifecycleState.search;
  if (q) {
    rows = rows.filter(r =>
      (r.ten_tba || '').toLowerCase().includes(q)
      || (r.ma_diem_do || '').toLowerCase().includes(q)
      || (r.xt || '').toLowerCase().includes(q)
      || (r.serial_number || '').toLowerCase().includes(q)
    );
  }
  if (lifecycleState.assetFilter === 'nd') rows = rows.filter(r => !(r.tai_san || '').toLowerCase().includes('khách'));
  else if (lifecycleState.assetFilter === 'kh') rows = rows.filter(r => (r.tai_san || '').toLowerCase().includes('khách'));

  if (lifecycleState.statusFilter === 'loaned') rows = rows.filter(r => r.is_loaned);
  else if (lifecycleState.statusFilter === 'swapped') rows = rows.filter(r => r.version_count > 1);
  else if (lifecycleState.statusFilter === 'high_risk') rows = rows.filter(r => r.health_score < 70);
  else if (lifecycleState.statusFilter === 'has_logs') rows = rows.filter(r => r.op_log_count > 0 || r.remediation_count > 0);
  else if (lifecycleState.statusFilter === 'test_overdue') rows = rows.filter(r => r.test_overdue);
  else if (lifecycleState.statusFilter === 'special') rows = rows.filter(r => !!r.special_flag);

  const k = lifecycleState.sortKey;
  const dir = lifecycleState.sortAsc ? 1 : -1;
  rows.sort((a, b) => {
    const va = a[k] ?? '';
    const vb = b[k] ?? '';
    if (typeof va === 'number' && typeof vb === 'number') return (va - vb) * dir;
    return String(va).localeCompare(String(vb), 'vi') * dir;
  });

  if (countEl) countEl.textContent = `Hiển thị ${rows.length} / ${(lifecycleState.data.items || []).length} MBA`;

  if (!rows.length) {
    wrap.innerHTML = '<div class="p-8 text-center text-slate-500 text-xs">Không có MBA nào khớp bộ lọc đang chọn.</div>';
    return;
  }

  const totalPages = Math.max(1, Math.ceil(rows.length / lifecycleState.pageSize));
  if (lifecycleState.page > totalPages) lifecycleState.page = totalPages;
  const startIdx = (lifecycleState.page - 1) * lifecycleState.pageSize;
  const pageRows = rows.slice(startIdx, startIdx + lifecycleState.pageSize);

  wrap.innerHTML = `
    <div class="overflow-x-auto">
      <table class="w-full text-xs">
        <thead class="bg-slate-50 text-slate-600 border-b border-slate-200 select-none">
          <tr>
            <th onclick="sortLifecycleBy('ten_tba')" class="p-2.5 text-left cursor-pointer hover:text-[#164397]">Trạm biến áp / Xuất tuyến ↕</th>
            <th onclick="sortLifecycleBy('sdm')" class="p-2.5 text-right cursor-pointer hover:text-[#164397]">Công suất / Hệ số nhân ↕</th>
            <th onclick="sortLifecycleBy('version_count')" class="p-2.5 text-center cursor-pointer hover:text-[#164397]">Đời máy &amp; Thời gian chạy ↕</th>
            <th onclick="sortLifecycleBy('hist_peak_pct')" class="p-2.5 text-right cursor-pointer hover:text-[#164397]">Đỉnh Toàn lịch sử ↕</th>
            <th onclick="sortLifecycleBy('days_ge_80')" class="p-2.5 text-center cursor-pointer hover:text-[#164397]">Ngày ≥80% / ≥100% ↕</th>
            <th class="p-2.5 text-left">Sự kiện gần nhất</th>
            <th onclick="sortLifecycleBy('health_score')" class="p-2.5 text-center cursor-pointer hover:text-[#164397]">Sức khỏe ↕</th>
            <th class="p-2.5 text-right">Hồ sơ 360°</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-100">
          ${pageRows.map(r => `
            <tr class="hover:bg-blue-50/40 transition cursor-pointer" onclick="openMbaLifecycleDetail('${_lcEsc(r.ma_diem_do)}')">
              <td class="p-2.5">
                <div class="font-bold text-slate-900 flex items-center gap-1.5 flex-wrap">
                  <span>${_lcEsc(r.ten_tba)}</span>
                  ${r.is_loaned ? `<span class="px-1.5 py-0.5 rounded bg-amber-100 border border-amber-300 text-amber-900 text-[10px] font-bold">🛠️ Mượn${r.loan_source ? ` (${_lcEsc(r.loan_source)})` : ' máy'}</span>` : ''}
                  ${r.special_flag ? `<span class="px-1.5 py-0.5 rounded bg-purple-100 border border-purple-200 text-purple-800 text-[10px] font-bold">${_lcEsc(r.special_flag)}</span>` : ''}
                  ${r.test_overdue ? `<span class="px-1.5 py-0.5 rounded bg-rose-100 border border-rose-200 text-rose-700 text-[10px] font-bold">⏰ Quá hạn TN</span>` : ''}
                  ${r.lat && r.lon ? `<a href="https://www.google.com/maps?q=${r.lat},${r.lon}" target="_blank" onclick="event.stopPropagation()" class="px-1.5 py-0.5 rounded bg-sky-50 border border-sky-200 text-sky-800 text-[10px] font-semibold hover:underline" title="Mở vị trí GPS trên Google Maps">📍 GPS</a>` : ''}
                </div>
                <div class="text-[11px] text-slate-500">${_lcEsc(r.ma_diem_do)} • XT ${_lcEsc(r.xt || '—')} • ${_lcEsc(r.tai_san)}${r.so_cot ? ` • Cột ${_lcEsc(r.so_cot)}` : ''}${r.serial_number ? ` • S/N: ${_lcEsc(r.serial_number)}` : ''}${r.orig_mba_location && r.orig_mba_location !== 'Tại trạm' ? ` • Máy gốc: ${_lcEsc(r.orig_mba_location)}` : ''}</div>
              </td>
              <td class="p-2.5 text-right num">
                <div class="font-bold text-[#164397]">${r.sdm} kVA</div>
                <div class="text-[10px] text-slate-500">Hệ số nhân: ${r.hsn}${r.tap_position ? ` • Nấc ${_lcEsc(r.tap_position)}` : ''}</div>
              </td>
              <td class="p-2.5 text-center">
                <span class="px-2 py-0.5 rounded bg-slate-100 text-slate-800 font-semibold num">${r.version_count} đời</span>
                <div class="text-[10px] text-slate-500 mt-0.5">${r.current_installed_date ? `Từ ${r.current_installed_date} (${r.days_in_service} ngày)` : 'Chưa rõ ngày lắp'}</div>
              </td>
              <td class="p-2.5 text-right num">
                <div class="font-bold ${r.hist_peak_pct >= 100 ? 'text-rose-600' : r.hist_peak_pct >= 80 ? 'text-amber-600' : 'text-slate-800'}">${r.hist_peak_kva} kVA (${r.hist_peak_pct}%)</div>
                <div class="text-[10px] text-slate-500">${r.hist_peak_date ? `${r.hist_peak_date}${r.hist_peak_time ? ` lúc ${r.hist_peak_time}` : ''}` : 'Chưa có đo đếm'}</div>
              </td>
              <td class="p-2.5 text-center num">
                <span class="font-semibold text-amber-700">${r.days_ge_80}</span> / <span class="font-semibold text-rose-600">${r.days_ge_100}</span>
                <div class="text-[10px] text-slate-400">trên ${r.total_stat_days} ngày</div>
              </td>
              <td class="p-2.5 max-w-[230px]">
                <div class="truncate font-medium text-slate-700" title="${_lcEsc(r.last_event_title)}">${_lcEsc(r.last_event_title)}</div>
                <div class="text-[10px] text-slate-500">${r.last_event_date || '—'} • ${r.remediation_count} xử lý • ${r.op_log_count} nhật ký</div>
              </td>
              <td class="p-2.5 text-center">${_healthBadge(r.health_score)}</td>
              <td class="p-2.5 text-right whitespace-nowrap space-x-1">
                <button type="button" onclick="event.stopPropagation(); if(typeof openTbaDrawer==='function') openTbaDrawer('${_lcEsc(r.ma_diem_do)}')" class="px-2 py-1 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-700 text-[11px] font-semibold cursor-pointer" title="Mở biểu đồ &amp; đo đếm 360°">🔍 360°</button>
                <button type="button" onclick="event.stopPropagation(); openMbaLifecycleDetail('${_lcEsc(r.ma_diem_do)}')" class="px-2.5 py-1 rounded-lg bg-[#164397] hover:bg-[#103478] text-white text-[11px] font-semibold cursor-pointer" data-tip="Mở hồ sơ lý lịch chi tiết, các đời máy (SCD Type 2) và nhật ký vận hành/thí nghiệm của MBA.">📜 Lý lịch</button>
              </td>
            </tr>`).join('')}
        </tbody>
      </table>
    </div>
    <div class="px-4 py-2.5 bg-slate-50 border-t border-slate-200 flex flex-wrap items-center justify-between gap-2 text-xs">
      <div class="text-slate-600">Trang <b class="num">${lifecycleState.page}</b> / <b class="num">${totalPages}</b> (hiển thị <b>${startIdx + 1}–${startIdx + pageRows.length}</b> trong <b>${rows.length}</b> MBA)</div>
      <div class="flex items-center gap-2">
        <select onchange="setLifecyclePageSize(this.value)" class="px-2 py-1 rounded border border-slate-300 bg-white text-xs">
          ${[40, 80, 150, 500].map(sz => `<option value="${sz}" ${lifecycleState.pageSize === sz ? 'selected' : ''}>${sz} dòng/trang</option>`).join('')}
        </select>
        <button type="button" onclick="setLifecyclePage(${lifecycleState.page - 1})" ${lifecycleState.page <= 1 ? 'disabled' : ''} class="px-2.5 py-1 rounded border border-slate-300 bg-white hover:bg-slate-100 disabled:opacity-40 cursor-pointer" data-tip="Thực hiện thao tác: ← Trước.">← Trước</button>
        <button type="button" data-tip="Chuyển sang trang tiếp theo của danh sách MBA." onclick="setLifecyclePage(${lifecycleState.page + 1})" ${lifecycleState.page >= totalPages ? 'disabled' : ''} class="px-2.5 py-1 rounded border border-slate-300 bg-white hover:bg-slate-100 disabled:opacity-40 cursor-pointer">Sau →</button>
      </div>
    </div>`;
}

function _ensureLifecycleModal() {
  if (document.getElementById('mbaLifecycleModal')) return;
  const el = document.createElement('div');
  el.id = 'mbaLifecycleModal';
  el.className = 'hidden fixed inset-0 bg-slate-900/55 z-50 flex items-center justify-center p-4';
  el.onclick = function (e) { if (e.target === el) el.classList.add('hidden'); };
  el.innerHTML = `
    <div class="bg-white rounded-2xl border border-slate-200 shadow-2xl max-w-5xl w-full max-h-[92vh] flex flex-col p-5 gap-3 text-xs">
      <div class="flex items-center justify-between border-b pb-3 shrink-0">
        <div>
          <div id="lcModalTitle" class="font-extrabold text-base text-[#164397]">Hồ sơ Lý lịch &amp; Lịch sử Vận hành MBA</div>
          <div id="lcModalSub" class="text-[11px] text-slate-500 mt-0.5"></div>
        </div>
        <div class="flex items-center gap-2">
          <button id="lcModalBtnEmergency" type="button" onclick="if(lifecycleState.detailCode && typeof openLvTransferModal==='function'){ document.getElementById('mbaLifecycleModal').classList.add('hidden'); openLvTransferModal(lifecycleState.detailCode, 'emergency_100'); }" class="px-3 py-1.5 rounded-lg bg-amber-50 hover:bg-amber-100 border border-amber-300 text-amber-900 font-semibold cursor-pointer" data-tip="Chuyển thẳng sang Tab 9 để mô phỏng san tải hạ thế 0.4kV cho TBA này.">🚨 Chuyển tải Sự cố</button>
          <button id="lcModalBtn360" type="button" onclick="if(lifecycleState.detailCode && typeof openTbaDrawer==='function'){ document.getElementById('mbaLifecycleModal').classList.add('hidden'); openTbaDrawer(lifecycleState.detailCode); }" class="px-3 py-1.5 rounded-lg bg-blue-50 hover:bg-blue-100 border border-blue-200 text-[#164397] font-semibold cursor-pointer" data-tip="Mở ngăn kéo Hồ sơ TBA 360° xem biểu đồ phụ tải và thông số vận hành chi tiết.">🔍 Đo đếm 360°</button>
          <button type="button" onclick="document.getElementById('mbaLifecycleModal').classList.add('hidden')" class="px-3 py-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-700 font-semibold cursor-pointer" data-tip="Đóng hộp thoại / bảng hiện tại.">✕ Đóng</button>
        </div>
      </div>
      <div id="lcModalBody" class="overflow-y-auto flex-1 pr-1 space-y-4"></div>
    </div>`;
  document.body.appendChild(el);
}

async function openMbaLifecycleDetail(code) {
  _ensureLifecycleModal();
  document.getElementById('lcModalBtnEmergency')?.classList.remove('hidden');
  document.getElementById('lcModalBtn360')?.classList.remove('hidden');
  lifecycleState.detailCode = code;
  lifecycleState.timelineFilter = 'all';
  const modal = document.getElementById('mbaLifecycleModal');
  const body = document.getElementById('lcModalBody');
  const title = document.getElementById('lcModalTitle');
  const sub = document.getElementById('lcModalSub');
  if (title) title.textContent = `📜 Hồ sơ Lý lịch MBA: ${code}`;
  if (sub) sub.textContent = 'Đang tải toàn bộ lịch sử đời máy, đo đếm và nhật ký vận hành...';
  if (body) body.innerHTML = '<div class="p-8 text-center text-slate-500">⏳ Đang tải...</div>';
  modal.classList.remove('hidden');

  try {
    const res = await fetch(`/api/mba/lifecycle/${encodeURIComponent(code)}`);
    if (!res.ok) throw new Error('Không tải được hồ sơ chi tiết MBA');
    lifecycleState.detailData = await res.json();
    renderLifecycleDetailBody();
  } catch (err) {
    if (body) body.innerHTML = `<div class="p-8 text-center text-rose-600">❌ ${_lcEsc(err.message || String(err))}</div>`;
  }
}

function setLifecycleTimelineFilter(group) {
  lifecycleState.timelineFilter = group;
  renderLifecycleDetailBody();
}

function renderLifecycleDetailBody() {
  const d = lifecycleState.detailData;
  const body = document.getElementById('lcModalBody');
  const title = document.getElementById('lcModalTitle');
  const sub = document.getElementById('lcModalSub');
  if (!d || !body) return;

  const st = d.station;
  const sp = d.specs || {};
  const gis = d.gis || {};
  const ss = d.stats_summary;
  const links = d.partner_links || [];
  const todayStr = new Date().toISOString().slice(0, 10);

  if (title) {
    title.innerHTML = `📜 ${_lcEsc(st.ten_tba || st.ma_diem_do)} ${st.is_loaned ? '<span class="ml-2 px-2 py-0.5 rounded bg-amber-100 border border-amber-300 text-amber-900 text-[11px]">🛠️ Đang mượn máy Công ty</span>' : ''}`;
  }
  if (sub) {
    sub.textContent = `Mã điểm đo: ${st.ma_diem_do} • Xuất tuyến: ${st.xt || '—'} • Tài sản: ${st.tai_san || '—'} • Công suất: ${st.sdm} kVA • Hệ số nhân: ${st.hsn}`;
  }

  const ba = d.before_after_swap;
  const baHtml = ba ? `
    <div class="bg-emerald-50 border border-emerald-200 rounded-xl p-3">
      <div class="font-bold text-emerald-900 mb-1">⚖️ Đối chiếu Hiệu quả Trước ↔ Sau lần thay máy ngày ${ba.swap_date} (${ba.old_sdm} → ${ba.new_sdm} kVA)</div>
      <div class="grid grid-cols-2 gap-3 text-[11px]">
        <div>• Trước thay (${ba.before_days} ngày): Trung bình <b>${ba.before_avg_pct ?? '—'}%</b> • Đỉnh <b>${ba.before_peak_pct ?? '—'}%</b></div>
        <div>• Sau thay (${ba.after_days} ngày): Trung bình <b>${ba.after_avg_pct ?? '—'}%</b> • Đỉnh <b>${ba.after_peak_pct ?? '—'}%</b></div>
      </div>
    </div>` : '';

  const tl = (d.timeline || []).filter(item => lifecycleState.timelineFilter === 'all' || item.source_group === lifecycleState.timelineFilter);

  const badgeStyle = (g) => {
    if (g === 'asset') return 'bg-blue-100 text-blue-800 border-blue-200';
    if (g === 'remediation') return 'bg-emerald-100 text-emerald-800 border-emerald-200';
    if (g === 'operation') return 'bg-amber-100 text-amber-900 border-amber-200';
    return 'bg-slate-100 text-slate-700 border-slate-200';
  };

  body.innerHTML = `
    <div class="grid grid-cols-2 md:grid-cols-4 gap-2.5">
      <div class="bg-slate-50 border border-slate-200 rounded-xl p-2.5">
        <div class="text-[11px] text-slate-500">Chỉ số Sức khỏe MBA</div>
        <div class="mt-1">${_healthBadge(ss.health_score)}</div>
        <div class="text-[10px] text-slate-500 mt-1">Số chế tạo: <b>${_lcEsc(st.serial_number || 'Chưa ghi nhận')}</b></div>
      </div>
      <div class="bg-slate-50 border border-slate-200 rounded-xl p-2.5">
        <div class="text-[11px] text-slate-500">Đỉnh Toàn lịch sử</div>
        <div class="font-extrabold text-sm text-[#164397] num mt-0.5">${ss.hist_peak_kva} kVA (${ss.hist_peak_pct}%)</div>
        <div class="text-[10px] text-slate-500">${ss.hist_peak_date ? `${ss.hist_peak_date} ${ss.hist_peak_time}` : '—'}</div>
      </div>
      <div class="bg-slate-50 border border-slate-200 rounded-xl p-2.5">
        <div class="text-[11px] text-slate-500">Tần suất Mang tải cao</div>
        <div class="font-extrabold text-sm text-amber-700 num mt-0.5">${ss.days_ge_80} ngày ≥80% • ${ss.days_ge_100} ngày ≥100%</div>
        <div class="text-[10px] text-slate-500">Đỉnh 30 ngày gần nhất: <b>${ss.peak_30d_pct}%</b></div>
      </div>
      <div class="bg-slate-50 border border-slate-200 rounded-xl p-2.5">
        <div class="text-[11px] text-slate-500">Thông số Vận hành gần nhất</div>
        <div class="font-bold text-slate-800 mt-0.5">Nấc phân áp: ${_lcEsc(st.tap_position || '—')}</div>
        <div class="text-[10px] text-slate-500">Hãng/Năm SX: ${_lcEsc(st.manufacturer_year || '—')}</div>
      </div>
    </div>

    ${baHtml}

    ${gis.lat && gis.lon ? `
    <div class="border border-sky-200 rounded-xl p-3 bg-sky-50/40 space-y-1.5">
      <div class="flex items-center justify-between gap-2">
        <div class="font-bold text-sky-900">🛰️ Thông tin Hiện trường &amp; GIS (TTHT)</div>
        <a href="https://www.google.com/maps?q=${gis.lat},${gis.lon}" target="_blank" class="px-2.5 py-1 rounded-lg bg-sky-600 hover:bg-sky-700 text-white text-[11px] font-bold">🗺️ Mở Google Maps (${gis.lat.toFixed(5)}, ${gis.lon.toFixed(5)})</a>
      </div>
      <div class="grid grid-cols-1 md:grid-cols-3 gap-2 text-[11px] text-slate-700">
        <div>• Đường dây / Nhánh: <b>${_lcEsc(gis.ten_duongday || '—')}</b></div>
        <div>• Số cột: <b>${_lcEsc(gis.so_cot || '—')}</b> (${_lcEsc(gis.loai_cot || '—')}, cao ${_lcEsc(gis.chieu_cao || '—')}m)</div>
        <div>• Mã trạm TTHT: <b>${_lcEsc(gis.ttht_ma_tram || '—')}</b> (${gis.tram_type === 'SPRIVATE' ? 'Chuyên dùng' : 'Công cộng'})</div>
      </div>
      ${(gis.thiet_bi && gis.thiet_bi.length) ? `<div class="flex flex-wrap gap-1 pt-1">${gis.thiet_bi.map(eq => `<span class="px-1.5 py-0.5 rounded bg-white border border-sky-200 text-sky-900 text-[10px] font-semibold">${_lcEsc(eq)}</span>`).join('')}</div>` : ''}
    </div>` : ''}

    ${links.length ? `
    <div class="border border-amber-200 rounded-xl p-3 bg-amber-50/40 space-y-1.5">
      <div class="font-bold text-amber-900">🔗 Liên kết Đối ứng 2 chiều (Mượn máy / Hoán đổi liên quan)</div>
      <div class="space-y-1 text-[11px]">
        ${links.map(lk => {
          const otherCode = lk.ma_diem_do === st.ma_diem_do ? lk.partner_code : lk.ma_diem_do;
          return `<div class="flex items-center justify-between gap-2 bg-white px-2.5 py-1.5 rounded-lg border border-amber-100">
            <div><b>${_lcEsc(lk.event_date)}</b> • <span class="text-[#164397] font-semibold">${_lcEsc(lk.ten_tba || lk.ma_diem_do)}</span>: ${_lcEsc(lk.title)}${lk.loan_source ? ` <i>(${_lcEsc(lk.loan_source)})</i>` : ''}</div>
            ${otherCode && otherCode.startsWith('PC') ? `<button type="button" onclick="openMbaLifecycleDetail('${_lcEsc(otherCode)}')" class="px-2 py-0.5 rounded bg-blue-50 text-[#164397] font-semibold shrink-0 cursor-pointer" data-tip="Mở hồ sơ lý lịch chi tiết, các đời máy (SCD Type 2) và nhật ký vận hành/thí nghiệm của MBA.">Mở trạm đối ứng →</button>` : ''}
          </div>`;
        }).join('')}
      </div>
    </div>` : ''}

    <details class="border border-slate-200 rounded-xl overflow-hidden" open>
      <summary class="bg-slate-50 px-3 py-2 font-bold text-slate-800 border-b cursor-pointer select-none">🪪 Hồ sơ Lý lịch Kỹ thuật, Phụ kiện &amp; Hạn Thí nghiệm định kỳ</summary>
      <div class="p-3 bg-white space-y-2.5">
        <div class="grid grid-cols-2 md:grid-cols-4 gap-2">
          <div><label class="block text-[10px] text-slate-500">Số chế tạo (S/N)</label><input id="spSerial" type="text" value="${_lcEsc(sp.serial_number || '')}" class="w-full px-2 py-1 rounded border border-slate-300 text-xs"></div>
          <div><label class="block text-[10px] text-slate-500">Mã Tài sản cố định (TSCĐ)</label><input id="spTscd" type="text" value="${_lcEsc(sp.asset_code_tscd || '')}" class="w-full px-2 py-1 rounded border border-slate-300 text-xs"></div>
          <div><label class="block text-[10px] text-slate-500">Hãng sản xuất</label><input id="spMfg" type="text" value="${_lcEsc(sp.manufacturer || '')}" placeholder="THIBIDI / EMC..." class="w-full px-2 py-1 rounded border border-slate-300 text-xs"></div>
          <div><label class="block text-[10px] text-slate-500">Năm SX / Năm ĐTXD</label><input id="spYear" type="text" value="${_lcEsc(sp.mfg_year || '')}" placeholder="VD: 2024" class="w-full px-2 py-1 rounded border border-slate-300 text-xs"></div>
          <div>
            <label class="block text-[10px] text-slate-500">Trạng thái máy tại trạm</label>
            <select id="spStatus" class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs font-semibold">
              <option value="normal" ${(sp.mba_status || 'normal') === 'normal' ? 'selected' : ''}>✅ Máy gốc đang vận hành</option>
              <option value="loaned" ${sp.mba_status === 'loaned' ? 'selected' : ''}>🛠️ Đang lắp máy mượn</option>
              <option value="repairing" ${sp.mba_status === 'repairing' ? 'selected' : ''}>🔧 Máy gốc đang sửa chữa</option>
            </select>
          </div>
          <div><label class="block text-[10px] text-slate-500">Nguồn máy mượn (nếu có)</label><input id="spLoanSrc" type="text" value="${_lcEsc(sp.loan_source || '')}" placeholder="Công ty / ĐXU / Trạm..." class="w-full px-2 py-1 rounded border border-slate-300 text-xs"></div>
          <div>
            <label class="block text-[10px] text-slate-500">Vị trí máy gốc của trạm</label>
            <select id="spOrigLoc" class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs">
              ${['Tại trạm', 'Xí nghiệp sửa chữa (SCL)', 'Sân cơ quan / Kho ĐL', 'Cho trạm khác mượn'].map(loc => `<option value="${loc}" ${(sp.orig_mba_location || 'Tại trạm') === loc ? 'selected' : ''}>${loc}</option>`).join('')}
            </select>
          </div>
          <div>
            <label class="block text-[10px] text-slate-500">Cờ đặc thù</label>
            <select id="spSpecial" class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs">
              ${['', 'Mặt trời', 'Bán trung thế', 'Cô lập', 'Thanh lý', 'Chưa tiếp nhận bàn giao'].map(fl => `<option value="${fl}" ${(sp.special_flag || '') === fl ? 'selected' : ''}>${fl || '— Bình thường —'}</option>`).join('')}
            </select>
          </div>
          <div><label class="block text-[10px] text-slate-500">Tỷ số Biến dòng (TI)</label><input id="spTi" type="text" value="${_lcEsc(sp.ti_ratio || '')}" placeholder="VD: 300/5" class="w-full px-2 py-1 rounded border border-slate-300 text-xs"></div>
          <div><label class="block text-[10px] text-slate-500">MCCB / ACB tổng (A)</label><input id="spMccb" type="number" value="${sp.mccb_amp ?? ''}" placeholder="A" class="w-full px-2 py-1 rounded border border-slate-300 text-xs"></div>
          <div><label class="block text-[10px] text-slate-500">Tụ bù hạ thế (kVAr) / Tiếp địa (Ω)</label><div class="flex gap-1"><input id="spCap" type="number" step="0.1" value="${sp.cap_kvar ?? ''}" placeholder="kVAr" class="w-1/2 px-1.5 py-1 rounded border border-slate-300 text-xs"><input id="spGround" type="number" step="0.1" value="${sp.ground_ohm ?? ''}" placeholder="Ω" class="w-1/2 px-1.5 py-1 rounded border border-slate-300 text-xs"></div></div>
          <div><label class="block text-[10px] text-slate-500">Nấc phân áp</label><input id="spTap" type="text" value="${_lcEsc(sp.tap_position || '')}" placeholder="VD: 3/5" class="w-full px-2 py-1 rounded border border-slate-300 text-xs"></div>
          <div><label class="block text-[10px] text-slate-500">Ngày Thí nghiệm định kỳ gần nhất</label><input id="spLastTest" type="date" value="${_lcEsc(sp.last_test_date || '')}" class="w-full px-2 py-1 rounded border border-slate-300 text-xs"></div>
          <div><label class="block text-[10px] text-slate-500">Chu kỳ Thí nghiệm (tháng)</label><input id="spCycle" type="number" value="${sp.test_cycle_months ?? 36}" class="w-full px-2 py-1 rounded border border-slate-300 text-xs"></div>
          <div><label class="block text-[10px] text-slate-500">Ngày Bảo dưỡng gần nhất</label><input id="spLastMaint" type="date" value="${_lcEsc(sp.last_maint_date || '')}" class="w-full px-2 py-1 rounded border border-slate-300 text-xs"></div>
          <div class="flex items-end"><button type="button" onclick="saveMbaAssetSpecs()" class="w-full px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-bold cursor-pointer" data-tip="Thực hiện thao tác: 💾 Lưu Lý lịch MBA.">💾 Lưu Lý lịch MBA</button></div>
        </div>
      </div>
    </details>

    <div class="border border-slate-200 rounded-xl overflow-hidden">
      <div class="bg-slate-50 px-3 py-2 font-bold text-slate-800 border-b">🔄 Lịch sử các Đời máy đã lắp tại Trạm (${(d.asset_versions || []).length} giai đoạn)</div>
      <div class="overflow-x-auto">
        <table class="w-full text-[11px]">
          <thead class="bg-slate-50 text-slate-500 border-b">
            <tr>
              <th class="p-2 text-left">Công suất / Hệ số nhân</th>
              <th class="p-2 text-left">Thời gian vận hành</th>
              <th class="p-2 text-right">Đỉnh giai đoạn</th>
              <th class="p-2 text-left">Lý do thay đổi</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            ${(d.asset_versions || []).map(v => `
              <tr>
                <td class="p-2 font-bold text-[#164397] num">${v.sdm} kVA (HSN ${v.hsn})</td>
                <td class="p-2">${v.effective_from} → ${v.effective_to || '<b class="text-emerald-700">Hiện tại</b>'} (${v.days_active} ngày)</td>
                <td class="p-2 text-right num font-semibold">${v.peak_kva} kVA (${v.peak_pct}%)</td>
                <td class="p-2 text-slate-700">${_lcEsc(v.reason || '—')}</td>
              </tr>`).join('')}
          </tbody>
        </table>
      </div>
    </div>

    <div class="border border-blue-200 rounded-xl p-3 bg-blue-50/40 space-y-2.5">
      <div class="font-bold text-[#164397]">➕ Ghi Nhật ký Vận hành / Thí nghiệm / Bảo dưỡng / Sự cố mới</div>
      <div class="grid grid-cols-2 md:grid-cols-4 gap-2">
        <div>
          <label class="block text-[10px] text-slate-600 mb-0.5">Loại sự kiện</label>
          <select id="lcLogType" class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs font-semibold">
            <option value="bao_duong">🔧 Bảo dưỡng / Vệ sinh / Siết lèo</option>
            <option value="thi_nghiem">🧪 Thí nghiệm định kỳ / Đo cách điện</option>
            <option value="su_co">🚨 Sự cố MBA / Thiết bị</option>
            <option value="cap_nhat_ti">🔌 Thay Biến dòng (TI) / Công tơ</option>
            <option value="khac">📝 Ghi nhận vận hành khác</option>
          </select>
        </div>
        <div>
          <label class="block text-[10px] text-slate-600 mb-0.5">Ngày thực hiện</label>
          <input id="lcLogDate" type="date" value="${todayStr}" class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs">
        </div>
        <div>
          <label class="block text-[10px] text-slate-600 mb-0.5">Giờ (tùy chọn)</label>
          <input id="lcLogTime" type="time" class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs">
        </div>
        <div>
          <label class="block text-[10px] text-slate-600 mb-0.5">Tổ / Người thực hiện</label>
          <input id="lcLogExecutor" type="text" placeholder="VD: Tổ QLVH 1" class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs">
        </div>
      </div>
      <div class="grid grid-cols-1 md:grid-cols-5 gap-2">
        <div class="md:col-span-2">
          <label class="block text-[10px] text-slate-600 mb-0.5">Tiêu đề sự kiện <span class="text-rose-600">*</span></label>
          <input id="lcLogTitle" type="text" placeholder="VD: Đo cách điện định kỳ, nhiệt độ dầu bình thường" class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs">
        </div>
        <div>
          <label class="block text-[10px] text-slate-600 mb-0.5">Số chế tạo MBA</label>
          <input id="lcLogSerial" type="text" value="${_lcEsc(st.serial_number || '')}" placeholder="S/N máy" class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs">
        </div>
        <div>
          <label class="block text-[10px] text-slate-600 mb-0.5">Nấc phân áp</label>
          <input id="lcLogTap" type="text" value="${_lcEsc(st.tap_position || '')}" placeholder="VD: 3/5" class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs">
        </div>
        <div>
          <label class="block text-[10px] text-slate-600 mb-0.5">Nhiệt độ dầu (°C) / Cách điện (MΩ)</label>
          <div class="flex gap-1">
            <input id="lcLogTemp" type="number" step="0.1" placeholder="°C" class="w-1/2 px-1.5 py-1 rounded border border-slate-300 bg-white text-xs">
            <input id="lcLogMohm" type="number" step="1" placeholder="MΩ" class="w-1/2 px-1.5 py-1 rounded border border-slate-300 bg-white text-xs">
          </div>
        </div>
      </div>
      <div class="grid grid-cols-2 md:grid-cols-4 gap-2">
        <div><label class="block text-[10px] text-slate-600 mb-0.5">Trạm đối ứng (nếu hoán đổi/mượn)</label><input id="lcLogPartner" type="text" placeholder="VD: PC08... hoặc T.637" class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs"></div>
        <div><label class="block text-[10px] text-slate-600 mb-0.5">Nguồn máy mượn</label><input id="lcLogLoanSrc" type="text" placeholder="Công ty / ĐXU / Trạm khác..." class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs"></div>
        <div><label class="block text-[10px] text-slate-600 mb-0.5">Vị trí máy gốc tháo ra</label><input id="lcLogOrigLoc" type="text" placeholder="Xí nghiệp SCL / Sân cơ quan..." class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs"></div>
        <div><label class="block text-[10px] text-slate-600 mb-0.5">Nguyên nhân sự cố/tháo máy</label><input id="lcLogCause" type="text" placeholder="Chảy dầu / TNĐK không đạt..." class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs"></div>
      </div>
      <div class="flex gap-2 items-center">
        <input id="lcLogDesc" type="text" placeholder="Mô tả chi tiết kết quả kiểm tra, hạng mục đã xử lý..." class="flex-1 px-2.5 py-1.5 rounded border border-slate-300 bg-white text-xs">
        <button type="button" onclick="submitMbaOperationLog()" class="px-3.5 py-1.5 rounded-lg bg-[#164397] hover:bg-[#103478] text-white font-bold cursor-pointer shrink-0" data-tip="Thực hiện thao tác: 💾 Lưu Nhật ký.">💾 Lưu Nhật ký</button>
      </div>
    </div>

    <div class="space-y-2">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="font-bold text-slate-800">🕒 Dòng thời gian Hợp nhất Toàn vòng đời (${tl.length} sự kiện)</div>
        <div class="flex flex-wrap gap-1 text-[11px]">
          ${[
            ['all', 'Tất cả'],
            ['asset', 'Đời máy MBA'],
            ['operation', 'Nhật ký vận hành'],
            ['remediation', 'Báo Tổ & Xử lý'],
            ['audit', 'Hệ thống'],
          ].map(([k, lbl]) => `
            <button type="button" onclick="setLifecycleTimelineFilter('${k}')" class="px-2 py-0.5 rounded-md font-semibold cursor-pointer ${lifecycleState.timelineFilter === k ? 'bg-[#164397] text-white' : 'bg-slate-100 text-slate-700'}" data-tip="Thực hiện chức năng của nút này.">${lbl}</button>
          `).join('')}
        </div>
      </div>
      <div class="space-y-2 max-h-[300px] overflow-y-auto pr-1">
        ${tl.length ? tl.map(item => `
          <div class="border border-slate-200 rounded-xl p-2.5 bg-white flex items-start justify-between gap-3">
            <div class="space-y-0.5 min-w-0">
              <div class="flex items-center gap-2 flex-wrap">
                <span class="px-1.5 py-0.5 rounded border text-[10px] font-bold ${badgeStyle(item.source_group)}">${_lcEsc(item.badge)}</span>
                <span class="font-bold text-slate-900 num">${_lcEsc(item.date)}${item.time ? ` ${_lcEsc(item.time)}` : ''}</span>
                <span class="font-bold text-[#164397]">${_lcEsc(item.title)}</span>
              </div>
              ${item.detail ? `<div class="text-slate-700">${_lcEsc(item.detail)}</div>` : ''}
              ${item.meta ? `<div class="text-[10px] text-slate-500">${_lcEsc(item.meta)}</div>` : ''}
            </div>
            ${item.log_id ? `<button type="button" onclick="deleteMbaOperationLog(${item.log_id})" class="px-2 py-0.5 rounded bg-rose-50 hover:bg-rose-100 text-rose-700 text-[10px] font-semibold cursor-pointer shrink-0" data-tip="Thực hiện thao tác: 🗑️ Xóa.">🗑️ Xóa</button>` : ''}
          </div>
        `).join('') : '<div class="p-4 text-center text-slate-500">Chưa có sự kiện nào trong nhóm đang lọc.</div>'}
      </div>
    </div>`;
}

async function submitMbaOperationLog() {
  const code = lifecycleState.detailCode;
  if (!code) return;
  const title = (document.getElementById('lcLogTitle')?.value || '').trim();
  const eventDate = document.getElementById('lcLogDate')?.value || '';
  if (!title || !eventDate) return alert('Vui lòng nhập Ngày thực hiện và Tiêu đề sự kiện.');

  const tempVal = document.getElementById('lcLogTemp')?.value;
  const mohmVal = document.getElementById('lcLogMohm')?.value;
  const payload = {
    event_date: eventDate,
    event_time: document.getElementById('lcLogTime')?.value || '',
    event_type: document.getElementById('lcLogType')?.value || 'khac',
    title,
    description: document.getElementById('lcLogDesc')?.value || '',
    oil_temp_c: tempVal !== '' ? Number(tempVal) : null,
    insulation_mohm: mohmVal !== '' ? Number(mohmVal) : null,
    tap_position: document.getElementById('lcLogTap')?.value || '',
    serial_number: document.getElementById('lcLogSerial')?.value || '',
    executor: document.getElementById('lcLogExecutor')?.value || '',
    partner_code: document.getElementById('lcLogPartner')?.value || '',
    loan_source: document.getElementById('lcLogLoanSrc')?.value || '',
    orig_mba_location: document.getElementById('lcLogOrigLoc')?.value || '',
    root_cause: document.getElementById('lcLogCause')?.value || '',
  };
  const res = await fetch(`/api/mba/lifecycle/${encodeURIComponent(code)}/logs`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) return alert('❌ ' + (data.detail || 'Lỗi lưu nhật ký'));
  await openMbaLifecycleDetail(code);
  loadMbaLifecycle();
}

async function deleteMbaOperationLog(logId) {
  if (!confirm('Xóa dòng nhật ký vận hành này?')) return;
  const res = await fetch(`/api/mba/lifecycle/logs/${logId}`, { method: 'DELETE' });
  if (!res.ok) return alert('Không xóa được nhật ký');
  if (lifecycleState.detailCode) await openMbaLifecycleDetail(lifecycleState.detailCode);
  loadMbaLifecycle(true);
}

async function saveMbaAssetSpecs() {
  const code = lifecycleState.detailCode;
  if (!code) return;
  const mccb = document.getElementById('spMccb')?.value;
  const cap = document.getElementById('spCap')?.value;
  const gnd = document.getElementById('spGround')?.value;
  const payload = {
    serial_number: document.getElementById('spSerial')?.value || '',
    asset_code_tscd: document.getElementById('spTscd')?.value || '',
    manufacturer: document.getElementById('spMfg')?.value || '',
    mfg_year: document.getElementById('spYear')?.value || '',
    mba_status: document.getElementById('spStatus')?.value || 'normal',
    loan_source: document.getElementById('spLoanSrc')?.value || '',
    orig_mba_location: document.getElementById('spOrigLoc')?.value || 'Tại trạm',
    special_flag: document.getElementById('spSpecial')?.value || '',
    ti_ratio: document.getElementById('spTi')?.value || '',
    mccb_amp: mccb !== '' ? Number(mccb) : null,
    cap_kvar: cap !== '' ? Number(cap) : null,
    ground_ohm: gnd !== '' ? Number(gnd) : null,
    tap_position: document.getElementById('spTap')?.value || '',
    last_test_date: document.getElementById('spLastTest')?.value || '',
    test_cycle_months: Number(document.getElementById('spCycle')?.value || 36),
    last_maint_date: document.getElementById('spLastMaint')?.value || '',
  };
  const res = await fetch(`/api/mba/lifecycle/${encodeURIComponent(code)}/specs`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) return alert('❌ Không lưu được Lý lịch MBA');
  alert('✅ Đã lưu Hồ sơ Lý lịch Kỹ thuật MBA!');
  await openMbaLifecycleDetail(code);
  loadMbaLifecycle(true);
}

const _sheetPreviewState = { data: null, group: 'loan_repair' };

async function openSheetNotesPreviewModal() {
  _ensureLifecycleModal();
  const modal = document.getElementById('mbaLifecycleModal');
  const title = document.getElementById('lcModalTitle');
  const sub = document.getElementById('lcModalSub');
  const body = document.getElementById('lcModalBody');
  if (title) title.textContent = '📋 Xem trước & Duyệt Dữ liệu Cột "Ghi chú" (Sheet DU LIEU TBA)';
  if (sub) sub.textContent = 'Chế độ xem trước an toàn (chưa ghi vào hệ thống). Chỉ các dòng bạn tick chọn mới được lưu.';
  if (body) body.innerHTML = '<div class="p-8 text-center text-slate-500">⏳ Đang đọc và bóc tách cột Ghi chú từ Google Sheet...</div>';
  modal.classList.remove('hidden');

  try {
    const res = await fetch('/api/mba/lifecycle/preview-sheet-notes');
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Không đọc được cột Ghi chú');
    _sheetPreviewState.data = data;
    _sheetPreviewState.group = 'loan_repair';
    renderSheetNotesPreview();
  } catch (err) {
    if (body) body.innerHTML = `<div class="p-8 text-center text-rose-600">❌ ${_lcEsc(err.message || String(err))}</div>`;
  }
}

function setSheetPreviewGroup(g) {
  _sheetPreviewState.group = g;
  renderSheetNotesPreview();
}

function toggleAllSheetPreviewGroup(checked) {
  const items = (_sheetPreviewState.data?.items || []).filter(x => x.group === _sheetPreviewState.group);
  items.forEach(x => { x.selected = checked && x.matched; });
  renderSheetNotesPreview();
}

function renderSheetNotesPreview() {
  const d = _sheetPreviewState.data;
  const body = document.getElementById('lcModalBody');
  if (!d || !body) return;
  const c = d.counts || {};
  const tabs = [
    ['loan_repair', `🛠️ Mượn máy / Sửa XN (${c.loan_repair || 0})`],
    ['swap', `🔄 Hoán đổi (${c.swap || 0})`],
    ['dtxd_ncs', `🏗️ ĐTXD / NCS (${c.dtxd_ncs || 0})`],
    ['special_status', `🏷️ Đặc thù (${c.special_status || 0})`],
    ['date_only', `📅 Ngày đóng điện (${c.date_only || 0})`],
    ['unmatched_code', `⚠️ Không khớp mã (${c.unmatched_code || 0})`],
  ];
  const rows = (d.items || []).filter(x => x.group === _sheetPreviewState.group);
  const totalSelected = (d.items || []).filter(x => x.selected).length;

  body.innerHTML = `
    <div class="flex flex-wrap gap-1.5 border-b pb-2">
      ${tabs.map(([k, lbl]) => `
        <button type="button" onclick="setSheetPreviewGroup('${k}')" class="px-2.5 py-1 rounded-lg text-[11px] font-semibold cursor-pointer ${_sheetPreviewState.group === k ? 'bg-[#164397] text-white' : 'bg-slate-100 text-slate-700'}" data-tip="Lọc nhóm ghi chú đọc được từ Google Sheet TỔNG HỢP (thay máy / sự cố / bảo dưỡng).">${lbl}</button>
      `).join('')}
    </div>
    <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
      <div class="flex gap-2">
        <button type="button" onclick="toggleAllSheetPreviewGroup(true)" class="px-2.5 py-1 rounded bg-slate-100 hover:bg-slate-200 font-semibold cursor-pointer" data-tip="Thực hiện thao tác: ☑️ Chọn hết nhóm này.">☑️ Chọn hết nhóm này</button>
        <button type="button" onclick="toggleAllSheetPreviewGroup(false)" class="px-2.5 py-1 rounded bg-slate-100 hover:bg-slate-200 font-semibold cursor-pointer" data-tip="Thực hiện thao tác: ☐ Bỏ chọn nhóm này.">☐ Bỏ chọn nhóm này</button>
      </div>
      <div class="font-semibold text-[#164397]">Tổng đang chọn toàn bảng: <b>${totalSelected}</b> / ${d.total} dòng</div>
    </div>
    <div class="overflow-x-auto max-h-[420px] border rounded-xl">
      <table class="w-full text-[11px]">
        <thead class="bg-slate-50 text-slate-600 border-b sticky top-0">
          <tr>
            <th class="p-2 text-center">Chọn</th>
            <th class="p-2 text-left">Trạm biến áp</th>
            <th class="p-2 text-left">Ngày sự kiện</th>
            <th class="p-2 text-left">Bóc tách (Đối ứng / kVA / Nguồn / Nguyên nhân)</th>
            <th class="p-2 text-left">Nội dung Ghi chú gốc</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-100">
          ${rows.map(r => {
            const gIdx = d.items.indexOf(r);
            return `<tr class="${r.already_exists ? 'bg-emerald-50/40' : !r.matched ? 'bg-rose-50/40' : ''}">
              <td class="p-2 text-center"><input type="checkbox" ${r.selected ? 'checked' : ''} ${!r.matched ? 'disabled' : ''} onchange="_sheetPreviewState.data.items[${gIdx}].selected = this.checked; renderSheetNotesPreview();"></td>
              <td class="p-2"><div class="font-bold text-slate-900">${_lcEsc(r.ten_tba || '—')}</div><div class="text-[10px] text-slate-500">${_lcEsc(r.ma_diem_do || 'Thiếu mã')}${r.already_exists ? ' • <b class="text-emerald-700">Đã có</b>' : ''}</div></td>
              <td class="p-2"><input type="date" value="${_lcEsc(r.event_date)}" onchange="_sheetPreviewState.data.items[${gIdx}].event_date = this.value" class="px-1.5 py-0.5 border rounded text-[11px]"></td>
              <td class="p-2 space-y-0.5">
                ${r.partner_code ? `<div>Đối ứng: <b>${_lcEsc(r.partner_code)}</b></div>` : ''}
                ${r.old_sdm && r.new_sdm ? `<div>CS: <b>${r.old_sdm} → ${r.new_sdm} kVA</b></div>` : ''}
                ${r.loan_source ? `<div>Nguồn mượn: <b class="text-amber-700">${_lcEsc(r.loan_source)}</b></div>` : ''}
                ${r.orig_mba_location ? `<div>Máy gốc: <b>${_lcEsc(r.orig_mba_location)}</b></div>` : ''}
                ${r.root_cause ? `<div>Nguyên nhân: <b class="text-rose-700">${_lcEsc(r.root_cause)}</b></div>` : ''}
                ${r.special_flag ? `<div>Cờ: <b class="text-purple-700">${_lcEsc(r.special_flag)}</b></div>` : ''}
              </td>
              <td class="p-2 text-slate-700 max-w-xs">${_lcEsc(r.title)}</td>
            </tr>`;
          }).join('')}
        </tbody>
      </table>
    </div>
    <div class="flex items-center justify-end gap-2 pt-2 border-t">
      <button type="button" onclick="document.getElementById('mbaLifecycleModal').classList.add('hidden')" class="px-3 py-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 font-semibold cursor-pointer" data-tip="Đóng hộp thoại / bảng hiện tại.">Đóng</button>
      <button id="commitSheetBtn" type="button" onclick="commitSelectedSheetNotes()" class="px-4 py-1.5 rounded-lg bg-teal-700 hover:bg-teal-800 text-white font-bold cursor-pointer" data-tip="Thực hiện thao tác: ✅ Lưu dòng đã duyệt.">✅ Lưu ${totalSelected} dòng đã duyệt</button>
    </div>`;
}

async function commitSelectedSheetNotes() {
  const chosen = (_sheetPreviewState.data?.items || []).filter(x => x.selected && x.matched);
  if (!chosen.length) return alert('Chưa có dòng nào được chọn để lưu.');
  const btn = document.getElementById('commitSheetBtn');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Đang lưu...'; }
  try {
    const res = await fetch('/api/mba/lifecycle/commit-sheet-notes', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items: chosen }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Lỗi lưu nhật ký');
    document.getElementById('mbaLifecycleModal')?.classList.add('hidden');
    alert(`✅ Đã lưu thành công ${data.inserted_logs} dòng nhật ký và cập nhật ${data.updated_specs} hồ sơ trạng thái máy!`);
    await loadMbaLifecycle(true);
  } catch (err) {
    alert('❌ ' + (err.message || err));
  } finally {
    if (btn) { btn.disabled = false; }
  }
}

const _COMPANION_URL = 'http://127.0.0.1:18120';

async function _probeCompanionBridge() {
  if (!['localhost', '127.0.0.1'].includes(window.location.hostname) && !window._pgBridgeUp) {
    return null;
  }
  const ctrl = new AbortController();
  const tid = setTimeout(() => ctrl.abort(), 500);
  try {
    const res = await fetch(`${_COMPANION_URL}/ping`, { signal: ctrl.signal });
    clearTimeout(tid);
    if (res.ok) return await res.json();
  } catch (_) {
    clearTimeout(tid);
  }
  return null;
}

async function openTthtSyncModal() {
  _ensureLifecycleModal();
  document.getElementById('lcModalBtnEmergency')?.classList.add('hidden');
  document.getElementById('lcModalBtn360')?.classList.add('hidden');
  const modal = document.getElementById('mbaLifecycleModal');
  const title = document.getElementById('lcModalTitle');
  const sub = document.getElementById('lcModalSub');
  const body = document.getElementById('lcModalBody');
  if (title) title.textContent = '🛰️ Kết nối & Đồng bộ Tự động Lưới GIS (ttht.cpc.vn) & Doxa2';
  if (sub) sub.textContent = 'Tự động đăng nhập 2FA, đồng bộ Doxa2 + TTHT đa máy (Local Companion Bridge hoặc Cloud Relay về Máy chính).';
  if (body) body.innerHTML = '<div class="p-8 text-center text-slate-500">⏳ Đang kiểm tra kết nối TTHT, Companion Bridge &amp; Cloud Relay...</div>';
  modal.classList.remove('hidden');

  const [stRes, compInfo, cloudRes] = await Promise.all([
    fetch('/api/ttht/status').then(r => r.ok ? r.json() : null).catch(() => null),
    _probeCompanionBridge(),
    fetch('/api/cloud/sync-status').then(r => r.ok ? r.json() : null).catch(() => null),
  ]);
  const st = stRes || { has_cookie: false, expired: true, user: {}, last_sync: '', gis_count: 0, line_count: 0 };
  window._tthtCompanionOk = Boolean(compInfo?.ok);

  const statusBadge = st.has_cookie && !st.expired
    ? `<span class="px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-800 font-bold">🟢 Đang kết nối (${_lcEsc(st.user?.username || 'TTHT')} • ${_lcEsc(st.user?.madviqly || 'PC08EE')})</span>`
    : `<span class="px-2 py-0.5 rounded-full bg-slate-100 text-slate-700 font-bold">⚪ Phiên OTP 24h đã hết hạn — dùng bình thường kho ${st.gis_count || 0} trạm GIS</span>`;

  const isConnected = Boolean(st.has_cookie && !st.expired);
  const isCloudHost = !['localhost', '127.0.0.1'].includes(window.location.hostname);
  const hb = cloudRes?.worker_heartbeat || {};
  const lastJob = cloudRes?.job || {};

  let bridgeBanner = '';
  if (compInfo?.ok || !isCloudHost) {
    const modeTag = compInfo?.ok
      ? `<span class="px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-800 font-bold">🟢 Companion Bridge Sẵn sàng (${_lcEsc(compInfo.host || 'Local')})</span>`
      : `<span class="px-2 py-0.5 rounded-full bg-blue-100 text-[#164397] font-bold">🟢 Đang chạy Local Server</span>`;
    bridgeBanner = `<div class="bg-emerald-50/90 border-2 border-emerald-300 rounded-xl p-3.5 space-y-2.5 text-[11px]">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="space-y-1">
          <div>${modeTag}</div>
          <div class="text-slate-700 font-medium"><b>Cầm tay chỉ việc:</b> 1️⃣ Bấm nút bên phải để bật ngay trang <b>ttht.cpc.vn</b> → 2️⃣ Đăng nhập SSO/2FA xong cửa sổ tự đóng → 3️⃣ Web <b>tự động đồng bộ dữ liệu</b> lên Cloud luôn!</div>
        </div>
        <button id="tthtAutoLoginBtn" type="button" onclick="autoLoginTthtAction()" class="px-4 py-2 rounded-lg bg-emerald-700 hover:bg-emerald-800 text-white font-bold cursor-pointer whitespace-nowrap shadow-sm">🔐 Bấm Mở trang TTHT &amp; Tự Đồng bộ</button>
      </div>
      <div id="tthtCompanionJobBox" class="text-[11px] font-semibold text-[#164397] hidden"></div>
    </div>`;
  } else {
    const workerTag = hb.online
      ? `<span class="px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-800 font-bold">🟢 Máy chính (${_lcEsc(hb.host || 'PC')}) đang Online • ${_lcEsc(hb.updated_at || '')}</span>`
      : `<span class="px-2 py-0.5 rounded-full bg-slate-200 text-slate-700 font-bold">⚪ Chưa thấy Máy chính báo Online</span>`;
    bridgeBanner = `<div class="bg-blue-50/80 border border-blue-200 rounded-xl p-3 space-y-2 text-[11px] text-slate-700">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="space-y-1">
          <div><b>📡 Chế độ Đồng bộ Từ xa (Cloud Relay):</b> ${workerTag}</div>
          <div class="text-slate-600">Từ bất kỳ máy tính/điện thoại nào, bạn có thể gửi lệnh để Máy chính có VPN tự kéo Doxa2 &amp; TTHT và đẩy lên Cloud.</div>
        </div>
        <button id="tthtRemoteSyncBtn" type="button" onclick="requestRemoteCloudSync('all')" class="px-3.5 py-2 rounded-lg bg-[#164397] hover:bg-[#103478] text-white font-bold cursor-pointer whitespace-nowrap">📡 Đồng bộ Doxa2 + TTHT Từ xa</button>
      </div>
      <div id="tthtRemoteJobBox" class="rounded bg-white border border-blue-200 px-2.5 py-1.5 text-[11px] ${lastJob?.status ? '' : 'hidden'}">
        <b>Trạng thái lệnh gần nhất:</b> [${_lcEsc(lastJob?.status || '')}] ${_lcEsc(lastJob?.message || '')} (${_lcEsc(lastJob?.updated_at || '')})
      </div>
      <div class="text-[10px] text-slate-500">Mẹo: Nếu máy hiện tại có VPN EVNCPC, chỉ cần chạy 1 lần file <code>cai_dat_companion.bat</code> để đăng nhập 2FA TTHT trực tiếp ngay trên trình duyệt này.</div>
    </div>`;
  }

  body.innerHTML = `
    <div class="space-y-3">
      <div class="bg-slate-50 border border-slate-200 rounded-xl p-3.5 flex flex-wrap items-center justify-between gap-2">
        <div class="space-y-1">
          <div class="flex items-center gap-2">
            <span>Trạng thái phiên TTHT: ${statusBadge}</span>
            ${isConnected ? `<button type="button" onclick="document.getElementById('tthtAdminAuthBox')?.classList.toggle('hidden')" class="text-[10px] text-slate-400 hover:text-slate-600 underline cursor-pointer">Đổi phiên</button>` : ''}
          </div>
          <div class="text-[11px] text-slate-600">Đã đồng bộ trong kho: <b>${st.gis_count}</b> trạm có tọa độ GPS • <b>${st.line_count}</b> đường dây/nhánh rẽ${st.last_sync ? ` • Lần cuối: <b>${_lcEsc(st.last_sync)}</b>` : ''}</div>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          ${(compInfo?.ok || !isCloudHost) ? (isConnected
            ? `<button id="tthtRunAllBtn" type="button" onclick="runTthtGridSync('all')" class="px-4 py-2 rounded-lg bg-[#164397] hover:bg-[#103478] text-white font-bold cursor-pointer">⚡ Đồng bộ Doxa2 + TTHT → Cloud</button>`
            : `<button id="tthtRunAllBtn" type="button" onclick="runTthtGridSync('doxa2')" class="px-3.5 py-2 rounded-lg bg-[#164397] hover:bg-[#103478] text-white font-bold cursor-pointer">⚡ Đồng bộ riêng Doxa2 → Cloud</button>`
          ) : ''}
        </div>
      </div>

      ${bridgeBanner}

      <details id="tthtAdminAuthBox" class="border border-slate-200 rounded-xl bg-white p-3 text-[11px] text-slate-700">
        <summary class="cursor-pointer font-semibold text-slate-500">⚙️ Tùy chọn dự phòng: Dán Cookie TTHT thủ công (nếu không dùng cửa sổ tự động)</summary>
        <div class="mt-2.5 space-y-2">
          <textarea id="tthtCookieInput" rows="2" placeholder="Dán chuỗi Cookie (_cpc=...; ttht_keycookies=...) vào đây..." class="w-full p-2 rounded-lg border border-slate-300 bg-white font-mono text-[11px]"></textarea>
          <div class="flex items-center justify-end">
            <button id="tthtSaveCookieBtn" type="button" onclick="saveTthtCookieAction()" class="px-3.5 py-1.5 rounded-lg bg-[#164397] hover:bg-[#103478] text-white font-bold cursor-pointer">🔑 Lưu &amp; Kiểm tra Cookie</button>
          </div>
        </div>
      </details>
    </div>`;
}

async function autoLoginTthtAction() {
  const btn = document.getElementById('tthtAutoLoginBtn');
  const jobBox = document.getElementById('tthtCompanionJobBox');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Đang mở cửa sổ ttht.cpc.vn... (hãy đăng nhập xong)'; }
  if (jobBox) { jobBox.classList.remove('hidden'); jobBox.textContent = '1️⃣ Cửa sổ đăng nhập ttht.cpc.vn đang bật lên — bạn chỉ cần đăng nhập xong, web sẽ tự bắt phiên và chạy Đồng bộ ngay...'; }
  try {
    const endpoint = window._tthtCompanionOk ? `${_COMPANION_URL}/ttht/auto-login` : '/api/ttht/auto-login';
    const res = await fetch(endpoint, { method: 'POST' });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Đăng nhập TTHT thất bại');
    if (jobBox) { jobBox.classList.remove('hidden'); jobBox.textContent = `✅ Đã đăng nhập TTHT thành công (${data.user?.username || ''})! Đang tự động chuyển sang Đồng bộ Toàn lưới PC08EE...`; }
    if (btn) { btn.textContent = '🔄 Đang tự động Đồng bộ TTHT...'; }
    await runTthtGridSync('ttht');
  } catch (err) {
    alert('❌ ' + (err.message || err));
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '🔐 Bấm Mở trang TTHT & Tự Đồng bộ'; }
  }
}

async function requestRemoteCloudSync(mode = 'all') {
  const btn = document.getElementById('tthtRemoteSyncBtn');
  const box = document.getElementById('tthtRemoteJobBox');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Đang gửi lệnh về Máy chính...'; }
  try {
    const res = await fetch('/api/cloud/request-sync', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Không gửi được lệnh');
    if (box) {
      box.classList.remove('hidden');
      box.innerHTML = `<b>Trạng thái lệnh:</b> [pending] ${_lcEsc(data.job?.message || '')}`;
    }
    const poll = setInterval(async () => {
      try {
        const sr = await fetch('/api/cloud/sync-status');
        if (!sr.ok) return;
        const sj = await sr.json();
        const j = sj.job || {};
        if (box) box.innerHTML = `<b>Trạng thái lệnh:</b> [${_lcEsc(j.status || '')}] ${_lcEsc(j.message || '')} (${_lcEsc(j.updated_at || '')})`;
        if (j.status === 'done' || j.status === 'error') {
          clearInterval(poll);
          if (btn) { btn.disabled = false; btn.textContent = '📡 Đồng bộ Doxa2 + TTHT Từ xa'; }
        }
      } catch (_) {}
    }, 4000);
  } catch (err) {
    alert('❌ ' + (err.message || err));
    if (btn) { btn.disabled = false; btn.textContent = '📡 Đồng bộ Doxa2 + TTHT Từ xa'; }
  }
}

async function saveTthtCookieAction() {
  const cookie = (document.getElementById('tthtCookieInput')?.value || '').trim();
  if (!cookie) return alert('Vui lòng dán chuỗi Cookie từ ttht.cpc.vn');
  const btn = document.getElementById('tthtSaveCookieBtn');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Đang kiểm tra...'; }
  try {
    const res = await fetch('/api/ttht/cookie', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cookie }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Cookie không hợp lệ hoặc đã hết hạn');
    alert(`✅ Kết nối TTHT thành công (${data.user?.username || ''} - ${data.feeder_count} xuất tuyến)!`);
    openTthtSyncModal();
  } catch (err) {
    alert('❌ ' + (err.message || err));
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '🔑 Lưu & Kiểm tra Cookie'; }
  }
}

async function runTthtGridSync(mode = 'ttht') {
  const btn = document.getElementById(mode === 'all' ? 'tthtRunAllBtn' : 'tthtRunSyncBtn');
  const jobBox = document.getElementById('tthtCompanionJobBox');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Đang đồng bộ & đẩy lên Cloud...'; }
  try {
    if (window._tthtCompanionOk) {
      const res = await fetch(`${_COMPANION_URL}/sync/run`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Lỗi khởi chạy Companion');
      if (jobBox) { jobBox.classList.remove('hidden'); jobBox.textContent = '⏳ Companion đang kéo dữ liệu và đẩy lên Cloud...'; }
      const poll = setInterval(async () => {
        try {
          const sr = await fetch(`${_COMPANION_URL}/sync/status`);
          const st = await sr.json();
          if (jobBox) jobBox.textContent = `⏳ [${st.status}] ${st.message}`;
          if (!st.running && (st.status === 'done' || st.status === 'error')) {
            clearInterval(poll);
            if (btn) { btn.disabled = false; btn.textContent = mode === 'all' ? '⚡ Đồng bộ Doxa2 + TTHT → Cloud' : '🔄 Đồng bộ TTHT'; }
            alert((st.status === 'done' ? '✅ ' : '❌ ') + st.message);
            if (st.status === 'done') openTthtSyncModal();
          }
        } catch (_) {}
      }, 3000);
      return;
    }
    const res = await fetch('/api/ttht/sync?madviqly=PC08EE', { method: 'POST' });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Lỗi đồng bộ TTHT');
    alert(`✅ Đồng bộ TTHT thành công!\n• Số Xuất tuyến quét: ${data.feeders}\n• Đường dây / Nhánh rẽ: ${data.lines}\n• Tổng cột quét: ${data.poles_scanned} (TBA: ${data.tba_poles})\n• Đã ghép tọa độ GPS & thiết bị cho: ${data.matched_stations} trạm!`);
    document.getElementById('mbaLifecycleModal')?.classList.add('hidden');
    await loadMbaLifecycle(true);
    if (typeof loadCapacityPlan === 'function') loadCapacityPlan();
  } catch (err) {
    alert('❌ ' + (err.message || err));
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '🔄 Đồng bộ Toàn lưới PC08EE ngay'; }
  }
}
