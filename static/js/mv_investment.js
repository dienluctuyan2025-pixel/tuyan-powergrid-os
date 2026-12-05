/* Tab 12: Quy hoạch & Giải tích Lưới Trung thế 22kV + Đối chiếu Khoảng trống ĐTXD 2028 */
(function () {
  const mvState = {
    data: null,
    selectedXt: null,
    feederDetail: null,
    map: null,
    mapLayers: null,
    gapTab: 'urgent',
  };
  window.mvInvState = mvState;

  function _esc(v) {
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function _fmt(n, d = 1) {
    if (n == null || isNaN(Number(n))) return '—';
    return Number(n).toLocaleString('vi-VN', { minimumFractionDigits: d, maximumFractionDigits: d });
  }

  window.loadMvInvestmentTab = async function () {
    if (mvState.data) {
      renderMvOverview();
      return;
    }
    const tbody = document.getElementById('mvFeederTbody');
    if (tbody) tbody.innerHTML = '<tr><td colspan="9" class="p-6 text-center text-slate-400">⏳ Đang tải kết quả Power Flow 10 xuất tuyến 22kV &amp; Đối chiếu ĐTXD 2028...</td></tr>';
    try {
      const resp = await fetch('/api/mv/screen');
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      mvState.data = await resp.json();
      renderMvOverview();
      const firstHeavy = (mvState.data.mv_screening?.feeders || []).slice().sort((a, b) => b.line_loss_kw - a.line_loss_kw)[0];
      if (firstHeavy) selectMvFeeder(firstHeavy.xt);
    } catch (e) {
      if (tbody) tbody.innerHTML = `<tr><td colspan="9" class="p-6 text-center text-rose-600 font-semibold">Lỗi tải dữ liệu 22kV: ${_esc(e.message)}</td></tr>`;
    }
  };

  function renderMvOverview() {
    const d = mvState.data;
    if (!d) return;
    const feeders = d.mv_screening?.feeders || [];
    const gap = d.lv_gap_analysis || {};
    const v19 = d.v19_summary || {};
    const totKm = feeders.reduce((a, b) => a + Number(b.len_km || 0), 0);
    const totTba = feeders.reduce((a, b) => a + Number(b.tba_count || 0), 0);
    const totLoss = feeders.reduce((a, b) => a + Number(b.line_loss_kw || 0), 0);
    const heavyCnt = feeders.filter(f => f.line_loss_kw >= 20).length;

    const setTxt = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
    setTxt('mvKpiFeeders', `${feeders.length} XT`);
    setTxt('mvKpiKm', `${_fmt(totKm, 1)} km`);
    setTxt('mvKpiTba', _fmt(totTba, 0));
    setTxt('mvKpiLossKw', `${_fmt(totLoss, 1)} kW`);
    setTxt('mvKpiHeavy', `${heavyCnt} XT`);
    setTxt('mvKpiMissing', `${gap.missing_urgent_2027_count ?? 0} / ${gap.missing_plan_2028_count ?? 0}`);

    const tbody = document.getElementById('mvFeederTbody');
    if (tbody) {
      tbody.innerHTML = feeders.map(f => {
        const isSel = f.xt === mvState.selectedXt;
        const isHeavy = f.line_loss_kw >= 20;
        const badge = isHeavy
          ? '<span class="px-2 py-0.5 rounded-full bg-rose-100 text-rose-700 text-[10px] font-bold">Trọng điểm TTĐN</span>'
          : '<span class="px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-700 text-[10px] font-bold">Ổn định (Non tải)</span>';
        return `<tr onclick="window.selectMvFeeder('${_esc(f.xt)}')" class="border-t border-slate-100 cursor-pointer hover:bg-blue-50/60 ${isSel ? 'bg-blue-50 ring-1 ring-inset ring-blue-300' : ''}">
          <td class="px-2.5 py-2 font-extrabold text-[#164397]">${_esc(f.xt)}</td>
          <td class="px-2 py-2 text-right num">${f.tba_count}</td>
          <td class="px-2 py-2 text-right num">${_fmt(f.len_km, 2)} km</td>
          <td class="px-2 py-2 text-right num font-semibold">${_fmt(f.p_peak_kw, 0)} kW</td>
          <td class="px-2 py-2 text-right num">${_fmt(f.max_i_a, 1)}A <span class="text-[10px] text-slate-400">(${_fmt(f.max_loading_pct, 1)}%)</span></td>
          <td class="px-2 py-2 text-right num">${_fmt(f.max_mv_vdrop_pct, 2)}%</td>
          <td class="px-2 py-2 text-right num font-bold ${isHeavy ? 'text-rose-600' : 'text-slate-700'}">${_fmt(f.line_loss_kw, 2)} kW</td>
          <td class="px-2 py-2 text-right num">${f.hot_spans_count}</td>
          <td class="px-2 py-2 text-center">${badge}</td>
        </tr>`;
      }).join('');
    }
    renderMvGapTable();
  }

  window.setMvGapTab = function (tab) {
    mvState.gapTab = tab;
    document.querySelectorAll('[data-mvgaptab]').forEach(btn => {
      const act = btn.dataset.mvgaptab === tab;
      btn.className = `px-3 py-1 rounded-lg text-xs font-bold cursor-pointer border ${act ? 'bg-[#164397] text-white border-[#164397]' : 'bg-white text-slate-700 border-slate-200'}`;
    });
    renderMvGapTable();
  };

  window.jumpToLvInvestmentStation = function (code) {
    switchTab('lv-investment');
    setTimeout(() => {
      if (typeof window.selectInvStation === 'function') window.selectInvStation(code);
    }, 150);
  };

  function renderMvGapTable() {
    const tbody = document.getElementById('mvGapTbody');
    if (!tbody || !mvState.data) return;
    const gap = mvState.data.lv_gap_analysis || {};
    const rows = mvState.gapTab === 'urgent' ? (gap.missing_urgent_top15 || [])
      : (mvState.gapTab === 'plan' ? (gap.missing_plan_top15 || []) : []);

    if (mvState.gapTab === 'mv20') {
      const mvItems = mvState.data.v19_summary?.mv_items_list || [];
      tbody.innerHTML = mvItems.map(m => `<tr class="border-t border-slate-100">
        <td class="px-2 py-1.5 font-bold text-[#164397]">${_esc(m.hm_code)}</td>
        <td class="px-2 py-1.5" colspan="4">${_esc(m.name)}</td>
        <td class="px-2 py-1.5">${_esc(m.location)}</td>
        <td class="px-2 py-1.5 text-center font-bold">${_esc(m.xt_hint || '—')}</td>
        <td class="px-2 py-1.5 text-center"><span class="px-2 py-0.5 rounded bg-blue-50 text-[#164397] text-[10px] font-bold">HM 22kV / Mới</span></td>
      </tr>`).join('') || '<tr><td colspan="8" class="p-4 text-center text-slate-400">Không có hạng mục.</td></tr>';
      return;
    }

    tbody.innerHTML = rows.map(s => `<tr class="border-t border-slate-100 hover:bg-slate-50">
      <td class="px-2 py-1.5 font-bold text-[#164397]">${_esc(s.ten_tba)}<div class="text-[10px] font-mono text-slate-400">${_esc(s.ma_diem_do)}</div></td>
      <td class="px-2 py-1.5 text-center font-bold">${_esc(s.xt)}</td>
      <td class="px-2 py-1.5 text-right num">${_fmt(s.sdm_kva, 0)} kVA</td>
      <td class="px-2 py-1.5 text-right num ${s.load_pct >= 80 ? 'text-amber-700 font-bold' : ''}">${_fmt(s.load_pct, 1)}%</td>
      <td class="px-2 py-1.5 text-right num ${s.max_radius_m > 600 ? 'text-rose-600 font-bold' : ''}">${_fmt(s.max_radius_m, 0)}m</td>
      <td class="px-2 py-1.5 text-right num ${s.max_vdrop_pct > 5 ? 'text-rose-600 font-bold' : ''}">${_fmt(s.max_vdrop_pct, 2)}%</td>
      <td class="px-2 py-1.5 text-center"><span class="px-2 py-0.5 rounded-full bg-rose-50 text-rose-700 text-[10px] font-bold">${_esc(s.recommended_action)}</span></td>
      <td class="px-2 py-1.5 text-right">
        <button type="button" onclick="window.jumpToLvInvestmentStation('${_esc(s.ma_diem_do)}')" class="px-2 py-1 rounded bg-[#164397] text-white text-[10px] font-bold cursor-pointer">Soi Tab 11</button>
      </td>
    </tr>`).join('') || '<tr><td colspan="8" class="p-4 text-center text-slate-400">Không có trạm bị sót.</td></tr>';
  }

  window.selectMvFeeder = async function (xt) {
    mvState.selectedXt = xt;
    renderMvOverview();
    const box = document.getElementById('mvFeederDetailBox');
    if (box) box.innerHTML = '<div class="p-4 text-center text-slate-400">⏳ Đang tải bản đồ &amp; thông số chi tiết 22kV...</div>';
    try {
      const resp = await fetch(`/api/mv/feeder/${encodeURIComponent(xt)}`);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      mvState.feederDetail = await resp.json();
      renderMvDetail();
      renderMvMap();
    } catch (e) {
      if (box) box.innerHTML = `<div class="p-4 text-rose-600 text-xs font-semibold">Lỗi tải ${xt}: ${_esc(e.message)}</div>`;
    }
  };

  function renderMvDetail() {
    const box = document.getElementById('mvFeederDetailBox');
    const fd = mvState.feederDetail;
    const scr = (mvState.data?.mv_screening?.feeders || []).find(x => x.xt === mvState.selectedXt);
    if (!box || !fd || !scr) return;
    const rec = scr.reconductor_proposal;
    const cap = scr.capacitor_proposal;
    const isHeavy = scr.line_loss_kw >= 20;
    const verdict = isHeavy
      ? `<b>⚡ Trọng điểm TTĐN 22kV:</b> Tuyến ${fd.xt} mang tải ~${_fmt(scr.p_peak_kw, 0)} kW, tổn thất ${_fmt(scr.line_loss_kw, 2)} kW. Ưu tiên <b>San tải liên thông 22kV (0 đồng)</b> sang các tuyến non tải kề bên (478TAN / 482TAN / 486TAN / 481AMY) và chỉ cải tạo đoạn dây trần cũ mất an toàn.`
      : `<b>✅ Tuyến 22kV vận hành ổn định:</b> Sụt áp chỉ ${_fmt(scr.max_mv_vdrop_pct, 2)}% (&lt;2%), tải dây ${_fmt(scr.max_loading_pct, 1)}%. Không cần đầu tư nâng dây 22kV; có thể nhận san tải từ các tuyến nặng tải.`;

    const spanRows = (fd.top_loss_spans || []).slice(0, 15).map(sp => `<tr class="border-t border-slate-100">
      <td class="px-1.5 py-1 font-mono">${_esc(sp.from)} → ${_esc(sp.to)}</td>
      <td class="px-1.5 py-1">${_esc(sp.wire)}</td>
      <td class="px-1.5 py-1 text-right num">${_fmt(sp.len_km * 1000, 0)}m</td>
      <td class="px-1.5 py-1 text-right num">${_fmt(sp.i_amp, 1)}A (${_fmt(sp.loading_pct, 1)}%)</td>
      <td class="px-1.5 py-1 text-right num font-bold text-rose-600">${_fmt(sp.loss_kw, 3)} kW</td>
    </tr>`).join('');

    box.innerHTML = `<div class="space-y-3">
      <div class="rounded-xl bg-amber-50 border border-amber-200 p-2.5 text-[11px] text-slate-800">${verdict}</div>
      <div class="grid grid-cols-1 sm:grid-cols-2 gap-2 text-[11px]">
        <div class="rounded-xl border border-slate-200 p-2.5 bg-slate-50">
          <div class="font-bold text-[#164397]">Nâng tiết diện đoạn dây nhỏ 22kV</div>
          ${rec ? `<div>Khối lượng: <b>${rec.km} km</b> (${rec.spans_count} đoạn) • TMĐT: <b>${_fmt(rec.capex_tr, 1)} Tr.đ</b></div><div>Giảm tổn thất: <b>${_fmt(rec.saved_kwh_yr, 0)} kWh/năm</b> • NPV: <b>${_fmt(rec.financial.npv_tr, 1)} Tr.đ</b></div>` : '<div class="text-slate-500">Không có đoạn dây nhỏ mang tải cao.</div>'}
        </div>
        <div class="rounded-xl border border-slate-200 p-2.5 bg-slate-50">
          <div class="font-bold text-[#164397]">Đặt Tụ bù 22kV tối ưu</div>
          ${cap ? `<div>Vị trí: <b>${_esc(cap.node)}</b> (${cap.kvar} kVAr) • TMĐT: <b>${_fmt(cap.capex_tr, 1)} Tr.đ</b></div><div>Giảm: <b>${_fmt(cap.saved_kw, 2)} kW</b> (${_fmt(cap.saved_kwh_yr, 0)} kWh/năm) • NPV: <b>${_fmt(cap.financial.npv_tr, 1)} Tr.đ</b></div>` : '<div class="text-slate-500">Tuyến đã bù đủ hoặc Q thấp.</div>'}
        </div>
      </div>
      <div class="max-h-[240px] overflow-y-auto rounded-xl border border-slate-200">
        <table class="w-full text-[10px] text-left">
          <thead class="bg-slate-50 text-slate-600 sticky top-0 uppercase">
            <tr><th class="px-1.5 py-1">Top đoạn tổn thất 22kV</th><th class="px-1.5 py-1">Dây</th><th class="px-1.5 py-1 text-right">Dài</th><th class="px-1.5 py-1 text-right">Dòng (Tải)</th><th class="px-1.5 py-1 text-right">Tổn thất</th></tr>
          </thead>
          <tbody>${spanRows}</tbody>
        </table>
      </div>
    </div>`;
  }

  function renderMvMap() {
    const mapEl = document.getElementById('mvMapContainer');
    const fd = mvState.feederDetail;
    if (!mapEl || !fd || typeof L === 'undefined') return;
    if (!mvState.map) {
      mvState.map = L.map(mapEl, { zoomControl: true }).setView([13.28, 109.22], 12);
      L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 19, attribution: '© OSM' }).addTo(mvState.map);
      mvState.mapLayers = L.layerGroup().addTo(mvState.map);
    }
    mvState.mapLayers.clearLayers();
    const bounds = [];
    (fd.map_segments || []).forEach(sg => {
      bounds.push([sg.lat1, sg.lon1], [sg.lat2, sg.lon2]);
      const col = sg.loss_kw_per_km >= 1.5 ? '#dc2626' : (sg.loss_kw_per_km >= 0.5 ? '#f59e0b' : '#164397');
      const wt = sg.loss_kw_per_km >= 1.5 ? 4.5 : 3;
      L.polyline([[sg.lat1, sg.lon1], [sg.lat2, sg.lon2]], { color: col, weight: wt, opacity: 0.9 })
        .bindTooltip(`${sg.from} → ${sg.to}<br>Dây: ${sg.wire} (${_fmt(sg.len_km * 1000, 0)}m)<br>I = ${sg.i_amp}A (${sg.loading_pct}%) • ΔP = ${sg.loss_kw} kW`)
        .addTo(mvState.mapLayers);
    });
    if (fd.source_lat && fd.source_lon) {
      bounds.push([fd.source_lat, fd.source_lon]);
      L.circleMarker([fd.source_lat, fd.source_lon], {
        radius: 8, color: '#ffffff', fillColor: '#dc2626', fillOpacity: 1, weight: 2.5,
      }).bindTooltip(`<b>⚡ Đầu nguồn 110kV: ${_esc(fd.source_bus)}</b>`).addTo(mvState.mapLayers);
    }
    if (bounds.length) {
      setTimeout(() => {
        try {
          mvState.map.invalidateSize();
          mvState.map.fitBounds(bounds, { padding: [20, 20], maxZoom: 15 });
        } catch (_) {}
      }, 80);
    }
  }

  window.exportMvExcel = async function () {
    const btn = document.getElementById('btnMvExport');
    if (btn) { btn.disabled = true; btn.textContent = '⏳ Đang xuất Excel...'; }
    try {
      const resp = await fetch('/api/mv/export-excel', { method: 'POST' });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'QuyHoach_22kV_Va_KhoangTrong_DTXD2028.xlsx';
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (e) {
      alert('Lỗi xuất Excel 22kV: ' + e.message);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '📥 Xuất Excel 22kV & Khoảng trống 2028'; }
    }
  };
})();
