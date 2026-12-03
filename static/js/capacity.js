/* Transformer Capacity Optimization, Thermal Aging, Load Transfer & Swap Planner */
function escapeHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

let capState = {
  scope: 'period',
  scenario: 'roi',
  growthPct: 15,
  underloadPct: 35,
  excluded: new Set(),
  subTab: 'plan',
  data: null,
};

function setCapScope(sc) {
  capState.scope = sc;
  document.getElementById('capScopePeriod')?.classList.toggle('bg-[#164397]', sc === 'period');
  document.getElementById('capScopePeriod')?.classList.toggle('text-white', sc === 'period');
  document.getElementById('capScopeAll')?.classList.toggle('bg-[#164397]', sc === 'all_time');
  document.getElementById('capScopeAll')?.classList.toggle('text-white', sc === 'all_time');
  loadCapacityPlan();
}

function setCapScenario(sc) {
  capState.scenario = sc;
  loadCapacityPlan();
}

function setCapSubTab(st) {
  capState.subTab = st;
  renderCapacityView();
}

function jumpToCapPartner(targetTab, searchQuery) {
  capState.subTab = targetTab;
  if (targetTab === 'idle') {
    capIdleFilter.group = 'all';
    capIdleFilter.reason = '';
    capIdleFilter.q = searchQuery || '';
    capIdleFilter.page = 1;
  }
  renderCapacityView();
}

function onCapSliderChange() {
  const gEl = document.getElementById('capGrowthSlider');
  const uEl = document.getElementById('capUnderloadSlider');
  if (gEl) {
    capState.growthPct = Number(gEl.value);
    document.getElementById('capGrowthVal').textContent = `+${capState.growthPct}%`;
  }
  if (uEl) {
    capState.underloadPct = Number(uEl.value);
    document.getElementById('capUnderloadVal').textContent = `≤${capState.underloadPct}%`;
  }
}

function toggleExcludeCapStation(code) {
  if (!code) return;
  if (capState.excluded.has(code)) capState.excluded.delete(code);
  else capState.excluded.add(code);
  loadCapacityPlan();
}

function clearExcludedCapStations() {
  capState.excluded.clear();
  loadCapacityPlan();
}

function _getCapEffectiveDates() {
  let s = document.getElementById('startDate')?.value || '';
  const e = document.getElementById('endDate')?.value || '';
  if (s && e && s === e) {
    const dtE = new Date(`${e}T00:00:00`);
    if (!Number.isNaN(dtE.getTime())) {
      dtE.setDate(dtE.getDate() - 29);
      s = dtE.toISOString().slice(0, 10);
    }
  }
  return { s, e };
}

async function loadCapacityPlan() {
  const { s, e } = _getCapEffectiveDates();
  if (!s || !e) return;
  const subEl = document.getElementById('capSubContent');
  if (subEl) subEl.innerHTML = '<div class="p-6 text-center text-xs text-slate-500">⏳ Đang phân tích &amp; tối ưu hóa phương án...</div>';
  const excl = Array.from(capState.excluded).join(',');
  const url = `/api/capacity/plan?start_date=${s}&end_date=${e}&scope=${capState.scope}&scenario=${capState.scenario}&growth_pct=${capState.growthPct}&underload_max_pct=${capState.underloadPct}&excluded=${encodeURIComponent(excl)}`;
  const expEl = document.getElementById('capExportExcelBtn');
  if (expEl) expEl.href = `/api/capacity/export-excel?start_date=${s}&end_date=${e}&scope=${capState.scope}&scenario=${capState.scenario}&growth_pct=${capState.growthPct}&underload_max_pct=${capState.underloadPct}&excluded=${encodeURIComponent(excl)}`;
  const res = await fetch(url);
  if (!res.ok) return;
  capState.data = await res.json();
  renderCapacityView();
}

function renderCapacityView() {
  const d = capState.data;
  if (!d) return;
  const tc = d.tier_counts || {};
  const cc = d.class_counts || {};
  document.getElementById('capTierBar').innerHTML = [
    ['≥100% Quá tải', tc.ge100 || 0, 'bg-rose-50 border-rose-300 text-rose-800'],
    ['80–99% Mang tải cao', tc['80_99'] || 0, 'bg-amber-50 border-amber-300 text-amber-800'],
    ['45–79% Vùng tối ưu', tc['45_79'] || 0, 'bg-emerald-50 border-emerald-200 text-emerald-800'],
    ['25–44% Non tải', tc['25_44'] || 0, 'bg-sky-50 border-sky-200 text-sky-800'],
    ['<25% Rất non tải', tc.lt25 || 0, 'bg-purple-50 border-purple-200 text-purple-800'],
    ['Lệch pha (Chỉ đảo pha)', cc.fake_unbalance || 0, 'bg-slate-100 border-slate-300 text-slate-700'],
    ['Thiếu bù (Sau bù ổn)', cc.fake_cspk || 0, 'bg-teal-50 border-teal-200 text-teal-800'],
  ].map(([lbl, cnt, cls]) => `<div class="px-2.5 py-1.5 rounded-lg border ${cls} text-xs flex items-center gap-1.5"><span>${lbl}:</span><b class="num">${cnt}</b></div>`).join('');

  const p = d.pareto || {};
  const scMeta = [
    ['zero_capex', '1. Chỉ Hoán đổi & San tải', 'Không cần cấp máy mới — tận dụng máy non tải & kho'],
    ['roi', '2. Tối ưu Chống quá tải & Giảm tổn thất', 'Hoán đổi tối đa + Nâng cấp các trạm thực sự quá tải'],
    ['long_term', '3. Dự phòng Dài hạn (Đón đầu tăng tải)', 'Xử lý luôn cả các trạm 75–95% mới chớm hoặc tăng trưởng'],
  ];
  document.getElementById('capParetoGrid').innerHTML = scMeta.map(([k, title, desc]) => {
    const s = p[k] || {};
    const active = capState.scenario === k;
    return `
      <button type="button" onclick="setCapScenario('${k}')" class="text-left p-3.5 rounded-xl border transition cursor-pointer ${active ? 'bg-[#EFF5FF] border-[#164397] ring-2 ring-[#164397]/30 shadow-sm' : 'bg-white border-slate-200 hover:border-blue-300'}" data-tip="Chọn kịch bản tính toán hoán đổi/nâng công suất MBA (ROI hoàn vốn, chống quá tải, hoặc cắt giảm non tải).">
        <div class="flex items-center justify-between gap-2">
          <span class="font-bold text-xs ${active ? 'text-[#164397]' : 'text-slate-800'}">${title}</span>
          ${active ? '<span class="px-1.5 py-0.5 rounded bg-[#164397] text-white text-[10px] font-bold">Đang chọn</span>' : ''}
        </div>
        <div class="text-[11px] text-slate-500 mt-0.5">${desc}</div>
        <div class="grid grid-cols-4 gap-2 mt-2.5 pt-2 border-t border-slate-200/70 text-[11px] num">
          <div><span class="text-slate-400 block text-[10px]">Giải quyết</span><b>${s.resolved || 0}/${s.total_needs || 0}</b></div>
          <div><span class="text-slate-400 block text-[10px]">Hoán đổi/San</span><b>${(s.swaps || 0) + (s.transfers || 0)}</b></div>
          <div><span class="text-slate-400 block text-[10px]">Cần máy mới</span><b class="${(s.upgrades || 0) > 0 ? 'text-rose-700' : 'text-emerald-700'}">${s.upgrades || 0} máy</b></div>
          <div><span class="text-slate-400 block text-[10px]">Giảm tổn thất</span><b class="text-emerald-700">${fmt(s.loss_save_kwh || 0, 0)} kWh</b></div>
        </div>
      </button>`;
  }).join('');

  const exclEl = document.getElementById('capExcludedBar');
  if (exclEl) {
    if (capState.excluded.size > 0) {
      exclEl.classList.remove('hidden');
      exclEl.innerHTML = `<span>Đang loại <b>${capState.excluded.size}</b> trạm khỏi rổ tối ưu: ${Array.from(capState.excluded).map(c => `<button type="button" onclick="toggleExcludeCapStation('${c}')" class="px-1.5 py-0.5 rounded bg-rose-100 text-rose-800 font-mono text-[10px] mx-0.5 cursor-pointer" data-tip="Loại hoặc khôi phục trạm này khỏi danh sách ứng viên hoán đổi công suất MBA.">${c} ✕</button>`).join('')}</span> <button type="button" onclick="clearExcludedCapStations()" class="underline text-[#164397] font-semibold cursor-pointer ml-2" data-tip="Khôi phục lại toàn bộ các TBA đã tạm loại khỏi bài toán quy hoạch công suất.">Khôi phục hết</button>`;
    } else {
      exclEl.classList.add('hidden');
    }
  }

  document.querySelectorAll('.cap-sub-btn').forEach(b => {
    const on = b.dataset.sub === capState.subTab;
    b.className = `cap-sub-btn px-3 py-1.5 rounded-lg text-xs font-semibold cursor-pointer ${on ? 'bg-[#164397] text-white' : 'bg-slate-100 text-slate-700 hover:bg-slate-200'}`;
  });

  const bodyWrap = document.getElementById('capSubContent');
  if (capState.subTab === 'plan') renderCapPlanTable(bodyWrap, d);
  else if (capState.subTab === 'soft') renderCapSoftAndCustTable(bodyWrap, d);
  else if (capState.subTab === 'idle') renderCapIdleTable(bodyWrap, d);
  else if (capState.subTab === 'feeder') renderCapFeederBalance(bodyWrap, d);
  else if (capState.subTab === 'sandbox') renderCapSandbox(bodyWrap, d);
}

function _ensureCapModal() {
  if (document.getElementById('capAnalysisModal')) return;
  const el = document.createElement('div');
  el.id = 'capAnalysisModal';
  el.className = 'hidden fixed inset-0 bg-slate-900/50 z-50 flex items-center justify-center p-4';
  el.onclick = function (event) { if (event.target === el) el.classList.add('hidden'); };
  el.innerHTML = `
    <div class="bg-white rounded-2xl border border-slate-200 shadow-2xl max-w-3xl w-full max-h-[90vh] flex flex-col p-5 gap-3 text-xs">
      <div class="flex items-center justify-between border-b pb-2.5 shrink-0">
        <div id="capModalTitle" class="font-extrabold text-sm text-[#164397]">Thuyết minh Phê duyệt Đề xuất</div>
        <button type="button" onclick="document.getElementById('capAnalysisModal').classList.add('hidden')" class="px-2.5 py-1 rounded bg-slate-100 hover:bg-slate-200 text-slate-700 font-semibold cursor-pointer" data-tip="Đóng hộp thoại / bảng hiện tại.">✕ Đóng</button>
      </div>
      <div id="capModalBody" class="overflow-y-auto flex-1 pr-1 space-y-2.5 leading-relaxed"></div>
    </div>`;
  document.body.appendChild(el);
}

function renderCapPlanTable(wrap, d) {
  _ensureCapModal();
  const rows = d.actions || [];
  if (!rows.length) {
    wrap.innerHTML = '<div class="p-8 text-center text-slate-500 text-xs">Không có trạm Ngành điện nào vượt ngưỡng cần xử lý công suất trong phạm vi đang chọn. Anh có thể chuyển sang <b>Đỉnh Toàn lịch sử</b> hoặc chọn kịch bản <b>Dự phòng Dài hạn</b> để rà soát sâu hơn.</div>';
    return;
  }
  wrap.innerHTML = `
    <div class="px-4 py-2.5 bg-sky-50/70 border-b border-slate-200 text-[11px] text-slate-700 space-y-1">
      <div><b>Nguyên tắc tối ưu toàn lưới:</b> Ưu tiên <b>San tải 0,4kV</b> (nếu có lộ liên thông xác nhận) → <b>Kho dự phòng</b> → <b>Hoán đổi 1–1 toàn cục</b> (khóa cặp độc lập không đụng hàng, tối đa hóa tổng kWh tổn thất tiết kiệm) → chỉ khi hết nguồn ghép mới <b>Nâng công suất</b>.</div>
      <details class="text-[10px] text-slate-600">
        <summary class="cursor-pointer font-semibold text-[#164397]">📘 Xem công thức kỹ thuật &amp; giải thích các chỉ số trên bảng</summary>
        <div class="mt-1.5 grid grid-cols-1 md:grid-cols-3 gap-2 bg-white p-2 rounded border border-slate-200">
          <div>• <b>Công suất yêu cầu</b> = Công suất đỉnh × (1 + Hệ số dự phòng %); máy nhận đạt chuẩn khi tải dự kiến ≤ 75% (hoặc ≤ 78% ở vòng dự phòng).</div>
          <div>• <b>Loại trừ giải pháp mềm:</b> Thử quy đổi công suất tác dụng đỉnh / 0,95; nếu tải vẫn ≥ 78% thì bù tụ không đủ để chống quá tải.</div>
          <div>• <b>Tổn thất năm (kWh)</b> = (Tổn thất không tải + Tổn thất có tải) × 8.760 giờ; <b>Lão hóa nhiệt</b> tính theo chuẩn IEEE C57.91 (&lt;0,5: Ổn định; ≥1,0: Già hóa nhanh).</div>
        </div>
      </details>
    </div>
    <div class="overflow-x-auto">
      <table class="w-full text-left text-xs">
        <thead class="bg-slate-50 text-slate-600 border-b border-slate-200">
          <tr>
            <th class="p-2.5">Phương án đề xuất</th>
            <th class="p-2">Trạm cần xử lý</th>
            <th class="p-2 text-right">Công suất &amp; % Tải Dự kiến</th>
            <th class="p-2 min-w-[340px]">Phân tích Kỹ thuật, Phương pháp Tính &amp; Hiệu quả Đạt được</th>
            <th class="p-2 text-right">Nguồn máy &amp; Tổn thất</th>
            <th class="p-2">Vật tư &amp; Giờ cắt điện</th>
            <th class="p-2 text-right">Thao tác</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-100">
          ${rows.map((a, idx) => {
            const an = a.analysis || {};
            const inUl = Boolean((d.underload_plan?.items || []).find(u => u.ma_diem_do === a.partner_code));
            const distBadge = a.distance_label ? `<span class="ml-1 px-1.5 py-0.5 rounded bg-sky-50 border border-sky-200 text-sky-800 font-semibold">📍 ${a.distance_label}</span>` : '';
            const partnerLink = a.partner_code && a.partner_code !== 'KHO'
              ? `<div class="mt-1 text-[10px] text-slate-600">Đối ứng: <b>${a.partner_name}</b>${distBadge} (${inUl ? `<button type="button" onclick="jumpToCapPartner('idle','${a.partner_code}')" class="text-[#164397] hover:underline cursor-pointer" data-tip="Nhảy tới xem thông số của TBA đối tác ghép cặp hoán đổi công suất.">Xem bên Non tải</button>` : `<span class="text-slate-500">Đối ứng mở rộng</span>`} • <button type="button" onclick="toggleExcludeCapStation('${a.partner_code}')" class="text-rose-600 hover:underline cursor-pointer" data-tip="Loại hoặc khôi phục trạm này khỏi danh sách ứng viên hoán đổi công suất MBA.">Loại</button>)</div>`
              : '';
            return `
            <tr class="hover:bg-sky-50/50 align-top">
              <td class="p-2.5 font-semibold whitespace-nowrap">${a.type_label}<div class="text-[10px] text-slate-400">Ưu tiên: ${a.risk_score}/100</div></td>
              <td class="p-2"><button type="button" onclick="openDrawer('${a.he_thong}','${a.ma_diem_do}')" class="text-left font-semibold text-[#164397] hover:underline cursor-pointer" data-tip="Mở ngăn kéo Hồ sơ TBA 360° xem biểu đồ P/Q/S, điện áp, dòng 3 pha và lịch sử thiết bị.">${a.ten_dstb}</button>${_remBadgeHtml(a.rem_status)}<div class="text-[10px] text-slate-500 font-mono">${a.ma_diem_do} • XT ${a.xt || '—'}</div>${partnerLink}</td>
              <td class="p-2 text-right num whitespace-nowrap"><div class="font-bold">${a.old_sdm ?? '—'} → <span class="text-emerald-700">${a.new_sdm ?? '—'}</span> kVA</div><div><span class="text-rose-700 font-bold">${a.cur_pct}%</span> → <span class="text-emerald-700 font-bold">${a.new_pct}%</span></div></td>
              <td class="p-2 text-[11px] leading-snug space-y-1.5 min-w-[360px] max-w-lg">
                ${_renderCapStructuredCompact(an, a.ten_dstb)}
                ${(a.alternatives && a.alternatives.length) ? `<details class="mt-1 pt-1 border-t border-slate-200/80"><summary class="cursor-pointer font-bold text-amber-800">🔀 Xem thêm ${a.alternatives.length} phương án dự phòng xếp hạng (#2 → #${a.alternatives.length + 1})</summary><div class="mt-1.5 space-y-1.5">${a.alternatives.map((alt, i) => {
                  const aan = alt.analysis || {};
                  const aloss = alt.loss_save_kwh ? (alt.loss_save_kwh > 0 ? `Giảm ${fmt(alt.loss_save_kwh, 0)} kWh/năm` : `Tăng nhẹ tổn thất không tải +${fmt(Math.abs(alt.loss_save_kwh), 0)} kWh/năm`) : '';
                  return `<details class="bg-slate-50 px-2 py-1.5 rounded border border-slate-200 text-[10px]">
                    <summary class="flex items-center justify-between gap-2 cursor-pointer">
                      <span><b>#${i + 2} ${alt.kind}:</b> ${alt.target_name}${alt.distance_label ? ` <span class="text-sky-700 font-semibold">(📍 ${alt.distance_label})</span>` : ''} → Tải <b>${alt.new_pct}%</b>${alt.partner_new_pct !== null ? ` (Đối ứng ${alt.partner_new_pct}%)` : ''} • ${aloss ? `<b>${aloss}</b> • ` : ''}${alt.capex_m > 0 ? '<b class="text-rose-700">Cấp máy mới</b>' : '<b class="text-emerald-700">Không tốn máy mới</b>'}</span>
                      <span class="flex items-center gap-1 shrink-0"><button type="button" onclick="event.stopPropagation(); openCapAltAnalysisModal(${idx}, ${i})" class="px-1.5 py-0.5 rounded bg-amber-100 border border-amber-300 text-amber-900 font-semibold cursor-pointer" data-tip="Mở bảng phân tích tài chính, tiết kiệm tổn thất không tải/ngắn mạch và thời gian hoàn vốn chi tiết.">📄 Chi tiết</button><button type="button" onclick="event.stopPropagation(); sendCapAltToTeam(${idx}, ${i})" class="px-1.5 py-0.5 rounded bg-emerald-600 text-white font-semibold cursor-pointer" data-tip="Chép nhanh nội dung phương án hoán đổi MBA định dạng gọn để gửi Zalo cho tổ đội thực hiện.">🚀 Chọn</button></span>
                    </summary>
                    <div class="mt-1.5 pt-1.5 border-t border-slate-200 space-y-1.5 text-[10px]">
                      ${_renderCapStructuredCompact(aan, a.ten_dstb)}
                      <div class="text-slate-600 bg-white px-2 py-1 rounded border border-slate-200"><b>• Giờ cắt tối ưu:</b> ${alt.outage_window || '—'}${(alt.checklist && alt.checklist.length) ? ' • <b>Vật tư:</b> ' + alt.checklist.join('; ') : ''}</div>
                    </div>
                  </details>`;
                }).join('')}</div></details>` : ''}
              </td>
              <td class="p-2 text-right num whitespace-nowrap"><div>${a.type === 'upgrade' ? '<b class="text-rose-700">Cấp máy mới</b>' : '<b class="text-emerald-700">Tận dụng lưới</b>'}</div><div class="text-[10px] ${a.loss_save_kwh < 0 ? 'text-amber-700' : 'text-slate-500'}">${a.loss_save_kwh ? (a.loss_save_kwh > 0 ? `Giảm ${fmt(a.loss_save_kwh, 0)}` : `+${fmt(Math.abs(a.loss_save_kwh), 0)} không tải`) + ' kWh/năm' : ''}</div></td>
              <td class="p-2 text-[10px] text-slate-600 max-w-[200px]"><div><b>Giờ cắt:</b> ${a.outage_window}</div>${(a.checklist || []).map(w => `<div>• ${w}</div>`).join('')}</td>
              <td class="p-2 text-right whitespace-nowrap space-y-1">
                <div><button type="button" onclick="openCapAnalysisModal(${idx})" class="px-2 py-1 rounded bg-amber-50 border border-amber-300 text-amber-900 text-[10px] font-semibold cursor-pointer" data-tip="Mở bảng phân tích tài chính, tiết kiệm tổn thất không tải/ngắn mạch và thời gian hoàn vốn chi tiết.">📄 Thuyết minh</button></div>
                <div class="flex flex-wrap justify-end gap-1"><button type="button" onclick="copyCapActionZalo(${idx}, this)" class="px-2 py-1 rounded bg-[#0068FF] text-white text-[10px] font-semibold cursor-pointer" data-tip="Chép nhanh nội dung phương án hoán đổi MBA định dạng gọn để gửi Zalo cho tổ đội thực hiện.">💬 Zalo</button><button type="button" onclick="openLvTransferModal('${a.ma_diem_do}', 'relief')" class="px-2 py-1 rounded bg-sky-600 hover:bg-sky-700 text-white text-[10px] font-semibold cursor-pointer" data-tip="Chuyển thẳng sang Tab 9 để mô phỏng san tải hạ thế 0.4kV cho TBA này.">⚡ San tải 0.4kV</button><button type="button" onclick="sendCapActionToTeam(${idx})" class="px-2 py-1 rounded bg-emerald-600 text-white text-[10px] font-semibold cursor-pointer" data-tip="Thực hiện thao tác: 🚀 Báo Tổ.">🚀 Báo Tổ</button><button type="button" onclick="openCapExecuteModal({ mode: 'action', idx: ${idx} })" class="px-2 py-1 rounded bg-teal-700 hover:bg-teal-800 text-white text-[10px] font-semibold cursor-pointer" data-tip="Thực hiện thao tác: ✅ Đã thi công.">✅ Đã thi công</button><button type="button" onclick="toggleExcludeCapStation('${a.ma_diem_do}')" class="px-2 py-1 rounded bg-slate-200 text-slate-700 text-[10px] font-semibold cursor-pointer" data-tip="Loại hoặc khôi phục trạm này khỏi danh sách ứng viên hoán đổi công suất MBA.">Loại</button></div>
              </td>
            </tr>`;
          }).join('')}
        </tbody>
      </table>
    </div>`;
}

function _fmtCapTs(ts) {
  if (!ts) return '';
  const s = String(ts).trim().replace('T', ' ');
  const m = s.match(/^(\d{4})-(\d{2})-(\d{2})(?:\s+(\d{2}:\d{2}))?/);
  if (!m) return s;
  const dStr = `${m[3]}/${m[2]}/${m[1]}`;
  return m[4] ? `${m[4]} ngày ${dStr}` : `ngày ${dStr}`;
}

function _renderCapStructuredCompact(an, stationName) {
  const s = an?.structured;
  if (!s) {
    return `<div><b class="text-rose-800">• Lý do:</b> ${an?.reason || '—'}</div><div><b class="text-[#164397]">• Phương pháp:</b> ${an?.method || '—'}</div><div><b class="text-emerald-800">• Hiệu quả:</b> ${an?.impact || '—'}</div>`;
  }
  const p = s.partner;
  const faaDesc = s.faa >= 1.0
    ? '<b class="text-rose-700">Già hóa cách điện nhanh</b> (vượt chuẩn 1,0)'
    : (s.faa >= 0.5 ? '<b class="text-amber-700">Cần theo dõi nhiệt</b>' : '<b class="text-emerald-700">Chưa om nhiệt kéo dài</b> (so với chuẩn 1,0)');
  const p95Desc = s.p95_pct >= 80.0
    ? '<b class="text-rose-700">Căng tải thường xuyên</b>'
    : (s.p95_pct >= 60.0 ? '<b class="text-amber-700">Tải nền cao</b>' : '<b class="text-slate-600">Tải nền vừa phải</b>');
  const daysInfo = s.days_total ? ` (${s.days_full_load || 0}/${s.days_total} ngày)` : '';
  const multStr = (1 + (s.growth_pct || 0) / 100).toFixed(2);
  const lossBadge = s.loss_save_kwh > 0
    ? `<span title="Tổng chênh lệch tổn thất không tải + có tải cả 2 chiều trong 8.760 giờ/năm" class="px-1.5 py-0.5 rounded bg-emerald-50 border border-emerald-200 text-emerald-800 font-semibold">⚡ Giảm ${fmt(s.loss_save_kwh, 0)} kWh/năm</span>`
    : (s.loss_save_kwh < 0 ? `<span title="Chênh lệch tổn thất không tải tăng nhẹ do đổi lên cấp công suất lớn hơn" class="px-1.5 py-0.5 rounded bg-amber-50 border border-amber-200 text-amber-800 font-semibold">⚡ Tăng nhẹ tổn thất không tải +${fmt(Math.abs(s.loss_save_kwh), 0)} kWh/năm</span>` : '');
  const effTsStr = _fmtCapTs(s.eff_ts);
  const atTsStr = _fmtCapTs(s.all_time_ts);
  return `
    <div class="space-y-1.5">
      <div class="text-[10px] font-bold text-rose-900">1. Chẩn đoán hiện trạng vận hành:</div>
      <div class="bg-rose-50/40 border border-rose-200/80 rounded p-1.5 text-[10px] space-y-0.5 text-slate-700">
        <div>• <b>Đỉnh kỳ này:</b> <b class="text-rose-700">${s.s_max} kVA (${s.cur_pct}%)</b>${effTsStr ? ` <span class="text-slate-500">(lúc ${effTsStr})</span>` : ''}</div>
        <div>• <b>Đỉnh toàn lịch sử:</b> <b>${s.all_time_smax} kVA (${s.all_time_pct}%)</b>${atTsStr ? ` <span class="text-slate-500">(lúc ${atTsStr})</span>` : ''}</div>
        <div>• <b>Tần suất mang tải cao:</b> 95% số ngày có tải ≤ <b>${s.p95_pct}%</b> (${p95Desc}) • Đã mang tải ≥80% tổng cộng <b>${s.ov80_hours} giờ</b>${daysInfo}</div>
        <div>• <b>Tình trạng nhiệt cuộn dây (IEEE):</b> Hệ số lão hóa nhiệt = <b>${s.faa}</b> → ${faaDesc}</div>
      </div>
      <div class="text-[10px] text-slate-700 bg-slate-50 px-2 py-1 rounded border border-slate-200">
        <b class="text-[#164397]">2. Loại trừ giải pháp mềm &amp; Tính công suất dự phòng (+${s.growth_pct}%):</b>
        ${s.has_soft_calc ? (s.s_soft_pct >= 78.0 ? `Thử bù cosφ=0,95 → tải vẫn <b>${s.s_soft_pct}%</b> (&ge;78%, không đủ); ` : `Hệ số cosφ đã cao, dư địa bù không đủ xử lý (còn <b>${s.s_soft_pct}%</b>); `) : ''}
        Công suất yêu cầu = ${s.s_max} × ${multStr} = <b>${s.req_kva} kVA</b>
      </div>
      <div class="text-[10px] font-bold text-[#164397]">3. Đối chiếu an toàn 2 chiều &amp; Tổn thất (kWh/năm):</div>
      <table class="w-full text-[10px] border border-slate-200 rounded overflow-hidden bg-white">
        <thead class="bg-slate-100 text-slate-600">
          <tr><th class="px-1.5 py-0.5 text-left">Đối tượng</th><th class="px-1.5 py-0.5 text-right">Công suất</th><th class="px-1.5 py-0.5 text-right">Tải trước → sau</th><th class="px-1.5 py-0.5 text-right">Tổn thất/năm</th><th class="px-1.5 py-0.5 text-right">Đánh giá</th></tr>
        </thead>
        <tbody class="divide-y divide-slate-100">
          <tr>
            <td class="px-1.5 py-0.5 font-semibold text-[#164397] truncate max-w-[130px]" title="${stationName || ''}">Trạm xử lý</td>
            <td class="px-1.5 py-0.5 text-right num">${s.old_sdm}→<b>${s.new_sdm}</b></td>
            <td class="px-1.5 py-0.5 text-right num"><span class="text-rose-700">${s.cur_pct}%</span>→<b class="text-emerald-700">${s.new_pct}%</b></td>
            <td class="px-1.5 py-0.5 text-right num text-slate-600">${s.st_loss_old != null ? `${fmt(s.st_loss_old,0)}→<b>${fmt(s.st_loss_new,0)}</b>` : '—'}</td>
            <td class="px-1.5 py-0.5 text-right text-emerald-700 font-semibold">${s.new_pct <= 75 ? '✓ Đạt' : 'Theo dõi'}</td>
          </tr>
          ${p && p.new_pct !== null && p.new_pct !== undefined ? `<tr>
            <td class="px-1.5 py-0.5 font-semibold text-slate-700 truncate max-w-[130px]" title="${p.name}">${p.name}</td>
            <td class="px-1.5 py-0.5 text-right num">${p.old_sdm ?? '—'}→<b>${p.new_sdm ?? '—'}</b></td>
            <td class="px-1.5 py-0.5 text-right num">${p.all_time_pct !== null && p.all_time_pct !== undefined ? `${p.all_time_pct}%` : '—'}→<b class="text-emerald-700">${p.new_pct}%</b></td>
            <td class="px-1.5 py-0.5 text-right num text-slate-600">${p.loss_old != null ? `${fmt(p.loss_old,0)}→<b>${fmt(p.loss_new,0)}</b>` : '—'}</td>
            <td class="px-1.5 py-0.5 text-right text-emerald-700 font-semibold">${p.new_pct <= 75 ? '✓ An toàn' : 'Cảnh báo'}</td>
          </tr>` : ''}
        </tbody>
      </table>
      <div class="flex flex-wrap gap-1 text-[10px]">
        <span class="px-1.5 py-0.5 rounded ${s.needs_new_mba ? 'bg-rose-50 border border-rose-200 text-rose-800' : 'bg-emerald-50 border border-emerald-200 text-emerald-800'} font-semibold">${s.needs_new_mba ? '📦 Cần 1 máy mới' : '♻️ 0 máy mới (Khóa ghép 1–1 độc lập)'}</span>
        ${lossBadge}
      </div>
    </div>`;
}

function _renderCapAnalysisBlocks(an, outageWindow, checklist, stationName) {
  const s = an?.structured;
  if (!s) {
    return `
      <div class="p-2.5 rounded-lg bg-rose-50 border border-rose-200"><b class="text-rose-900">1. Lý do &amp; Chẩn đoán hiện trạng:</b><div class="mt-1">${an?.reason || '—'}</div></div>
      <div class="p-2.5 rounded-lg bg-blue-50 border border-blue-200"><b class="text-[#164397]">2. Phương pháp tính toán &amp; Đối chiếu 2 chiều:</b><div class="mt-1">${an?.method || '—'}</div></div>
      <div class="p-2.5 rounded-lg bg-emerald-50 border border-emerald-200"><b class="text-emerald-900">3. Hiệu quả Chống quá tải &amp; Giảm tổn thất đạt được:</b><div class="mt-1">${an?.impact || '—'}</div></div>
      <div class="p-2.5 rounded-lg bg-slate-50 border border-slate-200"><b>4. Yêu cầu Vật tư &amp; Khung giờ cắt điện thi công:</b><div>• Khung giờ ít ảnh hưởng nhất: <b>${outageWindow || '—'}</b></div>${(checklist || []).map(w => `<div>• ${w}</div>`).join('')}</div>`;
  }
  const p = s.partner;
  const faaDesc = s.faa >= 1.0
    ? '<span class="text-rose-700 font-bold">Già hóa cách điện nhanh</span>'
    : (s.faa >= 0.5 ? '<span class="text-amber-700 font-semibold">Cần theo dõi nhiệt</span>' : '<span class="text-emerald-700 font-semibold">Chưa om nhiệt kéo dài</span>');
  const p95Desc = s.p95_pct >= 80.0 ? 'Căng tải thường xuyên' : (s.p95_pct >= 60.0 ? 'Tải nền cao' : 'Tải nền vừa phải');
  const daysInfo = s.days_total ? ` (${s.days_full_load || 0}/${s.days_total} ngày)` : '';
  return `
    <div class="p-3 rounded-lg bg-rose-50/70 border border-rose-200 space-y-2">
      <div class="font-bold text-rose-900">1. Chẩn đoán hiện trạng vận hành &amp; Loại trừ giải pháp mềm</div>
      <div class="grid grid-cols-2 sm:grid-cols-5 gap-2 text-[11px]">
        <div class="bg-white p-2 rounded border border-rose-200"><div class="text-[10px] text-slate-500">Đỉnh kỳ phân tích</div><div class="font-bold text-rose-700">${s.s_max} kVA (${s.cur_pct}%)</div>${s.eff_ts ? `<div class="text-[9px] text-slate-500">lúc ${_fmtCapTs(s.eff_ts)}</div>` : ''}</div>
        <div class="bg-white p-2 rounded border border-slate-200"><div class="text-[10px] text-slate-500">Đỉnh toàn lịch sử</div><div class="font-bold text-slate-800">${s.all_time_smax} kVA (${s.all_time_pct}%)</div>${s.all_time_ts ? `<div class="text-[9px] text-slate-500">lúc ${_fmtCapTs(s.all_time_ts)}</div>` : ''}</div>
        <div class="bg-white p-2 rounded border border-slate-200"><div class="text-[10px] text-slate-500">95% số ngày tải</div><div class="font-bold text-slate-800">≤ ${s.p95_pct}%</div><div class="text-[9px] text-slate-500">${p95Desc}</div></div>
        <div class="bg-white p-2 rounded border border-slate-200"><div class="text-[10px] text-slate-500">Mang tải ≥80%</div><div class="font-bold text-slate-800">${s.ov80_hours} giờ</div>${daysInfo ? `<div class="text-[9px] text-slate-500">${daysInfo.trim()}</div>` : ''}</div>
        <div class="bg-white p-2 rounded border border-slate-200"><div class="text-[10px] text-slate-500">Lão hóa nhiệt (chuẩn 1,0)</div><div class="font-bold text-slate-800">${s.faa}</div><div class="text-[9px]">${faaDesc}</div></div>
      </div>
      <div class="text-[11px] text-slate-700 bg-white px-2.5 py-1.5 rounded border border-rose-100">
        <b>• Kiểm tra giải pháp mềm:</b> ${s.has_soft_calc ? (s.s_soft_pct >= 78.0 ? `Giả sử bù công suất phản kháng đạt cosφ = 0,95 thì công suất biểu kiến vẫn còn <b>${s.s_soft_kva} kVA (${s.s_soft_pct}% công suất định mức)</b> ≥ 78% → Không thể xử lý chỉ bằng bù hay đảo pha.` : `Hệ số công suất hiện hữu đã cao (sau giả lập bù cosφ = 0,95 còn <b>${s.s_soft_kva} kVA = ${s.s_soft_pct}%</b>), dư địa bù tụ không đủ giải quyết dứt điểm.`) : 'Phụ tải thực tăng đều trên cả 3 pha → Không thể xử lý chỉ bằng đảo pha.'}
      </div>
    </div>

    <div class="p-3 rounded-lg bg-blue-50/70 border border-blue-200 space-y-2">
      <div class="font-bold text-[#164397]">2. Tính toán Công suất yêu cầu &amp; Đối chiếu an toàn 2 chiều</div>
      <div class="text-[11px] bg-white px-2.5 py-1.5 rounded border border-blue-100">
        <b>• Công thức dự phòng (+${s.growth_pct}%):</b> Công suất yêu cầu = ${s.s_max} × ${(1 + s.growth_pct / 100).toFixed(2)} = <b class="text-[#164397]">${s.req_kva} kVA</b> (ngưỡng vận hành chuẩn ≤ 75% công suất định mức)
      </div>
      <table class="w-full text-[11px] bg-white border border-blue-200 rounded overflow-hidden">
        <thead class="bg-[#164397] text-white">
          <tr><th class="p-2 text-left">Hạng mục</th><th class="p-2 text-right">Công suất cũ → mới</th><th class="p-2 text-right">Tải trước → sau</th><th class="p-2 text-right">Tổn thất/năm (kWh)</th><th class="p-2 text-right">Kết luận an toàn</th></tr>
        </thead>
        <tbody class="divide-y divide-slate-200">
          <tr>
            <td class="p-2 font-semibold text-[#164397]">Trạm cần xử lý: ${stationName || ''}</td>
            <td class="p-2 text-right num">${s.old_sdm} → <b>${s.new_sdm} kVA</b></td>
            <td class="p-2 text-right num"><span class="text-rose-700 font-bold">${s.cur_pct}%</span> → <b class="text-emerald-700">${s.new_pct}%</b></td>
            <td class="p-2 text-right num text-slate-600">${s.st_loss_old != null ? `${fmt(s.st_loss_old,0)} → <b>${fmt(s.st_loss_new,0)}</b>` : '—'}</td>
            <td class="p-2 text-right font-semibold ${s.new_pct <= 75 ? 'text-emerald-700' : 'text-amber-700'}">${s.new_pct <= 75 ? '✓ Đạt chuẩn (≤75%)' : 'Cần theo dõi'}</td>
          </tr>
          ${p && p.new_pct !== null && p.new_pct !== undefined ? `<tr>
            <td class="p-2 font-semibold text-slate-800">Trạm đối ứng: ${p.name}</td>
            <td class="p-2 text-right num">${p.old_sdm ?? '—'} → <b>${p.new_sdm ?? '—'} kVA</b></td>
            <td class="p-2 text-right num">${p.all_time_pct !== null && p.all_time_pct !== undefined ? `Đỉnh lịch sử ${p.all_time_pct}%` : '—'} → <b class="text-emerald-700">${p.new_pct}%</b></td>
            <td class="p-2 text-right num text-slate-600">${p.loss_old != null ? `${fmt(p.loss_old,0)} → <b>${fmt(p.loss_new,0)}</b>` : '—'}</td>
            <td class="p-2 text-right font-semibold ${p.new_pct <= 75 ? 'text-emerald-700' : 'text-rose-700'}">${p.new_pct <= 75 ? '✓ An toàn cả mùa nắng' : 'Vượt ngưỡng'}</td>
          </tr>` : ''}
        </tbody>
      </table>
    </div>

    <div class="p-3 rounded-lg bg-emerald-50/70 border border-emerald-200 space-y-2">
      <div class="font-bold text-emerald-900">3. Hiệu quả Chống quá tải &amp; Giảm tổn thất đạt được</div>
      <div class="grid grid-cols-1 sm:grid-cols-3 gap-2 text-[11px]">
        <div class="bg-white p-2 rounded border border-emerald-200"><div class="text-[10px] text-slate-500">Mức độ giảm tải</div><div class="font-bold text-emerald-700">${s.cur_pct}% → ${s.new_pct}% (giảm ${(s.cur_pct - s.new_pct).toFixed(1)} điểm %)</div></div>
        <div class="bg-white p-2 rounded border border-emerald-200"><div class="text-[10px] text-slate-500">Nhu cầu máy mới</div><div class="font-bold ${s.needs_new_mba ? 'text-rose-700' : 'text-emerald-700'}">${s.needs_new_mba ? `Cần cấp mới 1 máy ${s.new_sdm} kVA` : '0 máy mới (Khóa ghép 1–1 độc lập)'}</div></div>
        <div class="bg-white p-2 rounded border border-emerald-200"><div class="text-[10px] text-slate-500">Hiệu quả tổn thất điện năng</div><div class="font-bold ${s.loss_save_kwh >= 0 ? 'text-emerald-700' : 'text-amber-700'}">${s.loss_save_kwh >= 0 ? `Giảm ~${fmt(s.loss_save_kwh, 0)} kWh/năm` : `Tăng nhẹ tổn thất không tải +${fmt(Math.abs(s.loss_save_kwh), 0)} kWh/năm`}</div></div>
      </div>
    </div>

    <div class="p-3 rounded-lg bg-slate-50 border border-slate-200 space-y-1">
      <div class="font-bold text-slate-800">4. Yêu cầu Vật tư &amp; Khung giờ cắt điện thi công</div>
      <div class="text-[11px]">• Khung giờ ít ảnh hưởng phụ tải nhất: <b>${outageWindow || '—'}</b></div>
      ${(checklist || []).map(w => `<div class="text-[11px]">• ${w}</div>`).join('')}
    </div>`;
}

function openCapAnalysisModal(idx) {
  _ensureCapModal();
  const a = (capState.data?.actions || [])[idx];
  if (!a) return;
  const an = a.analysis || {};
  document.getElementById('capModalTitle').textContent = `Thuyết minh Phê duyệt (Phương án #1): ${a.ten_dstb} (${a.ma_diem_do})`;
  document.getElementById('capModalBody').innerHTML = `
    ${_renderCapAnalysisBlocks(an, a.outage_window, a.checklist, a.ten_dstb)}
    ${(a.alternatives && a.alternatives.length) ? `<div class="p-3 rounded-lg bg-amber-50/70 border border-amber-200"><b class="text-amber-900">5. Các phương án dự phòng xếp theo thứ tự ưu tiên (bấm để xem phân tích đầy đủ):</b><div class="mt-2 space-y-1.5">${a.alternatives.map((alt, i) => {
      const aan = alt.analysis || {};
      const aloss = alt.loss_save_kwh ? (alt.loss_save_kwh > 0 ? `Giảm ${fmt(alt.loss_save_kwh, 0)} kWh/năm` : `+${fmt(Math.abs(alt.loss_save_kwh), 0)} ΔP₀ kWh/năm`) : '';
      return `<details class="bg-white px-2.5 py-2 rounded border border-amber-200 text-[11px]">
        <summary class="flex items-center justify-between gap-2 cursor-pointer">
          <span><b>#${i + 2} ${alt.kind}:</b> ${alt.target_name} • Tải dự kiến <b>${alt.new_pct}%</b>${alt.partner_new_pct !== null ? ` (Đối ứng ${alt.partner_new_pct}%)` : ''} • ${aloss ? `<b>${aloss}</b> • ` : ''}${alt.capex_m > 0 ? '<b class="text-rose-700">Cấp máy mới</b>' : '<b class="text-emerald-700">Không cần máy mới</b>'}</span>
          <span class="flex items-center gap-1 shrink-0"><button type="button" onclick="event.stopPropagation(); openCapAltAnalysisModal(${idx}, ${i})" class="px-2 py-0.5 rounded bg-amber-100 border border-amber-300 text-amber-900 text-[10px] font-semibold cursor-pointer" data-tip="Mở bảng phân tích tài chính, tiết kiệm tổn thất không tải/ngắn mạch và thời gian hoàn vốn chi tiết.">📄 Mở riêng</button><button type="button" onclick="event.stopPropagation(); sendCapAltToTeam(${idx}, ${i})" class="px-2 py-0.5 rounded bg-emerald-600 text-white text-[10px] font-semibold cursor-pointer" data-tip="Chép nhanh nội dung phương án hoán đổi MBA định dạng gọn để gửi Zalo cho tổ đội thực hiện.">🚀 Chọn Báo Tổ</button><button type="button" onclick="event.stopPropagation(); openCapExecuteModal({ mode: 'alt', idx: ${idx}, altIdx: ${i} })" class="px-2 py-0.5 rounded bg-teal-700 text-white text-[10px] font-semibold cursor-pointer" data-tip="Thực hiện thao tác: ✅ Đã thi công.">✅ Đã thi công</button></span>
        </summary>
        <div class="mt-2 pt-2 border-t border-amber-100 space-y-2">
          ${_renderCapStructuredCompact(aan, a.ten_dstb)}
          <div class="text-[10px] text-slate-600 bg-slate-50 px-2 py-1 rounded border border-slate-200"><b>• Giờ cắt tối ưu:</b> ${alt.outage_window || '—'}${(alt.checklist && alt.checklist.length) ? ' • <b>Vật tư:</b> ' + alt.checklist.join('; ') : ''}</div>
        </div>
      </details>`;
    }).join('')}</div></div>` : ''}`;
  document.getElementById('capAnalysisModal').classList.remove('hidden');
}

function openCapAltAnalysisModal(idx, altIdx) {
  _ensureCapModal();
  const a = (capState.data?.actions || [])[idx];
  const alt = a?.alternatives?.[altIdx];
  if (!a || !alt) return;
  const aan = alt.analysis || {};
  document.getElementById('capModalTitle').textContent = `Thuyết minh Phương án Dự phòng #${altIdx + 2}: ${a.ten_dstb} (${a.ma_diem_do})`;
  document.getElementById('capModalBody').innerHTML = `
    <div class="p-2.5 rounded-lg bg-amber-50 border border-amber-200 text-xs flex items-center justify-between gap-2">
      <div><b>Phương án #${altIdx + 2}:</b> ${alt.kind} — <b>${alt.target_name}</b> (${a.old_sdm} → ${alt.new_sdm} kVA)</div>
      <div class="flex gap-1.5 shrink-0">
        <button type="button" onclick="openCapAnalysisModal(${idx})" class="px-2 py-1 rounded bg-white border border-slate-300 text-slate-700 text-[10px] font-semibold cursor-pointer" data-tip="Mở bảng phân tích tài chính, tiết kiệm tổn thất không tải/ngắn mạch và thời gian hoàn vốn chi tiết.">← Về Phương án #1</button>
        <button type="button" onclick="sendCapAltToTeam(${idx}, ${altIdx})" class="px-2 py-1 rounded bg-emerald-600 text-white text-[10px] font-semibold cursor-pointer" data-tip="Chép nhanh nội dung phương án hoán đổi MBA định dạng gọn để gửi Zalo cho tổ đội thực hiện.">🚀 Chọn Báo Tổ</button>
        <button type="button" onclick="openCapExecuteModal({ mode: 'alt', idx: ${idx}, altIdx: ${altIdx} })" class="px-2 py-1 rounded bg-teal-700 text-white text-[10px] font-semibold cursor-pointer" data-tip="Thực hiện thao tác: ✅ Xác nhận Đã thi công.">✅ Xác nhận Đã thi công</button>
      </div>
    </div>
    ${_renderCapAnalysisBlocks(aan, alt.outage_window, alt.checklist, a.ten_dstb)}`;
  document.getElementById('capAnalysisModal').classList.remove('hidden');
}

async function sendCapAltToTeam(idx, altIdx) {
  const a = (capState.data?.actions || [])[idx];
  const alt = a?.alternatives?.[altIdx];
  if (!a || !alt) return;
  const todayStr = new Date().toISOString().slice(0, 10);
  const res = await fetch('/api/remediations', {
    method: 'PUT', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      ma_diem_do: a.ma_diem_do, issue_category: 'overload_mba', status: 'planned',
      planned_date: todayStr, action_taken: `${alt.kind}: ${alt.target_name} (${a.old_sdm} → ${alt.new_sdm} kVA)`,
      target_ma_diem_do: alt.target_code || null,
      new_sdm: alt.new_sdm || null,
      note: `Tải dự kiến ${alt.new_pct}% | Giờ cắt ${alt.outage_window}`,
    }),
  });
  if (!res.ok) return alert('Lỗi chuyển sang Báo Tổ');
  alert(`Đã chọn phương án #${altIdx + 2} cho ${a.ten_dstb} vào danh sách Đã báo Tổ!`);
  loadCapacityPlan();
  if (typeof loadWarehouseData === 'function') loadWarehouseData();
}

function renderCapSoftAndCustTable(wrap, d) {
  const soft = d.soft_fixes || [];
  const cust = d.customer_alerts || [];
  wrap.innerHTML = `
    <div class="p-4 space-y-4">
      <div>
        <div class="font-bold text-xs text-slate-800 mb-2">1. Nhóm Quá tải giả / Chuyển lưới tạm — Không cần thay MBA (${soft.length} trạm)</div>
        <div class="overflow-x-auto border border-slate-200 rounded-lg">
          <table class="w-full text-left text-xs">
            <thead class="bg-slate-50 text-slate-600 border-b"><tr><th class="p-2">Trạm</th><th class="p-2">Xuất tuyến</th><th class="p-2 text-right">Công suất</th><th class="p-2 text-right">% Tải</th><th class="p-2 text-right">Lệch pha Io%</th><th class="p-2 text-right">cosφ</th><th class="p-2">Kết luận kỹ thuật</th></tr></thead>
            <tbody class="divide-y divide-slate-100">${soft.map(x => `<tr onclick="openDrawer('${x.he_thong}','${x.ma_diem_do}')" class="hover:bg-sky-50 cursor-pointer"><td class="p-2 font-semibold text-[#164397]">${x.ten_dstb}</td><td class="p-2">${x.xt || '—'}</td><td class="p-2 text-right num">${x.sdm}</td><td class="p-2 text-right num">${x.eff_pct}%</td><td class="p-2 text-right num">${fmt(x.io_pct, 1)}%</td><td class="p-2 text-right num">${fmt(x.cosphi, 2)}</td><td class="p-2">${x.cap_label}</td></tr>`).join('') || '<tr><td colspan="7" class="p-4 text-center text-slate-400">Không có</td></tr>'}</tbody>
          </table>
        </div>
      </div>
      <div>
        <div class="font-bold text-xs text-slate-800 mb-2">2. TBA Khách hàng mang tải ≥ 80% — Tách riêng để nhắc KH (${cust.length} trạm)</div>
        <div class="overflow-x-auto border border-slate-200 rounded-lg">
          <table class="w-full text-left text-xs">
            <thead class="bg-slate-50 text-slate-600 border-b"><tr><th class="p-2">Mã điểm đo</th><th class="p-2">Tên trạm khách hàng</th><th class="p-2">Xuất tuyến</th><th class="p-2 text-right">Công suất</th><th class="p-2 text-right">Công suất đỉnh</th><th class="p-2 text-right">% Tải</th></tr></thead>
            <tbody class="divide-y divide-slate-100">${cust.map(c => `<tr><td class="p-2 font-mono">${c.ma_diem_do}</td><td class="p-2 font-semibold">${c.ten_dstb}</td><td class="p-2">${c.xt || '—'}</td><td class="p-2 text-right num">${c.sdm}</td><td class="p-2 text-right num">${c.eff_smax}</td><td class="p-2 text-right num font-bold text-rose-700">${c.eff_pct}%</td></tr>`).join('') || '<tr><td colspan="6" class="p-4 text-center text-slate-400">Không có TBA Khách hàng mang tải cao</td></tr>'}</tbody>
          </table>
        </div>
      </div>
    </div>`;
}

let capIdleFilter = { group: 'all', reason: '', xt: '', phase: '', sdm: '', sort: 'save_desc', pageSize: 20, page: 1, q: '' };

function setCapIdleFilter(group, reason) {
  capIdleFilter.group = group || 'all';
  capIdleFilter.reason = reason || '';
  capIdleFilter.page = 1;
  if (capState.data) renderCapIdleTable(document.getElementById('capSubContent'), capState.data);
}

function resetCapIdleFilters() {
  capIdleFilter = { group: 'all', reason: '', xt: '', phase: '', sdm: '', sort: 'save_desc', pageSize: 20, page: 1, q: '' };
  if (capState.data) renderCapIdleTable(document.getElementById('capSubContent'), capState.data);
}

async function sendCapIdleToTeam(code) {
  const items = capState.data?.underload_plan?.items || [];
  const u = items.find(x => x.ma_diem_do === code);
  if (!u) return;
  const todayStr = new Date().toISOString().slice(0, 10);
  const res = await fetch('/api/remediations', {
    method: 'PUT', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      ma_diem_do: u.ma_diem_do, issue_category: 'overload_mba', status: 'planned',
      planned_date: todayStr, action_taken: `${u.action_label}: ${u.target_name} (${u.old_sdm} → ${u.new_sdm} kVA)`,
      note: `Tải sau xử lý ${u.new_pct}% | Tiết kiệm ${fmt(u.loss_save_kwh, 0)} kWh/năm | Giờ cắt ${u.outage_window}`,
    }),
  });
  if (!res.ok) return alert('Lỗi chuyển sang Báo Tổ');
  alert(`Đã đưa ${u.ten_dstb} vào danh sách Đã báo Tổ!`);
  loadCapacityPlan();
  if (typeof loadWarehouseData === 'function') loadWarehouseData();
}

function openCapIdleDetailModal(code) {
  _ensureCapModal();
  const items = capState.data?.underload_plan?.items || [];
  const u = items.find(x => x.ma_diem_do === code);
  if (!u) return;
  const m = u.metrics || {};
  document.getElementById('capModalTitle').textContent = `Báo cáo Chi tiết Trạm Non tải: ${u.ten_dstb} (${u.ma_diem_do})`;
  document.getElementById('capModalBody').innerHTML = `
    <div class="p-3 rounded-lg ${u.status_group === 'treated' ? 'bg-emerald-50 border-emerald-200' : 'bg-amber-50 border-amber-200'} border space-y-2">
      <div class="font-bold text-sm ${u.status_group === 'treated' ? 'text-emerald-900' : 'text-amber-900'}">${u.action_label}</div>
      <div class="text-xs text-slate-700"><b>Đích xử lý / Kết luận:</b> ${u.target_name}</div>
    </div>
    <div class="p-3 rounded-lg bg-slate-50 border border-slate-200 space-y-2">
      <div class="font-bold text-slate-800">1. Thông số vận hành &amp; Dữ liệu đo đếm thực tế</div>
      <div class="grid grid-cols-2 sm:grid-cols-3 gap-2 text-[11px]">
        <div class="bg-white p-2 rounded border border-slate-200"><div class="text-[10px] text-slate-500">Công suất định mức</div><div class="font-bold">${u.old_sdm} kVA (${u.loai_mba})</div></div>
        <div class="bg-white p-2 rounded border border-slate-200"><div class="text-[10px] text-slate-500">Đỉnh kỳ này</div><div class="font-bold">${m.s_max} kVA (${u.cur_pct}%)</div>${m.eff_ts ? `<div class="text-[9px] text-slate-500">${_fmtCapTs(m.eff_ts)}</div>` : ''}</div>
        <div class="bg-white p-2 rounded border border-slate-200"><div class="text-[10px] text-slate-500">Đỉnh toàn lịch sử</div><div class="font-bold">${m.all_time_smax} kVA (${u.all_time_pct}%)</div>${m.all_time_ts ? `<div class="text-[9px] text-slate-500">${_fmtCapTs(m.all_time_ts)}</div>` : ''}</div>
        <div class="bg-white p-2 rounded border border-slate-200"><div class="text-[10px] text-slate-500">95% số ngày tải</div><div class="font-bold">≤ ${m.p95_pct}%</div></div>
        <div class="bg-white p-2 rounded border border-slate-200"><div class="text-[10px] text-slate-500">Xu hướng tải &amp; Độ đầy đủ</div><div class="font-bold">${m.trend_pct >= 0 ? '+' : ''}${m.trend_pct}% • ${m.completeness_pct}% (${m.days_total} ngày)</div></div>
        <div class="bg-white p-2 rounded border border-slate-200"><div class="text-[10px] text-slate-500">Tổn thất không tải / có tải</div><div class="font-bold text-amber-800">${fmt(m.no_load_kwh_yr, 0)} / ${fmt(m.load_loss_kwh_yr, 0)} kWh/năm</div></div>
      </div>
    </div>
    <div class="p-3 rounded-lg bg-blue-50/70 border border-blue-200 space-y-1.5 text-[11px]">
      <div class="font-bold text-[#164397]">2. Chẩn đoán &amp; Giải trình nguyên nhân chi tiết</div>
      <div><b>• Hiện trạng:</b> ${u.diagnosis}</div>
      <div><b>• Nguyên nhân &amp; Tính toán kỹ thuật:</b> ${u.reason_detail}</div>
      <div><b>• Hiệu quả / Kết luận:</b> ${u.impact_detail}</div>
    </div>
    <div class="p-3 rounded-lg bg-slate-50 border border-slate-200 space-y-1 text-[11px]">
      <div class="font-bold text-slate-800">3. Khung giờ cắt điện &amp; Khuyến nghị thực hiện</div>
      <div>• Khung giờ phù hợp: <b>${u.outage_window}</b></div>
      ${(u.checklist || []).map(w => `<div>• ${w}</div>`).join('')}
    </div>`;
  document.getElementById('capAnalysisModal').classList.remove('hidden');
}

function _getFilteredIdleItems(d) {
  const allItems = (d?.underload_plan?.items) || [];
  const qLow = (capIdleFilter.q || '').trim().toLowerCase();
  const filtered = allItems.filter(u => {
    if (capIdleFilter.group !== 'all' && u.status_group !== capIdleFilter.group) return false;
    if (capIdleFilter.reason && u.action_label !== capIdleFilter.reason && !u.action_label.includes(capIdleFilter.reason)) return false;
    if (capIdleFilter.xt && (u.xt || '') !== capIdleFilter.xt) return false;
    if (capIdleFilter.phase) {
      const ph = u.loai_mba === '1 pha' ? '1 pha' : '3 pha';
      if (ph !== capIdleFilter.phase) return false;
    }
    if (capIdleFilter.sdm && String(u.old_sdm) !== capIdleFilter.sdm) return false;
    if (qLow && !(`${u.ten_dstb} ${u.ma_diem_do} ${u.xt} ${u.reason_detail} ${u.action_label}`.toLowerCase().includes(qLow))) return false;
    return true;
  });
  filtered.sort((a, b) => {
    if (capIdleFilter.sort === 'noload_desc') return (b.no_load_kwh_yr || 0) - (a.no_load_kwh_yr || 0);
    if (capIdleFilter.sort === 'pct_asc') return (a.cur_pct || 0) - (b.cur_pct || 0);
    if (capIdleFilter.sort === 'sdm_desc') return (b.old_sdm || 0) - (a.old_sdm || 0);
    return (b.loss_save_kwh || 0) - (a.loss_save_kwh || 0) || (b.no_load_kwh_yr || 0) - (a.no_load_kwh_yr || 0);
  });
  return filtered;
}

function renderCapIdleRows() {
  const tbody = document.getElementById('capIdleTbody');
  const pager = document.getElementById('capIdlePager');
  if (!tbody || !capState.data) return;
  const filtered = _getFilteredIdleItems(capState.data);
  const ps = capIdleFilter.pageSize === 0 ? 0 : (capIdleFilter.pageSize || 20);
  const total = filtered.length;
  const totalPages = ps === 0 ? 1 : Math.max(1, Math.ceil(total / ps));
  if (capIdleFilter.page > totalPages) capIdleFilter.page = totalPages;
  const startIdx = ps === 0 ? 0 : (capIdleFilter.page - 1) * ps;
  const slice = ps === 0 ? filtered : filtered.slice(startIdx, startIdx + ps);

  tbody.innerHTML = slice.map(u => {
    const m = u.metrics || {};
    const badgeCls = u.status_group === 'treated'
      ? 'bg-emerald-50 text-emerald-800 border border-emerald-200'
      : (u.status_group === 'ready_pool' ? 'bg-sky-50 text-sky-900 border border-sky-200' : 'bg-amber-50 text-amber-900 border border-amber-200');
    const detailTitle = u.status_group === 'treated'
      ? 'Phương án & Tính toán'
      : (u.status_group === 'ready_pool' ? 'Điều kiện & Nguồn máy chờ' : 'Nguyên nhân không xử lý');
    const detailColor = u.status_group === 'treated'
      ? 'text-[#164397]'
      : (u.status_group === 'ready_pool' ? 'text-sky-900' : 'text-amber-900');
    return `
    <tr class="hover:bg-sky-50/40 align-top">
      <td class="p-2 whitespace-nowrap"><span class="inline-block px-2 py-0.5 rounded text-[10px] font-bold ${badgeCls}">${u.action_label}</span>${u.partner_code ? `<div class="mt-1"><button type="button" onclick="jumpToCapPartner('plan','')" class="text-[10px] text-[#164397] hover:underline cursor-pointer" data-tip="Nhảy tới xem thông số của TBA đối tác ghép cặp hoán đổi công suất.">🔗 Xem bên Quá tải (${u.partner_name})</button></div>` : ''}</td>
      <td class="p-2"><button type="button" onclick="openDrawer('${u.he_thong}','${u.ma_diem_do}')" class="text-left font-semibold text-[#164397] hover:underline cursor-pointer" data-tip="Mở ngăn kéo Hồ sơ TBA 360° xem biểu đồ P/Q/S, điện áp, dòng 3 pha và lịch sử thiết bị.">${u.ten_dstb}</button>${_remBadgeHtml(u.rem_status)}<div class="text-[10px] text-slate-500 font-mono">${u.ma_diem_do} • Xuất tuyến ${u.xt || '—'}</div></td>
      <td class="p-2 text-right num whitespace-nowrap"><div class="font-bold">${u.old_sdm} → <span class="${u.status_group === 'untreated' ? 'text-slate-700' : 'text-emerald-700'}">${u.new_sdm} kVA</span></div><div class="text-[10px]">Kỳ này: <b>${u.cur_pct}%</b> • Lịch sử: <b>${u.all_time_pct}%</b></div>${u.status_group !== 'untreated' ? `<div class="text-[10px] text-emerald-700 font-bold">Dự kiến: ${u.new_pct}%</div>` : ''}</td>
      <td class="p-2 text-[11px] leading-snug space-y-1 max-w-xl">
        <div class="flex flex-wrap gap-1 text-[10px]">
          <span title="95% số ngày theo dõi có đỉnh tải từ mức này trở xuống" class="px-1.5 py-0.5 rounded bg-slate-100 border border-slate-200">95% số ngày tải ≤ <b>${m.p95_pct}%</b></span>
          <span title="So sánh tải trung bình nửa cuối kỳ so với nửa đầu kỳ (tỷ lệ % có thể phóng đại khi tải nền rất nhỏ)" class="px-1.5 py-0.5 rounded bg-slate-100 border border-slate-200">Xu hướng: <b>${m.trend_pct >= 0 ? '+' : ''}${m.trend_pct}%</b>${(u.cur_pct <= 5.0 && m.trend_pct > 50) ? ' <span class="text-slate-500">(nền tải rất nhỏ)</span>' : ''}</span>
          <span title="Tỷ lệ số mẫu đo thu thập được trong kỳ (yêu cầu ≥ 70% để đủ tin cậy)" class="px-1.5 py-0.5 rounded bg-slate-100 border border-slate-200">Đủ dữ liệu: <b>${m.completeness_pct}%</b> (${m.days_total || 0} ngày)</span>
          <span title="Tổn thất lõi thép không tải quanh năm ΔP₀ × 8.760h" class="px-1.5 py-0.5 rounded bg-amber-50 border border-amber-200 text-amber-900">Không tải: <b>${fmt(u.no_load_kwh_yr, 0)} kWh/năm</b></span>
        </div>
        <div><b class="text-slate-700">• Hiện trạng:</b> ${u.diagnosis}${m.all_time_ts ? ` <span class="text-slate-500">(Đỉnh lịch sử lúc ${_fmtCapTs(m.all_time_ts)})</span>` : ''}</div>
        <div><b class="${detailColor}">• ${detailTitle}:</b> ${u.reason_detail}</div>
        <div><b class="text-emerald-800">• Kết luận:</b> ${u.impact_detail}</div>
      </td>
      <td class="p-2 text-right num whitespace-nowrap"><div class="${u.loss_save_kwh > 0 ? (u.status_group === 'ready_pool' ? 'text-sky-700 font-semibold' : 'text-emerald-700 font-bold') : 'text-slate-500'}">${u.loss_save_kwh > 0 ? (u.status_group === 'ready_pool' ? `Tiềm năng ${fmt(u.loss_save_kwh, 0)}` : `Giảm ${fmt(u.loss_save_kwh, 0)}`) : 'Giữ nguyên'}</div><div class="text-[10px] text-slate-500">Không tải: ${fmt(u.no_load_kwh_yr, 0)}</div></td>
      <td class="p-2 text-right whitespace-nowrap space-y-1"><div><button type="button" onclick="openCapIdleDetailModal('${u.ma_diem_do}')" class="px-2 py-1 rounded bg-amber-50 border border-amber-300 text-amber-900 text-[10px] font-semibold cursor-pointer" data-tip="Thực hiện thao tác: 📄 Chi tiết.">📄 Chi tiết</button></div>${u.status_group === 'treated' ? `<div class="flex justify-end gap-1"><button type="button" onclick="sendCapIdleToTeam('${u.ma_diem_do}')" class="px-2 py-1 rounded bg-emerald-600 text-white text-[10px] font-semibold cursor-pointer" data-tip="Thực hiện thao tác: 🚀 Báo Tổ.">🚀 Báo Tổ</button><button type="button" onclick="openCapExecuteModal({ mode: 'idle', code: '${u.ma_diem_do}' })" class="px-2 py-1 rounded bg-teal-700 text-white text-[10px] font-semibold cursor-pointer" data-tip="Thực hiện thao tác: ✅ Đã thi công.">✅ Đã thi công</button></div>` : ''}</td>
    </tr>`;
  }).join('') || '<tr><td colspan="6" class="p-6 text-center text-slate-400">Không có trạm nào khớp bộ lọc.</td></tr>';

  if (pager) {
    const showFrom = total === 0 ? 0 : startIdx + 1;
    const showTo = ps === 0 ? total : Math.min(total, startIdx + ps);
    pager.innerHTML = `
      <span>Đang hiển thị <b>${showFrom}–${showTo}</b> / <b>${total}</b> trạm khớp điều kiện</span>
      <div class="flex items-center gap-1.5">
        <button type="button" ${capIdleFilter.page <= 1 ? 'disabled' : ''} onclick="capIdleFilter.page--; renderCapIdleRows()" class="px-2 py-1 rounded border border-slate-300 bg-white disabled:opacity-40 cursor-pointer" data-tip="Thực hiện thao tác: ← Trang trước.">← Trang trước</button>
        <span>Trang <b>${capIdleFilter.page}</b> / ${totalPages}</span>
        <button type="button" data-tip="Chuyển sang trang tiếp theo của danh sách TBA non tải." ${capIdleFilter.page >= totalPages ? 'disabled' : ''} onclick="capIdleFilter.page++; renderCapIdleRows()" class="px-2 py-1 rounded border border-slate-300 bg-white disabled:opacity-40 cursor-pointer">Trang sau →</button>
      </div>`;
  }
}

function renderCapIdleTable(wrap, d) {
  const up = d.underload_plan || { summary: {}, items: [] };
  const sum = up.summary || {};
  const allItems = up.items || [];
  const xts = Array.from(new Set(allItems.map(u => u.xt).filter(Boolean))).sort();
  const sdms = Array.from(new Set(allItems.map(u => Number(u.old_sdm)).filter(Boolean))).sort((a, b) => b - a);
  const reasonChips = Object.entries(sum.reason_counts || {}).sort((a, b) => b[1] - a[1]);
  const recChips = Object.entries(sum.recovered_sizes || {});
  const hasFilter = capIdleFilter.group !== 'all' || capIdleFilter.reason || capIdleFilter.xt || capIdleFilter.phase || capIdleFilter.sdm || capIdleFilter.q;
  wrap.innerHTML = `
    <div class="p-4 space-y-3">
      <div class="grid grid-cols-2 md:grid-cols-4 gap-2.5 text-xs">
        <div class="p-3 rounded-xl bg-slate-50 border border-slate-200"><div class="text-[11px] text-slate-500">Tổng trạm non tải (≤ ${d.underload_max_pct}%)</div><div class="text-lg font-extrabold text-[#164397] num">${sum.total || 0} trạm</div><div class="text-[10px] text-slate-500">Tổng tổn thất không tải: ${fmt(sum.total_no_load_waste_kwh || 0, 0)} kWh/năm</div></div>
        <div class="p-3 rounded-xl bg-emerald-50 border border-emerald-200"><div class="text-[11px] text-emerald-700">Khả thi thực hiện ngay</div><div class="text-lg font-extrabold text-emerald-800 num">${sum.treated || 0} trạm</div><div class="text-[10px] text-emerald-700">Hoán đổi 1–1 (${fmt(sum.swap_save_kwh || 0, 0)} kWh) + Cắt mùa vụ/Kho (${fmt(sum.total_save_kwh || 0, 0)} kWh)</div></div>
        <div class="p-3 rounded-xl bg-sky-50 border border-sky-200"><div class="text-[11px] text-sky-800">Quỹ dự trữ hoán đổi (Chờ máy nhỏ)</div><div class="text-lg font-extrabold text-[#164397] num">${sum.ready_pool || 0} trạm</div><div class="text-[10px] text-sky-700">Tiềm năng thêm: ${fmt(sum.potential_save_kwh || 0, 0)} kWh/năm nếu có máy nhỏ</div></div>
        <div class="p-3 rounded-xl bg-amber-50 border border-amber-200"><div class="text-[11px] text-amber-800">Giữ nguyên (Đã nêu rõ nguyên nhân)</div><div class="text-lg font-extrabold text-amber-900 num">${sum.untreated || 0} trạm</div><div class="text-[10px] text-amber-800">Không hạ cấp được vì dữ liệu / đỉnh lịch sử / cấp nhỏ nhất</div></div>
      </div>

      ${(up.grid_balance && up.grid_balance.length) ? `<details class="border border-slate-200 rounded-xl bg-white p-2.5 text-xs">
        <summary class="cursor-pointer font-bold text-[#164397]">⚖️ Bảng Cân đối Cung – Cầu Máy biến áp Toàn lưới (Khép kín giữa Quá tải ↔ Kho ↔ Non tải)</summary>
        <div class="mt-2 overflow-x-auto">
          <table class="w-full text-[11px] text-left border border-slate-200 rounded">
            <thead class="bg-slate-100 text-slate-700 border-b">
              <tr><th class="p-1.5">Loại</th><th class="p-1.5 text-right">Cấp kVA</th><th class="p-1.5 text-right">Trên lưới</th><th class="p-1.5 text-right">Kho có</th><th class="p-1.5 text-right">Quá tải lấy / nhả</th><th class="p-1.5 text-right">Hạ cấp khả thi lấy / nhả</th><th class="p-1.5 text-right">Quỹ dự trữ cần / nhả</th><th class="p-1.5 text-right">Cân đối sau PA khả thi</th><th class="p-1.5 text-right">Cân đối nếu hạ hết</th></tr>
            </thead>
            <tbody class="divide-y divide-slate-100 num">
              ${up.grid_balance.map(b => `<tr>
                <td class="p-1.5">${b.phase_type}</td>
                <td class="p-1.5 text-right font-bold">${b.sdm}</td>
                <td class="p-1.5 text-right">${b.grid_count}</td>
                <td class="p-1.5 text-right font-semibold">${b.spare_qty}</td>
                <td class="p-1.5 text-right">+${b.ov_in} / -${b.ov_out}</td>
                <td class="p-1.5 text-right">+${b.ul_feas_in} / -${b.ul_feas_out}</td>
                <td class="p-1.5 text-right text-sky-800">+${b.ul_pot_in} / -${b.ul_pot_out}</td>
                <td class="p-1.5 text-right font-bold ${b.net_now >= 0 ? 'text-emerald-700' : 'text-rose-700'}">${b.net_now >= 0 ? `+${b.net_now}` : b.net_now}</td>
                <td class="p-1.5 text-right font-bold ${b.net_all >= 0 ? 'text-emerald-700' : 'text-amber-700'}">${b.net_all >= 0 ? `Dư +${b.net_all}` : `Thiếu ${Math.abs(b.net_all)}`}</td>
              </tr>`).join('')}
            </tbody>
          </table>
        </div>
      </details>` : ''}

      <div class="p-2.5 rounded-xl bg-slate-50 border border-slate-200 space-y-2">
        <div class="flex flex-wrap items-center gap-1.5 text-[11px]">
          <button type="button" onclick="setCapIdleFilter('all','')" class="px-2.5 py-1 rounded-lg font-semibold cursor-pointer ${capIdleFilter.group === 'all' && !capIdleFilter.reason ? 'bg-[#164397] text-white' : 'bg-white border border-slate-200 text-slate-700'}" data-tip="Thực hiện thao tác: Tất cả ( ).">Tất cả (${sum.total || 0})</button>
          <button type="button" onclick="setCapIdleFilter('treated','')" class="px-2.5 py-1 rounded-lg font-semibold cursor-pointer ${capIdleFilter.group === 'treated' ? 'bg-emerald-700 text-white' : 'bg-emerald-50 text-emerald-800 border border-emerald-200'}" data-tip="Thực hiện thao tác: ✅ Khả thi ngay ( ).">✅ Khả thi ngay (${sum.treated || 0})</button>
          <button type="button" onclick="setCapIdleFilter('ready_pool','')" class="px-2.5 py-1 rounded-lg font-semibold cursor-pointer ${capIdleFilter.group === 'ready_pool' ? 'bg-sky-700 text-white' : 'bg-sky-50 text-sky-900 border border-sky-200'}" data-tip="Thực hiện thao tác: ♻️ Quỹ dự trữ ( ).">♻️ Quỹ dự trữ (${sum.ready_pool || 0})</button>
          <button type="button" onclick="setCapIdleFilter('untreated','')" class="px-2.5 py-1 rounded-lg font-semibold cursor-pointer ${capIdleFilter.group === 'untreated' ? 'bg-amber-700 text-white' : 'bg-amber-50 text-amber-900 border border-amber-200'}" data-tip="Thực hiện thao tác: 📋 Giữ nguyên ( ).">📋 Giữ nguyên (${sum.untreated || 0})</button>
          <select onchange="capIdleFilter.xt=this.value; capIdleFilter.page=1; renderCapIdleRows()" class="border border-slate-300 rounded-lg px-2 py-1 text-xs bg-white">
            <option value="">Tất cả Xuất tuyến</option>
            ${xts.map(x => `<option value="${x}" ${capIdleFilter.xt === x ? 'selected' : ''}>${x}</option>`).join('')}
          </select>
          <select onchange="capIdleFilter.phase=this.value; capIdleFilter.page=1; renderCapIdleRows()" class="border border-slate-300 rounded-lg px-2 py-1 text-xs bg-white">
            <option value="">1 pha &amp; 3 pha</option>
            <option value="3 pha" ${capIdleFilter.phase === '3 pha' ? 'selected' : ''}>Chỉ 3 pha</option>
            <option value="1 pha" ${capIdleFilter.phase === '1 pha' ? 'selected' : ''}>Chỉ 1 pha</option>
          </select>
          <select onchange="capIdleFilter.sdm=this.value; capIdleFilter.page=1; renderCapIdleRows()" class="border border-slate-300 rounded-lg px-2 py-1 text-xs bg-white">
            <option value="">Tất cả Công suất</option>
            ${sdms.map(s => `<option value="${s}" ${capIdleFilter.sdm === String(s) ? 'selected' : ''}>${s} kVA</option>`).join('')}
          </select>
          <select onchange="capIdleFilter.sort=this.value; capIdleFilter.page=1; renderCapIdleRows()" class="border border-slate-300 rounded-lg px-2 py-1 text-xs bg-white">
            <option value="save_desc" ${capIdleFilter.sort === 'save_desc' ? 'selected' : ''}>Xếp: Tiết kiệm kWh nhiều nhất</option>
            <option value="noload_desc" ${capIdleFilter.sort === 'noload_desc' ? 'selected' : ''}>Xếp: Không tải cao nhất</option>
            <option value="pct_asc" ${capIdleFilter.sort === 'pct_asc' ? 'selected' : ''}>Xếp: % Tải thấp nhất</option>
            <option value="sdm_desc" ${capIdleFilter.sort === 'sdm_desc' ? 'selected' : ''}>Xếp: Công suất lớn nhất</option>
          </select>
          <select onchange="capIdleFilter.pageSize=Number(this.value); capIdleFilter.page=1; renderCapIdleRows()" class="border border-slate-300 rounded-lg px-2 py-1 text-xs bg-white">
            <option value="20" ${capIdleFilter.pageSize === 20 ? 'selected' : ''}>20 dòng/trang</option>
            <option value="50" ${capIdleFilter.pageSize === 50 ? 'selected' : ''}>50 dòng/trang</option>
            <option value="0" ${capIdleFilter.pageSize === 0 ? 'selected' : ''}>Hiện tất cả</option>
          </select>
          <input id="capIdleSearch" type="text" value="${capIdleFilter.q}" oninput="capIdleFilter.q=this.value; capIdleFilter.page=1; renderCapIdleRows()" placeholder="Tìm tên trạm, mã, nguyên nhân..." class="border border-slate-300 rounded-lg px-2.5 py-1 text-xs w-52 bg-white" />
          ${hasFilter ? `<button type="button" onclick="resetCapIdleFilters()" class="px-2 py-1 rounded-lg bg-rose-50 border border-rose-200 text-rose-700 font-semibold cursor-pointer" data-tip="Thực hiện thao tác: ✕ Xóa lọc.">✕ Xóa lọc</button>` : ''}
        </div>
        <div class="flex flex-wrap gap-1.5 text-[10px]">
          ${reasonChips.map(([lbl, cnt]) => `<button type="button" onclick="setCapIdleFilter('all', '${lbl.replace(/'/g, "\\'")}')" class="px-2 py-0.5 rounded-full border cursor-pointer ${capIdleFilter.reason === lbl ? 'bg-[#164397] text-white border-[#164397]' : 'bg-white border-slate-200 text-slate-700 hover:bg-slate-100'}" data-tip="Thực hiện thao tác: :.">${lbl}: <b>${cnt}</b></button>`).join('')}
        </div>
      </div>

      <div id="capIdlePager" class="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-600 px-1"></div>

      <div class="overflow-auto max-h-[560px] border border-slate-200 rounded-lg">
        <table class="w-full text-left text-xs">
          <thead class="bg-slate-100 text-slate-700 border-b border-slate-200 sticky top-0 z-10 shadow-sm">
            <tr>
              <th class="p-2.5">Kết luận / Phương án</th>
              <th class="p-2.5">Trạm biến áp</th>
              <th class="p-2.5 text-right">Công suất &amp; % Tải</th>
              <th class="p-2.5">Chẩn đoán, Nguyên nhân &amp; Tính toán chi tiết</th>
              <th class="p-2.5 text-right">Tổn thất (kWh/năm)</th>
              <th class="p-2.5 text-right">Chi tiết</th>
            </tr>
          </thead>
          <tbody id="capIdleTbody" class="divide-y divide-slate-100"></tbody>
        </table>
      </div>
    </div>`;
  renderCapIdleRows();
}

function _remBadgeHtml(st) {
  if (!st || st === 'none') return '';
  if (st === 'passed') return '<span class="ml-1 px-1.5 py-0.5 rounded bg-emerald-100 text-emerald-800 text-[9px] font-bold">✅ Đã xử lý đạt</span>';
  if (st === 'planned' || st === 'in_progress') return '<span class="ml-1 px-1.5 py-0.5 rounded bg-blue-100 text-blue-800 text-[9px] font-bold">🚀 Đã báo Tổ</span>';
  return `<span class="ml-1 px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 text-[9px] font-bold">${st}</span>`;
}

function jumpToCapFeederIdle(xt) {
  capState.subTab = 'idle';
  capIdleFilter.group = 'all';
  capIdleFilter.reason = '';
  capIdleFilter.xt = xt || '';
  capIdleFilter.page = 1;
  renderCapacityView();
}

function renderCapFeederBalance(wrap, d) {
  const rows = d.feeder_balance || [];
  wrap.innerHTML = `
    <div class="p-4">
      <div class="text-xs text-slate-600 mb-2">Cán cân Công suất Ngành điện theo từng Xuất tuyến — liên kết trực tiếp với Quỹ dự trữ hoán đổi và nhóm Trạm cần xử lý:</div>
      <div class="overflow-x-auto border border-slate-200 rounded-lg">
        <table class="w-full text-left text-xs">
          <thead class="bg-slate-50 text-slate-600 border-b"><tr><th class="p-2">Xuất tuyến</th><th class="p-2 text-right">Số trạm</th><th class="p-2 text-right">Tổng Công suất (kVA)</th><th class="p-2 text-right">Tổng Công suất đỉnh (kVA)</th><th class="p-2 text-right">Hệ số sử dụng</th><th class="p-2 text-right">Trạm ≥80%</th><th class="p-2 text-right">Trạm Non tải</th><th class="p-2 text-right">Đã ghép / Quỹ trống</th><th class="p-2">Vai trò tuyến</th><th class="p-2 text-right">Liên kết</th></tr></thead>
          <tbody class="divide-y divide-slate-100">${rows.map(f => `<tr><td class="p-2 font-bold text-[#164397]">${f.xt}</td><td class="p-2 text-right num">${f.count}</td><td class="p-2 text-right num">${fmt(f.sum_sdm, 0)}</td><td class="p-2 text-right num">${fmt(f.sum_smax, 1)}</td><td class="p-2 text-right num font-bold">${f.load_pct}%</td><td class="p-2 text-right num text-rose-700 font-bold">${f.high_cnt}</td><td class="p-2 text-right num text-sky-700 font-bold">${f.underload_cnt}</td><td class="p-2 text-right num">${f.swapped_cnt || 0} / <b class="text-sky-700">${f.ready_pool_cnt || 0}</b></td><td class="p-2 text-[11px]">${f.feeder_role || '—'}</td><td class="p-2 text-right">${f.underload_cnt > 0 ? `<button type="button" onclick="jumpToCapFeederIdle('${f.xt}')" class="px-2 py-0.5 rounded bg-sky-50 border border-sky-200 text-[#164397] text-[10px] font-semibold cursor-pointer" data-tip="Thực hiện thao tác: 🔍 Xem Non tải.">🔍 Xem Non tải</button>` : '—'}</td></tr>`).join('')}</tbody>
        </table>
      </div>
    </div>`;
}

function renderCapSandbox(wrap, d) {
  const sts = d.stations || [];
  const opts = sts.map(s => `<option value="${s.ma_diem_do}">${s.ten_dstb} (${s.ma_diem_do} • ${s.sdm} kVA • ${s.eff_pct}%)</option>`).join('');
  const spares = d.spare_mba || [];
  const adjs = d.adjacency || [];
  wrap.innerHTML = `
    <div class="p-4 grid grid-cols-1 lg:grid-cols-2 gap-4 text-xs">
      <div class="border border-slate-200 rounded-xl p-3.5 space-y-2.5 bg-slate-50/50">
        <div class="font-bold text-[#164397]">🧪 Ghép thử Thủ công (Hoán đổi A ↔ B hoặc Nâng công suất)</div>
        <div class="space-y-2">
          <div><label class="block text-[10px] font-bold text-slate-500">Trạm A (Cần xử lý)</label><select id="sbCodeA" class="w-full border border-slate-300 rounded-lg px-2 py-1.5 bg-white">${opts}</select></div>
          <div><label class="block text-[10px] font-bold text-slate-500">Trạm B (Hoán đổi 2 chiều — bỏ trống nếu chỉ thử Nâng công suất)</label><select id="sbCodeB" class="w-full border border-slate-300 rounded-lg px-2 py-1.5 bg-white"><option value="">-- Không hoán đổi (Thử nâng công suất mới) --</option>${opts}</select></div>
          <div class="flex gap-2 items-end">
            <div class="flex-1"><label class="block text-[10px] font-bold text-slate-500">Hoặc chọn Công suất mới (kVA)</label><input id="sbNewSdm" type="number" placeholder="Ví dụ: 400" class="w-full border border-slate-300 rounded-lg px-2 py-1.5 bg-white" /></div>
            <button type="button" onclick="runCapManualSim()" class="px-3 py-1.5 rounded-lg bg-[#164397] text-white font-semibold cursor-pointer" data-tip="Chạy mô phỏng ghép cặp hoán đổi công suất thủ công giữa 2 TBA do anh tự chọn.">Mô phỏng ngay</button>
          </div>
          <div id="sbResult" class="p-2.5 rounded-lg bg-white border border-slate-200 text-[11px] text-slate-600">Chọn trạm và bấm Mô phỏng ngay để kiểm tra khả thi 2 chiều &amp; checklist TI/MCCB.</div>
        </div>
      </div>

      <div class="space-y-3">
        <div class="border border-slate-200 rounded-xl p-3.5 space-y-2">
          <div class="font-bold text-slate-800">📦 Kho Máy Dự phòng (Ưu tiên lắp trước khi mua mới)</div>
          <div class="flex flex-wrap gap-2">
            <input id="spSdm" type="number" placeholder="Công suất (kVA)" class="w-28 border border-slate-300 rounded px-2 py-1" />
            <select id="spPhase" class="border border-slate-300 rounded px-2 py-1 bg-white"><option value="3 pha">3 pha</option><option value="1 pha">1 pha</option></select>
            <input id="spQty" type="number" value="1" min="1" class="w-16 border border-slate-300 rounded px-2 py-1" />
            <button type="button" onclick="saveSpareMba()" class="px-2.5 py-1 rounded bg-emerald-600 text-white font-semibold cursor-pointer" data-tip="Thực hiện thao tác: + Thêm Kho.">+ Thêm Kho</button>
          </div>
          <div class="flex flex-wrap gap-1.5">${spares.map(sp => `<span class="px-2 py-0.5 rounded bg-sky-50 border border-sky-200 text-sky-900 font-semibold">${sp.qty}× ${sp.sdm} kVA (${sp.phase_type}) <button type="button" onclick="removeSpareMba(${sp.sdm}, '${sp.phase_type}')" class="ml-1 text-rose-600 cursor-pointer" data-tip="Thực hiện thao tác: ✕.">✕</button></span>`).join('') || '<span class="text-slate-400">Chưa khai báo máy dự phòng trong kho</span>'}</div>
        </div>

        <div class="border border-slate-200 rounded-xl p-3.5 space-y-2">
          <div class="font-bold text-slate-800">🔗 Bản đồ Liên thông Lưới 0.4kV (San tải chắc chắn)</div>
          <div class="grid grid-cols-2 gap-2">
            <select id="adjA" class="border border-slate-300 rounded px-2 py-1 bg-white">${opts}</select>
            <select id="adjB" class="border border-slate-300 rounded px-2 py-1 bg-white">${opts}</select>
          </div>
          <button type="button" onclick="saveCapAdjacency()" class="px-2.5 py-1 rounded bg-slate-700 text-white font-semibold cursor-pointer" data-tip="Thực hiện thao tác: + Xác nhận có lộ 0.4kV liên thông.">+ Xác nhận có lộ 0.4kV liên thông</button>
          <div class="space-y-1 max-h-28 overflow-y-auto">${adjs.map(a => `<div class="flex justify-between items-center bg-slate-50 px-2 py-1 rounded border"><span>${a.ma_diem_do_a} ↔ ${a.ma_diem_do_b}</span><button type="button" onclick="deleteCapAdjacency(${a.id})" class="text-rose-600 cursor-pointer" data-tip="Thực hiện thao tác: ✕.">✕</button></div>`).join('') || '<div class="text-slate-400">Chưa khai báo cặp liên thông</div>'}</div>
        </div>
      </div>
    </div>`;
}

async function runCapManualSim() {
  const { s, e } = _getCapEffectiveDates();
  const codeA = document.getElementById('sbCodeA')?.value;
  const codeB = document.getElementById('sbCodeB')?.value || null;
  const newSdm = document.getElementById('sbNewSdm')?.value ? Number(document.getElementById('sbNewSdm').value) : null;
  const res = await fetch('/api/capacity/simulate', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ start_date: s, end_date: e, code_a: codeA, code_b: codeB, new_sdm_a: newSdm, growth_pct: capState.growthPct, scope: capState.scope }),
  });
  const d = await res.json();
  const out = document.getElementById('sbResult');
  if (!res.ok) { out.innerHTML = `<span class="text-rose-700 font-bold">${d.detail || 'Lỗi'}</span>`; return; }
  const lossTxt = d.loss_save_kwh != null ? (d.loss_save_kwh >= 0 ? `<div class="text-emerald-700 font-semibold">⚡ Tiết kiệm tổn thất: ~${fmt(d.loss_save_kwh, 0)} kWh/năm</div>` : `<div class="text-amber-700 font-semibold">⚡ Tăng nhẹ tổn thất không tải: +${fmt(Math.abs(d.loss_save_kwh), 0)} kWh/năm</div>`) : '';
  if (d.mode === 'swap') {
    out.innerHTML = `<div class="${d.feasible ? 'text-emerald-800' : 'text-rose-700'} font-bold">${d.feasible ? '✅ Phương án HOÁN ĐỔI KHẢ THI (≤ 78%)' : '⚠️ KHÔNG AN TOÀN (vượt 78%)'}</div>
      <div>• <b>${d.a.ten_dstb}:</b> ${d.a.sdm} → ${d.a.new_sdm} kVA (Tải dự kiến: <b>${d.a.new_pct}%</b>)</div>
      <div>• <b>${d.b.ten_dstb}:</b> ${d.b.sdm} → ${d.b.new_sdm} kVA (Đỉnh lịch sử dự kiến: <b>${d.b.new_pct}%</b>)</div>
      ${lossTxt}
      ${(d.a.checklist || []).map(w => `<div class="text-[10px] text-slate-600">↳ ${w}</div>`).join('')}`;
  } else {
    out.innerHTML = `<div class="${d.feasible ? 'text-emerald-800' : 'text-rose-700'} font-bold">${d.feasible ? '✅ Nâng công suất đạt ngưỡng an toàn' : '⚠️ Cần cấp công suất lớn hơn'}</div>
      <div>• <b>${d.a.ten_dstb}:</b> ${d.a.sdm} → ${d.a.new_sdm} kVA (Tải dự kiến: <b>${d.a.new_pct}%</b>)</div>
      ${lossTxt}
      ${(d.a.checklist || []).map(w => `<div class="text-[10px] text-slate-600">↳ ${w}</div>`).join('')}`;
  }
}

async function saveSpareMba() {
  const sdm = Number(document.getElementById('spSdm')?.value || 0);
  const phase_type = document.getElementById('spPhase')?.value || '3 pha';
  const qty = Number(document.getElementById('spQty')?.value || 1);
  if (!sdm) return alert('Nhập công suất máy kho.');
  await fetch('/api/capacity/spare-mba', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ sdm, phase_type, qty }) });
  loadCapacityPlan();
}

async function removeSpareMba(sdm, phase_type) {
  await fetch('/api/capacity/spare-mba', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ sdm, phase_type, qty: 0 }) });
  loadCapacityPlan();
}

async function saveCapAdjacency() {
  const a = document.getElementById('adjA')?.value;
  const b = document.getElementById('adjB')?.value;
  const res = await fetch('/api/capacity/adjacency', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ma_diem_do_a: a, ma_diem_do_b: b }) });
  if (!res.ok) { const d = await res.json(); return alert(d.detail || 'Lỗi'); }
  loadCapacityPlan();
}

async function deleteCapAdjacency(id) {
  await fetch(`/api/capacity/adjacency/${id}`, { method: 'DELETE' });
  loadCapacityPlan();
}

function copyCapActionZalo(idx, btn) {
  const a = (capState.data?.actions || [])[idx];
  if (!a) return;
  const s = a.analysis?.structured || {};
  const tsTxt = s.eff_ts ? ` (lúc ${_fmtCapTs(s.eff_ts)})` : '';
  const lossTxt = a.loss_save_kwh >= 0 ? `Giảm ~${fmt(a.loss_save_kwh, 0)} kWh/năm` : `Tăng nhẹ không tải +${fmt(Math.abs(a.loss_save_kwh), 0)} kWh/năm`;
  const txt = [
    `[PHƯƠNG ÁN XỬ LÝ CÔNG SUẤT MBA] ${a.ten_dstb} (${a.ma_diem_do}, Xuất tuyến ${a.xt || '—'})`,
    `• Đề xuất: ${a.type_label} — ${a.detail}`,
    `• Tải hiện tại ${a.cur_pct}%${tsTxt} → Dự kiến ${a.new_pct}% | ${lossTxt} | Giờ cắt tối ưu: ${a.outage_window}`,
    ...(a.checklist || []).map(w => `• Lưu ý vật tư: ${w}`),
  ].join('\n');
  navigator.clipboard.writeText(txt).then(() => {
    if (btn) { const o = btn.textContent; btn.textContent = '✓ Đã chép'; setTimeout(() => { btn.textContent = o; }, 1600); }
  });
}

async function sendCapActionToTeam(idx) {
  const a = (capState.data?.actions || [])[idx];
  if (!a) return;
  const todayStr = new Date().toISOString().slice(0, 10);
  const res = await fetch('/api/remediations', {
    method: 'PUT', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      ma_diem_do: a.ma_diem_do, issue_category: 'overload_mba', status: 'planned',
      planned_date: todayStr, action_taken: `${a.type_label}: ${a.detail}`,
      target_ma_diem_do: (a.partner_code && a.partner_code !== 'KHO') ? a.partner_code : null,
      new_sdm: a.new_sdm || null,
      note: (a.checklist || []).join('; '),
    }),
  });
  if (!res.ok) return alert('Lỗi chuyển sang Báo Tổ');
  alert(`Đã đưa phương án trạm ${a.ten_dstb} vào danh sách Đã báo Tổ!`);
  loadCapacityPlan();
  if (typeof loadWarehouseData === 'function') loadWarehouseData();
}

const CAP_TI_HSN_PRESETS = [
  { label: 'Không đổi Biến dòng / Giữ nguyên', ratio: '' },
  { label: '50/5 A (Hệ số nhân = 10)', ratio: 10 },
  { label: '75/5 A (Hệ số nhân = 15)', ratio: 15 },
  { label: '100/5 A (Hệ số nhân = 20)', ratio: 20 },
  { label: '150/5 A (Hệ số nhân = 30)', ratio: 30 },
  { label: '200/5 A (Hệ số nhân = 40)', ratio: 40 },
  { label: '250/5 A (Hệ số nhân = 50)', ratio: 50 },
  { label: '300/5 A (Hệ số nhân = 60)', ratio: 60 },
  { label: '400/5 A (Hệ số nhân = 80)', ratio: 80 },
  { label: '600/5 A (Hệ số nhân = 120)', ratio: 120 },
  { label: '800/5 A (Hệ số nhân = 160)', ratio: 160 },
  { label: '1000/5 A (Hệ số nhân = 200)', ratio: 200 },
];

function _capTiOptionsHtml() {
  return CAP_TI_HSN_PRESETS.map(p => `<option value="${p.ratio}">${p.label}</option>`).join('');
}

function onCapExecTiPresetChange(side) {
  const sel = document.getElementById(side === 'b' ? 'execTiPresetB' : 'execTiPresetA');
  const inp = document.getElementById(side === 'b' ? 'execHsnB' : 'execHsnA');
  if (!sel || !inp || !sel.value) return;
  inp.value = sel.value;
}

function onCapExecTypeChange() {
  const execType = document.getElementById('execType')?.value || 'spare_mba';
  const boxB = document.getElementById('execBoxB');
  const boxWh = document.getElementById('execBoxWarehouse');
  const remSel = document.getElementById('execRemStatus');
  if (boxB) boxB.classList.toggle('hidden', execType !== 'swap_1_1');
  if (boxWh) boxWh.classList.toggle('hidden', execType === 'swap_1_1' || execType === 'company_loan');
  if (remSel && execType === 'company_loan') remSel.value = 'monitoring';
}

function onCapExecLoanStationChange() {
  const sel = document.getElementById('execStationASelect');
  const info = document.getElementById('execStationAInfo');
  const oldSdmInput = document.getElementById('execOldSdmA');
  const newSdmInput = document.getElementById('execNewSdmA');
  const hsnInput = document.getElementById('execHsnA');
  const typeSel = document.getElementById('execType');
  if (!sel) return;
  const opt = sel.options[sel.selectedIndex];
  if (!opt) return;
  const sdm = opt.getAttribute('data-sdm') || '';
  const hsn = opt.getAttribute('data-hsn') || '1';
  const isLoaned = opt.getAttribute('data-loaned') === '1';
  if (oldSdmInput) oldSdmInput.value = sdm;
  if (newSdmInput && (!newSdmInput.value || Number(newSdmInput.value) <= 0)) newSdmInput.value = sdm;
  if (hsnInput) hsnInput.value = hsn;
  if (typeSel) {
    typeSel.value = isLoaned ? 'return_company_loan' : 'company_loan';
    onCapExecTypeChange();
  }
  if (info) {
    info.innerHTML = isLoaned
      ? `<span class="text-amber-700 font-semibold">🛠️ Trạm này đang lắp máy mượn Công ty (${sdm} kVA). Hệ thống gợi ý chuyển sang Trả máy Công ty.</span>`
      : `Công suất định mức hiện tại: <b>${sdm} kVA</b> • Hệ số nhân công tơ hiện tại: <b>${hsn}</b>`;
  }
}

async function openCapExecuteModal(opts) {
  _ensureCapModal();
  const titleEl = document.getElementById('capModalTitle');
  const bodyEl = document.getElementById('capModalBody');
  if (!titleEl || !bodyEl) return;

  const d = capState.data || {};
  const todayStr = new Date().toISOString().slice(0, 10);

  let codeA = '';
  let nameA = '';
  let oldSdmA = 0;
  let newSdmA = 0;
  let codeB = '';
  let nameB = '';
  let oldSdmB = 0;
  let newSdmB = 0;
  let execType = 'spare_mba';
  let summaryTitle = '';

  if (opts?.mode === 'action') {
    const a = (d.actions || [])[opts.idx];
    if (!a) return;
    codeA = a.ma_diem_do;
    nameA = a.ten_dstb;
    oldSdmA = Number(a.sdm || 0);
    newSdmA = Number(a.new_sdm || 0);
    if (a.partner_code && a.partner_code !== 'KHO') {
      execType = 'swap_1_1';
      codeB = a.partner_code;
      nameB = a.partner_name || a.partner_code;
      oldSdmB = newSdmA;
      newSdmB = oldSdmA;
    } else {
      execType = 'spare_mba';
    }
    summaryTitle = `${a.type_label}: ${a.detail}`;
  } else if (opts?.mode === 'alt') {
    const a = (d.actions || [])[opts.idx];
    const alt = a?.alternatives?.[opts.altIdx];
    if (!a || !alt) return;
    codeA = a.ma_diem_do;
    nameA = a.ten_dstb;
    oldSdmA = Number(a.sdm || 0);
    newSdmA = Number(alt.new_sdm || 0);
    if (alt.partner_code && alt.partner_code !== 'KHO') {
      execType = 'swap_1_1';
      codeB = alt.partner_code;
      nameB = alt.partner_name || alt.partner_code;
      oldSdmB = newSdmA;
      newSdmB = oldSdmA;
    } else {
      execType = 'spare_mba';
    }
    summaryTitle = `${alt.type_label}: ${alt.detail}`;
  } else if (opts?.mode === 'direct') {
    codeA = opts.codeA || '';
    nameA = opts.nameA || codeA;
    oldSdmA = Number(opts.oldSdmA || 0);
    newSdmA = Number(opts.newSdmA || 0);
    codeB = opts.codeB || '';
    nameB = opts.nameB || codeB;
    oldSdmB = Number(opts.oldSdmB || 0);
    newSdmB = Number(opts.newSdmB || 0);
    execType = opts.execType || (codeB ? 'swap_1_1' : 'spare_mba');
    summaryTitle = opts.summaryTitle || `Thực thi điều chuyển MBA cho ${nameA}`;
    window._capDirectNote = opts.note || '';
  } else if (opts?.mode === 'idle') {
    const u = (d.underload_stations || []).find(x => x.ma_diem_do === opts.code);
    if (!u) return;
    codeA = u.ma_diem_do;
    nameA = u.ten_dstb;
    oldSdmA = Number(u.sdm || 0);
    newSdmA = Number(u.suggested_sdm || oldSdmA);
    execType = 'downsize';
    summaryTitle = `Hạ công suất non tải: ${oldSdmA} → ${newSdmA} kVA`;
  } else {
    execType = 'company_loan';
    summaryTitle = 'Xử lý sự cố ngoài hiện trường (Mượn / Trả máy Công ty)';
  }

  titleEl.textContent = '✅ Xác nhận Đã thi công & Đồng bộ Dữ liệu Hệ thống';
  bodyEl.innerHTML = '<div class="p-6 text-center text-slate-500">⏳ Đang tải thông số hiện tại của trạm và tồn kho...</div>';
  document.getElementById('capAnalysisModal').classList.remove('hidden');

  let ctx = { station_a: null, station_b: null, warehouse_spare: [], loaned_stations: [] };
  try {
    const res = await fetch(`/api/capacity/execution-context?ma_diem_do_a=${encodeURIComponent(codeA)}&ma_diem_do_b=${encodeURIComponent(codeB)}`);
    if (res.ok) ctx = await res.json();
  } catch (_) {}

  const hsnA = ctx.station_a?.hsn || 1;
  const hsnB = ctx.station_b?.hsn || 1;
  const stockHtml = (ctx.warehouse_spare || []).length
    ? ctx.warehouse_spare.map(s => `<span class="px-2 py-0.5 rounded bg-emerald-50 border border-emerald-200 text-emerald-800">${s.sdm} kVA (${s.phase_type}): <b>${s.qty}</b> máy</span>`).join(' ')
    : '<span class="text-amber-700">Kho dự phòng hiện chưa có máy tồn (0 máy).</span>';

  const allStations = (d.all_stations || []);
  const loanedSet = new Set((ctx.loaned_stations || []).map(x => x.ma_diem_do));
  const stationPickerHtml = opts?.mode === 'company_loan' ? `
    <div class="bg-amber-50 border border-amber-200 rounded-xl p-3 space-y-2">
      <div class="font-bold text-amber-900">1. Chọn Trạm biến áp gặp sự cố hoặc đang mượn máy Công ty</div>
      <select id="execStationASelect" onchange="onCapExecLoanStationChange()" class="w-full px-2.5 py-1.5 rounded-lg border border-amber-300 bg-white text-xs font-semibold">
        ${allStations.map(s => `<option value="${s.ma_diem_do}" data-sdm="${s.sdm}" data-hsn="${s.hsn || 1}" data-loaned="${loanedSet.has(s.ma_diem_do) ? '1' : '0'}">${loanedSet.has(s.ma_diem_do) ? '🛠️ [Đang mượn máy] ' : ''}${s.ten_dstb} (${s.ma_diem_do}) — ${s.sdm} kVA</option>`).join('')}
      </select>
      <div id="execStationAInfo" class="text-[11px] text-slate-700"></div>
    </div>` : `
    <div class="bg-blue-50 border border-blue-200 rounded-xl p-3 space-y-1">
      <div class="font-bold text-[#164397]">Phương án xác nhận: ${escapeHtml(summaryTitle)}</div>
      <div class="text-slate-700">• Trạm chính: <b>${escapeHtml(nameA)}</b> (${escapeHtml(codeA)}) — Hiện tại: <b>${oldSdmA} kVA</b>, Hệ số nhân công tơ: <b>${hsnA}</b></div>
      ${execType === 'swap_1_1' ? `<div class="text-slate-700">• Trạm đối ứng: <b>${escapeHtml(nameB)}</b> (${escapeHtml(codeB)}) — Hiện tại: <b>${oldSdmB} kVA</b>, Hệ số nhân công tơ: <b>${hsnB}</b></div>` : ''}
      <input type="hidden" id="execStationACode" value="${escapeHtml(codeA)}">
      <input type="hidden" id="execStationBCode" value="${escapeHtml(codeB)}">
    </div>`;

  bodyEl.innerHTML = `
    <div class="space-y-3">
      ${stationPickerHtml}
      <input type="hidden" id="execOldSdmA" value="${oldSdmA}">
      <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
        <div>
          <label class="block font-semibold text-slate-700 mb-1">Loại nghiệp vụ thi công</label>
          <select id="execType" onchange="onCapExecTypeChange()" class="w-full px-2.5 py-1.5 rounded-lg border border-slate-300 bg-white text-xs font-semibold">
            <option value="swap_1_1" ${execType === 'swap_1_1' ? 'selected' : ''}>🔄 Hoán đổi 1-1 (Cập nhật cả Trạm A & Trạm B)</option>
            <option value="spare_mba" ${execType === 'spare_mba' ? 'selected' : ''}>🏭 Lắp máy từ Kho dự phòng / Nâng công suất</option>
            <option value="downsize" ${execType === 'downsize' ? 'selected' : ''}>♻️ Hạ công suất máy non tải</option>
            <option value="company_loan" ${execType === 'company_loan' ? 'selected' : ''}>🛠️ Mượn máy Công ty thay sự cố</option>
            <option value="return_company_loan" ${execType === 'return_company_loan' ? 'selected' : ''}>🔁 Trả máy Công ty / Lắp máy chính thức</option>
          </select>
        </div>
        <div>
          <label class="block font-semibold text-slate-700 mb-1">Ngày đóng điện / Ngày hiệu lực <span class="text-rose-600">*</span></label>
          <input id="execEffDate" type="date" value="${todayStr}" class="w-full px-2.5 py-1.5 rounded-lg border border-slate-300 text-xs font-semibold">
        </div>
      </div>

      <div class="border border-slate-200 rounded-xl p-3 bg-slate-50 space-y-2">
        <div class="font-bold text-slate-800">Thông số thực tế tại Trạm chính ${nameA ? `(${escapeHtml(nameA)})` : ''}</div>
        <div class="grid grid-cols-1 md:grid-cols-3 gap-2.5 items-end">
          <div>
            <label class="block text-[11px] text-slate-600 mb-1">Công suất định mức mới (kVA)</label>
            <input id="execNewSdmA" type="number" step="1" min="1" value="${newSdmA || ''}" class="w-full px-2.5 py-1.5 rounded-lg border border-slate-300 bg-white text-xs font-bold">
          </div>
          <div>
            <label class="block text-[11px] text-slate-600 mb-1">Nếu có thay Biến dòng (TI) → Chọn tỷ số</label>
            <select id="execTiPresetA" onchange="onCapExecTiPresetChange('a')" class="w-full px-2 py-1.5 rounded-lg border border-slate-300 bg-white text-xs">
              ${_capTiOptionsHtml()}
            </select>
          </div>
          <div>
            <label class="block text-[11px] text-slate-600 mb-1">Hệ số nhân công tơ mới (HSN)</label>
            <input id="execHsnA" type="number" step="0.1" min="0.1" value="${hsnA}" class="w-full px-2.5 py-1.5 rounded-lg border border-slate-300 bg-white text-xs font-bold">
          </div>
        </div>
      </div>

      <div id="execBoxB" class="border border-indigo-200 rounded-xl p-3 bg-indigo-50/40 space-y-2 ${execType === 'swap_1_1' ? '' : 'hidden'}">
        <div class="font-bold text-indigo-900">Thông số thực tế tại Trạm đối ứng (${escapeHtml(nameB || codeB)})</div>
        <div class="grid grid-cols-1 md:grid-cols-3 gap-2.5 items-end">
          <div>
            <label class="block text-[11px] text-slate-600 mb-1">Công suất định mức mới (kVA)</label>
            <input id="execNewSdmB" type="number" step="1" min="1" value="${newSdmB || ''}" class="w-full px-2.5 py-1.5 rounded-lg border border-slate-300 bg-white text-xs font-bold">
          </div>
          <div>
            <label class="block text-[11px] text-slate-600 mb-1">Trạm B có thay Biến dòng (TI)?</label>
            <select id="execTiPresetB" onchange="onCapExecTiPresetChange('b')" class="w-full px-2 py-1.5 rounded-lg border border-slate-300 bg-white text-xs">
              ${_capTiOptionsHtml()}
            </select>
          </div>
          <div>
            <label class="block text-[11px] text-slate-600 mb-1">Hệ số nhân công tơ mới Trạm B</label>
            <input id="execHsnB" type="number" step="0.1" min="0.1" value="${hsnB}" class="w-full px-2.5 py-1.5 rounded-lg border border-slate-300 bg-white text-xs font-bold">
          </div>
        </div>
      </div>

      <div id="execBoxWarehouse" class="border border-emerald-200 rounded-xl p-3 bg-emerald-50/40 space-y-2 ${(execType === 'swap_1_1' || execType === 'company_loan') ? 'hidden' : ''}">
        <div class="font-bold text-emerald-900">Biến động Kho máy biến áp dự phòng</div>
        <div class="flex flex-wrap gap-1.5 text-[11px]">${stockHtml}</div>
        <div class="flex flex-wrap gap-4 pt-1">
          <label class="flex items-center gap-1.5 cursor-pointer"><input id="execDeductWh" type="checkbox" ${execType === 'spare_mba' || execType === 'downsize' ? 'checked' : ''}> Trừ 1 máy mới xuất từ Kho dự phòng</label>
          <label class="flex items-center gap-1.5 cursor-pointer"><input id="execReturnOldWh" type="checkbox" ${(!opts?.oldMbaDamaged && (execType === 'spare_mba' || execType === 'downsize')) ? 'checked' : ''}> Nhập máy cũ tháo ra về Kho (nếu máy còn tốt)${opts?.oldMbaDamaged ? ' <span class="text-rose-600 font-bold">[Máy cũ hỏng — không nhập kho]</span>' : ''}</label>
        </div>
      </div>

      <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
        <div>
          <label class="block font-semibold text-slate-700 mb-1">Trạng thái đồng bộ Tab Đã báo Tổ</label>
          <select id="execRemStatus" class="w-full px-2.5 py-1.5 rounded-lg border border-slate-300 bg-white text-xs font-semibold">
            <option value="passed" ${execType !== 'company_loan' ? 'selected' : ''}>✅ Hoàn tất xử lý (Chuyển sang theo dõi tự động)</option>
            <option value="monitoring" ${execType === 'company_loan' ? 'selected' : ''}>🛠️ Đang theo dõi sau đóng điện / Mượn máy tạm</option>
          </select>
        </div>
        <div>
          <label class="block font-semibold text-slate-700 mb-1">Số biên bản / Ghi chú thi công</label>
          <input id="execNote" type="text" value="${escapeHtml(opts?.note || '')}" placeholder="VD: Đóng điện lúc 05h30 theo BB số..." class="w-full px-2.5 py-1.5 rounded-lg border border-slate-300 text-xs">
        </div>
      </div>

      <div class="flex items-center justify-end gap-2 pt-2 border-t">
        <button type="button" onclick="document.getElementById('capAnalysisModal').classList.add('hidden')" class="px-3 py-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-700 font-semibold cursor-pointer" data-tip="Đóng hộp thoại / bảng hiện tại.">Hủy bỏ</button>
        <button id="execSubmitBtn" type="button" onclick="submitCapExecuteModal()" class="px-4 py-1.5 rounded-lg bg-teal-700 hover:bg-teal-800 text-white font-bold cursor-pointer" data-tip="Thực hiện thao tác: ✅ Xác nhận Đã thi công &amp;amp; Lưu Hệ thống.">✅ Xác nhận Đã thi công &amp; Lưu Hệ thống</button>
      </div>
    </div>`;

  if (opts?.mode === 'company_loan') onCapExecLoanStationChange();
}

async function submitCapExecuteModal() {
  const btn = document.getElementById('execSubmitBtn');
  const execType = document.getElementById('execType')?.value || 'spare_mba';
  const codeA = document.getElementById('execStationASelect')?.value || document.getElementById('execStationACode')?.value || '';
  const codeB = document.getElementById('execStationBCode')?.value || '';
  const effDate = document.getElementById('execEffDate')?.value || '';
  const newSdmA = Number(document.getElementById('execNewSdmA')?.value || 0);
  const newHsnA = Number(document.getElementById('execHsnA')?.value || 0);
  const newSdmB = Number(document.getElementById('execNewSdmB')?.value || 0);
  const newHsnB = Number(document.getElementById('execHsnB')?.value || 0);
  const deductWh = !!document.getElementById('execDeductWh')?.checked && execType !== 'swap_1_1' && execType !== 'company_loan';
  const returnOldWh = !!document.getElementById('execReturnOldWh')?.checked && execType !== 'swap_1_1' && execType !== 'company_loan';
  const remStatus = document.getElementById('execRemStatus')?.value || 'passed';
  const note = document.getElementById('execNote')?.value || '';

  if (!codeA || !effDate || newSdmA <= 0) {
    return alert('Vui lòng nhập đầy đủ Trạm, Ngày đóng điện và Công suất định mức mới (> 0).');
  }
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Đang cập nhật...'; }
  try {
    const res = await fetch('/api/capacity/confirm-execution', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        execution_type: execType,
        ma_diem_do_a: codeA,
        new_sdm_a: newSdmA,
        effective_from: effDate,
        new_hsn_a: newHsnA > 0 ? newHsnA : null,
        ma_diem_do_b: codeB,
        new_sdm_b: execType === 'swap_1_1' && newSdmB > 0 ? newSdmB : null,
        new_hsn_b: execType === 'swap_1_1' && newHsnB > 0 ? newHsnB : null,
        deduct_warehouse: deductWh,
        return_old_to_warehouse: returnOldWh,
        old_mba_usable: returnOldWh,
        remediation_status: remStatus,
        note,
      }),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || 'Lỗi cập nhật dữ liệu thi công');
    }
    document.getElementById('capAnalysisModal')?.classList.add('hidden');
    let msg = `✅ Đã xác nhận thi công thành công (hiệu lực từ ${data.effective_from})!\n• ${data.station_a.ten_tba}: ${data.station_a.old_sdm} → ${data.station_a.new_sdm} kVA (HSN: ${data.station_a.new_hsn})`;
    if (data.station_b) {
      msg += `\n• ${data.station_b.ten_tba}: ${data.station_b.old_sdm} → ${data.station_b.new_sdm} kVA (HSN: ${data.station_b.new_hsn})`;
    }
    if (data.post_hsn_affected_days > 0) {
      msg += `\n\n⚠️ Lưu ý: Đã có ${data.post_hsn_affected_days} ngày dữ liệu đo đếm từ ${data.effective_from} trở đi. Nếu có thay Biến dòng (HSN mới), anh nên bấm Đồng bộ lại khoảng ngày này ở Tab Dữ liệu để cập nhật công suất chuẩn.`;
    }
    alert(msg);
    loadCapacityPlan();
    if (typeof loadWarehouseData === 'function') loadWarehouseData();
    if (typeof loadOpsLedger === 'function') loadOpsLedger();
    if (typeof runLvTabAnalysis === 'function' && typeof lvTabState !== 'undefined' && lvTabState?.data) runLvTabAnalysis();
  } catch (err) {
    alert('❌ ' + (err.message || err));
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '✅ Xác nhận Đã thi công & Lưu Hệ thống'; }
  }
}

const _lvState = { code: '', mode: 'relief', radius: 600, targetPct: 85, wire: 'ABC70', data: null };

async function openLvTransferModal(code, defaultMode = 'relief') {
  if (typeof switchTab === 'function' && typeof loadLvTransferTab === 'function') {
    switchTab('lv-transfer');
    await loadLvTransferTab(code, defaultMode);
    return;
  }
  _ensureCapModal();
  _lvState.code = code;
  _lvState.mode = defaultMode || 'relief';
  document.getElementById('capAnalysisModal').classList.remove('hidden');
  await refreshLvTransferModal();
}

async function refreshLvTransferModal() {
  const titleEl = document.getElementById('capModalTitle');
  const bodyEl = document.getElementById('capModalBody');
  if (!titleEl || !bodyEl) return;
  titleEl.textContent = `⚡ Phân tích Chuyển tải Hạ thế 0.4kV & Điểm cắt Tối ưu (${_lvState.code})`;
  bodyEl.innerHTML = '<div class="p-8 text-center text-slate-500">⏳ Đang tính toán cấu trúc lộ, phụ tải từng nhánh và điểm cắt tối ưu tổn thất...</div>';

  const sd = '';
  const ed = '';
  try {
    const res = await fetch('/api/capacity/lv-transfer-plan', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ma_diem_do: _lvState.code,
        mode: _lvState.mode,
        radius_m: _lvState.radius,
        target_load_pct: _lvState.targetPct,
        wire_type: _lvState.wire,
        start_date: sd,
        end_date: ed,
      }),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.detail || 'Lỗi phân tích chuyển tải hạ thế');
    _lvState.data = d;
    renderLvTransferModalBody();
  } catch (err) {
    bodyEl.innerHTML = `<div class="p-8 text-center text-rose-600">❌ ${escapeHtml(err.message || String(err))}</div>`;
  }
}

function renderLvTransferModalBody() {
  const d = _lvState.data;
  const bodyEl = document.getElementById('capModalBody');
  if (!d || !bodyEl) return;
  const st = d.station;

  const feedersHtml = d.has_lv_topology && d.feeders.length ? `
    <div class="border border-slate-200 rounded-xl overflow-hidden">
      <div class="bg-slate-50 px-3 py-2 font-bold text-slate-800 border-b flex items-center justify-between">
        <span>🌿 Cấu trúc &amp; Phụ tải Từng Lộ Hạ áp (${d.pole_count} cột • Tổn thất lưới trước tách: ${d.total_loss_before_kw} kW • Sụt áp max: ${d.max_vdrop_before_pct}%)</span>
      </div>
      <div class="grid grid-cols-2 md:grid-cols-4 gap-2 p-2.5 bg-white">
        ${d.feeders.map(f => `
          <div class="border border-slate-200 rounded-lg p-2 bg-slate-50/70">
            <div class="font-bold text-[#164397]">Lộ ${escapeHtml(f.feeder)} <span class="text-[10px] font-normal text-slate-500">(${f.pole_count} cột)</span></div>
            <div class="text-sm font-extrabold text-slate-900 num">${f.allocated_kva} kVA <span class="text-[11px] font-semibold text-sky-700">(${f.pct_of_station}%)</span></div>
            <div class="text-[10px] text-slate-600">${f.cust_count} KH (1P: ${f.cust_1p}, 3P: ${f.cust_3p}, SXKD: ${f.cust_sxkd})</div>
            <div class="text-[10px] text-slate-500">Tổn thất lộ: ${f.loss_kw} kW</div>
          </div>`).join('')}
      </div>
    </div>` : `
    <div class="bg-amber-50 border border-amber-200 rounded-xl p-3 flex flex-wrap items-center justify-between gap-2">
      <div class="text-amber-900">⚠️ Trạm <b>${escapeHtml(st.ten_tba)}</b> chưa có dữ liệu chi tiết từng Cột &amp; Khách hàng hạ thế từ TTHT. Bấm nút bên cạnh để kéo ngay cấu trúc các lộ (A, B, C...) về tính điểm cắt tối ưu!</div>
      <button id="lvSyncBtn" type="button" onclick="syncLvTopologyNow()" class="px-3 py-1.5 rounded-lg bg-amber-600 hover:bg-amber-700 text-white font-bold cursor-pointer shrink-0" data-tip="Thực hiện thao tác: 🔄 Kéo Topo Hạ thế từ TTHT.">🔄 Kéo Topo Hạ thế từ TTHT</button>
    </div>`;

  const cutsHtml = (d.cut_options || []).length ? `
    <div class="border border-emerald-200 rounded-xl overflow-hidden">
      <div class="bg-emerald-50 px-3 py-2 font-bold text-emerald-900 border-b">✂️ Top Điểm Cắt Lèo Tối ưu theo Tổn thất (ΔP) &amp; Khoảng cách</div>
      <div class="overflow-x-auto">
        <table class="w-full text-[11px]">
          <thead class="bg-slate-50 text-slate-600 border-b">
            <tr>
              <th class="p-2 text-left">Điểm cắt (Cột / Lộ)</th>
              <th class="p-2 text-left">Chuyển sang Trạm nhận</th>
              <th class="p-2 text-right">Tải chuyển</th>
              <th class="p-2 text-center">Trạm A (Trước→Sau)</th>
              <th class="p-2 text-center">Trạm B (Trước→Sau)</th>
              <th class="p-2 text-right">Giảm ΔP / Sụt áp</th>
              <th class="p-2 text-right">Thao tác</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            ${d.cut_options.map(c => `
              <tr class="hover:bg-emerald-50/30">
                <td class="p-2 font-bold text-[#164397]">Cột ${escapeHtml(c.so_cot)} <span class="text-[10px] font-normal text-slate-500">(Lộ ${escapeHtml(c.feeder)})</span></td>
                <td class="p-2"><div class="font-semibold text-slate-800">${escapeHtml(c.target_name)}</div><div class="text-[10px] text-sky-700">📍 Cách ${c.distance_m} m ${c.is_confirmed_tie ? '• ✅ Đã liên thông' : ''}</div></td>
                <td class="p-2 text-right num font-bold">${c.transfer_kva} kVA<div class="text-[10px] font-normal text-slate-500">${c.transfer_cust} KH</div></td>
                <td class="p-2 text-center num"><span class="text-rose-600">${c.a_before_pct}%</span> → <b class="text-emerald-700">${c.a_after_pct}%</b></td>
                <td class="p-2 text-center num">${c.b_before_pct}% → <b class="${c.b_after_pct > 85 ? 'text-amber-700' : 'text-emerald-700'}">${c.b_after_pct}%</b></td>
                <td class="p-2 text-right num"><b class="${c.loss_saved_kw >= 0 ? 'text-emerald-700' : 'text-amber-700'}">${c.loss_saved_kw >= 0 ? `-${c.loss_saved_kw}` : `+${Math.abs(c.loss_saved_kw)}`} kW</b><div class="text-[10px] text-slate-500">ΔU nhánh: ${c.tie_vdrop_pct}%</div></td>
                <td class="p-2 text-right whitespace-nowrap space-x-1">
                  ${c.pole_lat && c.pole_lon ? `<a href="https://www.google.com/maps?q=${c.pole_lat},${c.pole_lon}" target="_blank" class="px-1.5 py-0.5 rounded bg-sky-50 border border-sky-200 text-sky-800 font-semibold">🗺️ Cột</a>` : ''}
                  <button type="button" onclick="saveLvAdjacency('${escapeHtml(st.ma_diem_do)}', '${escapeHtml(c.target_code)}', ${c.distance_m})" class="px-1.5 py-0.5 rounded bg-slate-100 hover:bg-slate-200 text-slate-700 font-semibold cursor-pointer" data-tip="Thực hiện thao tác: 🔗 Lưu.">🔗 Lưu</button>
                  <button type="button" onclick="copyLvZalo('${escapeHtml(c.so_cot)}', '${escapeHtml(c.feeder)}', '${escapeHtml(c.target_name)}', ${c.transfer_kva}, ${c.a_after_pct}, ${c.b_after_pct})" class="px-1.5 py-0.5 rounded bg-[#0068FF] text-white font-semibold cursor-pointer" data-tip="Thực hiện thao tác: 💬 Zalo.">💬 Zalo</button>
                </td>
              </tr>`).join('')}
          </tbody>
        </table>
      </div>
    </div>` : '';

  const allocHtml = `
    <div class="border border-blue-200 rounded-xl overflow-hidden">
      <div class="bg-blue-50 px-3 py-2 font-bold text-[#164397] border-b flex flex-wrap items-center justify-between gap-2">
        <span>${d.mode === 'emergency_100' ? '🚨 Phương án Phân bổ Khôi phục 100% Tải Sự cố (Đa trạm)' : '⚖️ Phương án San tải Phân bổ theo Trạm Lân cận'}</span>
        <span>Khôi phục: <b class="${d.restored_pct >= 100 ? 'text-emerald-700' : 'text-rose-600'}">${d.restored_pct}%</b> (${d.transferred_kva} / ${d.needed_kva} kVA${d.unserved_kva > 0 ? ` • Thiếu ${d.unserved_kva} kVA` : ''})</span>
      </div>
      ${(d.allocations || []).length ? `
        <table class="w-full text-[11px]">
          <thead class="bg-slate-50 text-slate-600 border-b">
            <tr>
              <th class="p-2 text-left">Lộ / Điểm cấp</th>
              <th class="p-2 text-left">Trạm nhận tải</th>
              <th class="p-2 text-right">Khoảng cách</th>
              <th class="p-2 text-right">Nhận hộ</th>
              <th class="p-2 text-center">Tải Trạm nhận (Trước→Sau)</th>
              <th class="p-2 text-right">Thao tác</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            ${d.allocations.map(al => `
              <tr>
                <td class="p-2 font-semibold">Lộ ${escapeHtml(al.feeder)}${al.pole_hint ? ` (${escapeHtml(al.pole_hint)})` : ''}</td>
                <td class="p-2 font-bold text-slate-800">${escapeHtml(al.target_name)}</td>
                <td class="p-2 text-right num text-sky-700">${al.distance_m !== null ? `${al.distance_m} m` : '—'}</td>
                <td class="p-2 text-right num font-bold">${al.allocated_kva} kVA</td>
                <td class="p-2 text-center num">${al.b_before_pct}% → <b class="${al.b_after_pct > 85 ? 'text-amber-700' : 'text-emerald-700'}">${al.b_after_pct}%</b></td>
                <td class="p-2 text-right space-x-1">
                  ${al.lat && al.lon ? `<a href="https://www.google.com/maps?q=${al.lat},${al.lon}" target="_blank" class="px-1.5 py-0.5 rounded bg-sky-50 border border-sky-200 text-sky-800 font-semibold">🗺️ Maps</a>` : ''}
                  <button type="button" onclick="saveLvAdjacency('${escapeHtml(st.ma_diem_do)}', '${escapeHtml(al.target_code)}', ${al.distance_m || 0})" class="px-1.5 py-0.5 rounded bg-slate-100 hover:bg-slate-200 font-semibold cursor-pointer" data-tip="Thực hiện thao tác: 🔗 Lưu liên thông.">🔗 Lưu liên thông</button>
                </td>
              </tr>`).join('')}
          </tbody>
        </table>` : '<div class="p-4 text-center text-slate-500">Không tìm thấy trạm lân cận còn dư tải trong bán kính đang chọn. Hãy thử tăng bán kính GPS hoặc chọn ngưỡng Khẩn cấp 100%.</div>'}
    </div>`;

  bodyEl.innerHTML = `
    <div class="space-y-3">
      <div class="bg-slate-50 border border-slate-200 rounded-xl p-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <div class="font-bold text-sm text-[#164397]">${escapeHtml(st.ten_tba)} (${escapeHtml(st.ma_diem_do)}) — ${st.sdm} kVA</div>
          <div class="text-[11px] text-slate-600">Tải đỉnh: <b>${st.cur_kva} kVA (${st.cur_pct}%)</b> • Cần chuyển: <b class="text-rose-600">${d.needed_kva} kVA</b></div>
        </div>
        ${d.has_lv_topology ? `<button id="lvSyncBtn" type="button" onclick="syncLvTopologyNow()" class="px-2.5 py-1 rounded-lg bg-slate-200 hover:bg-slate-300 text-slate-800 font-semibold cursor-pointer" data-tip="Thực hiện thao tác: 🔄 Cập nhật lại Topo TTHT.">🔄 Cập nhật lại Topo TTHT</button>` : ''}
      </div>

      <div class="grid grid-cols-2 md:grid-cols-4 gap-2">
        <div>
          <label class="block text-[10px] text-slate-600 mb-0.5">Bài toán xử lý</label>
          <select onchange="_lvState.mode=this.value; refreshLvTransferModal()" class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs font-semibold">
            <option value="relief" ${_lvState.mode === 'relief' ? 'selected' : ''}>⚡ San tải chống quá tải (→ ≤75%)</option>
            <option value="emergency_100" ${_lvState.mode === 'emergency_100' ? 'selected' : ''}>🚨 Khôi phục 100% Sự cố Hỏng máy</option>
          </select>
        </div>
        <div>
          <label class="block text-[10px] text-slate-600 mb-0.5">Bán kính tìm trạm GPS</label>
          <select onchange="_lvState.radius=Number(this.value); refreshLvTransferModal()" class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs font-semibold">
            ${[300, 600, 900, 1200, 1500].map(r => `<option value="${r}" ${_lvState.radius === r ? 'selected' : ''}>≤ ${r} m</option>`).join('')}
          </select>
        </div>
        <div>
          <label class="block text-[10px] text-slate-600 mb-0.5">Ngưỡng chịu tải Trạm nhận</label>
          <select onchange="_lvState.targetPct=Number(this.value); refreshLvTransferModal()" class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs font-semibold">
            <option value="80" ${_lvState.targetPct === 80 ? 'selected' : ''}>An toàn (≤ 80% Sđm)</option>
            <option value="85" ${_lvState.targetPct === 85 ? 'selected' : ''}>Tiêu chuẩn (≤ 85% Sđm)</option>
            <option value="100" ${_lvState.targetPct === 100 ? 'selected' : ''}>Khẩn cấp ngắn hạn (≤ 100% Sđm)</option>
          </select>
        </div>
        <div>
          <label class="block text-[10px] text-slate-600 mb-0.5">Dây dẫn hạ áp (tính tổn thất)</label>
          <select onchange="_lvState.wire=this.value; refreshLvTransferModal()" class="w-full px-2 py-1 rounded border border-slate-300 bg-white text-xs font-semibold">
            ${['ABC95', 'ABC70', 'ABC50', 'AV-70', 'AV-50'].map(w => `<option value="${w}" ${_lvState.wire === w ? 'selected' : ''}>${w}</option>`).join('')}
          </select>
        </div>
      </div>

      ${feedersHtml}
      ${cutsHtml}
      ${allocHtml}
    </div>`;
}

async function syncLvTopologyNow() {
  const btn = document.getElementById('lvSyncBtn');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Đang kéo Topo từ TTHT...'; }
  try {
    const res = await fetch(`/api/capacity/lv-sync/${encodeURIComponent(_lvState.code)}`, { method: 'POST' });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Lỗi đồng bộ Topo hạ thế');
    alert(`✅ Đã kéo xong Topo Hạ thế cho ${_lvState.code}: ${data.pole_count} cột và ${data.customer_count} khách hàng!`);
    await refreshLvTransferModal();
  } catch (err) {
    alert('❌ ' + (err.message || err));
  } finally {
    if (btn) { btn.disabled = false; }
  }
}

async function saveLvAdjacency(codeA, codeB, distM) {
  const res = await fetch('/api/capacity/adjacency', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ma_diem_do_a: codeA, ma_diem_do_b: codeB, distance_m: Math.round(distM || 0), note: 'Xác nhận liên thông 0.4kV' }),
  });
  if (!res.ok) return alert('Lỗi lưu liên thông');
  alert('✅ Đã lưu cặp liên thông 0.4kV!');
  await refreshLvTransferModal();
}

function copyLvZalo(soCot, feeder, targetName, kva, aAfter, bAfter) {
  const st = _lvState.data?.station || {};
  const txt = [
    `[LỆNH CHUYỂN TẢI HẠ THẾ 0.4kV] ${st.ten_tba} (${st.ma_diem_do})`,
    `• Phương án: Cắt lèo tại Cột ${soCot} (Lộ ${feeder}) → Đóng chuyển tải sang ${targetName}`,
    `• Công suất chuyển: ~${kva} kVA | Trạm nguồn sau chuyển: ${aAfter}% | Trạm nhận: ${bAfter}%`,
  ].join('\n');
  navigator.clipboard.writeText(txt).then(() => alert('✅ Đã chép Lệnh Thao tác Zalo vào Clipboard!'));
}
