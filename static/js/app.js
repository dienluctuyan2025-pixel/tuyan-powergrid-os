/* Core Analytics Dashboard Views, KPIs, Filters, Charts, and Tab Routing */
async function setPeriod(p, autoLoad = true) {
  periodMode = p;
  document.querySelectorAll('.per-btn').forEach(b => {
    const on = b.dataset.per === p;
    b.classList.toggle('bg-[#164397]', on); b.classList.toggle('text-white', on);
    b.classList.toggle('shadow-sm', on); b.classList.toggle('text-slate-600', !on);
  });
  const cov = await fetch('/api/warehouse/coverage').then(r => r.json());
  const anchor = cov.max_d ? new Date(cov.max_d + 'T00:00:00') : new Date();
  let start = new Date(anchor);
  if (p === '1d') start = new Date(anchor);
  else if (p === '1w') start.setDate(anchor.getDate() - 6);
  else if (p === '1m') start.setDate(anchor.getDate() - 29);
  else if (p === '1q') { const qMonth = Math.floor(anchor.getMonth() / 3) * 3; start = new Date(anchor.getFullYear(), qMonth, 1); }
  else if (p === '1y') start = new Date(anchor.getFullYear(), 0, 1);

  document.getElementById('startDate').value = fmtDate(start);
  document.getElementById('endDate').value = fmtDate(anchor);
  if (autoLoad) await loadWarehouseData();
}

function onCustomDateChange() {
  document.querySelectorAll('.per-btn').forEach(b => { b.classList.remove('bg-[#164397]', 'text-white', 'shadow-sm'); b.classList.add('text-slate-600'); });
  loadWarehouseData();
}

async function loadSystemStatus() {
  const [h, cov, tt] = await Promise.all([
    fetch('/api/health').then(r => r.json()),
    fetch('/api/warehouse/coverage').then(r => r.json()),
    fetch('/api/ttht/status').then(r => r.json()).catch(() => ({})),
  ]);
  document.getElementById('healthBadge').textContent = `${h.ma_don_vi} • ${h.master_tba_count} ĐĐ Master • ${h.master_xt_count} XT${h.pending_failures ? ` • ${h.pending_failures} lỗi chờ bù` : ''}`;
  document.getElementById('whCoverageBadge').textContent = cov.days > 0 ? `${cov.days} ngày (${fmtDt(cov.min_d).slice(0, 5)} → ${fmtDt(cov.max_d).slice(0, 5)})` : 'Chưa có dữ liệu kho';
  const pct = Math.min(100, Math.round(((cov.days || 0) / 365) * 100));
  document.getElementById('whCoverageBar').style.width = `${Math.max(cov.days ? 6 : 0, pct)}%`;
  document.getElementById('whRowsMini').textContent = cov.total_rows ? `${fmt(cov.total_rows, 0)} dòng` : '0 dòng';

  const linesEl = document.getElementById('whFreshnessLines');
  const cardEl = document.getElementById('whCoverageCard');
  window._lastWarehouseCov = cov;
  if (linesEl) {
    const todayStr = new Date().toISOString().slice(0, 10);
    const todayMs = new Date(todayStr).getTime();
    let lagDays = 99;
    if (cov.max_d) {
      lagDays = Math.max(0, Math.round((todayMs - new Date(cov.max_d.slice(0, 10)).getTime()) / 86400000));
    }
    let lvLagDays = 99;
    const lvDateStr = cov.lv_doxa_last_at ? String(cov.lv_doxa_last_at).slice(0, 10) : '';
    if (lvDateStr) {
      lvLagDays = Math.max(0, Math.round((todayMs - new Date(lvDateStr).getTime()) / 86400000));
    }
    const lvMiss = Math.max(0, (cov.lv_pole_tbas || 0) - (cov.lv_doxa_tbas || 0));

    const doxaDot = (lagDays === 0 && !h.pending_failures) ? '🟢' : (lagDays <= 1 && !h.pending_failures ? '🟡' : '🔴');
    const doxaTxt = cov.max_d
      ? (lagDays === 0 ? `${fmtDt(cov.max_d).slice(0, 5)} (Hôm nay)` : `${fmtDt(cov.max_d).slice(0, 5)} (Trễ ${lagDays}n${h.pending_failures ? `, ${h.pending_failures} lỗi` : ''})`)
      : 'Chưa đồng bộ';
    const ttOk = Boolean(tt.has_cookie && !tt.expired);
    const ttDot = ttOk ? '🟢' : '🔴';
    const ttDate = cov.ttht_last_sync ? fmtDt(cov.ttht_last_sync).slice(0, 5) : '—';
    const ttTxt = `${ttDate} • ${cov.ttht_gis_count || 0} GPS • ${ttOk ? 'OK' : 'Hết hạn'}`;

    const lvDot = (lvLagDays === 0 && lvMiss === 0) ? '🟢' : (lvLagDays <= 1 && lvMiss <= 2 ? '🟡' : '🔴');
    const lvDateLbl = lvDateStr ? fmtDt(lvDateStr).slice(0, 5) : '—';
    const custActStr = cov.lv_cust_actual ? fmt(cov.lv_cust_actual, 0) : '0';
    const lvTxt = `${cov.lv_doxa_tbas || 0}/${cov.lv_pole_tbas || 0} trạm (${custActStr} KH) • ${lvDateLbl}${lvLagDays > 0 ? ` (Trễ ${lvLagDays}n)` : ''}`;

    const hb = cov.worker_heartbeat || {};
    const hbAgeSec = hb.updated_at ? Math.max(0, Math.round((Date.now() - new Date(hb.updated_at.replace(' ', 'T')).getTime()) / 1000)) : 99999;
    const agentOnline = Boolean(hb.online && hbAgeSec <= 300);
    const vpnOnline = Boolean(agentOnline && hb.vpn_online);
    const agentDot = vpnOnline ? '🟢' : (agentOnline ? '🟡' : '🔴');
    const agentTxt = vpnOnline ? `VPN Online (${hb.host || 'PC'})` : (agentOnline ? 'Chưa bật VPN EVN' : 'Agent offline');

    const issues = [];
    if (lagDays > 0) issues.push(`Doxa2 TBA chậm ${lagDays} ngày (mới tới ${fmtDt(cov.max_d).slice(0, 5)})`);
    if (lvLagDays > 0) issues.push(`Đo đếm KH 0.4kV chậm ${lvLagDays} ngày (mới tới ${lvDateLbl})`);
    if (lvMiss > 0) issues.push(`Còn ${lvMiss} trạm chưa có đo đếm KH 0.4kV`);
    if (h.pending_failures > 0) issues.push(`${h.pending_failures} luồng Doxa2 TBA lỗi chờ bù`);
    if (!ttOk) issues.push('Cookie TTHT hết hạn');
    const rawHbErr = String(hb.last_error || '').trim();
    const friendlyHbErr = rawHbErr.startsWith('Command ') || rawHbErr.includes('gh.exe')
      ? 'Đẩy DB lên Cloud gặp lỗi mạng tạm thời (máy đang tự đồng bộ lại)'
      : rawHbErr;
    if (friendlyHbErr) issues.push(friendlyHbErr);

    linesEl.innerHTML = `
      <div class="flex justify-between items-center"><span class="font-semibold">Doxa2 TBA:</span><span class="num">${doxaDot} ${doxaTxt}</span></div>
      <div onclick="if(typeof openTthtSyncModal==='function')openTthtSyncModal()" class="flex justify-between items-center cursor-pointer hover:text-[#164397]"><span class="font-semibold">TTHT:</span><span class="num">${ttDot} ${ttTxt}</span></div>
      <div class="flex justify-between items-center"><span class="font-semibold">0.4kV KH:</span><span class="num">${lvDot} ${lvTxt}</span></div>
      <div class="flex justify-between items-center"><span class="font-semibold">Agent/VPN:</span><span class="num">${agentDot} ${agentTxt}</span></div>
      ${issues.length ? `<div class="pt-1.5 flex gap-1"><button type="button" onclick="triggerCloudCatchupSync()" class="flex-1 py-1 px-2 rounded-lg bg-[#F58220] hover:bg-amber-600 text-white font-bold text-[10px] cursor-pointer">🔄 Đồng bộ bù ngay</button><button type="button" onclick="showMissingLvModal()" class="py-1 px-2 rounded-lg bg-white border border-amber-300 text-amber-900 font-bold text-[10px] cursor-pointer">📋 Chi tiết${lvMiss > 0 ? ` (${lvMiss})` : ''}</button></div>` : ''}
    `;
    if (cardEl) {
      if (issues.length > 0) {
        cardEl.className = 'rounded-xl bg-amber-50 border border-amber-300 p-3 text-[11px]';
      } else {
        cardEl.className = 'rounded-xl bg-[#EFF5FF] border border-blue-200 p-3 text-[11px]';
      }
    }
    _renderGlobalStaleBanner(issues, vpnOnline, lvMiss);
  }
}

function _renderGlobalStaleBanner(issues, vpnOnline, lvMiss) {
  let banner = document.getElementById('whGlobalStaleBanner');
  const mainEl = document.querySelector('main');
  if (!mainEl) return;
  if (!issues || !issues.length) {
    if (banner) banner.remove();
    return;
  }
  if (!banner) {
    banner = document.createElement('div');
    banner.id = 'whGlobalStaleBanner';
    mainEl.prepend(banner);
  }
  banner.className = 'mx-4 mt-3 mb-1 rounded-xl border border-amber-300 bg-amber-50 px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs text-amber-950 shadow-sm';
  banner.innerHTML = `
    <div class="flex items-center gap-2 flex-wrap">
      <span class="font-extrabold">⚠️ Cảnh báo Dữ liệu Kho:</span>
      <span>${issues.join(' • ')}</span>
      <span class="px-2 py-0.5 rounded-full text-[10px] font-bold ${vpnOnline ? 'bg-emerald-100 text-emerald-800' : 'bg-rose-100 text-rose-800'}">${vpnOnline ? '🟢 VPN EVNCPC sẵn sàng' : '🔴 Chưa thấy VPN EVNCPC'}</span>
    </div>
    <div class="flex items-center gap-1.5">
      ${lvMiss > 0 ? `<button type="button" onclick="showMissingLvModal()" class="px-2.5 py-1 rounded-lg bg-white border border-amber-300 text-amber-900 font-bold text-[11px] cursor-pointer">📋 Xem trạm thiếu (${lvMiss})</button>` : ''}
      <button type="button" onclick="triggerCloudCatchupSync()" class="px-3 py-1 rounded-lg bg-[#F58220] hover:bg-amber-600 text-white font-bold text-[11px] cursor-pointer">🔄 Đồng bộ Bù Ngay</button>
      <button type="button" onclick="document.getElementById('whGlobalStaleBanner')?.remove()" class="px-2 py-1 rounded bg-amber-100 hover:bg-amber-200 font-bold text-[11px] cursor-pointer">✕</button>
    </div>
  `;
}

window.showMissingLvModal = function () {
  const cov = window._lastWarehouseCov || {};
  const list = cov.lv_missing_tbas || [];
  const hb = cov.worker_heartbeat || {};
  const lvDateStr = cov.lv_doxa_last_at ? String(cov.lv_doxa_last_at).slice(0, 16).replace('T', ' ') : 'Chưa có';
  const custAct = cov.lv_cust_actual ? fmt(cov.lv_cust_actual, 0) : '0';
  const custTot = cov.lv_cust_total ? fmt(cov.lv_cust_total, 0) : custAct;
  document.getElementById('whMissingLvModal')?.remove();
  const modal = document.createElement('div');
  modal.id = 'whMissingLvModal';
  modal.className = 'fixed inset-0 z-[10050] bg-slate-900/50 flex items-center justify-center p-4';
  modal.innerHTML = `
    <div class="bg-white rounded-2xl border border-slate-200 shadow-2xl max-w-lg w-full p-5 space-y-3 text-xs max-h-[90vh] overflow-y-auto">
      <div class="flex items-center justify-between border-b pb-2.5">
        <div>
          <h3 class="font-extrabold text-[#164397] text-sm">📊 Kiểm toán Độ Đầy Đủ &amp; Độ Tươi Dữ Liệu Kho</h3>
          <p class="text-[11px] text-slate-500">Giải thích rõ phần nào đã đủ 100%, phần nào còn thiếu hoặc bị trễ ngày.</p>
        </div>
        <button type="button" onclick="document.getElementById('whMissingLvModal')?.remove()" class="px-2 py-1 rounded bg-slate-100 font-bold cursor-pointer">✕</button>
      </div>
      <div class="space-y-2">
        <div class="p-2.5 rounded-xl bg-slate-50 border border-slate-200">
          <div class="font-bold text-slate-800">1. Sản lượng &amp; Dòng pha đầu trạm TBA (Doxa2)</div>
          <div class="text-slate-600 mt-0.5">Kho hiện có <b>${cov.days || 0} ngày</b> (${cov.min_d || '—'} → <b>${cov.max_d || '—'}</b>), tổng <b>${fmt(cov.total_rows || 0, 0)}</b> dòng đo đếm đầu trạm.</div>
        </div>
        <div class="p-2.5 rounded-xl bg-slate-50 border border-slate-200">
          <div class="font-bold text-slate-800">2. Sơ đồ cột &amp; GPS Trạm biến áp (TTHT)</div>
          <div class="text-slate-600 mt-0.5">Đã có <b>${cov.ttht_gis_count || 0}</b> trạm GPS và <b>${cov.lv_pole_tbas || 0}</b> trạm có sơ đồ cột hạ thế 0.4kV (đồng bộ gần nhất: <b>${cov.ttht_last_sync || '—'}</b>).</div>
        </div>
        <div class="p-2.5 rounded-xl bg-amber-50 border border-amber-300">
          <div class="font-bold text-amber-950">3. Đo đếm từng công tơ khách hàng 0.4kV (Doxa2)</div>
          <div class="text-amber-900 mt-0.5">Đã có số đo thực cho <b>${cov.lv_doxa_tbas || 0} / ${cov.lv_pole_tbas || 0} trạm</b> (<b>${custAct} / ${custTot}</b> công tơ KH), cập nhật gần nhất lúc <b>${lvDateStr}</b>.</div>
        </div>
        <div class="p-2.5 rounded-xl bg-slate-50 border border-slate-200">
          <div class="font-bold text-slate-800">4. Máy chủ Đồng bộ tự động &amp; VPN EVNCPC</div>
          <div class="text-slate-600 mt-0.5">Host: <b>${hb.host || 'Chưa rõ'}</b> • VPN: <b>${hb.vpn_online ? 'Online' : 'Offline'}</b> • Nhịp cuối: <b>${hb.updated_at || '—'}</b>${hb.last_error ? ` • <span class="text-rose-700 font-bold">${(String(hb.last_error).startsWith('Command ') || String(hb.last_error).includes('gh.exe')) ? 'Đẩy DB lên Cloud gặp lỗi mạng tạm' : hb.last_error}</span>` : ''}</div>
        </div>
      </div>
      <div>
        <div class="font-bold text-slate-800 mb-1">📌 Danh sách trạm có cột 0.4kV nhưng CHƯA có đo đếm công tơ KH (${list.length} trạm):</div>
        <div class="max-h-40 overflow-y-auto space-y-1">
          ${list.length ? list.map(x => `<div class="px-2.5 py-1.5 rounded bg-rose-50 border border-rose-200 flex justify-between"><b>${x.ten_tba}</b><span class="font-mono text-slate-600">${x.ma_diem_do}</span></div>`).join('') : '<div class="text-emerald-700 font-semibold">✅ Không có trạm nào bị thiếu đo đếm công tơ KH.</div>'}
        </div>
      </div>
      <div class="flex justify-end gap-2 pt-2 border-t">
        <button type="button" onclick="document.getElementById('whMissingLvModal')?.remove(); triggerCloudCatchupSync();" class="px-3.5 py-1.5 rounded-lg bg-[#F58220] text-white font-bold cursor-pointer">🔄 Đồng bộ Bù Ngay</button>
      </div>
    </div>`;
  document.body.appendChild(modal);
};

window.triggerCloudCatchupSync = async function () {
  try {
    // Try local Companion first (if running on PC with VPN), fallback to Firebase relay job
    const localOk = await fetch('http://127.0.0.1:18120/sync/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'all' }),
    }).then(r => r.ok).catch(() => false);
    if (localOk) {
      alert('⏳ Máy chủ Companion đang chạy đồng bộ bù toàn bộ (TTHT + Doxa2 TBA + 454 trạm KH 0.4kV) và sẽ tự đẩy lên Cloud sau 2–4 phút.');
      return;
    }
    const res = await fetch('/api/cloud/request-sync', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'all' }),
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) {
      const msg = res.status === 403
        ? 'Vui lòng bấm 🔒 Chế độ Xem (góc trên phải) để mở khóa PIN Quản trị trước khi gửi lệnh đồng bộ.'
        : (d.detail || 'Cần mở khóa Quản trị hoặc bật Companion trên máy chủ để đồng bộ.');
      return alert('❌ ' + msg);
    }
    alert('✅ Đã gửi lệnh Đồng bộ Bù qua Cloud! Máy chủ có VPN EVNCPC sẽ tự nhận lệnh và cập nhật sau 2–4 phút.');
  } catch (e) {
    alert('❌ Lỗi gửi lệnh đồng bộ: ' + e.message);
  }
};

function estimateSnapshotHealth(r) {
  if (r.tai_san === 'Đầu nguồn') return { score: 100, level: 'Đầu nguồn', recs: ['Công tơ đầu nguồn / xuất tuyến trung áp.'] };
  let s = 100; const recs = [];
  if (r.mang_tai_pct >= 100) { s -= 32; recs.push(`Quá tải MBA (${r.mang_tai_pct}%).`); }
  else if (r.mang_tai_pct >= 80) { s -= 16; recs.push(`MBA Đầy tải (${r.mang_tai_pct}%).`); }
  if (r.qua_tai_cuon_day === 'Quá tải cuộn dây') { s -= 15; recs.push('Quá tải cuộn dây pha (>100% Iđm).'); }
  if (String(r.danh_gia_u || '').includes('vượt 10%')) { s -= 10; recs.push('Điện áp max vượt ngưỡng +10%.'); }
  if (r.io_pct > 15 && Math.max(r.ia_max || 0, r.ib_max || 0, r.ic_max || 0) >= 5) { s -= r.io_pct > 30 ? 15 : 8; recs.push(`Mất cân bằng pha (Io%=${r.io_pct}%).`); }
  if (r.tinh_trang_cspk === 'Dư bù') { s -= 10; recs.push('Dư bù CSPK.'); }
  else if (r.tinh_trang_cspk === 'Thiếu bù') { s -= 7; recs.push('Thiếu bù CSPK.'); }
  const score = Math.max(0, Math.min(100, Math.round(s)));
  const level = score >= 85 ? 'Tốt' : score >= 65 ? 'Theo dõi' : score >= 45 ? 'Cảnh báo' : 'Nguy cấp';
  if (!recs.length) recs.push('Thông số vận hành ổn định (Dữ liệu Snapshot).');
  return { score, level, recs };
}

let currentViewMode = 'active';
let lastRemSummary = {};

function setViewMode(m) {
  currentViewMode = m;
  const aBtn = document.getElementById('vmActiveBtn');
  const hBtn = document.getElementById('vmHistoryBtn');
  if (aBtn && hBtn) {
    aBtn.className = `px-2.5 py-1 rounded-md cursor-pointer ${m === 'active' ? 'bg-[#164397] text-white' : 'text-slate-600'}`;
    hBtn.className = `px-2.5 py-1 rounded-md cursor-pointer ${m === 'history' ? 'bg-[#164397] text-white' : 'text-slate-600'}`;
  }
  loadWarehouseData();
}

function renderRemSummaryBadges() {
  const el = document.getElementById('remSummaryBadges');
  if (!el) return;
  const s = lastRemSummary || {};
  const curSt = document.getElementById('fStatus')?.value || '';
  const pill = (code, lbl, cnt, cls) => `<button type="button" onclick="toggleKpiStatus('${code}')" class="px-2 py-0.5 rounded-full border cursor-pointer ${curSt === code ? 'ring-2 ring-[#164397] font-bold ' : ''}${cls}" data-tip="Lọc nhanh bảng danh sách theo trạng thái/nhóm cảnh báo này (bấm lại lần nữa để bỏ lọc).">${lbl}: <b class="num">${cnt || 0}</b></button>`;
  el.innerHTML =
    pill('__REM_PLANNED__', '📋 Đã báo Tổ', s.planned, 'bg-sky-50 text-sky-800 border-sky-200') +
    pill('__REM_WAITING__', '⏳ Chờ dữ liệu sau R', s.waiting_data, 'bg-slate-50 text-slate-700 border-slate-200') +
    pill('__REM_PASSED__', '✅ Đạt hậu kiểm', s.passed, 'bg-emerald-50 text-emerald-800 border-emerald-200') +
    pill('__REM_PARTIAL__', '🟡 Giảm 1 phần', s.partial, 'bg-amber-50 text-amber-800 border-amber-200') +
    pill('__REM_FAILED__', '⚠️ Chưa đạt / Tái phát', s.failed, 'bg-rose-50 text-rose-800 border-rose-200') +
    pill('__REM_SIGNAL_LOST__', '🔇 Mất tín hiệu', s.signal_lost, 'bg-zinc-100 text-zinc-700 border-zinc-300') +
    pill('__REM_AUTO__', '💡 Tự ổn (chưa báo R)', s.auto_hints, 'bg-purple-50 text-purple-800 border-purple-200');
}

async function loadWarehouseData() {
  const s = document.getElementById('startDate').value;
  const e = document.getElementById('endDate').value;
  if (!s || !e) return;
  const [cov, whRes, fRes, audRes] = await Promise.all([
    fetch('/api/warehouse/coverage').then(r => r.json()),
    fetch(`/api/warehouse/analytics?start_date=${s}&end_date=${e}&view_mode=${currentViewMode}`).then(r => r.json()),
    fetch(`/api/warehouse/feeder-analytics?start_date=${s}&end_date=${e}&view_mode=${currentViewMode}`).then(r => r.json()),
    fetch('/api/audit/latest').then(r => r.json()),
  ]);
  const banner = document.getElementById('whBanner');
  const expLink = document.getElementById('exportLink');
  if (cov.days > 0) {
    banner.classList.add('hidden');
    expLink.href = `/api/warehouse/export-excel?start_date=${s}&end_date=${e}`;
    allTba = whRes.items || [];
    lastRemSummary = whRes.remediation_summary || {};
    renderRemSummaryBadges();
    feederData = fRes || { kpi: {}, items: [] };
  } else {
    expLink.href = '/api/export/excel';
    const [snapTba, snapXt] = await Promise.all([fetch('/api/dashboard/tba').then(r => r.json()), fetch('/api/dashboard/cspk-xt').then(r => r.json())]);
    const runMeta = snapTba.run_meta;
    if ((snapTba.items || []).length > 0) {
      banner.classList.remove('hidden');
      document.getElementById('whBannerText').innerHTML = `<strong>Chế độ Tạm (Snapshot Run #${snapTba.run_id}: ${runMeta?.start_date || ''} → ${runMeta?.end_date || ''}):</strong> Kho chuỗi thời gian từng ngày chưa được nạp.`;
      allTba = snapTba.items.map(r => {
        const est = estimateSnapshotHealth(r);
        const iMax = Math.max(r.ia_max || 0, r.ib_max || 0, r.ic_max || 0);
        const iPct = (r.idm && r.idm > 0) ? Number(((iMax / r.idm) * 100).toFixed(1)) : null;
        return { ...r, days_total: 1, days_overload: r.danh_gia_smax === 'Quá tải' ? 1 : 0, days_full_load: ['Đầy tải', 'Quá tải'].includes(r.danh_gia_smax) ? 1 : 0, days_overvolt: String(r.danh_gia_u || '').includes('vượt 10%') ? 1 : 0, days_unbalance: (r.ty_le_io_15 || 0) > 0 ? 1 : 0, i_pct: iPct, peak_hour: null, trend_smax_pct: null, load_factor_pct: null, health_score: est.score, risk_level: est.level, recommendations: est.recs, thieu_q_pct: null, du_q_pct: null, _snapshot: true };
      });
      let tot = 0, xau = 0;
      const xtItems = (snapXt.items || []).map(x => {
        if (x.stt !== null && x.ht_p_giao > 0 && !['CT0802011', 'CT0808481'].includes(x.ma_diem_do)) { if (x.ht_danh_gia === 'Bình thường') tot++; else if (x.ht_danh_gia === 'Xấu') xau++; }
        return { stt: x.stt, xt: x.xt, ma_diem_do: x.ma_diem_do, days: 'Kỳ', p_giao: x.ht_p_giao, q_giao: x.ht_q_giao, thieu_pct: x.ht_thieu_pct, du_pct: x.ht_du_pct, danh_gia: x.ht_danh_gia, n1_thieu: x.n1_thieu_pct, n2_thieu: x.n2_thieu_pct };
      });
      const kh = tot + xau;
      const diem = kh > 0 ? (tot === kh ? 2.2 : Number(Math.max(1, 2 * (1 + (tot - kh) / kh)).toFixed(2))) : 0;
      feederData = { kpi: { tot, xau, ke_hoach: kh, diem }, items: xtItems };
    } else {
      banner.classList.add('hidden');
      allTba = []; feederData = { kpi: {}, items: [] };
    }
  }
  auditData = audRes || {};

  const xts = [...new Set(allTba.map(x => x.xt).filter(Boolean))].sort();
  const opts = '<option value="">Tất cả Xuất tuyến</option>' + xts.map(x => `<option value="${x}">${x}</option>`).join('');
  document.getElementById('fXt').innerHTML = opts;
  document.getElementById('execXtFilter').innerHTML = opts;

  renderExec();
  renderCspkXt();
  renderAudit();
  if (currentTab === 'capacity' && typeof loadCapacityPlan === 'function') loadCapacityPlan();
  else if (!['exec', 'cspk-xt', 'master', 'sync', 'capacity'].includes(currentTab)) renderTbaView();
}

function onTopKpiClick(kind) {
  if (kind === 'all') {
    document.getElementById('fTaiSan').value = '';
    setSysSeg('', false);
    switchTab('overview');
  } else if (kind === 'alerts') {
    setExecActionFilter('alerts_only', true);
  } else if (kind === 'health') {
    setExecActionFilter('', true);
  } else if (kind === 'cspk') {
    switchTab('cspk-xt');
  }
}

function setExecActionFilter(act, autoScroll = false) {
  execActionFilter = (execActionFilter === act && act !== '') ? '' : act;
  document.querySelectorAll('.act-card').forEach(c => {
    const on = c.dataset.act === execActionFilter && execActionFilter !== '';
    c.classList.toggle('ring-2', on); c.classList.toggle('ring-[#0f2f52]', on); c.classList.toggle('bg-sky-50/40', on);
  });
  const alertBtn = document.getElementById('topKpiAlerts');
  if (alertBtn) {
    const onAlert = execActionFilter === 'alerts_only';
    alertBtn.classList.toggle('ring-2', onAlert); alertBtn.classList.toggle('ring-rose-500', onAlert);
  }
  document.getElementById('execClearFilterBtn').classList.toggle('hidden', !execActionFilter);
  renderExecTableOnly();
  if (autoScroll) document.getElementById('execTableSection').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function jumpToLvTransfer(code, opts = {}) {
  switchTab('lv-transfer');
  if (typeof loadLvTransferTab === 'function') {
    loadLvTransferTab(code, opts?.mode || null, Boolean(opts?.openStudio));
  }
}

function jumpToCapacity(code) {
  switchTab('capacity');
  setTimeout(() => {
    const inp = document.getElementById('capSearchFilter');
    if (inp) {
      inp.value = code;
      inp.dispatchEvent(new Event('input'));
    }
  }, 220);
}

function toggleExecShowAll() {
  window._execShowAll = !window._execShowAll;
  renderExecTableOnly();
}

function filterExecByXt(xt) {
  const el = document.getElementById('execXtFilter');
  if (el) el.value = (el.value === xt) ? '' : xt;
  renderExecTableOnly();
  document.getElementById('execTableSection')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function clearAllExecFilters() {
  execActionFilter = '';
  window._execShowAll = false;
  ['execSysFilter', 'execXtFilter', 'execRiskFilter', 'execLoaiFilter', 'execSearchFilter'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.value = '';
  });
  setExecActionFilter('');
}

function renderExecTableOnly() {
  const sysSel = document.getElementById('execSysFilter')?.value || '';
  const xtSel = document.getElementById('execXtFilter').value;
  const riskSel = document.getElementById('execRiskFilter')?.value || '';
  const loaiSel = document.getElementById('execLoaiFilter')?.value || '';
  const qRaw = document.getElementById('execSearchFilter')?.value || '';
  const qParsed = typeof parseSmartQuery === 'function' ? parseSmartQuery(qRaw) : null;

  const ndMba = allTba.filter(r => r.tai_san === 'Ngành điện');
  const filtered = ndMba.filter(r => {
    if (sysSel && r.he_thong !== sysSel) return false;
    if (xtSel && r.xt !== xtSel) return false;
    if (riskSel && r.risk_level !== riskSel) return false;
    if (loaiSel && r.loai_mba !== loaiSel) return false;
    if (qParsed ? !matchSmartRow(r, qParsed) : (qRaw && !(`${r.ma_diem_do} ${r.ten_dstb} ${r.tba_xt} ${r.xt}`).toLowerCase().includes(qRaw.toLowerCase()))) return false;
    if (execActionFilter === 'alerts_only') return r.health_score < 65;
    if (execActionFilter && (r.action_group !== execActionFilter || r.health_score >= 82)) return false;
    return true;
  });
  const anyFilter = Boolean(execActionFilter || sysSel || xtSel || riskSel || loaiSel || qRaw.trim());
  const rankedAll = [...filtered].sort((a, b) => a.health_score - b.health_score);
  const attentionRows = rankedAll.filter(r => r.health_score < 82);
  const ranked = anyFilter
    ? rankedAll
    : (window._execShowAll ? attentionRows : attentionRows.slice(0, 40));
  if (typeof updateSmartSearchBadge === 'function') updateSmartSearchBadge('execSearchFilter', ranked.length, ndMba.length);
  document.getElementById('execClearFilterBtn').classList.toggle('hidden', !anyFilter);
  const showAllBtn = document.getElementById('execShowAllBtn');
  if (showAllBtn) {
    showAllBtn.classList.toggle('hidden', anyFilter || attentionRows.length <= 40);
    showAllBtn.textContent = window._execShowAll ? 'Thu gọn Top 40' : `Hiện tất cả (${attentionRows.length})`;
  }

  const labelMap = {
    overload: 'Đang lọc Tổ 1: San tải / Nâng MBA (Smax ≥80%)',
    unbalance: 'Đang lọc Tổ 2: Đảo pha San tải (Quá tải 1 pha / Lệch pha)',
    meter: 'Đang lọc Tổ 3: Kiểm tra Đo đếm / Mất pha TI',
    voltage_cspk: 'Đang lọc Tổ 4: Điện áp (>15% / Thấp áp) & Tụ bù CSPK',
    alerts_only: 'Đang lọc: Trạm Nguy cấp & Cảnh báo (Điểm SK < 65)',
  };
  document.getElementById('execTableTitle').textContent = labelMap[execActionFilter] || (xtSel ? `Bảng Xếp Hạng Ưu Tiên — Xuất tuyến ${xtSel}` : 'Bảng Xếp Hạng Ưu Tiên Đầu Tư & Xử Lý (Điểm SK < 82)');
  const hl = (v) => (typeof highlightMatch === 'function') ? highlightMatch(v ?? '—', qParsed || qRaw) : (v ?? '—');
  document.getElementById('execPriorityCnt').textContent = anyFilter
    ? `${ranked.length} trạm`
    : `${window._execShowAll ? 'Tất cả' : 'Top'} ${ranked.length} / ${attentionRows.length} trạm cần theo dõi (${ndMba.length} tổng)`;
  document.getElementById('execPriorityBody').innerHTML = ranked.map(r => {
    const recs = r.recommendations || [];
    const shownRecs = recs.slice(0, 3);
    const extraCnt = recs.length - shownRecs.length;
    const recsHtml = (shownRecs.map(rec => `<div>• ${rec}</div>`).join('') || '—')
      + (extraCnt > 0 ? `<div class="text-[10px] font-semibold text-[#164397] mt-0.5">+${extraCnt} khuyến nghị khác (nhấp xem 360°)</div>` : '');
    const doxaDiff = (r.evn_ten && r.ten_dstb && r.evn_ten.trim().toLowerCase() !== r.ten_dstb.trim().toLowerCase())
      ? `<span onclick="event.stopPropagation();openMasterForCode('${r.ma_diem_do}')" class="inline-block ml-1 px-1.5 py-0.5 rounded bg-amber-50 border border-amber-200 text-amber-800 text-[10px] font-medium hover:bg-amber-100" title="Tên gốc trên Doxa2">Doxa2: ${escapeHtml(r.evn_ten)}</span>`
      : '';
    const subCode = r.tba_xt ? `<span class="font-mono text-[11px] font-bold text-[#164397] mr-1">${hl(r.tba_xt)}</span>` : '';
    const iPctCls = (r.i_pct !== null && r.i_pct !== undefined && r.i_pct > 100) ? 'text-rose-600 font-bold' : 'text-slate-500';
    const ioSub = (r.io_pct_max !== null && r.io_pct_max !== undefined && r.io_pct_max > 30) ? ` • Io: ${r.io_pct_max}%` : '';
    const canLv = (r.mang_tai_pct || 0) >= 75 || r.action_group === 'overload' || r.action_group === 'unbalance';
    const canCap = (r.mang_tai_pct || 0) >= 80 || r.action_group === 'overload';
    return `
    <tr onclick="openDrawer('${r.he_thong}','${r.ma_diem_do}')" class="hover:bg-sky-50/70 cursor-pointer transition align-top">
      <td class="px-3 py-2.5 whitespace-nowrap">${healthPill(r.health_score)}<div class="text-[10px] text-slate-400 mt-0.5 font-medium">${escapeHtml(r.risk_level || '')}</div></td>
      <td class="px-3 py-2.5 min-w-[230px]">
        <div class="flex flex-wrap items-center gap-1.5">
          ${subCode}<span class="font-bold text-slate-800">${hl(r.ten_dstb)}</span>
          ${badge(r.he_thong)}
          <span class="text-[10px] font-semibold px-1.5 py-0.5 rounded bg-slate-100 text-slate-700 border border-slate-200">${hl(r.xt || '')}</span>
        </div>
        <div class="text-[10px] font-mono text-slate-400 mt-0.5 flex flex-wrap items-center gap-1">
          <span>${hl(r.ma_diem_do)}</span>${doxaDiff}${masterWarnBadge(r)}${opsBadgesHtml(r.ma_diem_do)}
        </div>
      </td>
      <td class="px-2 py-2.5 whitespace-nowrap">${badge(r.issue_type || r.risk_level)}</td>
      <td class="px-2 py-2.5 num whitespace-nowrap">
        <div><span class="font-bold ${(r.mang_tai_pct || 0) >= 80 ? 'text-rose-600' : 'text-slate-800'}">${r.mang_tai_pct ?? '—'}%</span> <span class="text-slate-400">(${fmt(r.s_max)}/${fmt(r.sdm, 0)})</span></div>
        <div class="text-[11px] ${iPctCls}">Imax: ${r.i_pct !== null && r.i_pct !== undefined ? r.i_pct + '% Iđm' : '—'}${ioSub}</div>
      </td>
      <td class="px-2 py-2.5 text-right num whitespace-nowrap">${fmtTrend(r.trend_smax_pct)}</td>
      <td class="px-3 py-2.5 text-slate-700 min-w-[340px] max-w-2xl whitespace-normal leading-relaxed space-y-0.5">${recsHtml}</td>
      <td class="px-3 py-2.5 text-right whitespace-nowrap">
        <div class="inline-flex items-center gap-1">
          ${canLv ? `<button type="button" onclick="event.stopPropagation();jumpToLvTransfer('${r.ma_diem_do}')" class="px-2 py-1 rounded bg-sky-50 hover:bg-sky-100 text-[#164397] border border-sky-200 text-[10px] font-bold">0.4kV</button>` : ''}
          ${canCap ? `<button type="button" onclick="event.stopPropagation();jumpToCapacity('${r.ma_diem_do}')" class="px-2 py-1 rounded bg-amber-50 hover:bg-amber-100 text-amber-800 border border-amber-200 text-[10px] font-bold">Nâng MBA</button>` : ''}
          <button type="button" onclick="event.stopPropagation();openDrawer('${r.he_thong}','${r.ma_diem_do}')" class="px-2 py-1 rounded bg-slate-100 hover:bg-slate-200 text-slate-700 text-[10px] font-bold">360°</button>
        </div>
      </td>
    </tr>`;
  }).join('') || '<tr><td colspan="7" class="p-6 text-center text-slate-400">Không có trạm nào thuộc nhóm lọc này</td></tr>';
}

function renderExecOpsPulse(ndMba) {
  const s = window._opsLedgerData?.summary || {};
  const setVal = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };
  setVal('ex-ops-loaned', s.loaned_count !== undefined ? `${s.loaned_count} máy` : '—');
  setVal('ex-ops-lv', s.lv_transfer_count !== undefined ? `${s.lv_transfer_count} PA` : '—');
  setVal('ex-ops-changes', s.asset_change_count !== undefined ? `${s.asset_change_count} lượt` : '—');
  setVal('ex-ops-spare', s.warehouse_spare_qty !== undefined ? `${s.warehouse_spare_qty} máy` : '—');
  const warnCnt = (ndMba || allTba.filter(r => r.tai_san === 'Ngành điện')).filter(r => (r.master_warns || []).length > 0).length;
  setVal('ex-ops-master', `${warnCnt} trạm`);
}

function renderExecFeederMatrix(ndMba) {
  const box = document.getElementById('execFeederMatrix');
  if (!box) return;
  const fMap = {};
  (feederData.items || []).filter(x => x.stt !== null).forEach(x => { fMap[x.xt] = x; });
  const groups = {};
  (ndMba || []).forEach(r => {
    const xt = r.xt || 'Khác';
    if (!groups[xt]) groups[xt] = [];
    groups[xt].push(r);
  });
  const xts = Object.keys(groups).sort((a, b) => {
    const fa = groups[a].filter(r => r.health_score < 65).length;
    const fb = groups[b].filter(r => r.health_score < 65).length;
    if (fb !== fa) return fb - fa;
    return a.localeCompare(b);
  });
  const metaEl = document.getElementById('execFeederMatrixMeta');
  if (metaEl) metaEl.textContent = `${xts.length} Xuất tuyến • ${ndMba.length} TBA Ngành điện`;
  box.innerHTML = xts.map(xt => {
    const arr = groups[xt];
    const avg = Math.round(arr.reduce((s, r) => s + (r.health_score || 0), 0) / arr.length);
    const crit = arr.filter(r => r.health_score < 65).length;
    const ovl = arr.filter(r => (r.mang_tai_pct || 0) >= 80).length;
    const fInfo = fMap[xt];
    const qNote = fInfo ? (fInfo.op_state === 'Dư bù phát ngược 24/24' ? 'Dư bù' : (fInfo.op_state === 'Thiếu bù (cosφ thấp)' ? 'Thiếu bù' : (fInfo.du_pct > 1.9 ? 'Phát ngược Q' : 'Cân bằng Q'))) : '—';
    const scoreCls = avg >= 85 ? 'text-emerald-700 bg-emerald-50 border-emerald-200' : (avg >= 78 ? 'text-amber-700 bg-amber-50 border-amber-200' : 'text-rose-700 bg-rose-50 border-rose-200');
    return `
      <div onclick="filterExecByXt('${escapeHtml(xt)}')" class="rounded-lg border border-slate-200 hover:border-[#164397] hover:bg-sky-50/40 p-2.5 cursor-pointer transition">
        <div class="flex items-center justify-between gap-1">
          <span class="font-bold text-xs text-[#164397] truncate">${escapeHtml(xt)}</span>
          <div class="flex items-center gap-1 shrink-0">
            <span class="text-[10px] font-extrabold px-1.5 py-0.5 rounded border num ${scoreCls}">${avg}đ</span>
            <button type="button" onclick="event.stopPropagation();openFeederDrawer('${escapeHtml(xt)}')" class="text-[9px] font-bold text-slate-500 hover:text-[#164397] bg-slate-100 hover:bg-blue-100 px-1.5 py-0.5 rounded">360°</button>
          </div>
        </div>
        <div class="flex items-center justify-between text-[10px] text-slate-500 mt-1.5">
          <span><b>${arr.length}</b> TBA • <b>${ovl}</b> ≥80%</span>
          ${crit > 0 ? `<span class="font-bold text-rose-600">${crit} &lt;65đ</span>` : `<span class="text-slate-400">${qNote}</span>`}
        </div>
      </div>`;
  }).join('') || '<div class="col-span-full text-xs text-slate-400 text-center py-4">Chưa có dữ liệu xuất tuyến</div>';
}

function renderExec() {
  const mba = allTba.filter(r => r.tai_san !== 'Đầu nguồn');
  const ndMba = mba.filter(r => r.tai_san === 'Ngành điện');
  const otherMbaCnt = mba.length - ndMba.length;
  const dspmCnt = mba.filter(r => r.he_thong === 'DSPM').length;
  const rfCnt = mba.filter(r => r.he_thong === 'RF').length;
  document.getElementById('ex-total').textContent = mba.length;
  document.getElementById('ex-total-sub').textContent = `${dspmCnt} DSPM + ${rfCnt} RF • ${ndMba.length} Ngành điện + ${otherMbaCnt} KH/RG`;

  const alerts = ndMba.filter(r => r.health_score < 65);
  document.getElementById('ex-alerts').textContent = alerts.length;
  document.getElementById('ex-alerts-sub').textContent = `Trên tổng ${ndMba.length} TBA Ngành điện (<65 điểm)`;
  loadOpsLedger();

  const avgHealth = ndMba.length ? (ndMba.reduce((s, r) => s + r.health_score, 0) / ndMba.length).toFixed(1) : '—';
  document.getElementById('ex-avg-health').textContent = avgHealth !== '—' ? `${avgHealth}/100` : '—';

  const kpi = feederData.kpi || {};
  const duQXt = kpi.du_q_count ?? 0;
  const thieuQXt = kpi.thieu_q_count ?? 0;
  const cspkNeedXt = duQXt + thieuQXt;
  document.getElementById('ex-kpi').textContent = duQXt > 0
    ? `${duQXt} XT phát ngược Q`
    : (thieuQXt > 0 ? `${thieuQXt} XT thiếu Q` : '0 XT lệch Q');
  document.getElementById('ex-kpi-sub').textContent = `Q nhận: ${fmt(kpi.total_q_nhan || 0, 0)} kVarh • Cắt -${kpi.total_kvar_cut || 0} kVar • ${kpi.overcomp_count || 0} TBA dư bù`;

  const aqMba = ndMba.filter(r => r.health_score < 82);
  document.getElementById('aq-overload').textContent = aqMba.filter(r => r.action_group === 'overload').length;
  document.getElementById('aq-unbalance').textContent = aqMba.filter(r => r.action_group === 'unbalance').length;
  document.getElementById('aq-meter').textContent = aqMba.filter(r => r.action_group === 'meter').length;
  document.getElementById('aq-vc').textContent = aqMba.filter(r => r.action_group === 'voltage_cspk').length;

  const nbAl = document.getElementById('navAlertsBadge');
  nbAl.textContent = alerts.length; nbAl.classList.toggle('hidden', alerts.length === 0);
  const ovCnt = ndMba.filter(r => r.qua_tai_cuon_day === 'Quá tải cuộn dây' || r.qua_tai_cuon_day === 'Quá tải 1 pha (Lệch pha)').length;
  const nbOv = document.getElementById('navOverloadBadge');
  nbOv.textContent = ovCnt; nbOv.classList.toggle('hidden', ovCnt === 0);
  const nbXt = document.getElementById('navXtBadge');
  if (cspkNeedXt > 0) { nbXt.textContent = `${cspkNeedXt} XT`; nbXt.classList.remove('hidden'); } else nbXt.classList.add('hidden');

  renderExecOpsPulse(ndMba);
  renderExecFeederMatrix(ndMba);
  renderExecTableOnly();

  const hCats = ['Tốt', 'Theo dõi', 'Cảnh báo', 'Nguy cấp'];
  const hCounts = hCats.map(lv => ndMba.filter(r => r.risk_level === lv).length);
  if (charts.execHealth) charts.execHealth.destroy();
  charts.execHealth = new Chart(document.getElementById('execHealthChart'), {
    type: 'bar',
    data: { labels: hCats, datasets: [{ label: 'Số TBA Ngành điện', data: hCounts, backgroundColor: ['#10B981', '#164397', '#F58220', '#ED1C24'], borderRadius: 6, maxBarThickness: 56 }] },
    options: { plugins: { legend: { display: false } }, scales: { x: { grid: { display: false } }, y: { beginAtZero: true, grid: { color: '#f1f5f9' } } } },
  });

  const mainXts = (feederData.items || []).filter(x => x.stt !== null);
  if (charts.execCspk) charts.execCspk.destroy();
  charts.execCspk = new Chart(document.getElementById('execCspkChart'), {
    type: 'bar',
    data: {
      labels: mainXts.map(x => x.xt),
      datasets: [
        { label: '% Thiếu Q (≤19%)', data: mainXts.map(x => x.thieu_pct || 0), backgroundColor: '#164397', borderRadius: 4, categoryPercentage: 0.72, barPercentage: 0.8 },
        { label: '% Dư Q (≤1.9%)', data: mainXts.map(x => x.du_pct || 0), backgroundColor: '#ED1C24', borderRadius: 4, categoryPercentage: 0.72, barPercentage: 0.8 },
      ],
    },
    options: { plugins: { legend: { position: 'top' } }, scales: { x: { grid: { display: false } }, y: { beginAtZero: true, grid: { color: '#f1f5f9' } } } },
  });
}

function switchTab(tab) {
  currentTab = tab;
  document.querySelectorAll('.nav-btn').forEach(b => {
    const on = b.dataset.tab === tab;
    b.classList.toggle('bg-[#164397]', on); b.classList.toggle('text-white', on);
    b.classList.toggle('font-bold', on); b.classList.toggle('shadow-sm', on);
    b.classList.toggle('text-slate-700', !on);
    b.classList.toggle('hover:bg-blue-50', !on); b.classList.toggle('hover:text-[#164397]', !on);
  });
  document.querySelectorAll('.view-panel').forEach(p => p.classList.add('hidden'));

  const titles = {
    exec: ['Tổng quan & Sức khỏe Lưới điện', 'Phân tích toàn diện từ Kho 3 tầng Bronze Parquet → Silver → Gold'],
    overview: ['1. Mang tải & Tần suất Đỉnh tải MBA', 'Đánh giá Smax/Sđm, P/Q/cosφ, số ngày quá/đầy tải, giờ cao điểm 24h và biến động cuối kỳ'],
    overload: ['2. Cảnh báo Quá tải Cuộn dây (I vs Iđm)', 'So sánh dòng điện 3 pha cực đại với dòng định mức cuộn dây MBA'],
    voltage: ['3. Giám sát Chất lượng Điện áp TBA', 'Theo Điều 6 Thông tư 05/2025/TT-BCT (0,38kV = 380V áp dây DSPM / 220V áp pha RF • Thanh cái: -5%..+10%)'],
    unbalance: ['4. Mất cân bằng pha (Io%) & Thời điểm đỉnh', 'Đối chiếu chuẩn Io% đỉnh theo IA/IB/IC, tách riêng Mất pha/TI và MBA 1 pha'],
    'cspk-xt': ['5. Điều độ Công suất Phản kháng & Tụ bù Lưới', 'Phân tích cân bằng Q theo 3 khung giờ vận hành, định lượng ΔQ (kVar) và phát hiện tụ bù sự cố'],
    'cspk-tba': ['6. Chi tiết Bù CSPK từng Trạm Biến Áp', 'Theo dõi thiếu/dư bù, Qđỉnh, cosφ và vị trí lắp đặt dàn bù hạ thế'],
    capacity: ['7. Tối ưu Công suất MBA, Hoán đổi & San tải', 'Lọc quá tải giả, Lão hóa nhiệt, Đỉnh lịch sử, 3 Kịch bản chống quá tải & Kiểm tra TI/MCCB'],
    'lv-transfer': ['9. Chuyển tải Hạ thế 0.4kV & Cân lưới', 'Phụ tải thực tế từng KH từ Doxa2, Topo cột TTHT, Điểm cắt tối ưu & Tổn thất 2 trạm Trước/Sau'],
    'lv-investment': ['11. Quy hoạch & Thẩm định ĐTXD Lưới Hạ Áp', 'Sàng lọc 454 TBA theo 2-Gui-DV, Tối ưu Cấy mới TBA / Nâng dây / NCS bằng BFS & Phân tích NPV, B/C, IRR, Thv'],
    'mv-investment': ['12. Quy hoạch & Giải tích Lưới Trung thế 22kV', 'Mô hình 10 xuất tuyến PSSAdept (.dat), Giải tích Trào lưu 22kV, Đối chiếu Thiếu sót ĐTXD 2028 & Xuất Excel v20'],
    lifecycle: ['8. Hồ sơ & Lịch sử Vận hành Toàn diện MBA', 'Theo dõi toàn bộ đời máy (SCD Type 2), Nhật ký sự cố, Thí nghiệm, Bảo dưỡng & Sức khỏe 360°'],
    'ops-ledger': ['10. Sổ Theo dõi Biến động & Điều độ Thống nhất', 'Quản lý tập trung toàn Điện lực: MBA đang mượn tạm, 0.4kV đang san tải, Hoán đổi/Nâng MBA & Theo dõi xử lý'],
    master: ['Quản trị Master TBA (DU LIEU TBA • SCD Type 2)', 'Tự động phát hiện mã mới, quản lý lịch sử cấu hình và duyệt trực tiếp trên Web'],
    sync: ['Đồng bộ EVN, Kho Bronze, Bù lỗi & Lập lịch', 'Quản lý nạp bù lịch sử, hàng đợi bù lỗi công tơ và lập lịch tự động 06:00'],
  };
  document.getElementById('pageTitle').textContent = titles[tab][0];
  document.getElementById('pageSub').textContent = titles[tab][1];
  const hideRem = (tab === 'master' || tab === 'sync' || tab === 'capacity' || tab === 'lifecycle' || tab === 'lv-transfer' || tab === 'lv-investment' || tab === 'mv-investment' || tab === 'ops-ledger');
  document.getElementById('remControlBar')?.classList.toggle('hidden', hideRem);

  if (tab === 'exec') document.getElementById('view-exec').classList.remove('hidden');
  else if (tab === 'cspk-xt') document.getElementById('view-cspk-xt').classList.remove('hidden');
  else if (tab === 'capacity') { document.getElementById('view-capacity').classList.remove('hidden'); if (typeof loadCapacityPlan === 'function') loadCapacityPlan(); }
  else if (tab === 'lv-transfer') { document.getElementById('view-lv-transfer').classList.remove('hidden'); if (typeof loadLvTransferTab === 'function') loadLvTransferTab(); if (window.lvTabState?.map) setTimeout(() => { try { window.lvTabState.map.invalidateSize(); } catch (_) { } }, 80); }
  else if (tab === 'lv-investment') { document.getElementById('view-lv-investment').classList.remove('hidden'); if (typeof loadLvInvestmentTab === 'function') loadLvInvestmentTab(); if (window.lvInvState?.map) setTimeout(() => { try { window.lvInvState.map.invalidateSize(); } catch (_) { } }, 80); }
  else if (tab === 'mv-investment') { document.getElementById('view-mv-investment').classList.remove('hidden'); if (typeof loadMvInvestmentTab === 'function') loadMvInvestmentTab(); if (window.mvInvState?.map) setTimeout(() => { try { window.mvInvState.map.invalidateSize(); } catch (_) { } }, 80); }
  else if (tab === 'lifecycle') { document.getElementById('view-lifecycle').classList.remove('hidden'); if (typeof loadMbaLifecycle === 'function') loadMbaLifecycle(); }
  else if (tab === 'ops-ledger') { document.getElementById('view-ops-ledger').classList.remove('hidden'); if (typeof loadOpsLedger === 'function') loadOpsLedger(); }
  else if (tab === 'master') { document.getElementById('view-master').classList.remove('hidden'); loadMasterTba(); }
  else if (tab === 'sync') { document.getElementById('view-sync').classList.remove('hidden'); loadSyncOpsPanel(); }
  else {
    document.getElementById('view-tba').classList.remove('hidden');
    document.getElementById('fBadXtWrap').classList.toggle('hidden', tab !== 'cspk-tba');
    sortKey = tab === 'overview' ? 'mang_tai_pct' : tab === 'overload' ? 'i_pct' : tab === 'voltage' ? 'u_dev_pct' : tab === 'unbalance' ? 'unb_priority_score' : 'du_q_pct';
    sortAsc = false;
    setSysSeg(sysSeg, false);
    populateStatusFilter();
    resetPageAndRender();
  }
}

function setSysSeg(s, rerender = true) {
  sysSeg = s;
  document.querySelectorAll('.seg-btn').forEach(b => {
    const on = b.dataset.seg === s;
    b.classList.toggle('bg-[#164397]', on); b.classList.toggle('text-white', on);
    b.classList.toggle('shadow-sm', on); b.classList.toggle('text-slate-600', !on);
    b.classList.toggle('hover:text-[#164397]', !on);
  });
  if (rerender) resetPageAndRender();
}

function populateStatusFilter() {
  const map = {
    overview: ['Non tải', 'Bình thường', 'Đầy tải', 'Quá tải', 'Không lấy được giá trị Smax', 'Lỗi kênh P công tơ', 'Công tơ KH', 'Đầu nguồn / XT'],
    overload: ['Quá tải 1 pha (Lệch pha)', 'Quá tải cuộn dây', '__NEAR_IDM__', 'Bình thường', 'Không tải / Mất dòng', 'Công tơ KH', 'Đầu nguồn / XT'],
    voltage: ['Quá áp cực đoan (>+15%)', 'Thấp áp giờ tải (<-10%)', 'Cao áp (+10–15%)', 'Bình thường', 'Trung/Cao áp (22kV+)'],
    unbalance: ['__CAUSE_OVERLOAD__', '__NEAR_OVERLOAD__', '__CHRONIC_UNB__', 'Nghi mất pha / Hỏng TI', 'mất cân bằng pha lớn', 'mất cân bằng pha', '__SIGN_OR_BAL__', '__IDLE_OR_1P__', 'có dấu hiệu mất cân bằng pha', 'cân bằng pha', 'Không tải / Rỗng', 'MBA 1 pha'],
    'cspk-tba': ['Dư bù', 'Thiếu bù', 'Bình thường'],
  };
  const labelMap = { '__NEAR_IDM__': 'Tiệm cận (85–100% Iđm)', '__SIGN_OR_BAL__': 'Dấu hiệu / Cân bằng (≤15%)', '__IDLE_OR_1P__': 'Không tải / MBA 1 pha', '__CAUSE_OVERLOAD__': '🔥 Lệch pha gây quá tải (≥100% Iđm)', '__NEAR_OVERLOAD__': '⚠ Sắp quá tải vì lệch pha (85–100%)', '__CHRONIC_UNB__': '⏱ Lệch kinh niên 24/7' };
  document.getElementById('fStatus').innerHTML = '<option value="">Tất cả Trạng thái</option>' + (map[currentTab] || []).map(x => `<option value="${x}">${labelMap[x] || x}</option>`).join('');
}

function resetPageAndRender() { page = 1; renderTbaView(); }
function changePage(d) { page += d; renderTbaView(); }
function setSort(k) { if (sortKey === k) sortAsc = !sortAsc; else { sortKey = k; sortAsc = false; } renderTbaView(); }

let tbaChartsHidden = false;
function toggleTbaCharts() {
  tbaChartsHidden = !tbaChartsHidden;
  const btn = document.getElementById('toggleChartsBtn');
  if (btn) btn.textContent = tbaChartsHidden ? '📊 Hiện biểu đồ' : '📊 Ẩn biểu đồ';
  renderTbaView();
}
function setTablePageSize(val) {
  pageSize = parseInt(val, 10) || 25;
  const sfPs = document.getElementById('sfPageSize');
  const topPs = document.getElementById('topPageSize');
  if (sfPs) sfPs.value = String(pageSize);
  if (topPs) topPs.value = String(pageSize);
  resetPageAndRender();
}
function scrollToTbaTop() {
  document.getElementById('view-tba')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function toggleKpiStatus(statusVal) {
  const sel = document.getElementById('fStatus');
  if (!sel) return;
  const next = (sel.value === statusVal) ? '' : statusVal;
  if (next && !Array.from(sel.options).some(o => o.value === next)) {
    const opt = document.createElement('option');
    opt.value = next;
    opt.textContent = next.replace(/^__|__$/g, '').replace(/_/g, ' ');
    sel.appendChild(opt);
  }
  sel.value = next;
  resetPageAndRender();
}

function kpiCard(label, val, borderCls, textCls = 'text-slate-900', filterVal = null) {
  if (filterVal !== null) {
    const active = document.getElementById('fStatus')?.value === filterVal && filterVal !== '';
    const ring = active ? 'ring-2 ring-[#0f2f52] bg-sky-50/40' : '';
    return `<button onclick="toggleKpiStatus('${filterVal}')" class="text-left bg-white border border-slate-200 border-l-4 ${borderCls} ${ring} rounded-xl p-4 shadow-sm hover:shadow-md transition cursor-pointer" data-tip="Lọc nhanh bảng danh sách theo trạng thái/nhóm cảnh báo này (bấm lại lần nữa để bỏ lọc)."><div class="flex justify-between items-center gap-1"><span class="text-xs text-slate-500 font-medium">${label}</span><span class="text-[10px] text-blue-600 font-semibold">${active ? 'Bỏ lọc' : 'Lọc ▾'}</span></div><div class="text-2xl font-extrabold mt-1 num ${textCls}">${val}</div></button>`;
  }
  return `<div class="bg-white border border-slate-200 border-l-4 ${borderCls} rounded-xl p-4 shadow-sm"><div class="text-xs text-slate-500 font-medium">${label}</div><div class="text-2xl font-extrabold mt-1 num ${textCls}">${val}</div></div>`;
}

let tbaBarMode = 'pct';
function setTbaBarMode(m) {
  tbaBarMode = m;
  const bPct = document.getElementById('barModePct'), bKva = document.getElementById('barModeKva');
  if (bPct && bKva) {
    bPct.className = m === 'pct' ? 'px-2 py-0.5 rounded bg-[#164397] text-white' : 'px-2 py-0.5 rounded text-slate-600';
    bKva.className = m === 'kva' ? 'px-2 py-0.5 rounded bg-[#164397] text-white' : 'px-2 py-0.5 rounded text-slate-600';
  }
  document.getElementById('tbaBarTitle').textContent = m === 'pct'
    ? 'Top 15 TBA Mang tải cao nhất (% Smax/Sđm • Ngưỡng 80% & 100%)'
    : 'So sánh Sđm vs Smax Đỉnh Kỳ (Top 15 theo % Mang tải)';
  renderTbaOverviewCharts(lastFilteredTbaRows);
}

function toggleRecurrenceFilter(lv) {
  const sel = document.getElementById('sfRecurrence');
  if (!sel) return;
  sel.value = (sel.value === lv) ? '' : lv;
  resetPageAndRender();
}

function renderViewKpis(rows) {
  if (typeof renderRemSummaryBadges === 'function') renderRemSummaryBadges();
  const el = document.getElementById('tbaKpis');
  const strip = document.getElementById('tbaRecurrenceStrip');
  if (currentTab === 'overview') {
    el.className = 'grid grid-cols-2 md:grid-cols-5 gap-3';
    const c = { 'Non tải': 0, 'Bình thường': 0, 'Đầy tải': 0, 'Quá tải': 0 };
    let otherErr = 0, firstOtherStatus = '';
    rows.forEach(r => {
      if (c[r.danh_gia_smax] !== undefined) c[r.danh_gia_smax]++;
      else { otherErr++; if (!firstOtherStatus) firstOtherStatus = r.danh_gia_smax || 'Không lấy được giá trị Smax'; }
    });
    el.innerHTML =
      kpiCard('Non tải (<30%)', c['Non tải'], 'border-l-slate-400', 'text-slate-700', 'Non tải') +
      kpiCard('Bình thường (30–80%)', c['Bình thường'], 'border-l-emerald-500', 'text-emerald-700', 'Bình thường') +
      kpiCard('Đầy tải (80–100%)', c['Đầy tải'], 'border-l-amber-500', 'text-amber-600', 'Đầy tải') +
      kpiCard('Quá tải (≥100%)', c['Quá tải'], 'border-l-rose-600', 'text-rose-600', 'Quá tải') +
      kpiCard('Lỗi Smax / CT KH', otherErr, 'border-l-purple-500', 'text-purple-700', firstOtherStatus || 'Không lấy được giá trị Smax');

    if (strip) {
      const recCounts = { 'Lặp lại thường xuyên': 0, 'Lặp lại định kỳ': 0, 'Đột biến đơn lẻ': 0, 'Non tải dài hạn': 0 };
      let missingDaysCnt = 0;
      rows.forEach(r => {
        if (recCounts[r.recurrence_level] !== undefined) recCounts[r.recurrence_level]++;
        if (r.expected_days && r.days_total < r.expected_days) missingDaysCnt++;
      });
      const curRec = document.getElementById('sfRecurrence')?.value || '';
      const recPill = (lv, label, cnt, cls) => {
        const on = curRec === lv;
        return `<button onclick="toggleRecurrenceFilter('${lv}')" class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full border transition cursor-pointer ${cls} ${on ? 'ring-2 ring-[#164397] shadow-sm' : 'hover:opacity-85'}" data-tip="Lọc nhanh bảng danh sách theo trạng thái/nhóm cảnh báo này (bấm lại lần nữa để bỏ lọc)."><span>${label}:</span><b class="num">${cnt}</b></button>`;
      };
      strip.classList.remove('hidden');
      strip.innerHTML = `<span class="font-bold text-[#164397] uppercase text-[11px] mr-1">Phân tích Tần suất Lặp:</span>` +
        recPill('Lặp lại thường xuyên', 'Lặp thường xuyên (≥50% / Chuỗi ≥5n)', recCounts['Lặp lại thường xuyên'], 'bg-rose-50 text-rose-800 border-rose-300 font-bold') +
        recPill('Lặp lại định kỳ', 'Lặp định kỳ (≥3n / 15–49%)', recCounts['Lặp lại định kỳ'], 'bg-amber-50 text-amber-800 border-amber-300 font-semibold') +
        recPill('Đột biến đơn lẻ', 'Đột biến (1–2n)', recCounts['Đột biến đơn lẻ'], 'bg-sky-50 text-sky-700 border-sky-200 font-semibold') +
        recPill('Non tải dài hạn', 'Non tải dài hạn (<20%)', recCounts['Non tải dài hạn'], 'bg-slate-100 text-slate-700 border-slate-300 font-semibold') +
        (missingDaysCnt ? `<span class="ml-auto text-[11px] text-slate-500">Lưu ý: <b class="text-amber-700 num">${missingDaysCnt}</b> trạm có số ngày dữ liệu ít hơn toàn kỳ</span>` : '');
    }
  } else {
    if (strip && currentTab !== 'unbalance') strip.classList.add('hidden');
    if (currentTab === 'overload') {
      el.className = 'grid grid-cols-2 md:grid-cols-5 gap-3';
      const sp = rows.filter(r => r.qua_tai_cuon_day === 'Quá tải 1 pha (Lệch pha)').length;
      const qt = rows.filter(r => r.qua_tai_cuon_day === 'Quá tải cuộn dây').length;
      const near = rows.filter(r => r.i_pct !== null && r.i_pct >= 85 && r.i_pct < 100).length;
      const bt = rows.filter(r => r.qua_tai_cuon_day === 'Bình thường').length;
      const idleOrOther = rows.filter(r => !['Quá tải 1 pha (Lệch pha)', 'Quá tải cuộn dây', 'Bình thường'].includes(r.qua_tai_cuon_day)).length;
      el.innerHTML =
        kpiCard('Quá tải 1 pha (Đảo pha)', sp, 'border-l-amber-500', 'text-amber-600', 'Quá tải 1 pha (Lệch pha)') +
        kpiCard('Quá tải toàn cuộn (≥100%)', qt, 'border-l-rose-600', 'text-rose-600', 'Quá tải cuộn dây') +
        kpiCard('Tiệm cận (85–100% Iđm)', near, 'border-l-orange-400', 'text-orange-600', '__NEAR_IDM__') +
        kpiCard('Vận hành bình thường', bt, 'border-l-emerald-500', 'text-emerald-700', 'Bình thường') +
        kpiCard('Không tải / CT KH', idleOrOther, 'border-l-slate-400', 'text-slate-600', 'Không tải / Mất dòng');
    } else if (currentTab === 'voltage') {
      el.className = 'grid grid-cols-2 md:grid-cols-5 gap-3';
      const sev = rows.filter(r => String(r.danh_gia_u).includes('cực đoan')).length;
      const low = rows.filter(r => String(r.danh_gia_u).includes('Thấp áp')).length;
      const mild = rows.filter(r => String(r.danh_gia_u).includes('Cao áp')).length;
      const bt = rows.filter(r => r.danh_gia_u === 'Bình thường').length;
      const mv = rows.filter(r => String(r.danh_gia_u).includes('Trung/Cao áp')).length;
      el.innerHTML =
        kpiCard('Quá áp cực đoan (>+15%)', sev, 'border-l-rose-600', 'text-rose-600', 'Quá áp cực đoan (>+15%)') +
        kpiCard('Thấp áp giờ tải (<-10%)', low, 'border-l-orange-500', 'text-orange-600', 'Thấp áp giờ tải (<-10%)') +
        kpiCard('Cao áp (+10–15%)', mild, 'border-l-amber-400', 'text-amber-700', 'Cao áp (+10–15%)') +
        kpiCard('Điện áp bình thường', bt, 'border-l-emerald-500', 'text-emerald-700', 'Bình thường') +
        kpiCard('Trung/Cao áp (22kV+)', mv, 'border-l-sky-500', 'text-sky-700', 'Trung/Cao áp (22kV+)');
    } else if (currentTab === 'unbalance') {
      el.className = 'grid grid-cols-2 md:grid-cols-5 gap-3';
      const fault = rows.filter(r => r.danh_gia_mcb === 'Nghi mất pha / Hỏng TI').length;
      const big = rows.filter(r => r.danh_gia_mcb === 'mất cân bằng pha lớn').length;
      const med = rows.filter(r => r.danh_gia_mcb === 'mất cân bằng pha').length;
      const ok = rows.filter(r => ['có dấu hiệu mất cân bằng pha', 'cân bằng pha'].includes(r.danh_gia_mcb)).length;
      const idle1p = rows.filter(r => ['Không tải / Rỗng', 'MBA 1 pha'].includes(r.danh_gia_mcb)).length;
      el.innerHTML =
        kpiCard('Nghi mất pha / Hỏng TI', fault, 'border-l-purple-600', 'text-purple-700', 'Nghi mất pha / Hỏng TI') +
        kpiCard('Lệch pha lớn (>30%)', big, 'border-l-rose-600', 'text-rose-600', 'mất cân bằng pha lớn') +
        kpiCard('Mất cân bằng (15–30%)', med, 'border-l-orange-500', 'text-orange-600', 'mất cân bằng pha') +
        kpiCard('Dấu hiệu / Cân bằng (≤15%)', ok, 'border-l-emerald-500', 'text-emerald-700', '__SIGN_OR_BAL__') +
        kpiCard('Không tải / MBA 1 pha', idle1p, 'border-l-slate-400', 'text-slate-600', '__IDLE_OR_1P__');
      if (strip) {
        const causeOver = rows.filter(r => (r.i_pct || 0) >= 100 && r.io_pct > 15 && r.loai_mba !== '1 pha').length;
        const nearOver = rows.filter(r => (r.i_pct || 0) >= 85 && (r.i_pct || 0) < 100 && r.io_pct > 15 && r.loai_mba !== '1 pha').length;
        const chronic = rows.filter(r => r.unb_pattern === 'Lệch kinh niên 24/7').length;
        const curSt = document.getElementById('fStatus')?.value || '';
        const unbPill = (code, label, cnt, cls) => {
          const on = curSt === code;
          return `<button onclick="toggleKpiStatus('${code}')" class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full border transition cursor-pointer ${cls} ${on ? 'ring-2 ring-[#164397] shadow-sm' : 'hover:opacity-85'}" data-tip="Lọc nhanh bảng danh sách theo trạng thái/nhóm cảnh báo này (bấm lại lần nữa để bỏ lọc)."><span>${label}:</span><b class="num">${cnt}</b></button>`;
        };
        strip.classList.remove('hidden');
        strip.innerHTML = `<span class="font-bold text-[#164397] uppercase text-[11px] mr-1">Liên kết Quá tải ↔ Lệch pha:</span>` +
          unbPill('__CAUSE_OVERLOAD__', '🔥 Gây quá tải (≥100% Iđm)', causeOver, 'bg-rose-50 text-rose-800 border-rose-300 font-bold') +
          unbPill('__NEAR_OVERLOAD__', '⚠ Sắp quá tải (85–100% Iđm)', nearOver, 'bg-amber-50 text-amber-800 border-amber-300 font-semibold') +
          unbPill('__CHRONIC_UNB__', '⏱ Lệch kinh niên 24/7', chronic, 'bg-purple-50 text-purple-800 border-purple-300 font-semibold') +
          `<span class="ml-auto text-[11px] text-slate-500">Nhấp tiêu đề cột để đổi chiều sắp xếp</span>` +
          `<div class="w-full text-[11px] text-slate-600 pt-1.5 mt-0.5 border-t border-slate-200/70 flex flex-wrap items-center gap-x-2 gap-y-0.5"><b class="text-[#164397]">Cách xếp hạng Ưu tiên ▼:</b><span><b class="text-rose-700">&gt;1.000đ</b> Lệch pha đang gây quá tải cuộn dây (≥100% Iđm)</span><span>→</span><span><b class="text-amber-700">400–999đ</b> Sắp quá tải (85–100% Iđm)</span><span>→</span><span><b class="text-slate-700">&lt;400đ</b> Theo dòng trung tính Io (A) × (1 + %Iđm/100)</span><span>→</span><span class="text-slate-400"><b>—</b> MBA 1 pha / Không tải</span></div>`;
      }
    } else {
      el.className = 'grid grid-cols-2 md:grid-cols-4 gap-4';
      const deadCnt = rows.filter(r => r.cspk_diag === 'Tụ nghi sự cố').length;
      const unrepCnt = rows.filter(r => r.cspk_diag === 'Tụ chưa khai báo Master').length;
      const duOverCnt = rows.filter(r => r.cspk_diag === 'Dư Q + Quá áp').length;
      const thHeavyCnt = rows.filter(r => r.cspk_diag === 'Thiếu Q + Tải cao/Áp thấp').length;
      const weCnt = rows.filter(r => r.tba_weekend_spike).length;
      const driftCnt = rows.filter(r => r.tba_drift).length;
      const pfCnt = rows.filter(r => r.tba_pf_asym).length;
      const capHwCnt = rows.filter(r => r.cap_phase_fault || r.stuck_contactor || r.cap_hunting).length;
      const qDeadCnt = rows.filter(r => r.meter_q_dead).length;
      const addKvar = rows.filter(r => (r.cspk_kvar_delta || 0) > 0).reduce((s, r) => s + r.cspk_kvar_delta, 0);
      const freedKva = Math.round(rows.filter(r => (r.cspk_freed_kva || 0) > 0).reduce((s, r) => s + r.cspk_freed_kva, 0));
      el.innerHTML =
        kpiCard('TBA Dư bù (Phát ngược)', rows.filter(r => r.tinh_trang_cspk === 'Dư bù').length, 'border-l-purple-600', 'text-purple-700', 'Dư bù') +
        kpiCard('TBA Thiếu bù (>19%)', rows.filter(r => r.tinh_trang_cspk === 'Thiếu bù').length, 'border-l-amber-500', 'text-amber-600', 'Thiếu bù') +
        kpiCard('Tụ sự cố / Chưa khai báo', `${deadCnt} <span class="text-xs font-normal text-slate-400">sự cố •</span> ${unrepCnt} <span class="text-xs font-normal text-slate-400">chưa khai báo</span>`, 'border-l-rose-600', 'text-rose-600', '__DEAD_OR_UNREP__') +
        kpiCard('Nhu cầu bù & Giải phóng MBA', `+${fmt(addKvar, 0)} <span class="text-xs font-semibold">kVar</span> <span class="text-xs font-normal text-emerald-700">(+${freedKva} kVA)</span>`, 'border-l-[#164397]', 'text-[#164397]', '__THIEU_HEAVY__');

      if (strip) {
        const curSt = document.getElementById('fStatus')?.value || '';
        const cPill = (val, lbl, cnt, cls) => `<button onclick="toggleKpiStatus('${val}')" class="px-2.5 py-1 rounded-full text-[11px] border transition cursor-pointer ${curSt === val ? 'ring-2 ring-[#164397] font-bold ' : ''}${cls}" data-tip="Lọc nhanh bảng danh sách theo trạng thái/nhóm cảnh báo này (bấm lại lần nữa để bỏ lọc).">${lbl} (<span class="num font-bold">${cnt}</span>)</button>`;
        strip.classList.remove('hidden');
        strip.innerHTML =
          cPill('', 'Tất cả', rows.length, 'bg-white text-slate-700 border-slate-300') +
          cPill('__CAP_HW__', 'Đứt chì 1 pha / Dính khởi động từ', capHwCnt, 'bg-rose-100 text-rose-900 border-rose-300 font-bold') +
          cPill('__Q_DEAD__', 'Mất kênh đo Q', qDeadCnt, 'bg-slate-200 text-slate-800 border-slate-300 font-semibold') +
          cPill('__DEAD_CAP__', 'Tụ nghi sự cố', deadCnt, 'bg-rose-50 text-rose-800 border-rose-300 font-semibold') +
          cPill('__UNREP_CAP__', 'Tụ chưa khai báo danh mục', unrepCnt, 'bg-purple-50 text-purple-800 border-purple-300 font-semibold') +
          cPill('__DU_OVER__', 'Dư bù + Quá áp', duOverCnt, 'bg-rose-50 text-rose-700 border-rose-200') +
          cPill('__THIEU_HEAVY__', 'Thiếu bù + Tải cao', thHeavyCnt, 'bg-amber-50 text-amber-800 border-amber-300 font-semibold') +
          cPill('__WE_SPIKE__', 'Tăng cuối tuần (Thứ 7–CN)', weCnt, 'bg-sky-50 text-sky-800 border-sky-200') +
          cPill('__DRIFT__', 'Biến động 3 ngày', driftCnt, 'bg-rose-100 text-rose-800 border-rose-300') +
          cPill('__PF_ASYM__', 'Lệch hệ số công suất 3 pha', pfCnt, 'bg-amber-50 text-amber-900 border-amber-300');
      }
    }
  }
}

let lastFilteredTbaRows = [];

function toggleSuperFilter() {
  document.getElementById('superFilterPanel').classList.toggle('hidden');
}

const SF_ALL_IDS = [
  'fStatus', 'fXt', 'fSearch', 'sfRemStatus', 'sfRecurrence', 'sfLoai', 'sfRisk', 'sfAction',
  'sfBu', 'sfVolt', 'sfSdmMin', 'sfSdmMax', 'sfLoadMin', 'sfLoadMax', 'sfIMin', 'sfIoMin',
  'sfCosMax', 'sfPeakBand', 'sfMaxPhase', 'sfRedMin', 'sfDeltaUMin', 'sfCspkHw',
  'sfCspkPriMin', 'sfCspkStreakMin', 'sfMultiXt', 'sfPasteCodes', 'sfMasterWarn',
];

function getSuperFilterState() {
  const num = (id) => {
    const v = document.getElementById(id)?.value;
    return (v === '' || v === null || v === undefined) ? null : parseFloat(v);
  };
  const val = (id) => document.getElementById(id)?.value || '';
  return {
    remStatus: val('sfRemStatus'),
    recurrence: val('sfRecurrence'),
    loai: val('sfLoai'),
    risk: val('sfRisk'),
    action: val('sfAction'),
    bu: val('sfBu'),
    volt: val('sfVolt'),
    sdmMin: num('sfSdmMin'),
    sdmMax: num('sfSdmMax'),
    loadMin: num('sfLoadMin'),
    loadMax: num('sfLoadMax'),
    iMin: num('sfIMin'),
    ioMin: num('sfIoMin'),
    cosMax: num('sfCosMax'),
    peakBand: val('sfPeakBand'),
    maxPhase: val('sfMaxPhase'),
    redMin: num('sfRedMin'),
    deltaUMin: num('sfDeltaUMin'),
    cspkHw: val('sfCspkHw'),
    cspkPriMin: num('sfCspkPriMin'),
    cspkStreakMin: num('sfCspkStreakMin'),
    multiXt: val('sfMultiXt'),
    pasteCodes: val('sfPasteCodes'),
    masterWarn: val('sfMasterWarn'),
  };
}

let activeVipPreset = '';
const VIP_PRESETS = [
  { key: 'overload', label: '🔥 Quá tải ≥100%', test: r => (r.i_pct || 0) >= 100 || String(r.danh_gia_smax || '').includes('Quá tải') },
  { key: 'phase_swap', label: '🔄 Cần đảo pha', test: r => r.loai_mba !== '1 pha' && (r.i_pct || 0) >= 100 && (r.i_avg_pct || 0) < 100 },
  { key: 'unb30', label: '⚡ Lệch pha >30%', test: r => r.loai_mba !== '1 pha' && (r.io_pct || 0) > 30 },
  { key: 'near85', label: '📈 Đầy tải 85–100%', test: r => (r.i_pct || 0) >= 85 && (r.i_pct || 0) < 100 },
  { key: 'low25', label: '📉 Non tải <25%', test: r => (r.mang_tai_pct || 0) > 0 && (r.mang_tai_pct || 0) < 25 },
  { key: 'overq', label: '🔋 Dư bù', test: r => r.tinh_trang_cspk === 'Dư bù' },
  { key: 'underq', label: '⚡ Thiếu bù', test: r => r.tinh_trang_cspk === 'Thiếu bù' },
  { key: 'crit', label: '🔴 Nguy cấp SK<50', test: r => (r.health_score ?? 100) < 50 },
  { key: 'dspm', label: '📡 DSPM', test: r => r.he_thong === 'DSPM' },
  { key: 'rf', label: '🌐 RF', test: r => r.he_thong === 'RF' },
];

function toggleVipPreset(key) {
  activeVipPreset = (activeVipPreset === key) ? '' : key;
  resetPageAndRender();
}

function renderVipQuickFilterBar() {
  const bar = document.getElementById('vipQuickFilterBar');
  if (!bar) return;
  bar.innerHTML = `<span class="text-[11px] font-bold text-slate-500 mr-0.5">⚡ Lọc nhanh:</span>` + VIP_PRESETS.map(p => {
    const on = activeVipPreset === p.key;
    const cls = on
      ? 'bg-[#164397] text-white border-[#164397] shadow-sm font-bold'
      : 'bg-white hover:bg-blue-50 text-slate-700 border-slate-300 font-medium';
    return `<button type="button" onclick="toggleVipPreset('${p.key}')" class="px-2 py-0.5 rounded-full border text-[11px] transition cursor-pointer ${cls}">${p.label}</button>`;
  }).join('');
}

function syncInlineTableControls() {
  const fSearch = document.getElementById('fSearch');
  const fSearchIn = document.getElementById('fSearchInline');
  const clr = document.getElementById('fSearchInlineClear');
  if (fSearch && fSearchIn && fSearchIn.value !== fSearch.value) fSearchIn.value = fSearch.value;
  if (clr && fSearchIn) clr.classList.toggle('hidden', !fSearchIn.value);

  const fXt = document.getElementById('fXt');
  const fXtIn = document.getElementById('fXtInline');
  if (fXt && fXtIn) {
    if (fXtIn.innerHTML !== fXt.innerHTML) fXtIn.innerHTML = fXt.innerHTML;
    fXtIn.value = fXt.value;
  }
  const fSt = document.getElementById('fStatus');
  const fStIn = document.getElementById('fStatusInline');
  if (fSt && fStIn) {
    if (fStIn.innerHTML !== fSt.innerHTML) fStIn.innerHTML = fSt.innerHTML;
    fStIn.value = fSt.value;
  }
  const resetBtn = document.getElementById('tableResetBtn');
  if (resetBtn) {
    const cnt = [fSearch?.value, fXt?.value, fSt?.value, activeVipPreset].filter(Boolean).length;
    resetBtn.classList.toggle('hidden', cnt === 0);
    resetBtn.textContent = `↺ Đặt lại (${cnt})`;
  }
}

function resetSuperFilters(autoRender = true) {
  activeVipPreset = '';
  SF_ALL_IDS.forEach(id => {
    const el = document.getElementById(id);
    if (el) el.value = '';
  });
  const fSearchIn = document.getElementById('fSearchInline');
  if (fSearchIn) fSearchIn.value = '';
  const clr = document.getElementById('fSearchInlineClear');
  if (clr) clr.classList.add('hidden');
  const badXt = document.getElementById('fBadXtOnly');
  if (badXt) badXt.checked = false;
  const ts = document.getElementById('fTaiSan');
  if (ts) ts.value = 'Ngành điện';
  sysSeg = '';
  document.querySelectorAll('.seg-btn').forEach(b => {
    const on = b.dataset.seg === '';
    b.classList.toggle('bg-[#164397]', on); b.classList.toggle('text-white', on);
    b.classList.toggle('shadow-sm', on); b.classList.toggle('text-slate-600', !on);
  });
  if (autoRender) resetPageAndRender();
}

function applyFilterPreset(preset) {
  resetSuperFilters(false);
  document.getElementById('superFilterPanel').classList.remove('hidden');
  if (preset === 'critical') document.getElementById('sfRisk').value = 'Nguy cấp';
  else if (preset === 'phase_swap') {
    document.getElementById('sfIMin').value = '100';
    document.getElementById('sfLoadMax').value = '80';
    document.getElementById('sfLoai').value = '3 pha';
  } else if (preset === 'overload_80') document.getElementById('sfLoadMin').value = '80';
  else if (preset === 'overload_all') {
    document.getElementById('sfIMin').value = '100';
    document.getElementById('sfLoadMin').value = '80';
  } else if (preset === 'near_idm') {
    document.getElementById('sfIMin').value = '85';
  } else if (preset === 'recurrent') document.getElementById('sfRecurrence').value = 'Lặp lại thường xuyên';
  else if (preset === 'underload_long') document.getElementById('sfRecurrence').value = 'Non tải dài hạn';
  else if (preset === 'peak_evening') document.getElementById('sfPeakBand').value = 'Cao điểm tối';
  else if (preset === 'voltage_bad') document.getElementById('sfVolt').value = 'cực đoan';
  else if (preset === 'voltage_low') document.getElementById('sfVolt').value = 'Thấp áp';
  else if (preset === 'voltage_delta') document.getElementById('sfDeltaUMin').value = '25';
  else if (preset === 'phase_loss') {
    document.getElementById('sfAction').value = 'meter';
    document.getElementById('sfIoMin').value = '30';
  } else if (preset === 'unb_high_red') {
    document.getElementById('sfIoMin').value = '20';
    document.getElementById('sfRedMin').value = '20';
  } else if (preset === 'need_cap') {
    document.getElementById('sfBu').value = 'Cần kiểm tra lại';
    document.getElementById('sfCosMax').value = '0.90';
  } else if (preset === 'over_comp') document.getElementById('sfBu').value = 'CSPK_Dư bù';
  else if (preset === 'cspk_hw') document.getElementById('sfCspkHw').value = 'cap_phase_fault';
  else if (preset === 'cspk_pri') document.getElementById('sfCspkPriMin').value = '70';
  else if (preset === 'unhandled_bad') {
    document.getElementById('sfRemStatus').value = '__UNHANDLED__';
    document.getElementById('sfRisk').value = 'Nguy cấp';
  }
  resetPageAndRender();
}

function syncSuperFilterContext(baseList) {
  document.querySelectorAll('.sf-tab-grp').forEach(el => {
    const tabs = (el.dataset.tabs || '').split(',');
    el.classList.toggle('hidden', !tabs.includes(currentTab));
  });

  const rows = baseList || allTba || [];
  const cnt = (fn) => rows.filter(fn).length;
  const presetsByTab = {
    overview: [
      ['critical', 'Nguy cấp (<48đ)', cnt(r => r.risk_level === 'Nguy cấp'), 'bg-rose-50 text-rose-700 border-rose-200'],
      ['overload_80', 'Đầy/Quá tải (≥80%)', cnt(r => (r.mang_tai_pct || 0) >= 80), 'bg-orange-50 text-orange-700 border-orange-200'],
      ['recurrent', 'Lặp lại thường xuyên', cnt(r => r.recurrence_level === 'Lặp lại thường xuyên'), 'bg-rose-100 text-rose-800 border-rose-300 font-bold'],
      ['underload_long', 'Non tải dài hạn (<20%)', cnt(r => r.recurrence_level === 'Non tải dài hạn'), 'bg-slate-100 text-slate-700 border-slate-300'],
      ['peak_evening', 'Đỉnh cao điểm tối (17–21h)', cnt(r => String(r.peak_band || '').includes('Cao điểm tối')), 'bg-amber-50 text-amber-800 border-amber-200'],
      ['unhandled_bad', 'Nguy cấp chưa xử lý', cnt(r => r.risk_level === 'Nguy cấp' && (!r.rem_overall_status || r.rem_overall_status === 'none')), 'bg-emerald-50 text-emerald-800 border-emerald-200'],
    ],
    overload: [
      ['phase_swap', 'Chỉ cần Đảo pha (I≥100%, S≤80%)', cnt(r => (r.i_pct || 0) >= 100 && (r.mang_tai_pct || 0) <= 80 && r.loai_mba === '3 pha'), 'bg-amber-50 text-amber-800 border-amber-200 font-bold'],
      ['overload_all', 'Quá tải toàn cuộn (I≥100%, S≥80%)', cnt(r => (r.i_pct || 0) >= 100 && (r.mang_tai_pct || 0) >= 80), 'bg-rose-100 text-rose-800 border-rose-300'],
      ['near_idm', 'Tiệm cận (≥85% Iđm)', cnt(r => (r.i_pct || 0) >= 85), 'bg-orange-50 text-orange-700 border-orange-200'],
      ['unhandled_bad', 'Nguy cấp chưa xử lý', cnt(r => r.risk_level === 'Nguy cấp' && (!r.rem_overall_status || r.rem_overall_status === 'none')), 'bg-emerald-50 text-emerald-800 border-emerald-200'],
    ],
    voltage: [
      ['voltage_bad', 'Quá áp cực đoan (>+15%)', cnt(r => String(r.danh_gia_u || '').includes('cực đoan')), 'bg-rose-50 text-rose-700 border-rose-200 font-bold'],
      ['voltage_low', 'Thấp áp giờ tải (<-10%)', cnt(r => String(r.danh_gia_u || '').includes('Thấp áp')), 'bg-orange-50 text-orange-700 border-orange-200'],
      ['voltage_delta', 'Nghi lỏng trung tính / ΔU ≥25V', cnt(r => (r.u_spread || r.delta_u || 0) >= 25), 'bg-amber-50 text-amber-800 border-amber-200'],
    ],
    unbalance: [
      ['phase_swap', 'Cần Đảo pha (I≥100%, S≤80%)', cnt(r => (r.i_pct || 0) >= 100 && (r.mang_tai_pct || 0) <= 80 && r.loai_mba === '3 pha'), 'bg-amber-50 text-amber-800 border-amber-200 font-bold'],
      ['unb_high_red', 'Đảo pha giảm tải ≥20%', cnt(r => (r.io_pct || 0) >= 20 && (r.load_reduction_pct || 0) >= 20), 'bg-emerald-50 text-emerald-800 border-emerald-200 font-semibold'],
      ['phase_loss', 'Nghi mất pha / Hỏng TI', cnt(r => r.action_group === 'meter' && (r.io_pct || 0) >= 30), 'bg-purple-50 text-purple-700 border-purple-200'],
    ],
    'cspk-tba': [
      ['cspk_hw', 'Đứt chì tụ 1 pha', cnt(r => Boolean(r.cap_phase_fault)), 'bg-rose-100 text-rose-800 border-rose-300 font-bold'],
      ['cspk_pri', 'Ưu tiên CSPK ≥ 70đ', cnt(r => (r.cspk_priority_score || 0) >= 70), 'bg-rose-50 text-rose-700 border-rose-200 font-semibold'],
      ['over_comp', 'Dư bù phát ngược Q', cnt(r => r.tinh_trang_cspk === 'Dư bù'), 'bg-fuchsia-50 text-fuchsia-700 border-fuchsia-200'],
      ['need_cap', 'Thiếu bù chưa có dàn tụ', cnt(r => r.vi_tri_bu === 'Cần kiểm tra lại' && (r.cosphi || 1) <= 0.90), 'bg-sky-50 text-[#164397] border-sky-200'],
    ],
  };
  const wrap = document.getElementById('sfContextPresets');
  if (wrap) {
    const list = presetsByTab[currentTab] || presetsByTab.overview;
    wrap.innerHTML = `<span class="text-[11px] font-bold text-[#164397] uppercase mr-1">Lọc nhanh theo Tab:</span>` +
      list.map(([k, lbl, c, cls]) => `<button type="button" onclick="applyFilterPreset('${k}')" class="px-2.5 py-1 rounded-full border text-[11px] hover:opacity-85 cursor-pointer ${cls}" data-tip="Áp dụng nhanh bộ lọc mẫu có sẵn cho nhóm TBA cần quan tâm.">${lbl} (<b class="num">${c}</b>)</button>`).join('');
  }
  renderSavedSuperFilters();
}

function getSavedSuperFilters() {
  try { return JSON.parse(localStorage.getItem('smartgrid_saved_filters_v1') || '[]'); } catch { return []; }
}

function renderSavedSuperFilters() {
  const bar = document.getElementById('sfSavedViewsBar');
  if (!bar) return;
  const saved = getSavedSuperFilters();
  bar.innerHTML = `<span class="font-bold text-slate-600">⭐ Đã lưu:</span>` +
    (saved.length ? saved.map((s, i) => `<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-white border border-slate-300 text-slate-700"><button type="button" onclick="applySavedFilter(${i})" class="font-semibold hover:text-[#164397] cursor-pointer" data-tip="Áp dụng bộ lọc đã lưu trước đó.">${s.name}</button><button type="button" onclick="deleteSavedFilter(${i})" class="text-rose-500 hover:text-rose-700 font-bold cursor-pointer" data-tip="Xóa điều kiện lọc này hoặc đặt lại toàn bộ siêu bộ lọc về mặc định.">×</button></span>`).join('') : '<span class="text-slate-400">Chưa có bộ lọc lưu sẵn</span>');
}

function saveCurrentSuperFilter() {
  const name = prompt('Đặt tên cho Bộ lọc Yêu thích này (VD: Tuyến 476 Cần đảo pha):');
  if (!name || !name.trim()) return;
  const values = {};
  SF_ALL_IDS.forEach(id => {
    const v = document.getElementById(id)?.value;
    if (v) values[id] = v;
  });
  values.fTaiSan = document.getElementById('fTaiSan')?.value ?? 'Ngành điện';
  values.sysSeg = sysSeg || '';
  const saved = getSavedSuperFilters();
  saved.unshift({ name: name.trim(), tab: currentTab, values });
  localStorage.setItem('smartgrid_saved_filters_v1', JSON.stringify(saved.slice(0, 12)));
  renderSavedSuperFilters();
}

function applySavedFilter(idx) {
  const saved = getSavedSuperFilters();
  const item = saved[idx];
  if (!item) return;
  resetSuperFilters(false);
  Object.entries(item.values || {}).forEach(([id, v]) => {
    if (id === 'sysSeg') sysSeg = v;
    else {
      const el = document.getElementById(id);
      if (el) el.value = v;
    }
  });
  setSysSeg(sysSeg, false);
  resetPageAndRender();
}

function deleteSavedFilter(idx) {
  const saved = getSavedSuperFilters();
  saved.splice(idx, 1);
  localStorage.setItem('smartgrid_saved_filters_v1', JSON.stringify(saved));
  renderSavedSuperFilters();
}

function copyFilteredZalo(btn) {
  if (!lastFilteredTbaRows.length) return alert('Không có trạm nào phù hợp bộ lọc.');
  const top = lastFilteredTbaRows.slice(0, 20);
  const lines = [
    `[DANH SÁCH TRẠM CẦN LƯU Ý] (${lastFilteredTbaRows.length} trạm — Tab: ${currentTab})`,
    ...top.map((r, i) => `${i + 1}. ${r.ten_dstb} (${r.ma_diem_do}, XT ${r.xt || '—'}) — SK ${r.health_score}đ | Tải ${r.mang_tai_pct ?? '—'}% | Io ${r.io_pct ?? '—'}% | ${r.issue_type || r.tinh_trang_cspk}`),
    lastFilteredTbaRows.length > 20 ? `... và ${lastFilteredTbaRows.length - 20} trạm khác.` : null,
  ].filter(Boolean).join('\n');
  navigator.clipboard.writeText(lines).then(() => {
    if (btn) {
      const old = btn.textContent;
      btn.textContent = '✓ Đã chép Zalo';
      setTimeout(() => { btn.textContent = old; }, 2000);
    }
  });
}

function clearSingleFilter(ids) {
  ids.forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    if (el.type === 'checkbox') el.checked = false;
    else el.value = '';
  });
  resetPageAndRender();
}

function renderFilterChips(sf) {
  const chips = [];
  const push = (label, ids) => chips.push(`<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-blue-50 text-[#164397] border border-blue-200 font-semibold">${label}<button onclick='clearSingleFilter(${JSON.stringify(ids)})' class="text-rose-600 hover:text-rose-800 font-bold ml-0.5" data-tip="Xóa điều kiện lọc này hoặc đặt lại toàn bộ siêu bộ lọc về mặc định.">×</button></span>`);
  const st = document.getElementById('fStatus')?.value;
  const xt = document.getElementById('fXt')?.value;
  const ts = document.getElementById('fTaiSan')?.value;
  const q = document.getElementById('fSearch')?.value;
  const stMap = {
    '__NEAR_IDM__': 'Tiệm cận (85–100% Iđm)',
    '__SIGN_OR_BAL__': 'Dấu hiệu / Cân bằng (≤15%)',
    '__IDLE_OR_1P__': 'Không tải / MBA 1 pha',
    '__CAUSE_OVERLOAD__': 'Lệch pha gây quá tải (≥100% Iđm)',
    '__NEAR_OVERLOAD__': 'Sắp quá tải (85–100% Iđm)',
    '__CHRONIC_UNB__': 'Lệch kinh niên 24/7',
  };
  if (st) push(`Trạng thái: ${stMap[st] || st}`, ['fStatus']);
  if (xt) push(`XT: ${xt}`, ['fXt']);
  if (ts !== 'Ngành điện') push(`Tài sản: ${ts || 'Tất cả'}`, ['fTaiSan']);
  if (q) push(`Tìm: "${q}"`, ['fSearch']);
  if (sf.recurrence) push(`Lặp: ${sf.recurrence}`, ['sfRecurrence']);
  if (sf.loai) push(`Loại: ${sf.loai}`, ['sfLoai']);
  if (sf.risk) push(`SK: ${sf.risk}`, ['sfRisk']);
  if (sf.action) push(`Tổ đội: ${sf.action}`, ['sfAction']);
  if (sf.bu) push(`Tụ bù: ${sf.bu}`, ['sfBu']);
  if (sf.volt) push(`Áp: ${sf.volt}`, ['sfVolt']);
  if (sf.sdmMin !== null || sf.sdmMax !== null) push(`Sđm: ${sf.sdmMin ?? 0}–${sf.sdmMax ?? '∞'} kVA`, ['sfSdmMin', 'sfSdmMax']);
  if (sf.loadMin !== null || sf.loadMax !== null) push(`%Tải: ${sf.loadMin ?? 0}%–${sf.loadMax ?? '∞'}%`, ['sfLoadMin', 'sfLoadMax']);
  if (sf.iMin !== null) push(`%Iđm ≥ ${sf.iMin}%`, ['sfIMin']);
  if (sf.ioMin !== null) push(`Io% ≥ ${sf.ioMin}%`, ['sfIoMin']);
  if (sf.cosMax !== null) push(`cosφ ≤ ${sf.cosMax}`, ['sfCosMax']);
  const remLblMap = { __UNHANDLED__: 'Chưa báo Tổ', planned: 'Đã báo Tổ', planned_overdue: 'Quá hạn báo Tổ', waiting_data: 'Chờ dữ liệu sau R', passed: 'Đạt hậu kiểm', partial: 'Giảm 1 phần', failed: 'Chưa đạt / Tái phát', signal_lost: 'Mất tín hiệu', __AUTO_HINT__: 'Tự ổn (chưa báo R)' };
  if (sf.remStatus) push(`Báo Tổ: ${remLblMap[sf.remStatus] || sf.remStatus}`, ['sfRemStatus']);
  if (sf.peakBand) push(`Khung giờ: ${sf.peakBand}`, ['sfPeakBand']);
  if (sf.maxPhase) push(`Pha nặng: ${sf.maxPhase}`, ['sfMaxPhase']);
  if (sf.redMin !== null) push(`Giảm tải ≥ ${sf.redMin}%`, ['sfRedMin']);
  if (sf.deltaUMin !== null) push(`ΔU ≥ ${sf.deltaUMin}V`, ['sfDeltaUMin']);
  if (sf.cspkHw) push(`Sự cố tụ: ${sf.cspkHw}`, ['sfCspkHw']);
  if (sf.cspkPriMin !== null) push(`Ưu tiên CSPK ≥ ${sf.cspkPriMin}`, ['sfCspkPriMin']);
  if (sf.cspkStreakMin !== null) push(`Chuỗi VP ≥ ${sf.cspkStreakMin}n`, ['sfCspkStreakMin']);
  if (sf.multiXt) push(`Nhiều XT: ${sf.multiXt}`, ['sfMultiXt']);
  if (sf.pasteCodes) push(`Dán mã Excel`, ['sfPasteCodes']);
  if (sf.masterWarn) push(`Hồ sơ: ${sf.masterWarn}`, ['sfMasterWarn']);

  const badgeEl = document.getElementById('sfActiveBadge');
  const advCnt = [
    sf.remStatus, sf.recurrence, sf.loai, sf.risk, sf.action, sf.bu, sf.volt, sf.sdmMin, sf.sdmMax,
    sf.loadMin, sf.loadMax, sf.iMin, sf.ioMin, sf.cosMax, sf.peakBand, sf.maxPhase, sf.redMin,
    sf.deltaUMin, sf.cspkHw, sf.cspkPriMin, sf.cspkStreakMin, sf.multiXt, sf.pasteCodes, sf.masterWarn,
  ].filter(x => x !== '' && x !== null).length;
  if (badgeEl) { badgeEl.textContent = advCnt; badgeEl.classList.toggle('hidden', advCnt === 0); }

  const resetBtn = document.getElementById('resetFiltersBtn');
  const totalActive = chips.length + (sysSeg ? 1 : 0);
  if (resetBtn) {
    resetBtn.className = totalActive > 0
      ? 'px-2.5 py-1.5 rounded-lg bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-300 font-bold shadow-sm transition cursor-pointer'
      : 'px-2.5 py-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-500 border border-slate-200 font-medium transition cursor-pointer';
    resetBtn.textContent = totalActive > 0 ? `↺ Đặt lại (${totalActive})` : '↺ Đặt lại';
  }
  const tblResetBtn = document.getElementById('tableResetBtn');
  if (tblResetBtn) {
    tblResetBtn.classList.toggle('hidden', totalActive === 0);
    tblResetBtn.textContent = `↺ Đặt lại (${totalActive})`;
  }

  const bar = document.getElementById('sfChipsBar');
  if (bar) {
    bar.classList.toggle('hidden', chips.length === 0);
    bar.innerHTML = chips.length
      ? `<span class="text-slate-500 font-semibold mr-1">Đang lọc (${chips.length}):</span>` + chips.join('') + `<button onclick="resetSuperFilters()" class="ml-auto inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-300 font-bold cursor-pointer" data-tip="Xóa điều kiện lọc này hoặc đặt lại toàn bộ siêu bộ lọc về mặc định.">↺ Xóa tất cả lọc</button>`
      : '';
  }
  return chips.map(c => c.replace(/<[^>]+>/g, '').replace('×', '')).join('; ');
}

async function exportFilteredExcel() {
  const s = document.getElementById('startDate').value;
  const e = document.getElementById('endDate').value;
  if (!lastFilteredTbaRows.length) return alert('Không có trạm nào phù hợp bộ lọc để xuất Excel!');
  const summary = document.getElementById('sfChipsBar')?.textContent?.replace(/×/g, '').trim() || `Hệ thống=${sysSeg || 'Tất cả'}`;
  const res = await fetch('/api/warehouse/export-excel-filtered', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ start_date: s, end_date: e, codes: lastFilteredTbaRows.map(r => r.ma_diem_do), filter_summary: summary }),
  });
  if (!res.ok) return alert('Lỗi xuất Excel bộ lọc');
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url; a.download = `BaoCao_SieuLoc_${s}_to_${e}.xlsx`;
  document.body.appendChild(a); a.click(); a.remove();
  URL.revokeObjectURL(url);
}

function buildTabRecHtml(r, tab, fullMode) {
  const wrapCls = 'px-2.5 py-2 text-[11px] leading-snug text-slate-700 min-w-[250px] max-w-[350px] whitespace-normal';
  const remBadges = [];
  if (r.rem_overall_label) {
    const cls = r.rem_overall_status === 'passed' ? 'bg-emerald-100 text-emerald-800 border-emerald-300' : (['failed', 'relapsed', 'planned_overdue'].includes(r.rem_overall_status) ? 'bg-rose-100 text-rose-800 border-rose-300' : (r.rem_overall_status === 'signal_lost' ? 'bg-zinc-100 text-zinc-700 border-zinc-300' : (r.rem_overall_status === 'planned' ? 'bg-sky-100 text-sky-800 border-sky-300' : 'bg-amber-100 text-amber-800 border-amber-300')));
    remBadges.push(`<div class="mb-1"><span class="inline-block px-1.5 py-0.5 rounded border text-[10px] font-bold ${cls}">${r.rem_overall_label}</span></div>`);
  }
  if ((r.rem_side_effects || []).length) {
    remBadges.push(`<div class="mb-1 text-[10px] text-rose-700 font-bold">⚡ ${r.rem_side_effects.join(' • ')}</div>`);
  }
  if (r.rem_auto_hint) {
    remBadges.push(`<div class="mb-1 text-[10px] text-purple-700 font-semibold">${r.rem_auto_hint}</div>`);
  }
  const remPrefix = remBadges.join('');
  if (fullMode) {
    const recs = r.recommendations || [];
    if (!recs.length) return `<td class="${wrapCls} text-slate-400">${remPrefix}• Vận hành ổn định.</td>`;
    return `<td class="${wrapCls} space-y-0.5">${remPrefix}${recs.map(x => `<div>• ${x}</div>`).join('')}</td>`;
  }
  const lines = [];
  if (tab === 'overview') {
    if ((r.mang_tai_pct || 0) >= 100) lines.push(`<span class="text-rose-700 font-semibold">• Quá tải Smax (${fmt(r.mang_tai_pct, 1)}%, ${r.days_overload}/${r.days_total}n)</span> → San tải / nâng MBA.`);
    else if ((r.mang_tai_pct || 0) >= 80) lines.push(`<span class="text-amber-700 font-semibold">• Đầy tải (${fmt(r.mang_tai_pct, 1)}%, ${r.days_full_load}/${r.days_total}n)</span> → Theo dõi cao điểm.`);
    else if ((r.mang_tai_pct || 0) < 30 && r.danh_gia_smax === 'Non tải') lines.push(`• Non tải (${fmt(r.mang_tai_pct, 1)}%) → Rà soát luân chuyển MBA.`);
    else lines.push(`<span class="text-emerald-700">• Mang tải ${r.danh_gia_smax || 'Bình thường'}.</span>`);
    if (r.single_phase_overload) lines.push(`<span class="text-amber-700 font-semibold">• Pha ${r.i_max_phase || ''} đạt ${fmtFixed(r.i_pct, 1)}%</span> → Đảo pha ngay.`);
  } else if (tab === 'overload') {
    if (r.qua_tai_cuon_day === 'Quá tải 1 pha (Lệch pha)') lines.push(`<span class="text-amber-700 font-semibold">• Quá tải pha ${r.i_max_phase || ''} (${fmtFixed(r.i_pct, 1)}%), Itb ${fmtFixed(r.i_avg_pct, 1)}%</span> → Chỉ cần <b>ĐẢO PHA</b>, chưa cần thay MBA.`);
    else if (r.qua_tai_cuon_day === 'Quá tải cuộn dây') lines.push(`<span class="text-rose-700 font-semibold">• Quá tải toàn cuộn (Itb ${fmtFixed(r.i_avg_pct, 1)}%)</span> → Cần san tải / nâng dung lượng MBA.`);
    else if ((r.i_pct || 0) >= 85) lines.push(`<span class="text-orange-700 font-semibold">• Tiệm cận (${fmtFixed(r.i_pct, 1)}% Iđm)</span> → Cân pha sớm nếu Io% cao.`);
    else lines.push(`<span class="text-emerald-700">• Dòng cuộn dây an toàn.</span>`);
  } else if (tab === 'voltage') {
    if (r.neutral_shift_flag) lines.push(r.he_thong === 'DSPM'
      ? `<span class="text-rose-700 font-semibold">• Lệch áp dây (Δ${fmtFixed(r.u_spread, 0)}V)</span> → Kiểm tra mạch áp / nguồn 3 pha.`
      : `<span class="text-rose-700 font-semibold">• Lệch áp pha (Nghi lỏng dây N • Δ${fmtFixed(r.u_spread, 0)}V)</span> → Kiểm tra dây N & cân pha gấp.`);
    if ((r.days_severe_overvolt || 0) > 0) lines.push(`<span class="text-rose-700 font-semibold">• Quá áp &gt;15% (${r.days_severe_overvolt}/${r.days_total}n)</span> → Hạ nấc phân áp MBA ngay.`);
    else if ((r.days_overvolt || 0) > 0) lines.push(`<span class="text-amber-700 font-semibold">• Cao áp 10–15% (${r.days_overvolt}/${r.days_total}n)</span> → Hạ nấc phân áp khi bảo dưỡng.`);
    if ((r.days_undervolt || 0) > 0) lines.push(`<span class="text-orange-700 font-semibold">• Thấp áp giờ tải (${r.days_undervolt}/${r.days_total}n)</span> → Tăng nấc phân áp / kiểm tra cuối nguồn.`);
    if (!lines.length) lines.push(`<span class="text-emerald-700">• Điện áp đạt chuẩn TT05.</span>`);
  } else if (tab === 'unbalance') {
    if (r.loai_mba === '1 pha' || r.danh_gia_mcb === 'Không tải / Rỗng') lines.push(`<span class="text-slate-400">• ${r.danh_gia_mcb} (Không áp dụng đảo pha).</span>`);
    else if (r.danh_gia_mcb === 'Nghi mất pha / Hỏng TI') lines.push(`<span class="text-purple-700 font-semibold">• Nghi mất pha / Hỏng TI (${r.phase_loss_days || 1}n)</span> → Kiểm tra mạch dòng & cầu chì.`);
    else if (r.io_pct > 15) {
      const phs = [['A', r.ia_max || 0], ['B', r.ib_max || 0], ['C', r.ic_max || 0]].sort((a, b) => b[1] - a[1]);
      lines.push(`<span class="${(r.i_pct || 0) >= 100 ? 'text-rose-700 font-semibold' : 'text-amber-800 font-semibold'}">• Chuyển tải Pha ${phs[0][0]} (${fmtFixed(phs[0][1], 0)}A) → Pha ${phs[2][0]} (${fmtFixed(phs[2][1], 0)}A)</span> về ≈${fmtFixed(r.i_avg_3, 1)}A${r.load_reduction_pct > 0 ? ` (giảm -${fmtFixed(r.load_reduction_pct, 1)}%)` : ''}.`);
    } else lines.push(`<span class="text-emerald-700">• 3 pha cân bằng (Io ${fmtFixed(r.io_pct, 1)}%).</span>`);
  } else {
    if (r.cspk_diag === 'Tụ nghi sự cố') {
      lines.push(`<span class="text-rose-700 font-bold">• Tụ nghi sự cố (cosφ=${r.cosphi_ky ?? '—'}, Qnhận=0)</span> → Kiểm tra aptomat/cầu chì/khởi động từ/bộ ĐK tụ bù.`);
    } else if (r.tinh_trang_cspk === 'Dư bù') {
      const cutTxt = r.cspk_kvar_delta < 0 ? `Cắt/giảm ~${Math.abs(r.cspk_kvar_delta)} kVar tụ nền` : 'Cắt/giảm nấc tụ bù';
      const extra = r.cspk_diag === 'Tụ chưa khai báo Master' ? ' (chưa khai báo Master)' : ((r.u_dev_pct || 0) > 10 ? ` (đang đẩy áp ${r.u_max_all}V)` : '');
      lines.push(`<span class="text-purple-700 font-semibold">• Dư bù ${fmt(r.du_q_pct)}% (~${r.qn_kvar_avg ?? 0} kVar)${extra}</span> → ${cutTxt}.`);
    } else if (r.tinh_trang_cspk === 'Thiếu bù') {
      const addTxt = r.cspk_kvar_delta > 0 ? `Bù +${r.cspk_kvar_delta} kVar (đưa cosφ → 0,92)` : 'Khảo sát lắp tụ bù';
      const gainTxt = (r.cspk_freed_kva > 0 || r.cspk_loss_drop_pct > 0) ? ` — Giải phóng +${r.cspk_freed_kva} kVA MBA, giảm ~${r.cspk_loss_drop_pct}% tổn thất ΔP` : '';
      lines.push(`<span class="text-amber-700 font-semibold">• Thiếu bù ${fmt(r.thieu_q_pct)}% (cosφ=${r.cosphi_ky ?? r.cosphi ?? '—'})</span> → ${addTxt}${gainTxt}.`);
    } else lines.push(`<span class="text-emerald-700">• CSPK đạt chuẩn.</span>`);
  }
  return `<td class="${wrapCls} space-y-0.5">${remPrefix}${lines.join('<br>')}</td>`;
}

function renderTbaView() {
  const st = document.getElementById('fStatus').value;
  const xt = document.getElementById('fXt').value;
  const ts = document.getElementById('fTaiSan').value;
  const qRaw = document.getElementById('fSearch').value;
  const qParsed = typeof parseSmartQuery === 'function' ? parseSmartQuery(qRaw) : null;
  const badXtOnly = currentTab === 'cspk-tba' && document.getElementById('fBadXtOnly').checked;
  const badXtSet = new Set((feederData.items || []).filter(x => x.danh_gia === 'Xấu').map(x => x.xt));
  const sf = getSuperFilterState();
  syncSuperFilterContext(ts ? allTba.filter(r => r.tai_san === ts) : allTba);
  renderFilterChips(sf);

  const multiXtTokens = sf.multiXt ? sf.multiXt.split(/[,;\n]+/).map(x => x.trim().toLowerCase()).filter(Boolean) : [];
  const pasteCodeSet = sf.pasteCodes ? new Set(sf.pasteCodes.split(/[\s,;\n]+/).map(x => x.trim().toUpperCase()).filter(Boolean)) : null;

  const preSysRows = allTba.filter(r => {
    if (xt && r.xt !== xt) return false;
    if (multiXtTokens.length && !multiXtTokens.some(t => String(r.xt || '').toLowerCase().includes(t))) return false;
    if (pasteCodeSet && pasteCodeSet.size && !pasteCodeSet.has(String(r.ma_diem_do || '').toUpperCase())) return false;
    if (ts && r.tai_san !== ts) return false;
    if (badXtOnly && !badXtSet.has(r.xt)) return false;
    if (qParsed ? !matchSmartRow(r, qParsed) : (qRaw && !(`${r.ma_diem_do} ${r.ten_dstb} ${r.tba_xt} ${r.xt}`).toLowerCase().includes(qRaw.toLowerCase()))) return false;
    if (sf.remStatus) {
      if (sf.remStatus === '__UNHANDLED__' && r.rem_overall_status && r.rem_overall_status !== 'none') return false;
      else if (sf.remStatus === '__AUTO_HINT__' && !r.rem_auto_hint) return false;
      else if (sf.remStatus === 'failed' && !['failed', 'relapsed'].includes(r.rem_overall_status)) return false;
      else if (!['__UNHANDLED__', '__AUTO_HINT__', 'failed'].includes(sf.remStatus) && r.rem_overall_status !== sf.remStatus) return false;
    }
    if (sf.recurrence && r.recurrence_level !== sf.recurrence) return false;
    if (sf.loai && r.loai_mba !== sf.loai) return false;
    if (sf.risk && r.risk_level !== sf.risk) return false;
    if (sf.action && r.action_group !== sf.action) return false;
    if (sf.bu) {
      if (sf.bu.startsWith('CSPK_')) { if (r.tinh_trang_cspk !== sf.bu.slice(5)) return false; }
      else if (r.vi_tri_bu !== sf.bu) return false;
    }
    if (sf.volt && !String(r.danh_gia_u || '').includes(sf.volt)) return false;
    if (sf.sdmMin !== null && (r.sdm === null || r.sdm === undefined || r.sdm < sf.sdmMin)) return false;
    if (sf.sdmMax !== null && (r.sdm === null || r.sdm === undefined || r.sdm > sf.sdmMax)) return false;
    if (sf.loadMin !== null && (r.mang_tai_pct === null || r.mang_tai_pct === undefined || r.mang_tai_pct < sf.loadMin)) return false;
    if (sf.loadMax !== null && (r.mang_tai_pct === null || r.mang_tai_pct === undefined || r.mang_tai_pct > sf.loadMax)) return false;
    if (sf.iMin !== null && (r.i_pct === null || r.i_pct === undefined || r.i_pct < sf.iMin)) return false;
    if (sf.ioMin !== null && (r.io_pct === null || r.io_pct === undefined || r.io_pct < sf.ioMin)) return false;
    if (sf.cosMax !== null && (r.cosphi === null || r.cosphi === undefined || r.cosphi > sf.cosMax)) return false;
    if (sf.peakBand && !String(r.peak_band || '').includes(sf.peakBand)) return false;
    if (sf.maxPhase && r.i_max_phase !== sf.maxPhase) return false;
    if (sf.redMin !== null && (r.load_reduction_pct === null || r.load_reduction_pct === undefined || r.load_reduction_pct < sf.redMin)) return false;
    if (sf.deltaUMin !== null && Math.max(r.u_spread || 0, r.delta_u || 0) < sf.deltaUMin) return false;
    if (sf.cspkHw) {
      if (sf.cspkHw === 'cap_phase_fault' && !r.cap_phase_fault) return false;
      if (sf.cspkHw === 'stuck_contactor' && !r.stuck_contactor) return false;
      if (sf.cspkHw === 'cap_hunting' && !r.cap_hunting) return false;
      if (sf.cspkHw === 'cap_overvolt' && !(r.cap_overvolt_hours > 0)) return false;
      if (sf.cspkHw === 'meter_q_dead' && !r.meter_q_dead) return false;
    }
    if (sf.cspkPriMin !== null && (r.cspk_priority_score ?? 0) < sf.cspkPriMin) return false;
    if (sf.cspkStreakMin !== null && (r.cspk_streak ?? 0) < sf.cspkStreakMin) return false;
    if (sf.masterWarn) {
      if (sf.masterWarn === '__LOW_COMP__' && (r.completeness_pct ?? 100) >= 85) return false;
      else if (sf.masterWarn === '__HAS_SPIKE__' && !(r.spikes_filtered > 0)) return false;
      else if (!['__LOW_COMP__', '__HAS_SPIKE__'].includes(sf.masterWarn) && !(r.master_warns || []).some(w => w.includes(sf.masterWarn))) return false;
    }
    return true;
  });
  const dspmCnt = preSysRows.filter(r => r.he_thong === 'DSPM').length;
  const rfCnt = preSysRows.filter(r => r.he_thong === 'RF').length;
  document.querySelectorAll('.seg-btn').forEach(b => {
    if (b.dataset.seg === '') b.textContent = `Tất cả (${preSysRows.length})`;
    else if (b.dataset.seg === 'DSPM') b.textContent = `MBA DSPM (${dspmCnt})`;
    else if (b.dataset.seg === 'RF') b.textContent = `MBA RF SPIDER (${rfCnt})`;
  });

  const baseRows = sysSeg ? preSysRows.filter(r => r.he_thong === sysSeg) : preSysRows;
  renderViewKpis(baseRows);

  const rows = baseRows.filter(r => {
    if (!st) return true;
    if (st === '__REM_PASSED__') return r.rem_overall_status === 'passed';
    if (st === '__REM_PARTIAL__') return r.rem_overall_status === 'partial';
    if (st === '__REM_FAILED__') return r.rem_overall_status === 'failed' || r.rem_overall_status === 'relapsed';
    if (st === '__REM_SIGNAL_LOST__') return r.rem_overall_status === 'signal_lost';
    if (st === '__REM_WAITING__') return r.rem_overall_status === 'waiting_data';
    if (st === '__REM_PLANNED__') return r.rem_overall_status === 'planned' || r.rem_overall_status === 'planned_overdue';
    if (st === '__REM_AUTO__') return Boolean(r.rem_auto_hint);
    if (currentTab === 'overload' && st === '__NEAR_IDM__') return r.i_pct !== null && r.i_pct >= 85 && r.i_pct < 100;
    if (currentTab === 'unbalance' && st === '__SIGN_OR_BAL__') return ['có dấu hiệu mất cân bằng pha', 'cân bằng pha'].includes(r.danh_gia_mcb);
    if (currentTab === 'unbalance' && st === '__IDLE_OR_1P__') return ['Không tải / Rỗng', 'MBA 1 pha'].includes(r.danh_gia_mcb);
    if (currentTab === 'unbalance' && st === '__CAUSE_OVERLOAD__') return (r.i_pct || 0) >= 100 && r.io_pct > 15 && r.loai_mba !== '1 pha';
    if (currentTab === 'cspk-tba') {
      if (st === '__CAP_HW__') return Boolean(r.cap_phase_fault || r.stuck_contactor || r.cap_hunting);
      if (st === '__Q_DEAD__') return Boolean(r.meter_q_dead);
      if (st === '__DEAD_CAP__') return r.cspk_diag === 'Tụ nghi sự cố';
      if (st === '__UNREP_CAP__') return r.cspk_diag === 'Tụ chưa khai báo Master';
      if (st === '__DEAD_OR_UNREP__') return r.cspk_diag === 'Tụ nghi sự cố' || r.cspk_diag === 'Tụ chưa khai báo Master';
      if (st === '__DU_OVER__') return r.cspk_diag === 'Dư Q + Quá áp';
      if (st === '__THIEU_HEAVY__') return r.cspk_diag === 'Thiếu Q + Tải cao/Áp thấp';
      if (st === '__WE_SPIKE__') return Boolean(r.tba_weekend_spike);
      if (st === '__DRIFT__') return Boolean(r.tba_drift);
      if (st === '__PF_ASYM__') return Boolean(r.tba_pf_asym);
    }
    if (currentTab === 'unbalance' && st === '__NEAR_OVERLOAD__') return (r.i_pct || 0) >= 85 && (r.i_pct || 0) < 100 && r.io_pct > 15 && r.loai_mba !== '1 pha';
    if (currentTab === 'unbalance' && st === '__CHRONIC_UNB__') return r.unb_pattern === 'Lệch kinh niên 24/7';
    const v = currentTab === 'overview' ? r.danh_gia_smax : currentTab === 'overload' ? r.qua_tai_cuon_day : currentTab === 'voltage' ? r.danh_gia_u : currentTab === 'unbalance' ? r.danh_gia_mcb : r.tinh_trang_cspk;
    return v === st;
  });
  if (activeVipPreset) {
    const presetObj = VIP_PRESETS.find(p => p.key === activeVipPreset);
    if (presetObj) rows = rows.filter(presetObj.test);
  }
  syncInlineTableControls();
  renderVipQuickFilterBar();
  lastFilteredTbaRows = rows;
  if (typeof updateSmartSearchBadge === 'function') updateSmartSearchBadge('fSearch', rows.length, baseRows.length);
  const hl = (v) => (typeof highlightMatch === 'function') ? highlightMatch(v ?? '—', qParsed || qRaw) : (v ?? '—');

  const qNormSort = (qRaw || '').trim().toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/đ/g, 'd');
  const relScore = (r) => {
    if (!qNormSort) return 0;
    const nm = String(r.ten_dstb || '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/đ/g, 'd');
    const mp = String(r.tba_xt || '').toLowerCase();
    const md = String(r.ma_diem_do || '').toLowerCase();
    if (nm === qNormSort || mp === qNormSort || md === qNormSort) return 3;
    if (nm.includes(qNormSort)) return 2;
    return 1;
  };
  rows.sort((a, b) => {
    if (qNormSort) {
      const ra = relScore(a), rb = relScore(b);
      if (ra !== rb) return rb - ra;
    }
    const fallback = sortAsc ? 1e15 : -1e15;
    const va = a[sortKey] ?? fallback, vb = b[sortKey] ?? fallback;
    if (typeof va === 'number' && typeof vb === 'number') return sortAsc ? va - vb : vb - va;
    return sortAsc ? String(va).localeCompare(String(vb)) : String(vb).localeCompare(String(va));
  });

  const showOverviewCharts = currentTab === 'overview' && !tbaChartsHidden;
  document.getElementById('tbaOverviewCharts').classList.toggle('hidden', !showOverviewCharts);
  if (showOverviewCharts) renderTbaOverviewCharts(rows);

  const showOverloadCharts = currentTab === 'overload' && !tbaChartsHidden;
  document.getElementById('tbaOverloadCharts').classList.toggle('hidden', !showOverloadCharts);
  if (showOverloadCharts) renderTbaOverloadCharts(rows);

  const showVoltageCharts = currentTab === 'voltage' && !tbaChartsHidden;
  document.getElementById('tbaVoltageCharts').classList.toggle('hidden', !showVoltageCharts);
  if (showVoltageCharts) renderTbaVoltageCharts(rows);

  const showUnbalanceCharts = currentTab === 'unbalance' && !tbaChartsHidden;
  document.getElementById('tbaUnbalanceCharts').classList.toggle('hidden', !showUnbalanceCharts);
  if (showUnbalanceCharts) renderTbaUnbalanceCharts(rows);

  const showCspkCharts = currentTab === 'cspk-tba' && !tbaChartsHidden;
  document.getElementById('tbaCspkCharts')?.classList.toggle('hidden', !showCspkCharts);
  if (showCspkCharts) renderTbaCspkCharts(rows);

  const totalPages = Math.max(1, Math.ceil(rows.length / pageSize));
  page = Math.max(1, Math.min(page, totalPages));
  const slice = rows.slice((page - 1) * pageSize, page * pageSize);
  document.getElementById('tbaTableSummary').textContent = `Hiển thị ${slice.length} / ${rows.length} trạm biến áp (DSPM + RF SPIDER)`;
  const pageInfoEl = document.getElementById('pageInfo');
  if (pageInfoEl) pageInfoEl.textContent = `Trang ${page} / ${totalPages}`;
  const topPageInfoEl = document.getElementById('topPageInfo');
  if (topPageInfoEl) topPageInfoEl.textContent = `${page} / ${totalPages}`;
  const fullRec = Boolean(document.getElementById('tbaFullRecToggle')?.checked);
  const th = (label, key, right = false, tip = '') => `<th onclick="setSort('${key}')" data-tip="${tip.replace(/"/g, '&quot;')}" class="sortable px-2.5 py-2.5 whitespace-nowrap ${right ? 'text-right' : ''}">${label} ${sortKey === key ? (sortAsc ? '▲' : '▼') : ''}</th>`;
  const recTh = th('Khuyến nghị & Xử lý', 'health_score', false, 'Khuyến nghị xử lý theo đúng ngữ cảnh tab (tích "Hiện Khuyến nghị đầy đủ" để xem cả 5 mảng)');
  const head = document.getElementById('tbaHead'), body = document.getElementById('tbaBody');

  if (currentTab === 'overview') {
    head.innerHTML = `<tr>${th('SK', 'health_score', false, 'Điểm Sức khỏe tổng hợp (0–100): Tốt ≥82, Theo dõi 65–81, Cảnh báo 48–64, Nguy cấp <48')}${th('HT', 'he_thong', false, 'Hệ thống đo xa: DSPM (tủ hạ áp tổng) hoặc RF SPIDER (công tơ cột/vô tuyến)')}${th('Mã ĐĐ', 'ma_diem_do', false, 'Mã điểm đo chuẩn EVN trên Doxa2 / CMIS')}${th('Mã phụ', 'tba_xt', false, 'Mã trạm phụ nội bộ (T.xxx)')}${th('XT', 'xt', false, 'Xuất tuyến trung áp cấp nguồn cho TBA')}${th('Tên ĐSTB', 'ten_dstb', false, 'Tên Trạm Biến Áp / điểm đo')}${th('Tên Doxa2', 'evn_ten', false, 'Hiển thị tên gốc trên Doxa2 khi khác với Tên ĐSTB trong Master (bấm vào tên để mở Master xử lý)')}${th('Loại', 'loai_mba', false, 'Cấu hình pha MBA (1 pha hoặc 3 pha)')}${th('Đánh giá', 'danh_gia_smax', false, 'Phân mức mang tải: Non tải (<30%), Bình thường (30–80%), Đầy tải (80–100%), Quá tải (≥100%), kèm cảnh báo nếu có pha >100% Iđm')}${th('Tần suất & Tính chất lặp', 'freq_day_pct', false, 'Phân tích tần suất lặp lại ≥80%: Tỷ lệ ngày, Chuỗi ngày liên tiếp dài nhất (Streak) và % thời gian mẫu đo chạm ngưỡng')}${th('% Mang tải', 'mang_tai_pct', true, 'Tỷ lệ phụ tải cực đại kỳ (Smax / Sđm × 100%)')}${th('Smax / Sđm (kVA)', 's_max', true, 'Công suất biểu kiến đỉnh cực đại (kVA) trên Công suất định mức MBA')}${th('Smax TB / HS ĐĐ', 'load_factor_pct', true, 'Smax trung bình các ngày trong kỳ và Hệ số điền đầy đỉnh (= Smax TB / Smax Đỉnh × 100%)')}${th('Pđỉnh / Qđỉnh', 'p_at_smax', true, 'Công suất P (kW) & Q (kVar) tại chính thời điểm đạt đỉnh Smax (giá trị Q âm = dư bù phát ngược); trong ngoặc nếu Pmax kỳ khác Pđỉnh')}${th('cosφ (Đỉnh/Kỳ)', 'cosphi', true, 'Hệ số công suất tại đỉnh Smax (= P/S) và toàn kỳ trong ngoặc (<0,85: Đỏ, <0,90: Cam, ≥0,90: Xanh)')}${th('Khung giờ Lặp / CĐ', 'peak_hour', false, 'Khung giờ lặp lại ≥80% nhiều ngày nhất (hoặc CĐ TB) kèm nhóm biểu giá EVN')}${th('Thời điểm Smax', 'time_s_max', false, 'Ngày & giờ xuất hiện công suất đỉnh Smax lớn nhất trong kỳ')}${th('Biến động cuối kỳ', 'trend_smax_pct', true, 'So sánh Smax trung bình nửa cuối kỳ so với nửa đầu kỳ (> +5%: tăng, < -5%: giảm)')}${recTh}</tr>`;
    body.innerHTML = slice.map(r => {
      const rowHl = r.recurrence_level === 'Lặp lại thường xuyên'
        ? 'bg-rose-50/45 border-l-4 border-l-[#ED1C24] hover:bg-rose-50/80'
        : (r.recurrence_level === 'Lặp lại định kỳ' ? 'bg-amber-50/35 border-l-4 border-l-[#F58220] hover:bg-amber-50/70' : 'hover:bg-sky-50/70');
      const phaseWarn = r.single_phase_overload ? `<div class="text-[10px] text-rose-700 font-bold mt-0.5">⚠ Pha ${fmt(r.i_pct, 0)}% Iđm</div>` : '';
      const missWarn = (r.expected_days && r.days_total < r.expected_days) ? `<span class="ml-1 text-[10px] text-amber-700 font-semibold" title="Thiếu ${r.expected_days - r.days_total} ngày dữ liệu">(${r.days_total}/${r.expected_days}n)</span>` : '';
      const streakTxt = (r.max_streak_full || 0) >= 2 ? ` • Chuỗi <b>${r.max_streak_full}n</b>` : '';
      const smpTxt = (r.freq_sample_pct || 0) > 0 ? ` • ${fmt(r.freq_sample_pct, 1)}% TG` : '';
      const freqCell = r.days_full_load > 0
        ? `<div>${recurrenceBadge(r.recurrence_level)}</div><div class="text-[10px] text-slate-600 mt-0.5 num"><b>${r.days_full_load}/${r.days_total}n</b> (${fmt(r.freq_day_pct ?? 0, 0)}%)${r.days_overload ? ` <span class="text-rose-600 font-bold">• QT ${r.days_overload}n</span>` : ''}${streakTxt}${smpTxt}</div>`
        : `<div>${recurrenceBadge(r.recurrence_level)}</div>${missWarn ? `<div class="text-[10px] text-amber-700 mt-0.5 num">DL: ${r.days_total}/${r.expected_days} ngày</div>` : ''}`;
      const pPeak = r.p_at_smax ?? r.p_max ?? 0;
      const pMaxNote = (r.p_max && Math.abs(r.p_max - pPeak) >= 1) ? `<div class="text-[10px] text-slate-400">Pmax ${fmt(r.p_max)}</div>` : '';
      const qTxt = (r.q_at_smax !== undefined && r.q_at_smax !== null) ? fmt(r.q_at_smax) : '—';
      const refHr = r.peak_repeat_hour ?? r.peak_hour;
      const bandSub = r.peak_band ? `<div class="text-[10px] text-slate-500">${r.peak_band}${r.peak_repeat_days ? ` (${r.peak_repeat_days}n)` : ''}</div>` : '';
      return `<tr onclick="openDrawer('${r.he_thong}','${r.ma_diem_do}')" class="${rowHl} cursor-pointer transition"><td class="px-2.5 py-2 whitespace-nowrap">${healthPill(r.health_score)}</td><td class="px-2 py-2 whitespace-nowrap">${htPill(r.he_thong)}</td><td class="px-2 py-2 font-mono font-semibold text-[#164397] whitespace-nowrap">${hl(r.ma_diem_do)}${missWarn}</td><td class="px-2 py-2 text-slate-500 font-mono whitespace-nowrap">${hl(r.tba_xt || '—')}</td><td class="px-2 py-2 whitespace-nowrap font-medium">${hl(r.xt || '—')}</td><td class="px-2 py-2 font-semibold text-slate-800 whitespace-nowrap">${hl(r.ten_dstb)}${masterWarnBadge(r)}</td>${doxa2NameCell(r)}<td class="px-2 py-2 text-slate-600 whitespace-nowrap">${r.loai_mba || '—'}</td><td class="px-2 py-2 whitespace-nowrap">${badge(r.danh_gia_smax)}${phaseWarn}</td><td class="px-2.5 py-2 whitespace-nowrap">${freqCell}</td><td class="px-2.5 py-2 text-right num font-bold whitespace-nowrap ${r.mang_tai_pct >= 100 ? 'text-rose-600' : (r.mang_tai_pct >= 80 ? 'text-amber-600' : '')}">${r.mang_tai_pct !== null && r.mang_tai_pct !== undefined ? fmt(r.mang_tai_pct, 2) + '%' : '—'}</td><td class="px-2.5 py-2 text-right num whitespace-nowrap"><span class="font-semibold">${fmt(r.s_max)}</span> / ${fmt(r.sdm, 0)}</td><td class="px-2.5 py-2 text-right num whitespace-nowrap text-slate-600">${fmt(r.s_avg_peak)} <span class="text-[10px] text-slate-400">(${fmt(r.load_factor_pct ?? 0, 1)}%)</span></td><td class="px-2.5 py-2 text-right num whitespace-nowrap"><div>${fmt(pPeak)} / <span class="${(r.q_at_smax ?? 0) < 0 ? 'text-purple-700 font-semibold' : ''}">${qTxt}</span></div>${pMaxNote}</td><td class="px-2.5 py-2 text-right num whitespace-nowrap">${fmtCos(r.cosphi, r.cosphi_ky)}</td><td class="px-2.5 py-2 whitespace-nowrap font-medium text-slate-700 num">${fmtPeakHour(refHr)}${bandSub}</td><td class="px-2.5 py-2 text-[11px] text-slate-500 whitespace-nowrap num">${fmtDt(r.time_s_max)}</td><td class="px-2.5 py-2 text-right num whitespace-nowrap">${fmtTrend(r.trend_smax_pct)}</td>${buildTabRecHtml(r, 'overview', fullRec)}</tr>`;
    }).join('');
  } else if (currentTab === 'overload') {
    head.innerHTML = `<tr>${th('SK', 'health_score', false, 'Điểm Sức khỏe tổng hợp (0–100)')}${th('HT', 'he_thong', false, 'Hệ thống đo xa (DSPM / RF SPIDER)')}${th('Mã ĐĐ', 'ma_diem_do', false, 'Mã điểm đo EVN')}${th('Mã phụ', 'tba_xt', false, 'Mã trạm phụ (T.xxx)')}${th('XT', 'xt', false, 'Xuất tuyến trung áp')}${th('Tên ĐSTB', 'ten_dstb', false, 'Tên Trạm Biến Áp')}${th('Tên Doxa2', 'evn_ten', false, 'Hiển thị tên gốc trên Doxa2 khi khác với Tên ĐSTB trong Master (bấm vào tên để mở Master xử lý)')}${th('Loại / Sđm', 'sdm', false, 'Số pha (xác định chuẩn từ danh mục EVN) và Công suất định mức MBA (kVA)')}${th('Tình trạng Cuộn dây', 'qua_tai_cuon_day', false, 'Phân biệt chuẩn: Quá tải toàn cuộn (Itb ≥100% Iđm hoặc 1 pha) vs Quá tải 1 pha cục bộ (Itb <100% Iđm → Đảo pha hết quá tải)')}${th('Tần suất lặp I≥Iđm', 'days_i_overload', false, 'Số ngày có pha vượt ≥100% Iđm và Chuỗi liên tiếp dài nhất')}${th('% Imax/Iđm', 'i_pct', true, 'Tỷ lệ dòng pha nặng nhất / Iđm (≥120%: Đỏ đậm cực đoan, 100–120%: Đỏ, 85–100%: Cam)')}${th('Itb sau cân pha', 'i_avg_pct', true, 'Tỷ lệ % Iđm nếu san đều dòng 3 pha (= (IA+IB+IC)/3 / Iđm). Nếu <100% nghĩa là Đảo pha giải quyết được!')}${th('% Smax', 'mang_tai_pct', true, 'Tỷ lệ mang tải Smax/Sđm (%) để đối chiếu')}${th('Iđm (A)', 'idm', true, 'Dòng điện định mức hạ áp của MBA')}${th('IA (A)', 'ia_max', true, 'Dòng cực đại pha A (đỏ nếu vượt ≥100% Iđm)')}${th('IB (A)', 'ib_max', true, 'Dòng cực đại pha B (đỏ nếu vượt ≥100% Iđm)')}${th('IC (A)', 'ic_max', true, 'Dòng cực đại pha C (đỏ nếu vượt ≥100% Iđm)')}${th('Io đỉnh (A)', 'io_max', true, 'Dòng trung tính Io (A) gây phát nóng dây trung tính khi lệch pha')}${th('Thời điểm Imax', 'time_i_max', false, 'Ngày & giờ xuất hiện dòng pha lớn nhất kỳ')}${recTh}</tr>`;
    body.innerHTML = slice.map(r => {
      const rowHl = ((r.i_pct || 0) >= 120 || r.recurrence_i_level === 'Lặp lại thường xuyên')
        ? 'bg-rose-50/50 border-l-4 border-l-[#ED1C24] hover:bg-rose-50/85'
        : ((r.i_pct || 0) >= 100 ? 'bg-amber-50/35 border-l-4 border-l-[#F58220] hover:bg-amber-50/70' : 'hover:bg-sky-50/70');
      const sdmTxt = r.sdm ? `${fmt(r.sdm, 0)}kVA` : '—';
      const sevBadge = (r.i_pct || 0) >= 120 ? `<div class="text-[10px] text-rose-700 font-extrabold mt-0.5">🔥 Vượt ≥120% Iđm</div>` : '';
      const mismatchWarn = r.i_s_mismatch ? `<div class="text-[10px] text-amber-700 font-semibold mt-0.5" title="Lệch pha thời điểm Smax (${fmt(r.mang_tai_pct, 1)}%) và Imax (${fmt(r.i_pct, 1)}%)">⚠ Lệch S/I</div>` : '';
      const sensorWarn = r.sensor_fault ? `<span class="ml-1 text-[10px] bg-amber-100 text-amber-800 px-1 rounded font-semibold" title="Đã lọc xung nhiễu dòng">Nhiễu</span>` : '';
      const freqICell = (r.days_i_overload || 0) > 0
        ? `<div>${recurrenceBadge(r.recurrence_i_level)}</div><div class="text-[10px] text-slate-600 mt-0.5 num"><b>${r.days_i_overload}/${r.days_total}n</b> (${fmt(r.freq_i_pct ?? 0, 0)}%)${(r.max_streak_i || 0) >= 2 ? ` • Chuỗi <b>${r.max_streak_i}n</b>` : ''}</div>`
        : '<span class="text-slate-400">—</span>';
      const iPctTxt = (r.i_pct !== null && r.i_pct !== undefined) ? `${fmtFixed(r.i_pct, 1)}%` : '—';
      const iPctCls = (r.i_pct || 0) >= 120 ? 'text-[#ED1C24] font-extrabold' : ((r.i_pct || 0) >= 100 ? 'text-rose-600 font-bold' : ((r.i_pct || 0) >= 85 ? 'text-amber-600 font-bold' : 'text-slate-700'));
      const iAvgTxt = (r.i_avg_pct !== null && r.i_avg_pct !== undefined) ? `${fmtFixed(r.i_avg_pct, 1)}%` : '—';
      const iAvgCls = (r.i_avg_pct || 0) >= 100 ? 'text-rose-600 font-bold' : ((r.i_pct || 0) >= 100 ? 'text-emerald-700 font-bold' : 'text-slate-600');
      const ioSub = (r.loai_mba !== '1 pha' && r.io_pct !== null && r.io_pct !== undefined) ? `<div class="text-[10px] ${(r.io_pct || 0) > 30 ? 'text-rose-600 font-semibold' : 'text-slate-400'} font-normal">Io ${fmtFixed(r.io_pct, 1)}%</div>` : '';
      const sPctTxt = (r.mang_tai_pct !== null && r.mang_tai_pct !== undefined) ? `${fmtFixed(r.mang_tai_pct, 1)}%` : '—';
      const phCell = (v, hideIf1P = false, dayIso = '') => {
        if (hideIf1P && r.loai_mba === '1 pha') return '<td class="px-2 py-2 text-right num text-slate-300 whitespace-nowrap">—</td>';
        if (v === null || v === undefined) return '<td class="px-2 py-2 text-right num text-slate-400 whitespace-nowrap">—</td>';
        const over = r.idm && v >= r.idm;
        const dm = (dayIso && dayIso.length >= 10) ? `${dayIso.slice(8, 10)}/${dayIso.slice(5, 7)}` : '';
        const sub = dm ? `<div class="text-[9px] text-slate-400 font-normal">${dm}</div>` : '';
        return `<td class="px-2 py-2 text-right num whitespace-nowrap ${over ? 'text-[#ED1C24] font-extrabold bg-rose-50/70' : 'text-slate-700'}" title="${dm ? 'Ngày đạt đỉnh pha: ' + dm + '/' + dayIso.slice(0, 4) : ''}">${fmtFixed(v, 1)}${sub}</td>`;
      };
      return `<tr onclick="openDrawer('${r.he_thong}','${r.ma_diem_do}')" class="${rowHl} cursor-pointer transition"><td class="px-2.5 py-2 whitespace-nowrap">${healthPill(r.health_score)}</td><td class="px-2 py-2 whitespace-nowrap">${htPill(r.he_thong)}</td><td class="px-2 py-2 font-mono font-semibold text-[#164397] whitespace-nowrap">${hl(r.ma_diem_do)}${sensorWarn}</td><td class="px-2 py-2 text-slate-500 font-mono whitespace-nowrap">${hl(r.tba_xt || '—')}</td><td class="px-2 py-2 whitespace-nowrap font-medium">${hl(r.xt || '—')}</td><td class="px-2 py-2 font-semibold text-slate-800 whitespace-nowrap">${hl(r.ten_dstb)}${masterWarnBadge(r)}</td>${doxa2NameCell(r)}<td class="px-2 py-2 text-slate-600 whitespace-nowrap">${r.loai_mba || '—'} • ${sdmTxt}</td><td class="px-2 py-2 whitespace-nowrap">${badge(r.qua_tai_cuon_day)}${sevBadge}${mismatchWarn}</td><td class="px-2 py-2 whitespace-nowrap">${freqICell}</td><td class="px-2.5 py-2 text-right num whitespace-nowrap ${iPctCls}">${iPctTxt}<div class="text-[10px] text-slate-400 font-normal">${r.i_max_phase || ''}</div></td><td class="px-2.5 py-2 text-right num whitespace-nowrap ${iAvgCls}">${iAvgTxt}${ioSub}</td><td class="px-2.5 py-2 text-right num whitespace-nowrap">${sPctTxt}</td><td class="px-2.5 py-2 text-right num whitespace-nowrap">${fmtFixed(r.idm, 1)}</td>${phCell(r.ia_max, false, r.day_ia_max)}${phCell(r.ib_max, true, r.day_ib_max)}${phCell(r.ic_max, true, r.day_ic_max)}<td class="px-2.5 py-2 text-right num whitespace-nowrap text-slate-600">${fmtFixed(r.io_max, 1)}</td><td class="px-2.5 py-2 text-[11px] text-slate-500 whitespace-nowrap num">${fmtDt(r.time_i_max)}</td>${buildTabRecHtml(r, 'overload', fullRec)}</tr>`;
    }).join('');
  } else if (currentTab === 'voltage') {
    head.innerHTML = `<tr>${th('SK', 'health_score', false, 'Điểm Sức khỏe tổng hợp (0–100)')}${th('HT / Hệ áp', 'he_thong', false, 'DSPM đo áp dây 380V (Uab/Ubc/Uca); RF SPIDER đo áp pha 220V (Ua/Ub/Uc)')}${th('Mã ĐĐ', 'ma_diem_do', false, 'Mã điểm đo EVN')}${th('Mã phụ', 'tba_xt', false, 'Mã trạm phụ (T.xxx)')}${th('XT', 'xt', false, 'Xuất tuyến trung áp')}${th('Tên ĐSTB', 'ten_dstb', false, 'Tên Trạm Biến Áp')}${th('Tên Doxa2', 'evn_ten', false, 'Hiển thị tên gốc trên Doxa2 khi khác với Tên ĐSTB trong Master (bấm vào tên để mở Master xử lý)')}${th('Đánh giá áp', 'danh_gia_u', false, 'Chuẩn Điều 6 TT 05/2025/TT-BCT (0,38kV = 380V/220V): Quá áp >+15%, Cao áp +10–15%, Thấp áp giờ tải <-10%, Bình thường')}${th('% Lệch áp', 'u_dev_pct', true, 'Độ lệch % của Umax so với danh định (380V DSPM / 220V RF), giúp xếp hạng công bằng hai hệ thống')}${th('Ngày >15%', 'days_severe_overvolt', true, 'Số ngày có điện áp vọt >+15% (>437V DSPM / >253V RF)')}${th('Ngày 10-15%', 'days_overvolt', true, 'Số ngày điện áp cao +10% đến +15% (>418V DSPM / >242V RF)')}${th('Ngày <-10%', 'days_undervolt', true, 'Số ngày sụt áp <-10% trong giờ có mang tải ≥5A (<342V DSPM / <198V RF)')}${th('U₁ max (V)', 'va_max', true, 'Uab max (DSPM) hoặc Ua max (RF)')}${th('U₂ max (V)', 'vb_max', true, 'Ubc max (DSPM) hoặc Ub max (RF)')}${th('U₃ max (V)', 'vc_max', true, 'Uca max (DSPM) hoặc Uc max (RF)')}${th('Umin tải', 'u_min', true, 'Điện áp thấp nhất vận hành (đã tách nhiễu cắt điện/mất pha <260V DSPM / <150V RF)')}${th('ΔU (V)', 'delta_u', true, 'Biên độ dao động điện áp vận hành (= Umax - Umin tải)')}${th('Thời điểm Umax', 'time_u_max', false, 'Ngày & giờ ghi nhận điện áp đỉnh Umax kỳ')}${recTh}</tr>`;
    body.innerHTML = slice.map(r => {
      const rowHl = (r.neutral_shift_flag || (r.days_severe_overvolt || 0) >= 10)
        ? 'bg-rose-50/45 border-l-4 border-l-[#ED1C24] hover:bg-rose-50/80'
        : ((r.days_severe_overvolt || 0) > 0 || (r.days_undervolt || 0) > 0 ? 'bg-amber-50/35 border-l-4 border-l-[#F58220] hover:bg-amber-50/70' : 'hover:bg-sky-50/70');
      const isDspm = r.he_thong === 'DSPM', isMv = r.tai_san === 'Đầu nguồn';
      const hiSev = isDspm ? 437 : 253, hiMild = isDspm ? 418 : 242;
      const uModeTxt = r.u_mode || (isDspm ? 'Áp dây (380V)' : (r.loai_mba === '1 pha' ? 'Áp 1P (220V)' : 'Áp pha (220V)'));
      const devTxt = (r.u_dev_pct !== null && r.u_dev_pct !== undefined) ? `${r.u_dev_pct > 0 ? '+' : ''}${fmtFixed(r.u_dev_pct, 1)}%` : '—';
      const devCls = (r.u_dev_pct || 0) > 15 ? 'text-[#ED1C24] font-extrabold' : ((r.u_dev_pct || 0) > 10 ? 'text-amber-600 font-bold' : 'text-emerald-700 font-semibold');
      const neutWarn = r.neutral_shift_flag ? `<div class="text-[10px] text-[#ED1C24] font-extrabold mt-0.5">${isDspm ? '🔥 Lệch áp dây (K.tra mạch áp' : '🔥 Lệch áp pha (Nghi lỏng dây N'} • Δ${fmtFixed(r.u_spread, 0)}V)</div>` : '';
      const outWarn = r.has_outage_dip ? `<div class="text-[10px] text-slate-500 mt-0.5" title="Có thời điểm mất điện/rớt pha áp ở trạng thái không tải">ℹ Có lúc mất áp</div>` : '';
      const uCell = (v, hide1P = false) => {
        if (hide1P && r.loai_mba === '1 pha') return '<td class="px-2 py-2 text-right num text-slate-300 whitespace-nowrap">—</td>';
        if (!v || v <= 0) return '<td class="px-2 py-2 text-right num text-slate-400 whitespace-nowrap">—</td>';
        let cls = 'text-slate-700';
        if (!isMv) {
          if (v > hiSev) cls = 'text-[#ED1C24] font-extrabold bg-rose-50/70';
          else if (v > hiMild) cls = 'text-amber-700 font-semibold';
        }
        return `<td class="px-2 py-2 text-right num whitespace-nowrap ${cls}">${fmtFixed(v, 1)}</td>`;
      };
      return `<tr onclick="openDrawer('${r.he_thong}','${r.ma_diem_do}')" class="${rowHl} cursor-pointer transition"><td class="px-2.5 py-2 whitespace-nowrap">${healthPill(r.health_score)}</td><td class="px-2 py-2 whitespace-nowrap">${htPill(r.he_thong)}<div class="text-[10px] text-slate-500 mt-0.5">${uModeTxt}</div></td><td class="px-2 py-2 font-mono font-semibold text-[#164397] whitespace-nowrap">${hl(r.ma_diem_do)}</td><td class="px-2 py-2 text-slate-500 font-mono whitespace-nowrap">${hl(r.tba_xt || '—')}</td><td class="px-2 py-2 whitespace-nowrap font-medium">${hl(r.xt || '—')}</td><td class="px-2 py-2 font-semibold text-slate-800 whitespace-nowrap">${hl(r.ten_dstb)}${masterWarnBadge(r)}</td>${doxa2NameCell(r)}<td class="px-2 py-2 whitespace-nowrap">${badge(r.danh_gia_u)}${neutWarn}${outWarn}</td><td class="px-2.5 py-2 text-right num whitespace-nowrap ${devCls}">${devTxt}</td><td class="px-2.5 py-2 text-right num font-bold text-rose-600 whitespace-nowrap">${r.days_severe_overvolt ?? 0}/${r.days_total}</td><td class="px-2.5 py-2 text-right num font-semibold text-amber-600 whitespace-nowrap">${r.days_overvolt ?? 0}/${r.days_total}</td><td class="px-2.5 py-2 text-right num font-bold text-orange-600 whitespace-nowrap">${r.days_undervolt ?? 0}/${r.days_total}</td>${uCell(r.va_max)}${uCell(r.vb_max, true)}${uCell(r.vc_max, true)}<td class="px-2.5 py-2 text-right num font-semibold whitespace-nowrap">${r.u_min > 0 ? fmtFixed(r.u_min, 1) : '—'}</td><td class="px-2.5 py-2 text-right num text-slate-600 whitespace-nowrap">${r.delta_u > 0 ? fmtFixed(r.delta_u, 1) : '—'}</td><td class="px-2.5 py-2 text-[11px] text-slate-500 whitespace-nowrap num">${fmtDt(r.time_u_max)}</td>${buildTabRecHtml(r, 'voltage', fullRec)}</tr>`;
    }).join('');
  } else if (currentTab === 'unbalance') {
    head.innerHTML = `<tr>${th('SK', 'health_score', false, 'Điểm Sức khỏe tổng hợp (0–100)')}${th('HT', 'he_thong', false, 'Hệ thống đo xa (DSPM / RF SPIDER)')}${th('Mã ĐĐ', 'ma_diem_do', false, 'Mã điểm đo EVN')}${th('Mã phụ', 'tba_xt', false, 'Mã trạm phụ (T.xxx)')}${th('XT', 'xt', false, 'Xuất tuyến trung áp')}${th('Tên ĐSTB', 'ten_dstb', false, 'Tên Trạm Biến Áp')}${th('Tên Doxa2', 'evn_ten', false, 'Hiển thị tên gốc trên Doxa2 khi khác với Tên ĐSTB trong Master (bấm vào tên để mở Master xử lý)')}${th('Mức độ', 'danh_gia_mcb', false, 'Xếp loại chuẩn: Nghi mất pha/Hỏng TI, Lệch pha lớn (>30%), Mất cân bằng (15–30%), Dấu hiệu (5–15%), Cân bằng (≤5%), Không tải / MBA 1 pha')}${th('Ưu tiên', 'unb_priority_score', true, 'Xếp hạng 4 tầng: >1.000đ (Lệch pha gây quá tải ≥100% Iđm) → 400–999đ (Sắp quá tải 85–100% Iđm) → <400đ (Io(A) × (1 + %Iđm/100)) → — (1 pha / Không tải)')}${th('Io% đỉnh / TB', 'io_pct', true, 'Dòng trên: Io% đỉnh; Dòng dưới: Io% TB kỳ')}${th('Io (A)', 'io_max', true, 'Dòng trung tính véc-tơ Io đồng thời tại thời điểm lệch pha đỉnh (A)')}${th('IA (A)', 'ia_sim', true, 'Dòng pha A đồng thời tại thời điểm Io đỉnh')}${th('IB (A)', 'ib_sim', true, 'Dòng pha B đồng thời tại thời điểm Io đỉnh')}${th('IC (A)', 'ic_sim', true, 'Dòng pha C đồng thời tại thời điểm Io đỉnh')}${th('Mục tiêu', 'i_avg_unb', true, 'Dòng mục tiêu mỗi pha nếu đảo cân bằng tại thời điểm Io đỉnh (= (IA+IB+IC)/3)')}${th('TG >15%', 'ty_le_io_15', true, '% số chu kỳ đo lệch >15% và Số ngày phát sinh / Tổng ngày')}${th('% Iđm', 'i_pct', true, 'Dòng pha nặng nhất / dòng định mức Iđm (%)')}${th('Thời điểm Io đỉnh', 'time_io_max', false, 'Ngày & giờ ghi nhận bộ dòng 3 pha đồng thời tại Io đỉnh')}${recTh}</tr>`;
    body.innerHTML = slice.map(r => {
      const is1P = r.loai_mba === '1 pha', isIdle = r.danh_gia_mcb === 'Không tải / Rỗng';
      const rowHl = (r.danh_gia_mcb === 'Nghi mất pha / Hỏng TI' || (r.io_pct > 30 && (r.i_pct || 0) >= 80))
        ? 'bg-rose-50/45 border-l-4 border-l-[#ED1C24] hover:bg-rose-50/80'
        : ((r.io_pct > 30 && !isIdle && !is1P) ? 'bg-amber-50/25 border-l-4 border-l-[#F58220] hover:bg-amber-50/60' : 'hover:bg-sky-50/70');
      const mcbLabel = String(r.danh_gia_mcb || '').replace(/^mất/, 'Mất').replace(/^có/, 'Có').replace(/^cân/, 'Cân');
      const patSub = r.unb_pattern ? `<div class="text-[10px] mt-0.5 ${r.unb_pattern === 'Lệch kinh niên 24/7' ? 'text-purple-700 font-semibold' : 'text-slate-500'}">${r.unb_pattern}</div>` : '';
      const phCell = (v, hide1P = false) => {
        if (hide1P && is1P) return '<td class="px-1.5 py-2 text-right num text-slate-300 whitespace-nowrap">—</td>';
        if (v === null || v === undefined) return '<td class="px-1.5 py-2 text-right num text-slate-400 whitespace-nowrap">—</td>';
        const over = r.idm && v >= r.idm;
        return `<td class="px-1.5 py-2 text-right num whitespace-nowrap ${over ? 'text-[#ED1C24] font-extrabold bg-rose-50/70' : 'text-slate-700'}">${fmtFixed(v, 1)}</td>`;
      };
      const ioCell = is1P ? '<span class="text-slate-400">—</span>' : `<div class="font-bold">${fmtFixed(r.io_pct, 1)}%</div><div class="text-[10px] text-slate-400">TB: ${fmtFixed(r.io_pct_avg, 1)}%</div>`;
      const redSub = (r.load_reduction_pct && r.load_reduction_pct > 0) ? `<div class="text-[10px] text-emerald-700">Giảm -${fmtFixed(r.load_reduction_pct, 1)}%</div>` : '';
      const targetVal = r.i_avg_unb ?? r.i_avg_3;
      const targetCell = (is1P || isIdle) ? '—' : `<div class="text-emerald-700 font-semibold">≈${fmtFixed(targetVal, 1)}A</div>${redSub}`;
      const freqCell = is1P ? '<span class="text-slate-400">—</span>' : `<div class="font-semibold">${fmtFixed(r.ty_le_io_15, 1)}%</div><div class="text-[10px] text-slate-500">${r.days_unbalance}/${r.days_total}n</div>`;
      const iPctTxt = (r.i_pct !== null && r.i_pct !== undefined) ? `${fmtFixed(r.i_pct, 1)}%` : '—';
      const ovSub = (!is1P && (r.i_pct || 0) >= 100) ? '<div class="text-[10px] text-rose-700 font-bold">🔥 Quá tải 1P</div>' : ((!is1P && (r.i_pct || 0) >= 85) ? '<div class="text-[10px] text-amber-600 font-semibold">⚠ Tiệm cận</div>' : '');
      const ioTitle = r.time_io_max ? `title="Thời điểm Io đỉnh: ${fmtDt(r.time_io_max)}"` : '';
      return `<tr onclick="openDrawer('${r.he_thong}','${r.ma_diem_do}')" class="${rowHl} cursor-pointer transition"><td class="px-2 py-2 whitespace-nowrap">${healthPill(r.health_score)}</td><td class="px-1.5 py-2 whitespace-nowrap">${htPill(r.he_thong)}</td><td class="px-1.5 py-2 font-mono font-semibold text-[#164397] whitespace-nowrap">${hl(r.ma_diem_do)}</td><td class="px-1.5 py-2 text-slate-500 font-mono whitespace-nowrap">${hl(r.tba_xt || '—')}</td><td class="px-1.5 py-2 whitespace-nowrap font-medium">${hl(r.xt || '—')}</td><td class="px-1.5 py-2 font-semibold text-slate-800 whitespace-nowrap">${hl(r.ten_dstb)}${masterWarnBadge(r)}</td>${doxa2NameCell(r)}<td class="px-1.5 py-2 whitespace-nowrap">${badge(mcbLabel)}${patSub}</td><td class="px-1.5 py-2 text-right num font-bold text-[#164397] whitespace-nowrap">${r.unb_priority_score > 0 ? fmtFixed(r.unb_priority_score, 1) : '—'}</td><td class="px-1.5 py-2 text-right num whitespace-nowrap">${ioCell}</td><td class="px-1.5 py-2 text-right num font-semibold text-slate-700 whitespace-nowrap" ${ioTitle}>${is1P ? '—' : fmtFixed(r.io_max, 1)}</td>${phCell(r.ia_sim ?? r.ia_max)}${phCell(r.ib_sim ?? r.ib_max, true)}${phCell(r.ic_sim ?? r.ic_max, true)}<td class="px-1.5 py-2 text-right num whitespace-nowrap">${targetCell}</td><td class="px-1.5 py-2 text-right num whitespace-nowrap">${freqCell}</td><td class="px-2 py-2 text-right num font-semibold whitespace-nowrap ${(r.i_pct || 0) >= 100 ? 'text-[#ED1C24] font-bold' : ''}">${iPctTxt}${ovSub}</td><td class="px-2.5 py-2 text-[11px] text-slate-500 whitespace-nowrap num">${r.time_io_max ? fmtDt(r.time_io_max) : '—'}</td>${buildTabRecHtml(r, 'unbalance', fullRec)}</tr>`;
    }).join('');
  } else {
    head.innerHTML = `<tr>${th('Sức khỏe', 'health_score', false, 'Điểm Sức khỏe tổng hợp (0–100)')}${th('Hệ thống', 'he_thong', false, 'Hệ thống đo xa (DSPM / RF SPIDER)')}${th('Mã điểm đo', 'ma_diem_do', false, 'Mã điểm đo Doxa2 (kèm số xung nhiễu thanh ghi đã tự cô lập nếu có)')}${th('Mã trạm phụ', 'tba_xt', false, 'Mã trạm phụ (T.xxx)')}${th('Xuất tuyến', 'xt', false, 'Xuất tuyến trung áp')}${th('Tên Trạm biến áp', 'ten_dstb', false, 'Tên Trạm Biến Áp')}${th('Tên trên Doxa2', 'evn_ten', false, 'Hiển thị tên gốc trên Doxa2 khi khác với Tên trong Master')}${th('Ưu tiên', 'cspk_priority_score', true, 'Điểm ưu tiên xử lý công suất phản kháng (0–100) theo mức vi phạm, chuỗi ngày, sự cố phần cứng tụ & quá áp')}${th('Chẩn đoán Tủ tụ & Bù', 'cspk_diag', false, 'Phân tích chuyên sâu: Đứt chì 1 pha, Nghi dính khởi động từ, Đóng cắt liên tục, Mất kênh đo Q, Tụ nghi sự cố, Dư bù + Quá áp')}${th('Vị trí bù', 'vi_tri_bu', false, 'Đối chiếu danh mục tủ tụ bù hạ thế hiện có & trạng thái xử lý')}${th('Chế độ bù (Đêm / Nắng / Tối) & Vi phạm', 'tba_nq', false, 'Công suất phản kháng trung bình (kVar) từ chuỗi 30 phút Bronze, so sánh ngày thường với cuối tuần & số ngày vi phạm')}${th('Đề xuất bù / MBA', 'cspk_kvar_delta', true, 'Dung lượng tụ cần cắt (-kVar) hoặc bù thêm (+kVar để đạt cosφ 0,92) kèm công suất kVA máy biến áp giải phóng')}${th('% Thiếu Q', 'thieu_q_pct', true, 'Tỷ lệ Q Giao / P Giao × 100%; vượt >19% là Thiếu bù')}${th('% Dư Q', 'du_q_pct', true, 'Tỷ lệ Q Nhận / P Giao × 100%; vượt >2% là Dư bù phát ngược')}${th('Q tại đỉnh (kVar)', 'q_at_smax', true, 'Công suất phản kháng tại đỉnh Smax (giá trị âm = dư bù phát ngược)')}${th('cosφ (Đỉnh/Kỳ)', 'cosphi', true, 'Hệ số công suất tại đỉnh Smax và trung bình toàn kỳ')}${th('P / Q Giao (kWh/kVarh)', 'p_giao_tong', true, 'Tổng sản lượng P Giao & Q Giao tích lũy trong kỳ')}${th('Q Nhận (kVarh / kVar)', 'q_nhan_tong', true, 'Tổng Q Nhận phát ngược lên lưới trong kỳ và công suất phát ngược trung bình (kVar)')}${recTh}</tr>`;
    body.innerHTML = slice.map(r => {
      const sp = r.spikes_filtered ? `<span class="ml-1 text-[10px] bg-amber-100 text-amber-800 px-1.5 py-0.5 rounded font-semibold">Lọc ${r.spikes_filtered} nhiễu</span>` : '';
      const priScore = r.cspk_priority_score ?? 0;
      const priCls = priScore >= 70 ? 'bg-rose-100 text-rose-800 border-rose-300' : (priScore >= 40 ? 'bg-amber-100 text-amber-800 border-amber-300' : 'bg-slate-100 text-slate-600 border-slate-200');
      const priCell = `<span class="px-1.5 py-0.5 rounded border text-[11px] font-bold num ${priCls}">${priScore}</span>`;
      const deltaCell = (r.cspk_kvar_delta || 0) < 0
        ? `<span class="text-purple-700 font-bold">${r.cspk_kvar_delta} kVar</span>`
        : ((r.cspk_kvar_delta || 0) > 0
          ? `<span class="text-[#164397] font-bold">+${r.cspk_kvar_delta} kVar</span>${r.cspk_freed_kva > 0 ? `<div class="text-[10px] text-emerald-700 font-semibold">+${r.cspk_freed_kva} kVA</div>` : ''}`
          : '<span class="text-slate-300">—</span>');
      const diagBadge = (d) => {
        if (d === 'Tụ nghi sự cố') return '<span class="px-2 py-0.5 rounded bg-rose-100 text-rose-800 border border-rose-200 font-bold text-[11px]">Tụ nghi sự cố</span>';
        if (d === 'Tụ chưa khai báo Master') return '<span class="px-2 py-0.5 rounded bg-purple-100 text-purple-800 border border-purple-200 font-bold text-[11px]">Tụ chưa khai báo danh mục</span>';
        if (d === 'Dư Q + Quá áp') return '<span class="px-2 py-0.5 rounded bg-rose-50 text-rose-700 border border-rose-200 font-bold text-[11px]">Dư bù + Quá áp</span>';
        if (d === 'Thiếu Q + Tải cao/Áp thấp') return '<span class="px-2 py-0.5 rounded bg-amber-100 text-amber-800 border border-amber-200 font-bold text-[11px]">Thiếu bù + Tải cao</span>';
        return badge(r.tinh_trang_cspk);
      };
      const hwTags = [];
      if (r.cap_phase_fault) hwTags.push(`<span class="inline-block px-1.5 py-0.5 rounded bg-rose-100 text-rose-800 border border-rose-300 text-[10px] font-bold">⚡ ${r.cap_phase_fault}</span>`);
      if (r.stuck_contactor) hwTags.push(`<span class="inline-block px-1.5 py-0.5 rounded bg-rose-100 text-rose-800 border border-rose-300 text-[10px] font-bold">🔌 Nghi dính khởi động từ</span>`);
      if (r.cap_hunting) hwTags.push(`<span class="inline-block px-1.5 py-0.5 rounded bg-amber-100 text-amber-900 border border-amber-300 text-[10px] font-bold">🔄 Đóng cắt liên tục</span>`);
      if ((r.cap_overvolt_hours || 0) > 0) hwTags.push(`<span class="inline-block px-1.5 py-0.5 rounded bg-purple-100 text-purple-800 border border-purple-300 text-[10px] font-semibold">▲ Tụ quá áp ${r.cap_overvolt_hours} giờ</span>`);
      if (r.meter_q_dead) hwTags.push(`<span class="inline-block px-1.5 py-0.5 rounded bg-slate-200 text-slate-800 border border-slate-300 text-[10px] font-bold">🔇 Mất kênh đo Q</span>`);
      if (r.idle_q_noise) hwTags.push(`<span class="inline-block px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 border border-slate-200 text-[10px]">Nhiễu Q không tải</span>`);
      if ((r.kh_penalty_pct || 0) > 0) hwTags.push(`<span class="inline-block px-1.5 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200 text-[10px] font-semibold">Phạt khách hàng +${r.kh_penalty_pct}%</span>`);
      const wfTxt = r.workflow_status && r.workflow_status !== 'Chưa xử lý'
        ? `<div class="mt-0.5"><span class="inline-block px-1.5 py-0.5 rounded text-[10px] font-semibold ${r.workflow_status === 'Đã xử lý' ? 'bg-emerald-100 text-emerald-800' : 'bg-sky-100 text-sky-800'}">${r.workflow_status}</span></div>`
        : '';
      const fmtQReg = (v) => (v === null || v === undefined) ? '—' : `<span class="${v < -2 ? 'text-purple-700 font-bold' : (v > 10 ? 'text-amber-700' : 'text-slate-600')}">${v}</span>`;
      const regLine = (r.tba_nq !== null && r.tba_nq !== undefined)
        ? `<div class="num text-[11px]">Đêm: ${fmtQReg(r.tba_nq)} | Nắng: ${fmtQReg(r.tba_sq)} | Tối: ${fmtQReg(r.tba_pq)} <span class="text-slate-400">(phát ngược ${r.tba_rev_h ?? 0}/24 giờ)</span></div>`
        : '';
      const streakTxt = (r.cspk_bad_days || 0) > 0 ? ` • <span class="${(r.cspk_streak || 0) >= 3 ? 'text-rose-700 font-bold' : 'text-amber-700 font-semibold'}">Vi phạm ${r.cspk_bad_days} ngày (chuỗi ${r.cspk_streak || 0} ngày)</span>` : '';
      const weLine = `<div class="num text-[10px] text-slate-500">Ngày thường: ${r.tba_wd_qn ?? 0} | Cuối tuần: ${r.tba_we_qn ?? 0} kVar${r.tba_weekend_spike ? ' <span class="text-rose-600 font-bold">⚠ Tăng cuối tuần</span>' : ''}${streakTxt}</div>`;
      const driftTag = r.tba_drift ? `<div class="text-[10px] text-rose-700 font-bold mt-0.5">🔥 ${r.tba_drift}</div>` : '';
      const pfTag = r.tba_pf_asym ? `<div class="text-[10px] text-amber-800 font-bold mt-0.5">⚠ Lệch hệ số công suất 3 pha</div>` : '';
      const hwLine = hwTags.length ? `<div class="flex flex-wrap gap-1 mt-0.5">${hwTags.join('')}</div>` : '';
      const rowHl = (r.cspk_diag === 'Tụ nghi sự cố' || r.cspk_diag === 'Dư Q + Quá áp' || r.cap_phase_fault || r.stuck_contactor) ? 'bg-rose-50/35 hover:bg-rose-50/70' : 'hover:bg-sky-50/70';
      return `<tr onclick="openDrawer('${r.he_thong}','${r.ma_diem_do}')" class="${rowHl} cursor-pointer"><td class="px-2.5 py-2 whitespace-nowrap">${healthPill(r.health_score)}</td><td class="px-2 py-2 whitespace-nowrap">${htPill(r.he_thong)}</td><td class="px-2 py-2 font-mono font-semibold text-[#164397] whitespace-nowrap">${hl(r.ma_diem_do)}${sp}</td><td class="px-2 py-2 text-slate-500 font-mono whitespace-nowrap">${hl(r.tba_xt || '—')}</td><td class="px-2 py-2 whitespace-nowrap font-medium">${hl(r.xt || '—')}</td><td class="px-2 py-2 font-semibold text-slate-800 whitespace-nowrap">${hl(r.ten_dstb)}${masterWarnBadge(r)}</td>${doxa2NameCell(r)}<td class="px-2 py-2 text-right whitespace-nowrap">${priCell}</td><td class="px-2 py-2 whitespace-nowrap">${diagBadge(r.cspk_diag)}${hwLine}${driftTag}${pfTag}</td><td class="px-2 py-2 whitespace-nowrap">${badge(r.vi_tri_bu)}${wfTxt}</td><td class="px-2 py-2 whitespace-nowrap">${regLine}${weLine}</td><td class="px-2.5 py-2 text-right num whitespace-nowrap">${deltaCell}</td><td class="px-2.5 py-2 text-right num whitespace-nowrap ${(r.thieu_q_pct || 0) > 19 ? 'text-amber-700 font-bold' : ''}">${fmt(r.thieu_q_pct)}%</td><td class="px-2.5 py-2 text-right num whitespace-nowrap ${(r.du_q_pct || 0) > 2 ? 'text-purple-700 font-bold' : 'text-slate-600'}">${fmt(r.du_q_pct)}%</td><td class="px-2.5 py-2 text-right num whitespace-nowrap ${(r.q_at_smax ?? 0) < 0 ? 'text-purple-700 font-semibold' : 'text-slate-700'}">${r.q_at_smax !== undefined && r.q_at_smax !== null ? fmt(r.q_at_smax) : '—'}</td><td class="px-2.5 py-2 text-right num whitespace-nowrap">${fmtCos(r.cosphi, r.cosphi_ky)}</td><td class="px-2.5 py-2 text-right num text-slate-600 whitespace-nowrap"><div>${fmt(r.p_giao_tong, 0)}</div><div class="text-[10px] text-slate-400">Q: ${fmt(r.q_giao_tong, 0)}</div></td><td class="px-2.5 py-2 text-right num whitespace-nowrap"><div class="${(r.q_nhan_tong || 0) >= 1000 ? 'text-purple-700 font-bold' : 'text-slate-600'}">${fmt(r.q_nhan_tong, 0)}</div><div class="text-[10px] text-slate-400">~${r.qn_kvar_avg ?? 0} kVar</div></td>${buildTabRecHtml(r, 'cspk-tba', fullRec)}</tr>`;
    }).join('');
  }
  if (!slice.length) body.innerHTML = '<tr><td colspan="20" class="p-8 text-center text-slate-400">Không có dữ liệu phù hợp bộ lọc</td></tr>';
}

function masterWarnBadge(r) {
  const warns = (r?.master_warns || []).filter(w => w !== 'Khác tên Doxa2');
  if (!warns.length) return '';
  const esc = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const evnTip = r.evn_ten ? `Doxa2: ${r.evn_ten}` : 'Chưa khớp trên Doxa2';
  const tip = `${warns.join(' • ')} (${evnTip}). Bấm để mở Master DU LIEU TBA xử lý.`;
  const cls = warns.includes('Ngừng Doxa2')
    ? 'bg-rose-100 text-rose-700 border-rose-200'
    : 'bg-amber-100 text-amber-800 border-amber-200';
  return `<div class="mt-0.5"><span onclick="event.stopPropagation(); jumpToMasterCode('${esc(r.ma_diem_do)}')" class="inline-block text-[10px] px-1.5 py-0.2 rounded border ${cls} font-semibold hover:underline cursor-pointer" title="${esc(tip)}">⚠ ${esc(warns.join(', '))}</span></div>`;
}

function jumpToMasterCode(code) {
  if (typeof switchTab === 'function') switchTab('master');
  const inp = document.getElementById('mSearch');
  if (inp) {
    inp.value = code || '';
    if (typeof mPage !== 'undefined') mPage = 1;
    if (typeof renderMasterTable === 'function') renderMasterTable();
  }
}

function doxa2NameCell(r, pad = 'px-2 py-2') {
  const esc = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const warns = r?.master_warns || [];
  if (warns.includes('Khác tên Doxa2') && r.evn_ten) {
    return `<td onclick="event.stopPropagation(); jumpToMasterCode('${esc(r.ma_diem_do)}')" class="${pad} text-amber-800 font-medium whitespace-nowrap cursor-pointer hover:underline" title="Tên trên Doxa2 khác với Master — bấm để đối soát/cập nhật">${esc(r.evn_ten)}</td>`;
  }
  if (warns.includes('Ngừng Doxa2')) {
    return `<td class="${pad} text-rose-500 text-[11px] whitespace-nowrap">—</td>`;
  }
  const tip = r.evn_ten ? `Khớp Doxa2: ${r.evn_ten}` : 'Chưa có tên Doxa2';
  return `<td class="${pad} text-slate-300 whitespace-nowrap" title="${esc(tip)}">—</td>`;
}

function renderTbaCspkCharts(rows) {
  const top = [...rows].filter(r => Math.abs(r.cspk_kvar_delta || 0) > 0)
    .sort((a, b) => Math.abs(b.cspk_kvar_delta || 0) - Math.abs(a.cspk_kvar_delta || 0)).slice(0, 12);
  if (charts.tbaCspkBar) charts.tbaCspkBar.destroy();
  const c1 = document.getElementById('tbaCspkBarChart');
  if (c1) {
    charts.tbaCspkBar = new Chart(c1, {
      type: 'bar',
      data: {
        labels: top.map(r => (r.tba_xt ? `${r.tba_xt} ` : '') + (r.ten_dstb || r.ma_diem_do).slice(0, 18)),
        datasets: [{
          label: 'ΔQ Đề xuất (kVar: Âm = Cắt tụ, Dương = Bù thêm)',
          data: top.map(r => r.cspk_kvar_delta || 0),
          backgroundColor: top.map(r => (r.cspk_kvar_delta || 0) < 0 ? '#9333ea' : '#164397'),
        }],
      },
      options: { animation: false, plugins: { legend: { display: false } } },
    });
  }
  const counts = {};
  rows.forEach(r => { const k = r.cspk_diag || r.tinh_trang_cspk || 'Bình thường'; counts[k] = (counts[k] || 0) + 1; });
  const labels = Object.keys(counts);
  const colors = labels.map(l => l.includes('sự cố') || l.includes('Quá áp') ? '#ED1C24' : l.includes('chưa KB') || l.includes('Dư Q') ? '#9333ea' : l.includes('Thiếu') ? '#F58220' : '#16a34a');
  if (charts.tbaCspkDonut) charts.tbaCspkDonut.destroy();
  const c2 = document.getElementById('tbaCspkDonutChart');
  if (c2) {
    charts.tbaCspkDonut = new Chart(c2, {
      type: 'doughnut',
      data: { labels, datasets: [{ data: labels.map(l => counts[l]), backgroundColor: colors }] },
      options: { animation: false, plugins: { legend: { position: 'bottom', labels: { boxWidth: 10, font: { size: 10 } } } } },
    });
  }
}

function renderTbaOverviewCharts(rows) {
  const c = { 'Non tải': 0, 'Bình thường': 0, 'Đầy tải': 0, 'Quá tải': 0, 'Lỗi / Khác': 0 };
  rows.forEach(r => { if (c[r.danh_gia_smax] !== undefined) c[r.danh_gia_smax]++; else c['Lỗi / Khác']++; });
  const top = [...rows].sort((a, b) => (b.mang_tai_pct || 0) - (a.mang_tai_pct || 0)).slice(0, 15);
  if (charts.tbaBar) charts.tbaBar.destroy();
  const barDatasets = tbaBarMode === 'pct'
    ? [
      {
        label: '% Mang tải (Smax/Sđm)',
        data: top.map(r => r.mang_tai_pct || 0),
        backgroundColor: top.map(r => (r.mang_tai_pct || 0) >= 100 ? '#ED1C24' : ((r.mang_tai_pct || 0) >= 80 ? '#F58220' : '#164397')),
        borderRadius: 5,
      },
      {
        type: 'line',
        label: 'Ngưỡng Đầy tải (80%)',
        data: top.map(() => 80),
        borderColor: '#F58220',
        borderDash: [5, 5],
        borderWidth: 1.5,
        pointRadius: 0,
        fill: false,
      },
      {
        type: 'line',
        label: 'Ngưỡng Quá tải (100%)',
        data: top.map(() => 100),
        borderColor: '#ED1C24',
        borderDash: [4, 4],
        borderWidth: 1.5,
        pointRadius: 0,
        fill: false,
      },
    ]
    : [
      { label: 'Sđm (kVA)', data: top.map(r => r.sdm || 0), backgroundColor: '#93C5FD', borderRadius: 5 },
      { label: 'Smax Đỉnh (kVA)', data: top.map(r => r.s_max || 0), backgroundColor: '#164397', borderRadius: 5 },
    ];
  charts.tbaBar = new Chart(document.getElementById('tbaBarChart'), {
    type: 'bar',
    data: { labels: top.map(r => r.tba_xt || r.ma_diem_do), datasets: barDatasets },
    options: {
      plugins: {
        legend: { position: 'top' },
        tooltip: {
          callbacks: {
            afterLabel: (ctx) => {
              if (ctx.dataset.type === 'line') return '';
              const r = top[ctx.dataIndex];
              return r ? `Smax/Sđm: ${fmt(r.s_max)}/${fmt(r.sdm, 0)} kVA • Lặp ≥80%: ${r.days_full_load}/${r.days_total}n` : '';
            },
          },
        },
      },
      scales: { y: { beginAtZero: true, grid: { color: '#f1f5f9' } } },
    },
  });
  if (charts.tbaDonut) charts.tbaDonut.destroy();
  charts.tbaDonut = new Chart(document.getElementById('tbaDonutChart'), {
    type: 'doughnut',
    data: { labels: Object.keys(c), datasets: [{ data: Object.values(c), backgroundColor: ['#94a3b8', '#10B981', '#F58220', '#ED1C24', '#8B5CF6'] }] },
    options: { cutout: '62%', plugins: { legend: { position: 'bottom' } } },
  });
}

function renderTbaOverloadCharts(rows) {
  const top = [...rows].filter(r => r.i_pct !== null && r.i_pct !== undefined).sort((a, b) => (b.i_pct || 0) - (a.i_pct || 0)).slice(0, 15);
  if (charts.tbaOverloadBar) charts.tbaOverloadBar.destroy();
  charts.tbaOverloadBar = new Chart(document.getElementById('tbaOverloadBarChart'), {
    type: 'bar',
    data: {
      labels: top.map(r => r.tba_xt || r.ma_diem_do),
      datasets: [
        {
          label: '% Imax / Iđm',
          data: top.map(r => r.i_pct || 0),
          backgroundColor: top.map(r => (r.i_pct || 0) >= 120 ? '#ED1C24' : ((r.i_pct || 0) >= 100 ? '#F58220' : '#164397')),
          borderRadius: 5,
        },
        {
          label: '% Itb sau cân pha',
          data: top.map(r => r.i_avg_pct || 0),
          backgroundColor: '#93C5FD',
          borderRadius: 5,
        },
        {
          type: 'line',
          label: 'Ngưỡng 100% Iđm',
          data: top.map(() => 100),
          borderColor: '#F58220',
          borderDash: [5, 5],
          borderWidth: 1.5,
          pointRadius: 0,
          fill: false,
        },
        {
          type: 'line',
          label: 'Ngưỡng 120% (Nguy cấp)',
          data: top.map(() => 120),
          borderColor: '#ED1C24',
          borderDash: [4, 4],
          borderWidth: 1.5,
          pointRadius: 0,
          fill: false,
        },
      ],
    },
    options: { plugins: { legend: { position: 'top' } }, scales: { y: { beginAtZero: true, grid: { color: '#f1f5f9' } } } },
  });

  const c = { 'Quá tải 1 pha (Lệch pha)': 0, 'Quá tải cuộn dây': 0, 'Tiệm cận (85–100%)': 0, 'Bình thường': 0, 'Không tải / Khác': 0 };
  rows.forEach(r => {
    if (r.qua_tai_cuon_day === 'Quá tải 1 pha (Lệch pha)') c['Quá tải 1 pha (Lệch pha)']++;
    else if (r.qua_tai_cuon_day === 'Quá tải cuộn dây') c['Quá tải cuộn dây']++;
    else if (r.i_pct !== null && r.i_pct >= 85 && r.i_pct < 100) c['Tiệm cận (85–100%)']++;
    else if (r.qua_tai_cuon_day === 'Bình thường') c['Bình thường']++;
    else c['Không tải / Khác']++;
  });
  if (charts.tbaOverloadDonut) charts.tbaOverloadDonut.destroy();
  charts.tbaOverloadDonut = new Chart(document.getElementById('tbaOverloadDonutChart'), {
    type: 'doughnut',
    data: { labels: Object.keys(c), datasets: [{ data: Object.values(c), backgroundColor: ['#F58220', '#ED1C24', '#FBBF24', '#10B981', '#94a3b8'] }] },
    options: { cutout: '62%', plugins: { legend: { position: 'bottom' } } },
  });
}

function renderTbaVoltageCharts(rows) {
  const top = [...rows].filter(r => r.u_dev_pct !== null && r.u_dev_pct !== undefined).sort((a, b) => (b.u_dev_pct || 0) - (a.u_dev_pct || 0)).slice(0, 15);
  if (charts.tbaVoltageBar) charts.tbaVoltageBar.destroy();
  charts.tbaVoltageBar = new Chart(document.getElementById('tbaVoltageBarChart'), {
    type: 'bar',
    data: {
      labels: top.map(r => r.tba_xt || r.ma_diem_do),
      datasets: [
        {
          label: '% Lệch áp so với 380V/220V',
          data: top.map(r => r.u_dev_pct || 0),
          backgroundColor: top.map(r => (r.u_dev_pct || 0) > 15 ? '#ED1C24' : ((r.u_dev_pct || 0) > 10 ? '#F58220' : '#164397')),
          borderRadius: 5,
        },
        {
          type: 'line',
          label: 'Ngưỡng +10% (TT05)',
          data: top.map(() => 10),
          borderColor: '#F58220',
          borderDash: [5, 5],
          borderWidth: 1.5,
          pointRadius: 0,
          fill: false,
        },
        {
          type: 'line',
          label: 'Ngưỡng +15% (Cực đoan)',
          data: top.map(() => 15),
          borderColor: '#ED1C24',
          borderDash: [4, 4],
          borderWidth: 1.5,
          pointRadius: 0,
          fill: false,
        },
      ],
    },
    options: {
      plugins: {
        legend: { position: 'top' },
        tooltip: {
          callbacks: {
            afterLabel: (ctx) => {
              if (ctx.dataset.type === 'line') return '';
              const r = top[ctx.dataIndex];
              return r ? `${r.u_mode || ''}: Umax = ${fmtFixed(r.u_max_all, 1)}V (${r.days_severe_overvolt}/${r.days_total}n >15%)` : '';
            },
          },
        },
      },
      scales: { y: { beginAtZero: true, grid: { color: '#f1f5f9' } } },
    },
  });

  const c = { 'Quá áp (>+15%)': 0, 'Cao áp (+10–15%)': 0, 'Thấp áp (<-10%)': 0, 'Bình thường': 0, 'Trung/Cao áp': 0 };
  rows.forEach(r => {
    const s = String(r.danh_gia_u || '');
    if (s.includes('cực đoan')) c['Quá áp (>+15%)']++;
    else if (s.includes('Cao áp (+10')) c['Cao áp (+10–15%)']++;
    else if (s.includes('Thấp áp')) c['Thấp áp (<-10%)']++;
    else if (s.includes('Trung/Cao')) c['Trung/Cao áp']++;
    else c['Bình thường']++;
  });
  if (charts.tbaVoltageDonut) charts.tbaVoltageDonut.destroy();
  charts.tbaVoltageDonut = new Chart(document.getElementById('tbaVoltageDonutChart'), {
    type: 'doughnut',
    data: { labels: Object.keys(c), datasets: [{ data: Object.values(c), backgroundColor: ['#ED1C24', '#F58220', '#F97316', '#10B981', '#0EA5E9'] }] },
    options: { cutout: '62%', plugins: { legend: { position: 'bottom' } } },
  });
}

function renderTbaUnbalanceCharts(rows) {
  const top = [...rows].filter(r => (r.unb_priority_score || 0) > 0).sort((a, b) => (b.unb_priority_score || 0) - (a.unb_priority_score || 0)).slice(0, 15);
  if (charts.tbaUnbalanceBar) charts.tbaUnbalanceBar.destroy();
  charts.tbaUnbalanceBar = new Chart(document.getElementById('tbaUnbalanceBarChart'), {
    type: 'bar',
    data: {
      labels: top.map(r => r.tba_xt || r.ma_diem_do),
      datasets: [
        { label: 'Io đỉnh (A)', data: top.map(r => r.io_max || 0), backgroundColor: '#F58220', borderRadius: 5 },
        { label: '% Imax / Iđm', data: top.map(r => r.i_pct || 0), backgroundColor: '#164397', borderRadius: 5 },
      ],
    },
    options: { animation: false, plugins: { legend: { position: 'top' } }, scales: { y: { beginAtZero: true, grid: { color: '#f1f5f9' } } } },
  });

  const c = { 'Nghi mất pha/TI': 0, 'Lệch lớn (>30%)': 0, 'Mất CB (15–30%)': 0, 'Dấu hiệu/CB (≤15%)': 0, 'Không tải / 1 pha': 0 };
  rows.forEach(r => {
    if (r.danh_gia_mcb === 'Nghi mất pha / Hỏng TI') c['Nghi mất pha/TI']++;
    else if (r.danh_gia_mcb === 'mất cân bằng pha lớn') c['Lệch lớn (>30%)']++;
    else if (r.danh_gia_mcb === 'mất cân bằng pha') c['Mất CB (15–30%)']++;
    else if (['có dấu hiệu mất cân bằng pha', 'cân bằng pha'].includes(r.danh_gia_mcb)) c['Dấu hiệu/CB (≤15%)']++;
    else c['Không tải / 1 pha']++;
  });
  if (charts.tbaUnbalanceDonut) charts.tbaUnbalanceDonut.destroy();
  charts.tbaUnbalanceDonut = new Chart(document.getElementById('tbaUnbalanceDonutChart'), {
    type: 'doughnut',
    data: { labels: Object.keys(c), datasets: [{ data: Object.values(c), backgroundColor: ['#8B5CF6', '#ED1C24', '#F58220', '#10B981', '#94a3b8'] }] },
    options: { animation: false, cutout: '62%', plugins: { legend: { position: 'bottom' } } },
  });
}

function setXtFilter(val) {
  xtStatusFilter = (xtStatusFilter === val && val !== '') ? '' : val;
  document.querySelectorAll('.xt-kpi-card').forEach(c => {
    const on = c.dataset.xtf === xtStatusFilter && xtStatusFilter !== '';
    c.classList.toggle('ring-2', on); c.classList.toggle('ring-[#0f2f52]', on);
  });
  renderCspkXt();
}

function filterMasterQuick(mode) {
  const stEl = document.getElementById('mFilterStatus');
  const afEl = document.getElementById('mAuditFilter');
  if (stEl) stEl.value = mode === 'auto_new' ? 'auto_new' : mode === 'inactive' ? 'inactive_on_evn' : '';
  if (afEl) afEl.value = mode === 'missing' ? 'missing' : mode === 'empty_code' ? 'empty_code' : mode === 'inactive' ? 'not_in_evn' : '';
  if (mode === 'all') {
    if (document.getElementById('mFilterTs')) document.getElementById('mFilterTs').value = '';
    if (document.getElementById('mFilterXt')) document.getElementById('mFilterXt').value = '';
    if (document.getElementById('mSearch')) document.getElementById('mSearch').value = '';
  }
  mPage = 1;
  if (typeof allMasterCache !== 'undefined' && allMasterCache) renderMasterTable();
  else loadMasterTba();
}

let cspkQueueTab = 'overcomp';

function switchCspkQueue(tab) {
  cspkQueueTab = tab || 'overcomp';
  document.querySelectorAll('.cq-tab').forEach(b => {
    const on = b.dataset.cq === cspkQueueTab;
    b.className = `cq-tab px-3 py-1 rounded-lg cursor-pointer ${on ? 'font-bold bg-[#164397] text-white' : 'font-semibold bg-white border border-slate-300 text-slate-600'}`;
  });
  renderCspkDispatchQueue();
}

function exportCspkDispatchExcel() {
  const s = document.getElementById('startDate')?.value || '';
  const e = document.getElementById('endDate')?.value || '';
  window.location.href = `/api/warehouse/export-cspk-dispatch?start_date=${encodeURIComponent(s)}&end_date=${encodeURIComponent(e)}`;
}

function renderCspkXt() {
  const kpi = feederData.kpi || {};
  document.getElementById('kpi-qn-cut').innerHTML = `${fmt(kpi.total_q_nhan || 0, 0)} <span class="text-xs font-semibold">kVarh</span> <div class="text-[11px] font-normal text-slate-500 mt-0.5">Cắt -${kpi.total_kvar_cut || 0} kVar • Tổn thất Q ~${fmt(kpi.total_q_loss_kwh || 0, 0)} kWh</div>`;
  document.getElementById('kpi-du-xt').innerHTML = `${kpi.du_q_count ?? 0} <span class="text-xs font-semibold">tuyến</span>`;
  document.getElementById('kpi-thieu-xt').innerHTML = `${kpi.thieu_q_count ?? 0} <span class="text-xs font-semibold">tuyến</span> <span class="text-[11px] font-normal text-slate-500">(+${kpi.total_kvar_add || 0} kVar)</span>`;
  document.getElementById('kpi-add-dead').innerHTML = `${kpi.dead_cap_count ?? 0} tụ <span class="text-xs font-normal text-slate-400">•</span> ${kpi.undercomp_heavy_count ?? 0} TBA <span class="text-xs font-normal text-slate-400">•</span> <span class="text-rose-600">${kpi.anomaly_count ?? 0} nóng</span>`;
  document.getElementById('cqCntOver').textContent = (feederData.overcomp_sources || []).length;
  document.getElementById('cqCntDead').textContent = (feederData.dead_caps || []).length;
  document.getElementById('cqCntUnder').textContent = (feederData.undercomp_heavy || []).length;
  if (document.getElementById('cqCntUnrep')) document.getElementById('cqCntUnrep').textContent = (feederData.unreported_caps || []).length;
  if (document.getElementById('cqCntAnom')) document.getElementById('cqCntAnom').textContent = (feederData.recent_anomalies || []).length;

  document.getElementById('xtPeriodLabel').textContent = `${fmtDt(document.getElementById('startDate').value)} → ${fmtDt(document.getElementById('endDate').value)}${xtStatusFilter ? ' • Đang lọc: ' + xtStatusFilter : ''}`;
  const allItems = feederData.items || [];
  renderFeederCharts(allItems);
  const list = allItems.filter(x => !xtStatusFilter || x.op_state === xtStatusFilter || x.danh_gia === xtStatusFilter);

  const regCell = (pKw, qgKvar, qnKvar) => {
    if (!pKw && !qgKvar && !qnKvar) return '<span class="text-slate-300">—</span>';
    const qHtml = qnKvar >= 20
      ? `<span class="text-purple-700 font-bold">↑ ${fmt(qnKvar, 0)} kVar</span>`
      : (qgKvar >= 20 ? `<span class="text-amber-700 font-semibold">↓ ${fmt(qgKvar, 0)} kVar</span>` : `<span class="text-emerald-700">Cân bằng</span>`);
    return `<div class="num">${qHtml}</div><div class="text-[10px] text-slate-400 num">P: ${fmt(pKw, 0)} kW</div>`;
  };

  const stateBadge = (st) => {
    if (st === 'Dư bù phát ngược 24/24') return '<span class="px-2 py-0.5 rounded bg-purple-100 text-purple-800 border border-purple-200 font-bold text-[11px]">Dư bù 24/24</span>';
    if (st === 'Thiếu bù (cosφ thấp)') return '<span class="px-2 py-0.5 rounded bg-amber-100 text-amber-800 border border-amber-200 font-bold text-[11px]">Thiếu bù</span>';
    if (st === 'Đảo chiều Q theo giờ') return '<span class="px-2 py-0.5 rounded bg-sky-100 text-sky-800 border border-sky-200 font-semibold text-[11px]">Đảo chiều Q</span>';
    if (st === 'Cân bằng (Cần bù cục bộ TBA)') return '<span class="px-2 py-0.5 rounded bg-teal-50 text-teal-800 border border-teal-200 font-semibold text-[11px]">Cân bằng (Bù cục bộ)</span>';
    if (st === 'Chưa có dữ liệu') return '<span class="px-2 py-0.5 rounded bg-slate-100 text-slate-500 text-[11px]">Chưa có DL</span>';
    return '<span class="px-2 py-0.5 rounded bg-emerald-100 text-emerald-800 font-semibold text-[11px]">Cân bằng</span>';
  };

  document.getElementById('xtBody').innerHTML = list.map(x => {
    const scopeTag = x.stt === null
      ? `<span class="ml-1.5 text-[10px] px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 border border-slate-200 font-normal">Điểm nhánh</span>`
      : '';
    const cosCls = (x.cosphi_ky !== null && x.cosphi_ky < 0.90) ? 'text-rose-600 font-bold' : 'text-emerald-700 font-semibold';
    const peakSub = (x.max_qn_kvar >= 10 && x.peak_qn_hour !== null && x.peak_qn_hour !== undefined)
      ? `<div class="text-[10px] text-purple-700 font-semibold mt-0.5">Đỉnh phát ngược: ${fmt(x.max_qn_kvar, 0)} kVar @ ${String(x.peak_qn_hour).padStart(2, '0')}h (${x.reverse_q_hours ?? 0}/24h) • T2–6: ${x.wd_qn_kvar ?? 0} | T7–CN: ${x.we_qn_kvar ?? 0} kVar${x.weekend_spike ? ' <span class="text-rose-600 font-bold">⚠ Tăng cuối tuần</span>' : ''}</div>`
      : `<div class="text-[10px] text-slate-500 mt-0.5">Tổn thất Q ước tính: ~${fmt(x.q_loss_kwh || 0, 0)} kWh</div>`;
    const schedSub = x.opt_schedule ? `<div class="text-[10px] text-emerald-800 font-medium mt-0.5">⏱ Lịch tụ tối ưu: ${x.opt_schedule}${x.solar_cos_trap ? ' • <span class="text-amber-700 font-bold">⚠ Bẫy cosφ ĐMTMN (ĐK theo kVar/U)</span>' : ''}</div>` : '';
    const mvSub = (x.mv_plan && x.mv_plan !== x.dispatch_cmd) ? `<div class="text-[10px] text-blue-800 mt-0.5"><b>• Trung áp:</b> ${x.mv_plan}</div>` : '';
    const khSub = (x.kh_plan && !x.kh_plan.startsWith('Không có')) ? `<div class="text-[10px] text-purple-800 mt-0.5"><b>• KH:</b> ${x.kh_plan}</div>` : '';
    const tbaSub = (x.tba_plan && x.tba_plan !== 'Các TBA con ổn định') ? `<div class="text-[10px] text-slate-600 mt-0.5"><b>• TBA:</b> ${x.tba_plan}</div>` : '';
    return `
    <tr onclick="openFeederDrawer('${x.xt}')" class="hover:bg-sky-50/70 cursor-pointer transition align-top">
      <td class="p-3 num text-slate-400">${x.stt ?? '—'}</td>
      <td class="whitespace-nowrap"><div class="font-semibold text-blue-700">${x.xt}${scopeTag}</div><div class="text-[10px] text-slate-400 font-mono">${x.ma_diem_do} • ${x.days}n</div></td>
      <td class="text-right num whitespace-nowrap"><div class="font-semibold">${fmt(x.p_giao, 0)}</div><div class="text-[11px] ${cosCls}">cosφ ${x.cosphi_ky ?? '—'}</div></td>
      <td class="text-right num whitespace-nowrap"><div>${fmt(x.q_giao, 0)}</div><div class="text-[10px] ${(x.thieu_pct || 0) > 19 ? 'text-rose-600 font-bold' : 'text-slate-400'}">${x.thieu_pct}%</div></td>
      <td class="text-right num whitespace-nowrap"><div class="${(x.du_pct || 0) > 1.9 ? 'text-purple-700 font-bold' : ''}">${fmt(x.q_nhan, 0)}</div><div class="text-[10px] ${(x.du_pct || 0) > 1.9 ? 'text-purple-700 font-bold' : 'text-slate-400'}">${x.du_pct}%</div></td>
      <td class="text-right whitespace-nowrap">${regCell(x.night_p_kw, x.night_qg_kvar, x.night_qn_kvar)}</td>
      <td class="text-right whitespace-nowrap">${regCell(x.solar_p_kw, x.solar_qg_kvar, x.solar_qn_kvar)}</td>
      <td class="text-right whitespace-nowrap">${regCell(x.peak_p_kw, x.peak_qg_kvar, x.peak_qn_kvar)}</td>
      <td class="min-w-[320px] max-w-xl whitespace-normal py-2 pr-3"><div>${stateBadge(x.op_state)} <span class="text-[11px] font-bold text-slate-800 ml-1">${x.dispatch_cmd || ''}</span></div>${peakSub}${schedSub}${mvSub}${khSub}${tbaSub}</td>
    </tr>`;
  }).join('') || '<tr><td colspan="9" class="p-6 text-center text-slate-400">Không có xuất tuyến thuộc nhóm lọc</td></tr>';
  const cqXtEl = document.getElementById('cqXtFilter');
  if (cqXtEl) {
    const prevXt = cqXtEl.value;
    const xts = [...new Set(allItems.filter(x => x.stt !== null).map(x => x.xt))];
    cqXtEl.innerHTML = '<option value="">Tất cả Xuất tuyến</option>' + xts.map(xt => `<option value="${xt}">${xt}</option>`).join('');
    cqXtEl.value = prevXt;
  }
  renderCspkDispatchQueue();
}

function renderCspkDispatchQueue() {
  const head = document.getElementById('cspkQueueHead');
  const body = document.getElementById('cspkQueueBody');
  if (!head || !body) return;
  const fXt = document.getElementById('cqXtFilter')?.value || '';
  const fTs = document.getElementById('cqTsFilter')?.value || '';
  const fQ = (document.getElementById('cqSearch')?.value || '').trim().toLowerCase();
  const filterRows = (arr) => (arr || []).filter(r => {
    if (fXt && r.xt !== fXt) return false;
    if (fTs === 'Ngành điện' && r.tai_san && r.tai_san !== 'Ngành điện') return false;
    if (fTs === 'Khách hàng' && r.tai_san === 'Ngành điện') return false;
    if (fQ && !`${r.ma_diem_do} ${r.ten_dstb} ${r.xt || ''}`.toLowerCase().includes(fQ)) return false;
    return true;
  });

  if (cspkQueueTab === 'overcomp' || cspkQueueTab === 'unrep') {
    const rows = filterRows(cspkQueueTab === 'unrep' ? feederData.unreported_caps : feederData.overcomp_sources);
    head.innerHTML = '<tr><th class="p-2.5">Mã ĐĐ</th><th>Tên TBA / Khách hàng</th><th>XT</th><th>Tài sản</th><th class="text-right">P Giao (kWh)</th><th class="text-right">Q Nhận (kVarh)</th><th class="text-right">Umax (V)</th><th>Phương án xử lý</th></tr>';
    body.innerHTML = rows.map(r => `
      <tr onclick="openDrawer('${r.he_thong}','${r.ma_diem_do}')" class="hover:bg-sky-50/70 cursor-pointer align-top">
        <td class="p-2.5 font-mono text-blue-700 font-semibold whitespace-nowrap">${r.ma_diem_do}</td>
        <td class="py-2 font-semibold text-slate-800 whitespace-nowrap">${r.ten_dstb}</td>
        <td class="py-2 whitespace-nowrap">${r.xt || '—'}</td>
        <td class="py-2 whitespace-nowrap">${badge(r.tai_san)}</td>
        <td class="py-2 text-right num whitespace-nowrap">${fmt(r.p_giao_tong, 0)}</td>
        <td class="py-2 text-right num font-bold text-purple-700 whitespace-nowrap">${fmt(r.q_nhan_tong, 0)} <div class="text-[10px] font-normal">~${r.q_nhan_kvar} kVar</div></td>
        <td class="py-2 text-right num font-bold whitespace-nowrap ${(r.u_dev_pct || 0) > 10 ? 'text-rose-600' : 'text-slate-700'}">${r.u_max_all || '—'}V <div class="text-[10px]">(+${r.u_dev_pct ?? 0}%)</div></td>
        <td class="py-2 pr-3 text-slate-700 min-w-[260px] whitespace-normal leading-snug">${r.action_plan || '—'}</td>
      </tr>`).join('') || '<tr><td colspan="8" class="p-6 text-center text-slate-400">Không ghi nhận nguồn phát ngược Q bất thường</td></tr>';
  } else if (cspkQueueTab === 'dead') {
    const rows = filterRows(feederData.dead_caps);
    head.innerHTML = '<tr><th class="p-2.5">Mã ĐĐ</th><th>Tên TBA (Có dàn bù HT)</th><th>XT</th><th class="text-right">Sđm (kVA)</th><th class="text-right">P / Q Giao</th><th class="text-right">cosφ kỳ</th><th>Phương án xử lý hiện trường</th></tr>';
    body.innerHTML = rows.map(r => `
      <tr onclick="openDrawer('${r.he_thong}','${r.ma_diem_do}')" class="hover:bg-sky-50/70 cursor-pointer align-top">
        <td class="p-2.5 font-mono text-blue-700 font-semibold whitespace-nowrap">${r.ma_diem_do}</td>
        <td class="py-2 font-semibold text-slate-800 whitespace-nowrap">${r.ten_dstb}</td>
        <td class="py-2 whitespace-nowrap">${r.xt || '—'}</td>
        <td class="py-2 text-right num whitespace-nowrap">${fmt(r.sdm, 0)}</td>
        <td class="py-2 text-right num whitespace-nowrap">${fmt(r.p_giao_tong, 0)} / <span class="font-bold text-amber-700">${fmt(r.q_giao_tong, 0)}</span></td>
        <td class="py-2 text-right num font-bold text-rose-600 whitespace-nowrap">${r.cosphi_ky ?? '—'}</td>
        <td class="py-2 pr-3 text-rose-700 font-medium min-w-[260px] whitespace-normal">${r.action_plan || 'Kiểm tra tủ tụ bù'}</td>
      </tr>`).join('') || '<tr><td colspan="7" class="p-6 text-center text-slate-400">Tất cả tụ bù hạ thế đều đang phát huy tác dụng</td></tr>';
  } else if (cspkQueueTab === 'anom') {
    const rows = filterRows(feederData.recent_anomalies);
    head.innerHTML = '<tr><th class="p-2.5">Loại biến động</th><th>Mã ĐĐ</th><th>Số hiệu &amp; Tên TBA</th><th>XT</th><th>Tài sản</th><th>Nền 14 ngày</th><th>3 ngày gần nhất</th><th>Cảnh báo &amp; Hành động</th></tr>';
    body.innerHTML = rows.map(r => `
      <tr onclick="openDrawer('${r.he_thong}','${r.ma_diem_do}')" class="hover:bg-sky-50/70 cursor-pointer align-top">
        <td class="p-2.5 whitespace-nowrap">${badge(r.kind)}</td>
        <td class="py-2 font-mono text-blue-700 font-semibold whitespace-nowrap">${r.ma_diem_do}</td>
        <td class="py-2 font-semibold text-slate-800 whitespace-nowrap">${r.ten_dstb}</td>
        <td class="py-2 whitespace-nowrap">${r.xt || '—'}</td>
        <td class="py-2 whitespace-nowrap">${badge(r.tai_san)}</td>
        <td class="py-2 num text-slate-600 whitespace-nowrap">${r.base_val}</td>
        <td class="py-2 num font-bold text-rose-600 whitespace-nowrap">${r.recent_val}</td>
        <td class="py-2 pr-3 text-rose-800 font-medium min-w-[260px] whitespace-normal">${r.action_plan}</td>
      </tr>`).join('') || '<tr><td colspan="8" class="p-6 text-center text-slate-400">Không phát hiện biến động bất thường trong 3 ngày gần nhất</td></tr>';
  } else {
    const rows = filterRows(feederData.undercomp_heavy);
    head.innerHTML = '<tr><th class="p-2.5">Mã ĐĐ</th><th>Tên TBA</th><th>XT</th><th class="text-right">% Tải / % Iđm</th><th class="text-right">Giải phóng MBA</th><th class="text-right">% Thiếu Q</th><th class="text-right">cosφ</th><th>Phương án bù đề xuất</th></tr>';
    body.innerHTML = rows.map(r => `
      <tr onclick="openDrawer('${r.he_thong}','${r.ma_diem_do}')" class="hover:bg-sky-50/70 cursor-pointer align-top">
        <td class="p-2.5 font-mono text-blue-700 font-semibold whitespace-nowrap">${r.ma_diem_do}</td>
        <td class="py-2 font-semibold text-slate-800 whitespace-nowrap">${r.ten_dstb}</td>
        <td class="py-2 whitespace-nowrap">${r.xt || '—'}</td>
        <td class="py-2 text-right num whitespace-nowrap"><span class="font-semibold">${fmt(r.mang_tai_pct)}%</span> / <span class="font-bold ${(r.i_pct || 0) >= 100 ? 'text-rose-600' : ''}">${fmt(r.i_pct)}%</span></td>
        <td class="py-2 text-right num text-emerald-700 font-bold whitespace-nowrap">+${r.freed_kva ?? 0} kVA<div class="text-[10px] font-normal text-slate-500">→ ${r.new_load_pct ?? r.mang_tai_pct}%</div></td>
        <td class="py-2 text-right num text-amber-700 font-semibold whitespace-nowrap">${fmt(r.thieu_q_pct)}%</td>
        <td class="py-2 text-right num whitespace-nowrap">${r.cosphi_ky ?? '—'}</td>
        <td class="py-2 pr-3 text-[#164397] font-medium min-w-[260px] whitespace-normal">${r.action_plan || `+${r.kvar_need ?? 0} kVar`}</td>
      </tr>`).join('') || '<tr><td colspan="8" class="p-6 text-center text-slate-400">Không có TBA thiếu bù kèm tải cao / sụt áp</td></tr>';
  }
}

function renderFeederCharts(items) {
  const c1 = document.getElementById('xtRatioChart'), c2 = document.getElementById('xtQVolChart');
  if (!c1 || !c2 || typeof Chart === 'undefined') return;
  const active = items.filter(x => (x.p_giao || 0) > 0);
  const labels = active.map(x => x.xt.length > 18 ? x.xt.split('/').slice(-2).join('/') : x.xt);
  if (charts.xtRatio) charts.xtRatio.destroy();
  charts.xtRatio = new Chart(c1, {
    type: 'bar',
    data: {
      labels,
      datasets: [
        { label: '% Thiếu Q (≤19%)', data: active.map(x => x.thieu_pct), backgroundColor: active.map(x => x.thieu_pct > 19 ? '#ED1C24' : '#3b82f6') },
        { label: '% Dư Q (≤1,9%)', data: active.map(x => x.du_pct), backgroundColor: active.map(x => x.du_pct > 1.9 ? '#9333ea' : '#f59e0b') },
      ],
    },
    options: { animation: false, responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true } } },
  });
  if (charts.xtQVol) charts.xtQVol.destroy();
  charts.xtQVol = new Chart(c2, {
    type: 'bar',
    data: {
      labels,
      datasets: [
        { label: 'Q Giao (kVarh)', data: active.map(x => x.q_giao), backgroundColor: '#0284c7' },
        { label: 'Q Nhận phát ngược (kVarh)', data: active.map(x => x.q_nhan), backgroundColor: '#e11d48' },
      ],
    },
    options: { animation: false, responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true } } },
  });
}

initHeaderTooltips();
if (typeof attachSmartSearch === 'function') {
  attachSmartSearch('fSearch', { isMaster: false, onApply: () => resetPageAndRender() });
  attachSmartSearch('execSearchFilter', { isMaster: false, onApply: () => renderExecTableOnly() });
  attachSmartSearch('mSearch', { isMaster: true, onApply: () => { mPage = 1; renderMasterTable(); } });
  initOmniSearch();
}
switchTab('exec');
loadSystemStatus().then(() => setPeriod('1m')).then(loadMasterTba);
if (typeof resumeSyncIfRunning === 'function') resumeSyncIfRunning();

function _showDataAlertPopup(title, msgHtml, actionLabel, onAction, dismissKey = 'ttht_alert_dismissed', dismissVal = '1') {
  let modal = document.getElementById('globalDataAlertModal');
  if (!modal) {
    modal = document.createElement('div');
    modal.id = 'globalDataAlertModal';
    modal.className = 'fixed inset-0 z-[9999] bg-slate-900/50 backdrop-blur-[1px] flex items-center justify-center p-4';
    document.body.appendChild(modal);
  }
  modal.innerHTML = `
    <div class="bg-white rounded-2xl border-2 border-rose-400 shadow-2xl max-w-md w-full overflow-hidden">
      <div class="bg-rose-600 text-white px-4 py-3 font-bold text-sm flex items-center justify-between">
        <span>⚠️ ${title}</span>
        <button type="button" onclick="document.getElementById('globalDataAlertModal').remove()" class="text-white/80 hover:text-white cursor-pointer" data-tip="Đóng hộp thoại / bảng hiện tại.">✕</button>
      </div>
      <div class="p-4 text-xs text-slate-700 space-y-3">
        <div>${msgHtml}</div>
        <div class="flex items-center justify-end gap-2 pt-1">
          <button type="button" id="globalDataAlertDismissBtn" class="px-3 py-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-700 font-semibold cursor-pointer" data-tip="Tạm ẩn cảnh báo này trong phiên làm việc hiện tại (vẫn giữ nút đỏ nhắc ở thanh trên).">Để sau</button>
          <button type="button" id="globalDataAlertActionBtn" class="px-3.5 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 text-white font-bold cursor-pointer" data-tip="Thực hiện chức năng của nút này.">${actionLabel}</button>
        </div>
      </div>
    </div>`;
  document.getElementById('globalDataAlertDismissBtn')?.addEventListener('click', () => {
    sessionStorage.setItem(dismissKey, String(dismissVal));
    modal.remove();
  });
  document.getElementById('globalDataAlertActionBtn')?.addEventListener('click', () => {
    modal.remove();
    if (typeof onAction === 'function') onAction();
  });
}

async function _checkTthtExpiryBanner() {
  try {
    if (typeof refreshAdminBadgeStatus === 'function') await refreshAdminBadgeStatus();
    const probeCompanion = async () => {
      const ctrl = new AbortController();
      const t = setTimeout(() => ctrl.abort(), 450);
      try {
        const r = await fetch('http://127.0.0.1:18120/ping', { signal: ctrl.signal });
        clearTimeout(t);
        return r.ok;
      } catch (_) {
        clearTimeout(t);
        return false;
      }
    };
    const [rTtht, rHealth, hasCompanion] = await Promise.all([
      fetch('/api/ttht/status'),
      fetch('/api/health').catch(() => null),
      probeCompanion(),
    ]);
    const isAdminMachine = Boolean(_adminReadonlyState.unlocked || hasCompanion);
    const health = (rHealth && rHealth.ok) ? await rHealth.json() : {};
    const isCloud = Boolean(health.cloud_mode);
    if (isCloud) {
      ['quickSyncBtn', 'syncBtn', 'tthtExpiryAlertBtn'].forEach(id => {
        const el = document.getElementById(id);
        if (el) { el.classList.add('hidden'); el.style.display = 'none'; }
      });
      document.getElementById('cloudModeBadge')?.classList.remove('hidden');
    }
    const st = (rTtht && rTtht.ok) ? await rTtht.json() : { has_cookie: false, expired: true };
    const tthtOk = Boolean(st.has_cookie && !st.expired);
    const btn = document.getElementById('tthtExpiryAlertBtn');
    if (btn && !isCloud) btn.classList.toggle('hidden', tthtOk);
    if (tthtOk) {
      sessionStorage.removeItem('ttht_alert_dismissed');
    } else if (isAdminMachine && !sessionStorage.getItem('ttht_alert_dismissed')) {
      _showDataAlertPopup(
        'Phiên TTHT đã hết hạn (24h)',
        isCloud
          ? 'Phiên <b>ttht.cpc.vn</b> hiện đã hết hạn — chưa quét được thay đổi lưới/cột mới nhất. Bạn có thể bấm gia hạn TTHT (dán Cookie từ trình duyệt đang bật VPN) ngay tại đây!'
          : 'Hệ thống phát hiện phiên <b>ttht.cpc.vn</b> đã hết hạn hoặc bị ngắt — không thể tự động quét thay đổi lưới mới. Dữ liệu cũ trong kho vẫn dùng bình thường, nhưng Admin cần gia hạn lại phiên 2FA.',
        '🔑 Gia hạn TTHT ngay',
        () => { if (typeof openTthtSyncModal === 'function') openTthtSyncModal(); },
        'ttht_alert_dismissed',
        '1'
      );
      return;
    }

    const lr = health.latest_attempt || health.latest_run || {};
    if (lr.status === 'error' && isAdminMachine) {
      const errId = String(lr.id || lr.started_at || 'err');
      if (sessionStorage.getItem('doxa_err_dismissed') !== errId) {
        let errMsg = 'Không kết nối được EVN Doxa2 (kiểm tra VPN nội bộ).';
        try {
          const sj = JSON.parse(lr.summary_json || '{}');
          if (sj.error) errMsg = sj.error;
        } catch (_) { }
        _showDataAlertPopup(
          'Cảnh báo: Đồng bộ dữ liệu Doxa2 bị lỗi!',
          `Phiên đồng bộ gần nhất lúc <b>${lr.started_at || ''}</b> bị gián đoạn nên dữ liệu chưa cập nhật mới:<br><code class="block mt-1.5 p-2 rounded bg-rose-50 text-rose-800 border border-rose-200 break-all">${String(errMsg).slice(0, 220)}</code>`,
          isCloud ? '✓ Đã hiểu (Xử lý trên máy có VPN)' : '🔄 Chạy đồng bộ lại ngay',
          () => { if (!isCloud && typeof startQuickSync === 'function') startQuickSync(); },
          'doxa_err_dismissed',
          errId
        );
        return;
      }
    } else if (lr.status === 'completed') {
      sessionStorage.removeItem('doxa_err_dismissed');
    }

    const pending = Number(health.pending_failures || 0);
    if (pending > 0 && !sessionStorage.getItem('doxa_pending_dismissed')) {
      _showDataAlertPopup(
        `Phát hiện ${pending} công tơ lỗi chưa bù được`,
        `Đang có <b>${pending}</b> công tơ lỗi trong hàng đợi đồng bộ Doxa2. Vui lòng kiểm tra VPN nội bộ và chạy bù công tơ lỗi.`,
        isCloud ? '✓ Đã hiểu' : '🔄 Mở Tab Đồng bộ',
        () => { if (!isCloud && typeof switchTab === 'function') switchTab('sync'); },
        'doxa_pending_dismissed'
      );
    }
  } catch (_) { }
}
_checkTthtExpiryBanner();
setInterval(_checkTthtExpiryBanner, 5 * 60 * 1000);


// ===== UNIFIED OPERATIONAL LEDGER (TAB 7 + TAB 8 + TAB 9) =====
window._opsLedgerData = null;
window._opsBadgesMap = {};
window._opsLedgerTab = 'loaned';

function opsBadgesHtml(code) {
  const list = window._opsBadgesMap?.[code] || [];
  if (!list.length) return '';
  const clsMap = {
    amber: 'bg-amber-100 border-amber-300 text-amber-900',
    sky: 'bg-sky-100 border-sky-300 text-sky-900',
    indigo: 'bg-indigo-100 border-indigo-300 text-indigo-900',
    emerald: 'bg-emerald-100 border-emerald-300 text-emerald-900',
    rose: 'bg-rose-100 border-rose-300 text-rose-900',
  };
  return ' ' + list.map(b => `<span class="inline-block ml-1 px-1.5 py-0.5 rounded border text-[9px] font-bold ${clsMap[b.tone] || clsMap.sky}">${escapeHtml(b.label)}</span>`).join('');
}

async function loadOpsLedger() {
  try {
    const res = await fetch('/api/ops/ledger');
    if (!res.ok) return;
    const d = await res.json();
    window._opsLedgerData = d;
    window._opsBadgesMap = d.station_badges || {};
    const s = d.summary || {};
    const setTxt = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v ?? 0; };
    setTxt('opsCntLoaned', s.loaned_count);
    setTxt('opsCntLv', s.lv_transfer_count);
    setTxt('opsCntChanges', s.asset_change_count);
    setTxt('opsCntRem', s.remediation_active_count);
    setTxt('opsKpiLoaned', s.loaned_count);
    setTxt('opsKpiLv', s.lv_transfer_count);
    setTxt('opsKpiLvRecv', s.lv_receiving_count);
    setTxt('opsKpiChanges', s.asset_change_count);
    setTxt('opsKpiRem', s.remediation_active_count);
    setTxt('opsKpiSpare', s.warehouse_spare_qty);
    const spareMini = document.getElementById('opsSpareMiniList');
    if (spareMini) {
      const spList = d.warehouse_spare || [];
      spareMini.textContent = spList.length ? spList.map(w => `${w.sdm}kVA (${w.qty})`).join(', ') : 'Chưa có máy tồn kho';
    }
    const navB = document.getElementById('navOpsLedgerBadge');
    const totAct = Number(s.loaned_count || 0) + Number(s.lv_transfer_count || 0) + Number(s.remediation_active_count || 0);
    if (navB) {
      navB.textContent = totAct;
      navB.classList.toggle('hidden', totAct <= 0);
    }
    // Auto-select first non-empty tab on initial load if loaned is empty
    if (window._opsLedgerTab === 'loaned' && !s.loaned_count) {
      if (s.lv_transfer_count) window._opsLedgerTab = 'lv';
      else if (s.asset_change_count) window._opsLedgerTab = 'changes';
      else if (s.remediation_active_count) window._opsLedgerTab = 'rem';
    }
    setOpsLedgerTab(window._opsLedgerTab);
    if (typeof renderExecOpsPulse === 'function') renderExecOpsPulse();
    if (typeof renderExecTableOnly === 'function' && allTba.length) renderExecTableOnly();
  } catch (_) { }
}

function setOpsLedgerTab(tab) {
  window._opsLedgerTab = tab || 'loaned';
  document.querySelectorAll('#opsLedgerTabs button[data-opstab]').forEach(b => {
    const active = b.dataset.opstab === window._opsLedgerTab;
    b.className = active
      ? 'px-2.5 py-1 rounded-lg text-xs font-bold cursor-pointer bg-[#164397] border border-[#164397] text-white'
      : 'px-2.5 py-1 rounded-lg text-xs font-bold cursor-pointer bg-slate-100 border border-slate-200 text-slate-700 hover:bg-slate-200';
  });
  renderOpsLedger();
}

async function revokeLvSavedPlan(code, name) {
  if (!confirm(`Thu hồi giữ tải san tải 0.4kV đã lưu của ${name} (${code})? Dung lượng đã giữ trên trạm nhận sẽ được giải phóng ngay.`)) return;
  try {
    const res = await fetch(`/api/capacity/lv-saved-plan/${encodeURIComponent(code)}`, { method: 'DELETE' });
    if (!res.ok) throw new Error('Không thể thu hồi phương án');
    await loadOpsLedger();
  } catch (err) {
    alert('❌ ' + (err.message || err));
  }
}

function renderOpsLedger() {
  const box = document.getElementById('opsLedgerBody');
  const d = window._opsLedgerData;
  if (!box || !d) return;
  const q = (document.getElementById('opsLedgerSearch')?.value || '').trim().toLowerCase();
  const matchQ = (r) => !q || String(r.ma_diem_do || '').toLowerCase().includes(q) || String(r.ten_tba || '').toLowerCase().includes(q) || String(r.xt || '').toLowerCase().includes(q);
  const tab = window._opsLedgerTab || 'loaned';

  if (tab === 'loaned') {
    const rows = (d.loaned_mbas || []).filter(matchQ);
    if (!rows.length) {
      box.innerHTML = '<div class="p-4 text-center text-slate-400">Hiện không có TBA nào đang mượn MBA tạm.</div>';
      return;
    }
    box.innerHTML = `<table class="w-full text-[11px]"><thead class="bg-slate-50 text-slate-600 border-b"><tr><th class="p-2 text-left">TBA đang mượn</th><th class="p-2 text-left">XT</th><th class="p-2 text-right">MBA đang lắp</th><th class="p-2 text-center">Từ ngày</th><th class="p-2 text-left">Nguồn mượn / Ghi chú</th><th class="p-2 text-center">Thao tác</th></tr></thead><tbody class="divide-y divide-slate-100">${rows.map(r => `
      <tr>
        <td class="p-2 font-bold text-[#164397]">${escapeHtml(r.ten_tba)} <span class="font-mono text-[10px] text-slate-400">(${escapeHtml(r.ma_diem_do)})</span></td>
        <td class="p-2">${escapeHtml(r.xt)}</td>
        <td class="p-2 text-right num font-bold">${r.sdm ?? '—'} kVA ${r.prev_sdm ? `<span class="text-[10px] text-slate-400">(gốc ${r.prev_sdm})</span>` : ''}</td>
        <td class="p-2 text-center">${escapeHtml(r.effective_from || '—')}${r.days_loaned != null ? ` <span class="px-1.5 py-0.5 rounded bg-amber-100 text-amber-900 font-bold text-[10px]">${r.days_loaned} ngày</span>` : ''}</td>
        <td class="p-2">${escapeHtml(r.reason || r.note || '—')}</td>
        <td class="p-2 text-center"><button type="button" onclick="openCapExecuteModal({mode:'direct',execType:'return_company_loan',codeA:'${escapeHtml(r.ma_diem_do)}',nameA:'${escapeHtml(r.ten_tba)}',oldSdmA:${Number(r.sdm || 0)},newSdmA:${Number(r.prev_sdm || r.sdm || 0)},note:'Hoàn trả MBA mượn tạm, lắp lại máy chính thức',summaryTitle:'Hoàn trả MBA mượn tạm cho ${escapeHtml(r.ten_tba)}'})" class="px-2 py-0.5 rounded bg-emerald-600 hover:bg-emerald-700 text-white text-[10px] font-bold cursor-pointer">🔁 Trả máy</button></td>
      </tr>`).join('')}</tbody></table>`;
    return;
  }

  if (tab === 'lv') {
    const rows = (d.lv_transfers || []).filter(matchQ);
    if (!rows.length) {
      box.innerHTML = '<div class="p-4 text-center text-slate-400">Chưa có phương án san tải 0.4kV nào đang chốt giữ tải.</div>';
      return;
    }
    box.innerHTML = `<table class="w-full text-[11px]"><thead class="bg-slate-50 text-slate-600 border-b"><tr><th class="p-2 text-left">TBA San tải</th><th class="p-2 text-right">Cắt chuyển</th><th class="p-2 text-left">Điểm cắt &amp; Trạm nhận</th><th class="p-2 text-center">Trạng thái</th><th class="p-2 text-center">Cập nhật</th><th class="p-2 text-center">Thao tác</th></tr></thead><tbody class="divide-y divide-slate-100">${rows.map(r => `
      <tr>
        <td class="p-2 font-bold text-[#164397]">${escapeHtml(r.ten_tba)} <span class="font-mono text-[10px] text-slate-400">(${escapeHtml(r.ma_diem_do)})</span></td>
        <td class="p-2 text-right num font-bold">${r.total_kva} kVA (${r.total_cust} KH)</td>
        <td class="p-2">${escapeHtml(r.targets_summary)}</td>
        <td class="p-2 text-center"><span class="px-1.5 py-0.5 rounded bg-sky-100 text-sky-900 font-bold text-[10px]">${escapeHtml(r.status)}</span></td>
        <td class="p-2 text-center">${escapeHtml(r.updated_at)}</td>
        <td class="p-2 text-center space-x-1 whitespace-nowrap">
          <button type="button" onclick="openLvTransferModal('${escapeHtml(r.ma_diem_do)}','relief')" class="px-2 py-0.5 rounded bg-[#164397] hover:bg-blue-900 text-white text-[10px] font-bold cursor-pointer">🗺️ Tab 9</button>
          <button type="button" onclick="revokeLvSavedPlan('${escapeHtml(r.ma_diem_do)}','${escapeHtml(r.ten_tba)}')" class="px-2 py-0.5 rounded bg-rose-100 hover:bg-rose-200 text-rose-800 text-[10px] font-bold cursor-pointer">🔓 Thu hồi</button>
        </td>
      </tr>`).join('')}</tbody></table>`;
    return;
  }

  if (tab === 'changes') {
    const rows = (d.recent_asset_changes || []).filter(matchQ);
    if (!rows.length) {
      box.innerHTML = '<div class="p-4 text-center text-slate-400">Không có biến động hoán đổi/nâng hạ MBA trong 90 ngày qua.</div>';
      return;
    }
    box.innerHTML = `<table class="w-full text-[11px]"><thead class="bg-slate-50 text-slate-600 border-b"><tr><th class="p-2 text-left">TBA</th><th class="p-2 text-left">XT</th><th class="p-2 text-right">Công suất (Cũ → Mới)</th><th class="p-2 text-right">HSN</th><th class="p-2 text-center">Ngày hiệu lực</th><th class="p-2 text-left">Lý do / Nghiệp vụ</th></tr></thead><tbody class="divide-y divide-slate-100">${rows.map(r => `
      <tr>
        <td class="p-2 font-bold text-[#164397]">${escapeHtml(r.ten_tba)} <span class="font-mono text-[10px] text-slate-400">(${escapeHtml(r.ma_diem_do)})</span></td>
        <td class="p-2">${escapeHtml(r.xt)}</td>
        <td class="p-2 text-right num font-bold">${r.old_sdm ?? '—'} → ${r.new_sdm ?? '—'} kVA</td>
        <td class="p-2 text-right num">${r.old_hsn} → ${r.new_hsn}</td>
        <td class="p-2 text-center">${escapeHtml(r.effective_from)}</td>
        <td class="p-2">${escapeHtml(r.reason)}</td>
      </tr>`).join('')}</tbody></table>`;
    return;
  }

  const rows = (d.active_remediations || []).filter(matchQ);
  if (!rows.length) {
    box.innerHTML = '<div class="p-4 text-center text-slate-400">Không có trạm nào đang ở trạng thái Đã báo Tổ / Chờ nghiệm thu.</div>';
    return;
  }
  box.innerHTML = `<table class="w-full text-[11px]"><thead class="bg-slate-50 text-slate-600 border-b"><tr><th class="p-2 text-left">TBA</th><th class="p-2 text-left">Hạng mục</th><th class="p-2 text-center">Trạng thái</th><th class="p-2 text-left">Người/Tổ thực hiện</th><th class="p-2 text-left">Ghi chú</th><th class="p-2 text-center">Cập nhật</th></tr></thead><tbody class="divide-y divide-slate-100">${rows.map(r => `
    <tr>
      <td class="p-2 font-bold text-[#164397]">${escapeHtml(r.ten_tba)} <span class="font-mono text-[10px] text-slate-400">(${escapeHtml(r.ma_diem_do)})</span></td>
      <td class="p-2">${escapeHtml(r.issue_category)}</td>
      <td class="p-2 text-center"><span class="px-1.5 py-0.5 rounded bg-rose-100 text-rose-800 font-bold text-[10px]">${escapeHtml(r.status)}</span></td>
      <td class="p-2">${escapeHtml(r.executor || '—')}</td>
      <td class="p-2">${escapeHtml(r.action_taken || r.note || '—')}</td>
      <td class="p-2 text-center">${escapeHtml(r.updated_at)}</td>
    </tr>`).join('')}</tbody></table>`;
}

// ---------- PUBLIC READ-ONLY GUARD & ADMIN PIN UNLOCK ----------
let _adminReadonlyState = { readonly_public: false, unlocked: true };

async function refreshAdminGuardUI() {
  try {
    const res = await fetch('/api/admin/status');
    if (!res.ok) return;
    _adminReadonlyState = await res.json();
    const btn = document.getElementById('adminLockBtn');
    const icon = document.getElementById('adminLockIcon');
    const txt = document.getElementById('adminLockText');
    if (!btn) return;
    if (!_adminReadonlyState.readonly_public) {
      document.body.classList.remove('guest-readonly');
      btn.classList.add('hidden');
      return;
    }
    document.body.classList.toggle('guest-readonly', !_adminReadonlyState.unlocked);
    btn.classList.remove('hidden');
    if (_adminReadonlyState.unlocked) {
      btn.className = 'px-2.5 py-1.5 rounded-lg border text-xs font-bold flex items-center gap-1.5 transition cursor-pointer bg-emerald-50 hover:bg-emerald-100 border-emerald-300 text-emerald-800';
      if (icon) icon.textContent = '🔓';
      if (txt) txt.textContent = 'Quản trị (Khóa lại)';
    } else {
      btn.className = 'px-2.5 py-1.5 rounded-lg border text-xs font-bold flex items-center gap-1.5 transition cursor-pointer bg-amber-50 hover:bg-amber-100 border-amber-300 text-amber-900';
      if (icon) icon.textContent = '🔒';
      if (txt) txt.textContent = 'Chế độ Xem';
    }
  } catch (e) { /* ignore */ }
}

function openAdminPinModal(msg = '') {
  const modal = document.getElementById('adminPinModal');
  const inp = document.getElementById('adminPinInput');
  const err = document.getElementById('adminPinErr');
  if (err) {
    err.textContent = msg || '';
    err.classList.toggle('hidden', !msg);
  }
  if (inp) inp.value = '';
  if (modal) modal.classList.remove('hidden');
  setTimeout(() => inp?.focus(), 60);
}

function closeAdminPinModal() {
  document.getElementById('adminPinModal')?.classList.add('hidden');
}

async function handleAdminLockClick() {
  if (_adminReadonlyState.unlocked) {
    await fetch('/api/admin/lock', { method: 'POST' });
    await refreshAdminGuardUI();
  } else {
    openAdminPinModal();
  }
}

async function submitAdminPin() {
  const inp = document.getElementById('adminPinInput');
  const err = document.getElementById('adminPinErr');
  const pin = (inp?.value || '').trim();
  if (!pin) return;
  try {
    const res = await fetch('/api/admin/unlock', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pin }),
    });
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      if (err) {
        err.textContent = d.detail || 'Mã PIN không đúng!';
        err.classList.remove('hidden');
      }
      return;
    }
    closeAdminPinModal();
    await refreshAdminGuardUI();
  } catch (e) {
    if (err) {
      err.textContent = 'Lỗi kết nối máy chủ.';
      err.classList.remove('hidden');
    }
  }
}

(function wrapFetchForReadonlyGuard() {
  const origFetch = window.fetch.bind(window);
  window.fetch = async function (...args) {
    const resp = await origFetch(...args);
    if (resp.status === 403) {
      try {
        const clone = resp.clone();
        const body = await clone.json();
        if (body && body.readonly_locked) {
          openAdminPinModal(body.detail || 'Chế độ Khách Chỉ Xem: Nhập Mã PIN Quản trị để mở khóa.');
        }
      } catch (e) { /* ignore non-json 403 */ }
    }
    return resp;
  };
})();

document.addEventListener('DOMContentLoaded', () => {
  refreshAdminGuardUI();
});
