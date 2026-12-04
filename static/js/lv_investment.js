/* Tab 11: Quy hoạch & Thẩm định Đầu tư Xây dựng (ĐTXD) Lưới Hạ Áp 0.4kV */
(function () {
  const invState = {
    screening: null,
    filterType: 'needs',
    searchText: '',
    selectedCode: null,
    evalData: null,
    map: null,
    mapLayers: null,
  };
  window.lvInvState = invState;

  function _esc(v) {
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function _fmtNum(n, dec = 1) {
    if (n == null || isNaN(Number(n))) return '—';
    return Number(n).toLocaleString('vi-VN', { minimumFractionDigits: dec, maximumFractionDigits: dec });
  }

  window.loadLvInvestmentTab = async function () {
    const tbody = document.getElementById('invScreenTbody');
    if (invState.screening) {
      renderInvScreening();
      return;
    }
    if (tbody) {
      tbody.innerHTML = '<tr><td colspan="10" class="p-6 text-center text-slate-400">⏳ Đang quét & chạy BFS 0.4kV trên toàn bộ 385+ TBA...</td></tr>';
    }
    try {
      const resp = await fetch('/api/investment/screen');
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      invState.screening = await resp.json();
      renderInvSummary();
      renderInvScreening();
      const firstNeed = (invState.screening.stations || []).find(s => s.recommended_action !== 'Bình thường') || (invState.screening.stations || [])[0];
      if (firstNeed && !invState.selectedCode) {
        selectInvStation(firstNeed.ma_diem_do);
      }
    } catch (e) {
      if (tbody) tbody.innerHTML = `<tr><td colspan="10" class="p-6 text-center text-rose-600 font-semibold">Lỗi tải dữ liệu sàng lọc ĐTXD: ${_esc(e.message)}</td></tr>`;
    }
  };

  window.setInvFilter = function (fType) {
    invState.filterType = fType;
    document.querySelectorAll('[data-invfilter]').forEach(btn => {
      const active = btn.dataset.invfilter === fType;
      btn.className = `px-3 py-1.5 rounded-lg text-xs font-bold cursor-pointer border ${active ? 'bg-[#164397] text-white border-[#164397]' : 'bg-white text-slate-700 border-slate-200 hover:bg-slate-50'}`;
    });
    renderInvScreening();
  };

  window.onInvSearchInput = function (val) {
    invState.searchText = String(val || '').trim().toLowerCase();
    renderInvScreening();
  };

  function renderInvSummary() {
    const s = invState.screening?.summary;
    if (!s) return;
    const setTxt = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
    setTxt('invKpiTotal', s.with_lv_grid ?? s.total_active ?? 0);
    setTxt('invKpiNeeds', s.needs_investment ?? 0);
    setTxt('invKpiOverload', s.overloaded ?? 0);
    setTxt('invKpiRadius', s.radius_violation ?? 0);
    setTxt('invKpiVdrop', s.vdrop_violation ?? 0);
    setTxt('invKpiHighLoss', s.high_loss ?? 0);
  }

  function renderInvScreening() {
    const tbody = document.getElementById('invScreenTbody');
    if (!tbody || !invState.screening) return;
    const q = invState.searchText;
    const f = invState.filterType;
    const list = (invState.screening.stations || []).filter(st => {
      if (f === 'needs' && st.recommended_action === 'Bình thường') return false;
      if (f === 'new_tba' && st.recommended_action !== 'Cấy mới TBA') return false;
      if (f === 'overload' && !st.flags?.overloaded) return false;
      if (f === 'radius' && !st.flags?.radius) return false;
      if (f === 'vdrop' && !st.flags?.vdrop) return false;
      if (f === 'loss' && !st.flags?.high_loss) return false;
      if (q) {
        const hay = `${st.ma_diem_do} ${st.ten_tba} ${st.xt} ${st.recommended_action}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const cntEl = document.getElementById('invFilterCount');
    if (cntEl) cntEl.textContent = `${list.length} TBA`;

    if (!list.length) {
      tbody.innerHTML = '<tr><td colspan="10" class="p-6 text-center text-slate-400">Không có TBA nào khớp bộ lọc hiện tại.</td></tr>';
      return;
    }

    tbody.innerHTML = list.slice(0, 120).map(st => {
      const sel = st.ma_diem_do === invState.selectedCode;
      const radBadge = st.flags?.radius ? 'text-rose-700 font-bold' : 'text-slate-700';
      const vdBadge = st.flags?.vdrop ? 'text-rose-700 font-bold' : 'text-slate-700';
      const ldBadge = st.load_pct >= 100 ? 'bg-rose-100 text-rose-800' : (st.flags?.overloaded ? 'bg-amber-100 text-amber-800' : 'bg-slate-100 text-slate-700');
      const actBadge = st.recommended_action === 'Cấy mới TBA'
        ? 'bg-blue-100 text-[#164397]'
        : (st.recommended_action === 'Bình thường' ? 'bg-emerald-50 text-emerald-700' : 'bg-amber-100 text-amber-800');
      return `<tr onclick="selectInvStation('${_esc(st.ma_diem_do)}')" class="cursor-pointer transition border-b border-slate-100 ${sel ? 'bg-sky-50' : 'hover:bg-slate-50'}">
        <td class="px-2.5 py-2 font-semibold text-slate-900">${_esc(st.ten_tba)}<div class="text-[10px] font-mono text-slate-400">${_esc(st.ma_diem_do)}</div></td>
        <td class="px-2 py-2 text-center font-mono text-[11px]">${_esc(st.xt)}</td>
        <td class="px-2 py-2 text-right num">${_fmtNum(st.sdm_kva, 0)}</td>
        <td class="px-2 py-2 text-right num"><span class="px-1.5 py-0.5 rounded ${ldBadge} font-bold">${_fmtNum(st.load_pct, 1)}%</span></td>
        <td class="px-2 py-2 text-right num ${radBadge}">${_fmtNum(st.max_radius_m, 0)} m</td>
        <td class="px-2 py-2 text-right num ${vdBadge}">${_fmtNum(st.max_vdrop_pct, 2)}%</td>
        <td class="px-2 py-2 text-right num">${_fmtNum(st.total_lv_km, 2)} km</td>
        <td class="px-2 py-2 text-right num">${_fmtNum(st.bfs_loss_kwh_yr, 0)}</td>
        <td class="px-2 py-2 text-center"><span class="px-2 py-0.5 rounded-full text-[11px] font-bold ${actBadge}">${_esc(st.recommended_action)}</span></td>
        <td class="px-2 py-2 text-right font-bold num text-[#164397]">${_fmtNum(st.priority_score, 1)}</td>
      </tr>`;
    }).join('');
  }

  window.selectInvStation = async function (code) {
    invState.selectedCode = code;
    renderInvScreening();
    const box = document.getElementById('invEvalDetail');
    if (box) box.innerHTML = '<div class="p-6 text-center text-slate-400">⏳ Đang chạy BFS mô phỏng Cấy trạm mới / Nâng dây / NCS & Tính NPV, B/C, IRR...</div>';
    try {
      const resp = await fetch('/api/investment/evaluate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ma_diem_do: code }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      invState.evalData = await resp.json();
      renderInvEvaluation();
      renderInvMap();
    } catch (e) {
      if (box) box.innerHTML = `<div class="p-4 rounded-xl bg-rose-50 border border-rose-200 text-rose-700 text-xs font-semibold">Không mô phỏng được trạm ${_esc(code)}: ${_esc(e.message)}</div>`;
    }
  };

  function renderInvEvaluation() {
    const box = document.getElementById('invEvalDetail');
    const data = invState.evalData;
    if (!box || !data) return;
    const st = data.station || {};
    const opts = data.options || [];
    const radStr = Object.entries(st.feeder_radii_m || {}).map(([k, v]) => `Lộ ${k}: <b>${_fmtNum(v, 0)}m</b>`).join(' • ') || '—';

    const cards = opts.map(opt => {
      const fin = opt.financial || {};
      const bef = opt.before || {};
      const aft = opt.after || {};
      const okBadge = fin.is_feasible
        ? '<span class="px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-800 text-[10px] font-bold">Đạt hiệu quả tài chính</span>'
        : '<span class="px-2 py-0.5 rounded-full bg-amber-100 text-amber-800 text-[10px] font-bold">Chủ yếu giải quyết an toàn/áp</span>';
      const loadLine = opt.type === 'NEW_TBA'
        ? `Cũ: <b>${_fmtNum(aft.old_load_pct, 1)}%</b> (${aft.old_sdm_kva} kVA) • Mới: <b>${_fmtNum(aft.new_load_pct, 1)}%</b> (${aft.new_sdm_kva} kVA)`
        : `Tải sau ĐT: <b>${_fmtNum(aft.load_pct, 1)}%</b> (${aft.sdm_kva} kVA)`;
      return `<div class="rounded-xl border border-slate-200 bg-white p-3.5 shadow-sm space-y-2">
        <div class="flex items-start justify-between gap-2">
          <div class="text-xs font-bold text-[#164397]">${_esc(opt.title)}</div>
          ${okBadge}
        </div>
        <div class="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] bg-slate-50 rounded-lg p-2">
          <div><span class="text-slate-500">Khái toán TMĐT:</span><br><b class="text-slate-900 num">${_fmtNum(opt.capex_tr, 1)} Tr.đ</b></div>
          <div><span class="text-slate-500">Bán kính:</span><br><b>${_fmtNum(bef.max_radius_m, 0)}m → ${_fmtNum(aft.max_radius_m, 0)}m</b></div>
          <div><span class="text-slate-500">Sụt áp max:</span><br><b>${_fmtNum(bef.vdrop_pct, 2)}% → ${_fmtNum(aft.vdrop_pct, 2)}%</b></div>
          <div><span class="text-slate-500">TTĐN giảm/năm:</span><br><b class="text-emerald-700 num">${_fmtNum(opt.saved_loss_kwh_yr, 0)} kWh</b></div>
        </div>
        <div class="text-[11px] text-slate-700">${loadLine}</div>
        <div class="flex flex-wrap items-center gap-3 pt-1 border-t border-slate-100 text-[11px]">
          <span>NPV: <b class="${fin.npv_tr > 0 ? 'text-emerald-700' : 'text-slate-700'} num">${_fmtNum(fin.npv_tr, 1)} Tr.đ</b></span>
          <span>B/C: <b class="num">${_fmtNum(fin.bc_ratio, 2)}</b></span>
          <span>IRR: <b class="num">${_fmtNum(fin.irr_pct, 2)}%</b></span>
          <span>Hoàn vốn (Thv): <b class="num">${fin.payback_years != null ? _fmtNum(fin.payback_years, 2) + ' năm' : '>15 năm'}</b></span>
        </div>
      </div>`;
    }).join('');

    box.innerHTML = `<div class="space-y-3">
      <div class="rounded-xl bg-[#EFF5FF] border border-blue-200 p-3 text-xs space-y-1">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="font-extrabold text-[#164397] text-sm">${_esc(st.ten_tba)} (${_esc(st.xt)})</div>
          <div class="font-mono text-[11px] text-slate-500">${_esc(st.ma_diem_do)} • ${st.sdm_kva} kVA (${st.is_1p ? '1P' : '3P'})</div>
        </div>
        <div class="text-slate-700">Hiện trạng: Tải <b>${_fmtNum(st.load_pct, 1)}%</b> (${_fmtNum(st.p_max_kw, 1)} kW) • Sụt áp max <b>${_fmtNum(st.max_vdrop_pct, 2)}%</b> • Tổn thất lưới <b>${_fmtNum(st.grid_loss_kw, 3)} kW</b> • Chiều dài ĐZHA <b>${_fmtNum(st.total_lv_km, 2)} km</b></div>
        <div class="text-[11px] text-slate-600">Bán kính các lộ: ${radStr}</div>
        <div class="flex flex-wrap items-center gap-2 pt-1.5">
          <button type="button" onclick="window.openInvTba360('${_esc(st.ma_diem_do)}')" class="px-2.5 py-1 rounded-lg bg-white border border-blue-300 text-[#164397] text-[11px] font-bold hover:bg-blue-50 cursor-pointer">🔍 Xem 360° TBA</button>
          <button type="button" onclick="if (typeof jumpToLvTransfer === 'function') jumpToLvTransfer('${_esc(st.ma_diem_do)}')" class="px-2.5 py-1 rounded-lg bg-white border border-emerald-300 text-emerald-700 text-[11px] font-bold hover:bg-emerald-50 cursor-pointer">⚡ Kiểm tra san tải (Tab 9)</button>
        </div>
      </div>
      <div class="space-y-2.5">${cards || '<div class="text-xs text-slate-500">Không có phương án khả dụng.</div>'}</div>
    </div>`;
  }

  function renderInvMap() {
    const mapEl = document.getElementById('invMapContainer');
    const data = invState.evalData;
    if (!mapEl || !data || typeof L === 'undefined') return;
    if (!invState.map) {
      invState.map = L.map(mapEl, { zoomControl: true }).setView([13.28, 109.22], 15);
      L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 20, attribution: '© OSM' }).addTo(invState.map);
      invState.mapLayers = L.layerGroup().addTo(invState.map);
    }
    invState.mapLayers.clearLayers();
    const pmap = {};
    (data.poles_detail || []).forEach(p => { if (p.lat && p.lon) pmap[p.so_cot] = p; });
    const newOpt = (data.options || []).find(o => o.type === 'NEW_TBA');
    const splitSet = new Set(newOpt?.split_poles_list || []);
    const bounds = [];

    const fdColors = { A: '#2563eb', B: '#059669', C: '#d97706', D: '#9333ea', E: '#0891b2' };
    (data.edges || []).forEach(e => {
      const pf = pmap[e.from], pt = pmap[e.to];
      if (!pf || !pt) return;
      const inSplit = splitSet.has(e.to);
      const col = inSplit ? '#dc2626' : (fdColors[e.feeder] || '#475569');
      L.polyline([[pf.lat, pf.lon], [pt.lat, pt.lon]], { color: col, weight: inSplit ? 4 : 2.5, opacity: 0.9 }).addTo(invState.mapLayers);
    });

    Object.values(pmap).forEach(p => {
      bounds.push([p.lat, p.lon]);
      const inSplit = splitSet.has(p.so_cot);
      L.circleMarker([p.lat, p.lon], {
        radius: inSplit ? 5 : 3.5,
        color: inSplit ? '#b91c1c' : '#1e293b',
        fillColor: inSplit ? '#ef4444' : '#ffffff',
        fillOpacity: 1, weight: 1.5,
      }).bindTooltip(`${p.so_cot} (${_fmtNum(p.own_kva, 1)} kVA • ΔU=${_fmtNum(p.vdrop_pct, 2)}%)`).addTo(invState.mapLayers);
    });

    if (newOpt && newOpt.hub_lat && newOpt.hub_lon) {
      bounds.push([newOpt.hub_lat, newOpt.hub_lon]);
      L.circleMarker([newOpt.hub_lat, newOpt.hub_lon], {
        radius: 10, color: '#f59e0b', fillColor: '#dc2626', fillOpacity: 0.95, weight: 3,
      }).bindTooltip(`<b>⚡ Vị trí đề xuất Cấy TBA mới ${newOpt.new_tba_sdm_kva} kVA</b><br>Tâm phụ tải gần cột ${newOpt.hub_pole}`, { permanent: false }).addTo(invState.mapLayers);
    }

    if (bounds.length) {
      setTimeout(() => {
        try {
          invState.map.invalidateSize();
          invState.map.fitBounds(bounds, { padding: [24, 24], maxZoom: 18 });
        } catch (_) {}
      }, 80);
    }
  }

  window.openInvTba360 = function (code) {
    if (typeof openDrawer !== 'function') return;
    const found = (typeof allTba !== 'undefined' && Array.isArray(allTba))
      ? allTba.find(x => x.ma_diem_do === code)
      : null;
    openDrawer(found?.he_thong || 'DSPM', code);
  };

  window.exportLvInvestmentExcel = async function () {
    const btn = document.getElementById('btnInvExport');
    if (btn) { btn.disabled = true; btn.textContent = '⏳ Đang tạo Excel...'; }
    try {
      const resp = await fetch('/api/investment/export-excel', { method: 'POST' });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'Quy_Hoach_DTXD_04kV_TuyAn.xlsx';
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (e) {
      alert('Lỗi xuất Excel ĐTXD: ' + e.message);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '📥 Xuất Excel Quy hoạch ĐTXD'; }
    }
  };
})();
