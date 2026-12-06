/* TBA 360°, Feeder 360°, and SCD Type 2 Asset History Drawers */
function closeDrawer() { document.getElementById('tbaDrawer').classList.add('hidden'); }

function updateDrawerNav(sys, code) {
  const navGrp = document.getElementById('drNavGroup');
  if (!navGrp) return;
  const list = (typeof lastFilteredTbaRows !== 'undefined' && lastFilteredTbaRows.length) ? lastFilteredTbaRows : [];
  const idx = list.findIndex(x => x.he_thong === sys && x.ma_diem_do === code);
  if (idx < 0 || list.length <= 1) {
    navGrp.classList.add('hidden');
    navGrp.classList.remove('flex');
    return;
  }
  window._drawerIdx = idx;
  navGrp.classList.remove('hidden');
  navGrp.classList.add('flex');
  document.getElementById('drNavPos').textContent = `${idx + 1}/${list.length}`;
  const prevBtn = document.getElementById('drPrevBtn');
  const nextBtn = document.getElementById('drNextBtn');
  if (prevBtn) prevBtn.disabled = idx <= 0;
  if (nextBtn) nextBtn.disabled = idx >= list.length - 1;
}

function copyDrawerDispatchText(btn) {
  navigator.clipboard.writeText(window._lastDrawerDispatchText || '').then(() => {
    if (!btn) return;
    btn.textContent = '✓ Đã chép Phiếu';
    setTimeout(() => { btn.textContent = '📋 Chép Phiếu giao việc'; }, 2000);
  });
}

function stepDrawer(delta) {
  const list = (typeof lastFilteredTbaRows !== 'undefined' && lastFilteredTbaRows.length) ? lastFilteredTbaRows : [];
  if (!list.length || window._drawerIdx === undefined) return;
  const nextIdx = window._drawerIdx + delta;
  if (nextIdx < 0 || nextIdx >= list.length) return;
  const item = list[nextIdx];
  openDrawer(item.he_thong, item.ma_diem_do);
}

document.addEventListener('keydown', (ev) => {
  const dr = document.getElementById('tbaDrawer');
  if (!dr || dr.classList.contains('hidden')) return;
  if (ev.key === 'Escape') closeDrawer();
  else if (ev.key === 'ArrowLeft' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) stepDrawer(-1);
  else if (ev.key === 'ArrowRight' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) stepDrawer(1);
});

async function openFeederDrawer(xt) {
  window._remDrawerCtx = null;
  document.getElementById('drNavGroup')?.classList.add('hidden');
  const s = document.getElementById('startDate').value;
  const e = document.getElementById('endDate').value;
  const d = await fetch(`/api/warehouse/feeder-360?xt=${encodeURIComponent(xt)}&start_date=${s}&end_date=${e}`).then(r => r.json());
  const f = (feederData.items || []).find(x => x.xt === xt) || {};
  document.getElementById('drCode').textContent = `XUẤT TUYẾN TRUNG ÁP • ${f.ma_diem_do || ''} • ${f.days || 0} ngày`;
  document.getElementById('drName').textContent = `Xuất tuyến ${xt}`;
  document.getElementById('drMeta').textContent = `P Giao: ${fmt(f.p_giao)} kWh • Thiếu Q: ${f.thieu_pct ?? 0}% • Dư Q: ${f.du_pct ?? 0}%`;
  document.getElementById('drScoreLabel').textContent = 'Đánh giá Tuyến';
  document.getElementById('drHealth').textContent = f.danh_gia || '—';

  const children = d.child_tbas || [];
  const badKids = children.filter(c => c.tinh_trang_cspk === 'Dư bù' || c.tinh_trang_cspk === 'Thiếu bù');
  document.getElementById('drContent').innerHTML = `
    <div class="bg-blue-50 border border-blue-200 rounded-xl p-3.5 space-y-1">
      <div class="font-bold text-blue-900">Phương án Điều hành 3 Cấp — Tuyến ${xt}</div>
      <div class="text-blue-800">• <b>Cấp Xuất tuyến (22kV):</b> ${f.mv_plan || f.dispatch_cmd || 'Đang ổn định'}</div>
      <div class="text-purple-900">• <b>Cấp Khách hàng:</b> ${f.kh_plan || 'Không có KH phát ngược lớn'}</div>
      <div class="text-slate-700">• <b>Cấp TBA Ngành điện (${children.length} TBA con):</b> ${f.tba_plan || 'Ổn định'}</div>
      ${f.opt_schedule ? `<div class="text-emerald-800">• <b>Lịch đóng/cắt tụ tối ưu:</b> ${f.opt_schedule} • <b>T2–T6:</b> ${f.wd_qn_kvar ?? 0} kVar | <b>T7–CN:</b> ${f.we_qn_kvar ?? 0} kVar • <b>Tổn thất Q:</b> ~${fmt(f.q_loss_kwh || 0, 0)} kWh</div>` : ''}
      ${(f.q_nhan > 0) ? `<div class="text-[11px] text-slate-600 pt-1 border-t border-blue-200/70">Cân bằng Q phát ngược: Đầu nguồn <b>${fmt(f.q_nhan, 0)} kVarh</b> = TBA KH <b>${fmt(f.kh_qn_sum || 0, 0)}</b> + TBA Ngành điện <b>${fmt(f.nd_qn_sum || 0, 0)}</b> + Ước tính Tụ Trung áp 22kV/RF <b>${fmt(f.mv_qn_est || 0, 0)} kVarh</b></div>` : ''}
    </div>
    ${(d.hourly_24h && d.hourly_24h.length) ? '<div class="bg-white border border-slate-200 rounded-xl p-4"><div class="font-bold text-slate-700 mb-2">Đồ thị phụ tải &amp; CSPK trung bình 24h (kW / kVar)</div><canvas id="drFeeder24hChart" height="120"></canvas></div>' : ''}
    <div class="bg-white border border-slate-200 rounded-xl p-4"><div class="font-bold text-slate-700 mb-2">Diễn biến % Thiếu Q & % Dư Q từng ngày của tuyến ${xt}</div><canvas id="drTrendChart" height="115"></canvas></div>
    <div class="bg-white border border-slate-200 rounded-xl overflow-hidden">
      <div class="px-4 py-2.5 bg-slate-50 border-b border-slate-200 font-bold text-slate-700">Danh sách TBA trên tuyến ${xt} (Ưu tiên Dư/Thiếu Q)</div>
      <table class="w-full text-left text-xs">
        <thead class="bg-slate-50 text-slate-500 border-b border-slate-200"><tr><th class="p-2.5" data-tip="Mã điểm đo Doxa2 của TBA con thuộc xuất tuyến này">Mã ĐĐ</th><th data-tip="Tên Trạm Biến Áp (nhấp vào dòng để mở Hồ sơ TBA 360°)">Tên TBA</th><th data-tip="Tình trạng bù công suất phản kháng trong kỳ">CSPK</th><th class="text-right px-2" data-tip="Tỷ lệ Q Giao / P Giao × 100% (>19% là Thiếu bù)">% Thiếu</th><th class="text-right px-2" data-tip="Tỷ lệ Q Nhận / P Giao × 100% (>2% là Dư bù)">% Dư</th><th class="text-right px-2" data-tip="Tổng sản lượng Q Giao / Q Nhận phát ngược (kVarh)">Q Giao / Nhận</th><th class="px-2" data-tip="Đối chiếu danh mục tụ bù hạ thế hiện có tại trạm">Vị trí bù</th></tr></thead>
        <tbody class="divide-y divide-slate-100">${children.map(c => `<tr onclick="openDrawer('${c.he_thong}','${c.ma_diem_do}')" class="hover:bg-sky-50 cursor-pointer"><td class="p-2.5 font-mono text-blue-700 font-semibold">${c.ma_diem_do}</td><td class="pr-2 font-medium">${c.tba_xt ? `<span class="font-mono text-slate-500 mr-1">${c.tba_xt}</span>` : ''}${c.ten_dstb}</td><td>${badge(c.tinh_trang_cspk)}</td><td class="text-right num px-2">${fmt(c.thieu_q_pct)}%</td><td class="text-right num font-bold text-rose-600 px-2">${fmt(c.du_q_pct)}%</td><td class="text-right num px-2 text-slate-600">${fmt(c.q_giao_tong, 0)} / <span class="${(c.q_nhan_tong || 0) > 100 ? 'text-purple-700 font-bold' : ''}">${fmt(c.q_nhan_tong, 0)}</span></td><td class="px-2">${badge(c.vi_tri_bu)}</td></tr>`).join('') || '<tr><td colspan="7" class="p-4 text-center text-slate-400">Không có TBA con gắn với XT này</td></tr>'}</tbody>
      </table>
    </div>`;

  const h24 = d.hourly_24h || [];
  if (charts.drFeeder24h) charts.drFeeder24h.destroy();
  const h24El = document.getElementById('drFeeder24hChart');
  if (h24El && h24.length) {
    charts.drFeeder24h = new Chart(h24El, {
      type: 'line',
      data: {
        labels: h24.map(x => `${String(x.hour).padStart(2, '0')}h`),
        datasets: [
          { label: 'P Giao TB (kW)', data: h24.map(x => x.p_kw), borderColor: '#164397', tension: 0.25 },
          { label: 'Q Giao TB (kVar)', data: h24.map(x => x.qg_kvar), borderColor: '#f59e0b', tension: 0.25 },
          { label: 'Q Nhận phát ngược (kVar)', data: h24.map(x => x.qn_kvar), borderColor: '#9333ea', backgroundColor: 'rgba(147,51,234,0.1)', fill: true, tension: 0.25 },
        ],
      },
      options: { animation: false, scales: { y: { beginAtZero: true } } },
    });
  }
  const ds = d.daily_series || [];
  if (charts.drTrend) charts.drTrend.destroy();
  charts.drTrend = new Chart(document.getElementById('drTrendChart'), {
    type: 'line',
    data: {
      labels: ds.map(x => fmtDt(x.date).slice(0, 5)),
      datasets: [
        { label: '% Thiếu Q (≤19%)', data: ds.map(x => x.thieu_pct), borderColor: '#f59e0b', tension: 0.25 },
        { label: '% Dư Q (≤1.9%)', data: ds.map(x => x.du_pct), borderColor: '#e11d48', tension: 0.25 },
      ],
    },
    options: { scales: { y: { beginAtZero: true } } },
  });
  document.getElementById('tbaDrawer').classList.remove('hidden');
}

async function openDrawer(sys, code) {
  updateDrawerNav(sys, code);
  const s = document.getElementById('startDate').value;
  const e = document.getElementById('endDate').value;
  const [whRes, histRes] = await Promise.all([
    fetch(`/api/warehouse/tba-360?he_thong=${encodeURIComponent(sys)}&ma_diem_do=${encodeURIComponent(code)}&start_date=${s}&end_date=${e}`).then(r => r.json()),
    fetch(`/api/master/history/${encodeURIComponent(code)}`).then(r => r.json()).catch(() => ({ items: [] })),
  ]);
  let d = whRes;
  if (!d.summary) {
    const snap = allTba.find(x => x.he_thong === sys && x.ma_diem_do === code);
    if (!snap) return;
    d = { summary: snap, daily_series: [], hourly_profile: [], optimal: snap.optimal || null };
  }
  const r = d.summary;
  document.getElementById('drCode').textContent = `${r.he_thong} • ${r.ma_diem_do} • ${r.days_total} ngày (Độ đủ mẫu TB: ${r.completeness_pct ?? 100}%)`;
  document.getElementById('drName').textContent = r.ten_dstb;
  document.getElementById('drMeta').textContent = `Xuất tuyến: ${r.xt || '—'} | Mã phụ: ${r.tba_xt || '—'} | Tài sản: ${r.tai_san} | Xếp loại: ${r.risk_level}`;
  document.getElementById('drScoreLabel').textContent = 'Điểm Sức khỏe';
  document.getElementById('drHealth').textContent = `${r.health_score}/100`;

  const optBlock = d.optimal ? `
    <div class="bg-emerald-50 border border-emerald-200 rounded-xl p-3.5">
      <div class="font-bold text-emerald-900">Gợi ý Chuyển pha Tối ưu (Mốc thực tế tham khảo: ${fmtDt(d.optimal.timestamp)})</div>
      <div class="text-emerald-800 mt-1 num">Mục tiêu dòng 3 pha: <b>IA=${d.optimal.ia}A • IB=${d.optimal.ib}A • IC=${d.optimal.ic}A</b> (Io% chỉ còn <b>${d.optimal.i0_pct}%</b>)${r.load_reduction_pct > 0 ? ` • Giảm tải pha nặng <b>-${fmtFixed(r.load_reduction_pct, 1)}%</b>` : ''}</div>
    </div>` : '';

  const feederInfo = (typeof feederData !== 'undefined' && feederData.items) ? feederData.items.find(x => x.xt === r.xt) : null;
  const pCard = (title, mainVal, subTxt, cls, scrollId) => `
    <button onclick="document.getElementById('${scrollId}')?.scrollIntoView({behavior:'smooth',block:'center'})" class="text-left p-2.5 rounded-xl border ${cls} hover:shadow transition cursor-pointer">
      <div class="text-[10px] font-bold uppercase tracking-wide opacity-80">${title}</div>
      <div class="text-sm font-extrabold num mt-0.5">${mainVal}</div>
      <div class="text-[10px] opacity-85 mt-0.5 truncate">${subTxt}</div>
    </button>`;
  const p1Cls = (r.mang_tai_pct || 0) >= 100 ? 'bg-rose-50 border-rose-300 text-rose-800' : ((r.mang_tai_pct || 0) >= 80 ? 'bg-amber-50 border-amber-300 text-amber-800' : 'bg-emerald-50 border-emerald-200 text-emerald-800');
  const p2Cls = (r.i_pct || 0) >= 100 ? 'bg-rose-50 border-rose-300 text-rose-800' : ((r.i_pct || 0) >= 85 ? 'bg-amber-50 border-amber-300 text-amber-800' : 'bg-emerald-50 border-emerald-200 text-emerald-800');
  const p3Cls = (r.neutral_shift_flag || (r.days_severe_overvolt || 0) > 0 || (r.days_undervolt || 0) > 0) ? 'bg-rose-50 border-rose-300 text-rose-800' : ((r.days_overvolt || 0) > 0 ? 'bg-amber-50 border-amber-300 text-amber-800' : 'bg-emerald-50 border-emerald-200 text-emerald-800');
  const p4Cls = (r.danh_gia_mcb === 'Nghi mất pha / Hỏng TI' || (r.io_pct > 30 && r.loai_mba !== '1 pha')) ? 'bg-rose-50 border-rose-300 text-rose-800' : ((r.io_pct > 15 && r.loai_mba !== '1 pha') ? 'bg-amber-50 border-amber-300 text-amber-800' : 'bg-slate-50 border-slate-200 text-slate-700');
  const p5Cls = r.tinh_trang_cspk === 'Dư bù' ? 'bg-rose-50 border-rose-300 text-rose-800' : (r.tinh_trang_cspk === 'Thiếu bù' ? 'bg-amber-50 border-amber-300 text-amber-800' : 'bg-emerald-50 border-emerald-200 text-emerald-800');

  const scorecardHtml = `
    <div class="grid grid-cols-2 sm:grid-cols-5 gap-2">
      ${pCard('1. Mang tải (Smax)', r.mang_tai_pct != null ? fmt(r.mang_tai_pct, 1) + '%' : '—', `${r.danh_gia_smax || '—'} • ${r.days_full_load || 0}/${r.days_total}n`, p1Cls, 'drTrendChart')}
      ${pCard('2. Cuộn dây (Imax)', r.i_pct != null ? fmtFixed(r.i_pct, 1) + '%' : '—', `Itb ${r.i_avg_pct != null ? fmtFixed(r.i_avg_pct, 1) + '%' : '—'} • ${r.days_i_overload || 0}n QT`, p2Cls, 'drCurrentChart')}
      ${pCard('3. Điện áp (TT05)', r.u_dev_pct != null ? (r.u_dev_pct > 0 ? '+' : '') + fmtFixed(r.u_dev_pct, 1) + '%' : '—', `${r.danh_gia_u || '—'}`, p3Cls, 'drVoltChart')}
      ${pCard('4. Lệch pha (Io%)', r.loai_mba === '1 pha' ? '1 Pha' : fmtFixed(r.io_pct, 1) + '%', r.unb_pattern || r.danh_gia_mcb || '—', p4Cls, 'drTrendChart')}
      ${pCard('5. CSPK & Tụ bù', r.tinh_trang_cspk || '—', `cosφ ${r.cosphi != null ? fmtFixed(r.cosphi, 2) : '—'} • ${r.vi_tri_bu || '—'}`, p5Cls, 'drCspkBlock')}
    </div>`;

  const crossNotes = [];
  if (r.single_phase_overload && r.loai_mba !== '1 pha') crossNotes.push(`<b>Quá tải do Lệch pha:</b> Pha ${r.i_max_phase || ''} đạt <b>${fmtFixed(r.i_pct, 1)}%</b> nhưng Itb sau cân pha chỉ <b>${fmtFixed(r.i_avg_pct, 1)}%</b> → Chỉ cần đảo pha về ≈<b>${fmtFixed(r.i_avg_3, 1)}A</b> (giảm -${fmtFixed(r.load_reduction_pct || 0, 1)}%) là hết quá tải, chưa cần nâng MBA.`);
  if (r.neutral_shift_flag) crossNotes.push(r.he_thong === 'DSPM'
    ? `<b>Lệch áp dây bất thường (Δ${fmtFixed(r.u_spread, 0)}V):</b> Công tơ DSPM đo áp dây 380V — độ chênh đỉnh giữa Uab/Ubc/Uca lớn cần kiểm tra lại mạch áp, cầu chì áp hoặc mất cân bằng áp nguồn (không phải do lỏng dây trung tính N).`
    : `<b>Lệch áp pha / Nghi lỏng dây trung tính (N) (Δ${fmtFixed(r.u_spread, 0)}V):</b> Công tơ RF đo áp pha 220V — chênh lệch áp giữa các pha kèm Io% = ${fmtFixed(r.io_pct, 1)}% cần kiểm tra kẹp tiếp xúc dây trung tính (N) và cân pha ngay.`);
  if (feederInfo) crossNotes.push(`<b>Bối cảnh Xuất tuyến ${r.xt}:</b> Trạng thái <b>${feederInfo.op_state || feederInfo.danh_gia}</b> (Thiếu Q ${feederInfo.thieu_pct}% • Dư Q ${feederInfo.du_pct}%).`);
  crossNotes.push(`<b>Độ tin cậy dữ liệu:</b> ${r.days_total}/${r.expected_days || r.days_total} ngày (${r.completeness_pct ?? 100}% mẫu) • ${r.u_mode || (r.he_thong === 'DSPM' ? 'Áp dây 380V' : 'Áp pha 220V')}${r.spikes_filtered ? ` • Đã cô lập ${r.spikes_filtered} xung nhiễu` : ''}.`);

  window._lastDrawerDispatchText = [
    `[PHIẾU KIỂM TRA TBA] ${r.ten_dstb} (${r.tba_xt || r.ma_diem_do})`,
    `• Mã ĐĐ: ${r.ma_diem_do} | HT: ${r.he_thong} | XT: ${r.xt || '—'} | Sđm: ${r.sdm || '—'} kVA (${r.loai_mba || '—'})`,
    `• Sức khỏe: ${r.health_score}/100 (${r.risk_level})`,
    `• Tải Smax: ${r.mang_tai_pct ?? '—'}% (${r.danh_gia_smax}) | Dòng Imax: ${r.i_pct ?? '—'}% (Itb ${r.i_avg_pct ?? '—'}%) | Io%: ${r.io_pct ?? '—'}%`,
    `• Điện áp: ${r.danh_gia_u} (${r.u_dev_pct ?? '—'}%) | CSPK: ${r.tinh_trang_cspk} (${r.vi_tri_bu})`,
    `• Khuyến nghị xử lý:`,
    ...(r.recommendations || []).map(x => `  - ${x}`),
  ].join('\n');

  const scdItems = histRes.items || [];
  const scdHtml = scdItems.length ? `
    <div class="bg-white border border-slate-200 rounded-xl overflow-hidden">
      <div class="px-4 py-2.5 bg-slate-50 border-b border-slate-200 font-bold text-slate-700">Lịch sử Cấu hình MBA / Xuất tuyến (SCD Type 2)</div>
      <table class="w-full text-left text-[11px]">
        <thead class="bg-slate-50 text-slate-500 border-b border-slate-200"><tr><th class="p-2" data-tip="Ngày bắt đầu áp dụng cấu hình">Hiệu lực từ</th><th data-tip="Ngày kết thúc hiệu lực (Đang áp dụng nếu trống)">Đến ngày</th><th data-tip="Xuất tuyến theo giai đoạn">XT</th><th class="text-right" data-tip="Công suất định mức (kVA)">Sđm</th><th data-tip="Ghi chú lý do điều chỉnh">Lý do</th></tr></thead>
        <tbody class="divide-y divide-slate-100">${scdItems.map(h => `<tr><td class="p-2 num font-semibold">${fmtDt(h.effective_from)}</td><td class="num">${h.effective_to ? fmtDt(h.effective_to) : '<span class="text-emerald-700 font-bold">Hiện tại</span>'}</td><td>${h.xt || '—'}</td><td class="text-right num font-semibold">${h.sdm ?? '—'}</td><td class="text-slate-500">${h.reason || ''}</td></tr>`).join('')}</tbody>
      </table>
    </div>` : '';

  const canQuickLv = r.tai_san === 'Ngành điện' && ((r.mang_tai_pct || 0) >= 75 || r.action_group === 'overload' || r.action_group === 'unbalance');
  const canQuickCap = r.tai_san === 'Ngành điện' && ((r.mang_tai_pct || 0) >= 80 || r.action_group === 'overload');

  document.getElementById('drContent').innerHTML = `
    ${scorecardHtml}
    <div class="bg-blue-50 border border-blue-200 rounded-xl p-3.5 space-y-1.5">
      <div class="flex flex-wrap justify-between items-center gap-2">
        <div class="font-bold text-blue-900">Tổng hợp Chẩn đoán &amp; Khuyến nghị Kỹ thuật (${r.issue_type || r.risk_level})</div>
        <div class="flex flex-wrap items-center gap-1.5">
          ${canQuickLv && typeof jumpToLvTransfer === 'function' ? `<button type="button" onclick="closeDrawer();jumpToLvTransfer('${r.ma_diem_do}')" class="px-2.5 py-1 rounded-lg bg-sky-100 hover:bg-sky-200 text-[#164397] border border-sky-300 text-[11px] font-bold cursor-pointer">San tải 0.4kV →</button>` : ''}
          ${r.tai_san === 'Ngành điện' && typeof jumpToLvTransfer === 'function' ? `<button type="button" onclick="closeDrawer();jumpToLvTransfer('${r.ma_diem_do}', { openStudio: true })" class="px-2.5 py-1 rounded-lg bg-emerald-100 hover:bg-emerald-200 text-emerald-900 border border-emerald-300 text-[11px] font-bold cursor-pointer">🎯 Sửa sơ đồ 0.4kV</button>` : ''}
          ${canQuickCap && typeof jumpToCapacity === 'function' ? `<button type="button" onclick="closeDrawer();jumpToCapacity('${r.ma_diem_do}')" class="px-2.5 py-1 rounded-lg bg-amber-100 hover:bg-amber-200 text-amber-900 border border-amber-300 text-[11px] font-bold cursor-pointer">Nâng / Hoán đổi MBA →</button>` : ''}
          <button id="copyDispatchBtn" onclick="copyDrawerDispatchText(this)" class="px-2.5 py-1 rounded-lg bg-[#164397] hover:bg-blue-800 text-white text-[11px] font-semibold cursor-pointer">📋 Chép Phiếu giao việc</button>
        </div>
      </div>
      ${(r.recommendations || []).map(rec => `<div class="text-blue-900">• ${rec}</div>`).join('')}
      <div class="pt-1.5 mt-1 border-t border-blue-200/80 space-y-1 text-[11px] text-slate-700">${crossNotes.map(n => `<div>↳ ${n}</div>`).join('')}</div>
    </div>
    ${optBlock}
    ${buildRemediation360Block(r, d)}
    <div class="grid grid-cols-2 sm:grid-cols-4 gap-3">
      <div class="bg-slate-50 p-3 rounded-lg border border-slate-200"><div class="text-slate-500 text-[11px]">Đỉnh Mang tải</div><div class="text-base font-bold num mt-0.5">${r.mang_tai_pct !== null && r.mang_tai_pct !== undefined ? fmt(r.mang_tai_pct, 1) + '%' : '—'}</div><div class="text-[10px] text-slate-400">${r.days_full_load}/${r.days_total} ngày ≥80% (${fmt(r.freq_day_pct ?? 0, 1)}%)</div></div>
      <div class="bg-slate-50 p-3 rounded-lg border border-slate-200"><div class="text-slate-500 text-[11px]">Tính chất Lặp &amp; Chuỗi</div><div class="mt-0.5">${recurrenceBadge(r.recurrence_level)}</div><div class="text-[10px] text-slate-500 mt-1">Chuỗi max: <b>${r.max_streak_full ?? 0}</b> ngày • <b>${fmt(r.freq_sample_pct ?? 0, 1)}%</b> mẫu</div></div>
      <div class="bg-slate-50 p-3 rounded-lg border border-slate-200"><div class="text-slate-500 text-[11px]">Khung giờ Lặp / CĐ TB</div><div class="text-sm font-bold num mt-0.5">${fmtPeakHour(r.peak_repeat_hour ?? r.peak_hour)}</div><div class="text-[10px] text-slate-500">${r.peak_band || 'Cao điểm TB 24h'}${r.peak_repeat_days ? ` • Lặp ${r.peak_repeat_days} ngày` : ''}</div></div>
      <div class="bg-slate-50 p-3 rounded-lg border border-slate-200"><div class="text-slate-500 text-[11px]">Hệ số ĐĐ &amp; Biến động</div><div class="text-sm font-bold num mt-0.5">${r.load_factor_pct !== null && r.load_factor_pct !== undefined ? fmt(r.load_factor_pct, 1) + '%' : '—'}</div><div class="text-[10px] mt-0.5">${fmtTrend(r.trend_smax_pct)}</div></div>
    </div>
    <div class="bg-white border border-slate-200 rounded-xl p-4"><div class="font-bold text-slate-700 mb-2">1. Xu hướng Smax (kVA) & Io% theo từng ngày</div><canvas id="drTrendChart" height="115"></canvas></div>
    <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
      <div class="bg-white border border-slate-200 rounded-xl p-4"><div class="font-bold text-slate-700 mb-2">2a. Đồ thị Phụ tải TB theo Khung giờ (00h–23h)</div><canvas id="drHourlyChart" height="135"></canvas></div>
      <div class="bg-white border border-slate-200 rounded-xl p-4"><div class="font-bold text-slate-700 mb-2">2b. Tần suất Lặp ≥80% / ≥100% theo Khung giờ (Số ngày)</div><canvas id="drHourlyFreqChart" height="135"></canvas></div>
    </div>
    <div class="bg-white border border-slate-200 rounded-xl p-4"><div class="font-bold text-slate-700 mb-2">3. Diễn biến Dòng 3 pha (IA / IB / IC) &amp; Ngưỡng Iđm (${fmt(r.idm, 1)} A)</div><canvas id="drCurrentChart" height="105"></canvas></div>
    <div class="bg-white border border-slate-200 rounded-xl p-4"><div class="font-bold text-slate-700 mb-2">4. Biên độ Điện áp U max / U min có tải — ${r.u_mode || (r.he_thong === 'DSPM' ? 'Áp dây (380V)' : 'Áp pha (220V)')}</div><canvas id="drVoltChart" height="105"></canvas></div>
    <div id="drSpecTable" class="border border-slate-200 rounded-lg divide-y divide-slate-100">
      <div class="p-3 flex justify-between"><span class="text-slate-500">Sđm / Smax đỉnh (thời điểm)</span><span class="font-semibold num">${fmt(r.sdm, 0)} / ${fmt(r.s_max)} kVA (${fmtDt(r.time_s_max)})</span></div>
      <div class="p-3 flex justify-between"><span class="text-slate-500">P / Q / cosφ tại đỉnh Smax</span><span class="font-semibold num">P = ${fmt(r.p_at_smax ?? r.p_max)} kW • Q = ${fmt(r.q_at_smax)} kVar • cosφ = ${fmtCos(r.cosphi, r.cosphi_ky)}</span></div>
      <div class="p-3 flex justify-between"><span class="text-slate-500">Dòng Iđm / Max (A/B/C)</span><span class="font-semibold num">${fmt(r.idm, 1)} A | ${fmt(r.ia_max)} / ${fmt(r.ib_max)} / ${fmt(r.ic_max)} A (${r.i_pct ?? '—'}%)</span></div>
      <div class="p-3 flex justify-between"><span class="text-slate-500">Lệch pha Io% Đỉnh / TB kỳ (thời điểm)</span><span class="font-semibold num">${r.loai_mba === '1 pha' ? 'MBA 1 pha' : `${fmtFixed(r.io_pct, 1)}% / TB ${fmtFixed(r.io_pct_avg, 1)}% (${fmtDt(r.time_io_max)})`}</span></div>
      <div class="p-3 flex justify-between"><span class="text-slate-500">Điện áp Max / Min có tải</span><span class="font-semibold num">Max ${fmt(r.va_max, 0)}/${fmt(r.vb_max, 0)}/${fmt(r.vc_max, 0)} V • Min ${r.u_min > 0 ? fmt(r.u_min, 1) : '—'} V</span></div>
      <div class="p-3 flex justify-between"><span class="text-slate-500">Sản lượng P kỳ (Giao / Nhận)</span><span class="font-semibold num">${fmt(r.p_giao_tong, 0)} / ${fmt(r.p_nhan_tong, 0)} kWh</span></div>
      <div class="p-3 flex justify-between"><span class="text-slate-500">Sản lượng Q kỳ / Bù CSPK</span><span class="font-semibold num">Q giao ${fmt(r.q_giao_tong, 0)} / nhận ${fmt(r.q_nhan_tong, 0)} kVarh • ${badge(r.tinh_trang_cspk)} ${badge(r.vi_tri_bu)}</span></div>
    </div>
    ${buildCspk360Block(r, d)}
    ${scdHtml}
  `;

  const ds = d.daily_series || [];
  const remDate = r.rem_resolved_date || '';
  const remIdx = remDate ? ds.findIndex(x => x.date >= remDate) : -1;
  const remMarkerPlugin = {
    id: 'remMarkerLine',
    afterDatasetsDraw(chart) {
      if (remIdx < 0) return;
      const meta = chart.getDatasetMeta(0);
      const pt = meta?.data?.[remIdx];
      if (!pt) return;
      const { ctx, chartArea: { top, bottom } } = chart;
      ctx.save();
      ctx.beginPath();
      ctx.setLineDash([5, 4]);
      ctx.strokeStyle = '#059669';
      ctx.lineWidth = 2;
      ctx.moveTo(pt.x, top);
      ctx.lineTo(pt.x, bottom);
      ctx.stroke();
      ctx.fillStyle = '#059669';
      ctx.font = 'bold 10px sans-serif';
      ctx.fillText(`✓ Xử lý ${fmtDt(remDate).slice(0, 5)}`, Math.min(pt.x + 4, chart.width - 75), top + 12);
      ctx.restore();
    },
  };
  if (charts.drTrend) charts.drTrend.destroy();
  charts.drTrend = new Chart(document.getElementById('drTrendChart'), {
    type: 'line',
    data: {
      labels: ds.map(x => fmtDt(x.date).slice(0, 5)),
      datasets: [
        { label: 'Smax (kVA)', data: ds.map(x => x.s_max), borderColor: '#164397', backgroundColor: 'rgba(22,67,151,0.1)', fill: true, tension: 0.25, yAxisID: 'y' },
        { label: 'Io% Thực', data: ds.map(x => x.io_pct), borderColor: '#F58220', borderDash: [4, 4], tension: 0.25, yAxisID: 'y1' },
      ],
    },
    options: { scales: { y: { beginAtZero: true, position: 'left' }, y1: { beginAtZero: true, position: 'right', grid: { drawOnChartArea: false } } } },
    plugins: [remMarkerPlugin],
  });

  const hp = d.hourly_profile || [];
  if (charts.drHourly) charts.drHourly.destroy();
  charts.drHourly = new Chart(document.getElementById('drHourlyChart'), {
    type: 'bar',
    data: { labels: hp.map((_, i) => `${String(i).padStart(2, '0')}h`), datasets: [{ label: 'Phụ tải TB theo giờ (kVA)', data: hp, backgroundColor: '#164397', borderRadius: 4 }] },
    options: { plugins: { legend: { display: false } }, scales: { y: { beginAtZero: true } } },
  });

  const hf = d.hourly_full_days || new Array(24).fill(0);
  const ho = d.hourly_over_days || new Array(24).fill(0);
  if (charts.drHourlyFreq) charts.drHourlyFreq.destroy();
  charts.drHourlyFreq = new Chart(document.getElementById('drHourlyFreqChart'), {
    type: 'bar',
    data: {
      labels: hf.map((_, i) => `${String(i).padStart(2, '0')}h`),
      datasets: [
        { label: 'Số ngày ≥80%', data: hf, backgroundColor: '#F58220', borderRadius: 3 },
        { label: 'Số ngày ≥100%', data: ho, backgroundColor: '#ED1C24', borderRadius: 3 },
      ],
    },
    options: { plugins: { legend: { position: 'top' } }, scales: { y: { beginAtZero: true, ticks: { precision: 0 } } } },
  });

  if (charts.drCurrent) charts.drCurrent.destroy();
  const idmLine = (r.idm && r.idm > 0) ? ds.map(() => r.idm) : [];
  const curSets = [
    { label: 'IA max (A)', data: ds.map(x => x.ia_max ?? null), borderColor: '#164397', tension: 0.25, pointRadius: 2 },
    { label: 'IB max (A)', data: ds.map(x => x.ib_max ?? null), borderColor: '#F58220', tension: 0.25, pointRadius: 2 },
    { label: 'IC max (A)', data: ds.map(x => x.ic_max ?? null), borderColor: '#10B981', tension: 0.25, pointRadius: 2 },
  ];
  if (idmLine.length) curSets.push({ label: `Iđm (${fmt(r.idm, 1)}A)`, data: idmLine, borderColor: '#ED1C24', borderDash: [5, 5], borderWidth: 2, pointRadius: 0, fill: false });
  charts.drCurrent = new Chart(document.getElementById('drCurrentChart'), {
    type: 'line',
    data: { labels: ds.map(x => fmtDt(x.date).slice(0, 5)), datasets: curSets },
    options: { scales: { y: { beginAtZero: true } } },
  });

  if (charts.drVolt) charts.drVolt.destroy();
  const isDspmV = r.he_thong === 'DSPM';
  const vSets = [
    { label: 'U max (V)', data: ds.map(x => x.u_max || null), borderColor: '#ED1C24', tension: 0.25 },
    { label: 'U min có tải (V)', data: ds.map(x => x.u_min || null), borderColor: '#164397', tension: 0.25 },
  ];
  if (r.tai_san !== 'Đầu nguồn' && ds.length) {
    const hiSev = isDspmV ? 437 : 253, hiMild = isDspmV ? 418 : 242, loLim = isDspmV ? 342 : 198;
    vSets.push({ label: `+15% (${hiSev}V)`, data: ds.map(() => hiSev), borderColor: '#ED1C24', borderDash: [4, 4], borderWidth: 1.5, pointRadius: 0, fill: false });
    vSets.push({ label: `+10% (${hiMild}V)`, data: ds.map(() => hiMild), borderColor: '#F58220', borderDash: [5, 5], borderWidth: 1.5, pointRadius: 0, fill: false });
    vSets.push({ label: `-10% (${loLim}V)`, data: ds.map(() => loLim), borderColor: '#0EA5E9', borderDash: [4, 4], borderWidth: 1.5, pointRadius: 0, fill: false });
  }
  charts.drVolt = new Chart(document.getElementById('drVoltChart'), {
    type: 'line',
    data: { labels: ds.map(x => fmtDt(x.date).slice(0, 5)), datasets: vSets },
    options: { scales: { y: { beginAtZero: false } } },
  });
  renderCspk24hChart(d);
  document.getElementById('tbaDrawer').classList.remove('hidden');
  if (typeof previewDrawerRemDate === 'function') previewDrawerRemDate();
}
function buildRemediation360Block(r, d) {
  const esc = (v) => String(v ?? '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/'/g, '&#39;').replace(/</g, '&lt;');
  const catNames = {
    unbalance: 'Lệch pha (Io%)',
    overload_wire: 'Quá tải cuộn dây (Imax)',
    overload_mba: 'Mang tải MBA (Smax)',
    voltage: 'Chất lượng Điện áp',
    cspk: 'Bù CSPK & Tụ bù',
  };
  const rems = r.remediations || {};
  const remEntries = Object.entries(rems);
  const hist = d.remediation_history || [];
  window._remDrawerCtx = { r, ds: d.daily_series || [] };

  const tabCatMap = { unbalance: 'unbalance', overload: 'overload_wire', overview: 'overload_mba', voltage: 'voltage', 'cspk-tba': 'cspk' };
  const autoCat = (r.io_pct || 0) > 15 ? 'unbalance' : ((r.i_pct || 0) >= 85 ? 'overload_wire' : ((r.mang_tai_pct || 0) >= 80 ? 'overload_mba' : (((r.days_overvolt || 0) > 0 || (r.days_undervolt || 0) > 0) ? 'voltage' : 'cspk')));
  const defaultCat = (typeof currentTab !== 'undefined' && tabCatMap[currentTab]) ? tabCatMap[currentTab] : autoCat;
  const todayStr = new Date().toISOString().slice(0, 10);

  const cardsHtml = remEntries.map(([cat, ev]) => {
    const bm = ev.before_metrics || {};
    const am = ev.after_metrics || {};
    const isPass = ev.verify_status === 'passed' || ev.verify_status === 'passed_need_weekend';
    const stCls = isPass ? 'bg-emerald-50 border-emerald-200 text-emerald-900' : ((ev.verify_status === 'failed' || ev.verify_status === 'relapsed' || ev.verify_status === 'planned_overdue') ? 'bg-rose-50 border-rose-200 text-rose-900' : (ev.verify_status === 'planned' ? 'bg-sky-50 border-sky-200 text-sky-900' : 'bg-amber-50 border-amber-200 text-amber-900'));
    const compHtml = (bm.days > 0 && am.days > 0)
      ? `<div class="grid grid-cols-2 gap-2 mt-1.5 text-[10px] bg-white/80 rounded p-1.5 border border-slate-200/70 num">
           <div><b>Trước ${fmtDt(ev.resolved_date)}:</b> Smax ${bm.mang_tai_pct ?? '—'}% • Imax ${bm.i_pct ?? '—'}% • Io ${bm.io_pct ?? '—'}%</div>
           <div><b>Sau ${fmtDt(ev.resolved_date)}:</b> Smax ${am.mang_tai_pct ?? '—'}% • Imax ${am.i_pct ?? '—'}% • Io ${am.io_pct ?? '—'}%</div>
         </div>`
      : '';
    return `
      <div class="p-2.5 rounded-lg border ${stCls} text-[11px]">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div><b>${catNames[cat] || cat}:</b> ${ev.verify_label || ev.status}</div>
          <div class="flex gap-1">
            ${!isPass ? `<button type="button" onclick="copyRemReminderZalo('${cat}', this)" class="px-2 py-0.5 rounded bg-[#0068FF] text-white text-[10px] font-semibold cursor-pointer" data-tip="Thực hiện thao tác: 💬 Nhắc Tổ.">💬 Nhắc Tổ</button>` : ''}
            <button type="button" onclick="reopenDrawerRemediation('${esc(r.he_thong)}','${esc(r.ma_diem_do)}','${cat}')" class="px-2 py-0.5 rounded bg-white border border-slate-300 text-slate-700 hover:bg-rose-50 text-[10px] font-semibold cursor-pointer" data-tip="Mở ngăn kéo Hồ sơ TBA 360° xem biểu đồ P/Q/S, điện áp, dòng 3 pha và lịch sử thiết bị.">↺ Mở lại</button>
          </div>
        </div>
        <div class="text-[10px] opacity-85 mt-0.5">${ev.action_taken ? `Việc đã làm: <b>${ev.action_taken}</b> • ` : ''}${ev.note || ''}</div>
        ${compHtml}
      </div>`;
  }).join('');

  const quickActs = ['Đảo pha cân bằng', 'San tải', 'Nâng công suất MBA', 'Sửa tụ bù', 'Chỉnh nấc áp'];

  return `
    <div id="drRemBlock" class="bg-emerald-50/50 border border-emerald-200 rounded-xl p-3.5 space-y-2.5">
      <div class="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-emerald-200/70">
        <div>
          <div class="font-bold text-emerald-900">Theo dõi Báo Tổ &amp; Kiểm chứng Sau Xử lý</div>
          <div class="text-[10px] text-slate-500">Bước 1: Báo Tổ đi làm • Bước 2: Nhập ngày Tổ báo đã làm xong để tự so sánh Trước / Sau.</div>
        </div>
        <button type="button" onclick="markReportedToTeam('${esc(r.he_thong)}','${esc(r.ma_diem_do)}')" class="px-2.5 py-1 rounded-lg bg-sky-600 hover:bg-sky-700 text-white text-[11px] font-semibold cursor-pointer shrink-0" data-tip="Thực hiện thao tác: 📋 Đã báo Tổ (Hôm nay).">📋 Đã báo Tổ (Hôm nay)</button>
      </div>
      ${r.rem_auto_hint ? `<div class="text-[11px] font-semibold text-purple-700 bg-purple-50 border border-purple-200 rounded px-2.5 py-1">${r.rem_auto_hint}</div>` : ''}
      ${cardsHtml ? `<div class="space-y-1.5">${cardsHtml}</div>` : ''}
      <div class="bg-white border border-emerald-200 rounded-lg p-3 space-y-2.5 text-[11px]">
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
          <div>
            <label class="block text-[10px] font-bold text-slate-500 mb-0.5">Hạng mục tồn tại</label>
            <select id="remCat" onchange="syncRemFormFields(); previewDrawerRemDate();" class="w-full border border-slate-300 rounded-lg px-2.5 py-1.5 bg-white">
              ${Object.entries(catNames).map(([k, v]) => `<option value="${k}" ${k === defaultCat ? 'selected' : ''}>${v}</option>`).join('')}
            </select>
          </div>
          <div>
            <label class="block text-[10px] font-bold text-slate-500 mb-0.5">Ngày Tổ báo đã làm xong</label>
            <input id="remDate" type="date" value="${todayStr}" onchange="previewDrawerRemDate()" class="w-full border border-slate-300 rounded-lg px-2.5 py-1.5" />
          </div>
        </div>
        <div class="flex flex-wrap items-center gap-1">
          <span class="text-[10px] font-bold text-slate-500 mr-1">Chọn nhanh việc Tổ đã làm:</span>
          ${quickActs.map(a => `<button type="button" onclick="pickQuickRemAction('${a}')" class="px-2 py-0.5 rounded-full bg-slate-100 hover:bg-emerald-100 border border-slate-200 text-slate-700 font-semibold text-[10px] cursor-pointer" data-tip="Thực hiện chức năng của nút này.">${a}</button>`).join('')}
        </div>
        <div class="flex flex-wrap gap-2">
          <input id="remAction" type="text" oninput="syncRemFormFields()" placeholder="Nhập hoặc bấm chọn nhanh việc Tổ đã làm..." class="flex-1 min-w-[200px] border border-slate-300 rounded-lg px-2.5 py-1.5" />
          <div id="remNewSdmWrap" class="${defaultCat === 'overload_mba' ? '' : 'hidden'} w-44">
            <input id="remNewSdm" type="number" step="1" placeholder="Sđm mới (kVA)" class="w-full border border-amber-300 bg-amber-50/40 rounded-lg px-2.5 py-1.5" />
          </div>
        </div>
        <div id="remLivePreview" class="text-[11px] bg-slate-50 border border-slate-200 rounded-lg px-2.5 py-1.5 text-slate-600 num">Chọn Ngày Tổ báo làm xong để xem ngay so sánh Trước / Sau trên biểu đồ.</div>
        <div class="flex flex-wrap items-center justify-between gap-2">
          <label id="remLinkWireWrap" class="${(defaultCat === 'unbalance' || defaultCat === 'overload_wire') ? 'inline-flex' : 'hidden'} items-center gap-1.5 text-[11px] text-slate-700 cursor-pointer">
            <input id="remLinkWire" type="checkbox" ${r.single_phase_overload ? 'checked' : ''} class="rounded border-slate-300" />
            <span>Áp dụng cho cả <b>Lệch pha + Quá tải 1 pha</b> (khi Đảo pha)</span>
          </label>
          <div class="flex gap-2 ml-auto">
            <input id="remNote" type="text" placeholder="Ghi chú thêm (nếu có)..." class="border border-slate-300 rounded-lg px-2.5 py-1.5 w-48" />
            <button type="button" onclick="saveDrawerRemediation('${esc(r.he_thong)}','${esc(r.ma_diem_do)}')" class="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold cursor-pointer whitespace-nowrap" data-tip="Thực hiện thao tác: ✓ Lưu Ngày Xử lý.">✓ Lưu Ngày Xử lý</button>
          </div>
        </div>
      </div>
      ${hist.length ? `<details class="text-[10px] text-slate-500"><summary class="cursor-pointer font-semibold text-slate-600">Lịch sử báo Tổ &amp; xử lý (${hist.length} lượt)</summary><div class="mt-1 space-y-0.5">${hist.slice(0, 8).map(h => `<div>• ${fmtDt(h.created_at)}: <b>${catNames[h.issue_category] || h.issue_category}</b> (${h.status === 'planned' ? 'Đã báo Tổ' : (h.status === 'reopened' ? 'Mở lại' : 'Đã làm ' + (h.resolved_date || ''))}) ${h.action_taken ? '— ' + h.action_taken : ''} ${h.note || ''}</div>`).join('')}</div></details>` : ''}
    </div>`;
}

function syncRemFormFields() {
  const cat = document.getElementById('remCat')?.value || '';
  const act = document.getElementById('remAction')?.value || '';
  const showSdm = cat === 'overload_mba' || act.toLowerCase().includes('nâng');
  document.getElementById('remNewSdmWrap')?.classList.toggle('hidden', !showSdm);
  const showLink = cat === 'unbalance' || cat === 'overload_wire';
  const linkEl = document.getElementById('remLinkWireWrap');
  if (linkEl) {
    linkEl.classList.toggle('hidden', !showLink);
    linkEl.classList.toggle('inline-flex', showLink);
  }
}

function pickQuickRemAction(act) {
  const el = document.getElementById('remAction');
  if (el) el.value = act;
  if (act.includes('Đảo pha')) {
    const chk = document.getElementById('remLinkWire');
    if (chk) chk.checked = true;
  }
  syncRemFormFields();
  if (act.includes('Nâng')) document.getElementById('remNewSdm')?.focus();
}

function previewDrawerRemDate() {
  const ctx = window._remDrawerCtx;
  const out = document.getElementById('remLivePreview');
  const dVal = document.getElementById('remDate')?.value;
  if (!ctx || !out || !dVal) return;
  const ds = ctx.ds || [];
  const before = ds.filter(x => x.date < dVal);
  const after = ds.filter(x => x.date > dVal);
  if (!after.length) {
    out.innerHTML = `⏳ Chưa có số liệu sau ngày <b>${fmtDt(dVal)}</b> — sau khi lưu, máy sẽ tự đối chiếu vào sáng hôm sau khi có dữ liệu mới.`;
    return;
  }
  const maxIoB = before.length ? Math.max(...before.map(x => x.io_pct || 0)).toFixed(1) : '—';
  const maxIoA = Math.max(...after.map(x => x.io_pct || 0)).toFixed(1);
  const maxLoadB = before.length ? Math.max(...before.map(x => x.mang_tai_pct || 0)).toFixed(1) : '—';
  const maxLoadA = Math.max(...after.map(x => x.mang_tai_pct || 0)).toFixed(1);
  out.innerHTML = `<b>Đối chứng nhanh (${after.length} ngày sau ${fmtDt(dVal)}):</b> Mang tải <b>${maxLoadB}% → ${maxLoadA}%</b> • Io% <b>${maxIoB}% → ${maxIoA}%</b>`;
}

function copyRemReminderZalo(cat, btn) {
  const ctx = window._remDrawerCtx;
  if (!ctx) return;
  const r = ctx.r;
  const ev = (r.remediations || {})[cat];
  const am = ev?.after_metrics || {};
  const txt = [
    `[NHẮC KIỂM TRA LẠI] ${r.ten_dstb} (${r.ma_diem_do}, XT ${r.xt || '—'})`,
    ev?.resolved_date ? `• Đã ghi nhận xử lý ngày ${fmtDt(ev.resolved_date)} (${ev.action_taken || cat})` : null,
    `• Kết quả đo sau xử lý: ${ev?.verify_label || r.rem_overall_label || 'Vẫn còn vượt ngưỡng'}`,
    am.days ? `• Thông số sau sửa: Mang tải ${am.mang_tai_pct ?? '—'}% | Imax ${am.i_pct ?? '—'}% | Io% ${am.io_pct ?? '—'}%` : null,
    `• Nhờ Tổ kiểm tra xử lý dứt điểm giúp.`,
  ].filter(Boolean).join('\n');
  navigator.clipboard.writeText(txt).then(() => {
    if (btn) { const o = btn.textContent; btn.textContent = '✓ Đã chép'; setTimeout(() => { btn.textContent = o; }, 1800); }
  });
}

async function markReportedToTeam(sys, code) {
  const cat = document.getElementById('remCat')?.value || 'unbalance';
  const todayStr = new Date().toISOString().slice(0, 10);
  const res = await fetch('/api/remediations', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ma_diem_do: code, issue_category: cat, status: 'planned', planned_date: todayStr, action_taken: 'Đã báo Tổ đường dây' }),
  });
  if (!res.ok) { const e = await res.json(); return alert(e.detail || 'Lỗi lưu'); }
  if (typeof loadWarehouseData === 'function') await loadWarehouseData();
  openDrawer(sys, code);
}

async function saveDrawerRemediation(sys, code) {
  const dVal = document.getElementById('remDate')?.value || '';
  const cat = document.getElementById('remCat')?.value || 'unbalance';
  const linkWire = document.getElementById('remLinkWire')?.checked;
  const cats = (linkWire && (cat === 'unbalance' || cat === 'overload_wire')) ? ['unbalance', 'overload_wire'] : [cat];
  const newSdmRaw = document.getElementById('remNewSdm')?.value;
  const payload = {
    ma_diem_do: code,
    issue_category: cat,
    issue_categories: cats,
    status: 'resolved',
    resolved_date: dVal,
    action_taken: document.getElementById('remAction')?.value || '',
    new_sdm: newSdmRaw ? Number(newSdmRaw) : null,
    note: document.getElementById('remNote')?.value || '',
  };
  const res = await fetch('/api/remediations', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
  if (!res.ok) { const e = await res.json(); return alert(e.detail || 'Lỗi lưu'); }
  if (typeof loadWarehouseData === 'function') await loadWarehouseData();
  openDrawer(sys, code);
}

async function reopenDrawerRemediation(sys, code, cat) {
  if (!confirm('Mở lại theo dõi sự cố này?')) return;
  await fetch(`/api/remediations/${encodeURIComponent(code)}/${encodeURIComponent(cat)}`, { method: 'DELETE' });
  if (typeof loadWarehouseData === 'function') await loadWarehouseData();
  openDrawer(sys, code);
}

function buildCspk360Block(r, d) {
  const c24 = d.cspk_24h || [];
  const dudq = d.du_dq_v_per_kvar;
  const hwFlags = [];
  if (r.cap_phase_fault) hwFlags.push(`<span class="px-2 py-0.5 rounded bg-rose-100 text-rose-800 border border-rose-300 font-bold">⚡ ${r.cap_phase_fault}</span>`);
  if (r.stuck_contactor) hwFlags.push(`<span class="px-2 py-0.5 rounded bg-rose-100 text-rose-800 border border-rose-300 font-bold">🔌 Nghi dính khởi động từ / đóng cứng</span>`);
  if (r.cap_hunting) hwFlags.push(`<span class="px-2 py-0.5 rounded bg-amber-100 text-amber-900 border border-amber-300 font-bold">🔄 Bộ điều khiển đóng cắt liên tục</span>`);
  if ((r.cap_overvolt_hours || 0) > 0) hwFlags.push(`<span class="px-2 py-0.5 rounded bg-purple-100 text-purple-800 border border-purple-300 font-semibold">▲ Tụ chịu quá áp &gt;418V: ${r.cap_overvolt_hours} giờ</span>`);
  if (r.meter_q_dead) hwFlags.push(`<span class="px-2 py-0.5 rounded bg-slate-200 text-slate-800 border border-slate-300 font-bold">🔇 Mất kênh đo Q công tơ</span>`);
  if ((r.kh_penalty_pct || 0) > 0) hwFlags.push(`<span class="px-2 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200 font-semibold">Phạt khách hàng ước tính: +${r.kh_penalty_pct}%</span>`);

  window._cspkDrawerState = { r, d, c24, dudq };
  const esc = (v) => String(v ?? '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const simSteps = [-30, -15, 0, 15, 30, 50];

  return `
    <div id="drCspkBlock" class="bg-slate-50 border border-slate-200 rounded-xl p-4 space-y-3">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div class="font-bold text-slate-800">5. Chẩn đoán Tủ Tụ Bù &amp; Mô phỏng Công suất phản kháng 24 giờ</div>
          <div class="text-[11px] text-slate-500">Ưu tiên xử lý: <b class="text-[#164397] num">${r.cspk_priority_score ?? 0}/100</b> • Vi phạm: <b class="num">${r.cspk_bad_days ?? 0}</b> ngày (Chuỗi liên tiếp: <b class="num">${r.cspk_streak ?? 0}</b> ngày)${dudq !== null && dudq !== undefined ? ` • Độ nhạy áp <b>ΔU/ΔQ ≈ ${dudq} V/kVar</b>` : ''}</div>
        </div>
        <button id="copyCspkZaloBtn" onclick="copyCspkZalo()" class="px-2.5 py-1 rounded-lg bg-[#0068FF] hover:bg-blue-700 text-white text-[11px] font-semibold cursor-pointer" data-tip="Thực hiện thao tác: 💬 Chép Phiếu Zalo.">💬 Chép Phiếu Zalo</button>
      </div>
      ${hwFlags.length ? `<div class="flex flex-wrap gap-1.5 text-[11px]">${hwFlags.join('')}</div>` : ''}
      ${c24.length ? `<div class="bg-white border border-slate-200 rounded-lg p-3"><div class="text-[11px] font-semibold text-slate-600 mb-1.5">Đồ thị 24 giờ: Công suất thực P (kW), Công suất phản kháng Q (kVar) &amp; Điện áp U (V)</div><canvas id="drCspk24hChart" height="115"></canvas></div>` : ''}
      <div class="bg-white border border-slate-200 rounded-lg p-3 space-y-2">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <span class="text-[11px] font-bold text-slate-700">Mô phỏng Đóng/Cắt tụ bù (ΔQ):</span>
          <div class="flex flex-wrap gap-1">${simSteps.map(k => `<button type="button" onclick="runCapSim(${k})" class="cap-sim-btn px-2 py-0.5 rounded border text-[11px] font-semibold cursor-pointer ${k === 0 ? 'bg-[#164397] text-white border-[#164397]' : 'bg-slate-50 text-slate-700 border-slate-300 hover:bg-sky-50'}" data-kvar="${k}" data-tip="Thực hiện thao tác: kVar.">${k > 0 ? '+' + k : k} kVar</button>`).join('')}</div>
        </div>
        <div id="drCapSimResult" class="text-[11px] text-slate-600 num">Chọn bậc công suất tụ (-30 đến +50 kVar) để xem dự báo Q, cosφ và độ biến thiên điện áp ΔU.</div>
      </div>
      <div class="bg-white border border-slate-200 rounded-lg p-3 space-y-2">
        <div class="flex flex-wrap items-center gap-2 text-[11px]">
          <span class="font-bold text-slate-700 shrink-0">Cấu hình Tụ bù hiện có:</span>
          <input id="cspkCapConfig" type="text" value="${esc(r.cap_config)}" placeholder="Ví dụ: 3x15 + 1x10 kVar" class="flex-1 min-w-[180px] border border-slate-300 rounded-lg px-2.5 py-1.5" />
          <button type="button" onclick="saveCspkAction('${esc(r.ma_diem_do)}')" class="px-3 py-1.5 rounded-lg bg-slate-700 hover:bg-slate-800 text-white text-[11px] font-semibold cursor-pointer whitespace-nowrap" data-tip="Thực hiện thao tác: 💾 Lưu cấu hình.">💾 Lưu cấu hình</button>
        </div>
        <div id="cspkSaveMsg" class="text-[11px] text-emerald-700 hidden"></div>
      </div>
    </div>`;
}

function renderCspk24hChart(d, simKvar = 0) {
  const el = document.getElementById('drCspk24hChart');
  const c24 = d?.cspk_24h || [];
  if (!el || !c24.length) return;
  if (charts.drCspk24h) charts.drCspk24h.destroy();
  const datasets = [
    { label: 'P TB (kW)', data: c24.map(x => x.p_kw), borderColor: '#164397', tension: 0.25, yAxisID: 'y' },
    { label: 'Q thực (kVar)', data: c24.map(x => x.q_kvar), borderColor: '#f59e0b', tension: 0.25, yAxisID: 'y' },
    { label: 'U TB (V)', data: c24.map(x => x.u_v || null), borderColor: '#10b981', borderDash: [4, 4], tension: 0.25, yAxisID: 'y1' },
  ];
  if (simKvar !== 0) {
    datasets.push({
      label: `Q sau mô phỏng (${simKvar > 0 ? '+' : ''}${simKvar} kVar)`,
      data: c24.map(x => Number((x.q_kvar - simKvar).toFixed(2))),
      borderColor: '#9333ea',
      borderWidth: 2,
      tension: 0.25,
      yAxisID: 'y',
    });
  }
  charts.drCspk24h = new Chart(el, {
    type: 'line',
    data: { labels: c24.map(x => `${String(x.hour).padStart(2, '0')}h`), datasets },
    options: { animation: false, scales: { y: { position: 'left' }, y1: { position: 'right', grid: { drawOnChartArea: false } } } },
  });
}

function runCapSim(kvar) {
  const st = window._cspkDrawerState;
  if (!st) return;
  document.querySelectorAll('.cap-sim-btn').forEach(b => {
    const active = Number(b.dataset.kvar) === kvar;
    b.className = `cap-sim-btn px-2 py-0.5 rounded border text-[11px] font-semibold cursor-pointer ${active ? 'bg-[#164397] text-white border-[#164397]' : 'bg-slate-50 text-slate-700 border-slate-300 hover:bg-sky-50'}`;
  });
  const r = st.r;
  const p = Number(r.p_at_smax ?? r.p_max ?? 0);
  const q0 = Number(r.q_at_smax ?? 0);
  const q1 = q0 - kvar;
  const s1 = Math.hypot(p, q1);
  const cos1 = s1 > 0 ? (p / s1) : 1;
  const dudq = st.dudq;
  const du = (dudq !== null && dudq !== undefined) ? Number((kvar * dudq).toFixed(1)) : null;
  const out = document.getElementById('drCapSimResult');
  if (out) {
    out.innerHTML = kvar === 0
      ? `Hiện trạng đỉnh Smax: P = <b>${fmt(p, 1)} kW</b> • Q = <b>${fmt(q0, 1)} kVar</b> • cosφ = <b>${fmt(r.cosphi, 2)}</b>.`
      : `Sau khi <b>${kvar > 0 ? 'đóng thêm +' + kvar : 'cắt bớt ' + kvar} kVar</b>: Q đỉnh còn <b>${fmt(q1, 1)} kVar</b> • S đỉnh ≈ <b>${fmt(s1, 1)} kVA</b> • cosφ dự kiến <b>${cos1.toFixed(3)}</b>${du !== null ? ` • Dự báo biến thiên áp <b>${du > 0 ? '+' : ''}${du} V</b>` : ''}.`;
  }
  renderCspk24hChart(st.d, kvar);
}

function copyCspkZalo() {
  const st = window._cspkDrawerState;
  if (!st) return;
  const r = st.r;
  const lines = [
    `[PHIẾU XỬ LÝ BÙ CÔNG SUẤT PHẢN KHÁNG] ${r.ten_dstb} (${r.ma_diem_do})`,
    `• Xuất tuyến: ${r.xt || '—'} | Hệ thống: ${r.he_thong}${r.evn_dia_chi ? ` | Địa chỉ: ${r.evn_dia_chi}` : ''}`,
    `• Điểm ưu tiên: ${r.cspk_priority_score ?? 0}/100 | Vi phạm: ${r.cspk_bad_days ?? 0} ngày (Chuỗi liên tiếp ${r.cspk_streak ?? 0} ngày)`,
    `• Chẩn đoán: ${r.cspk_diag || r.tinh_trang_cspk} | Vị trí bù: ${r.vi_tri_bu}`,
    r.cap_phase_fault ? `• Cảnh báo phần cứng: ${r.cap_phase_fault}` : null,
    r.stuck_contactor ? `• Cảnh báo khởi động từ: Nghi dính khởi động từ / đóng cứng` : null,
    r.cap_hunting ? `• Cảnh báo bộ điều khiển: Đóng cắt tụ liên tục` : null,
    r.meter_q_dead ? `• Công tơ: Mất kênh đo Q` : null,
    `• Đề xuất điều chỉnh: ${r.cspk_kvar_delta > 0 ? '+' + r.cspk_kvar_delta : (r.cspk_kvar_delta || 0)} kVar | cosφ Đỉnh/Kỳ: ${r.cosphi ?? '—'} / ${r.cosphi_ky ?? '—'}`,
    `• Chế độ Đêm / Nắng / Tối: ${r.tba_nq ?? '—'} / ${r.tba_sq ?? '—'} / ${r.tba_pq ?? '—'} kVar`,
  ].filter(Boolean).join('\n');
  navigator.clipboard.writeText(lines).then(() => {
    const btn = document.getElementById('copyCspkZaloBtn');
    if (btn) {
      btn.textContent = '✓ Đã chép Zalo';
      setTimeout(() => { btn.textContent = '💬 Chép Phiếu Zalo'; }, 2000);
    }
  });
}

async function saveCspkAction(code) {
  const prev = window._cspkDrawerState?.r || {};
  const payload = {
    ma_diem_do: code,
    workflow_status: prev.workflow_status || 'Chưa xử lý',
    cap_config: document.getElementById('cspkCapConfig')?.value || '',
    action_date: prev.action_date || '',
    action_note: prev.action_note || '',
  };
  const msgEl = document.getElementById('cspkSaveMsg');
  try {
    const res = await fetch('/api/warehouse/tba-cspk-action', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    if (typeof allTba !== 'undefined') {
      allTba.forEach(x => {
        if (x.ma_diem_do === code) {
          x.workflow_status = payload.workflow_status;
          x.cap_config = payload.cap_config;
          x.action_date = payload.action_date;
          x.action_note = payload.action_note;
        }
      });
      if (typeof renderTbaView === 'function') renderTbaView();
    }
    if (msgEl) {
      msgEl.textContent = '✓ Đã lưu cấu hình tụ bù.';
      msgEl.className = 'text-[11px] text-emerald-700 font-semibold';
      msgEl.classList.remove('hidden');
    }
  } catch (err) {
    if (msgEl) {
      msgEl.textContent = `Lỗi lưu dữ liệu: ${err.message}`;
      msgEl.className = 'text-[11px] text-rose-700 font-semibold';
      msgEl.classList.remove('hidden');
    }
  }
}

async function openAssetHistoryDrawer(code, name) {
  window._remDrawerCtx = null;
  document.getElementById('drNavGroup')?.classList.add('hidden');
  if (!code) return alert('Dòng này chưa có Mã điểm đo để xem lịch sử.');
  const res = await fetch(`/api/master/history/${encodeURIComponent(code)}`).then(r => r.json());
  const rows = res.items || [];
  document.getElementById('drCode').textContent = `SCD TYPE 2 • LỊCH SỬ BIẾN ĐỘNG THIẾT BỊ`;
  document.getElementById('drName').textContent = `${name || code} (${code})`;
  document.getElementById('drMeta').textContent = `${rows.length} phiên bản cấu hình được ghi nhận theo ngày hiệu lực`;
  document.getElementById('drScoreLabel').textContent = 'Phiên bản';
  document.getElementById('drHealth').textContent = rows.length;
  document.getElementById('drContent').innerHTML = `
    <div class="bg-sky-50 border border-sky-200 rounded-xl p-3.5 text-sky-900">
      <b>Bảo toàn dữ liệu lịch sử (SCD Type 2):</b> Khi bạn thay đổi <i>Công suất Sđm</i>, <i>Xuất tuyến</i> hoặc <i>Tài sản</i> trên Master TBA, hệ thống sẽ chốt ngày kết thúc của cấu hình cũ và mở phiên bản mới từ ngày hiệu lực mới — giúp tính toán lại quá khứ không bao giờ bị sai lệch.
    </div>
    <div class="bg-white border border-slate-200 rounded-xl overflow-hidden">
      <table class="w-full text-left text-xs">
        <thead class="bg-slate-50 text-slate-600 border-b border-slate-200">
          <tr><th class="p-2.5" data-tip="Ngày bắt đầu áp dụng phiên bản">Từ ngày</th><th data-tip="Ngày kết thúc (Hiện tại nếu chưa bị thay thế)">Đến ngày</th><th data-tip="Tên trạm trong phiên bản">Tên TBA</th><th data-tip="Xuất tuyến cấp nguồn">XT</th><th class="text-right" data-tip="Công suất định mức (kVA)">Sđm</th><th data-tip="Loại tài sản">Tài sản</th><th data-tip="Ghi chú thay đổi">Lý do</th></tr>
        </thead>
        <tbody class="divide-y divide-slate-100">${rows.map(h => `
          <tr><td class="p-2.5 num font-semibold">${fmtDt(h.effective_from)}</td><td class="num">${h.effective_to ? fmtDt(h.effective_to) : '<span class="text-emerald-700 font-bold">Hiện tại</span>'}</td><td>${h.ten_tba || '—'}</td><td>${h.xt || '—'}</td><td class="text-right num font-bold">${h.sdm ?? '—'}</td><td>${h.tai_san || '—'}</td><td class="text-slate-500">${h.reason || ''}</td></tr>`).join('') || '<tr><td colspan="7" class="p-6 text-center text-slate-400">Chưa có lịch sử thay đổi</td></tr>'}
        </tbody>
      </table>
    </div>`;
  document.getElementById('tbaDrawer').classList.remove('hidden');
}

