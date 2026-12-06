/**
 * Tab 9: Dedicated LV (0.4 kV) Load Transfer, Feeder Topology & 2-Station Loss Optimization
 */

const lvTabState = {
  stations: [],
  code: '',
  mode: 'relief',
  radius: 1000,
  targetPct: 85,
  wire: 'ABC70',
  branchWire: 'ABC50',
  feederWires: {},
  simSpanWires: {},
  data: null,
  map: null,
  mapLayers: null,
  selectedCutIdx: 0,
  activeScenario: { type: 'single', index: 0 },
  selectedPole: null,
  rightView: 'map',
  mapLayer: 'feeder',
  mapPhase: 'before',
  rulerActive: false,
  rulerPts: [],
  connectMode: false,
  connectFirstPole: null,
  sciCharts: {},
  showLabels: false,
  showSpanLabels: false,
  showCustLoad: false,
  satellite: false,
  fullscreen: false,
  scenarioTierFilter: 'ALL',
  scenarioCutFilter: 'ALL',
  scenarioRepOnly: false,
  activeDominoIdx: -1,
  mapOverlayMode: null,
  quickFilter: 'all',
  scenarioSearch: '',
  scenarioDetailCache: {},
  detailSubTab: 'explain',
};

function _lvEsc(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function _lvNormSearch(str) {
  return String(str || '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/đ/g, 'd');
}

function setLvQuickFilter(mode) {
  lvTabState.quickFilter = mode || 'all';
  document.querySelectorAll('.lv-qfilter-btn').forEach(b => {
    const active = b.dataset.qf === lvTabState.quickFilter;
    b.className = `lv-qfilter-btn px-2 py-0.5 rounded-full text-[11px] font-bold cursor-pointer border ${active ? 'bg-[#164397] text-white border-[#164397]' : 'bg-white text-slate-700 border-slate-300 hover:bg-slate-100'}`;
  });
  filterLvStationDropdown(false);
}

function filterLvStationDropdown(autoRunSingle = true) {
  const sel = document.getElementById('lvTabStationSelect');
  const qEl = document.getElementById('lvTabStationSearch');
  if (!sel || !lvTabState.stations.length) return;
  const q = _lvNormSearch(qEl ? qEl.value.trim() : '');
  const qf = lvTabState.quickFilter || 'all';
  const baseList = lvTabState.stations.filter(s => {
    if (qf === 'over85') return Number(s.cur_pct || 0) > 85;
    if (qf === 'warn75') return Number(s.cur_pct || 0) >= 75 && Number(s.cur_pct || 0) <= 85;
    if (qf === 'doxa') return Number(s.doxa2_actual || 0) > 0;
    return true;
  });
  const list = q
    ? baseList.filter(s => _lvNormSearch(`${s.ten_tba} ${s.ma_diem_do} ${s.xt || ''}`).includes(q))
    : baseList;
  if (!list.length) {
    sel.innerHTML = '<option value="">-- Không tìm thấy trạm phù hợp --</option>';
    return;
  }
  const prevRenderedCode = sel.value;
  const hasCur = list.some(s => s.ma_diem_do === lvTabState.code);
  const needPlaceholder = Boolean(q && list.length > 1 && !hasCur);
  const optsHtml = list.map(s => {
    const tag = s.cur_pct >= 90 ? '🔴' : s.cur_pct >= 75 ? '🟠' : '🟢';
    const doxaTag = s.doxa2_actual > 0 ? ` • Doxa2: ${s.doxa2_actual}/${s.total_cust}` : (s.pole_count > 0 ? ` • ${s.pole_count} cột` : '');
    const selected = !needPlaceholder && (list.length === 1 || s.ma_diem_do === lvTabState.code);
    return `<option value="${_lvEsc(s.ma_diem_do)}" ${selected ? 'selected' : ''}>${tag} ${s.cur_pct}% | ${_lvEsc(s.ten_tba)} (${s.sdm} kVA${doxaTag})</option>`;
  }).join('');
  sel.innerHTML = (needPlaceholder ? `<option value="" selected>-- Chọn 1 trong ${list.length} trạm tìm thấy --</option>` : '') + optsHtml;

  if (autoRunSingle && q && list.length === 1 && list[0].ma_diem_do !== lvTabState.code) {
    clearTimeout(window._lvSearchAutoTimer);
    window._lvSearchAutoTimer = setTimeout(() => {
      if (sel.value === list[0].ma_diem_do && lvTabState.code !== list[0].ma_diem_do) {
        runLvTabAnalysis();
      }
    }, 180);
  } else if (list.length === 1 && sel.value && sel.value !== prevRenderedCode && autoRunSingle) {
    // Same guard if list narrowed to 1 item matching nothing previously selected
  }
}

function handleLvSearchKeydown(ev) {
  if (ev.key !== 'Enter') return;
  ev.preventDefault();
  const sel = document.getElementById('lvTabStationSelect');
  if (!sel) return;
  if (!sel.value && sel.options.length > 1) {
    sel.selectedIndex = 1;
  }
  if (sel.value) runLvTabAnalysis();
}

async function loadLvTransferTab(preselectCode = null, preselectMode = null, openStudio = false) {
  if (preselectCode) lvTabState.code = preselectCode;
  if (preselectMode) lvTabState.mode = preselectMode;
  if (typeof loadLvRepairQueue === 'function') loadLvRepairQueue();

  const sd = '';
  const ed = '';
  const sel = document.getElementById('lvTabStationSelect');
  const modeSel = document.getElementById('lvTabModeSelect');
  if (modeSel && preselectMode) modeSel.value = preselectMode;

  const dateKey = `${sd}|${ed}`;
  if (!lvTabState.stations.length || preselectCode || lvTabState._dateKey !== dateKey) {
    try {
      const res = await fetch(`/api/capacity/lv-stations?start_date=${encodeURIComponent(sd)}&end_date=${encodeURIComponent(ed)}`);
      if (res.ok) {
        const j = await res.json();
        lvTabState.stations = j.items || [];
        lvTabState._dateKey = dateKey;
      }
    } catch (_) { }
  }

  if (sel && lvTabState.stations.length) {
    if (!lvTabState.code) lvTabState.code = lvTabState.stations[0].ma_diem_do;
    filterLvStationDropdown();
  }

  if (lvTabState.code) {
    await runLvTabAnalysis();
    if (openStudio && typeof openLvRepairStudio === 'function') {
      openLvRepairStudio(lvTabState.code);
    }
  } else if (openStudio && typeof openLvRepairStudio === 'function') {
    openLvRepairStudio('');
  }
}

async function runLvTabAnalysis() {
  const sel = document.getElementById('lvTabStationSelect');
  if (sel && sel.value) lvTabState.code = sel.value;
  lvTabState.mode = document.getElementById('lvTabModeSelect')?.value || lvTabState.mode;
  lvTabState.radius = Number(document.getElementById('lvTabRadiusSelect')?.value || lvTabState.radius);
  lvTabState.targetPct = Number(document.getElementById('lvTabTargetSelect')?.value || lvTabState.targetPct);
  lvTabState.wire = document.getElementById('lvTabWireSelect')?.value || lvTabState.wire;
  lvTabState.branchWire = document.getElementById('lvTabBranchWireSelect')?.value || lvTabState.branchWire;

  const content = document.getElementById('lvTabContent');
  if (!lvTabState.code || !content) return;
  content.innerHTML = '<div class="bg-white rounded-xl border p-8 text-center text-slate-500 text-xs">⏳ Đang phân tích cấu trúc lộ, tải thực tế Doxa2 và tổn thất 2 trạm...</div>';

  const sd = '';
  const ed = '';
  try {
    const res = await fetch('/api/capacity/lv-transfer-plan', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ma_diem_do: lvTabState.code,
        mode: lvTabState.mode,
        radius_m: lvTabState.radius,
        target_load_pct: lvTabState.targetPct,
        wire_type: lvTabState.wire,
        branch_wire: lvTabState.branchWire,
        feeder_wires: lvTabState.feederWires,
        span_wires: Object.values(lvTabState.simSpanWires || {}),
        extra_topo_overrides_by_station: typeof _lvGetStudioOverridesForTransfer === 'function' ? _lvGetStudioOverridesForTransfer() : {},
        start_date: sd,
        end_date: ed,
      }),
    });
    const raw = await res.text();
    let d = null;
    try { d = JSON.parse(raw); } catch (_) { throw new Error(raw || 'Lỗi máy chủ'); }
    if (!res.ok) throw new Error(d.detail || 'Lỗi phân tích chuyển tải');
    lvTabState.data = d;
    renderLvTabContent();
  } catch (err) {
    content.innerHTML = `<div class="bg-white rounded-xl border p-8 text-center text-rose-600 text-xs">❌ ${_lvEsc(err.message || String(err))}</div>`;
  }
}

async function syncLvWithDoxa2Now() {
  const btn = document.getElementById('lvTabSyncDoxaBtn');
  const code = lvTabState.code;
  if (!code) return;
  const win = lvTabState.data?.analysis_window || {};
  const sd = win.start_date || '';
  const ed = win.end_date || '';
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Đang kéo TTHT + Doxa2...'; }
  try {
    const res = await fetch(`/api/capacity/lv-sync-doxa2/${encodeURIComponent(code)}?start_date=${encodeURIComponent(sd)}&end_date=${encodeURIComponent(ed)}`, { method: 'POST' });
    const raw = await res.text();
    let data = null;
    try { data = JSON.parse(raw); } catch (_) { throw new Error(raw || 'Lỗi đồng bộ'); }
    if (!res.ok) throw new Error(data.detail || 'Lỗi kéo dữ liệu Doxa2');
    const revMsg = data.reversed_cti_count > 0 ? `\n• ⚠️ Cảnh báo tụt chỉ số / ngược cực tính CTI: ${data.reversed_cti_count} KH` : '';
    const nbSynced = (data.neighbors_synced || []).length;
    const nbMsg = nbSynced > 0 ? `\n• Đã tự kéo Doxa2 + ΔU đo xa cho ${nbSynced} Trạm lân cận (${data.neighbors_synced.map(n => n.ma_diem_do).join(', ')})` : '';
    alert(`✅ Đã đồng bộ xong trạm ${code}!\n• Số cột TTHT: ${data.pole_count}\n• Khách hàng có đo đếm thực tế Doxa2: ${data.actual_doxa2_count} / ${data.customer_count} KH (${data.start_date} → ${data.end_date})${nbMsg}${revMsg}`);
    lvTabState.stations = [];
    await loadLvTransferTab(code, lvTabState.mode);
  } catch (err) {
    alert('❌ ' + (err.message || err));
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '🔄 Kéo Topo TTHT + Đo đếm KH Doxa2'; }
  }
}

function _getLvActiveScenario(d) {
  if (!d) return null;
  const sc = lvTabState.activeScenario || { type: 'ranked', index: 0 };
  if (sc.type === 'ranked' && (d.all_scenarios || [])[sc.index]) {
    const r = d.all_scenarios[sc.index];
    const cuts = r.cuts || [];
    const cutLbl = cuts.map(c => c.so_cot).join(' + ');
    return {
      type: 'ranked',
      index: sc.index,
      rank: r.rank,
      priority_tier: r.priority_tier,
      priority_label: r.priority_label,
      verdict: r.verdict,
      explanation: r.explanation,
      label: `#${r.rank} (${r.cut_count} điểm cắt: ${cutLbl}) — ${r.priority_label}`,
      cuts,
      transfer_kva: r.transfer_kva,
      transfer_cust: r.transfer_cust,
      a_before_pct: r.a_before_pct,
      a_after_pct: r.a_after_pct,
      loss_a_before_kw: r.loss_a_before_kw,
      loss_a_after_kw: r.loss_a_after_kw,
      vdrop_a_before_pct: r.vdrop_a_before_pct ?? 0,
      vdrop_a_after_pct: r.vdrop_a_after_pct ?? 0,
      loss_b_before_kw: r.loss_b_before_kw ?? 0,
      loss_b_after_kw: r.loss_b_after_kw ?? 0,
      loss_b_delta_kw: r.loss_b_delta_kw ?? 0,
      mba_cu_saved_kw: r.mba_cu_saved_kw ?? 0,
      total_loss_before_kw: r.total_loss_before_kw ?? r.loss_a_before_kw,
      total_loss_after_kw: r.total_loss_after_kw ?? r.loss_a_after_kw,
      loss_saved_kw: r.loss_saved_kw,
      loss_saved_kwh_year: r.loss_saved_kwh_year,
      station_breakdown: r.station_breakdown || [],
    };
  }
  if (sc.type === 'multi' && d.multi_station_plan && (d.multi_station_plan.cuts || []).length) {
    const m = d.multi_station_plan;
    return {
      type: 'multi',
      index: 0,
      label: `Phương án Đa nhánh (${m.cut_count} điểm cắt → ${m.station_count} trạm nhận)`,
      cuts: m.cuts,
      transfer_kva: m.transfer_kva,
      transfer_cust: m.transfer_cust,
      a_before_pct: m.a_before_pct,
      a_after_pct: m.a_after_pct,
      loss_a_before_kw: m.loss_a_before_kw,
      loss_a_after_kw: m.loss_a_after_kw,
      vdrop_a_before_pct: m.vdrop_a_before_pct ?? 0,
      vdrop_a_after_pct: m.vdrop_a_after_pct ?? 0,
      loss_b_before_kw: m.loss_b_before_kw ?? 0,
      loss_b_after_kw: m.loss_b_after_kw ?? 0,
      loss_b_delta_kw: m.loss_b_delta_kw ?? 0,
      mba_cu_saved_kw: m.mba_cu_saved_kw ?? 0,
      total_loss_before_kw: m.total_loss_before_kw ?? m.loss_a_before_kw,
      total_loss_after_kw: m.total_loss_after_kw ?? m.loss_a_after_kw,
      loss_saved_kw: m.loss_saved_kw,
      loss_saved_kwh_year: m.loss_saved_kwh_year,
      station_breakdown: m.station_breakdown || [],
    };
  }
  if (sc.type === 'combo' && (d.combo_options || [])[sc.index]) {
    const cb = d.combo_options[sc.index];
    const cuts = cb.cuts || [cb.cut_1, cb.cut_2].filter(Boolean);
    return {
      type: 'combo',
      index: sc.index,
      label: `Tổ hợp 2 Điểm cắt (Cột ${cb.cut_1.so_cot} + Cột ${cb.cut_2.so_cot})`,
      cuts,
      transfer_kva: cb.transfer_kva,
      transfer_cust: cb.transfer_cust,
      a_before_pct: cb.a_before_pct,
      a_after_pct: cb.a_after_pct,
      loss_a_before_kw: cb.loss_a_before_kw ?? cuts[0]?.loss_a_before_kw ?? d.total_loss_before_kw ?? 0,
      loss_a_after_kw: cb.loss_a_after_kw ?? 0,
      vdrop_a_before_pct: cb.vdrop_a_before_pct ?? cuts[0]?.vdrop_a_before_pct ?? 0,
      vdrop_a_after_pct: cb.vdrop_a_after_pct ?? 0,
      loss_b_before_kw: cb.loss_b_before_kw ?? cuts[0]?.loss_b_before_kw ?? 0,
      loss_b_after_kw: cb.loss_b_after_kw ?? 0,
      loss_b_delta_kw: cb.loss_b_delta_kw ?? 0,
      mba_cu_saved_kw: cb.mba_cu_saved_kw ?? 0,
      total_loss_before_kw: cb.total_loss_before_kw ?? 0,
      total_loss_after_kw: cb.total_loss_after_kw ?? 0,
      loss_saved_kw: cb.loss_saved_kw,
      loss_saved_kwh_year: cb.loss_saved_kwh_year,
      station_breakdown: cb.station_breakdown || [],
    };
  }
  const cuts = d.cut_options || [];
  const idx = (sc.type === 'single' && cuts[sc.index]) ? sc.index : 0;
  const c = cuts[idx];
  if (!c) return null;
  return {
    type: 'single',
    index: idx,
    label: `1 Điểm cắt tối ưu (Cột ${c.so_cot})`,
    cuts: [c],
    transfer_kva: c.transfer_kva,
    transfer_cust: c.transfer_cust,
    a_before_pct: c.a_before_pct,
    a_after_pct: c.a_after_pct,
    loss_a_before_kw: c.loss_a_before_kw,
    loss_a_after_kw: c.loss_a_after_kw,
    vdrop_a_before_pct: c.vdrop_a_before_pct ?? 0,
    vdrop_a_after_pct: c.vdrop_a_after_pct ?? 0,
    loss_b_before_kw: c.loss_b_before_kw,
    loss_b_after_kw: c.loss_b_after_kw,
    loss_b_delta_kw: Number((c.loss_b_after_kw - c.loss_b_before_kw).toFixed(3)),
    mba_cu_saved_kw: c.mba_cu_saved_kw ?? 0,
    total_loss_before_kw: c.total_loss_before_kw,
    total_loss_after_kw: c.total_loss_after_kw,
    loss_saved_kw: c.loss_saved_kw,
    loss_saved_kwh_year: c.loss_saved_kwh_year,
    station_breakdown: c.station_breakdown || [],
  };
}

function renderLvTabContent(preserveScenario = false) {
  const d = lvTabState.data;
  const content = document.getElementById('lvTabContent');
  if (!d || !content) return;
  const st = d.station;
  if (!preserveScenario) {
    lvTabState.scenarioDetailCache = {};
    lvTabState.detailSubTab = 'explain';
    lvTabState.activeDominoIdx = -1;
    if ((d.all_scenarios || []).length) {
      lvTabState.activeScenario = { type: 'ranked', index: 0 };
    } else {
      const rec = d.recommended_scenario || { type: 'single', index: 0 };
      lvTabState.activeScenario = rec.type === 'none'
        ? { type: 'single', index: 0 }
        : { type: rec.type || 'single', index: rec.index || 0 };
    }
  }
  const activeSc = _getLvActiveScenario(d);
  lvTabState.selectedCutIdx = lvTabState.activeScenario.type === 'single' ? lvTabState.activeScenario.index : -1;
  lvTabState.selectedPole = (activeSc && activeSc.cuts && activeSc.cuts[0]) ? activeSc.cuts[0].so_cot : null;

  const srcBadge = d.data_source === 'doxa2_actual'
    ? `<span class="px-2 py-0.5 rounded-full bg-emerald-100 border border-emerald-300 text-emerald-800 font-bold">✅ Dữ liệu thực tế Doxa2: ${d.doxa2_actual_count}/${d.total_cust_count} KH (${d.kwh_period_total} kWh)</span>`
    : d.has_lv_topology
      ? `<span class="px-2 py-0.5 rounded-full bg-amber-100 border border-amber-300 text-amber-900 font-bold">⚠️ Đang ước lượng theo loại KH (Chưa kéo Doxa2)</span>`
      : `<span class="px-2 py-0.5 rounded-full bg-rose-100 border border-rose-200 text-rose-700 font-bold">Chưa có Topo Cột Hạ thế</span>`;

  const feedersHtml = d.has_lv_topology && d.feeders.length ? `
    <div class="grid grid-cols-2 gap-2">
      ${d.feeders.map(f => {
    const fw = lvTabState.feederWires[f.feeder] || f.wire_type || d.wire_type;
    const wSrc = f.wire_source || 'Mặc định';
    const srcCol = f.wire_tier === 1 ? 'bg-blue-100 text-blue-800 border-blue-200'
      : f.wire_tier === 2 ? 'bg-emerald-100 text-emerald-800 border-emerald-200'
        : f.wire_tier === 3 ? 'bg-amber-100 text-amber-800 border-amber-200'
          : 'bg-orange-100 text-orange-800 border-orange-200';
    return `
        <div class="border border-slate-200 rounded-xl p-2.5 bg-slate-50">
          <div class="flex items-center justify-between gap-1">
            <span class="font-bold text-[#164397] text-xs">${_lvEsc(f.feeder_label || ('Lộ ' + f.feeder))}</span>
            <div class="flex items-center gap-1">
              ${f.feeder !== 'TBA_TU' ? `<select onchange="setLvFeederWire('${_lvEsc(f.feeder)}', this.value)" class="px-1 py-0.5 rounded border border-slate-300 bg-white text-[10px] font-semibold" title="Chọn dây trục cho lộ này">
                ${['ABC95_95', 'ABC95_70', 'ABC95_50', 'ABC120', 'ABC95', 'ABC70', 'ABC50', 'AV-120', 'AV-95', 'AV-70', 'AV-50'].map(w => `<option value="${w}" ${fw === w ? 'selected' : ''}>${w}</option>`).join('')}
              </select>` : ''}
              <span class="text-[10px] text-slate-500">${f.pole_count} cột</span>
            </div>
          </div>
          <div class="text-sm font-extrabold text-slate-900 num mt-0.5">${f.allocated_kva} kVA <span class="text-xs font-semibold text-sky-700">(${f.pct_of_station}%)</span></div>
          <div class="text-[10px] text-slate-600">${f.cust_count} KH (1P: ${f.cust_1p}, 3P: ${f.cust_3p}, SXKD: ${f.cust_sxkd})</div>
          ${f.feeder !== 'TBA_TU' ? `<div class="text-[10px] mt-0.5 flex flex-wrap gap-2"><span>ΔU max: <b class="${f.max_vdrop_pct > 10 ? 'text-rose-700' : (f.max_vdrop_pct > 5 ? 'text-amber-700' : 'text-emerald-700')}">${f.max_vdrop_pct ?? 0}%</b></span><span>I đầu: <b class="${f.loading_pct > 100 ? 'text-rose-700' : 'text-slate-800'}">${f.i_head_a ?? 0}A (${f.loading_pct ?? 0}%)</b></span></div>` : ''}
          <div class="flex flex-wrap items-center justify-between gap-1 mt-1">
            <span class="text-[10px] text-slate-500">Tổn thất lộ: <b>${f.loss_kw} kW</b></span>
            ${f.feeder !== 'TBA_TU' ? `<span class="px-1.5 py-0.5 rounded border text-[9px] font-semibold ${srcCol}">${_lvEsc(wSrc)}</span>` : ''}
          </div>
        </div>`;
  }).join('')}
    </div>` : '<div class="p-4 text-center text-slate-500 text-xs bg-amber-50 border border-amber-200 rounded-xl">Bấm <b>🔄 Kéo Topo TTHT + Đo đếm KH Doxa2</b> để lấy cấu trúc từng lộ và sản lượng thực tế từng khách hàng.</div>';

  const ms = d.multi_station_plan;
  const multiHtml = ms && (ms.cuts || []).length >= 2 ? `
    <div class="bg-white rounded-xl border-2 border-[#164397] shadow-sm overflow-hidden">
      <div class="bg-[#164397] text-white px-4 py-2.5 text-xs flex flex-wrap items-center justify-between gap-2">
        <span class="font-bold">🌐 Phương án San tải Tổng hợp Đa nhánh / Đa trạm (${ms.cut_count} điểm cắt → ${ms.station_count} trạm nhận)</span>
        <div class="flex items-center gap-3 flex-wrap">
          <span>Tổng chuyển: <b>${ms.transfer_kva} kVA</b> (${ms.transfer_cust} KH) • Trạm A: <b>${ms.a_before_pct}% → ${ms.a_after_pct}%</b> • Tổn thất (TTĐN năm): <b class="${ms.loss_saved_kw >= 0 ? 'text-emerald-300' : 'text-amber-300'}">${ms.loss_saved_kw >= 0 ? `Giảm ${ms.loss_saved_kw} kW` : `Tăng +${Math.abs(ms.loss_saved_kw)} kW`}</b></span>
          <button type="button" onclick="showMultiStationOnMap()" class="px-2.5 py-1 rounded bg-amber-400 hover:bg-amber-300 text-slate-900 font-bold text-[11px] cursor-pointer" data-tip="Hiển thị phương án chuyển đa điểm cắt / đa trạm nhận lên bản đồ GIS.">🗺️ Vẽ toàn bộ lên Bản đồ</button>
        </div>
      </div>
      <div class="overflow-x-auto">
        <table class="w-full text-xs">
          <thead class="bg-slate-50 text-slate-600 border-b">
            <tr><th class="p-2 text-left">Điểm cắt</th><th class="p-2 text-left">Đóng lèo ranh giới</th><th class="p-2 text-left">Trạm nhận</th><th class="p-2 text-right">Tải chuyển</th><th class="p-2 text-right">Tải B cộng dồn (Trước→Sau)</th></tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            ${ms.cuts.map((mc, i) => `
              <tr>
                <td class="p-2 font-bold text-[#164397]">#${i + 1} Cắt ${_lvEsc(mc.so_cot)} (Lộ ${_lvEsc(mc.feeder)})</td>
                <td class="p-2 text-emerald-700 font-semibold">${_lvEsc(mc.tie_pole_a)} ↔ ${_lvEsc(mc.tie_pole_b || mc.target_name)} (${mc.distance_m} m)</td>
                <td class="p-2 font-bold">${_lvEsc(mc.target_name)}</td>
                <td class="p-2 text-right num font-bold">${mc.transfer_kva} kVA (${mc.transfer_cust} KH)</td>
                <td class="p-2 text-right num">${mc.cum_b_before_pct ?? mc.b_before_pct}% → <b class="text-emerald-700">${mc.cum_b_after_pct ?? mc.b_after_pct}%</b></td>
              </tr>`).join('')}
          </tbody>
        </table>
      </div>
    </div>` : '';

  const combos = d.combo_options || [];
  const isComboRec = (d.recommended_scenario?.type === 'combo');
  const combosHtml = combos.length ? `
    <div class="bg-white rounded-xl border border-indigo-200 shadow-sm overflow-hidden">
      <div class="bg-indigo-50 px-4 py-2.5 font-bold text-indigo-900 border-b text-xs flex flex-wrap items-center justify-between gap-2">
        <span>🧩 Tổ hợp 2 Điểm cắt Phối hợp (Bấm vào dòng để xem Bản đồ &amp; Báo cáo đồng bộ)</span>
        <span class="text-[11px] font-normal text-indigo-700">${isComboRec ? '⭐ Khuyến nghị tối ưu (Giảm tải tốt &amp; giảm tổn thất)' : 'Áp dụng khi 1 điểm cắt đơn lẻ chưa đủ tải chuyển'}</span>
      </div>
      <div class="overflow-x-auto">
        <table class="w-full text-xs">
          <thead class="bg-slate-50 text-slate-600 border-b">
            <tr>
              <th class="p-2 text-left">Điểm cắt 1</th>
              <th class="p-2 text-left">Điểm cắt 2</th>
              <th class="p-2 text-right">Tổng chuyển</th>
              <th class="p-2 text-center">Trạm A (Trước→Sau)</th>
              <th class="p-2 text-right">Hiệu quả Tổn thất (TTĐN năm)</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            ${combos.map((cb, idx) => {
    const isAct = lvTabState.activeScenario?.type === 'combo' && lvTabState.activeScenario?.index === idx;
    const isRecRow = d.recommended_scenario?.type === 'combo' && d.recommended_scenario?.index === idx;
    return `
              <tr id="lvComboRow_${idx}" onclick="selectLvScenario('combo', ${idx})" class="cursor-pointer hover:bg-indigo-50/40 ${isAct ? 'bg-indigo-50 ring-2 ring-inset ring-indigo-500' : ''}">
                <td class="p-2"><b>Cột ${_lvEsc(cb.cut_1.so_cot)}</b> (Lộ ${_lvEsc(cb.cut_1.feeder)}) ${isRecRow ? '<span class="ml-1 px-1.5 py-0.5 rounded bg-amber-100 text-amber-900 text-[9px] font-bold">⭐ Khuyến nghị</span>' : ''}<div class="text-[10px] text-slate-500">→ ${_lvEsc(cb.cut_1.target_name)} (${cb.cut_1.transfer_kva} kVA)</div></td>
                <td class="p-2"><b>Cột ${_lvEsc(cb.cut_2.so_cot)}</b> (Lộ ${_lvEsc(cb.cut_2.feeder)})<div class="text-[10px] text-slate-500">→ ${_lvEsc(cb.cut_2.target_name)} (${cb.cut_2.transfer_kva} kVA)</div></td>
                <td class="p-2 text-right num font-bold">${cb.transfer_kva} kVA<div class="text-[10px] font-normal text-slate-500">${cb.transfer_cust} KH</div></td>
                <td class="p-2 text-center num"><span class="text-rose-600">${cb.a_before_pct}%</span> → <b class="text-emerald-700">${cb.a_after_pct}%</b></td>
                <td class="p-2 text-right num font-bold ${cb.loss_saved_kw >= 0 ? 'text-emerald-700' : 'text-amber-700'}">${cb.loss_saved_kw >= 0 ? `Giảm ${cb.loss_saved_kw} kW` : `+${Math.abs(cb.loss_saved_kw)} kW`}<div class="text-[10px] font-semibold">${cb.loss_saved_kwh_year.toLocaleString('vi-VN')} kWh/năm</div></td>
              </tr>`;
  }).join('')}
          </tbody>
        </table>
      </div>
    </div>` : '';

  const cuts = d.cut_options || [];
  const cutsHtml = cuts.length ? `
    <div class="bg-white rounded-xl border border-emerald-200 shadow-sm overflow-hidden">
      <div class="bg-emerald-50 px-4 py-2.5 font-bold text-emerald-900 border-b text-xs flex flex-wrap items-center justify-between gap-2">
        <span>✂️ Bảng Điểm Cắt Lèo 1 Điểm Tối ưu (Bấm vào dòng để xem sơ đồ &amp; danh sách KH)</span>
        <span class="text-[11px] font-normal">Dây: <b>${(d.feeders || []).filter(f => f.feeder !== 'TBA_TU').map(f => `${_lvEsc(f.feeder)}:${_lvEsc(f.wire_type)}`).join(' | ') || _lvEsc(d.wire_type)}</b> • cosφ: <b>${d.cosphi_a ?? 0.95}</b> • Auto-Scale k<sub>p</sub>: <b>${d.auto_scale_kp ?? 1.0}</b>${(d.tie_switches || []).length ? ` • 🔗 ${d.tie_switches.length} Tie-Switch` : ''}${d.island_count > 0 ? ` • <span class="text-amber-700 font-semibold">⚠️ ${d.island_count} cột ốc đảo</span>` : ''}</span>
      </div>
      <div class="overflow-x-auto">
        <table class="w-full text-xs">
          <thead class="bg-slate-50 text-slate-600 border-b">
            <tr>
              <th class="p-2.5 text-left">Điểm cắt &amp; Cột phía sau</th>
              <th class="p-2.5 text-left">Trạm nhận tải</th>
              <th class="p-2.5 text-right">Tải chuyển</th>
              <th class="p-2.5 text-center">Trạm A (Trước→Sau)</th>
              <th class="p-2.5 text-center">Trạm B (Trước→Sau)</th>
              <th class="p-2.5 text-right">Tổn thất 2 Trạm (Trước → Sau)</th>
              <th class="p-2.5 text-right">Thao tác</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            ${cuts.map((c, idx) => {
    const dsLabel = (c.downstream_poles || []).slice(0, 4).join(' → ') + ((c.downstream_poles || []).length > 4 ? ` ... (+${c.downstream_poles.length - 4} cột)` : '');
    const activeRow = (lvTabState.activeScenario?.type === 'single' && idx === lvTabState.activeScenario?.index) ? 'bg-amber-50/70 ring-1 ring-inset ring-amber-300' : '';
    return `<tr id="lvCutRow_${idx}" onclick="selectLvCutOption(${idx})" class="hover:bg-emerald-50/40 cursor-pointer ${activeRow}">
                <td class="p-2.5">
                  <div class="font-bold text-[#164397]">✂️ Cột ${_lvEsc(c.so_cot)} <span class="text-[11px] font-semibold text-slate-600">(Lộ ${_lvEsc(c.feeder)})</span>${c.is_shared_pole_cut ? ` <span class="px-1.5 py-0.5 rounded bg-purple-100 border border-purple-300 text-purple-800 text-[9px] font-bold">🔀 Cắt trọn cụm (${_lvEsc((c.shared_cut_feeders || []).join('+'))})</span>` : ''}</div>
                  <div class="text-[10px] text-slate-500">Chuyển ${c.downstream_count} cột: ${_lvEsc(dsLabel)}</div>
                </td>
                <td class="p-2.5">
                  <div class="font-bold text-slate-800">${_lvEsc(c.target_name)}</div>
                  <div class="text-[10px] text-emerald-700 font-semibold">${c.is_pole_tie ? `🔗 Đóng lèo: ${_lvEsc(c.tie_pole_a)} ↔ ${_lvEsc(c.tie_pole_b)} (${c.distance_m} m)` : `📍 Cách trạm ${c.distance_m} m`} ${c.is_confirmed_tie ? '• ✅ Đã liên thông' : ''}${(c.b_imbalance_pct && c.b_imbalance_pct > 20 && c.b_lightest_phase) ? ` • <span class="text-amber-700">⚡ Pha ${_lvEsc(c.b_lightest_phase)}</span>` : ''}</div>
                </td>
                <td class="p-2.5 text-right num font-bold">${c.transfer_kva} kVA<div class="text-[10px] font-normal text-slate-500">${c.transfer_cust} KH</div></td>
                <td class="p-2.5 text-center num"><span class="text-rose-600 font-semibold">${c.a_before_pct}%</span> → <b class="${c.a_after_pct <= 80 ? 'text-emerald-700' : 'text-amber-700'}">${c.a_after_pct}%</b></td>
                <td class="p-2.5 text-center num">${c.b_before_pct}% → <b class="${c.b_after_pct > 85 ? 'text-amber-700' : 'text-emerald-700'}">${c.b_after_pct}%</b></td>
                <td class="p-2.5 text-right num">
                  <div>${c.total_loss_before_kw} → <b>${c.total_loss_after_kw} kW</b></div>
                  <div class="text-[10px] font-bold ${c.loss_saved_kw >= 0 ? 'text-emerald-700' : 'text-amber-700'}">${c.loss_saved_kw >= 0 ? `Giảm ${c.loss_saved_kw} kW (-${c.loss_saved_pct}%)` : `Tăng +${Math.abs(c.loss_saved_kw)} kW`} • ΔU: ${c.tie_vdrop_pct}%</div>
                  ${c.loss_saved_kwh_year !== undefined ? `<div class="text-[10px] ${c.loss_saved_kwh_year >= 0 ? 'text-emerald-800 font-semibold' : 'text-amber-700'}">${c.loss_saved_kwh_year >= 0 ? 'Tiết kiệm' : 'Tăng'}: ${Math.abs(c.loss_saved_kwh_year).toLocaleString('vi-VN')} kWh/năm</div>` : ''}
                </td>
                <td class="p-2.5 text-right whitespace-nowrap space-x-1" onclick="event.stopPropagation()">
                  ${c.pole_lat && c.pole_lon ? `<a href="https://www.google.com/maps?q=${c.pole_lat},${c.pole_lon}" target="_blank" class="px-2 py-1 rounded bg-sky-50 border border-sky-200 text-sky-800 text-[10px] font-semibold">🗺️ Cột</a>` : ''}
                  <button type="button" onclick="saveLvTabAdjacency('${_lvEsc(st.ma_diem_do)}', '${_lvEsc(c.target_code)}', ${c.distance_m})" class="px-2 py-1 rounded bg-slate-100 hover:bg-slate-200 text-[10px] font-semibold cursor-pointer" data-tip="Lưu hoặc xác nhận cặp cột giáp ranh thực tế giữa hai TBA để ưu tiên ghép cầu nối.">🔗 Lưu</button>
                  <button type="button" onclick="copyLvTabZalo('${_lvEsc(c.so_cot)}', '${_lvEsc(c.feeder)}', '${_lvEsc(c.target_name)}', ${c.transfer_kva}, ${c.a_after_pct}, ${c.b_after_pct}, ${c.loss_saved_kw})" class="px-2 py-1 rounded bg-[#0068FF] text-white text-[10px] font-semibold cursor-pointer" data-tip="Chép nhanh phiếu thao tác cắt chuyển nhánh này để gửi Zalo cho nhóm công tác hiện trường.">💬 Zalo</button>
                </td>
              </tr>`;
  }).join('')}
          </tbody>
        </table>
      </div>
    </div>` : '';

  const allocHtml = `
    <div class="bg-white rounded-xl border border-blue-200 shadow-sm overflow-hidden">
      <div class="bg-blue-50 px-4 py-2.5 font-bold text-[#164397] border-b text-xs flex flex-wrap items-center justify-between gap-2">
        <span>${d.mode === 'emergency_100' ? '🚨 Phân bổ Khôi phục 100% Sự cố (Đa trạm)' : '⚖️ Phân bổ San tải theo Trạm Lân cận'}</span>
        <span>${d.mode === 'emergency_100' ? 'Khôi phục:' : 'Đáp ứng:'} <b class="${d.restored_pct >= 100 ? 'text-emerald-700' : 'text-rose-600'}">${d.restored_pct}%</b> (${d.transferred_kva} / ${d.needed_kva} kVA${d.unserved_kva > 0 ? ` • Thiếu ${d.unserved_kva} kVA` : ''})</span>
      </div>
      ${(d.allocations || []).length ? `
        <table class="w-full text-xs">
          <thead class="bg-slate-50 text-slate-600 border-b">
            <tr><th class="p-2 text-left">Lộ</th><th class="p-2 text-left">Trạm nhận</th><th class="p-2 text-right">Cách</th><th class="p-2 text-right">Nhận hộ</th><th class="p-2 text-center">Tải trạm nhận (Trước→Sau)</th><th class="p-2 text-right">Maps</th></tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            ${d.allocations.map(al => `
              <tr>
                <td class="p-2 font-semibold">${_lvEsc(al.feeder)}</td>
                <td class="p-2 font-bold">${_lvEsc(al.target_name)}</td>
                <td class="p-2 text-right num text-sky-700">${al.distance_m !== null ? `${al.distance_m} m` : '—'}</td>
                <td class="p-2 text-right num font-bold">${al.allocated_kva} kVA</td>
                <td class="p-2 text-center num">${al.b_before_pct}% → <b class="text-emerald-700">${al.b_after_pct}%</b></td>
                <td class="p-2 text-right">${al.lat && al.lon ? `<a href="https://www.google.com/maps?q=${al.lat},${al.lon}" target="_blank" class="px-2 py-0.5 rounded bg-sky-50 border border-sky-200 text-sky-800 text-[10px] font-semibold">🗺️</a>` : ''}</td>
              </tr>`).join('')}
          </tbody>
        </table>` : '<div class="p-4 text-center text-slate-500 text-xs">Không có trạm lân cận đủ dung lượng dự phòng trong bán kính này.</div>'}
    </div>`;

  content.innerHTML = `
    <div class="bg-white rounded-xl border border-slate-200 p-4 shadow-sm flex flex-wrap items-center justify-between gap-3">
      <div class="space-y-1">
        <div class="flex items-center gap-2 flex-wrap">
          <span class="text-base font-extrabold text-[#164397]">${_lvEsc(st.ten_tba)} (${_lvEsc(st.ma_diem_do)}) — ${st.sdm} kVA</span>
          ${srcBadge}
          ${st.is_one_day_spike ? `<span class="px-2 py-0.5 rounded-full bg-amber-100 border border-amber-400 text-amber-900 font-bold text-[11px]">⚠️ Đỉnh đột biến 1 ngày (${st.cur_kva} vs P95 ${st.typical_kva} kVA)</span>` : ''}
        </div>
        ${(d.internal_rebalance_options || []).length ? `<div class="mt-1 px-2.5 py-1.5 rounded-lg bg-sky-50 border border-sky-200 text-[11px] text-sky-900">💡 <b>Gợi ý chuyển lộ nội bộ cùng trạm:</b> ${(d.internal_rebalance_options || []).slice(0, 2).map(o => `Cắt <b>${_lvEsc(o.cut_pole)}</b> (Lộ ${o.from_feeder} → Lộ ${o.to_feeder}, ${o.transfer_kva} kVA, đóng lèo ${o.tie_pole_a}↔${o.tie_pole_b} dài ${o.distance_m}m)`).join(' • ')}</div>` : ''}
        <div class="text-xs text-slate-600">${d.analysis_window?.start_date ? `<span class="px-1.5 py-0.5 rounded bg-slate-100 border border-slate-200 font-semibold text-slate-700 mr-1.5">📅 Kỳ chuẩn: ${_lvEsc(d.analysis_window.start_date)} → ${_lvEsc(d.analysis_window.end_date)}${d.analysis_window.post_change_cutoff ? ` (🆕 sau thay đổi ${_lvEsc(d.analysis_window.post_change_cutoff)})` : ''}</span>` : ''}Tải đỉnh (MAX): <b class="text-rose-600">${st.cur_kva} kVA (${st.cur_pct}%)</b>${st.typical_kva ? ` • Đỉnh P95: <b class="text-[#164397]">${st.typical_kva} kVA (${st.typical_pct}%)</b>` : ''} • Cần chuyển: <b>${d.needed_kva} kVA</b> • Tổn thất lưới A: <b>${d.total_loss_before_kw ?? 0} kW</b>${d.loss_band ? ` <span class="text-amber-700 font-semibold">(Biên độ: ${d.loss_band.min_kw}–${d.loss_band.max_kw} kW)</span>` : ''} • Sụt áp max (MBA+dây): <b>${d.max_vdrop_before_pct ?? 0}%</b> • k<sub>kcb</sub>: <b>${d.k_kcb_a ?? 1.0}</b> • Trạm lân cận: <b>${(d.neighbors || []).length}</b></div>
        ${d.energy_closure && d.energy_closure.tba_kwh > 0 ? (d.energy_closure.cust_kwh > 0 ? `<div class="text-[11px] ${d.energy_closure.is_reliable ? 'text-emerald-700' : 'text-rose-700 font-bold'}">${d.energy_closure.is_reliable ? '✅' : '🚨'} Kiểm toán đo đếm Doxa2 (${d.energy_closure.days} ngày): A<sub>TBA</sub> = ${Number(d.energy_closure.tba_kwh).toLocaleString('vi-VN')} kWh • ∑A<sub>KH thực</sub> = ${Number(d.energy_closure.cust_kwh).toLocaleString('vi-VN')} kWh (Khép kín: <b>${d.energy_closure.closure_pct}%</b>${d.energy_closure.is_reliable ? '' : ` — CẢNH BÁO: Thiếu/lệch ${Math.abs(d.energy_closure.gap_kwh).toLocaleString('vi-VN')} kWh chưa định vị lên lưới!`})</div>` : `<div class="text-[11px] text-amber-700 font-semibold">⚠️ Trạm này chưa kéo sản lượng Doxa2 từng công tơ (0% thực đo) — ΔU đang mô phỏng theo phân bổ tải ước lượng; hãy bấm <b>🔄 Kéo Topo TTHT + Đo đếm KH Doxa2</b> để lấy số thực tế.</div>`) : ''}
      </div>
      <div class="flex flex-wrap items-center gap-2">
        ${d.has_lv_topology ? `<button type="button" onclick="if(typeof openLvRepairStudio==='function') openLvRepairStudio('${_lvEsc(st.ma_diem_do)}'); else openLvTopologyOverrideModal();" data-tip="Mở Repair Studio toàn màn hình (Map 60% ↔ SLD 40%, Soi ΔU đo xa, Auto-Spiderfy, Lưu/Rollback)." class="px-3 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-extrabold cursor-pointer shadow-sm">🎯 Repair Studio 0.4kV</button>` : ''}
        ${d.has_lv_topology ? `<button id="lvOpenWireEditorBtn" type="button" onclick="openLvWireEditorModal()" data-tip="Mở bảng chỉnh sửa tiết diện dây dẫn (ABC50/70/95, 2 mạch...) cho từng khoảng cột hoặc cả nhánh của trạm nguồn &amp; các trạm lân cận, rồi tính lại Power Flow ngay." class="px-3 py-2 rounded-lg bg-[#164397] hover:bg-blue-900 text-white text-xs font-bold cursor-pointer">🛠️ Chỉnh dây từng đoạn / nhánh</button>` : ''}
        <button id="lvTabSyncDoxaBtn" type="button" onclick="syncLvWithDoxa2Now()" data-tip="Kéo mới toàn bộ sơ đồ cột &amp; danh sách KH từ TTHT, đồng thời kéo sản lượng kWh từng công tơ KH + sụt áp đo xa ΔU từ Doxa2 trong 30 ngày cho trạm này và tối đa 3 trạm lân cận (≤1.000m)." class="px-3.5 py-2 rounded-lg bg-amber-600 hover:bg-amber-700 text-white text-xs font-bold cursor-pointer">🔄 Kéo Topo TTHT + Đo đếm KH Doxa2</button>
      </div>
    </div>

    ${(() => {
      const anoms = d.topology_anomalies || [];
      const ov = d.topology_override || {};
      const hasOv = Boolean(ov.root_pole || (ov.pole_feeders && Object.keys(ov.pole_feeders).length) || (ov.connect_edges && ov.connect_edges.length));
      const realWarns = anoms.filter(a => a.severity === 'warning');
      const topoWarns = realWarns.filter(a => !String(a.code || '').startsWith('WIRE_'));
      const wireWarns = realWarns.filter(a => String(a.code || '').startsWith('WIRE_'));
      const infoNotes = anoms.filter(a => a.severity !== 'warning');
      const bridges = d.disconnected_bridges || [];
      if (!realWarns.length && !infoNotes.length && !hasOv) return '';
      const renderAnomLi = (a) => {
        const icon = a.severity === 'warning' ? '⚠️' : 'ℹ️';
        return `<li>${icon} <b>${_lvEsc(a.title)}:</b> <span class="opacity-90">${_lvEsc(a.detail)}</span></li>`;
      };
      if (!realWarns.length) {
        return `<div id="lvTopoAuditBanner" class="rounded-xl border border-emerald-300 bg-emerald-50/90 px-3.5 py-2.5 text-emerald-950 shadow-sm">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-2 text-xs font-bold">
              <span>${hasOv ? '✅ Đã xác nhận sơ đồ TTHT' : '🟢 Sơ đồ cột & đường dây hợp lệ'}</span>
              ${infoNotes.length ? `<details class="inline-block font-normal"><summary class="cursor-pointer text-[11px] text-slate-600 hover:text-slate-900 select-none">ℹ️ ${infoNotes.length} ghi chú tham khảo ▾</summary><ul class="mt-2 space-y-1 text-[11px] text-slate-700 list-none pl-1">${infoNotes.map(renderAnomLi).join('')}</ul></details>` : ''}
            </div>
            <div class="flex items-center gap-1.5">
              ${d.has_lv_topology ? `<button type="button" onclick="if(typeof openLvRepairStudio==='function') openLvRepairStudio('${_lvEsc(st.ma_diem_do)}')" class="px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-[11px] font-bold cursor-pointer">🎯 Mở Repair Studio</button>` : ''}
              ${d.has_lv_topology ? `<button type="button" onclick="openLvWireEditorModal()" class="px-2.5 py-1 rounded-lg bg-white hover:bg-slate-100 border border-slate-300 text-slate-700 text-[11px] font-bold cursor-pointer">🔌 Chỉnh dây</button>` : ''}
              <button type="button" onclick="openLvTopologyOverrideModal()" class="px-2.5 py-1 rounded-lg bg-white hover:bg-slate-100 border border-slate-300 text-slate-700 text-[11px] font-bold cursor-pointer">🛠️ Sửa sơ đồ</button>
            </div>
          </div>
        </div>`;
      }
      const boxCls = topoWarns.length ? 'bg-amber-50 border-amber-400 text-amber-950' : 'bg-sky-50 border-sky-300 text-slate-900';
      const titleParts = [];
      if (topoWarns.length) titleParts.push(`${topoWarns.length} lỗi sơ đồ`);
      if (wireWarns.length) titleParts.push(`${wireWarns.length} lưu ý dây`);
      return `<div id="lvTopoAuditBanner" class="rounded-xl border-2 ${boxCls} p-3 shadow-sm space-y-2">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="text-xs font-extrabold">⚠️ Cần kiểm tra: ${_lvEsc(titleParts.join(' • '))}</div>
          <div class="flex items-center gap-1.5 flex-wrap">
            ${d.has_lv_topology ? `<button type="button" onclick="if(typeof openLvRepairStudio==='function') openLvRepairStudio('${_lvEsc(st.ma_diem_do)}')" class="px-3 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-[11px] font-extrabold cursor-pointer shadow-sm">🎯 Mở Repair Studio</button>` : ''}
            ${d.has_lv_topology ? `<button type="button" onclick="openLvWireEditorModal()" class="px-2.5 py-1 rounded-lg bg-amber-600 hover:bg-amber-700 text-white text-[11px] font-bold cursor-pointer">🔌 Chỉnh dây</button>` : ''}
            <button type="button" onclick="openLvTopologyOverrideModal()" class="px-3 py-1 rounded-lg bg-[#164397] hover:bg-[#103274] text-white text-[11px] font-bold cursor-pointer">🛠️ Sửa sơ đồ</button>
          </div>
        </div>
        ${bridges.length ? `<div class="flex flex-wrap items-center gap-1.5"><span class="text-[11px] font-bold text-rose-800">Nối nhanh đoạn đứt:</span>${bridges.slice(0, 3).map((b, bi) => `<button type="button" onclick="quickConnectLvBridge(${bi})" class="px-2.5 py-1 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-[11px] font-bold cursor-pointer shadow-sm">⚡ Nối ${_lvEsc(b.label || `${b.from} ↔ ${b.to}`)}</button>`).join('')}</div>` : ''}
        <ul class="space-y-1 text-[11px] list-none pl-1">${realWarns.map(renderAnomLi).join('')}</ul>
        ${infoNotes.length ? `<details class="pt-0.5"><summary class="cursor-pointer text-[11px] font-semibold text-slate-600 hover:text-slate-900 select-none">ℹ️ Xem thêm ${infoNotes.length} ghi chú kỹ thuật (máy đã tự xử lý) ▾</summary><ul class="mt-1.5 space-y-1 text-[11px] text-slate-700 list-none pl-1">${infoNotes.map(renderAnomLi).join('')}</ul></details>` : ''}
      </div>`;
    })()}

    <div id="lvRightPanel" class="w-full bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden flex flex-col">
      <div class="bg-slate-50 px-3 py-2 border-b flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-1.5 flex-wrap">
          <button id="lvViewMapBtn" type="button" onclick="switchLvRightView('map')" data-tip="Hiển thị bản đồ GIS thực tế tọa độ GPS từng cột, đường dây các lộ, trạm lân cận và vị trí đóng lèo/cầu nối." class="px-2.5 py-1 rounded text-xs font-bold cursor-pointer ${lvTabState.rightView === 'map' ? 'bg-[#164397] text-white' : 'bg-white border border-slate-200 text-slate-700'}">🗺️ Bản đồ Đường dây GIS</button>
          <button id="lvViewTreeBtn" type="button" onclick="switchLvRightView('tree')" data-tip="Hiển thị sơ đồ cây phân nhánh hình tia từng lộ từ MBA ra các cột ngọn kèm tải kVA, số KH và độ sụt áp tại từng nút." class="px-2.5 py-1 rounded text-xs font-bold cursor-pointer ${lvTabState.rightView === 'tree' ? 'bg-[#164397] text-white' : 'bg-white border border-slate-200 text-slate-700'}">🌿 Cây Sơ đồ Đơn tuyến</button>
        </div>
        <div class="flex items-center gap-1.5 flex-wrap">
          <button id="lvToggleLabelsBtn" type="button" onclick="toggleLvMapLabels()" data-tip="Bật/tắt hiển thị tên số cột thường trực trên bản đồ cho cả trạm nguồn và trạm lân cận." class="px-2 py-1 rounded text-[11px] font-semibold cursor-pointer ${lvTabState.showLabels ? 'bg-sky-100 border border-sky-300 text-sky-900' : 'bg-white border border-slate-200 text-slate-600'}">🏷️ Nhãn cột</button>
          <button id="lvToggleSpanLabelsBtn" type="button" onclick="toggleLvSpanLabels()" data-tip="Bật/tắt hiển thị chủng loại dây dẫn &amp; chiều dài (m) trực tiếp trên từng khoảng cột." class="px-2 py-1 rounded text-[11px] font-semibold cursor-pointer ${lvTabState.showSpanLabels ? 'bg-amber-100 border border-amber-300 text-amber-900' : 'bg-white border border-slate-200 text-slate-600'}">🧵 Nhãn dây</button>
          <button id="lvToggleCustLoadBtn" type="button" onclick="toggleLvCustLoad()" data-tip="Bật/tắt hiển thị số khách hàng và tải kVA tại từng cột ngay trên bản đồ (hoặc bấm vào từng cột để xem danh sách từng hộ KH)." class="px-2 py-1 rounded text-[11px] font-semibold cursor-pointer ${lvTabState.showCustLoad ? 'bg-emerald-100 border border-emerald-300 text-emerald-900' : 'bg-white border border-slate-200 text-slate-600'}">👥 KH &amp; Tải</button>
          <button id="lvToggleSatBtn" type="button" onclick="toggleLvMapSatellite()" data-tip="Chuyển nền bản đồ giữa Bản đồ đường phố OpenStreetMap và Ảnh vệ tinh Google Satellite." class="px-2 py-1 rounded text-[11px] font-semibold cursor-pointer ${lvTabState.satellite ? 'bg-emerald-100 border border-emerald-300 text-emerald-900' : 'bg-white border border-slate-200 text-slate-600'}">🛰️ Vệ tinh</button>
          <button id="lvFullscreenBtn" type="button" onclick="toggleLvFullscreen()" data-tip="Phóng to toàn màn hình khung bản đồ/sơ đồ cây để dễ thao tác và chỉnh dây." class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-900 text-white text-[11px] font-bold cursor-pointer">⛶ Toàn màn hình</button>
        </div>
      </div>
      <div class="bg-white px-3 py-1.5 border-b flex flex-wrap items-center justify-between gap-2 text-[11px]">
        <div class="flex items-center gap-1 flex-wrap">
          <span class="font-bold text-slate-500 mr-1">Lớp GIS:</span>
          <button id="lvLayerBtn_feeder" type="button" onclick="setLvMapLayer('feeder')" data-tip="Tô màu đường dây theo từng xuất tuyến hạ thế (Lộ A xanh dương, Lộ B xanh lá, Lộ C đỏ) và tô cam nhánh đang cắt chuyển." class="px-2 py-0.5 rounded font-semibold cursor-pointer ${lvTabState.mapLayer === 'feeder' ? 'bg-blue-600 text-white' : 'bg-slate-100 text-slate-700 hover:bg-slate-200'}">🎨 Theo Lộ</button>
          <button id="lvLayerBtn_loading" type="button" onclick="setLvMapLayer('loading')" data-tip="Bản đồ nhiệt mức mang tải dòng điện trên từng khoảng dây (%I / Iđm): Xanh &lt;50%, Vàng 50–80%, Cam 80–100%, Đỏ &gt;100% quá tải." class="px-2 py-0.5 rounded font-semibold cursor-pointer ${lvTabState.mapLayer === 'loading' ? 'bg-rose-600 text-white' : 'bg-slate-100 text-slate-700 hover:bg-slate-200'}">🔥 Nhiệt Tải dây (%I/Iđm)</button>
          <button id="lvLayerBtn_vdrop" type="button" onclick="setLvMapLayer('vdrop')" data-tip="Bản đồ nhiệt độ sụt áp tích lũy từ MBA đến từng cột (ΔU%): Xanh &lt;3%, Vàng 3–5%, Cam 5–8%, Đỏ &gt;8% sụt áp sâu." class="px-2 py-0.5 rounded font-semibold cursor-pointer ${lvTabState.mapLayer === 'vdrop' ? 'bg-amber-600 text-white' : 'bg-slate-100 text-slate-700 hover:bg-slate-200'}">📉 Nhiệt Sụt áp (ΔU%)</button>
        </div>
        <div class="flex items-center gap-1.5 flex-wrap">
          <div class="inline-flex rounded border border-slate-300 overflow-hidden">
            <button id="lvPhaseBtn_before" type="button" onclick="setLvMapPhase('before')" data-tip="Xem trạng thái lưới hiện trạng TRƯỚC khi thực hiện cắt chuyển san tải." class="px-2 py-0.5 font-semibold cursor-pointer ${lvTabState.mapPhase === 'before' ? 'bg-slate-800 text-white' : 'bg-white text-slate-700'}">Trước</button>
            <button id="lvPhaseBtn_after" type="button" onclick="setLvMapPhase('after')" data-tip="Xem mô phỏng trạng thái lưới SAU khi đã cắt mở lèo và đóng cầu nối sang trạm nhận." class="px-2 py-0.5 font-semibold cursor-pointer ${lvTabState.mapPhase === 'after' ? 'bg-emerald-600 text-white' : 'bg-white text-slate-700'}">Sau san tải</button>
          </div>
          <button id="lvConnectModeBtn" type="button" onclick="toggleLvConnectMode()" data-tip="Bấm liên tiếp 2 cột ngay trên bản đồ để nối thẳng đoạn bị đứt mạch mà không cần tìm tên cột trong danh sách." class="px-2 py-0.5 rounded font-semibold cursor-pointer ${lvTabState.connectMode ? 'bg-rose-600 text-white shadow' : 'bg-slate-100 border border-slate-300 text-slate-700 hover:bg-slate-200'}">🔗 Nối 2 cột</button>
          <button id="lvRulerBtn" type="button" onclick="toggleLvMapRuler()" data-tip="Bấm thước đo khoảng cách tự động bắt dính vào các cột trên bản đồ (bấm liên tiếp nhiều cột để đo tổng chiều dài dây kéo mới)." class="px-2 py-0.5 rounded font-semibold cursor-pointer ${lvTabState.rulerActive ? 'bg-purple-600 text-white' : 'bg-slate-100 border border-slate-300 text-slate-700'}">📏 Đo khoảng cách</button>
          <button type="button" onclick="resetLvMapView()" data-tip="Đưa góc nhìn bản đồ quay về lại toàn cảnh trạm nguồn và toàn bộ các cột." class="px-2 py-0.5 rounded font-semibold cursor-pointer bg-slate-100 border border-slate-300 text-slate-700 hover:bg-slate-200">🎯 Về tâm</button>
        </div>
      </div>
      <div id="lvMapWrap" class="relative w-full h-[620px] ${lvTabState.rightView === 'map' ? '' : 'hidden'}">
        <div id="lvLeafletMap" class="w-full h-full bg-slate-100 flex items-center justify-center text-xs text-slate-500">Đang dựng bản đồ...</div>
        <div id="lvConnectHint" class="${lvTabState.connectMode ? '' : 'hidden'} absolute top-2 left-1/2 -translate-x-1/2 z-[600] bg-rose-700 text-white text-xs font-bold px-3.5 py-1.5 rounded-full shadow-lg flex items-center gap-2">
          <span id="lvConnectHintTxt">${lvTabState.connectFirstPole ? `🔗 Đã chọn cột <b>${_lvEsc(lvTabState.connectFirstPole)}</b> ➔ Bấm vào Cột thứ 2 trên bản đồ để nối` : '🔗 Chế độ Nối dây: Bấm vào Cột thứ 1 trên bản đồ'}</span>
          <button type="button" onclick="toggleLvConnectMode()" class="px-1.5 py-0.5 rounded bg-white/20 hover:bg-white/30 text-[10px] cursor-pointer">Hủy</button>
        </div>
        <div id="lvMapWireBadge" class="hidden md:flex flex-wrap items-center gap-1.5 absolute top-2 right-2 z-[500] bg-white/95 backdrop-blur-sm border border-slate-300 rounded-lg px-2.5 py-1 text-[10px] shadow-md pointer-events-none"></div>
        <div id="lvMapLegend" class="absolute bottom-2 left-2 z-[500] bg-white/95 backdrop-blur-sm border border-slate-300 rounded-lg px-2.5 py-1.5 text-[10px] shadow-md space-y-0.5 pointer-events-none"></div>
      </div>
      <div id="lvTopoTreeBox" class="w-full h-[620px] overflow-y-auto p-3 space-y-3 ${lvTabState.rightView === 'tree' ? '' : 'hidden'}"></div>
    </div>

    <div class="grid grid-cols-1 lg:grid-cols-12 gap-4">
      <div class="lg:col-span-6 space-y-3">
        ${feedersHtml}
        ${allocHtml}
      </div>
      <div class="lg:col-span-6">
        <div id="lvBranchInspector"></div>
      </div>
    </div>

    ${d.data_gate && !d.data_gate.is_ready ? `
      <div class="rounded-xl border-2 border-rose-500 bg-rose-50 px-4 py-3 text-xs text-rose-950 shadow-sm flex flex-wrap items-center justify-between gap-3">
        <div class="space-y-0.5">
          <div class="font-extrabold text-sm text-rose-800">⛔ CHƯA ĐỦ DỮ LIỆU THẬT TỪ TTHT / DOXA2 — TẠM KHÓA KẾT QUẢ PHÂN TÍCH</div>
          <div>${_lvEsc(d.data_gate.reason || 'Thiếu dữ liệu thực đo Doxa2 hoặc TTHT.')}</div>
          <div class="text-[11px] text-rose-700 font-semibold">Theo nguyên tắc không suy diễn số liệu: hệ thống chỉ mở khóa kết quả tính toán &amp; đề xuất đầu tư sau khi kéo đủ dữ liệu thật từ Doxa2 + TTHT.</div>
        </div>
        <button type="button" onclick="syncLvWithDoxa2Now()" class="px-4 py-2 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-xs font-extrabold cursor-pointer shadow">🔄 Kéo ngay Dữ liệu Thật TTHT + Doxa2</button>
      </div>` : ''}

    ${(d.data_gate && !d.data_gate.is_ready) ? '' : (() => {
      const rec = d.recommended_scenario || {};
      if (!rec.reason) return '';
      if (rec.should_transfer === false || rec.type === 'none') {
        return `<div class="rounded-xl border-2 border-rose-400 bg-rose-50 px-4 py-3 text-xs text-rose-900 font-bold shadow-sm">🛑 ${_lvEsc(rec.reason)}</div>`;
      }
      if (rec.reason.includes('CẢNH BÁO') || rec.reason.includes('tăng')) {
        return `<div class="rounded-xl border-2 border-amber-400 bg-amber-50 px-4 py-2.5 text-xs text-amber-900 font-bold shadow-sm">⚠️ ${_lvEsc(rec.reason)}</div>`;
      }
      return `<div class="rounded-xl border border-emerald-300 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-900 font-semibold shadow-sm">✅ Khuyến nghị phương án: <b>${_lvEsc(rec.reason)}</b></div>`;
    })()}

    ${(d.unmapped_ttht_neighbors || []).length ? `
      <div class="rounded-xl border border-amber-300 bg-amber-50 px-4 py-2.5 text-xs text-amber-900 space-y-1.5">
        <div class="font-bold">⚠️ Phát hiện ${d.unmapped_ttht_neighbors.length} TBA trên bản đồ TTHT nằm trong bán kính nhưng chưa ghép mã Doxa2:</div>
        <div class="flex flex-wrap gap-2">
          ${d.unmapped_ttht_neighbors.slice(0, 6).map(u => `
            <div class="inline-flex items-center gap-1.5 bg-white border border-amber-300 rounded-lg px-2 py-1">
              <span><b>${_lvEsc(u.ttht_ten_tram)}</b> (${u.distance_m}m)</span>
              <button type="button" onclick="promptBindTthtStation('${_lvEsc(u.ttht_ma_tram)}','${_lvEsc(u.ttht_ten_tram)}')" class="px-1.5 py-0.5 rounded bg-amber-500 hover:bg-amber-600 text-white font-bold text-[10px] cursor-pointer" data-tip="Ghép mã trạm trên bản đồ TTHT vào đúng mã điểm đo Doxa2 trong Master.">🔗 Ghép mã TBA</button>
            </div>`).join('')}
        </div>
      </div>` : ''}

    ${(() => {
      const ep = d.emergency_plan;
      if (d.mode !== 'emergency_100' || !ep) return '';
      const fullOk = !!ep.is_full_restoration;
      const unPoles = ep.unserved_poles || [];
      return `
        <div class="rounded-xl border-2 ${fullOk ? 'border-emerald-400 bg-emerald-50/40' : 'border-rose-400 bg-rose-50/40'} shadow-sm overflow-hidden">
          <div class="px-4 py-2.5 ${fullOk ? 'bg-emerald-800' : 'bg-rose-800'} text-white flex flex-wrap items-center justify-between gap-2">
            <div class="font-bold text-xs">🚨 ĐIỀU HÀNH KHẨN CẤP HỎNG HẲN MBA — ĐẢM BẢO CẤP ĐIỆN 100% KHÁCH HÀNG (NGƯỠNG LÂN CẬN ${ep.neighbor_emergency_limit_pct ?? 95}%)</div>
            <span class="px-2 py-0.5 rounded ${fullOk ? 'bg-emerald-500 text-slate-950' : 'bg-amber-400 text-slate-950'} font-bold text-[10px]">${fullOk ? '✅ Lân cận gánh 100% KH' : `⚡ Lân cận ${ep.restored_pct}% + MBA tạm ${ep.temp_mba_kva || '?'} kVA cho ${ep.unserved_kva} kVA còn lại (100% có điện)`}</span>
          </div>
          <div class="p-3.5 space-y-3 text-xs">
            <div class="grid grid-cols-2 md:grid-cols-4 gap-2">
              <div class="rounded-lg bg-white border border-slate-200 p-2.5">
                <div class="text-[10px] text-slate-500">Khôi phục qua lân cận</div>
                <div class="text-sm font-extrabold ${fullOk ? 'text-emerald-700' : 'text-amber-700'}">${ep.restored_pct}% (${ep.served_kva} kVA)</div>
                <div class="text-[10px] text-slate-500">${ep.served_cust} KH được cấp ngược</div>
              </div>
              <div class="rounded-lg bg-white border border-slate-200 p-2.5">
                <div class="text-[10px] text-slate-500">Phần còn lại cần MBA tạm cấp</div>
                <div class="text-sm font-extrabold ${ep.unserved_kva > 0.5 ? 'text-rose-700' : 'text-emerald-700'}">${ep.unserved_kva} kVA (${ep.unserved_cust} KH)</div>
                <div class="text-[10px] text-slate-500">${ep.unserved_3p_cust ? `Gồm ${ep.unserved_3p_cust} KH 3 pha` : `${ep.unserved_pole_count} cột có tải`} • Không sa thải</div>
              </div>
              <div class="rounded-lg bg-white border border-slate-200 p-2.5">
                <div class="text-[10px] text-slate-500">Lắp tạm MBA nhỏ hơn</div>
                <div class="text-sm font-extrabold text-[#164397]">${ep.temp_mba_kva ? `MBA ≥ ${ep.temp_mba_kva} kVA` : 'Không cần (0 kVA)'}</div>
                <div class="text-[10px] text-slate-500">${ep.temp_mba_kva ? `Mượn/hoán đổi từ TBA non tải (lưới còn lại ΔU ${ep.residual_vdrop_pct ?? 0}% • ΔP ${ep.residual_grid_loss_kw ?? 0} kW)` : 'Lân cận gánh 100%'}</div>
              </div>
              <div class="rounded-lg bg-white border border-slate-200 p-2.5">
                <div class="text-[10px] text-slate-500">Khả năng cấp 100% qua lân cận</div>
                <div class="text-sm font-extrabold text-slate-800">${ep.full_supply_hours >= 24 ? 'Đủ 24/24 giờ' : `${ep.full_supply_hours}/24 giờ (P95: ${ep.p95_restored_pct ?? ep.restored_pct}%)`}</div>
                <div class="text-[10px] text-slate-500">${ep.priority_unserved_cust ? `Trong phần còn lại có ${ep.priority_unserved_cust} KH ưu tiên (⭐)` : 'Cấp đủ 100% qua MBA tạm'}</div>
              </div>
            </div>
            <div class="rounded-lg bg-white border border-slate-200 p-2.5 space-y-1 text-[11px]">
              <div class="font-bold text-slate-800">📋 Trình tự Thao tác Cô lập MBA hỏng &amp; Cứu hộ:</div>
              ${ep.accuracy_audit ? `<div class="p-2 rounded bg-slate-50 border border-slate-200 text-slate-700">🎯 <b>Độ tin cậy số liệu:</b> ${_lvEsc(ep.accuracy_audit)}</div>` : ''}
              ${ep.bottleneck_reason ? `<div class="p-2 rounded bg-amber-50 border border-amber-300 text-amber-950 font-semibold">🔍 <b>Chẩn đoán nghẽn cổ chai:</b> ${_lvEsc(ep.bottleneck_reason)}</div>` : ''}
              ${(ep.isolation_steps || []).map(s => `<div>• ${_lvEsc(s)}</div>`).join('')}
            </div>
            ${(ep.vt12_24h_schedule || []).length ? `
              <div class="rounded-lg bg-white border border-slate-200 p-2.5 space-y-1.5 text-[11px]">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <span class="font-bold text-slate-800">🕒 Khả năng Cấp điện 24h theo Phụ tải Thực tế (VT-12):</span>
                  <span class="px-2 py-0.5 rounded ${ep.full_supply_hours >= 24 ? 'bg-emerald-100 text-emerald-800' : 'bg-sky-100 text-sky-900'} font-bold text-[10px]">Cấp đủ 100%: ${ep.full_supply_hours}/24 giờ${ep.p95_restored_pct && ep.p95_restored_pct > ep.restored_pct ? ` • Ở đỉnh P95 thường ngày cứu được ${ep.p95_restored_pct}%` : ''}</span>
                </div>
                <div class="grid grid-cols-2 md:grid-cols-6 gap-1.5">
                  ${(ep.vt12_24h_schedule || []).map(sl => `
                    <div class="rounded border px-2 py-1 ${sl.is_full ? 'bg-emerald-50 border-emerald-200 text-emerald-900' : 'bg-amber-50 border-amber-300 text-amber-950'}">
                      <div class="font-bold text-[10px] truncate" title="${_lvEsc(sl.slot)}">${_lvEsc(sl.slot)}</div>
                      <div class="text-[10px]">Tải: <b>${sl.load_kva} kVA</b></div>
                      <div class="text-[10px] font-bold">${sl.is_full ? '✅ Đủ 100%' : `⚠️ Thiếu ${sl.deficit_kva} kVA`}</div>
                    </div>`).join('')}
                </div>
              </div>` : ''}
            ${(ep.spare_mba_candidates || []).length ? `
              <div class="rounded-lg bg-white border border-emerald-300 overflow-hidden text-[11px]">
                <div class="bg-emerald-50 px-3 py-1.5 font-bold text-emerald-950 border-b border-emerald-200">📦 Ưu tiên 1 — Lấy MBA nhỏ từ Kho Dự phòng (<code>warehouse_spare_mba</code>) lắp vào ${_lvEsc(st.ten_tba)} (không đụng trạm đang vận hành):</div>
                <div class="overflow-x-auto">
                  <table class="w-full text-[11px]">
                    <thead class="bg-slate-50 text-slate-600 border-b">
                      <tr>
                        <th class="p-1.5 text-left">MBA trong Kho</th>
                        <th class="p-1.5 text-center">Tồn kho</th>
                        <th class="p-1.5 text-right">Tải trên ${_lvEsc(st.ten_tba)} (MAX / P95)</th>
                        <th class="p-1.5 text-right">Tổng ΔU / ΔP</th>
                        <th class="p-1.5 text-center">Thao tác đồng bộ Tab 7/8</th>
                      </tr>
                    </thead>
                    <tbody class="divide-y divide-slate-100">
                      ${(ep.spare_mba_candidates || []).map(sp => `
                        <tr>
                          <td class="p-1.5 font-bold text-emerald-900">MBA ${sp.sdm} kVA (${_lvEsc(sp.phase_type)}) ${sp.note ? `<span class="text-[10px] font-normal text-slate-500">• ${_lvEsc(sp.note)}</span>` : ''}</td>
                          <td class="p-1.5 text-center font-bold">${sp.qty} máy</td>
                          <td class="p-1.5 text-right num"><b>${sp.a_after_pct_max}%</b> / ${sp.a_after_pct_p95}% (${sp.a_after_kva_max} kVA)</td>
                          <td class="p-1.5 text-right num">${sp.total_vdrop_pct}% / ${sp.total_loss_kw} kW</td>
                          <td class="p-1.5 text-center"><button type="button" onclick="openCapExecuteModal({mode:'direct',execType:'spare_mba',oldMbaDamaged:true,codeA:'${_lvEsc(st.ma_diem_do)}',nameA:'${_lvEsc(st.ten_tba)}',oldSdmA:${Number(st.sdm || 0)},newSdmA:${sp.sdm},note:'Sự cố hỏng MBA ${Number(st.sdm || 0)} kVA — lắp máy kho ${sp.sdm} kVA (máy cũ hỏng không nhập kho)',summaryTitle:'Sự cố Bước 3: Lắp máy kho ${sp.sdm} kVA vào ${_lvEsc(st.ten_tba)}'})" class="px-2 py-0.5 rounded bg-emerald-600 hover:bg-emerald-700 text-white text-[10px] font-bold cursor-pointer">🔗 Thực thi Kho (Tab 7/8)</button></td>
                        </tr>`).join('')}
                    </tbody>
                  </table>
                </div>
              </div>` : ''}
            ${(ep.donor_mba_candidates || []).length ? `
              <div class="rounded-lg bg-white border border-indigo-200 overflow-hidden text-[11px]">
                <div class="bg-indigo-50 px-3 py-1.5 font-bold text-indigo-950 border-b border-indigo-200">🔄 Tính toán chi tiết Bước 3 — Mượn / Hoán đổi MBA tạm (≥ ${ep.temp_mba_kva} kVA) từ Trạm non tải (đã lọc trùng TĐC, 30 ngày &amp; cùng pha):</div>
                <div class="overflow-x-auto">
                  <table class="w-full text-[11px]">
                    <thead class="bg-slate-50 text-slate-600 border-b">
                      <tr>
                        <th class="p-1.5 text-left">Trạm cho mượn MBA</th>
                        <th class="p-1.5 text-right">S<sub>đm</sub> / Tải gốc</th>
                        <th class="p-1.5 text-left">Giải phóng máy tại trạm cho mượn</th>
                        <th class="p-1.5 text-right">Tải trên ${_lvEsc(st.ten_tba)} (MAX / P95)</th>
                        <th class="p-1.5 text-right">Tổng ΔU / ΔP</th>
                        <th class="p-1.5 text-center">Thực thi đồng bộ</th>
                      </tr>
                    </thead>
                    <tbody class="divide-y divide-slate-100">
                      ${(ep.donor_mba_candidates || []).map((dm, i) => `
                        <tr class="${i === 0 ? 'bg-emerald-50/40 font-semibold' : ''}">
                          <td class="p-1.5">${i === 0 ? '🥇 ' : ''}${_lvEsc(dm.ten_tba)} <span class="text-[10px] text-slate-500">(${dm.distance_km != null ? `cách ${dm.distance_km} km` : _lvEsc(dm.ma_diem_do)})</span></td>
                          <td class="p-1.5 text-right num">${dm.sdm} kVA (${dm.cur_pct}% = ${dm.cur_kva} kVA)</td>
                          <td class="p-1.5">${dm.d_offload_neighbor ? `<span class="text-emerald-700 font-semibold">✅ San 100% sang ${_lvEsc(dm.d_offload_neighbor.target_name)}</span> <span class="text-[10px] text-slate-500">(${dm.d_offload_neighbor.distance_m}m → tải nhận ${dm.d_offload_neighbor.after_pct}%)</span>` : '<span class="text-amber-700">⚠️ Lắp máy nhỏ hơn tại trạm này</span>'}</td>
                          <td class="p-1.5 text-right num"><b>${dm.a_after_pct_max}%</b> / ${dm.a_after_pct_p95}% <span class="text-[10px] text-slate-500">(${dm.a_after_kva_max} kVA)</span></td>
                          <td class="p-1.5 text-right num">${dm.total_vdrop_pct}% / ${dm.total_loss_kw} kW</td>
                          <td class="p-1.5 text-center"><button type="button" onclick="openCapExecuteModal({mode:'direct',execType:'company_loan',oldMbaDamaged:true,codeA:'${_lvEsc(st.ma_diem_do)}',nameA:'${_lvEsc(st.ten_tba)}',oldSdmA:${Number(st.sdm || 0)},newSdmA:${dm.sdm},note:'Mượn tạm MBA ${dm.sdm} kVA từ ${_lvEsc(dm.ten_tba)} (${_lvEsc(dm.ma_diem_do)}) — máy cũ ${Number(st.sdm || 0)} kVA hỏng',summaryTitle:'Sự cố Bước 3: Lắp tạm MBA ${dm.sdm} kVA mượn từ ${_lvEsc(dm.ten_tba)} vào ${_lvEsc(st.ten_tba)}'})" class="px-2 py-0.5 rounded bg-[#164397] hover:bg-blue-900 text-white text-[10px] font-bold cursor-pointer">🔗 Ghi nhận Mượn tạm (Tab 7/8)</button></td>
                        </tr>
                      `).join('')}
                    </tbody>
                  </table>
                </div>
              </div>` : ''}
            ${unPoles.length ? `
              <div class="rounded-lg bg-white border border-rose-200 p-2.5 space-y-1.5 text-[11px]">
                <div class="font-bold text-rose-800">🔌 Danh sách Cột/KH phần còn lại do MBA tạm ≥ ${ep.temp_mba_kva || ''} kVA cấp điện 100% — ${ep.unserved_pole_count} cột:</div>
                <div class="flex flex-wrap gap-1.5">
                  ${unPoles.slice(0, 24).map(p => `<span class="px-2 py-0.5 rounded ${p.is_priority ? 'bg-amber-100 border-amber-400 text-amber-950' : 'bg-rose-50 border-rose-200 text-rose-900'} border font-semibold">${p.is_priority ? '⭐ ' : ''}${_lvEsc(p.so_cot)} <span class="text-[10px] text-slate-600">(Lộ ${_lvEsc(p.feeder)} • ${p.kva} kVA • ${p.cust_count} KH${p.priority_note ? ` • ${_lvEsc(p.priority_note)}` : ''})</span></span>`).join('')}
                  ${ep.unserved_pole_count > 24 ? `<span class="text-[10px] text-slate-500 self-center">...và ${ep.unserved_pole_count - 24} cột khác</span>` : ''}
                </div>
              </div>` : ''}
          </div>
        </div>`;
    })()}

    ${(d.data_gate && !d.data_gate.is_ready) ? '' : `
      <div id="lvRankedScenariosSection"></div>
      <div id="lvScenarioDetailPanel"></div>
    `}
    ${(() => {
      if (d.data_gate && !d.data_gate.is_ready) return '';
      const fb = d.cluster_saturation_fallback || {};
      const doms = fb.domino_plans || [];
      const whs = fb.warehouse_mba_suggestions || [];
      const nsh = fb.new_substation_hint || null;
      if (!fb.is_saturated && !fb.needs_infra_upgrade && !doms.length) return '';
      const panelTitle = fb.is_saturated
        ? '🔄 Giải pháp Khi Cụm Lân Cận Đầy Tải / Thiếu Dung Lượng (Hiệu ứng Domino B → C → A → B &amp; Nâng Cấp)'
        : '🛠️ Giải pháp Đầu tư Bổ sung (Nâng Công suất MBA / Cấy TBA Chống Sụt áp)';
      const panelBadge = fb.is_saturated
        ? '<span class="px-2 py-0.5 rounded bg-rose-500 text-white font-bold text-[10px]">Cảnh báo bão hòa lân cận bậc 1</span>'
        : '<span class="px-2 py-0.5 rounded bg-amber-500 text-slate-950 font-bold text-[10px]">Lân cận còn dư tải • San tải trực tiếp vướng ΔU/Tổn thất</span>';
      return `
        <div class="bg-white rounded-xl border-2 border-indigo-300 shadow-sm overflow-hidden">
          <div class="bg-indigo-900 text-white px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs">
            <div class="font-bold">${panelTitle}</div>
            ${panelBadge}
          </div>
          <div class="p-3.5 space-y-3 text-xs">
            ${fb.spike_advisory ? `<div class="rounded-lg bg-amber-100 border border-amber-400 px-3 py-2 text-amber-950 font-semibold text-[11px]">⚠️ ${_lvEsc(fb.spike_advisory)}</div>` : ''}
            ${fb.saturation_reason ? `<div class="rounded-lg bg-slate-50 border border-slate-200 px-3 py-2 text-slate-700">${_lvEsc(fb.saturation_reason)}${d.energy_closure && d.energy_closure.tba_kwh > 0 ? `<div class="mt-1 text-[11px] ${d.energy_closure.is_reliable ? 'text-emerald-700' : 'text-rose-700 font-semibold'}">📊 Độ tin cậy dữ liệu đo đếm (${st.customer_count || Object.values(d.customers_by_pole || {}).reduce((acc, arr) => acc + (Array.isArray(arr) ? arr.length : 0), 0)} KH): Khép kín sản lượng <b>${d.energy_closure.closure_pct}%</b> (${d.energy_closure.days} ngày)</div>` : ''}</div>` : ''}
            ${(fb.decision_matrix || []).length ? `
              <div class="rounded-lg border border-indigo-200 bg-white overflow-hidden">
                <div class="bg-indigo-50 px-3 py-1.5 font-bold text-[11px] text-indigo-950 border-b border-indigo-200">🏆 Ma trận So sánh &amp; Xếp hạng Tối ưu Phương án (Kỹ thuật + CAPEX)</div>
                <div class="overflow-x-auto">
                  <table class="w-full text-[11px]">
                    <thead class="bg-slate-50 text-slate-600 border-b">
                      <tr>
                        <th class="p-1.5 text-center">Hạng</th>
                        <th class="p-1.5 text-left">Phương án</th>
                        <th class="p-1.5 text-center">Hết quá tải</th>
                        <th class="p-1.5 text-center">Đạt ΔU</th>
                        <th class="p-1.5 text-right">Điện năng năm</th>
                        <th class="p-1.5 text-right">CAPEX</th>
                        <th class="p-1.5 text-right">Hoàn vốn</th>
                      </tr>
                    </thead>
                    <tbody class="divide-y divide-slate-100">
                      ${(fb.decision_matrix || []).map(m => `
                        <tr class="${m.rank === 1 ? 'bg-emerald-50/50 font-semibold' : ''}">
                          <td class="p-1.5 text-center">${m.rank === 1 ? '🥇 #1' : `#${m.rank}`}</td>
                          <td class="p-1.5">${_lvEsc(m.name)}</td>
                          <td class="p-1.5 text-center">${m.solves_overload ? `<span class="text-emerald-700 font-bold">✅ ${m.a_after_pct}%</span>` : `<span class="text-rose-700 font-bold">❌ ${m.a_after_pct}%</span>`}</td>
                          <td class="p-1.5 text-center">${m.solves_vdrop_5 ? `<span class="text-emerald-700 font-bold">✅ ${m.vdrop_after_pct}% (≤5%)</span>` : (m.solves_vdrop_10 ? `<span class="text-amber-700 font-bold">⚠️ ${m.vdrop_after_pct}% (≤10%)</span>` : `<span class="text-rose-700 font-bold">❌ ${m.vdrop_after_pct}%</span>`)}</td>
                          <td class="p-1.5 text-right num ${(m.annual_saved_kwh || 0) >= 0 ? 'text-emerald-700' : 'text-rose-700'}">${(m.annual_saved_kwh || 0) >= 0 ? '+' : ''}${Number(m.annual_saved_kwh || 0).toLocaleString('vi-VN')} kWh</td>
                          <td class="p-1.5 text-right num font-bold">${m.capex_mil != null ? `~${m.capex_mil} tr` : '—'}</td>
                          <td class="p-1.5 text-right num">${m.payback_years != null ? `~${m.payback_years} năm` : '—'}</td>
                        </tr>
                      `).join('')}
                    </tbody>
                  </table>
                </div>
              </div>` : ''}
            ${doms.length ? `
              <div>
                <div class="font-bold text-indigo-900 mb-1.5">1. San tải bắc cầu bậc 2 (Hiệu ứng Domino: Chuyển B → C trước để mở chỗ cho A → B):</div>
                <div class="overflow-x-auto">
                  <table class="w-full text-xs border border-slate-200 rounded-lg overflow-hidden">
                    <thead class="bg-slate-50 text-slate-600 border-b">
                      <tr>
                        <th class="p-2 text-center">#</th>
                        <th class="p-2 text-left">Bước 1: Giải phóng B → C</th>
                        <th class="p-2 text-left">Bước 2: Chuyển A → B</th>
                        <th class="p-2 text-right">${_lvEsc(st.ten_tba)}</th>
                        <th class="p-2 text-right">Trạm đệm B</th>
                        <th class="p-2 text-right">Trạm nhận C</th>
                        <th class="p-2 text-right">ΔP đỉnh / Điện năng năm</th>
                        <th class="p-2 text-center">Bản đồ</th>
                      </tr>
                    </thead>
                    <tbody class="divide-y divide-slate-100">
                      ${doms.map((dm, di) => {
        const isDomSel = lvTabState.activeDominoIdx === di;
        const domLoss = Number(dm.domino_loss_saved_kw || 0);
        const domVt12 = Number(dm.domino_vt12_kwh_year || 0);
        const domWarn = dm.is_feasible === false ? '<div class="mt-0.5"><span class="px-1.5 py-0.5 rounded bg-rose-100 text-rose-800 font-bold text-[10px]">⚠️ Vượt ΔU/Tải</span></div>' : '';
        return `
                        <tr onclick="selectLvDominoPlan(${di})" class="cursor-pointer hover:bg-indigo-50/70 ${isDomSel ? 'bg-indigo-50 ring-2 ring-inset ring-indigo-600' : ''}">
                          <td class="p-2 text-center font-bold">${di + 1}${domWarn}</td>
                          <td class="p-2">Cắt <b>${_lvEsc(dm.step1_cut_b)}</b> (${dm.step1_kva} kVA)<br><span class="text-[11px] text-purple-800">${_lvEsc(dm.relay_b_name)} (${_lvEsc(dm.step1_tie_b)}) ↔ ${_lvEsc(dm.target_c_name)} (${_lvEsc(dm.step1_tie_c)}, ${dm.step1_dist_m}m)</span></td>
                          <td class="p-2">Cắt <b>${_lvEsc(dm.step2_cut_a)}</b> (${dm.step2_kva} kVA)<br><span class="text-[11px] text-blue-800">${_lvEsc(st.ten_tba)} (${_lvEsc(dm.step2_tie_a)}) ↔ ${_lvEsc(dm.relay_b_name)} (${_lvEsc(dm.step2_tie_b)}, ${dm.step2_dist_m}m)</span></td>
                          <td class="p-2 text-right num">${dm.a_before_pct}% → <b class="text-emerald-700">${dm.a_after_pct}%</b>${dm.a_vdrop_after_pct != null ? `<br><span class="text-[10px] text-slate-500">ΔU: ${dm.a_vdrop_after_pct}%</span>` : ''}</td>
                          <td class="p-2 text-right num">${dm.b_before_pct}% → <b class="text-indigo-700">${dm.b_after_pct}%</b>${dm.b_vdrop_after_pct ? `<br><span class="text-[10px] ${dm.b_vdrop_after_pct > 10 ? 'text-rose-700 font-bold' : 'text-slate-500'}">ΔU: ${dm.b_vdrop_after_pct}% · I: ${dm.b_max_line_pct || 0}%</span>` : ''}</td>
                          <td class="p-2 text-right num">${dm.c_before_pct}% → <b class="text-emerald-700">${dm.c_after_pct}%</b>${dm.c_vdrop_after_pct ? `<br><span class="text-[10px] ${dm.c_vdrop_after_pct > 10 ? 'text-rose-700 font-bold' : 'text-slate-500'}">ΔU: ${dm.c_vdrop_after_pct}%</span>` : ''}</td>
                          <td class="p-2 text-right num ${domLoss >= 0 && domVt12 >= 0 ? 'text-emerald-700' : 'text-rose-700'} font-semibold">${domLoss >= 0 ? 'Giảm' : 'Tăng'} ${Math.abs(domLoss).toFixed(3)} kW<br><span class="text-[10px]">${domVt12 >= 0 ? '+' : ''}${domVt12.toLocaleString('vi-VN')} kWh/năm</span></td>
                          <td class="p-2 text-center"><button type="button" class="px-2 py-1 rounded text-[11px] font-bold cursor-pointer ${isDomSel ? 'bg-indigo-700 text-white' : 'bg-indigo-100 text-indigo-900 hover:bg-indigo-200'}" data-tip="Thực hiện thao tác: 🗺️ Vẽ.">🗺️ Vẽ</button></td>
                        </tr>`;
      }).join('')}
                    </tbody>
                  </table>
                </div>
              </div>` : (fb.is_saturated && !fb.saturation_reason ? `<div class="text-slate-600 italic">Không tìm thấy phương án bắc cầu bậc 2 (B → C) khả dụng trong bán kính lân cận.</div>` : '')}
            ${(() => {
          let secNo = doms.length ? 2 : 1;
          const cuh = fb.conductor_upgrade_hint || null;
          const whHtml = whs.length ? `
                <div class="rounded-lg bg-amber-50 border border-amber-200 px-3 py-2.5 space-y-1.5">
                  <div class="font-bold text-amber-950">${secNo++}. Đề xuất nâng công suất MBA (${_lvEsc(st.ten_tba)}):</div>
                  ${whs.map(w => {
            const pSav = Number(w.peak_saved_kw || 0);
            const aSav = Number(w.annual_saved_kwh || 0);
            const moneyK = Math.round(Math.abs(aSav) * 2.1);
            const hasSim = w.after_pct != null;
            return `<div class="bg-white border border-amber-200 rounded-lg px-2.5 py-2 text-[11px] space-y-0.5">
                      <div><b>• Máy ${w.sdm} kVA (${w.phase_type || '3P'})</b> ${w.qty > 0 ? `<span class="px-1.5 py-0.5 rounded bg-emerald-100 text-emerald-800 font-bold text-[10px]">Kho còn ${w.qty} máy</span>` : `<span class="px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 text-[10px]">Đề xuất chuẩn</span>`}</div>
                      ${hasSim ? `<div>— Mang tải MBA: <b>${w.before_pct}% → ${w.after_pct}%</b> • Tổn thất không tải ΔP<sub>0</sub>: <b>${w.fe_before_kw} → ${w.fe_after_kw} kW</b> • Tổn thất đồng ΔP<sub>Cu</sub>: <b>${w.cu_before_kw} → ${w.cu_after_kw} kW</b></div>
                      <div>— Hiệu quả tổn thất MBA: <b class="${pSav >= 0 ? 'text-emerald-700' : 'text-rose-700'}">${pSav >= 0 ? 'Giảm' : 'Tăng'} ${Math.abs(pSav).toFixed(3)} kW giờ đỉnh</b> • Điện năng năm: <b class="${aSav >= 0 ? 'text-emerald-700' : 'text-rose-700'}">${aSav >= 0 ? 'Tiết kiệm' : 'Tăng'} ${Math.abs(aSav).toLocaleString('vi-VN')} kWh/năm</b> (~${moneyK.toLocaleString('vi-VN')}k đ/năm)${w.capex_mil != null ? ` • CAPEX ước tính: <b>~${w.capex_mil} tr đ</b>${w.payback_years ? ` (hoàn vốn ~${w.payback_years} năm)` : ''}` : ''}</div>
                      <div class="text-slate-600 italic">— Lưu ý kỹ thuật: Nâng MBA giải quyết triệt để quá tải máy, nhưng <b>không làm giảm sụt áp đường dây hạ thế (${d.max_vdrop_before_pct ?? 0}%)</b>.</div>` : ''}
                    </div>`;
          }).join('')}
                </div>` : '';
          const nshHtml = nsh ? `
                <div class="rounded-lg bg-rose-50 border border-rose-200 px-3 py-2.5 text-rose-950 space-y-1">
                  <div class="flex flex-wrap items-center justify-between gap-2">
                    <div class="font-bold">${secNo++}. Đề xuất cấy thêm TBA mới theo Tâm phụ tải (chống sụt áp đuôi sâu):</div>
                    <div class="flex items-center gap-1.5">
                      <button type="button" data-tip="Vẽ vị trí TBA cấy mới, vùng tâm phụ tải và điểm tách nhánh trực tiếp lên bản đồ GIS." onclick="toggleLvOverlayMode('new_tba')" class="px-2 py-0.5 rounded ${lvTabState.mapOverlayMode === 'new_tba' ? 'bg-emerald-600 text-white' : 'bg-white border border-rose-300 text-rose-800 hover:bg-rose-100'} font-bold text-[10px] cursor-pointer">🗺️ Vẽ TBA mới trên GIS</button>
                      <button type="button" data-tip="Phóng to bản đồ GIS đến đúng vị trí cột tâm phụ tải đề xuất cấy TBA mới." onclick="zoomToLvPole('${_lvEsc(nsh.anchor_pole)}')" class="px-2 py-0.5 rounded bg-rose-600 hover:bg-rose-700 text-white font-bold text-[10px] cursor-pointer">📍 Soi cột ${_lvEsc(nsh.anchor_pole)}</button>
                    </div>
                  </div>
                  <div class="bg-white border border-rose-200 rounded-lg px-2.5 py-2 text-[11px] space-y-0.5 text-slate-700">
                    <div>— <b>Vị trí Tâm phụ tải:</b> khu vực cột <b>${_lvEsc(nsh.anchor_pole)}</b>${nsh.cut_pole && nsh.cut_pole !== nsh.anchor_pole ? ` <span class="px-1.5 py-0.5 rounded bg-emerald-100 text-emerald-800 font-semibold text-[10px]">Cấp 2 chiều, tách tại ${_lvEsc(nsh.cut_pole)}</span>` : ''} (Lộ ${_lvEsc(nsh.feeder)}, GPS tâm cụm sụt áp sâu: <code>${nsh.centroid_lat ?? nsh.lat}, ${nsh.centroid_lon ?? nsh.lon}</code>) • Tải nhánh tách: <b>${nsh.subtree_kva} kVA</b> • Cỡ MBA đề xuất: <b>${nsh.recommended_sdm || 160} kVA</b> (mang tải <b>${nsh.new_pct ?? 0}%</b>).</div>
                    ${nsh.a_after_pct != null ? `<div>— <b>${_lvEsc(st.ten_tba)} (sau tách nhánh):</b> tải <b>${nsh.a_before_pct}% → ${nsh.a_after_pct}%</b>, sụt áp ΔU <b>${nsh.a_vdrop_before_pct}% → ${nsh.a_vdrop_after_pct}%</b>${nsh.residual_feeder_warning ? ` <span class="text-amber-700 font-semibold">(${_lvEsc(nsh.residual_feeder_warning)}${nsh.hybrid_a_vdrop_pct != null ? ` → kết hợp thay ${nsh.hybrid_addon_spans} khoảng trục (+${nsh.hybrid_addon_capex_mil} tr đ) còn <b>${nsh.hybrid_a_vdrop_pct}%</b>` : ''})</span>` : ''}</div>
                    <div>— <b>TBA cấy mới (${nsh.recommended_sdm} kVA tại ${_lvEsc(nsh.anchor_pole)}):</b> mang tải <b>${nsh.new_pct}%</b>, sụt áp nhánh sau cấy còn <b class="${nsh.new_vdrop_pct <= 5 ? 'text-emerald-700' : 'text-amber-700'}">${nsh.new_vdrop_pct}%</b>${nsh.new_vdrop_after_wire_pct != null ? ` → nâng ${nsh.wire_addon_spans} khoảng đầu nguồn (+${nsh.wire_addon_capex_mil} tr đ) còn <b class="text-emerald-700">${nsh.new_vdrop_after_wire_pct}%</b>` : ''}</div>
                    <div>— <b>Tổng cụm 2 trạm:</b> tổn thất lưới <b>${nsh.grid_loss_before_kw} → ${nsh.grid_loss_after_kw} kW</b> • Giờ đỉnh: <b class="${nsh.peak_saved_kw >= 0 ? 'text-emerald-700' : 'text-rose-700'}">${nsh.peak_saved_kw >= 0 ? 'Giảm' : 'Tăng'} ${Math.abs(nsh.peak_saved_kw).toFixed(3)} kW</b> • Điện năng năm (đã trừ ΔP<sub>0</sub> máy mới): <b class="${nsh.annual_saved_kwh >= 0 ? 'text-emerald-700' : 'text-rose-700'}">${nsh.annual_saved_kwh >= 0 ? 'Tiết kiệm' : 'Tăng'} ${Math.abs(nsh.annual_saved_kwh).toLocaleString('vi-VN')} kWh/năm</b>${nsh.capex_mil != null ? ` • CAPEX ước tính: <b>~${nsh.capex_mil} tr đ</b>${nsh.payback_years ? ` (hoàn vốn ~${nsh.payback_years} năm)` : ''}` : ''}</div>` : ''}
                  </div>
                </div>` : '';
          const cuhHtml = cuh ? `
                <div class="rounded-lg bg-sky-50 border border-sky-200 px-3 py-2.5 text-sky-950 space-y-1">
                  <div class="flex flex-wrap items-center justify-between gap-2">
                    <div class="font-bold">${secNo++}. Đề xuất nâng tiết diện dây nút cổ chai (Lộ ${_lvEsc((cuh.feeders && cuh.feeders.length ? cuh.feeders.join(', ') : cuh.feeder))}):</div>
                    <button type="button" data-tip="Tô sáng trực tiếp các khoảng cột nút cổ chai cần thay dây lên bản đồ GIS." onclick="toggleLvOverlayMode('conductor')" class="px-2 py-0.5 rounded ${lvTabState.mapOverlayMode === 'conductor' ? 'bg-purple-700 text-white' : 'bg-white border border-sky-300 text-sky-900 hover:bg-sky-100'} font-bold text-[10px] cursor-pointer">🧵 Vẽ tuyến thay dây trên GIS</button>
                  </div>
                  <div class="bg-white border border-sky-200 rounded-lg px-2.5 py-2 text-[11px] space-y-0.5 text-slate-700">
                    <div>— <b>Phạm vi tối ưu (Marginal Sensitivity):</b> nâng <b>${cuh.spans_count} khoảng cột</b> (${cuh.total_length_m}m) trên Lộ <b>${_lvEsc((cuh.feeders && cuh.feeders.length ? cuh.feeders.join(', ') : cuh.feeder))}</b> từ <b>${_lvEsc((cuh.from_wires || []).join('/'))} → ${_lvEsc(cuh.to_wire)}</b>.</div>
                    <div>— <b>Hiệu quả Power Flow:</b> giảm sụt áp ΔU toàn trạm từ <b>${cuh.vdrop_before_pct}% → <span class="${cuh.vdrop_after_pct <= 5 ? 'text-emerald-700' : 'text-amber-700'}">${cuh.vdrop_after_pct}%</span></b> • Giảm tổn thất lưới <b>${cuh.loss_saved_kw} kW</b> giờ đỉnh • Tiết kiệm <b>${Number(cuh.annual_saved_kwh || 0).toLocaleString('vi-VN')} kWh/năm</b> (~${Math.round(Math.abs(cuh.annual_saved_kwh || 0) * 2.1).toLocaleString('vi-VN')}k đ/năm)${cuh.capex_mil != null ? ` • CAPEX ước tính: <b>~${cuh.capex_mil} tr đ</b>${cuh.payback_years ? ` (hoàn vốn ~${cuh.payback_years} năm)` : ''}` : ''}.</div>
                    ${cuh.cannot_reach_5pct ? `<div class="text-amber-800 font-semibold">— ⚠️ Lưu ý: Tuyến quá dài, thay dây chỉ giảm tốt nhất xuống <b>${cuh.vdrop_after_pct}%</b> (&gt; 5%) — cần kết hợp cấy TBA mới hoặc san tải.</div>` : ''}
                    ${(cuh.top_spans || []).length ? `<div class="text-slate-600">— <b>Khoảng ưu tiên thi công trước:</b> ${_lvEsc((cuh.top_spans || []).join(' | '))}</div>` : ''}
                  </div>
                </div>` : '';
          const algoHtml = `
                <details class="rounded-lg border border-slate-200 bg-slate-50/70">
                  <summary class="px-3 py-2 text-[11px] font-bold text-slate-700 cursor-pointer select-none hover:bg-slate-100">📐 Cơ sở Thuật toán Domino &amp; Tiêu chuẩn Khoa học áp dụng</summary>
                  <div class="px-3 pb-2.5 pt-1 text-[11px] text-slate-600 space-y-1 border-t border-slate-200">
                    <div><b>• Tiêu chuẩn kỹ thuật lưới 0.4kV:</b> Ngưỡng mang tải vận hành chuẩn <b>≤ ${d.target_load_pct || 85}%</b>; độ sụt áp cho phép cuối nguồn <b>ΔU ≤ 5%</b> (khuyến nghị) / <b>≤ 10%</b> (giới hạn vận hành); dòng nhiệt dây dẫn ở <b>50°C</b> <b>≤ 100% I<sub>đm</sub></b> (Al nhân hệ số nhiệt 1.1209).</div>
                    <div><b>• Thuật toán Domino 2 bậc (B → C → A → B):</b> Đã trừ sẵn dung lượng đã cam kết từ các phương án đã lưu (<code>committed_kva</code>) để tránh cấp trùng. Khi trạm B không đủ dư, hệ thống tìm trạm bậc 2 C trong 1.500m có cầu nối <b>B ↔ C ≤ 250m</b> để giải phóng B→C trước, rồi chạy <b>Re-rooted Subtree BFS trên cả 3 trạm (A, B, C)</b> kiểm tra <code>ΔU ≤ 15%</code>, dòng dây và điện năng năm 6 khung giờ.</div>
                    <div><b>• Tâm phụ tải cấy TBA mới (Split BFS 2 chiều):</b> Tính tọa độ trọng tâm gia quyền theo công suất nút trên cụm cột sụt áp sâu (<code>ΔU &gt; 6%</code>): <code>(lat<sub>c</sub>, lon<sub>c</sub>) = Σ(S<sub>i</sub> · pos<sub>i</sub>) / ΣS<sub>i</sub></code>, quét điểm cắt ngược lên phía nguồn 1–3 khoảng cột và đảo hướng cây từ cột cấy để cấp 2 chiều sao cho <code>max(ΔU<sub>cũ</sub>, ΔU<sub>mới</sub>)</code> nhỏ nhất.</div>
                    <div><b>• Nâng tiết diện dây đa lộ:</b> Quét toàn bộ các lộ có cột <code>ΔU &gt; 5%</code> để nâng lên <code>ABC95</code>; nếu vẫn còn cột <code>&gt; 5%</code>, tự động thử nâng trục chính tải nặng lên <b>2 mạch <code>ABC95_95</code></b>.</div>
                  </div>
                </details>`;
          return whHtml + nshHtml + cuhHtml + algoHtml;
        })()}
          </div>
        </div>`;
    })()}
    ${(d.all_scenarios || []).length ? '' : `${multiHtml}${combosHtml}${cutsHtml}`}
    <div id="lvScientificReport"></div>`;

  if (lvTabState.fullscreen) {
    lvTabState.fullscreen = false;
    toggleLvFullscreen();
  }
  _renderLvRankedScenarios();
  _renderLvScenarioDetailPanel();
  _renderLvLeafletMap(d);
  _renderLvTopologyTree(d);
  _renderLvBranchInspector();
  _renderLvScientificReport();
}

function switchLvRightView(view) {
  lvTabState.rightView = view;
  const mapEl = document.getElementById('lvMapWrap');
  const treeEl = document.getElementById('lvTopoTreeBox');
  const bMap = document.getElementById('lvViewMapBtn');
  const bTree = document.getElementById('lvViewTreeBtn');
  if (mapEl) mapEl.classList.toggle('hidden', view !== 'map');
  if (treeEl) treeEl.classList.toggle('hidden', view !== 'tree');
  if (bMap) bMap.className = `px-2.5 py-1 rounded text-xs font-bold cursor-pointer ${view === 'map' ? 'bg-[#164397] text-white' : 'bg-white border border-slate-200 text-slate-700'}`;
  if (bTree) bTree.className = `px-2.5 py-1 rounded text-xs font-bold cursor-pointer ${view === 'tree' ? 'bg-[#164397] text-white' : 'bg-white border border-slate-200 text-slate-700'}`;
  if (view === 'map' && lvTabState.map) {
    setTimeout(() => lvTabState.map.invalidateSize(), 60);
  }
}

function toggleLvMapLabels() {
  lvTabState.showLabels = !lvTabState.showLabels;
  const btn = document.getElementById('lvToggleLabelsBtn');
  if (btn) btn.className = `px-2 py-1 rounded text-[11px] font-semibold cursor-pointer ${lvTabState.showLabels ? 'bg-sky-100 border border-sky-300 text-sky-900' : 'bg-white border border-slate-200 text-slate-600'}`;
  _renderLvLeafletMap(lvTabState.data);
}

function selectLvDominoPlan(idx) {
  lvTabState.activeDominoIdx = idx;
  lvTabState.mapOverlayMode = null;
  lvTabState.mapCamera = null;
  renderLvTabContent(true);
  const mapEl = document.getElementById('lvRightPanel');
  if (mapEl) mapEl.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function toggleLvOverlayMode(mode) {
  lvTabState.mapOverlayMode = (lvTabState.mapOverlayMode === mode) ? null : mode;
  if (lvTabState.mapOverlayMode) lvTabState.activeDominoIdx = -1;
  renderLvTabContent(true);
  const mapEl = document.getElementById('lvRightPanel');
  if (mapEl) mapEl.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function toggleLvSpanLabels() {
  lvTabState.showSpanLabels = !lvTabState.showSpanLabels;
  const btn = document.getElementById('lvToggleSpanLabelsBtn');
  if (btn) btn.className = `px-2 py-1 rounded text-[11px] font-semibold cursor-pointer ${lvTabState.showSpanLabels ? 'bg-amber-100 border border-amber-300 text-amber-900' : 'bg-white border border-slate-200 text-slate-600'}`;
  _renderLvLeafletMap(lvTabState.data);
}

function toggleLvCustLoad() {
  lvTabState.showCustLoad = !lvTabState.showCustLoad;
  const btn = document.getElementById('lvToggleCustLoadBtn');
  if (btn) btn.className = `px-2 py-1 rounded text-[11px] font-semibold cursor-pointer ${lvTabState.showCustLoad ? 'bg-emerald-100 border border-emerald-300 text-emerald-900' : 'bg-white border border-slate-200 text-slate-600'}`;
  _renderLvLeafletMap(lvTabState.data);
}

function toggleLvMapSatellite() {
  lvTabState.satellite = !lvTabState.satellite;
  const btn = document.getElementById('lvToggleSatBtn');
  if (btn) btn.className = `px-2 py-1 rounded text-[11px] font-semibold cursor-pointer ${lvTabState.satellite ? 'bg-emerald-100 border border-emerald-300 text-emerald-900' : 'bg-white border border-slate-200 text-slate-600'}`;
  _renderLvLeafletMap(lvTabState.data);
}

function toggleLvFullscreen() {
  lvTabState.fullscreen = !lvTabState.fullscreen;
  const panel = document.getElementById('lvRightPanel');
  const mapWrap = document.getElementById('lvMapWrap');
  const treeEl = document.getElementById('lvTopoTreeBox');
  const btn = document.getElementById('lvFullscreenBtn');
  if (!panel) return;
  if (lvTabState.fullscreen) {
    panel.className = 'fixed inset-3 z-[9999] bg-white rounded-2xl border-2 border-[#164397] shadow-2xl overflow-hidden flex flex-col';
    if (mapWrap) { mapWrap.style.height = 'calc(100vh - 85px)'; }
    if (treeEl) { treeEl.style.height = 'calc(100vh - 85px)'; }
    if (btn) btn.textContent = '✕ Thu gọn';
  } else {
    panel.className = 'lg:col-span-6 bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden flex flex-col';
    if (mapWrap) { mapWrap.style.height = '560px'; }
    if (treeEl) { treeEl.style.height = '560px'; }
    if (btn) btn.textContent = '⛶ Toàn màn hình';
  }
  if (lvTabState.map) setTimeout(() => lvTabState.map.invalidateSize(), 80);
}

function selectLvScenario(type, idx = 0) {
  lvTabState.activeDominoIdx = -1;
  lvTabState.activeScenario = { type, index: idx };
  const sc = _getLvActiveScenario(lvTabState.data);
  lvTabState.selectedCutIdx = type === 'single' ? idx : -1;
  lvTabState.selectedPole = (sc && sc.cuts && sc.cuts[0]) ? sc.cuts[0].so_cot : null;
  document.querySelectorAll('[id^="lvRankedRow_"]').forEach((tr) => {
    const rIdx = Number(tr.dataset.scIdx ?? -1);
    const on = (type === 'ranked' && rIdx === idx);
    tr.classList.toggle('bg-sky-50', on);
    tr.classList.toggle('ring-2', on);
    tr.classList.toggle('ring-inset', on);
    tr.classList.toggle('ring-[#164397]', on);
  });
  document.querySelectorAll('[id^="lvCutRow_"]').forEach((tr, i) => {
    const on = (type === 'single' && i === idx);
    tr.classList.toggle('bg-amber-50/70', on);
    tr.classList.toggle('ring-1', on);
    tr.classList.toggle('ring-inset', on);
    tr.classList.toggle('ring-amber-300', on);
  });
  document.querySelectorAll('[id^="lvComboRow_"]').forEach((tr, i) => {
    const on = (type === 'combo' && i === idx);
    tr.classList.toggle('bg-indigo-50', on);
    tr.classList.toggle('ring-2', on);
    tr.classList.toggle('ring-inset', on);
    tr.classList.toggle('ring-indigo-500', on);
  });
  requestAnimationFrame(() => {
    _renderLvScenarioDetailPanel();
    _renderLvLeafletMap(lvTabState.data);
    _renderLvTopologyTree(lvTabState.data);
    _renderLvBranchInspector();
    _renderLvScientificReport();
  });
}

async function promptBindTthtStation(tthtCode, tthtName) {
  const stList = lvTabState.stations || [];
  const hint = stList.slice(0, 5).map(s => `${s.ma_diem_do} (${s.ten_tba})`).join('\n');
  const codeInput = prompt(
    `Nhập Mã điểm đo (PC08EE...) để ghép vĩnh viễn cho trạm TTHT:\n${tthtName} [${tthtCode}]\n\nVí dụ:\n${hint}`,
    ''
  );
  if (!codeInput || !codeInput.trim()) return;
  try {
    const res = await fetch('/api/capacity/ttht-bind-station', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ttht_ma_tram: tthtCode, ma_diem_do: codeInput.trim(), note: tthtName }),
    });
    if (!res.ok) throw new Error('Ghép mã TBA thất bại');
    if (typeof loadLvTransferPlan === 'function') await loadLvTransferPlan();
  } catch (e) {
    alert(e.message || 'Lỗi ghép mã TBA');
  }
}

function setLvScenarioFilter(tier, cutFilter) {
  if (tier !== null && tier !== undefined) lvTabState.scenarioTierFilter = tier;
  if (cutFilter !== null && cutFilter !== undefined) lvTabState.scenarioCutFilter = cutFilter;
  _renderLvRankedScenarios();
}

function _renderLvRankedScenarios() {
  function _buildLvScientificVerdictHtml(s, d) {
    const t = Number(s.priority_tier || 4);
    const tgt = Number(d.target_load_pct || 80);
    const lpKw = Number(s.loss_saved_kw || 0);
    const lpKwh = Number(s.loss_saved_kwh_year || 0);
    const aBef = Number(s.a_before_pct || 0);
    const aAft = Number(s.a_after_pct || 0);
    const srcName = _lvEsc(d.station?.ten_tba || 'Trạm nguồn');
    const sb = s.station_breakdown || [];
    const srcSb = sb.find(r => r.role === 'source');
    const tgtSbs = sb.filter(r => r.role === 'target');
    const vdA_bef = srcSb ? Number(srcSb.vdrop_before_pct || 0) : Number(d.max_vdrop_before_pct || 0);
    const vdA_aft = Number(s.vdrop_a_after_pct ?? srcSb?.vdrop_after_pct ?? vdA_bef);
    const iAvg = Number(s.max_line_loading_pct || 0);
    const iWorst = Number(s.max_line_worst_phase_pct || iAvg);
    const moneyK = Math.round(Math.abs(lpKwh) * 2.1);

    let badge = '';
    if (t === 1) badge = `<div class="font-bold text-emerald-700">✅ KHUYẾN NGHỊ ĐÓNG CỐ ĐỊNH — Hạ ${srcName} về ${aAft}%</div>`;
    else if (t === 2) badge = `<div class="font-bold text-amber-700">⚡ CHỈ ĐÓNG GIỜ CAO ĐIỂM — Hạ ${srcName} về ${aAft}%</div>`;
    else if (t === 3) badge = `<div class="font-bold text-sky-800">⚠️ ${_lvEsc(s.verdict || `Giải pháp bổ sung — Hạ ${srcName} về ${aAft}%`)}</div>`;
    else badge = `<div class="font-bold text-rose-700">⛔ KHÔNG KHUYẾN NGHỊ — ${_lvEsc(s.verdict || '')}</div>`;

    const cutsDetail = (s.cuts || []).map(c => {
      const iTie = ((Number(c.transfer_kva || 0) * 1000) / (Math.sqrt(3) * 400)).toFixed(1);
      const shNote = c.is_shared_pole_cut ? ` <span class="text-purple-800 font-semibold">[Cắt trọn cụm ${(c.shared_cut_feeders || []).join('+')}]</span>` : '';
      return `Mở lèo <b>${_lvEsc(c.so_cot)}</b> (Lộ ${_lvEsc(c.feeder)}${shNote}, ${c.transfer_kva} kVA / ${c.transfer_cust} KH) → đóng sang <b>${_lvEsc(c.target_name)}</b> tại <b>${_lvEsc(c.tie_pole_a)}↔${_lvEsc(c.tie_pole_b || c.target_name)}</b> (${c.distance_m}m, I<sub>cầu</sub>=${iTie}A)`;
    }).join('; ');

    const srcLossTxt = srcSb
      ? `, ΔP lưới ${Number(srcSb.grid_loss_before_kw || 0).toFixed(2)}→${Number(srcSb.grid_loss_after_kw || 0).toFixed(2)} kW, Cu MBA ${Number(srcSb.mba_cu_before_kw || 0).toFixed(2)}→${Number(srcSb.mba_cu_after_kw || 0).toFixed(2)} kW`
      : '';
    const srcTxt = `<b>${srcName}</b>: tải <b>${aBef}% → ${aAft}%</b> (${aAft <= tgt ? `đạt ≤ ${tgt}%` : `còn vượt ${tgt}% thêm ${(aAft - tgt).toFixed(1)}%`}), ΔU <b>${vdA_bef.toFixed(2)}% → ${vdA_aft.toFixed(2)}%</b>${srcLossTxt}`;

    const tgtTxt = tgtSbs.length
      ? tgtSbs.map(r => {
        const vdB_aft = Number(r.vdrop_after_pct || 0);
        const vdB_cls = vdB_aft > 10.0 ? 'text-rose-700 font-bold' : '';
        return `<b>${_lvEsc(r.ten_tba)}</b>: tải <b>${r.before_pct}% → ${r.after_pct}%</b>, ΔU ${Number(r.vdrop_before_pct || 0).toFixed(2)}% → <span class="${vdB_cls}">${vdB_aft.toFixed(2)}%${vdB_aft > 10.0 ? ' (&gt;10%)' : ''}</span>, lưới ${Number(r.grid_loss_before_kw || 0).toFixed(2)}→${Number(r.grid_loss_after_kw || 0).toFixed(2)} kW, Cu MBA ${Number(r.mba_cu_before_kw || 0).toFixed(2)}→${Number(r.mba_cu_after_kw || 0).toFixed(2)} kW`;
      }).join('; ')
      : `Trạm nhận lên <b>${Number(s.max_b_after_pct || 0)}%</b>`;

    const imbCut = (s.cuts || []).find(c => (c.b_imbalance_pct || 0) > 20 && c.b_lightest_phase);
    const thermalTxt = `Nhiệt dây: TB 3 pha <b>${iAvg.toFixed(1)}%</b>, pha nặng nhất <b class="${iWorst > 100 ? 'text-rose-700' : ''}">${iWorst.toFixed(1)}% I<sub>đm</sub></b>${iWorst > 100 ? ' (quá tải pha — cần nâng dây/cân pha)' : ''}${imbCut ? ` • Cân pha: đấu vào <b>Pha ${_lvEsc(imbCut.b_lightest_phase)}</b> của ${_lvEsc(imbCut.target_name)}` : ''}`;

    let lossReason = '';
    if (lpKw >= 0 && lpKwh >= 0) {
      lossReason = `Tối ưu kép: giảm <b>${lpKw} kW</b> giờ đỉnh &amp; tiết kiệm <b>${lpKwh} kWh/năm</b> (~${moneyK.toLocaleString('vi-VN')}k đ/năm).`;
    } else if (lpKw < 0 && lpKwh >= 0) {
      lossReason = `Công suất tổn thất giờ đỉnh (ΔP) tăng <b>+${Math.abs(lpKw)} kW</b> do kéo dài nhánh sang ${tgtSbs.map(r => _lvEsc(r.ten_tba)).join('/') || 'trạm nhận'}, nhưng nhờ <b>lệch giờ cao điểm</b> giữa 2 trạm nên tổng tổn thất điện năng cả năm vẫn tiết kiệm <b>${lpKwh} kWh/năm</b> (~${moneyK.toLocaleString('vi-VN')}k đ/năm).`;
    } else if (lpKw >= 0 && lpKwh < 0) {
      lossReason = `Giảm <b>${lpKw} kW</b> tổn thất giờ đỉnh nhưng đóng cố định cả năm làm tăng tổn thất điện năng thêm <b>+${Math.abs(lpKwh)} kWh/năm</b> — chỉ nên đóng giờ cao điểm.`;
    } else {
      lossReason = `Bất lợi tổn thất: tăng <b>+${Math.abs(lpKw)} kW</b> tổn thất giờ đỉnh và tăng tổn thất điện năng <b>+${Math.abs(lpKwh)} kWh/năm</b> (~${moneyK.toLocaleString('vi-VN')}k đ/năm) do đẩy tải sâu vào nhánh xa của ${tgtSbs.map(r => _lvEsc(r.ten_tba)).join('/') || 'trạm nhận'}.`;
    }

    return `${badge}<div class="text-[10.5px] leading-snug text-slate-600 mt-1 space-y-0.5">
    <div><b>1) Thao tác:</b> ${cutsDetail}</div>
    <div><b>2) ${srcName}:</b> ${srcTxt}</div>
    <div><b>3) Nhận tải:</b> ${tgtTxt}</div>
    <div><b>4) ${thermalTxt}</b></div>
    <div><b>5) Tổn thất &amp; KT:</b> ${lossReason}</div>
  </div>`;
  }

  const host = document.getElementById('lvRankedScenariosSection');
  const d = lvTabState.data;
  if (!host || !d) return;
  const allSc = d.all_scenarios || [];
  if (!allSc.length) {
    host.innerHTML = '';
    return;
  }
  const tFlt = lvTabState.scenarioTierFilter || 'ALL';
  const cFlt = lvTabState.scenarioCutFilter || 'ALL';
  const countsByTier = { 1: 0, 2: 0, 3: 0, 4: 0 };
  allSc.forEach(s => { countsByTier[s.priority_tier] = (countsByTier[s.priority_tier] || 0) + 1; });

  const sQ = _lvNormSearch(lvTabState.scenarioSearch || '');
  const filtered = allSc.map((s, origIdx) => ({ ...s, _origIdx: origIdx })).filter(s => {
    if (lvTabState.scenarioRepOnly && !s.is_branch_rep) return false;
    if (tFlt !== 'ALL' && String(s.priority_tier) !== String(tFlt)) return false;
    if (cFlt === '1' && s.cut_count !== 1) return false;
    if (cFlt === '2' && s.cut_count !== 2) return false;
    if (cFlt === '3+' && s.cut_count < 3) return false;
    if (sQ) {
      const hay = _lvNormSearch((s.cuts || []).map(c => `${c.so_cot} ${c.target_name} ${c.tie_pole_a || ''} ${c.tie_pole_b || ''}`).join(' '));
      if (!hay.includes(sQ)) return false;
    }
    return true;
  });

  const tierBadge = (t) => {
    if (t === 1) return '<span class="px-2 py-0.5 rounded-full bg-emerald-100 border border-emerald-300 text-emerald-800 font-bold text-[10px]">Hạng 1 • Tối ưu</span>';
    if (t === 2) return '<span class="px-2 py-0.5 rounded-full bg-amber-100 border border-amber-300 text-amber-900 font-bold text-[10px]">Hạng 2 • Đạt tải</span>';
    if (t === 3) return '<span class="px-2 py-0.5 rounded-full bg-sky-100 border border-sky-300 text-sky-800 font-bold text-[10px]">Hạng 3 • Một phần</span>';
    return '<span class="px-2 py-0.5 rounded-full bg-rose-100 border border-rose-300 text-rose-800 font-bold text-[10px]">Hạng 4 • Bất lợi</span>';
  };

  const activeIdx = lvTabState.activeScenario?.type === 'ranked' ? lvTabState.activeScenario.index : -1;

  host.innerHTML = `
    <div class="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
      <div class="bg-slate-800 text-white px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs">
        <div class="font-bold">🏆 Toàn bộ Phương án San tải Đã tính toán &amp; Xếp hạng (${allSc.length} phương án: 1 → ${Math.max(...allSc.map(s => s.cut_count))} điểm cắt)</div>
        <div class="flex flex-wrap items-center gap-1.5">
          ${[
      ['ALL', `Tất cả (${allSc.length})`, 'Hiển thị toàn bộ các phương án đã tính toán từ Hạng 1 đến Hạng 4.'],
      ['1', `Hạng 1 (${countsByTier[1]})`, 'Tối ưu toàn diện: Đóng lèo sẵn ≤65m, đạt tải/áp và tiết kiệm tổn thất điện năng năm.'],
      ['2', `Hạng 2 (${countsByTier[2]})`, 'Đạt tải/áp (≤65m) nhưng tăng tổn thất điện năng năm — chỉ nên đóng giờ cao điểm.'],
      ['3', `Hạng 3 (${countsByTier[3]})`, 'Cải thiện một phần tải hoặc cần kéo mới cầu nối >65m / xử lý thêm sụt áp.'],
      ['4', `Hạng 4 (${countsByTier[4]})`, 'Bất lợi kỹ thuật/kinh tế (trạm chưa quá tải mà tăng tổn thất, hoặc quá tải trạm nhận/dây).'],
    ].map(([val, lbl, tip]) => `<button type="button" onclick="setLvScenarioFilter('${val}', null)" data-tip="${tip}" class="px-2 py-0.5 rounded text-[11px] font-semibold cursor-pointer ${tFlt === val ? 'bg-amber-400 text-slate-900' : 'bg-slate-700 text-slate-200 hover:bg-slate-600'}">${lbl}</button>`).join('')}
          <span class="text-slate-400 mx-1">|</span>
          ${[
      ['ALL', 'Mọi số điểm'],
      ['1', '1 điểm'],
      ['2', '2 điểm'],
      ['3+', '3+ điểm'],
    ].map(([val, lbl]) => `<button type="button" onclick="setLvScenarioFilter(null, '${val}')" data-tip="Lọc theo số điểm cắt mở lèo thực hiện đồng thời." class="px-2 py-0.5 rounded text-[11px] font-semibold cursor-pointer ${cFlt === val ? 'bg-sky-400 text-slate-900' : 'bg-slate-700 text-slate-200 hover:bg-slate-600'}">${lbl}</button>`).join('')}
          <span class="text-slate-400 mx-1">|</span>
          <button type="button" onclick="lvTabState.scenarioRepOnly = !lvTabState.scenarioRepOnly; _renderLvRankedScenarios();" data-tip="Chỉ giữ lại 1 phương án đại diện tốt nhất cho mỗi hướng/nhánh cắt để bảng gọn gàng, không trùng lặp các cột kế tiếp nhau." class="px-2 py-0.5 rounded text-[11px] font-semibold cursor-pointer ${lvTabState.scenarioRepOnly ? 'bg-emerald-400 text-slate-900' : 'bg-slate-700 text-slate-200 hover:bg-slate-600'}">⭐ Gọn theo nhánh</button>
          <input type="text" value="${_lvEsc(lvTabState.scenarioSearch || '')}" oninput="lvTabState.scenarioSearch = this.value; _renderLvRankedScenarios();" placeholder="🔍 Lọc cột / trạm nhận..." class="px-2 py-0.5 rounded bg-slate-900 border border-slate-600 text-white placeholder-slate-400 text-[11px] w-36 focus:outline-none focus:border-amber-400" />
        </div>
      </div>
      <div class="overflow-x-auto max-h-[340px] overflow-y-auto">
        <table class="w-full text-xs">
          <thead class="bg-slate-50 text-slate-600 border-b sticky top-0 z-10">
            <tr>
              <th class="p-2 text-center">#</th>
              <th class="p-2 text-left">Xếp hạng</th>
              <th class="p-2 text-center">Số điểm</th>
              <th class="p-2 text-left">Các điểm cắt &amp; Cầu nối</th>
              <th class="p-2 text-right">Tải chuyển</th>
              <th class="p-2 text-right">${_lvEsc(d.station?.ten_tba || 'Trạm nguồn')} (Trước→Sau)</th>
              <th class="p-2 text-right">Trạm nhận max</th>
              <th class="p-2 text-right">ΔU max</th>
              <th class="p-2 text-right">Tổn thất cụm (ΔP đỉnh / Điện năng năm)</th>
              <th class="p-2 text-left min-w-[280px]">Diễn giải Khoa học &amp; Khuyến nghị</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            ${filtered.map(s => {
      const isSel = s._origIdx === activeIdx;
      const expW = s.explanation || {};
      const hasSharedCut = (s.cuts || []).some(c => c.is_shared_pole_cut);
      const sharedFdsLbl = [...new Set((s.cuts || []).flatMap(c => c.shared_cut_feeders || []))].join('+');
      const warnBadges = [
        hasSharedCut ? `<span class="px-1.5 py-0.5 rounded bg-fuchsia-100 text-fuchsia-900 font-semibold text-[10px]">🔀 Trọn cụm (${_lvEsc(sharedFdsLbl)})</span>` : '',
        expW.cross_xt ? '<span class="px-1.5 py-0.5 rounded bg-purple-100 text-purple-800 font-semibold text-[10px]">Khác XT</span>' : '',
        expW.b_vdrop_warn ? '<span class="px-1.5 py-0.5 rounded bg-amber-100 text-amber-900 font-semibold text-[10px]">ΔU_B&gt;5%</span>' : '',
        expW.has_3p_cust ? '<span class="px-1.5 py-0.5 rounded bg-sky-100 text-sky-800 font-semibold text-[10px]">3 pha</span>' : '',
      ].filter(Boolean).join(' ');
      const cutsSummary = (s.cuts || []).map(c => {
        const dm = Number(c.distance_m || 0);
        const cap = dm <= 35 ? 4 : (dm <= 100 ? Math.round(10 + (dm - 35) * 0.25) : Math.round(30 + (dm - 100) * 0.35));
        const tieKind = dm <= 65 ? 'Đóng lèo' : 'Kéo mới';
        return `<span class="inline-block mr-1.5"><b>${_lvEsc(c.so_cot)}</b>→${_lvEsc(c.target_name)} <span class="text-slate-500">(${dm}m · ${tieKind} ~${cap}tr)</span></span>`;
      }).join('<br>') + (warnBadges ? `<div class="mt-0.5 flex flex-wrap gap-1">${warnBadges}</div>` : '');
      const vdA = Number(s.vdrop_a_after_pct || 0);
      const vdB = Number(s.max_vdrop_b_after_pct || 0);
      const vdMax = Math.max(vdA, vdB);
      const vdCls = vdMax <= 5 ? 'text-emerald-700' : (vdMax <= 10 ? 'text-amber-700' : 'text-rose-700');
      const lpCls = s.loss_saved_kw >= 0 && s.loss_saved_kwh_year >= 0 ? 'text-emerald-700' : 'text-rose-700';
      return `
                <tr id="lvRankedRow_${s._origIdx}" data-sc-idx="${s._origIdx}" onclick="selectLvScenario('ranked', ${s._origIdx})" class="cursor-pointer hover:bg-sky-50/70 transition-colors ${isSel ? 'bg-sky-50 ring-2 ring-inset ring-[#164397]' : ''}">
                  <td class="p-2 text-center font-bold num">${s.rank}</td>
                  <td class="p-2 whitespace-nowrap">${tierBadge(s.priority_tier)}</td>
                  <td class="p-2 text-center font-bold">${s.cut_count}</td>
                  <td class="p-2 text-[11px]">${cutsSummary}</td>
                  <td class="p-2 text-right num font-bold">${s.transfer_kva} kVA<div class="text-[10px] font-normal text-slate-500">${s.transfer_cust} KH</div></td>
                  <td class="p-2 text-right num">${s.a_before_pct}% → <b class="${s.a_after_pct <= d.target_load_pct ? 'text-emerald-700' : 'text-amber-700'}">${s.a_after_pct}%</b></td>
                  <td class="p-2 text-right num"><b class="${s.max_b_after_pct <= 85 ? 'text-emerald-700' : 'text-rose-700'}">${s.max_b_after_pct}%</b></td>
                  <td class="p-2 text-right num"><b class="${vdCls}">${vdMax.toFixed(2)}%</b><div class="text-[10px] text-slate-500">A:${vdA.toFixed(1)}% · B:${vdB.toFixed(1)}%</div></td>
                  <td class="p-2 text-right num whitespace-nowrap" title="ΔP giờ đỉnh: chênh lệch công suất tổn thất tức thời lúc phụ tải cực đại đồng thời (kW). Điện năng năm: tích phân tổn thất điện năng cả năm 8.760h theo biểu đồ phụ tải thực tế của từng trạm (kWh/năm)."><div class="font-bold ${s.loss_saved_kw >= 0 ? 'text-emerald-700' : 'text-rose-700'}">ΔP giờ đỉnh: ${s.loss_saved_kw >= 0 ? `Giảm ${s.loss_saved_kw}` : `Tăng +${Math.abs(s.loss_saved_kw)}`} kW</div><div class="text-[10.5px] font-semibold ${s.loss_saved_kwh_year >= 0 ? 'text-emerald-700' : 'text-rose-700'}">Điện năng năm: ${s.loss_saved_kwh_year >= 0 ? `Tiết kiệm ${s.loss_saved_kwh_year}` : `Tăng +${Math.abs(s.loss_saved_kwh_year)}`} kWh/năm</div></td>
                  <td class="p-2 text-[11px]">${_buildLvScientificVerdictHtml(s, d)}</td>
                </tr>`;
    }).join('')}
          </tbody>
        </table>
      </div>
    </div>`;
}

function setLvDetailSubTab(tab) {
  lvTabState.detailSubTab = tab;
  _renderLvScenarioDetailPanel();
  if (tab !== 'explain') {
    const idx = lvTabState.activeScenario?.type === 'ranked' ? lvTabState.activeScenario.index : 0;
    _loadLvScenarioDetail(idx);
  }
}

async function _loadLvScenarioDetail(idx) {
  const d = lvTabState.data;
  if (!d) return;
  if (lvTabState.scenarioDetailCache[idx]) {
    _renderLvScenarioDetailPanel();
    return;
  }
  const sc = (d.all_scenarios || [])[idx] || _getLvActiveScenario(d);
  if (!sc) return;
  try {
    const res = await fetch('/api/capacity/lv-scenario-detail', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ma_diem_do: d.station.ma_diem_do,
        mode: lvTabState.mode,
        radius_m: lvTabState.radius,
        target_load_pct: lvTabState.targetPct,
        wire_type: lvTabState.wire,
        branch_wire: lvTabState.branchWire,
        feeder_wires: lvTabState.feederWires,
        span_wires: Object.values(lvTabState.simSpanWires || {}),
        extra_topo_overrides_by_station: typeof _lvGetStudioOverridesForTransfer === 'function' ? _lvGetStudioOverridesForTransfer() : {},
        scenario_index: idx,
        cuts: sc.cuts || [],
      }),
    });
    if (res.ok) {
      lvTabState.scenarioDetailCache[idx] = await res.json();
      _renderLvScenarioDetailPanel();
    }
  } catch (e) {
    console.warn('lv-scenario-detail error:', e);
  }
}

async function exportLvScenarioDocx() {
  const d = lvTabState.data;
  if (!d) return;
  const idx = lvTabState.activeScenario?.type === 'ranked' ? lvTabState.activeScenario.index : 0;
  const sc = _getLvActiveScenario(d);
  try {
    const res = await fetch('/api/capacity/lv-export-docx', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ma_diem_do: d.station.ma_diem_do,
        mode: lvTabState.mode,
        radius_m: lvTabState.radius,
        target_load_pct: lvTabState.targetPct,
        wire_type: lvTabState.wire,
        branch_wire: lvTabState.branchWire,
        feeder_wires: lvTabState.feederWires,
        span_wires: Object.values(lvTabState.simSpanWires || {}),
        extra_topo_overrides_by_station: typeof _lvGetStudioOverridesForTransfer === 'function' ? _lvGetStudioOverridesForTransfer() : {},
        scenario_index: lvTabState.activeScenario?.type === 'ranked' ? idx : null,
        cuts: sc?.cuts || [],
      }),
    });
    if (!res.ok) throw new Error('Lỗi xuất Word .docx');
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `Bao_cao_San_tai_${d.station.ma_diem_do}_PA${(sc?.rank || 1)}.docx`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  } catch (err) {
    alert(err.message || 'Không thể xuất file Word .docx');
  }
}

async function saveLvScenarioPlan() {
  const d = lvTabState.data;
  if (!d) return;
  const sc = _getLvActiveScenario(d);
  if (!sc) return;
  try {
    const res = await fetch('/api/capacity/lv-save-plan', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ma_diem_do: d.station.ma_diem_do,
        scenario_rank: sc.rank || 1,
        priority_tier: sc.priority_tier || 1,
        summary_text: (sc.explanation && sc.explanation.summary_text) || '',
        scenario_json: JSON.stringify(sc),
      }),
    });
    if (!res.ok) throw new Error('Lỗi lưu phương án');
    alert(`Đã chốt & lưu Phương án #${sc.rank || 1} cho trạm ${d.station.ten_tba}!`);
  } catch (err) {
    alert(err.message || 'Không thể lưu phương án');
  }
}

function _renderLvScenarioDetailPanel() {
  const host = document.getElementById('lvScenarioDetailPanel');
  const d = lvTabState.data;
  const sc = _getLvActiveScenario(d);
  if (!host || !d || !sc) {
    if (host) host.innerHTML = '';
    return;
  }
  const idx = lvTabState.activeScenario?.type === 'ranked' ? lvTabState.activeScenario.index : 0;
  const detail = lvTabState.scenarioDetailCache[idx];
  const subTab = lvTabState.detailSubTab || 'explain';
  const exp = sc.explanation || {};

  let bodyHtml = '';
  if (subTab === 'explain') {
    bodyHtml = `
      <div class="p-4 space-y-3 text-xs">
        <div class="rounded-lg bg-slate-50 border border-slate-200 p-3 leading-relaxed">
          <div class="font-bold text-[#164397] mb-1">1. Phân tích Vật lý &amp; Hiệu quả TTĐN năm (${_lvEsc(sc.verdict || exp.verdict || '')})</div>
          <div class="text-slate-700">${_lvEsc(exp.summary_text || 'Đang dùng thông số từ phương án đã chọn.')}</div>
        </div>
        ${(exp.steps || []).length ? `
          <div class="rounded-lg bg-slate-50 border border-slate-200 p-3 space-y-1">
            <div class="font-bold text-[#164397]">2. Chi tiết Thao tác Từng Điểm cắt &amp; Cầu nối</div>
            ${exp.steps.map(st => `<div class="text-slate-700">• ${_lvEsc(st)}</div>`).join('')}
          </div>` : ''}
      </div>`;
  } else if (!detail) {
    bodyHtml = `<div class="p-6 text-center text-xs text-slate-500">⏳ Đang tính chi tiết Trước → Sau cho từng đoạn dây và khách hàng...</div>`;
    _loadLvScenarioDetail(idx);
  } else if (subTab === 'spans_a') {
    const rows = detail.edges_a_comparison || [];
    bodyHtml = `
      <div class="overflow-x-auto max-h-[380px] overflow-y-auto">
        <table class="w-full text-xs">
          <thead class="bg-slate-50 border-b sticky top-0">
            <tr><th class="p-2 text-right">STT</th><th class="p-2 text-left">Từ → Đến</th><th class="p-2 text-left">Lộ</th><th class="p-2 text-left">Dây</th><th class="p-2 text-right">Dài (m)</th><th class="p-2 text-right">Dòng I Trước→Sau (A)</th><th class="p-2 text-right">% Tải</th><th class="p-2 text-right">ΔU Trước→Sau (%)</th><th class="p-2 text-left">Trạng thái</th></tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            ${rows.map((e, i) => `
              <tr class="${e.is_removed ? 'bg-amber-50/60 text-slate-500' : ''}">
                <td class="p-1.5 text-right num">${i + 1}</td>
                <td class="p-1.5 font-semibold">${_lvEsc(e.from)} → ${_lvEsc(e.to)}</td>
                <td class="p-1.5">${_lvEsc(e.feeder)}</td>
                <td class="p-1.5">${_lvEsc(e.wire_type)}</td>
                <td class="p-1.5 text-right num">${e.length_m}</td>
                <td class="p-1.5 text-right num">${e.i_before} → <b>${e.i_after}</b></td>
                <td class="p-1.5 text-right num">${e.loading_before}% → <b>${e.loading_after}%</b></td>
                <td class="p-1.5 text-right num">${e.vdrop_before}% → <b>${e.vdrop_after}%</b></td>
                <td class="p-1.5">${e.is_removed ? '✂️ Cắt chuyển' : 'Vận hành'}</td>
              </tr>`).join('')}
          </tbody>
        </table>
      </div>`;
  } else if (subTab === 'spans_b') {
    const bList = detail.edges_b_comparisons || [];
    bodyHtml = bList.map(eb => `
      <div class="border-t border-slate-200">
        <div class="bg-emerald-50 px-3 py-1.5 font-bold text-xs text-emerald-900">Trạm nhận: ${_lvEsc(eb.ten_tba)} (${eb.edges.length} đoạn dây)</div>
        <div class="overflow-x-auto max-h-[300px] overflow-y-auto">
          <table class="w-full text-xs">
            <thead class="bg-slate-50 border-b sticky top-0">
              <tr><th class="p-2 text-right">STT</th><th class="p-2 text-left">Từ → Đến</th><th class="p-2 text-left">Lộ</th><th class="p-2 text-left">Dây</th><th class="p-2 text-right">Dài (m)</th><th class="p-2 text-right">Dòng I Trước→Sau (A)</th><th class="p-2 text-right">% Tải</th><th class="p-2 text-right">ΔU Trước→Sau (%)</th></tr>
            </thead>
            <tbody class="divide-y divide-slate-100">
              ${eb.edges.map((e, i) => `
                <tr class="${e.i_after > e.i_before + 0.5 ? 'bg-rose-50/40' : ''}">
                  <td class="p-1.5 text-right num">${i + 1}</td>
                  <td class="p-1.5 font-semibold">${_lvEsc(e.from)} → ${_lvEsc(e.to)}</td>
                  <td class="p-1.5">${_lvEsc(e.feeder)}</td>
                  <td class="p-1.5">${_lvEsc(e.wire_type)}</td>
                  <td class="p-1.5 text-right num">${e.length_m}</td>
                  <td class="p-1.5 text-right num">${e.i_before} → <b>${e.i_after}</b></td>
                  <td class="p-1.5 text-right num">${e.loading_before}% → <b class="${e.loading_after > 100 ? 'text-rose-700' : ''}">${e.loading_after}%</b></td>
                  <td class="p-1.5 text-right num">${e.vdrop_before}% → <b class="${e.vdrop_after > 10 ? 'text-rose-700' : ''}">${e.vdrop_after}%</b></td>
                </tr>`).join('')}
            </tbody>
          </table>
        </div>
      </div>`).join('') || '<div class="p-4 text-xs text-slate-500">Không có dữ liệu trạm nhận.</div>';
  } else if (subTab === 'customers') {
    const custs = detail.transferred_customers || [];
    bodyHtml = `
      <div class="overflow-x-auto max-h-[380px] overflow-y-auto">
        <table class="w-full text-xs">
          <thead class="bg-slate-50 border-b sticky top-0">
            <tr><th class="p-2 text-right">STT</th><th class="p-2 text-left">Mã ĐĐ</th><th class="p-2 text-left">Tên khách hàng</th><th class="p-2 text-left">Cột</th><th class="p-2 text-center">Pha</th><th class="p-2 text-right">kWh kỳ</th><th class="p-2 text-right">P_avg</th><th class="p-2 text-right">P_max</th><th class="p-2 text-left">Cắt tại &amp; Cầu nối</th><th class="p-2 text-left">Trạm nhận</th></tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            ${custs.map((cu, i) => `
              <tr>
                <td class="p-1.5 text-right num">${i + 1}</td>
                <td class="p-1.5 font-mono text-[11px]">${_lvEsc(cu.ma_kh)}</td>
                <td class="p-1.5 font-semibold">${_lvEsc(cu.ten_kh)}</td>
                <td class="p-1.5">${_lvEsc(cu.so_cot)}</td>
                <td class="p-1.5 text-center">${_lvEsc(cu.pha)}</td>
                <td class="p-1.5 text-right num">${cu.kwh_ky}</td>
                <td class="p-1.5 text-right num">${cu.p_avg_kw}</td>
                <td class="p-1.5 text-right num">${cu.p_max_kw}</td>
                <td class="p-1.5 text-[11px]">${_lvEsc(cu.cut_pole)} (${_lvEsc(cu.tie_label)})</td>
                <td class="p-1.5 text-[11px]">${_lvEsc(cu.target_name)}</td>
              </tr>`).join('')}
          </tbody>
        </table>
      </div>`;
  }

  host.innerHTML = `
    <div class="bg-white rounded-xl border border-[#164397]/40 shadow-sm overflow-hidden">
      <div class="bg-[#164397]/5 border-b border-slate-200 px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs">
        <div class="font-bold text-[#164397]">🔎 Diễn giải &amp; Kiểm kê Chi tiết: ${_lvEsc(sc.label)}</div>
        <div class="flex flex-wrap items-center gap-1.5">
          ${[
      ['explain', '📋 Diễn giải Vật lý'],
      ['spans_a', '🔌 Đoạn dây Trạm A (Trước→Sau)'],
      ['spans_b', '🔌 Đoạn dây Trạm Nhận (Trước→Sau)'],
      ['customers', '👥 Toàn bộ KH Chuyển'],
    ].map(([tKey, tLbl]) => `<button type="button" onclick="setLvDetailSubTab('${tKey}')" class="px-2.5 py-1 rounded font-semibold cursor-pointer ${subTab === tKey ? 'bg-[#164397] text-white' : 'bg-white border border-slate-300 text-slate-700 hover:bg-slate-50'}" data-tip="Chuyển giữa các tab chi tiết của phương án đang chọn: Giải trình kỹ thuật, Phiếu thao tác hoặc Dự trù vật tư.">${tLbl}</button>`).join('')}
          <button type="button" onclick="saveLvScenarioPlan()" class="px-2.5 py-1 rounded bg-[#164397] hover:bg-blue-900 text-white font-bold cursor-pointer" data-tip="Lưu phương án san tải này vào kho theo dõi thực thi (tự động trừ phần headroom đã cam kết).">💾 Chốt phương án</button>
          <button type="button" onclick="exportLvScenarioDocx()" class="px-2.5 py-1 rounded bg-emerald-600 hover:bg-emerald-700 text-white font-bold cursor-pointer" data-tip="Xuất phiếu phương án kỹ thuật &amp; thao tác của kịch bản đang chọn ra file Word (.doc).">📥 Xuất Word (.docx) Chi tiết</button>
        </div>
      </div>
      ${bodyHtml}
    </div>`;
}

function selectLvCutOption(idx) {
  selectLvScenario('single', idx);
}

function selectLvPoleForInspection(soCot) {
  lvTabState.selectedPole = soCot;
  const cuts = lvTabState.data?.cut_options || [];
  const matchIdx = cuts.findIndex(c => c.so_cot === soCot);
  lvTabState.selectedCutIdx = matchIdx >= 0 ? matchIdx : -1;
  document.querySelectorAll('[id^="lvCutRow_"]').forEach((tr, i) => {
    tr.classList.toggle('bg-amber-50/70', i === lvTabState.selectedCutIdx);
    tr.classList.toggle('ring-1', i === lvTabState.selectedCutIdx);
  });
  _renderLvLeafletMap(lvTabState.data);
  _renderLvTopologyTree(lvTabState.data);
  _renderLvBranchInspector();
  _renderLvScientificReport();
}

function _renderLvScientificReport() {
  const box = document.getElementById('lvScientificReport');
  const d = lvTabState.data;
  if (!box || !d) return;
  const st = d.station || {};
  const sp = d.spec_detail || { wire_type: d.wire_type, material: 'Al', temp_factor: 1.1209, r20: 0.493, r50: 0.5526, x1: 0.09, ampacity: 210 };
  const sc = _getLvActiveScenario(d);
  const vt = d.vt12_ratios || [0.42, 0.55, 0.72, 0.78, 0.75, 0.95];
  const vtNames = ['h1 (21h–04h, 8h)', 'h2 (05h–06h, 2h)', 'h3 (07h–10h, 4h)', 'h4 (11h–12h, 2h)', 'h5 (13h–16h, 4h)', 'h6 (17h–20h, 4h)'];
  const realFeeders = (d.feeders || []).filter(f => f.feeder !== 'TBA_TU');
  const todayStr = new Date().toLocaleDateString('vi-VN');

  const feederTableHtml = realFeeders.length ? `
    <div class="overflow-x-auto">
      <table class="w-full text-[11px] border border-slate-200 rounded-lg overflow-hidden">
        <thead class="bg-slate-100 text-slate-700">
          <tr>
            <th class="p-2 text-left">Xuất tuyến</th>
            <th class="p-2 text-right">Dài (km)</th>
            <th class="p-2 text-right">Cột / KH</th>
            <th class="p-2 text-right">Tải (kVA)</th>
            <th class="p-2 text-left">Tiết diện &amp; Nguồn</th>
            <th class="p-2 text-right">I<sub>đầu</sub> / I<sub>đm</sub></th>
            <th class="p-2 text-right">ΔU<sub>BFS</sub></th>
            <th class="p-2 text-right">ΔU<sub>Doxa2</sub></th>
            <th class="p-2 text-right">ΔP (kW)</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-100">
          ${realFeeders.map(f => {
    const lPct = f.loading_pct ?? 0;
    const lCls = lPct > 90 ? 'text-rose-600 font-bold' : (lPct > 75 ? 'text-amber-700 font-semibold' : 'text-emerald-700');
    const vObs = f.vdrop_obs_pct != null ? `${f.vdrop_obs_pct}% <span class="text-[9px] text-slate-400">(${_lvEsc(f.vdrop_obs_pole || '')}, ${f.vdrop_obs_count || 0}m)</span>` : '<span class="text-slate-400">—</span>';
    return `<tr>
              <td class="p-2 font-bold text-[#164397]">Lộ ${_lvEsc(f.feeder)}</td>
              <td class="p-2 text-right num">${f.length_km ?? '—'}</td>
              <td class="p-2 text-right num">${f.pole_count} / ${f.cust_count}</td>
              <td class="p-2 text-right num font-semibold">${f.allocated_kva}</td>
              <td class="p-2"><code>${_lvEsc(f.wire_type)}</code> <span class="text-[10px] text-slate-500">(${_lvEsc(f.wire_source)})</span></td>
              <td class="p-2 text-right num ${lCls}">${f.i_head_a ?? 0}/${f.i_ampacity_a ?? 210}A (${lPct}%)</td>
              <td class="p-2 text-right num font-semibold ${(f.max_vdrop_pct || 0) > 7 ? 'text-rose-600' : ''}">${f.max_vdrop_pct ?? 0}%</td>
              <td class="p-2 text-right num">${vObs}</td>
              <td class="p-2 text-right num font-bold">${f.loss_kw}</td>
            </tr>`;
  }).join('')}
        </tbody>
      </table>
    </div>` : '';

  const bm2MismatchAlerts = realFeeders.filter(f => (f.wire_source || '').includes('Lệch BM2'));
  const mismatchHtml = bm2MismatchAlerts.length ? `
    <div class="bg-amber-50 border border-amber-300 rounded-lg p-2.5 text-[11px] text-amber-900">
      <b>⚠️ Phát hiện Sai lệch Hồ sơ BM2 2027 qua Đo xa Doxa2:</b> ${bm2MismatchAlerts.map(f => `<b>Lộ ${_lvEsc(f.feeder)}</b> (${_lvEsc(f.wire_source)} → thực tế tính theo <b>${_lvEsc(f.wire_type)}</b> tại cột ${_lvEsc(f.vdrop_obs_pole || 'cuối lộ')})`).join('; ')}.
    </div>` : '';

  const nbTargetCodes = new Set((sc?.cuts || []).map(c => c.target_code).filter(Boolean));
  const nbGridsReport = (d.neighbor_grids || []).filter(ng => nbTargetCodes.has(ng.ma_diem_do) && (ng.feeders || []).length);
  const nbFeedersHtml = nbGridsReport.map(ng => {
    const nFeeders = (ng.feeders || []).filter(f => f.feeder !== 'TBA_TU');
    return `
      <div class="space-y-1 pt-1">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="text-[11px] font-bold text-emerald-800">• ${_lvEsc(ng.ten_tba)} (${_lvEsc(ng.ma_diem_do)}) — Doxa2: ${ng.doxa2_actual_count ?? 0}/${ng.total_cust_count ?? 0} KH • cosφ: ${ng.cosphi ?? 0.95} • ΔP lưới: ${ng.total_loss_kw ?? 0} kW${ng.loss_band ? ` (Biên độ: ${ng.loss_band.min_kw}–${ng.loss_band.max_kw} kW)` : ''} • ΔU max: ${ng.max_vdrop_pct ?? 0}%</div>
          <button type="button" onclick="openLvWireEditorModal('ALL', '${_lvEsc(ng.ma_diem_do)}')" class="px-2 py-0.5 rounded bg-emerald-50 hover:bg-emerald-100 border border-emerald-300 text-emerald-800 text-[10px] font-bold cursor-pointer" data-tip="Mở bảng chỉnh sửa tiết diện dây dẫn theo lộ hoặc từng khoảng cột cho trạm này.">✏️ Sửa dây ${_lvEsc(ng.ten_tba)}</button>
        </div>
        <div class="overflow-x-auto">
          <table class="w-full text-[11px] border border-emerald-200 rounded-lg overflow-hidden">
            <thead class="bg-emerald-50 text-emerald-900">
              <tr><th class="p-1.5 text-left">Xuất tuyến</th><th class="p-1.5 text-right">Dài (km)</th><th class="p-1.5 text-right">Tải (kVA)</th><th class="p-1.5 text-left">Tiết diện &amp; Nguồn</th><th class="p-1.5 text-right">I<sub>đầu</sub>/I<sub>đm</sub></th><th class="p-1.5 text-right">ΔU<sub>BFS</sub></th><th class="p-1.5 text-right">ΔU<sub>Doxa2</sub></th><th class="p-1.5 text-right">ΔP (kW)</th></tr>
            </thead>
            <tbody class="divide-y divide-emerald-100">
              ${nFeeders.map(f => `<tr>
                <td class="p-1.5 font-bold text-emerald-800">Lộ ${_lvEsc(f.feeder)}</td>
                <td class="p-1.5 text-right num">${f.length_km ?? '—'}</td>
                <td class="p-1.5 text-right num font-semibold">${f.allocated_kva}</td>
                <td class="p-1.5"><code>${_lvEsc(f.wire_type)}</code> <span class="text-[10px] text-slate-500">(${_lvEsc(f.wire_source)})</span></td>
                <td class="p-1.5 text-right num">${f.i_head_a ?? 0}/${f.i_ampacity_a ?? 210}A (${f.loading_pct ?? 0}%)</td>
                <td class="p-1.5 text-right num">${f.max_vdrop_pct ?? 0}%</td>
                <td class="p-1.5 text-right num">${f.vdrop_obs_pct != null ? `${f.vdrop_obs_pct}%` : '—'}</td>
                <td class="p-1.5 text-right num font-bold">${f.loss_kw}</td>
              </tr>`).join('')}
            </tbody>
          </table>
        </div>
      </div>`;
  }).join('');

  // Engineering Safety Checklist & Material Estimate for Active Scenario
  const maxBafter = sc ? Math.max(...(sc.cuts || []).map(c => Number(c.cum_b_after_pct ?? c.b_after_pct ?? 0)), 0) : 0;
  const maxTieVdrop = sc ? Math.max(...(sc.cuts || []).map(c => Number(c.tie_vdrop_pct ?? 0)), 0) : 0;
  const totalDistM = sc ? (sc.cuts || []).reduce((acc, c) => acc + Number(c.distance_m || 0), 0) : 0;
  const estWireM = Math.round(totalDistM * 1.15);
  const maxLineLoad = realFeeders.length ? Math.max(...realFeeders.map(f => Number(f.loading_pct || 0))) : 0;
  const imbCut = sc ? (sc.cuts || []).find(c => (c.b_imbalance_pct || 0) > 20 && c.b_lightest_phase) : null;

  const recvNames = [...new Set((sc?.cuts || []).map(c => c.target_name).filter(Boolean))].join(', ') || 'TBA lân cận';
  const sbRows = sc?.station_breakdown || [];
  const srcSb = sbRows.find(r => r.role === 'source');
  const tgtSbs = sbRows.filter(r => r.role === 'target');
  const vdropAbef = srcSb?.vdrop_before_pct ?? sc?.vdrop_a_before_pct ?? d.max_vdrop_before_pct ?? 0;
  const vdropAaft = srcSb?.vdrop_after_pct ?? sc?.vdrop_a_after_pct ?? vdropAbef;
  const maxBvdAfter = tgtSbs.length ? Math.max(...tgtSbs.map(r => Number(r.vdrop_after_pct || 0))) : null;
  const savedVndYear = Math.round((sc?.loss_saved_kwh_year || 0) * 2100);
  const checklistHtml = sc ? `
    <div class="space-y-1.5">
      <div class="font-bold text-slate-900">4. Thẩm định An toàn Vận hành (5 Tiêu chí EVN) &amp; Dự toán Thao tác</div>
      <div class="grid grid-cols-1 md:grid-cols-2 gap-2">
        <div class="border border-slate-200 rounded-lg p-2.5 bg-slate-50 space-y-1 text-[11px]">
          <div class="font-bold text-slate-800 mb-1">✅ Checklist An toàn Kỹ thuật</div>
          <div>${sc.a_after_pct <= 80 ? '✅ <b class="text-emerald-700">ĐẠT</b>' : '⚠️ <b class="text-amber-700">CẦN BỔ SUNG</b>'} — Mang tải <b>${_lvEsc(st.ten_tba)}</b> sau cắt: <b>${sc.a_after_pct}%</b> (Ngưỡng ≤ 80%)</div>
          <div>${maxBafter <= 80 ? '✅ <b class="text-emerald-700">ĐẠT</b>' : '❌ <b class="text-rose-700">QUÁ NGƯỠNG</b>'} — Mang tải <b>${_lvEsc(recvNames)}</b> sau nhận: <b>${maxBafter}%</b> (Ngưỡng ≤ 80%)</div>
          <div>${maxLineLoad <= 85 ? '✅ <b class="text-emerald-700">ĐẠT</b>' : '⚠️ <b class="text-amber-700">CAO</b>'} — Mang tải nhiệt dây trục <b>${_lvEsc(st.ten_tba)}</b>: <b>${maxLineLoad}% I<sub>đm</sub></b></div>
          <div>${vdropAaft <= 7.0 && (maxBvdAfter == null || maxBvdAfter <= 7.0) ? '✅ <b class="text-emerald-700">ĐẠT</b>' : '⚠️ <b class="text-amber-700">VƯỢT NGƯỠNG 7%</b>'} — Sụt áp <b>${_lvEsc(st.ten_tba)}</b>: <b>${vdropAbef}% → ${vdropAaft}%</b>${maxBvdAfter != null ? ` • <b>${_lvEsc(recvNames)}</b> sau nhận: <b>${maxBvdAfter}%</b>` : ''} • Cầu nối: <b>${maxTieVdrop}%</b></div>
          <div>${imbCut ? `💡 <b class="text-sky-700">CÂN PHA</b> — <b>${_lvEsc(imbCut.target_name)}</b> lệch pha ${imbCut.b_imbalance_pct}%, ưu tiên đấu vào <b>Pha ${_lvEsc(imbCut.b_lightest_phase)}</b>` : `✅ <b class="text-emerald-700">ĐẠT</b> — <b>${_lvEsc(recvNames)}</b> cân bằng pha ổn định`}</div>
        </div>
        <div class="border border-slate-200 rounded-lg p-2.5 bg-slate-50 space-y-1 text-[11px]">
          <div class="font-bold text-slate-800 mb-1">🧰 Phiếu Thao tác &amp; Dự toán Vật tư Sơ bộ</div>
          <div>• <b>Khối lượng dây dự kiến:</b> ~<b>${estWireM} m</b> cáp vặn xoắn ABC (${totalDistM} m tuyến × 1.15 độ võng), <b>${(sc.cuts || []).length * 4}</b> bộ ghíp/kẹp rẽ nhánh đồng-nhôm.</div>
          <div>• <b>Bước 1:</b> Thông báo ngừng điện nhánh cắt chuyển (${sc.transfer_cust} KH của ${_lvEsc(st.ten_tba)}).</div>
          <div>• <b>Bước 2:</b> Mở lèo cô lập tại ${(sc.cuts || []).map(c => `<b>${_lvEsc(c.so_cot)}</b>`).join(', ')} phía <b>${_lvEsc(st.ten_tba)}</b>.</div>
          <div>• <b>Bước 3:</b> Kiểm tra đồng vị pha &amp; đóng lèo nhận điện từ <b>${_lvEsc(recvNames)}</b> tại ${(sc.cuts || []).map(c => `<b>${_lvEsc(c.tie_pole_a)} ↔ ${_lvEsc(c.tie_pole_b || c.target_name)}</b>`).join('; ')}.</div>
        </div>
      </div>
    </div>` : '';

  const breakdownTableHtml = sbRows.length ? `
    <div class="overflow-x-auto">
      <table class="w-full text-[11px] border border-slate-200 rounded-lg overflow-hidden">
        <thead class="bg-slate-100 text-slate-700">
          <tr>
            <th class="p-1.5 text-left">Trạm biến áp (Vai trò)</th>
            <th class="p-1.5 text-right">cosφ / k<sub>kcb</sub></th>
            <th class="p-1.5 text-right">Tải kVA (Trước → Sau)</th>
            <th class="p-1.5 text-right">% MBA (Trước → Sau)</th>
            <th class="p-1.5 text-right">ΔU<sub>max</sub> (Trước → Sau)</th>
            <th class="p-1.5 text-right">ΔP lưới (Trước → Sau)</th>
            <th class="p-1.5 text-right">ΔP Cu MBA (Trước → Sau)</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-100">
          ${sbRows.map(r => {
    const isSrc = r.role === 'source';
    const badge = isSrc
      ? '<span class="px-1.5 py-0.5 rounded bg-rose-100 text-rose-800 text-[9px] font-bold">San tải</span>'
      : '<span class="px-1.5 py-0.5 rounded bg-emerald-100 text-emerald-800 text-[9px] font-bold">Nhận tải</span>';
    return `<tr>
              <td class="p-1.5 font-semibold">${_lvEsc(r.ten_tba)} <span class="text-[10px] text-slate-500">(${_lvEsc(r.ma_diem_do)})</span> ${badge}</td>
              <td class="p-1.5 text-right num">${r.cosphi} / ${r.k_kcb ?? 1.0}</td>
              <td class="p-1.5 text-right num">${r.before_kva} → <b>${r.after_kva}</b> / ${r.sdm_kva}</td>
              <td class="p-1.5 text-right num ${r.after_pct <= 80 ? 'text-emerald-700 font-bold' : 'text-amber-700 font-bold'}">${r.before_pct}% → ${r.after_pct}%</td>
              <td class="p-1.5 text-right num">${r.vdrop_before_pct}% → <b>${r.vdrop_after_pct}%</b></td>
              <td class="p-1.5 text-right num">${r.grid_loss_before_kw} → <b>${r.grid_loss_after_kw}</b> kW${r.tie_loss_kw > 0 ? ` <span class="text-[9px] text-slate-500">(gồm cầu nối ${r.tie_loss_kw})</span>` : ''}</td>
              <td class="p-1.5 text-right num">${r.mba_cu_before_kw} → <b>${r.mba_cu_after_kw}</b> kW</td>
            </tr>`;
  }).join('')}
          <tr class="bg-emerald-50/80 font-bold">
            <td class="p-1.5" colspan="5">TỔNG TỔN THẤT CỤM (${sbRows.length} TBA: Lưới + Cầu nối + Đồng MBA) &amp; HIỆU QUẢ TTĐN năm</td>
            <td class="p-1.5 text-right num" colspan="2">${sc.total_loss_before_kw} → ${sc.total_loss_after_kw} kW (<span class="${sc.loss_saved_kw >= 0 ? 'text-emerald-700' : 'text-amber-700'}">${sc.loss_saved_kw >= 0 ? `Giảm ${sc.loss_saved_kw} kW` : `Tăng +${Math.abs(sc.loss_saved_kw)} kW`}</span> • ${Math.abs(sc.loss_saved_kwh_year || 0).toLocaleString('vi-VN')} kWh/năm ≈ ${Math.abs(savedVndYear).toLocaleString('vi-VN')} đ/năm)</td>
          </tr>
        </tbody>
      </table>
    </div>` : '';

  const cutSectionHtml = sc && (sc.cuts || []).length ? `
    <div class="space-y-2">
      <div class="font-bold text-slate-900">3. Luận chứng Kịch bản Đang chọn: <span class="text-[#164397]">${_lvEsc(sc.label)}</span></div>
      <div class="bg-slate-50 border border-slate-200 rounded-lg p-3 text-xs space-y-1.5">
        ${sc.cuts.map((c, idx) => `
          <div>• <b>Điểm cắt #${idx + 1} (Cột ${_lvEsc(c.so_cot)} — Lộ ${_lvEsc(c.feeder)}):</b> Mở lèo tách <b>${c.downstream_count || (c.downstream_poles || []).length} cột</b> mang tải <b>${c.transfer_kva} kVA</b> (${c.transfer_cust} KH) → Đóng chuyển sang <b>${_lvEsc(c.target_name)}</b> (${_lvEsc(c.target_code)}) qua cầu nối <b>${_lvEsc(c.tie_pole_a)} ↔ ${_lvEsc(c.tie_pole_b || c.target_name)}</b> (${c.distance_m} m${c.cum_b_after_pct != null ? `; Tải B cộng dồn: ${c.cum_b_before_pct}% → <b>${c.cum_b_after_pct}%</b>` : ''}).</div>
        `).join('')}
      </div>
      ${breakdownTableHtml}
      <div class="grid grid-cols-1 md:grid-cols-2 gap-3 pt-1">
        <div class="border border-slate-200 rounded-lg p-2.5 bg-white">
          <div class="text-[11px] font-bold text-slate-700 mb-1">📊 So sánh Tải MBA (%) &amp; Tổn thất (kW) Trước ↔ Sau</div>
          <div class="h-44"><canvas id="lvSciChartCompare"></canvas></div>
        </div>
        <div class="border border-slate-200 rounded-lg p-2.5 bg-white">
          <div class="text-[11px] font-bold text-slate-700 mb-1">📈 Đồ thị Phụ tải TBA ${_lvEsc(st.ten_tba)} theo 6 khung giờ TTĐN năm (% Mang tải)</div>
          <div class="h-44"><canvas id="lvSciChartVt12"></canvas></div>
        </div>
      </div>
    </div>
    ${checklistHtml}
    <div class="bg-blue-50 border border-blue-200 rounded-lg p-3 text-xs space-y-1.5">
      <div class="font-bold text-[#164397]">5. Kết luận &amp; Kiến nghị Kỹ thuật – Vận hành</div>
      <div>${(() => {
      const t = Number(sc.priority_tier || 4);
      const cutsBrief = (sc.cuts || []).map(c => `<b>${_lvEsc(c.so_cot)}</b> → <b>${_lvEsc(c.target_name)}</b> (${_lvEsc(c.tie_pole_a)}↔${_lvEsc(c.tie_pole_b || c.target_name)}, ${c.distance_m}m)`).join('; ');
      const lossTxt = sc.loss_saved_kw >= 0 ? `giảm <b>${sc.loss_saved_kw} kW</b> đỉnh` : `tăng <b>+${Math.abs(sc.loss_saved_kw)} kW</b> đỉnh`;
      const vtKwh = sc.loss_saved_kwh_year;
      const vtMoney = vtKwh !== undefined ? Math.round(Math.abs(vtKwh) * 2.1) : 0;
      const vtTxt = vtKwh !== undefined
        ? (vtKwh >= 0 ? `tiết kiệm <b>${vtKwh} kWh/năm</b> (~${vtMoney.toLocaleString('vi-VN')} nghìn đ/năm)` : `tăng thêm <b>+${Math.abs(vtKwh)} kWh/năm</b> (~${vtMoney.toLocaleString('vi-VN')} nghìn đ/năm)`)
        : '';
      const bTxt = tgtSbs.map(r => `${_lvEsc(r.ten_tba)} (${r.before_pct}% → <b>${r.after_pct}%</b>)`).join(', ');
      const opStats = `Chuyển <b>${sc.transfer_kva} kVA</b> (${sc.transfer_cust} KH) qua ${cutsBrief}. Tải <b>${_lvEsc(st.ten_tba)}</b>: <b>${sc.a_before_pct}% → ${sc.a_after_pct}%</b>; Trạm nhận: ${bTxt}; Sụt áp: <b>${vdropAbef}% → ${vdropAaft}%</b>; Tổn thất cụm: ${lossTxt}${vtTxt ? `, ${vtTxt}` : ''}.`;
      const phaseNote = imbCut ? ` Lưu ý đấu nối vào <b>Pha ${_lvEsc(imbCut.b_lightest_phase)}</b> của ${_lvEsc(imbCut.target_name)} để cân pha.` : '';
      if (t === 1) {
        return `✅ <b>KHUYẾN NGHỊ ĐÓNG CỐ ĐỊNH (Hạng 1):</b> ${opStats} Toàn bộ 5 tiêu chí tải, sụt áp, nhiệt dây và hiệu quả giảm tổn thất đều đạt chuẩn — đề xuất triển khai đóng lèo vận hành thường xuyên.${phaseNote}`;
      }
      if (t === 2) {
        return `⚡ <b>CHỈ ĐÓNG GIỜ CAO ĐIỂM / CHỐNG QUÁ TẢI (Hạng 2):</b> ${opStats} Đạt mục tiêu giảm tải và áp, nhưng đóng cố định cả năm không có lợi về tổn thất điện năng — chỉ thao tác chuyển tải trong khung giờ cao điểm hoặc khi trạm nguồn vượt ngưỡng.${phaseNote}`;
      }
      if (t === 3) {
        return `⚠️ <b>CẦN KÉO MỚI CẦU NỐI / XỬ LÝ BỔ SUNG (Hạng 3):</b> ${opStats} Phương án có hiệu quả kỹ thuật nhưng phải kéo mới khoảng <b>${estWireM} m</b> cáp ABC (${totalDistM} m tuyến > 65 m) hoặc trạm vẫn còn chạm ngưỡng — cần đối chiếu chi phí vật tư nhân công với lợi ích tiết kiệm điện trước khi duyệt.${phaseNote}`;
      }
      return `⛔ <b>KHÔNG KHUYẾN NGHỊ THỰC HIỆN (Hạng 4):</b> ${opStats} Phương án làm tăng tổn thất điện năng hoặc vi phạm giới hạn mang tải/sụt áp vận hành — không đưa vào kế hoạch thi công.`;
    })()}</div>
    </div>` : `<div class="text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded-lg p-3">Chưa có điểm cắt lèo nào thỏa mãn ngưỡng địa hình (≤ 65 m) và dung lượng dự phòng của trạm lân cận trong bán kính đã chọn.</div>`;

  const ec = d.energy_closure;
  const closureReportHtml = (ec && ec.tba_kwh > 0)
    ? `<div>• <b>Kiểm toán khép kín sản lượng đo đếm Doxa2 (${ec.days || 30} ngày):</b> Sản lượng đầu nguồn A<sub>TBA</sub> = <b>${Number(ec.tba_kwh).toLocaleString('vi-VN')} kWh</b> vs ∑A<sub>KH thực</sub> = <b>${Number(ec.cust_kwh || 0).toLocaleString('vi-VN')} kWh</b> → Tỷ lệ khép kín = <b class="${ec.is_reliable ? 'text-emerald-700' : 'text-rose-700'}">${ec.closure_pct}%</b> ${ec.is_reliable ? '(Đạt chuẩn 80%–115%)' : `(Cảnh báo lệch ${Math.abs(ec.gap_kwh || 0).toLocaleString('vi-VN')} kWh)`}.</div>`
    : '';

  const fb = d.cluster_saturation_fallback || {};
  const fbMatrix = fb.decision_matrix || [];
  const fbCuh = fb.conductor_upgrade_hint || {};
  const fbNsh = fb.new_substation_hint || {};
  const epRep = (d.mode === 'emergency_100') ? d.emergency_plan : null;
  const emReportHtml = epRep ? `
    <div class="space-y-1.5 bg-rose-50 border border-rose-300 rounded-lg p-3 text-xs">
      <div class="font-bold text-rose-900">🚨 Phương án Xử lý Sự cố Hỏng hẳn MBA (Không có máy thay — Ngưỡng khẩn cấp lân cận ${epRep.neighbor_emergency_limit_pct ?? 95}%)</div>
      <div>• <b>Cấp ngược qua lưới lân cận:</b> Khôi phục <b>${epRep.restored_pct}%</b> (${epRep.served_kva} kVA / ${epRep.served_cust} KH).</div>
      <div>• <b>Phần phụ tải còn lại cần cấp bằng phương án bổ sung:</b> <b>${epRep.unserved_kva} kVA</b> (${epRep.unserved_cust} KH${epRep.unserved_3p_cust ? `, gồm ${epRep.unserved_3p_cust} KH 3P` : ''}) ${epRep.temp_mba_kva ? `→ Bắt buộc mượn/lắp tạm <b>MBA nhỏ ≥ ${epRep.temp_mba_kva} kVA</b> (nhánh còn lại ΔU=${epRep.residual_vdrop_pct ?? 0}%, ΔP=${epRep.residual_grid_loss_kw ?? 0} kW) để cấp đủ 100% KH (không sa thải).` : '→ Lưới lân cận đã cấp đủ 100% KH.'}</div>
      ${(epRep.spare_mba_candidates || []).length ? `<div>• <b>Kho MBA dự phòng khả dụng:</b> ${(epRep.spare_mba_candidates || []).map(sp => `MBA ${sp.sdm} kVA (${sp.phase_type}, tồn ${sp.qty} máy → tải trên trạm ${sp.a_after_pct_max}% MAX)`).join('; ')}.</div>` : ''}
      ${(epRep.donor_mba_candidates || []).length ? `<div>• <b>TBA non tải gợi ý mượn/hoán đổi MBA tạm:</b> ${(epRep.donor_mba_candidates || []).map(dm => `${_lvEsc(dm.ten_tba)} (${dm.sdm} kVA, tải gốc ${dm.cur_pct}%${dm.d_offload_neighbor ? `, san 100% sang ${_lvEsc(dm.d_offload_neighbor.target_name)} ${dm.d_offload_neighbor.distance_m}m` : ''} → lắp tại trạm mang ${dm.a_after_pct_max}% MAX / ${dm.a_after_pct_p95}% P95, ΔU=${dm.total_vdrop_pct}%)`).join('; ')}.</div>` : ''}
      ${(epRep.isolation_steps || []).map(s => `<div>• ${_lvEsc(s)}</div>`).join('')}
    </div>` : '';
  const investSectionHtml = (fbMatrix.length || fb.spike_advisory || (fbCuh.top_spans || []).length) ? `
    <div class="space-y-2">
      <div class="font-bold text-slate-900">${sc && (sc.cuts || []).length ? '6' : '3'}. Ma trận So sánh &amp; Đề xuất Đầu tư Bổ sung (Kỹ thuật + CAPEX)</div>
      ${fb.spike_advisory ? `<div class="bg-amber-50 border border-amber-300 rounded-lg p-2.5 text-[11px] text-amber-900 font-semibold">⚠️ ${_lvEsc(fb.spike_advisory)}</div>` : ''}
      ${fbMatrix.length ? `
        <div class="overflow-x-auto">
          <table class="w-full text-[11px] border border-indigo-200 rounded-lg overflow-hidden">
            <thead class="bg-indigo-50 text-indigo-950">
              <tr>
                <th class="p-1.5 text-center">Hạng</th>
                <th class="p-1.5 text-left">Phương án</th>
                <th class="p-1.5 text-center">Hết quá tải</th>
                <th class="p-1.5 text-center">Đạt ΔU</th>
                <th class="p-1.5 text-right">Điện năng năm</th>
                <th class="p-1.5 text-right">CAPEX</th>
                <th class="p-1.5 text-right">Hoàn vốn</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-slate-100">
              ${fbMatrix.map(m => `
                <tr class="${m.rank === 1 ? 'bg-emerald-50/50 font-semibold' : ''}">
                  <td class="p-1.5 text-center">${m.rank === 1 ? '🥇 #1' : `#${m.rank}`}</td>
                  <td class="p-1.5">${_lvEsc(m.name)}</td>
                  <td class="p-1.5 text-center">${m.solves_overload ? `<span class="text-emerald-700 font-bold">✅ ${m.a_after_pct}%</span>` : `<span class="text-rose-700 font-bold">❌ ${m.a_after_pct}%</span>`}</td>
                  <td class="p-1.5 text-center">${m.solves_vdrop_5 ? `<span class="text-emerald-700 font-bold">✅ ${m.vdrop_after_pct}% (≤5%)</span>` : (m.solves_vdrop_10 ? `<span class="text-amber-700 font-bold">⚠️ ${m.vdrop_after_pct}% (≤10%)</span>` : `<span class="text-rose-700 font-bold">❌ ${m.vdrop_after_pct}%</span>`)}</td>
                  <td class="p-1.5 text-right num ${(m.annual_saved_kwh || 0) >= 0 ? 'text-emerald-700' : 'text-rose-700'}">${(m.annual_saved_kwh || 0) >= 0 ? '+' : ''}${Number(m.annual_saved_kwh || 0).toLocaleString('vi-VN')} kWh</td>
                  <td class="p-1.5 text-right num font-bold">${m.capex_mil != null ? `~${m.capex_mil} tr` : '—'}</td>
                  <td class="p-1.5 text-right num">${m.payback_years != null ? `~${m.payback_years} năm` : '—'}</td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>` : ''}
      ${(fbCuh.top_spans || []).length ? `<div class="text-[11px] text-slate-700">• <b>Khoảng thay dây nút cổ chai ưu tiên (cáp <code>${_lvEsc(fbCuh.target_wire || 'ABC95')}</code>):</b> ${_lvEsc((fbCuh.top_spans || []).join(' | '))}.</div>` : ''}
      ${fbNsh.suggested_pole ? `<div class="text-[11px] text-slate-700">• <b>Phương án cấy TBA mới:</b> Tâm tải đề xuất tại cột <b>${_lvEsc(fbNsh.suggested_pole)}</b> (lộ ${_lvEsc(fbNsh.feeder || '')}) — gánh <b>${fbNsh.split_kva ?? 0} kVA</b> (${fbNsh.split_cust ?? 0} KH), giảm sụt áp xuống <b>${fbNsh.vdrop_after_pct ?? 0}%</b>.</div>` : ''}
    </div>` : '';

  box.innerHTML = `
    <div id="lvSciReportCard" class="bg-white rounded-xl border border-slate-300 shadow-sm overflow-hidden">
      <div class="bg-slate-800 text-white px-4 py-2.5 flex flex-wrap items-center justify-between gap-2">
        <div>
          <div class="font-bold text-xs">📑 TỜ TRÌNH KỸ THUẬT &amp; BÁO CÁO KHOA HỌC SAN TẢI HẠ THẾ 0.4kV</div>
          <div class="text-[10px] text-slate-300">Đơn vị: Điện lực Tuy An • Trạm: ${_lvEsc(st.ten_tba)} (${_lvEsc(st.ma_diem_do)}) • Ngày lập: ${todayStr}</div>
        </div>
        <div class="flex items-center gap-1.5">
          <button type="button" onclick="exportLvScientificWord()" class="px-2.5 py-1 rounded bg-sky-500 hover:bg-sky-600 text-white text-[11px] font-bold cursor-pointer" data-tip="Xuất toàn bộ báo cáo phân tích khoa học 5 tiêu chí và phương án san tải ra file Word (.doc).">📄 Xuất Word (.doc)</button>
          <button type="button" onclick="printLvScientificReport()" class="px-2.5 py-1 rounded bg-white text-slate-900 hover:bg-slate-100 text-[11px] font-bold cursor-pointer" data-tip="Mở hộp thoại in hoặc lưu báo cáo khoa học san tải hạ thế ra file PDF.">🖨️ In / Xuất PDF</button>
        </div>
      </div>
      <div class="p-4 space-y-4 text-xs text-slate-700 leading-relaxed">
        <div class="space-y-1.5">
          <div class="font-bold text-slate-900">1. Cơ sở Dữ liệu Đo đếm &amp; Quy đổi Phụ tải (Chuẩn PSSAdept-6 + TTĐN 2027)</div>
          <div>• <b>Nguồn dữ liệu thực địa:</b> Kéo trực tiếp cấu trúc <b>${d.pole_count} cột</b> hạ thế từ TTHT GIS (${d.island_count || 0} cột ốc đảo; cột đi chung nhiều lộ được chia đều phụ tải theo đúng số lộ đi qua trên lưới nền và gom 100% trọn cụm khi cắt chuyển) và sản lượng đo đếm thực tế Doxa2 của <b>${d.doxa2_actual_count}/${d.total_cust_count} khách hàng</b> (tổng sản lượng kỳ <b>${Number(d.kwh_period_total || 0).toLocaleString('vi-VN')} kWh</b>).</div>
          ${(d.topology_anomalies || []).length ? `<div class="rounded-lg bg-amber-50 border border-amber-200 p-2.5 text-[11px] text-amber-950 space-y-1"><div class="font-bold">⚠️ Ghi chú Bất thường Sơ đồ &amp; Tiết diện dây cần lưu ý (${(d.topology_anomalies || []).length} mục):</div>${(d.topology_anomalies || []).map(a => `<div>• <b>${_lvEsc(a.title)}:</b> ${_lvEsc(a.detail)}</div>`).join('')}</div>` : ''}
          <div>• <b>Quy đổi công suất đỉnh 15 phút:</b> Áp dụng bảng Hệ số Phụ tải 5 bậc <code>HSPT_TABLE</code> (IEEE Std C57.91: <code>0.25 / 0.30 / 0.35 / 0.40</code> cho 1P và <code>0.50</code> cho 3P SXKD): <code>P<sub>max</sub> = (ΔkWh / T) / HSPT</code>.</div>
          <div>• <b>Khép kín công suất đầu nguồn (Auto-Scale Load Calibration):</b> Hiệu chỉnh hệ số đồng thời <b>k<sub>p</sub> = ${d.auto_scale_kp ?? 1.0}</b> kết hợp <b>cosφ đo thực tế TBA = ${d.cosphi_a ?? 0.95}</b> để đảm bảo phương trình bảo toàn năng lượng: <code>P<sub>TBA đo thực</sub> = ∑P<sub>cột đã hiệu chỉnh</sub> + ΔP<sub>lưới</sub></code>.</div>
          ${closureReportHtml}
        </div>

        <div class="space-y-2">
          <div class="font-bold text-slate-900">2. Thông số Lưới Hạ thế Từng Lộ, Kiểm chứng Đo xa Doxa2 &amp; Tích phân TTĐN năm</div>
          ${feederTableHtml}
          ${mismatchHtml}
          ${nbFeedersHtml}
          <div>• <b>Tổng hợp hiện trạng lưới TBA ${_lvEsc(st.ten_tba)}:</b> Tổn thất lưới = <b>${d.total_loss_before_kw ?? 0} kW</b>${d.loss_band ? ` (Biên độ ước lượng <code>ABC95–ABC50</code>: <b>${d.loss_band.min_kw} – ${d.loss_band.max_kw} kW</b>)` : ''}, sụt áp cuối nguồn max = <b>${d.max_vdrop_before_pct ?? 0}%</b>, độ tin cậy xác nhận dây = <b>${d.wire_confidence_pct ?? 0}%</b>.</div>
          <div class="flex flex-wrap items-center gap-1">• <b>Tích phân tổn thất năm theo 6 khung giờ TTĐN năm:</b> ${vtNames.map((nm, i) => `<span class="inline-block px-1.5 py-0.5 rounded bg-slate-100 border border-slate-200 text-[10px]"><b>${nm}</b>: r=<code>${Number(vt[i] ?? 0).toFixed(3)}</code></span>`).join('')} <span>⇒ giờ quy đổi <code>T<sub>eq</sub> = <b>${d.vt12_equiv_hours ?? 0} giờ/năm</b></code>.</span></div>
        </div>

        ${cutSectionHtml}
        ${emReportHtml}
        ${investSectionHtml}
      </div>
    </div>`;

  _renderLvSciCharts(d, sc);
}

function _renderLvSciCharts(d, sc) {
  if (typeof Chart === 'undefined' || !sc) return;
  ['compare', 'vt12'].forEach(k => {
    if (lvTabState.sciCharts[k]) {
      try { lvTabState.sciCharts[k].destroy(); } catch (_) { }
      lvTabState.sciCharts[k] = null;
    }
  });
  const ctx1 = document.getElementById('lvSciChartCompare');
  if (ctx1) {
    const stName = d.station?.ten_tba || 'TBA cho';
    const bFirst = (sc.cuts || [])[0] || {};
    const bName = bFirst.target_name || 'TBA nhận';
    const bAft = Math.max(...(sc.cuts || []).map(c => Number(c.cum_b_after_pct ?? c.b_after_pct ?? 0)), 0);
    lvTabState.sciCharts.compare = new Chart(ctx1, {
      type: 'bar',
      data: {
        labels: [`Tải ${stName} (%)`, `Tải ${bName} (%)`, `ΔP ${stName} (kW)`, 'Tổng ΔP cụm (kW)'],
        datasets: [
          { label: 'Trước san tải', data: [sc.a_before_pct, bFirst.b_before_pct ?? 0, sc.loss_a_before_kw, sc.total_loss_before_kw], backgroundColor: 'rgba(225, 29, 72, 0.75)' },
          { label: 'Sau san tải', data: [sc.a_after_pct, bAft, sc.loss_a_after_kw, sc.total_loss_after_kw], backgroundColor: 'rgba(16, 185, 129, 0.8)' },
        ],
      },
      options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { position: 'bottom', labels: { boxWidth: 12, font: { size: 10 } } } }, scales: { y: { beginAtZero: true } } },
    });
  }
  const ctx2 = document.getElementById('lvSciChartVt12');
  if (ctx2) {
    const vt = d.vt12_ratios || [0.42, 0.55, 0.72, 0.78, 0.75, 0.95];
    const maxR = Math.max(...vt, 0.01);
    const befData = vt.map(r => Number(((r / maxR) * sc.a_before_pct).toFixed(1)));
    const aftData = vt.map(r => Number(((r / maxR) * sc.a_after_pct).toFixed(1)));
    lvTabState.sciCharts.vt12 = new Chart(ctx2, {
      type: 'line',
      data: {
        labels: ['h1 (21-04h)', 'h2 (05-06h)', 'h3 (07-10h)', 'h4 (11-12h)', 'h5 (13-16h)', 'h6 (17-20h)'],
        datasets: [
          { label: 'Trước (%)', data: befData, borderColor: '#e11d48', backgroundColor: 'rgba(225,29,72,0.1)', tension: 0.3, fill: true },
          { label: 'Sau (%)', data: aftData, borderColor: '#10b981', backgroundColor: 'rgba(16,185,129,0.1)', tension: 0.3, fill: true },
        ],
      },
      options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { position: 'bottom', labels: { boxWidth: 12, font: { size: 10 } } } }, scales: { y: { beginAtZero: true } } },
    });
  }
}

function exportLvScientificWord() {
  const card = document.getElementById('lvSciReportCard');
  if (!card) return;
  const st = lvTabState.data?.station || {};
  const clone = card.cloneNode(true);
  clone.querySelectorAll('button, canvas').forEach(el => el.remove());
  const html = `<html xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w="urn:schemas-microsoft-com:office:word" xmlns="http://www.w3.org/TR/REC-html40">
    <head><meta charset="utf-8"><style>body{font-family:'Times New Roman',serif;font-size:12pt;line-height:1.45} table{width:100%;border-collapse:collapse;margin:8pt 0} th,td{border:1px solid #64748b;padding:4pt 6pt;font-size:10.5pt} th{background:#e2e8f0}</style></head>
    <body>${clone.innerHTML}</body></html>`;
  const blob = new Blob(['\ufeff', html], { type: 'application/msword' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `To_trinh_san_tai_${st.ma_diem_do || 'TBA'}.doc`;
  a.click();
  URL.revokeObjectURL(url);
}

function printLvScientificReport() {
  const card = document.getElementById('lvSciReportCard');
  if (!card) return;
  const w = window.open('', '_blank', 'width=960,height=800');
  if (!w) return alert('Trình duyệt đang chặn popup in báo cáo!');
  w.document.write(`<!doctype html><html><head><meta charset="utf-8"><title>Báo cáo San tải Hạ thế 0.4kV</title>
    <style>body{font-family:Segoe UI,Arial,sans-serif;padding:24px;color:#0f172a;font-size:13px;line-height:1.5} table{width:100%;border-collapse:collapse;margin:10px 0} th,td{border:1px solid #cbd5e1;padding:6px 8px} th{background:#f1f5f9} code{background:#f1f5f9;padding:1px 4px;border-radius:3px} button{display:none}</style>
    </head><body>${card.innerHTML}</body></html>`);
  w.document.close();
  w.focus();
  setTimeout(() => w.print(), 250);
}

function _renderLvBranchInspector() {
  const box = document.getElementById('lvBranchInspector');
  const d = lvTabState.data;
  if (!box || !d) return;
  const sc = lvTabState.selectedPole;
  if (!sc) {
    box.innerHTML = '';
    return;
  }
  const poleObj = (d.poles_detail || []).find(p => p.so_cot === sc);
  const cutObj = (d.cut_options || []).find(c => c.so_cot === sc);
  const activeSc = _getLvActiveScenario(d);
  const matchedSc = (activeSc && (activeSc.cuts || []).length === 1 && activeSc.cuts[0].so_cot === sc) ? activeSc : null;
  const scCut = matchedSc ? matchedSc.cuts[0] : null;
  const dsPoles = (scCut?.downstream_poles || cutObj?.downstream_poles || poleObj?.downstream_poles || [sc]);
  const dsSet = new Set(dsPoles);
  const custMap = d.customers_by_pole || {};
  const custList = [];
  dsPoles.forEach(pCode => {
    const pKey = String(pCode || '').trim().toUpperCase();
    (custMap[pKey] || custMap[pCode] || []).forEach(cu => custList.push(cu));
  });

  const breakdownSrc = matchedSc || cutObj;
  let breakdownHtml = '';
  if (breakdownSrc) {
    const sb = breakdownSrc.station_breakdown || [];
    const srcSb = sb.find(r => r.role === 'source');
    const tgtSb = sb.find(r => r.role === 'target');
    const lAb = srcSb ? srcSb.grid_loss_before_kw : breakdownSrc.loss_a_before_kw;
    const lAa = srcSb ? srcSb.grid_loss_after_kw : breakdownSrc.loss_a_after_kw;
    const lBb = tgtSb ? tgtSb.grid_loss_before_kw : breakdownSrc.loss_b_before_kw;
    const lBa = tgtSb ? tgtSb.grid_loss_after_kw : breakdownSrc.loss_b_after_kw;
    const lTie = tgtSb ? (tgtSb.tr_branch_loss_kw ?? tgtSb.tie_loss_kw ?? 0) : (breakdownSrc.loss_tie_kw ?? 0);
    const vdTie = scCut ? (scCut.tie_vdrop_pct ?? breakdownSrc.tie_vdrop_pct ?? 0) : (breakdownSrc.tie_vdrop_pct ?? 0);
    const lSavKw = Number(breakdownSrc.loss_saved_kw || 0);
    const lSavKwh = Number(breakdownSrc.loss_saved_kwh_year || 0);
    const tgtLbl = (scCut?.target_name || cutObj?.target_name || tgtSb?.ten_tba || 'lân cận');
    breakdownHtml = `
    <div class="grid grid-cols-4 gap-1.5 bg-emerald-50/70 border border-emerald-200 rounded-lg p-2 text-[10px]">
      <div><div class="text-slate-500">Lưới Trạm A</div><b>${lAb} → ${lAa} kW</b></div>
      <div><div class="text-slate-500">Nhánh/Cầu nối sang B</div><b>+${lTie} kW</b><div class="text-slate-500">ΔU cầu: ${vdTie}%</div></div>
      <div><div class="text-slate-500">Trạm nhận (${_lvEsc(tgtLbl)})</div><b>${lBb} → ${lBa} kW</b></div>
      <div><div class="text-slate-500">Ròng (giờ đỉnh / năm)</div><b class="${lSavKw >= 0 ? 'text-emerald-700' : 'text-rose-700'}">${lSavKw >= 0 ? 'Giảm' : 'Tăng'} ${Math.abs(lSavKw)} kW</b><div class="${lSavKwh >= 0 ? 'text-emerald-800' : 'text-rose-700'} font-semibold">${lSavKwh >= 0 ? 'Tiết kiệm' : 'Tăng'} ${Math.abs(lSavKwh).toLocaleString('vi-VN')} kWh/năm</div></div>
    </div>`;
  }

  box.innerHTML = `
    <div class="bg-white rounded-xl border border-amber-200 shadow-sm overflow-hidden">
      <div class="bg-amber-50 px-3 py-2 border-b flex items-center justify-between text-xs">
        <span class="font-bold text-amber-900">🔍 Chi tiết Nhánh cắt tại Cột ${_lvEsc(sc)} (${dsSet.size} cột • ${poleObj?.subtree_kva ?? 0} kVA • ΔU: ${poleObj?.vdrop_pct ?? 0}%)</span>
        <span class="text-[11px] font-semibold text-slate-700">${custList.length} khách hàng</span>
      </div>
      <div class="p-2.5 space-y-2">
        ${breakdownHtml}
        ${custList.length ? `
          <div class="max-h-[190px] overflow-y-auto border border-slate-200 rounded-lg">
            <table class="w-full text-[11px]">
              <thead class="bg-slate-50 text-slate-600 sticky top-0 border-b">
                <tr><th class="p-1.5 text-left">Cột</th><th class="p-1.5 text-left">Khách hàng</th><th class="p-1.5 text-center">Pha</th><th class="p-1.5 text-right">kWh kỳ</th><th class="p-1.5 text-right">Pmax (kW)</th></tr>
              </thead>
              <tbody class="divide-y divide-slate-100">
                ${custList.map(cu => `
                  <tr>
                    <td class="p-1.5 font-semibold text-[#164397]">${_lvEsc(cu.so_cot)}</td>
                    <td class="p-1.5"><div class="font-semibold text-slate-800">${_lvEsc(cu.ten_khang || cu.ma_ddo)}</div><div class="text-[9px] text-slate-400">${_lvEsc(cu.ma_ddo)} • ${_lvEsc(cu.gia_dien || '')}</div></td>
                    <td class="p-1.5 text-center">${cu.so_pha || 1}P</td>
                    <td class="p-1.5 text-right num">${Number(cu.kwh_period || 0).toLocaleString('vi-VN')}</td>
                    <td class="p-1.5 text-right num font-bold">${cu.p_max_kw || 0}</td>
                  </tr>`).join('')}
              </tbody>
            </table>
          </div>` : '<div class="text-[11px] text-slate-500 italic">Không có khách hàng gắn sau cột này.</div>'}
      </div>
    </div>`;
}

function _renderLvTopologyTree(d) {
  const box = document.getElementById('lvTopoTreeBox');
  if (!box) return;
  const poles = d.poles_detail || [];
  if (!poles.length) {
    box.innerHTML = '<div class="text-xs text-slate-500 p-4 text-center">Chưa có dữ liệu cây cột hạ thế.</div>';
    return;
  }
  const byFeeder = {};
  const childrenMap = {};
  const poleBelongsFd = (p, fd) => (Array.isArray(p.shared_feeders) && p.shared_feeders.length >= 2) ? p.shared_feeders.includes(fd) : p.feeder === fd;
  poles.forEach(p => {
    const fds = (Array.isArray(p.shared_feeders) && p.shared_feeders.length >= 2) ? p.shared_feeders : [p.feeder];
    fds.forEach(fd => {
      if (fd) (byFeeder[fd] = byFeeder[fd] || []).push(p);
    });
    if (p.parent) {
      (childrenMap[p.parent] = childrenMap[p.parent] || []).push(p);
    }
  });
  const selPole = lvTabState.selectedPole;
  const selObj = poles.find(p => p.so_cot === selPole);
  const dsSet = new Set(selObj?.downstream_poles || []);
  const edgeByTo = {};
  (d.edges || []).forEach(e => {
    if (!e.is_tie && e.to) edgeByTo[e.to] = e;
  });

  const renderNode = (p, lvl, curFd, visFd) => {
    if (visFd.has(p.so_cot)) return '';
    visFd.add(p.so_cot);
    const isSel = p.so_cot === selPole;
    const isDs = dsSet.has(p.so_cot);
    const isSh = Array.isArray(p.shared_feeders) && p.shared_feeders.length >= 2;
    const pad = Math.min(lvl * 14, 70);
    const badgeCls = isSel ? 'bg-orange-600 text-white' : isDs ? 'bg-amber-100 border-amber-300 text-amber-900' : (isSh ? 'bg-fuchsia-50/70 border-fuchsia-300 text-slate-900 hover:bg-fuchsia-100/70' : 'bg-slate-50 border-slate-200 text-slate-800 hover:bg-sky-50');
    const kids = (childrenMap[p.so_cot] || []).filter(k => poleBelongsFd(k, curFd) && !visFd.has(k.so_cot));
    const edgeInfo = edgeByTo[p.so_cot];
    const wTag = edgeInfo && edgeInfo.wire_type ? `<span class="ml-1 px-1 py-0.2 rounded text-[9px] font-bold ${isSel ? 'bg-white/20 text-white' : (edgeInfo.wire_tier === 1 ? 'bg-blue-100 text-blue-800' : 'bg-slate-200 text-slate-700')}">${_lvEsc(edgeInfo.wire_type)}</span>` : '';
    const shTag = isSh ? `<span class="ml-1 px-1 py-0.2 rounded text-[9px] font-bold ${isSel ? 'bg-white/20 text-white' : 'bg-fuchsia-100 text-fuchsia-900 border border-fuchsia-300'}">🔀 Chung ${_lvEsc(p.shared_feeders.join('+'))}</span>` : '';
    return `
      <div style="margin-left:${pad}px" class="my-1">
        <button type="button" onclick="selectLvPoleForInspection('${_lvEsc(p.so_cot)}')" class="w-full text-left px-2.5 py-1 rounded-lg border text-[11px] flex items-center justify-between cursor-pointer ${badgeCls}" data-tip="Chọn cột này để kiểm tra phụ tải hạ lưu, độ sụt áp và danh sách khách hàng gắn trên cột.">
          <span>${lvl > 0 ? '└─ ' : '⚡ '}<b>${_lvEsc(p.so_cot)}</b>${shTag}${wTag} <span class="opacity-75">(${p.cust_cnt} KH tại cột)</span></span>
          <span class="num font-semibold">${isSh ? `Cụm ${p.subtree_kva}` : p.subtree_kva} kVA • ΔU ${p.vdrop_pct ?? 0}%</span>
        </button>
        ${kids.map(k => renderNode(k, lvl + 1, curFd, visFd)).join('')}
      </div>`;
  };

  box.innerHTML = (d.feeders || []).map(f => {
    const fPoles = byFeeder[f.feeder] || [];
    const roots = fPoles.filter(p => !p.parent || !fPoles.some(x => x.so_cot === p.parent));
    const fWireTag = f.feeder !== 'TBA_TU' && f.wire_type ? `<span class="ml-1.5 px-1.5 py-0.5 rounded bg-blue-50 border border-blue-200 text-[#164397] text-[10px] font-bold">${_lvEsc(f.wire_type)} (${_lvEsc(f.wire_source || '')})</span>` : '';
    const visFd = new Set();
    return `
      <div class="border border-slate-200 rounded-xl p-2.5 bg-white">
        <div class="font-bold text-xs text-[#164397] mb-1.5 flex flex-wrap items-center justify-between gap-1">
          <span>${_lvEsc(f.feeder_label || ('Lộ ' + f.feeder))}${fWireTag}</span>
          <span class="text-[11px] font-normal text-slate-600">Phần lộ: <b>${f.allocated_kva} kVA</b> • Tổn thất: ${f.loss_kw} kW</span>
        </div>
        ${roots.map(r => renderNode(r, 0, f.feeder, visFd)).join('')}
      </div>`;
  }).join('');
}

function setLvFeederWire(feeder, wire) {
  lvTabState.feederWires[feeder] = wire;
  runLvTabAnalysis();
}

function showMultiStationOnMap() {
  selectLvScenario('multi', 0);
  switchLvRightView('map');
}

function setLvMapLayer(layer) {
  lvTabState.mapLayer = layer;
  const styles = {
    feeder: ['bg-blue-600 text-white', 'bg-slate-100 text-slate-700 hover:bg-slate-200'],
    loading: ['bg-rose-600 text-white', 'bg-slate-100 text-slate-700 hover:bg-slate-200'],
    vdrop: ['bg-amber-600 text-white', 'bg-slate-100 text-slate-700 hover:bg-slate-200'],
  };
  ['feeder', 'loading', 'vdrop'].forEach(k => {
    const b = document.getElementById(`lvLayerBtn_${k}`);
    if (b) b.className = `px-2 py-0.5 rounded font-semibold cursor-pointer ${k === layer ? styles[k][0] : styles[k][1]}`;
  });
  _renderLvLeafletMap(lvTabState.data);
}

function setLvMapPhase(phase) {
  lvTabState.mapPhase = phase;
  const b1 = document.getElementById('lvPhaseBtn_before');
  const b2 = document.getElementById('lvPhaseBtn_after');
  if (b1) b1.className = `px-2 py-0.5 font-semibold cursor-pointer ${phase === 'before' ? 'bg-slate-800 text-white' : 'bg-white text-slate-700'}`;
  if (b2) b2.className = `px-2 py-0.5 font-semibold cursor-pointer ${phase === 'after' ? 'bg-emerald-600 text-white' : 'bg-white text-slate-700'}`;
  _renderLvLeafletMap(lvTabState.data);
}

function toggleLvMapRuler() {
  lvTabState.rulerActive = !lvTabState.rulerActive;
  lvTabState.rulerPts = [];
  if (lvTabState.rulerActive) {
    lvTabState.connectMode = false;
    lvTabState.connectFirstPole = null;
  }
  const btn = document.getElementById('lvRulerBtn');
  if (btn) btn.className = `px-2 py-0.5 rounded font-semibold cursor-pointer ${lvTabState.rulerActive ? 'bg-purple-600 text-white' : 'bg-slate-100 border border-slate-300 text-slate-700'}`;
  const cBtn = document.getElementById('lvConnectModeBtn');
  if (cBtn) cBtn.className = `px-2 py-0.5 rounded font-semibold cursor-pointer ${lvTabState.connectMode ? 'bg-rose-600 text-white shadow' : 'bg-slate-100 border border-slate-300 text-slate-700 hover:bg-slate-200'}`;
  _renderLvLeafletMap(lvTabState.data);
}

window.toggleLvConnectMode = function () {
  lvTabState.connectMode = !lvTabState.connectMode;
  lvTabState.connectFirstPole = null;
  if (lvTabState.connectMode) {
    lvTabState.rulerActive = false;
    lvTabState.rulerPts = [];
  }
  const cBtn = document.getElementById('lvConnectModeBtn');
  if (cBtn) cBtn.className = `px-2 py-0.5 rounded font-semibold cursor-pointer ${lvTabState.connectMode ? 'bg-rose-600 text-white shadow' : 'bg-slate-100 border border-slate-300 text-slate-700 hover:bg-slate-200'}`;
  const rBtn = document.getElementById('lvRulerBtn');
  if (rBtn) rBtn.className = `px-2 py-0.5 rounded font-semibold cursor-pointer ${lvTabState.rulerActive ? 'bg-purple-600 text-white' : 'bg-slate-100 border border-slate-300 text-slate-700'}`;
  const hint = document.getElementById('lvConnectHint');
  if (hint) hint.classList.toggle('hidden', !lvTabState.connectMode);
  _renderLvLeafletMap(lvTabState.data);
};

async function _persistLvConnectPairs(pairs, customNote = '') {
  const d = lvTabState.data;
  if (!d) return;
  const maDiemDo = d.station?.ma_diem_do || d.ma_diem_do || '';
  const validPairs = (pairs || []).filter(p => Array.isArray(p) && p.length === 2 && p[0] && p[1] && p[0] !== p[1]);
  if (!maDiemDo || !validPairs.length) return;
  if (_isLvGuestSimMode()) {
    if (typeof openAdminPinModal === 'function') {
      openAdminPinModal('Để lưu nối cột vĩnh viễn lên hệ thống, vui lòng nhập PIN Quản trị.');
    } else {
      alert('Chế độ Xem: Vui lòng mở khóa Quản trị ở góc trên trái trước khi lưu.');
    }
    return;
  }
  const ov = d.topology_override || {};
  const nextEdges = (ov.connect_edges || []).map(p => [p[0], p[1]]);
  validPairs.forEach(([u, v]) => {
    if (!nextEdges.some(p => (p[0] === u && p[1] === v) || (p[0] === v && p[1] === u))) {
      nextEdges.push([u, v]);
    }
  });
  const res = await fetch('/api/capacity/lv-topology-override', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      ma_diem_do: maDiemDo,
      root_pole: ov.root_pole || '',
      pole_feeders: ov.pole_feeders || {},
      connect_edges: nextEdges,
      note: customNote || ov._note || `Nối trực tiếp ${validPairs.map(p => `${p[0]}↔${p[1]}`).join(', ')}`,
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    return alert('❌ ' + (err.detail || 'Lỗi lưu nối cột'));
  }
  lvTabState.connectMode = false;
  lvTabState.connectFirstPole = null;
  await runLvTabAnalysis();
}

window.quickConnectLvBridge = async function (idx) {
  const b = (lvTabState.data?.disconnected_bridges || [])[idx];
  if (!b) return;
  const pairs = (b.pairs && b.pairs.length) ? b.pairs : (b.from && b.to ? [[b.from, b.to]] : []);
  if (!pairs.length) return;
  if (!confirm(`Xác nhận nối đoạn đứt ${b.label || `${b.from} ↔ ${b.to}`} (${b.cluster_kva} kVA) và tính lại?`)) return;
  await _persistLvConnectPairs(pairs, `Nối nhanh cụm đứt ${b.label || `${b.from} ↔ ${b.to}`}`);
};

async function _handleLvConnectPoleClick(poleName) {
  if (!lvTabState.connectFirstPole) {
    lvTabState.connectFirstPole = poleName;
    const ht = document.getElementById('lvConnectHintTxt');
    if (ht) ht.innerHTML = `🔗 Đã chọn cột <b>${_lvEsc(poleName)}</b> ➔ Bấm vào Cột thứ 2 trên bản đồ để nối`;
    return;
  }
  const first = lvTabState.connectFirstPole;
  if (first === poleName) {
    lvTabState.connectFirstPole = null;
    const ht = document.getElementById('lvConnectHintTxt');
    if (ht) ht.innerHTML = '🔗 Chế độ Nối dây: Bấm vào Cột thứ 1 trên bản đồ';
    return;
  }
  if (!confirm(`Nối thẳng ${first} ↔ ${poleName} và tính lại sơ đồ trạm?`)) {
    lvTabState.connectFirstPole = null;
    const ht = document.getElementById('lvConnectHintTxt');
    if (ht) ht.innerHTML = '🔗 Chế độ Nối dây: Bấm vào Cột thứ 1 trên bản đồ';
    return;
  }
  await _persistLvConnectPairs([[first, poleName]]);
}

function resetLvMapView() {
  lvTabState.mapCamera = null;
  if (lvTabState.map) {
    try {
      lvTabState.map.invalidateSize();
      const b = lvTabState.lastBounds;
      if (b && b.length > 1) {
        lvTabState.map.fitBounds(b, { padding: [25, 25] });
      } else if (lvTabState.data?.station?.lat && lvTabState.data?.station?.lon) {
        lvTabState.map.setView([lvTabState.data.station.lat, lvTabState.data.station.lon], 17);
      }
      return;
    } catch (_) { }
  }
  if (lvTabState.data) _renderLvLeafletMap(lvTabState.data);
}

function zoomToLvPole(poleName) {
  const p = (lvTabState.data?.poles_detail || []).find(x => x.so_cot === poleName);
  if (!p || !p.lat || !p.lon) return;
  switchLvRightView('map');
  if (lvTabState.map) {
    lvTabState.map.invalidateSize();
    lvTabState.map.setView([p.lat, p.lon], 19, { animate: true });
    document.getElementById('lvRightPanel')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }
}

function _lvHeatColor(val, t1, t2, t3) {
  if (val >= t3) return '#dc2626';
  if (val >= t2) return '#f97316';
  if (val >= t1) return '#eab308';
  return '#16a34a';
}

function _lvWireWidth(w) {
  if (!w) return 3;
  if (w.includes('95_95') || w.includes('95_70') || w.includes('95_50') || w.includes('120')) return 5.2;
  if (w.includes('95')) return 4.4;
  if (w.includes('70')) return 3.3;
  return 2.4;
}

// Standard IEC 60617 2-winding Substation SVG Marker (replaces plain circle markers)
function _buildLvTbaDivIcon({ role = 'neighbor_ok', pct = 0, is1p = false }) {
  const isSrc = role === 'source';
  const isTarget = role === 'active_target';
  const isFull = role === 'neighbor_full';
  const sz = isSrc ? 36 : (isTarget ? 34 : (isFull ? 24 : 28));
  const stroke = isSrc ? '#be123c' : (isTarget ? '#047857' : (isFull ? '#64748b' : '#059669'));
  const bg = isSrc ? '#fff1f2' : (isTarget ? '#ecfdf5' : (isFull ? '#f8fafc' : '#f0fdf4'));
  const badgeCol = is1p ? '#7c3aed' : stroke;
  const halo = (isSrc && pct >= 90)
    ? 'box-shadow:0 0 0 4px rgba(225,29,72,0.28),0 3px 8px rgba(15,23,42,0.35);'
    : (isTarget
      ? 'box-shadow:0 0 0 4px rgba(16,185,129,0.35),0 3px 8px rgba(15,23,42,0.35);'
      : 'box-shadow:0 2px 6px rgba(15,23,42,0.28);');
  const radiusCss = isSrc ? '8px' : '9999px';
  const phaseTag = is1p ? '1P' : '3P';
  const symbolSvg = is1p
    ? `<svg width="${sz}" height="${sz}" viewBox="0 0 36 36" xmlns="http://www.w3.org/2000/svg">
         <line x1="18" y1="3" x2="18" y2="8" stroke="${stroke}" stroke-width="2" stroke-linecap="round"/>
         <circle cx="18" cy="14" r="6.5" fill="none" stroke="${stroke}" stroke-width="2.3"/>
         <circle cx="18" cy="22" r="6.5" fill="none" stroke="${badgeCol}" stroke-width="2.3"/>
         <line x1="11" y1="31" x2="25" y2="31" stroke="${stroke}" stroke-width="2" stroke-linecap="round"/>
       </svg>`
    : `<svg width="${sz}" height="${sz}" viewBox="0 0 36 36" xmlns="http://www.w3.org/2000/svg">
         <line x1="18" y1="3" x2="18" y2="8" stroke="${stroke}" stroke-width="2" stroke-linecap="round"/>
         <circle cx="18" cy="14" r="6.8" fill="none" stroke="${stroke}" stroke-width="2.3"/>
         <circle cx="18" cy="22" r="6.8" fill="none" stroke="${stroke}" stroke-width="2.3"/>
         <path d="M18 11 L21 16 H15 Z" fill="none" stroke="${stroke}" stroke-width="1.3"/>
         <line x1="10" y1="31.5" x2="26" y2="31.5" stroke="${stroke}" stroke-width="2.1" stroke-linecap="round"/>
       </svg>`;
  const html = `<div style="position:relative;width:${sz}px;height:${sz}px;background:${bg};border:2.5px solid ${stroke};border-radius:${radiusCss};display:flex;align-items:center;justify-content:center;${halo}">
    ${symbolSvg}
    <span style="position:absolute;top:-5px;right:-6px;background:${badgeCol};color:#fff;font-size:8px;font-weight:800;line-height:1;padding:1.5px 3.5px;border-radius:4px;border:1px solid #fff;">${phaseTag}</span>
  </div>`;
  return L.divIcon({
    className: 'lv-tba-iec-icon',
    html,
    iconSize: [sz, sz],
    iconAnchor: [sz / 2, sz / 2],
    popupAnchor: [0, -(sz / 2 + 2)],
    tooltipAnchor: [0, -(sz / 2 + 2)],
  });
}

function _renderLvLeafletMap(d) {
  const mapEl = document.getElementById('lvLeafletMap');
  if (!mapEl) return;
  const st = d.station;
  if (typeof L === 'undefined' || !st.lat || !st.lon) {
    mapEl.innerHTML = st.lat && st.lon
      ? `<div class="p-4 text-center"><a href="https://www.google.com/maps?q=${st.lat},${st.lon}" target="_blank" class="px-3 py-1.5 rounded-lg bg-[#164397] text-white font-semibold">🗺️ Mở vị trí Trạm trên Google Maps</a></div>`
      : '<div class="p-4 text-center text-slate-500">Trạm này chưa có tọa độ GPS. Hãy vào Tab 8 → Đồng bộ GIS (TTHT).</div>';
    return;
  }

  if (lvTabState.map) {
    try {
      if (lvTabState.mapStationCode === st.ma_diem_do) {
        lvTabState.mapCamera = {
          stationCode: st.ma_diem_do,
          center: lvTabState.map.getCenter(),
          zoom: lvTabState.map.getZoom(),
        };
      } else {
        lvTabState.mapCamera = null;
      }
    } catch (_) { }
    lvTabState.map.remove();
    lvTabState.map = null;
  }
  const map = L.map(mapEl, { maxZoom: 22 }).setView([st.lat, st.lon], 17);
  lvTabState.map = map;
  lvTabState.mapStationCode = st.ma_diem_do;
  map.on('moveend zoomend', () => {
    try {
      lvTabState.mapCamera = {
        stationCode: st.ma_diem_do,
        center: map.getCenter(),
        zoom: map.getZoom(),
      };
    } catch (_) { }
  });
  if (lvTabState.satellite) {
    L.tileLayer('https://mt{s}.google.com/vt/lyrs=s&x={x}&y={y}&z={z}', {
      subdomains: ['0', '1', '2', '3'],
      maxNativeZoom: 20,
      maxZoom: 22,
      attribution: '© Google Satellite',
    }).addTo(map);
  } else {
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxNativeZoom: 19,
      maxZoom: 22,
      attribution: '© OpenStreetMap',
    }).addTo(map);
  }

  const bounds = [[st.lat, st.lon]];
  const colors = { A: '#2563eb', B: '#16a34a', C: '#dc2626', D: '#7c3aed', TBA_TU: '#475569' };
  const pmap = {};
  (d.poles_detail || []).forEach(p => { pmap[p.so_cot] = p; });

  const domPlansTop = (d.cluster_saturation_fallback && d.cluster_saturation_fallback.domino_plans) || [];
  const activeDomTop = (lvTabState.activeDominoIdx >= 0 && domPlansTop[lvTabState.activeDominoIdx]) ? domPlansTop[lvTabState.activeDominoIdx] : null;
  const selPole = activeDomTop ? activeDomTop.step2_cut_a : lvTabState.selectedPole;
  const selObj = pmap[selPole];
  const activeSc = activeDomTop ? null : _getLvActiveScenario(d);
  const activeCuts = (activeSc && activeSc.cuts && activeSc.cuts.length) ? activeSc.cuts : [];
  const activeCut = activeCuts[0] || null;
  const cutPoleSet = new Set(activeDomTop ? [activeDomTop.step2_cut_a].filter(Boolean) : activeCuts.map(c => c.so_cot));
  const dsSet = new Set();
  if (activeDomTop && selObj) {
    (selObj.downstream_poles || []).forEach(p => dsSet.add(p));
  } else if (activeCuts.length) {
    activeCuts.forEach(ac => (ac.downstream_poles || []).forEach(p => dsSet.add(p)));
  } else if (selObj) {
    (selObj.downstream_poles || []).forEach(p => dsSet.add(p));
  }

  const rLayer = L.layerGroup().addTo(map);
  const _redrawRuler = () => {
    rLayer.clearLayers();
    const pts = lvTabState.rulerPts || [];
    if (!pts.length) return;
    let totalM = 0;
    pts.forEach((pt, idx) => {
      L.circleMarker([pt.lat, pt.lon], { radius: 5.5, color: '#6b21a8', fillColor: '#a855f7', fillOpacity: 1 }).addTo(rLayer);
      if (idx > 0) {
        const prev = pts[idx - 1];
        const segM = Math.round(map.distance([prev.lat, prev.lon], [pt.lat, pt.lon]));
        totalM += segM;
        const segLine = L.polyline([[prev.lat, prev.lon], [pt.lat, pt.lon]], { color: '#9333ea', weight: 3.5, dashArray: '6, 4' }).addTo(rLayer);
        const isLast = idx === pts.length - 1;
        segLine.bindTooltip(
          isLast ? `📏 Đoạn: <b>${segM} m</b> • Tổng: <b>${totalM} m</b>` : `${segM} m`,
          { permanent: true, direction: 'top', className: 'text-[10px] font-bold text-purple-950 bg-purple-100 border border-purple-500 px-1.5 py-0.5 rounded shadow' }
        ).openTooltip();
      }
    });
  };
  const _addRulerPoint = (lat, lon, name = '') => {
    lvTabState.rulerPts.push({ lat, lon, name });
    _redrawRuler();
  };

  // Draw network edges from backend BFS tree + Tie-Switches
  const labeledFdMid = new Set();
  const sharedOffsetPolylines = [];
  const _calcOffsetLatLngs = (p1, p2, offsetPx) => {
    if (!offsetPx) return [[p1.lat, p1.lon], [p2.lat, p2.lon]];
    const pt1 = map.latLngToLayerPoint([p1.lat, p1.lon]);
    const pt2 = map.latLngToLayerPoint([p2.lat, p2.lon]);
    const dx = pt2.x - pt1.x, dy = pt2.y - pt1.y;
    const len = Math.hypot(dx, dy) || 1;
    const nx = (-dy / len) * offsetPx, ny = (dx / len) * offsetPx;
    const o1 = map.layerPointToLatLng([pt1.x + nx, pt1.y + ny]);
    const o2 = map.layerPointToLatLng([pt2.x + nx, pt2.y + ny]);
    return [[o1.lat, o1.lng], [o2.lat, o2.lng]];
  };
  const _lvZoomHandler = () => {
    sharedOffsetPolylines.forEach(item => item.pl.setLatLngs(_calcOffsetLatLngs(item.p1, item.p2, item.offsetPx)));
  };
  map.on('zoomend', _lvZoomHandler);

  // Draw quarantined TTHT loop chords with purple dashed line + 16px hitbox
  (d.chord_loop_edges || []).forEach(c => {
    const p1 = pmap[c.from];
    const p2 = pmap[c.to];
    if (!p1 || !p2 || !p1.lat || !p1.lon || !p2.lat || !p2.lon) return;
    L.polyline([[p1.lat, p1.lon], [p2.lat, p2.lon]], { color: '#9333ea', weight: 2.2, dashArray: '3, 5', opacity: 0.85, interactive: false }).addTo(map);
    L.polyline([[p1.lat, p1.lon], [p2.lat, p2.lon]], { color: '#000', weight: 16, opacity: 0 })
      .addTo(map).bindTooltip(`🔁 Cạnh vòng TTHT tách tia: ${c.from} ↔ ${c.to} (${c.length_m || '?'}m — tách khỏi BFS để giữ cây hình tia)`);
  });

  // Group spans by undirected pole pair so shared 2-feeder/3-feeder spans draw parallel colored lines instead of overlapping
  const spanGroups = new Map();
  (d.edges || []).forEach(e => {
    const p1 = pmap[e.from];
    const p2 = pmap[e.to];
    if (!p1 || !p2 || !p1.lat || !p1.lon || !p2.lat || !p2.lon) return;
    if (e.is_tie) {
      L.polyline([[p1.lat, p1.lon], [p2.lat, p2.lon]], { color: '#06b6d4', weight: 2.5, dashArray: '4, 6', opacity: 0.9, interactive: false }).addTo(map);
      L.polyline([[p1.lat, p1.lon], [p2.lat, p2.lon]], { color: '#000', weight: 16, opacity: 0 })
        .addTo(map).bindTooltip(`🔗 Tie-Switch: ${e.from} ↔ ${e.to}`);
      return;
    }
    const gKey = [e.from, e.to].sort().join('||');
    if (!spanGroups.has(gKey)) spanGroups.set(gKey, { e, p1, p2, feeders: [] });
    const grp = spanGroups.get(gKey);
    const fds = (Array.isArray(e.shared_feeders) && e.shared_feeders.length >= 2) ? e.shared_feeders : [e.feeder];
    fds.forEach(f => {
      if (f && !grp.feeders.includes(f)) grp.feeders.push(f);
    });
  });

  spanGroups.forEach(({ e, p1, p2, feeders }) => {
    const isCutDs = dsSet.has(e.from) && dsSet.has(e.to);
    const isDisc = Boolean(e.is_disconnected);
    const isAfter = lvTabState.mapPhase === 'after';
    const curW = e.wire_type || d.wire_type || 'ABC70';
    const curSrc = e.wire_source || 'Mặc định';
    const fdList = feeders.length ? feeders : [e.feeder];
    const isShared = fdList.length >= 2 && !isDisc;
    const lenM = Math.round(e.length_m || map.distance([p1.lat, p1.lon], [p2.lat, p2.lon]));

    fdList.forEach((fdName, idx) => {
      const cd = (e.circuit_details && e.circuit_details[fdName]) ? e.circuit_details[fdName] : null;
      const fdI = cd ? Number(cd.i_amp ?? e.i_amp ?? 0) : Number(e.i_amp ?? 0);
      const fdLoadPct = cd ? Number(cd.loading_pct ?? e.loading_pct ?? 0) : Number(e.loading_pct ?? 0);
      const fdVdropPct = cd ? Number(cd.vdrop_to_pct ?? e.vdrop_to_pct ?? 0) : Number(e.vdrop_to_pct ?? 0);
      const fdWire = (cd && cd.wire_type) ? cd.wire_type : curW;
      let col = colors[fdName] || '#475569';
      if (isDisc) {
        col = '#dc2626';
      } else if (lvTabState.mapLayer === 'loading') {
        const lpct = fdLoadPct * (isAfter && !isCutDs ? 0.85 : 1.0);
        col = _lvHeatColor(lpct, 50, 80, 100);
      } else if (lvTabState.mapLayer === 'vdrop') {
        const vpct = fdVdropPct * (isAfter && !isCutDs ? 0.85 : 1.0);
        col = _lvHeatColor(vpct, 3, 5, 8);
      } else if (isCutDs) {
        col = isAfter ? '#10b981' : '#f97316';
      }
      const wPx = isDisc ? 2.6 : (isCutDs ? 4.2 : (isShared ? Math.max(2.6, _lvWireWidth(fdWire) * 0.85) : _lvWireWidth(fdWire)));
      const offsetPx = isShared ? (idx - (fdList.length - 1) / 2) * 4.5 : 0;
      const pl = L.polyline(_calcOffsetLatLngs(p1, p2, offsetPx), {
        color: col,
        weight: wPx,
        dashArray: isDisc ? '5, 5' : ((isAfter && isCutDs) ? '6, 4' : null),
        opacity: isDisc ? 0.85 : 0.92,
      }).addTo(map);
      if (offsetPx !== 0) sharedOffsetPolylines.push({ pl, p1, p2, offsetPx });
      const hitPl = L.polyline(_calcOffsetLatLngs(p1, p2, offsetPx), {
        color: '#000000',
        weight: 16,
        opacity: 0,
      }).addTo(map);
      if (offsetPx !== 0) sharedOffsetPolylines.push({ pl: hitPl, p1, p2, offsetPx });

      const totClusterI = e.total_i_amp ?? fdI;
      const sharedBadge = isShared ? ` | 🔀 Đi chung ${fdList.length} lộ (${fdList.join(' + ')}) · Tổng cụm ${totClusterI}A` : '';
      if (lvTabState.showSpanLabels && idx === 0) {
        pl.bindTooltip(isDisc ? `⚠️ Đứt mạch · ${lenM}m` : `${isShared ? `[${fdList.join('+')}] ` : ''}${_lvEsc(curW)} · ${lenM}m`, {
          permanent: true,
          direction: 'center',
          className: isDisc
            ? 'text-[9px] font-bold text-rose-900 bg-rose-50/95 border border-rose-400 px-1 py-0 rounded shadow-sm'
            : (e.wire_tier === 1
              ? 'text-[9px] font-extrabold text-blue-900 bg-blue-100/95 border border-blue-400 px-1 py-0 rounded shadow-sm'
              : 'text-[9px] font-bold text-slate-800 bg-white/90 border border-slate-300 px-1 py-0 rounded shadow-sm'),
        });
      } else {
        hitPl.bindTooltip(
          isDisc
            ? `⚠️ ĐỨT MẠCH KHỎI TBA: ${_lvEsc(e.from)} → ${_lvEsc(e.to)} · ${lenM}m | Chưa nối nguồn (I=0A, ΔU=0%)`
            : `${_lvEsc(e.from)} → ${_lvEsc(e.to)} (Mạch Lộ ${_lvEsc(fdName)}${sharedBadge}) | <b>${_lvEsc(fdWire)}</b> · ${lenM}m | I=${fdI}A (${fdLoadPct}%) | ΔU=${fdVdropPct}%`,
          { sticky: true }
        );
      }
      if (!lvTabState.rulerActive && !lvTabState.connectMode) {
        hitPl.bindPopup(() => {
          const opts = ['ABC95_95', 'ABC95_70', 'ABC95_50', 'ABC120', 'ABC95', 'ABC70', 'ABC50', 'AV-120', 'AV-95', 'AV-70', 'AV-50', 'CV-95', 'CV-70', 'AUTO'];
          const dsSpans = _getLvSubtreeSpans(d.edges, e.from, e.to, isShared ? '' : fdName);
          const perCircuitHtml = isShared && e.circuit_details
            ? `<div class="bg-slate-50 border border-slate-200 rounded px-2 py-1 text-[10px] space-y-0.5">${fdList.map(fk => {
              const cInfo = e.circuit_details[fk];
              return cInfo ? `<div>• <b>Mạch Lộ ${_lvEsc(fk)}:</b> I=<b>${cInfo.i_amp}A</b> (${cInfo.loading_pct}% Iđm) • ΔU=${cInfo.vdrop_to_pct}%</div>` : '';
            }).join('')}<div class="font-bold text-purple-900 border-t border-slate-200 pt-0.5">⇒ Tổng dòng cụm qua khoảng cột: ${totClusterI} A</div></div>`
            : '';
          return `<div class="text-xs space-y-1.5 min-w-[250px]">
            <div class="font-bold text-[#164397]">Khoảng cột ${_lvEsc(e.from)} → ${_lvEsc(e.to)} (${isShared ? `🔀 Đi chung Lộ ${_lvEsc(fdList.join(' + '))}` : `Lộ ${_lvEsc(fdName)}`})</div>
            <div>Dài: <b>${e.length_m ?? 40} m</b> • Mạch Lộ ${_lvEsc(fdName)}: <b>${fdI} A / ${e.ampacity ?? 210} A</b> (${fdLoadPct}%) • ΔU nút: <b>${fdVdropPct}%</b></div>
            ${perCircuitHtml}
            <div>Dây hiện tại: <b>${_lvEsc(curW)}</b> <span class="text-slate-500">(${_lvEsc(curSrc)})</span></div>
            <div>
              <select id="lvSpanWirePopSel" class="w-full px-1.5 py-1 border rounded text-xs">
                ${opts.map(w => `<option value="${w}" ${w === curW ? 'selected' : ''}>${w === 'AUTO' ? '♻️ Khôi phục Tự động (BM2/ΔU)' : w}</option>`).join('')}
              </select>
            </div>
            <div class="flex flex-wrap items-center gap-1 pt-0.5">
              <button type="button" onclick="saveLvSpanWireOverride('${_lvEsc(e.from)}','${_lvEsc(e.to)}', document.getElementById('lvSpanWirePopSel').value)" class="px-2 py-1 rounded bg-[#164397] text-white font-bold cursor-pointer text-[11px]" data-tip="Thực hiện thao tác: Lưu 1 khoảng.">Lưu 1 khoảng</button>
              ${dsSpans.length > 1 ? `<button type="button" onclick="saveLvSpanWireSubtree('${_lvEsc(e.from)}','${_lvEsc(e.to)}', document.getElementById('lvSpanWirePopSel').value, '', '${_lvEsc(isShared ? '' : fdName)}')" class="px-2 py-1 rounded bg-emerald-600 text-white font-bold cursor-pointer text-[11px]" data-tip="Thực hiện thao tác: Áp cả nhánh (${dsSpans.length} khoảng).">Áp cả nhánh (${dsSpans.length} khoảng)</button>` : ''}
            </div>
            <div class="pt-0.5"><button type="button" onclick="openLvWireEditorModal('${_lvEsc(fdName || 'ALL')}', '${_lvEsc(st.ma_diem_do)}')" class="text-[10px] text-[#164397] font-semibold underline cursor-pointer" data-tip="Mở bảng chỉnh sửa tiết diện dây dẫn theo lộ hoặc từng khoảng cột cho trạm này.">🛠️ Mở bảng sửa dây ${_lvEsc(st.ten_tba)}...</button></div>
          </div>`;
        });
      }
    });
  });

  // Draw TBA A -> root poles connectors ONLY when the feeder root does not already connect via a shared/TBA_TU pole in edges
  const nonTieEdges = (d.edges || []).filter(e => !e.is_tie);
  const tbaReachable = new Set();
  const bfsTbaQ = [];
  (d.poles_detail || []).forEach(p => {
    const dTba = (p.lat && p.lon && st.lat && st.lon) ? Math.hypot((p.lat - st.lat) * 111320, (p.lon - st.lon) * 111320 * Math.cos(st.lat * Math.PI / 180)) : 9999;
    if (p.feeder === 'TBA_TU' || dTba <= 25) {
      tbaReachable.add(p.so_cot);
      bfsTbaQ.push(p.so_cot);
    }
  });
  while (bfsTbaQ.length) {
    const curC = bfsTbaQ.shift();
    nonTieEdges.forEach(e => {
      const nxt = e.from === curC ? e.to : (e.to === curC ? e.from : null);
      if (nxt && !tbaReachable.has(nxt)) {
        tbaReachable.add(nxt);
        bfsTbaQ.push(nxt);
      }
    });
  }
  (d.feeders || []).forEach(f => {
    const rp = pmap[f.root_pole];
    if (rp && rp.lat && rp.lon && !tbaReachable.has(f.root_pole)) {
      L.polyline([[st.lat, st.lon], [rp.lat, rp.lon]], { color: colors[f.feeder] || '#334155', weight: 2.5, dashArray: '2, 4', opacity: 0.7 }).addTo(map);
    }
  });

  // Station A IEC 60617 Transformer symbol marker with permanent load badge (orient away from active target)
  const stIs1p = Boolean(d.station && d.station.is_single_phase);
  const activeTargetCodes = new Set(activeCuts.map(c => c.target_code).filter(Boolean));
  const primaryTargetNb = (d.neighbors || []).find(nb => activeTargetCodes.has(nb.ma_diem_do) && nb.lat && nb.lon);
  const srcTipDir = (primaryTargetNb && st.lat && Number(primaryTargetNb.lat) >= Number(st.lat)) ? 'bottom' : 'top';
  const srcTipOff = srcTipDir === 'bottom' ? [0, 22] : [0, -24];
  L.marker([st.lat, st.lon], {
    icon: _buildLvTbaDivIcon({ role: 'source', pct: Number(st.cur_pct || 0), is1p: stIs1p }),
    zIndexOffset: 1000,
  }).addTo(map)
    .bindPopup(`<b>⚡ TBA Nguồn: ${_lvEsc(st.ten_tba)}</b><br>Mã ĐĐ: ${_lvEsc(st.ma_diem_do)} • S<sub>đm</sub>: ${st.sdm} kVA<br>Tải: <b>${st.cur_kva} kVA (${st.cur_pct}%)</b>`)
    .bindTooltip(`⚡ ${_lvEsc(st.ten_tba)} (${st.cur_pct}% · ${st.sdm}kVA)`, { permanent: true, direction: srcTipDir, offset: srcTipOff, className: 'text-[11px] font-extrabold text-rose-950 bg-white/95 border-2 border-rose-400 px-1.5 py-0.5 rounded shadow-md' });

  // Pole markers (multi-color conic ring for shared multi-feeder poles, proportional circle for single poles)
  const custByPole = d.customers_by_pole || {};
  (d.poles_detail || []).forEach(p => {
    if (!p.lat || !p.lon) return;
    bounds.push([p.lat, p.lon]);
    const isCut = cutPoleSet.has(p.so_cot) || p.so_cot === selPole;
    // Skip redundant grey circle marker when TBA_TU node coincides (< 8m) with the IEC Transformer symbol
    const dToStM = map.distance([p.lat, p.lon], [st.lat, st.lon]);
    if (p.feeder === 'TBA_TU' && !isCut && dToStM < 8) return;
    const isDs = dsSet.has(p.so_cot);
    const isDiscPole = Boolean(p.is_disconnected);
    const pKey = String(p.so_cot || '').trim().toUpperCase();
    const pCusts = custByPole[pKey] || [];
    const cLen = pCusts.length;
    const shFds = Array.isArray(p.shared_feeders) && p.shared_feeders.length >= 2 ? p.shared_feeders : [];
    const isSharedPole = shFds.length >= 2;
    const col = isCut ? '#ea580c' : isDiscPole ? '#fecaca' : isDs ? '#f59e0b' : (colors[p.feeder] || '#475569');
    const dynR = isCut ? 9.5 : isDs ? Math.max(6, Math.min(9, 4.8 + cLen * 0.35)) : Math.max(4.5, Math.min(8.8, 4.2 + cLen * 0.35));
    let mk;
    if (isSharedPole && !isCut) {
      const szP = Math.max(13, Math.round(dynR * 2 + 2));
      const sliceDeg = 360 / shFds.length;
      const gradStops = shFds.map((f, i) => `${colors[f] || '#475569'} ${Math.round(i * sliceDeg)}deg ${Math.round((i + 1) * sliceDeg)}deg`).join(', ');
      const ringCol = isDiscPole ? '#dc2626' : (isDs ? '#f59e0b' : '#ffffff');
      mk = L.marker([p.lat, p.lon], {
        icon: L.divIcon({
          className: 'lv-shared-pole-icon',
          html: `<div style="width:${szP}px;height:${szP}px;border-radius:9999px;background:conic-gradient(${gradStops});border:2px solid ${ringCol};box-shadow:0 1px 3px rgba(0,0,0,0.4);display:flex;align-items:center;justify-content:center;"><span style="width:${Math.max(4, Math.round(szP * 0.35))}px;height:${Math.max(4, Math.round(szP * 0.35))}px;border-radius:9999px;background:#fff;"></span></div>`,
          iconSize: [szP, szP],
          iconAnchor: [szP / 2, szP / 2],
        }),
        zIndexOffset: 200,
      }).addTo(map);
    } else {
      mk = L.circleMarker([p.lat, p.lon], {
        radius: dynR,
        color: isCut ? '#7c2d12' : (isDiscPole ? '#dc2626' : '#ffffff'),
        weight: (isCut || isDiscPole) ? 2.4 : 1.5,
        fillColor: col,
        fillOpacity: 0.95,
      }).addTo(map);
    }
    const ownKva = p.own_kva ?? 0;
    const subCust = p.subtree_cust ?? cLen;
    const poleFdLabel = isSharedPole ? `🔀 Đi chung ${shFds.join(' + ')}` : `Lộ ${_lvEsc(p.feeder)}`;
    if (isCut) {
      const cutItem = activeCuts.find(c => c.so_cot === p.so_cot);
      const cutKva = cutItem ? cutItem.transfer_kva : p.subtree_kva;
      mk.bindTooltip(`✂️ Cắt ${p.so_cot}${isSharedPole ? ` (${shFds.join('+')})` : ''} (${cutKva} kVA • ${subCust} KH)`, { permanent: true, direction: 'top', offset: [0, -8], className: 'text-[11px] font-bold text-orange-900 bg-amber-100 border border-orange-400 px-1.5 py-0.5 rounded shadow' });
    } else if (lvTabState.showLabels || lvTabState.showCustLoad) {
      const lblTxt = lvTabState.showCustLoad
        ? (isDiscPole ? `${p.so_cot} (⚠️ Đứt mạch · ${ownKva}kVA)` : (cLen > 0 ? `${p.so_cot} (${cLen}KH·${ownKva}kVA)` : `${p.so_cot} (Σ${p.subtree_kva}kVA)`))
        : `${p.so_cot}${isSharedPole ? ` [${shFds.join('+')}]` : ''}${isDiscPole ? ' ⚠️' : ''}`;
      mk.bindTooltip(lblTxt, { permanent: true, direction: 'right', offset: [5, 0], className: isDiscPole ? 'text-[9px] font-bold text-rose-950 bg-rose-50/95 border border-rose-400 px-1 rounded shadow-sm' : (lvTabState.showCustLoad && cLen > 0 ? 'text-[9px] font-bold text-emerald-950 bg-emerald-50/95 border border-emerald-400 px-1 rounded shadow-sm' : (isSharedPole ? 'text-[9px] font-bold text-fuchsia-950 bg-fuchsia-50/95 border border-fuchsia-300 px-1 rounded shadow-sm' : 'text-[9px] font-semibold text-slate-800 bg-white/85 border border-slate-300 px-1 rounded')) });
    } else {
      mk.bindTooltip(
        isDiscPole
          ? `⚠️ ĐỨT MẠCH KHỎI TBA: Cột ${p.so_cot} (${poleFdLabel}) | Tại cột: ${cLen} KH (${ownKva} kVA) — chưa nối về trạm`
          : `Cột ${p.so_cot} (${poleFdLabel}) | Tại cột: ${cLen} KH (${ownKva} kVA) | Nhánh: ${subCust} KH · ${p.subtree_kva} kVA · ΔU ${p.vdrop_pct ?? 0}%`
      );
    }
    if (!lvTabState.rulerActive && !lvTabState.connectMode) {
      mk.bindPopup(() => {
        const custRowsHtml = cLen
          ? `<div class="max-h-40 overflow-y-auto border-t pt-1 mt-1 space-y-0.5">${pCusts.map((cu, idx) => `<div class="flex items-center justify-between gap-2 text-[10px] py-0.5 border-b border-slate-100"><span><b>${idx + 1}.</b> ${_lvEsc(cu.ten_khang || cu.ma_ddo)} <span class="text-slate-500">(${cu.so_pha || 1}P·${_lvEsc(cu.gia_dien || 'SHBT')})</span></span><span class="font-semibold text-blue-800 whitespace-nowrap">${cu.kwh_period ? `${cu.kwh_period} kWh` : 'Ước lượng'}</span></div>`).join('')}</div>`
          : `<div class="text-[10px] text-slate-500 italic mt-1">Không có khách hàng đấu trực tiếp tại cột này.</div>`;
        return `<div class="text-xs min-w-[260px] max-w-[340px]">
          <div class="font-extrabold text-[#164397]">Cột ${_lvEsc(p.so_cot)} <span class="${isSharedPole ? 'text-fuchsia-800' : ''}">(${poleFdLabel})</span></div>
          <div class="text-[11px] text-slate-700 mt-0.5">Tại cột: <b>${cLen} KH</b> (${ownKva} kVA) • Sau cột: <b>${subCust} KH</b> (<b>${p.subtree_kva} kVA</b>) • ΔU: <b>${p.vdrop_pct ?? 0}%</b></div>
          ${custRowsHtml}
        </div>`;
      });
    }
    mk.on('click', ev => {
      if (lvTabState.connectMode) {
        L.DomEvent.stopPropagation(ev);
        _handleLvConnectPoleClick(p.so_cot);
      } else if (lvTabState.rulerActive) {
        L.DomEvent.stopPropagation(ev);
        _addRulerPoint(p.lat, p.lon, p.so_cot);
      } else {
        selectLvPoleForInspection(p.so_cot);
      }
    });
  });

  // Draw neighbor LV grids (Trạm B poles & clean solid emerald lines; omit internal is_tie clutter)
  const nbMetaByCode = {};
  (d.neighbors || []).forEach(n => { nbMetaByCode[n.ma_diem_do] = n; });
  (d.neighbor_grids || []).forEach(ng => {
    const nbMeta = nbMetaByCode[ng.ma_diem_do] || null;
    const nbPmap = {};
    (ng.poles || []).forEach(p => { nbPmap[p.so_cot] = p; });
    (ng.edges || []).forEach(e => {
      if (e.is_tie) return;
      const p1 = nbPmap[e.from];
      const p2 = nbPmap[e.to];
      if (p1 && p2 && p1.lat && p1.lon && p2.lat && p2.lon) {
        const nbPl = L.polyline([[p1.lat, p1.lon], [p2.lat, p2.lon]], { color: '#10b981', weight: 2.0, opacity: 0.62 }).addTo(map);
        const nbW = e.wire_type || 'ABC70';
        const nbLenM = Math.round(e.length_m || map.distance([p1.lat, p1.lon], [p2.lat, p2.lon]));
        if (lvTabState.showSpanLabels && !e.is_tie) {
          nbPl.bindTooltip(`${_lvEsc(nbW)} · ${nbLenM}m`, {
            permanent: true,
            direction: 'center',
            className: e.wire_tier === 1
              ? 'text-[8px] font-extrabold text-blue-900 bg-blue-100/95 border border-blue-400 px-1 py-0 rounded'
              : 'text-[8px] font-bold text-emerald-900 bg-emerald-50/90 border border-emerald-300 px-1 py-0 rounded',
          });
        } else {
          nbPl.bindTooltip(`${_lvEsc(ng.ten_tba)}: ${_lvEsc(e.from)} → ${_lvEsc(e.to)} | <b>${_lvEsc(nbW)}</b> · ${nbLenM}m`, { sticky: true });
        }
        if (!lvTabState.rulerActive && !lvTabState.connectMode) {
          nbPl.bindPopup(() => {
            const opts = ['ABC95_95', 'ABC95_70', 'ABC95_50', 'ABC120', 'ABC95', 'ABC70', 'ABC50', 'AV-120', 'AV-95', 'AV-70', 'AV-50', 'CV-95', 'CV-70', 'AUTO'];
            return `<div class="text-xs space-y-1.5 min-w-[230px]">
              <div class="font-bold text-emerald-800">${_lvEsc(ng.ten_tba)}: ${_lvEsc(e.from)} → ${_lvEsc(e.to)}</div>
              <div>Dài: <b>${nbLenM} m</b> • Dây hiện tại: <b>${_lvEsc(nbW)}</b> <span class="text-slate-500">(${_lvEsc(e.wire_source || '')})</span></div>
              <div class="flex items-center gap-1">
                <select id="lvNbSpanPopSel" class="flex-1 px-1.5 py-1 border rounded text-xs">
                  ${opts.map(w => `<option value="${w}" ${w === nbW ? 'selected' : ''}>${w === 'AUTO' ? '♻️ Tự động (BM2/ΔU)' : w}</option>`).join('')}
                </select>
                <button type="button" onclick="saveLvSpanWireOverride('${_lvEsc(e.from)}','${_lvEsc(e.to)}', document.getElementById('lvNbSpanPopSel').value, '${_lvEsc(ng.ma_diem_do)}')" class="px-2 py-1 rounded bg-emerald-700 text-white font-bold cursor-pointer text-[11px]" data-tip="Thực hiện thao tác: Lưu.">Lưu</button>
                <button type="button" onclick="saveLvSpanWireSubtree('${_lvEsc(e.from)}','${_lvEsc(e.to)}', document.getElementById('lvNbSpanPopSel').value, '${_lvEsc(ng.ma_diem_do)}')" class="px-2 py-1 rounded bg-sky-700 text-white font-bold cursor-pointer text-[11px]" title="Áp dụng cho cả nhánh hạ lưu từ cột này">Cả nhánh</button>
              </div>
              <div class="pt-0.5"><button type="button" onclick="openLvWireEditorModal('${_lvEsc(e.feeder || 'ALL')}', '${_lvEsc(ng.ma_diem_do)}')" class="text-[10px] text-emerald-800 font-semibold underline cursor-pointer" data-tip="Mở bảng chỉnh sửa tiết diện dây dẫn theo lộ hoặc từng khoảng cột cho trạm này.">🛠️ Mở bảng sửa dây ${_lvEsc(ng.ten_tba)}...</button></div>
            </div>`;
          });
        }
      }
    });
    const tieBSet = new Set(
      activeCuts
        .filter(c => !c.target_code || c.target_code === ng.ma_diem_do)
        .map(c => c.tie_pole_b)
        .filter(Boolean)
    );
    (ng.poles || []).forEach(p => {
      if (!p.lat || !p.lon) return;
      const isTieB = tieBSet.has(p.so_cot);
      if (p.feeder === 'TBA_TU' && !isTieB && nbMeta && nbMeta.lat && nbMeta.lon && map.distance([p.lat, p.lon], [nbMeta.lat, nbMeta.lon]) < 15) return;
      const nbMk = L.circleMarker([p.lat, p.lon], {
        radius: isTieB ? 6 : 3.5,
        color: isTieB ? '#065f46' : '#047857',
        fillColor: isTieB ? '#10b981' : '#34d399',
        fillOpacity: 0.9,
      }).addTo(map);
      nbMk.on('click', ev => {
        if (lvTabState.rulerActive) {
          L.DomEvent.stopPropagation(ev);
          _addRulerPoint(p.lat, p.lon, p.so_cot);
        }
      });
      if (lvTabState.showLabels) {
        nbMk.bindTooltip(`${_lvEsc(p.so_cot)}`, {
          permanent: true,
          direction: 'right',
          offset: [4, 0],
          className: isTieB
            ? 'text-[10px] font-bold text-emerald-950 bg-emerald-100 border border-emerald-500 px-1 rounded shadow'
            : 'text-[9px] font-semibold text-emerald-900 bg-white/85 border border-emerald-300 px-1 rounded',
        });
      } else if (isTieB) {
        nbMk.bindTooltip(`🔗 Đóng lèo: ${_lvEsc(ng.ten_tba)} • Cột ${_lvEsc(p.so_cot)}`);
      } else {
        nbMk.bindTooltip(`Trạm ${_lvEsc(ng.ten_tba)} • Cột ${_lvEsc(p.so_cot)}`);
      }
    });
  });

  // Neighbor TBAs with IEC 60617 symbols (active target highlighted vs available vs saturated)
  (d.neighbors || []).forEach(nb => {
    if (!nb.lat || !nb.lon) return;
    bounds.push([nb.lat, nb.lon]);
    const isActTgt = activeTargetCodes.has(nb.ma_diem_do);
    const isFull = Number(nb.headroom_kva || 0) < 5.0 && !isActTgt;
    const nbRole = isActTgt ? 'active_target' : (isFull ? 'neighbor_full' : 'neighbor_ok');
    const nbIs1p = Boolean(nb.is_single_phase);
    const nbTipDir = (st.lat && Number(nb.lat) >= Number(st.lat)) ? 'top' : 'bottom';
    const nbTipOff = nbTipDir === 'top' ? [0, -24] : [0, 22];
    L.marker([nb.lat, nb.lon], {
      icon: _buildLvTbaDivIcon({ role: nbRole, pct: Number(nb.cur_pct || 0), is1p: nbIs1p }),
      zIndexOffset: isActTgt ? 850 : (isFull ? 400 : 650),
    }).addTo(map)
      .bindPopup(`<b>${isActTgt ? '🎯 Trạm nhận đang chọn:' : '🏭 TBA lân cận:'} ${_lvEsc(nb.ten_tba)}</b><br>Mã ĐĐ: ${_lvEsc(nb.ma_diem_do)} • S<sub>đm</sub>: ${nb.sdm} kVA (${nbIs1p ? '1P' : '3P'})<br>Tải: <b>${nb.cur_pct}%</b> • Dư: <b>${nb.headroom_kva} kVA</b> • Cách ${nb.distance_m} m`)
      .bindTooltip(`${isActTgt ? '🎯' : (isFull ? '⚪' : '🟢')} ${_lvEsc(nb.ten_tba)} (${nb.cur_pct}% • dư ${nb.headroom_kva} kVA)`, {
        permanent: isActTgt,
        direction: nbTipDir,
        offset: nbTipOff,
        className: isActTgt ? 'text-[10px] font-extrabold text-emerald-950 bg-emerald-50 border-2 border-emerald-500 px-1.5 py-0.5 rounded shadow-md' : 'text-[10px] font-bold text-emerald-900 bg-white/95 border border-emerald-400 px-1.5 py-0.5 rounded shadow',
      });
  });

  // Dashed jumper lines for ALL active cuts (or Domino 2-step plan when selected)
  const isAfterPhase = lvTabState.mapPhase === 'after';
  const domPlans = (d.cluster_saturation_fallback && d.cluster_saturation_fallback.domino_plans) || [];
  const activeDom = (lvTabState.activeDominoIdx >= 0 && domPlans[lvTabState.activeDominoIdx]) ? domPlans[lvTabState.activeDominoIdx] : null;
  if (activeDom) {
    if (activeDom.step1_tie_b_lat && activeDom.step1_tie_b_lon && activeDom.step1_tie_c_lat && activeDom.step1_tie_c_lon) {
      const j1 = L.polyline([[activeDom.step1_tie_b_lat, activeDom.step1_tie_b_lon], [activeDom.step1_tie_c_lat, activeDom.step1_tie_c_lon]], {
        color: '#7c3aed', weight: 4.5, dashArray: '6, 5',
      }).addTo(map);
      j1.bindTooltip(`🔗 Domino B1 (B→C): ${activeDom.step1_tie_b} ↔ ${activeDom.step1_tie_c} (${activeDom.step1_dist_m}m • ${activeDom.step1_kva} kVA)`, { permanent: true, direction: 'center', className: 'text-[10px] font-bold text-purple-950 bg-purple-100/95 border border-purple-500 px-1.5 py-0.5 rounded shadow' });
      bounds.push([activeDom.step1_tie_b_lat, activeDom.step1_tie_b_lon], [activeDom.step1_tie_c_lat, activeDom.step1_tie_c_lon]);
    }
    if (activeDom.step1_cut_b_lat && activeDom.step1_cut_b_lon) {
      L.circleMarker([activeDom.step1_cut_b_lat, activeDom.step1_cut_b_lon], { radius: 9, color: '#5b21b6', weight: 2.5, fillColor: '#8b5cf6', fillOpacity: 0.95 }).addTo(map)
        .bindTooltip(`✂️ B1 Cắt ${activeDom.step1_cut_b} (${activeDom.step1_kva} kVA)`, { permanent: true, direction: 'top', offset: [0, -8], className: 'text-[10px] font-bold text-purple-950 bg-purple-100 border border-purple-500 px-1.5 py-0.5 rounded shadow' });
    }
    if (activeDom.step2_tie_a_lat && activeDom.step2_tie_a_lon && activeDom.step2_tie_b_lat && activeDom.step2_tie_b_lon) {
      const j2 = L.polyline([[activeDom.step2_tie_a_lat, activeDom.step2_tie_a_lon], [activeDom.step2_tie_b_lat, activeDom.step2_tie_b_lon]], {
        color: '#ea580c', weight: 4.5, dashArray: '6, 5',
      }).addTo(map);
      j2.bindTooltip(`🔗 Domino B2 (A→B): ${activeDom.step2_tie_a} ↔ ${activeDom.step2_tie_b} (${activeDom.step2_dist_m}m • ${activeDom.step2_kva} kVA)`, { permanent: true, direction: 'center', className: 'text-[10px] font-bold text-orange-950 bg-orange-100/95 border border-orange-500 px-1.5 py-0.5 rounded shadow' });
      bounds.push([activeDom.step2_tie_a_lat, activeDom.step2_tie_a_lon], [activeDom.step2_tie_b_lat, activeDom.step2_tie_b_lon]);
    }
    if (activeDom.step2_cut_a_lat && activeDom.step2_cut_a_lon) {
      L.circleMarker([activeDom.step2_cut_a_lat, activeDom.step2_cut_a_lon], { radius: 9, color: '#7c2d12', weight: 2.5, fillColor: '#ea580c', fillOpacity: 0.95 }).addTo(map)
        .bindTooltip(`✂️ B2 Cắt ${activeDom.step2_cut_a} (${activeDom.step2_kva} kVA)`, { permanent: true, direction: 'top', offset: [0, -8], className: 'text-[10px] font-bold text-orange-950 bg-amber-100 border border-orange-500 px-1.5 py-0.5 rounded shadow' });
    }
  } else {
    activeCuts.forEach(ac => {
      if (ac && ac.tie_pole_a_lat && ac.tie_pole_a_lon && ac.tie_pole_b_lat && ac.tie_pole_b_lon) {
        const jumper = L.polyline([[ac.tie_pole_a_lat, ac.tie_pole_a_lon], [ac.tie_pole_b_lat, ac.tie_pole_b_lon]], {
          color: isAfterPhase ? '#10b981' : '#ea580c',
          weight: 4,
          dashArray: isAfterPhase ? null : '6, 5',
        }).addTo(map);
        const tieVerb = (ac.distance_m <= 65)
          ? (isAfterPhase ? 'Đã đóng lèo' : 'Đóng lèo')
          : (isAfterPhase ? 'Đã kéo cầu nối' : 'Kéo mới cầu nối');
        const lbl = ac.is_pole_tie
          ? `🔗 ${tieVerb} ${ac.tie_pole_a} ↔ ${ac.tie_pole_b} (${ac.distance_m}m • ${ac.transfer_kva} kVA)`
          : `➜ Nối ${ac.distance_m}m • ${ac.transfer_kva} kVA`;
        jumper.bindTooltip(lbl, { permanent: true, direction: 'center', className: 'text-[10px] font-bold text-orange-950 bg-orange-100/95 border border-orange-400 px-1.5 py-0.5 rounded shadow' });
      }
    });
  }

  // VIP PRO GIS Overlays: New Substation (Anchor + Cut + Load Centroid) & Bottleneck Conductor Spans
  const fbMap = d.cluster_saturation_fallback || {};
  const poleCoords = {};
  (d.poles_detail || []).forEach(p => {
    if (p.lat && p.lon) poleCoords[p.so_cot] = [Number(p.lat), Number(p.lon)];
  });
  if (lvTabState.mapOverlayMode === 'new_tba' && fbMap.new_substation_hint) {
    const nsh = fbMap.new_substation_hint;
    if (nsh.centroid_lat && nsh.centroid_lon) {
      L.circle([nsh.centroid_lat, nsh.centroid_lon], {
        radius: 65, color: '#e11d48', weight: 2, dashArray: '4, 4', fillColor: '#fda4af', fillOpacity: 0.25,
      }).addTo(map);
    }
    const ancPos = poleCoords[nsh.anchor_pole] || (nsh.lat && nsh.lon ? [nsh.lat, nsh.lon] : null);
    if (ancPos) {
      L.circleMarker(ancPos, {
        radius: 12, color: '#881337', weight: 3, fillColor: '#e11d48', fillOpacity: 0.95,
      }).addTo(map).bindTooltip(
        `🏗️ CẤY TBA MỚI ${nsh.recommended_sdm || 160} kVA tại ${nsh.anchor_pole} (${nsh.subtree_kva} kVA • ΔU còn ${nsh.new_vdrop_pct ?? '--'}%)`,
        { permanent: true, direction: 'top', offset: [0, -10], className: 'text-[10px] font-extrabold text-rose-950 bg-rose-100 border-2 border-rose-600 px-2 py-0.5 rounded shadow-md' }
      );
      bounds.push(ancPos);
    }
    if (nsh.cut_pole && nsh.cut_pole !== nsh.anchor_pole && poleCoords[nsh.cut_pole]) {
      L.circleMarker(poleCoords[nsh.cut_pole], {
        radius: 9, color: '#065f46', weight: 2.5, fillColor: '#10b981', fillOpacity: 0.95,
      }).addTo(map).bindTooltip(
        `✂️ Điểm tách nhánh cấp 2 chiều: ${nsh.cut_pole}`,
        { permanent: true, direction: 'bottom', offset: [0, 8], className: 'text-[10px] font-bold text-emerald-950 bg-emerald-100 border border-emerald-600 px-1.5 py-0.5 rounded shadow' }
      );
      bounds.push(poleCoords[nsh.cut_pole]);
    }
  } else if (lvTabState.mapOverlayMode === 'conductor' && fbMap.conductor_upgrade_hint && Array.isArray(fbMap.conductor_upgrade_hint.spans)) {
    fbMap.conductor_upgrade_hint.spans.forEach((sp, si) => {
      const p1 = poleCoords[sp.from];
      const p2 = poleCoords[sp.to];
      if (p1 && p2) {
        const hl = L.polyline([p1, p2], { color: '#9333ea', weight: 6, opacity: 0.9, dashArray: '8, 4' }).addTo(map);
        hl.bindTooltip(`🧵 Thay dây ${sp.from}→${sp.to}: ${sp.from_wire}→${sp.to_wire} (${sp.len_m}m • ${sp.i_amp}A)`, { sticky: true });
        if (si < 3) bounds.push(p1, p2);
      }
    });
  }
  lvTabState.lastBounds = bounds;
  const cam = lvTabState.mapCamera;
  const camValid = cam && cam.stationCode === st.ma_diem_do && cam.center && cam.zoom != null
    && Math.abs(Number(cam.center.lat) - Number(st.lat)) < 0.15
    && Math.abs(Number(cam.center.lng) - Number(st.lon)) < 0.15
    && Number(cam.zoom) >= 12 && Number(cam.zoom) <= 21;
  if (camValid) {
    map.setView(cam.center, cam.zoom, { animate: false });
  } else {
    lvTabState.mapCamera = null;
    if (bounds.length > 1) {
      map.fitBounds(bounds, { padding: [25, 25] });
    }
  }
  setTimeout(() => {
    try {
      map.invalidateSize();
      if (!lvTabState.mapCamera && bounds.length > 1) {
        map.fitBounds(bounds, { padding: [25, 25] });
      }
    } catch (_) { }
  }, 100);

  // Dynamic Legend update
  const leg = document.getElementById('lvMapLegend');
  if (leg) {
    const chordLegItem = (d.chord_loop_edges && d.chord_loop_edges.length) ? `<span><span class="inline-block w-3 border-b-2 border-dashed border-purple-600 align-middle mr-1"></span>Cạnh vòng TTHT</span>` : '';
    const tbaLegRow = `<div class="flex flex-wrap items-center gap-x-2.5 pt-0.5 mt-0.5 border-t border-slate-200 text-[9.5px] text-slate-700"><span><span class="inline-block w-2.5 h-2.5 rounded-sm bg-rose-50 border-2 border-rose-700 align-middle mr-1"></span>TBA Nguồn (IEC)</span><span><span class="inline-block w-2.5 h-2.5 rounded-full bg-emerald-50 border-2 border-emerald-700 align-middle mr-1"></span>TBA Nhận</span><span><span class="inline-block w-2.5 h-2.5 rounded-full align-middle mr-1 border border-slate-400" style="background:conic-gradient(#2563eb 0 180deg,#dc2626 180deg 360deg)"></span>Cột/Dây đi chung</span><span><span class="inline-block w-3 border-b-2 border-dashed border-red-600 align-middle mr-1"></span>Đứt mạch TBA</span>${chordLegItem}</div>`;
    if (lvTabState.mapLayer === 'loading') {
      leg.innerHTML = `<div class="font-bold text-slate-800 mb-0.5">🔥 Nhiệt Mang tải Dây (%I / I<sub>đm</sub>)</div>
        <div class="flex flex-wrap gap-x-2.5"><span><span class="inline-block w-2.5 h-1 bg-[#16a34a] align-middle mr-1"></span>&lt;50%</span><span><span class="inline-block w-2.5 h-1 bg-[#eab308] align-middle mr-1"></span>50–80%</span><span><span class="inline-block w-2.5 h-1 bg-[#f97316] align-middle mr-1"></span>80–100%</span><span><span class="inline-block w-2.5 h-1 bg-[#dc2626] align-middle mr-1"></span>&gt;100% (Quá tải)</span></div>${tbaLegRow}`;
    } else if (lvTabState.mapLayer === 'vdrop') {
      leg.innerHTML = `<div class="font-bold text-slate-800 mb-0.5">📉 Nhiệt Sụt áp (ΔU%)</div>
        <div class="flex flex-wrap gap-x-2.5"><span><span class="inline-block w-2.5 h-1 bg-[#16a34a] align-middle mr-1"></span>&lt;3%</span><span><span class="inline-block w-2.5 h-1 bg-[#eab308] align-middle mr-1"></span>3–5%</span><span><span class="inline-block w-2.5 h-1 bg-[#f97316] align-middle mr-1"></span>5–8%</span><span><span class="inline-block w-2.5 h-1 bg-[#dc2626] align-middle mr-1"></span>&gt;8% (Sụt áp sâu)</span></div>${tbaLegRow}`;
    } else {
      leg.innerHTML = `<div class="font-bold text-slate-800 mb-0.5">🎨 Sơ đồ Hạ thế (${isAfterPhase ? 'Sau san tải' : 'Hiện trạng'})</div>
        <div class="flex flex-wrap gap-x-2.5"><span><span class="inline-block w-2.5 h-1 bg-[#2563eb] align-middle mr-1"></span>Lộ A</span><span><span class="inline-block w-2.5 h-1 bg-[#16a34a] align-middle mr-1"></span>Lộ B</span><span><span class="inline-block w-2.5 h-1 bg-[#dc2626] align-middle mr-1"></span>Lộ C</span><span><span class="inline-block w-2.5 h-1 bg-[#7c3aed] align-middle mr-1"></span>Lộ D</span><span><span class="inline-block w-2.5 h-1 ${isAfterPhase ? 'bg-[#10b981]' : 'bg-[#f97316]'} align-middle mr-1"></span>${isAfterPhase ? 'Đã chuyển sang Trạm B' : 'Nhánh cắt chuyển'}</span></div>${tbaLegRow}`;
    }
  }

  // Wire summary badge at top-right of map
  const wireBadge = document.getElementById('lvMapWireBadge');
  if (wireBadge) {
    const fItems = (d.feeders || []).filter(f => f.feeder !== 'TBA_TU');
    wireBadge.innerHTML = fItems.length
      ? `<span class="font-bold text-slate-700">🔌 Tiết diện dây:</span> ` + fItems.map(f => `<span class="px-1.5 py-0.5 rounded bg-amber-50 border border-amber-300 font-bold text-amber-950">Lộ ${_lvEsc(f.feeder)}: ${_lvEsc(f.wire_type)}</span>`).join(' ')
      : '';
  }

  // Interactive multi-point distance ruler (snaps to poles or free clicks)
  if (lvTabState.rulerActive) {
    map.getContainer().style.cursor = 'crosshair';
    _redrawRuler();
    map.on('click', ev => {
      if (!lvTabState.rulerActive) return;
      _addRulerPoint(ev.latlng.lat, ev.latlng.lng);
    });
    map.on('dblclick', ev => {
      if (!lvTabState.rulerActive) return;
      L.DomEvent.stopPropagation(ev);
      lvTabState.rulerPts = [];
      rLayer.clearLayers();
    });
  }
}

async function saveLvTabAdjacency(codeA, codeB, distM) {
  const res = await fetch('/api/capacity/adjacency', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ma_diem_do_a: codeA, ma_diem_do_b: codeB, note: `Liên thông 0.4kV (~${Math.round(distM || 0)}m)` }),
  });
  if (!res.ok) return alert('Lỗi lưu liên thông');
  alert('✅ Đã lưu cặp liên thông 0.4kV!');
  await runLvTabAnalysis();
}

function copyLvTabZalo(soCot, feeder, targetName, kva, aAfter, bAfter, lossSaved) {
  const st = lvTabState.data?.station || {};
  const txt = [
    `[LỆNH CHUYỂN TẢI HẠ THẾ 0.4kV] ${st.ten_tba} (${st.ma_diem_do})`,
    `• Phương án: Cắt lèo tại Cột ${soCot} (Lộ ${feeder}) → Đóng chuyển tải sang ${targetName}`,
    `• Công suất chuyển: ~${kva} kVA | Trạm A: ${st.cur_pct}% → ${aAfter}% | Trạm nhận: ${bAfter}%`,
    `• Tổn thất 2 trạm: ${lossSaved >= 0 ? `Giảm ${lossSaved} kW` : `Thay đổi +${Math.abs(lossSaved)} kW`}`,
  ].join('\n');
  navigator.clipboard.writeText(txt).then(() => alert('✅ Đã chép Lệnh Thao tác Zalo vào Clipboard!'));
}

function _isLvGuestSimMode() {
  return typeof _adminReadonlyState !== 'undefined' && _adminReadonlyState.readonly_public && !_adminReadonlyState.unlocked;
}

async function saveLvSpanWireOverride(poleFrom, poleTo, wireType, targetStationCode = '') {
  const maDiemDo = targetStationCode || lvTabState.data?.station?.ma_diem_do;
  if (!maDiemDo) return;
  if (_isLvGuestSimMode()) {
    if (poleFrom && poleTo) {
      lvTabState.simSpanWires[`${poleFrom}=>${poleTo}`] = { from: poleFrom, to: poleTo, wire_type: wireType };
    }
    await runLvTabAnalysis();
    return;
  }
  const res = await fetch('/api/capacity/lv-span-wire', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ma_diem_do: maDiemDo, pole_from: poleFrom, pole_to: poleTo, wire_type: wireType }),
  });
  if (!res.ok) return alert('Lỗi lưu tiết diện khoảng cột');
  await runLvTabAnalysis();
}

function _getLvStationWireContext(d, targetStationCode = '') {
  const code = targetStationCode || d?.station?.ma_diem_do || '';
  if (!d || !code || code === d.station?.ma_diem_do) {
    const edges = (d?.edges || []).filter(e => !e.is_tie);
    const poles = (d?.poles_detail || []).map(p => p.so_cot);
    return { ma_diem_do: d?.station?.ma_diem_do || '', ten_tba: d?.station?.ten_tba || '', edges, poles, isNeighbor: false };
  }
  const ng = (d.neighbor_grids || []).find(g => g.ma_diem_do === code);
  if (!ng) return _getLvStationWireContext(d, '');
  const edges = (ng.edges || []).filter(e => !e.is_tie);
  const poleSet = new Set((ng.poles || []).map(p => p.so_cot));
  edges.forEach(e => { if (e.from) poleSet.add(e.from); if (e.to) poleSet.add(e.to); });
  return { ma_diem_do: ng.ma_diem_do, ten_tba: ng.ten_tba, edges, poles: [...poleSet], isNeighbor: true };
}

function _getLvSubtreeSpans(edges, poleFrom, poleTo, filterFeeder = '') {
  const spans = [];
  const seen = new Set();
  const edgeMatchesFd = (e) => {
    if (!filterFeeder) return true;
    if (e.feeder === filterFeeder) return true;
    return Array.isArray(e.shared_feeders) && e.shared_feeders.includes(filterFeeder);
  };
  const addSpan = (f, t) => {
    const k = `${f}=>${t}`;
    if (!seen.has(k)) { seen.add(k); spans.push({ from: f, to: t }); }
  };
  if (poleFrom && poleTo) addSpan(poleFrom, poleTo);
  const children = {};
  (edges || []).forEach(e => {
    if (e.is_tie || !edgeMatchesFd(e)) return;
    if (!children[e.from]) children[e.from] = [];
    children[e.from].push(e.to);
  });
  const q = [poleTo];
  const vis = new Set([poleTo]);
  while (q.length) {
    const cur = q.shift();
    for (const ch of (children[cur] || [])) {
      addSpan(cur, ch);
      if (!vis.has(ch)) {
        vis.add(ch);
        q.push(ch);
      }
    }
  }
  return spans;
}

function _getLvPathSpans(edges, startPole, endPole) {
  if (!startPole || !endPole || startPole === endPole) return [];
  const adj = {};
  (edges || []).forEach(e => {
    if (e.is_tie) return;
    if (!adj[e.from]) adj[e.from] = [];
    if (!adj[e.to]) adj[e.to] = [];
    adj[e.from].push({ nb: e.to, edge: { from: e.from, to: e.to } });
    adj[e.to].push({ nb: e.from, edge: { from: e.from, to: e.to } });
  });
  const q = [[startPole, []]];
  const vis = new Set([startPole]);
  while (q.length) {
    const [cur, path] = q.shift();
    if (cur === endPole) return path;
    for (const step of (adj[cur] || [])) {
      if (!vis.has(step.nb)) {
        vis.add(step.nb);
        q.push([step.nb, path.concat([step.edge])]);
      }
    }
  }
  return [];
}

async function saveLvSpanWireSubtree(poleFrom, poleTo, wireType, targetStationCode = '', filterFeeder = '') {
  const d = lvTabState.data;
  const ctx = _getLvStationWireContext(d, targetStationCode);
  if (!ctx.ma_diem_do) return;
  const spans = _getLvSubtreeSpans(ctx.edges, poleFrom, poleTo, filterFeeder);
  if (_isLvGuestSimMode()) {
    spans.forEach(sp => {
      if (sp.from && sp.to) lvTabState.simSpanWires[`${sp.from}=>${sp.to}`] = { from: sp.from, to: sp.to, wire_type: wireType };
    });
    await runLvTabAnalysis();
    return;
  }
  const res = await fetch('/api/capacity/lv-span-wire-batch', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ma_diem_do: ctx.ma_diem_do, spans, wire_type: wireType, note: `Nhánh ${poleFrom}->${poleTo}` }),
  });
  if (!res.ok) return alert('Lỗi lưu tiết diện cả nhánh');
  await runLvTabAnalysis();
}

async function resetLvAllWireOverrides(targetStationCode = '') {
  const d = lvTabState.data;
  const ctx = _getLvStationWireContext(d, targetStationCode || lvTabState.wireEditorStation || '');
  if (!ctx.ma_diem_do) return;
  if (_isLvGuestSimMode()) {
    lvTabState.simSpanWires = {};
    closeLvWireEditorModal();
    await runLvTabAnalysis();
    openLvWireEditorModal('ALL', ctx.ma_diem_do);
    return;
  }
  if (!confirm(`Khôi phục toàn bộ khoảng cột của ${ctx.ten_tba} (${ctx.ma_diem_do}) về nguồn Tự động (BM2 2027 / Đo xa)?`)) return;
  const res = await fetch('/api/capacity/lv-span-wire-batch', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ma_diem_do: ctx.ma_diem_do, reset_all: true }),
  });
  if (!res.ok) return alert('Lỗi khôi phục');
  closeLvWireEditorModal();
  await runLvTabAnalysis();
  openLvWireEditorModal('ALL', ctx.ma_diem_do);
}

function closeLvWireEditorModal() {
  const el = document.getElementById('lvWireEditorModal');
  if (el) el.remove();
}

function openLvWireEditorModal(defaultFeeder = 'ALL', targetStationCode = '') {
  const d = lvTabState.data;
  if (!d || !d.has_lv_topology) return;
  closeLvWireEditorModal();

  const ctx = _getLvStationWireContext(d, targetStationCode);
  lvTabState.wireEditorStation = ctx.ma_diem_do;
  const wireOpts = ['ABC95_95', 'ABC95_70', 'ABC95_50', 'ABC120', 'ABC95', 'ABC70', 'ABC50', 'AV-120', 'AV-95', 'AV-70', 'AV-50', 'CV-95', 'CV-70'];
  const edges = ctx.edges;
  const polesList = ctx.poles;
  const feeders = [...new Set(edges.map(e => e.feeder))].sort();
  const stationChoices = [
    { code: d.station.ma_diem_do, label: `[TBA Chính] ${d.station.ten_tba} (${d.station.ma_diem_do})` },
    ...(d.neighbor_grids || []).map(ng => ({
      code: ng.ma_diem_do,
      label: `[TBA Lân cận] ${ng.ten_tba} (${ng.ma_diem_do})`,
    })),
  ];

  const modal = document.createElement('div');
  modal.id = 'lvWireEditorModal';
  modal.className = 'fixed inset-0 z-[1200] bg-slate-900/60 backdrop-blur-sm flex items-center justify-center p-3';
  modal.innerHTML = `
    <div class="bg-white rounded-2xl border border-slate-300 shadow-2xl w-full max-w-4xl max-h-[90vh] flex flex-col overflow-hidden">
      <div class="bg-[#164397] text-white px-4 py-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <div class="font-extrabold text-sm">🛠️ Chỉnh Sửa Chuyên Sâu Tiết Diện Dây Hạ Thế — ${_lvEsc(ctx.ten_tba)}</div>
          <div class="text-[11px] text-blue-100">Hỗ trợ sửa cả TBA chính lẫn TBA lân cận: đổi theo dải cột X → Y, đổi cả nhánh hạ lưu, hoặc từng khoảng (${edges.length} khoảng)</div>
        </div>
        <div class="flex items-center gap-2">
          <select id="lvWeStationSelect" onchange="openLvWireEditorModal('ALL', this.value)" class="px-2 py-1 rounded bg-white text-slate-900 text-xs font-bold border border-blue-200 max-w-[280px]">
            ${stationChoices.map(sc => `<option value="${_lvEsc(sc.code)}" ${sc.code === ctx.ma_diem_do ? 'selected' : ''}>${_lvEsc(sc.label)}</option>`).join('')}
          </select>
          <button type="button" onclick="closeLvWireEditorModal()" class="px-2.5 py-1 rounded bg-white/20 hover:bg-white/30 text-white text-xs font-bold cursor-pointer" data-tip="Thực hiện thao tác: ✕ Đóng.">✕ Đóng</button>
        </div>
      </div>

      <div class="p-4 bg-slate-50 border-b border-slate-200 space-y-2.5">
        <div class="text-xs font-bold text-slate-800">⚡ Áp dụng nhanh theo Dải / Nhánh (Không cần sửa từng khoảng):</div>
        <div class="grid grid-cols-1 md:grid-cols-12 gap-2 items-end text-xs">
          <div class="md:col-span-3">
            <label class="block text-[10px] font-semibold text-slate-600 mb-0.5">Từ cột bắt đầu</label>
            <select id="lvWeFromPole" class="w-full px-2 py-1.5 rounded border border-slate-300 bg-white">
              ${polesList.map(p => `<option value="${_lvEsc(p)}">${_lvEsc(p)}</option>`).join('')}
            </select>
          </div>
          <div class="md:col-span-3">
            <label class="block text-[10px] font-semibold text-slate-600 mb-0.5">Phạm vi áp dụng</label>
            <select id="lvWeScope" onchange="document.getElementById('lvWeToWrap').classList.toggle('hidden', this.value !== 'path')" class="w-full px-2 py-1.5 rounded border border-slate-300 bg-white">
              <option value="subtree">Từ cột này về cuối nhánh</option>
              <option value="path">Dải từ cột này → Đến cột...</option>
            </select>
          </div>
          <div id="lvWeToWrap" class="md:col-span-2 hidden">
            <label class="block text-[10px] font-semibold text-slate-600 mb-0.5">Đến cột kết thúc</label>
            <select id="lvWeToPole" class="w-full px-2 py-1.5 rounded border border-slate-300 bg-white">
              ${polesList.map(p => `<option value="${_lvEsc(p)}">${_lvEsc(p)}</option>`).join('')}
            </select>
          </div>
          <div class="md:col-span-2">
            <label class="block text-[10px] font-semibold text-slate-600 mb-0.5">Loại dây mới</label>
            <select id="lvWeWire" class="w-full px-2 py-1.5 rounded border border-slate-300 bg-white font-semibold">
              ${wireOpts.map(w => `<option value="${w}">${w}</option>`).join('')}
              <option value="AUTO">♻️ Về Tự động</option>
            </select>
          </div>
          <div class="md:col-span-2">
            <button type="button" onclick="applyLvWireCascadeFromModal()" class="w-full px-3 py-1.5 rounded bg-emerald-600 hover:bg-emerald-700 text-white font-bold cursor-pointer" data-tip="Thực hiện thao tác: ✓ Áp dụng.">✓ Áp dụng</button>
          </div>
        </div>
      </div>

      <div class="px-4 py-2 bg-white border-b flex flex-wrap items-center justify-between gap-2 text-xs">
        <div class="flex flex-wrap items-center gap-1.5">
          <select id="lvWeFeederFilter" onchange="renderLvWireModalRows()" class="px-2 py-1 rounded border border-slate-300 font-semibold">
            <option value="ALL">Tất cả các lộ (${edges.length} khoảng)</option>
            ${feeders.map(fd => `<option value="${_lvEsc(fd)}" ${defaultFeeder === fd ? 'selected' : ''}>Lộ ${_lvEsc(fd)}</option>`).join('')}
          </select>
          <input id="lvWeSearch" oninput="renderLvWireModalRows()" placeholder="Tìm nhanh số cột (vd: A3, B2/1)..." class="px-2.5 py-1 rounded border border-slate-300 w-52" />
        </div>
        <button type="button" onclick="resetLvAllWireOverrides()" class="px-2.5 py-1 rounded bg-rose-50 hover:bg-rose-100 border border-rose-200 text-rose-700 font-bold cursor-pointer" data-tip="Thực hiện thao tác: ♻️ Xóa hết chỉnh tay (Về BM2).">♻️ Xóa hết chỉnh tay (Về BM2)</button>
      </div>

      <div class="flex-1 overflow-y-auto">
        <table class="w-full text-xs">
          <thead class="bg-slate-100 text-slate-700 sticky top-0 border-b">
            <tr>
              <th class="p-2 text-left">Khoảng cột (Từ → Đến)</th>
              <th class="p-2 text-center">Lộ</th>
              <th class="p-2 text-center">Cấp đường dây</th>
              <th class="p-2 text-left">Nguồn hiện tại</th>
              <th class="p-2 text-right">Đổi tiết diện</th>
            </tr>
          </thead>
          <tbody id="lvWeTableBody" class="divide-y divide-slate-100"></tbody>
        </table>
      </div>
    </div>`;
  document.body.appendChild(modal);
  renderLvWireModalRows();
}

function renderLvWireModalRows() {
  const d = lvTabState.data;
  const tbody = document.getElementById('lvWeTableBody');
  if (!d || !tbody) return;
  const ctx = _getLvStationWireContext(d, lvTabState.wireEditorStation || '');
  const fdFlt = document.getElementById('lvWeFeederFilter')?.value || 'ALL';
  const q = (document.getElementById('lvWeSearch')?.value || '').trim().toUpperCase();
  const wireOpts = ['ABC95_95', 'ABC95_70', 'ABC95_50', 'ABC120', 'ABC95', 'ABC70', 'ABC50', 'AV-120', 'AV-95', 'AV-70', 'AV-50', 'CV-95', 'CV-70'];

  const rows = ctx.edges.filter(e => {
    if (e.is_tie) return false;
    if (fdFlt !== 'ALL' && e.feeder !== fdFlt) return false;
    if (q && !e.from.toUpperCase().includes(q) && !e.to.toUpperCase().includes(q)) return false;
    return true;
  });

  tbody.innerHTML = rows.map(e => {
    const isLat = (e.to || '').includes('/');
    const badgeCol = e.wire_tier === 1 ? 'bg-blue-100 text-blue-800'
      : e.wire_tier === 2 ? 'bg-emerald-100 text-emerald-800'
        : e.wire_tier === 3 ? 'bg-sky-100 text-sky-800'
          : 'bg-amber-100 text-amber-800';
    return `<tr class="hover:bg-slate-50">
      <td class="p-2 font-semibold text-slate-900">${_lvEsc(e.from)} → ${_lvEsc(e.to)}</td>
      <td class="p-2 text-center font-bold text-[#164397]">${_lvEsc(e.feeder)}</td>
      <td class="p-2 text-center">${isLat ? '<span class="px-1.5 py-0.5 rounded bg-amber-50 text-amber-800 text-[10px]">Nhánh rẽ</span>' : '<span class="px-1.5 py-0.5 rounded bg-slate-100 text-slate-700 text-[10px]">Trục chính</span>'}</td>
      <td class="p-2"><span class="px-1.5 py-0.5 rounded text-[10px] font-semibold ${badgeCol}">${_lvEsc(e.wire_source || 'Mặc định')}</span></td>
      <td class="p-2 text-right">
        <select onchange="saveLvSpanWireOverride('${_lvEsc(e.from)}','${_lvEsc(e.to)}', this.value, '${_lvEsc(ctx.ma_diem_do)}').then(() => openLvWireEditorModal('${_lvEsc(fdFlt)}', '${_lvEsc(ctx.ma_diem_do)}'))" class="px-1.5 py-0.5 rounded border border-slate-300 bg-white font-semibold">
          ${wireOpts.map(w => `<option value="${w}" ${e.wire_type === w ? 'selected' : ''}>${w}</option>`).join('')}
          <option value="AUTO">♻️ Tự động</option>
        </select>
      </td>
    </tr>`;
  }).join('') || '<tr><td colspan="5" class="p-6 text-center text-slate-500">Không có khoảng cột nào khớp bộ lọc.</td></tr>';
}

async function applyLvWireCascadeFromModal() {
  const d = lvTabState.data;
  if (!d) return;
  const ctx = _getLvStationWireContext(d, lvTabState.wireEditorStation || '');
  const fromPole = document.getElementById('lvWeFromPole')?.value;
  const scope = document.getElementById('lvWeScope')?.value || 'subtree';
  const toPole = document.getElementById('lvWeToPole')?.value;
  const wireType = document.getElementById('lvWeWire')?.value || 'ABC70';
  const fdFlt = document.getElementById('lvWeFeederFilter')?.value || 'ALL';

  let spans = [];
  if (scope === 'path') {
    spans = _getLvPathSpans(ctx.edges, fromPole, toPole);
    if (!spans.length) return alert(`Không tìm thấy đường đi liên kết giữa cột ${fromPole} và cột ${toPole}!`);
  } else {
    const parentEdge = ctx.edges.find(e => !e.is_tie && e.to === fromPole);
    spans = _getLvSubtreeSpans(ctx.edges, parentEdge ? parentEdge.from : '', fromPole);
    if (!spans.length) return alert(`Cột ${fromPole} không có khoảng cột hạ lưu nào.`);
  }

  if (_isLvGuestSimMode()) {
    spans.forEach(sp => {
      if (sp.from && sp.to) lvTabState.simSpanWires[`${sp.from}=>${sp.to}`] = { from: sp.from, to: sp.to, wire_type: wireType };
    });
    await runLvTabAnalysis();
    openLvWireEditorModal(fdFlt, ctx.ma_diem_do);
    return;
  }

  const res = await fetch('/api/capacity/lv-span-wire-batch', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      ma_diem_do: ctx.ma_diem_do,
      spans,
      wire_type: wireType,
      note: scope === 'path' ? `Dải ${fromPole}->${toPole}` : `Nhánh từ ${fromPole}`,
    }),
  });
  if (!res.ok) return alert('Lỗi lưu hàng loạt tiết diện');
  await runLvTabAnalysis();
  openLvWireEditorModal(fdFlt, ctx.ma_diem_do);
}

window._lvOvState = { poleFeeders: {}, connectEdges: [] };

window._renderLvOvChips = function () {
  const pfHost = document.getElementById('lvOvPfList');
  if (pfHost) {
    const entries = Object.entries(window._lvOvState.poleFeeders || {});
    pfHost.innerHTML = entries.length
      ? entries.map(([pole, fds]) => `
          <span class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-sky-100 border border-sky-300 text-sky-900 font-semibold text-[11px]">
            Cột <b>${_lvEsc(pole)}</b> → Lộ <b>${_lvEsc(fds)}</b>
            <button type="button" onclick="delete window._lvOvState.poleFeeders['${_lvEsc(pole)}']; _renderLvOvChips();" class="text-rose-600 hover:text-rose-800 font-bold cursor-pointer">✕</button>
          </span>`).join('')
      : '<span class="text-[11px] text-slate-400 italic">Chưa sửa lộ cột nào (giữ theo dữ liệu TTHT).</span>';
  }
  const ceHost = document.getElementById('lvOvCeList');
  if (ceHost) {
    const pairs = window._lvOvState.connectEdges || [];
    ceHost.innerHTML = pairs.length
      ? pairs.map((pair, idx) => `
          <span class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-emerald-100 border border-emerald-300 text-emerald-900 font-semibold text-[11px]">
            <b>${_lvEsc(pair[0])}</b> ➔ <b>${_lvEsc(pair[1])}</b>
            <button type="button" onclick="window._lvOvState.connectEdges.splice(${idx}, 1); _renderLvOvChips();" class="text-rose-600 hover:text-rose-800 font-bold cursor-pointer">✕</button>
          </span>`).join('')
      : '<span class="text-[11px] text-slate-400 italic">Chưa thêm đoạn nối thủ công nào.</span>';
  }
};

window._addLvOvPoleFeeder = function () {
  const pole = (document.getElementById('lvOvPfPoleSel')?.value || '').trim();
  if (!pole) return alert('Vui lòng chọn cột cần sửa lộ.');
  const checked = Array.from(document.querySelectorAll('.lvOvFdChk:checked')).map(el => el.value);
  if (!checked.length) return alert('Vui lòng tích chọn ít nhất 1 lộ (A, B, C...) đi qua cột này.');
  window._lvOvState.poleFeeders[pole] = checked.join(',');
  _renderLvOvChips();
};

window._addLvOvConnectEdge = function () {
  const fromPole = (document.getElementById('lvOvCeFromSel')?.value || '').trim();
  const toPole = (document.getElementById('lvOvCeToSel')?.value || '').trim();
  if (!fromPole || !toPole) return alert('Vui lòng chọn đủ Từ cột và Đến cột.');
  if (fromPole === toPole) return alert('Hai cột nối phải khác nhau.');
  const exists = (window._lvOvState.connectEdges || []).some(p => p[0] === fromPole && p[1] === toPole);
  if (!exists) window._lvOvState.connectEdges.push([fromPole, toPole]);
  _renderLvOvChips();
};

window._applyLvOvBridge = function (idx) {
  const bridges = lvTabState.data?.disconnected_bridges || [];
  const br = bridges[idx];
  if (!br || !window._lvOvState) return;
  const ce = window._lvOvState.connectEdges;
  (br.pairs || []).forEach(pair => {
    const [u, v] = pair;
    if (u && v && !ce.some(x => (x[0] === u && x[1] === v) || (x[0] === v && x[1] === u))) {
      ce.push([u, v]);
    }
  });
  _renderLvOvChips();
};

window.openLvTopologyOverrideModal = function () {
  const d = lvTabState.data;
  if (!d) return;
  document.getElementById('lvTopoOverrideModal')?.remove();
  const st = d.station || {};
  const stName = st.ten_tba || d.station_name || '';
  const maDiemDo = st.ma_diem_do || d.ma_diem_do || '';
  const ov = d.topology_override || {};
  const anoms = d.topology_anomalies || [];
  const realWarns = anoms.filter(a => a.severity === 'warning');
  const infoNotes = anoms.filter(a => a.severity !== 'warning');
  const poles = Array.from(new Set((d.poles_detail || []).map(p => p.so_cot).filter(Boolean))).sort();

  const hubPoles = (d.poles_detail || []).filter(p => p.feeder === 'TBA_TU' && !p.is_disconnected).map(p => p.so_cot);
  const rootFds = Array.from(new Set((d.feeders || []).filter(f => f.feeder !== 'TBA_TU').map(f => f.root_pole).filter(Boolean)));
  const autoHubList = hubPoles.length ? hubPoles : rootFds;
  const autoHub = autoHubList.slice(0, 3).join(', ');
  const realFeeders = (d.feeders || []).filter(f => f.feeder && f.feeder !== 'TBA_TU');
  const feederList = Array.from(new Set(realFeeders.map(f => String(f.feeder || '').toUpperCase()))).sort();
  ['A', 'B', 'C', 'D', 'E'].forEach(fd => { if (!feederList.includes(fd)) feederList.push(fd); });
  const feederSummary = realFeeders.map(f => `<b>Lộ ${_lvEsc(f.feeder)}</b> (${f.pole_count || 0} cột, ${f.allocated_kva || 0} kVA)`).join(' • ');
  const discCount = (d.poles_detail || []).filter(p => p.is_disconnected).length;
  const discKva = Number(d.disconnected_kva || 0);
  const bridges = d.disconnected_bridges || [];
  const isGuestLocked = _isLvGuestSimMode();
  const hasPfEdits = Boolean(ov.pole_feeders && Object.keys(ov.pole_feeders).length);
  const hasMultiHubWarn = realWarns.some(w => w.code === 'MULTI_HUB_POLES');

  window._lvOvState = {
    poleFeeders: { ...(ov.pole_feeders || {}) },
    connectEdges: (ov.connect_edges || []).map(p => [p[0], p[1]]),
    autoHub: autoHubList[0] || '',
  };

  const rootOpts = [`<option value="" ${!ov.root_pole ? 'selected' : ''}>-- Giữ mặc định (${_lvEsc(autoHub || 'Tự động')}) --</option>`].concat(
    poles.map(sc => `<option value="${_lvEsc(sc)}" ${ov.root_pole === sc ? 'selected' : ''}>${_lvEsc(sc)}</option>`)
  ).join('');
  const poleOpts = ['<option value="">-- Chọn cột --</option>'].concat(
    poles.map(sc => `<option value="${_lvEsc(sc)}">${_lvEsc(sc)}</option>`)
  ).join('');

  const modal = document.createElement('div');
  modal.id = 'lvTopoOverrideModal';
  modal.className = 'fixed inset-0 z-[10050] bg-slate-900/50 backdrop-blur-[1px] flex items-center justify-center p-4';
  modal.innerHTML = `
    <div class="bg-white rounded-2xl border border-slate-200 shadow-2xl max-w-lg w-full p-5 space-y-3 text-xs max-h-[92vh] overflow-y-auto">
      <div class="flex items-start justify-between border-b pb-2.5 gap-2">
        <div>
          <h3 class="font-extrabold text-[#164397] text-sm">🛠️ Sửa Sơ đồ Cột — ${_lvEsc(stName)}</h3>
          <div class="text-[11px] text-slate-600 mt-0.5">TBA đặt tại <b>${_lvEsc(autoHub || 'chưa rõ')}</b> • ${feederSummary || 'Chưa có lộ'}</div>
        </div>
        <button type="button" onclick="document.getElementById('lvTopoOverrideModal')?.remove()" class="px-2 py-1 rounded bg-slate-100 hover:bg-slate-200 font-bold cursor-pointer">✕</button>
      </div>

      ${isGuestLocked ? `
      <div class="flex items-center justify-between gap-2 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-[11px] text-amber-950">
        <span>🔒 Đang ở <b>Chế độ Xem</b> — cần mở khóa để lưu sửa đổi.</span>
        <button type="button" onclick="document.getElementById('lvTopoOverrideModal')?.remove(); if(typeof openAdminPinModal==='function') openAdminPinModal('Nhập PIN Quản trị để lưu sửa sơ đồ');" class="px-2.5 py-1 rounded-lg bg-amber-600 hover:bg-amber-700 text-white font-bold cursor-pointer whitespace-nowrap">🔓 Mở khóa PIN</button>
      </div>` : ''}

      ${discCount > 0 ? `<div class="rounded-xl border border-rose-300 bg-rose-50 px-3 py-2 text-[11px] text-rose-900 font-bold">⚠️ Đang đứt mạch ${discCount} cột (${discKva} kVA chưa cộng tải về TBA).</div>` : ''}

      ${realWarns.length ? `
      <div class="rounded-xl border border-amber-300 bg-amber-50 p-2.5 text-[11px] text-amber-950 space-y-1">
        <div class="font-bold">Việc cần kiểm tra (${realWarns.length}):</div>
        <ul class="list-disc pl-4 space-y-0.5">${realWarns.map(a => `<li><b>${_lvEsc(a.title)}</b></li>`).join('')}</ul>
      </div>` : `<div class="rounded-xl border border-emerald-300 bg-emerald-50 px-3 py-2 text-[11px] text-emerald-950 font-semibold">🟢 Sơ đồ trạm hiện tại không phát hiện lỗi đứt mạch hay chéo dây.</div>`}

      <div class="rounded-xl border border-slate-200 bg-slate-50 p-2.5 space-y-2">
        <div class="flex flex-wrap items-center justify-between gap-1.5">
          <span class="font-bold text-slate-800">1. Nối 2 cột bị đứt mạch</span>
          <button type="button" onclick="document.getElementById('lvTopoOverrideModal')?.remove(); if(!lvTabState.connectMode) toggleLvConnectMode();" class="px-2 py-0.5 rounded bg-rose-100 hover:bg-rose-200 border border-rose-300 text-rose-900 font-bold text-[10px] cursor-pointer">🗺️ Bấm 2 cột trên bản đồ</button>
        </div>
        ${bridges.length ? `<div class="flex flex-wrap items-center gap-1.5">${bridges.map((b, bi) => `<button type="button" onclick="_applyLvOvBridge(${bi})" class="px-2.5 py-1 rounded-lg bg-rose-600 hover:bg-rose-700 text-white font-bold text-[11px] cursor-pointer">⚡ + ${_lvEsc(b.label)}</button>`).join('')}</div>` : ''}
        <div class="flex flex-wrap items-center gap-1.5">
          <select id="lvOvCeFromSel" class="rounded-lg border border-slate-300 px-2 py-1 bg-white min-w-[120px]">${poleOpts}</select>
          <span class="font-bold text-slate-500">➔</span>
          <select id="lvOvCeToSel" class="rounded-lg border border-slate-300 px-2 py-1 bg-white min-w-[120px]">${poleOpts}</select>
          <button type="button" onclick="_addLvOvConnectEdge()" class="px-2.5 py-1 rounded-lg bg-[#164397] text-white font-bold cursor-pointer">+ Nối</button>
        </div>
        <div id="lvOvCeList" class="flex flex-wrap gap-1.5"></div>
      </div>

      <details class="rounded-xl border border-slate-200 bg-slate-50 p-2.5" ${hasPfEdits ? 'open' : ''}>
        <summary class="font-bold text-slate-700 cursor-pointer select-none">2. Sửa màu Lộ của 1 cột (ví dụ cột đầu đi chung nhiều lộ) ▾</summary>
        <div class="mt-2 space-y-2">
          <div class="flex flex-wrap items-center gap-2">
            <select id="lvOvPfPoleSel" class="rounded-lg border border-slate-300 px-2 py-1 bg-white min-w-[130px]">${poleOpts}</select>
            <div class="flex items-center gap-2 flex-wrap">
              ${feederList.map(fd => `<label class="inline-flex items-center gap-1 cursor-pointer font-semibold"><input type="checkbox" class="lvOvFdChk" value="${_lvEsc(fd)}"> Lộ ${_lvEsc(fd)}</label>`).join('')}
            </div>
            <button type="button" onclick="_addLvOvPoleFeeder()" class="px-2.5 py-1 rounded-lg bg-[#164397] text-white font-bold cursor-pointer">+ Áp dụng</button>
          </div>
          <div id="lvOvPfList" class="flex flex-wrap gap-1.5"></div>
        </div>
      </details>

      <details class="rounded-xl border border-slate-200 bg-slate-50 p-2.5" ${(ov.root_pole || hasMultiHubWarn) ? 'open' : ''}>
        <summary class="font-bold text-slate-700 cursor-pointer select-none">3. Đổi cột đặt Trạm Biến Áp (chỉ dùng nếu đặt nhầm cột) ▾</summary>
        <div class="mt-2">
          <select id="lvOvRootPole" class="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 bg-white">${rootOpts}</select>
        </div>
      </details>

      ${infoNotes.length ? `<details class="text-[11px] text-slate-600 px-1"><summary class="cursor-pointer select-none">ℹ️ Ghi chú kỹ thuật (${infoNotes.length}) ▾</summary><ul class="mt-1 list-disc pl-4 space-y-0.5">${infoNotes.map(a => `<li><b>${_lvEsc(a.title)}:</b> ${_lvEsc(a.detail)}</li>`).join('')}</ul></details>` : ''}

      <input id="lvOvNote" type="text" value="${_lvEsc(ov._note || '')}" placeholder="Ghi chú ngắn (tuỳ chọn)..." class="w-full rounded-lg border border-slate-300 px-2.5 py-1.5">

      <div class="flex flex-wrap items-center justify-between gap-2 pt-2 border-t">
        <button type="button" onclick="resetLvTopologyOverride()" class="px-2.5 py-1.5 rounded-lg border border-rose-300 text-rose-700 hover:bg-rose-50 font-bold cursor-pointer">🗑️ Về gốc TTHT</button>
        <div class="flex items-center gap-1.5 flex-wrap">
          ${realWarns.length ? `<button type="button" onclick="saveLvTopologyOverride(true)" class="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-bold cursor-pointer">✅ Đúng rồi (ẩn cảnh báo)</button>` : ''}
          <button type="button" onclick="saveLvTopologyOverride(false)" class="px-4 py-1.5 rounded-lg bg-[#164397] hover:bg-[#103274] text-white font-bold cursor-pointer">💾 Lưu &amp; Tính lại</button>
        </div>
      </div>
    </div>`;
  document.body.appendChild(modal);
  _renderLvOvChips();
};

window.saveLvTopologyOverride = async function (confirmAsIs = false) {
  const d = lvTabState.data;
  if (!d) return;
  const maDiemDo = d.station?.ma_diem_do || d.ma_diem_do || '';
  if (!maDiemDo) return alert('❌ Không xác định được mã trạm.');
  const ovState = window._lvOvState || {};
  let rootPole = (document.getElementById('lvOvRootPole')?.value || '').trim();
  const poleFeeders = confirmAsIs ? {} : { ...(ovState.poleFeeders || {}) };
  const connectEdges = confirmAsIs ? [] : (ovState.connectEdges || []);
  let note = (document.getElementById('lvOvNote')?.value || '').trim();
  if (confirmAsIs) {
    rootPole = rootPole || ovState.autoHub || ((d.poles_detail || [])[0]?.so_cot || '');
    note = note || 'Kỹ sư xác nhận sơ đồ hiện tại đúng thực tế';
  }
  const res = await fetch('/api/capacity/lv-topology-override', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ma_diem_do: maDiemDo, root_pole: rootPole, pole_feeders: poleFeeders, connect_edges: connectEdges, note }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    return alert('❌ ' + (err.detail || 'Lỗi lưu đính chính Topo'));
  }
  document.getElementById('lvTopoOverrideModal')?.remove();
  await runLvTabAnalysis();
};

window.resetLvTopologyOverride = async function () {
  const d = lvTabState.data;
  if (!d) return;
  const maDiemDo = d.station?.ma_diem_do || d.ma_diem_do || '';
  if (!maDiemDo) return;
  const res = await fetch(`/api/capacity/lv-topology-override/${encodeURIComponent(maDiemDo)}`, { method: 'DELETE' });
  if (!res.ok) return alert('❌ Lỗi xóa đính chính');
  document.getElementById('lvTopoOverrideModal')?.remove();
  await runLvTabAnalysis();
};
