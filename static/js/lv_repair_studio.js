/**
 * 0.4kV Visual Repair Studio v4.9 (Chặng 2)
 * Triage Queue + Dual-View Split-Pane (Map 60% <-> SLD 40%) + Auto-Spiderfy (<2m)
 * + 16px Span Hitboxes + 60fps Rubber-Band Telemetry + Context Inspector
 * + Trạm Nguồn A | Trạm Nhận B Switcher + Draft Undo/LocalStorage + JSON/QLVH Export
 */

const LV_STUDIO_STORAGE_KEY = 'lv_repair_draft_v2';
const LV_STUDIO_WIRE_OPTS = [
  'ABC95_95', 'ABC95_70', 'ABC95_50', 'ABC120', 'ABC95', 'ABC70', 'ABC50',
  'AV-120', 'AV-95', 'AV-70', 'AV-50', 'CV-95', 'CV-70', 'AUTO',
];

const lvStudioState = {
  open: false,
  activeTarget: 'A', // 'A' | 'B'
  stationCodeA: '',
  stationCodeB: '',
  pendingBindRow: null, // For stations missing ma_diem_do / 0 poles
  stations: {}, // code -> { baseVersion, serverOv, serverSpans, draftOv, draftSpans, stack, preview, loading }
  queue: {
    loaded: false,
    loading: false,
    filter: 'all',
    search: '',
    counts: {},
    items: [],
  },
  cursorMode: 'inspect', // 'inspect' | 'chain' | 'open_switch' | 'drag_gps' | 'add_pole'
  chainPoles: [],
  dragSource: null, // { kind: 'pole'|'tba', so_cot, origLat, origLon }
  selectedDiagId: null,
  selectedItem: null, // { kind: 'pole'|'span'|'tba'|'obs', ... }
  rightTab: 'issues', // 'issues' | 'sld' | 'unmatched' | 'obs' | 'transfer'
  moreMenuOpen: false,
  layers: {
    obsVdrop: false, // false = chỉ hiện điểm đo xa lệch >= 2.5%; true = hiện cả điểm khớp xanh
    neighborGhost: true,
    nameCollision: false,
    dimBackground: false,
    labels: true,
    satellite: false,
  },
  scope: 'single_tree', // 'single_tree' | 'with_transfer'
  map: null,
  mapStationRendered: '',
  tileLayer: null,
  layerGroups: {},
  _zoomHandler: null,
  _mouseMoveRaf: 0,
  _lastMouseLatLng: null,
  lastCommitResult: null,
  tthtSubstations: null,
  showRevisions: false,
  revisions: [],
};

function _rsEsc(v) {
  return String(v ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function _rsIsGuest() {
  return typeof _adminReadonlyState !== 'undefined' && _adminReadonlyState.readonly_public && !_adminReadonlyState.unlocked;
}

function _rsClone(obj) {
  return JSON.parse(JSON.stringify(obj ?? {}));
}

function _rsEmptyOv(ver = 0) {
  return {
    schema_version: 2,
    version: ver || 0,
    base_ttht_hash: '',
    root_pole: '',
    tba_coords: null,
    phase_mode_override: 'auto',
    feeder_wire_overrides: {},
    pole_feeders: {},
    added_poles: [],
    deleted_poles: [],
    merged_poles: {},
    pole_coords: {},
    connect_edges: [],
    remove_edges: [],
    open_switches: [],
    customer_pole_map: {},
    dismissed_anomalies: [],
    dismissed_diagnostics: [],
  };
}

function _rsNormalizePair(u, v) {
  const a = String(u || '').trim().toUpperCase();
  const b = String(v || '').trim().toUpperCase();
  if (!a || !b || a === b) return null;
  return a <= b ? [a, b] : [b, a];
}

function _rsPairEq(p1, p2) {
  const k1 = _rsNormalizePair(p1?.[0], p1?.[1]);
  const k2 = _rsNormalizePair(p2?.[0], p2?.[1]);
  return Boolean(k1 && k2 && k1[0] === k2[0] && k1[1] === k2[1]);
}

function _rsDistM(lat1, lon1, lat2, lon2) {
  const toRad = Math.PI / 180;
  const dLat = (lat2 - lat1) * 111320;
  const dLon = (lon2 - lon1) * 111320 * Math.cos(((lat1 + lat2) / 2) * toRad);
  return Math.hypot(dLat, dLon);
}

function _rsBearingDeg(lat1, lon1, lat2, lon2) {
  const y = (lon2 - lon1) * Math.cos(((lat1 + lat2) / 2) * Math.PI / 180);
  const x = lat2 - lat1;
  const deg = (Math.atan2(y, x) * 180) / Math.PI;
  return ((Math.round(deg) % 360) + 360) % 360;
}

function _rsActiveCode() {
  return lvStudioState.activeTarget === 'B' ? lvStudioState.stationCodeB : lvStudioState.stationCodeA;
}

function _rsGetBucket(code) {
  if (!code) return null;
  if (!lvStudioState.stations[code]) {
    lvStudioState.stations[code] = {
      baseVersion: 0,
      serverOv: _rsEmptyOv(0),
      serverSpans: [],
      draftOv: _rsEmptyOv(0),
      draftSpans: [],
      stack: [],
      preview: null,
      loading: false,
      note: '',
    };
  }
  return lvStudioState.stations[code];
}

function _rsBuildExtraOverridesPayload() {
  const out = {};
  Object.entries(lvStudioState.stations).forEach(([code, b]) => {
    if (b && b.draftOv && b.stack && b.stack.length > 0) {
      out[code] = _rsClone(b.draftOv);
    } else if (lvStudioState.open && b && b.draftOv) {
      out[code] = _rsClone(b.draftOv);
    }
  });
  return out;
}

function _rsBuildExtraSpansList(code) {
  const b = lvStudioState.stations[code];
  if (b && b.draftSpans && b.draftSpans.length) return b.draftSpans;
  return null;
}

window._lvGetStudioOverridesForTransfer = function () {
  return _rsBuildExtraOverridesPayload();
};

/* ---------------- LOCALSTORAGE AUTO-RECOVERY ---------------- */

function _rsSaveLocalDraft(code) {
  const b = lvStudioState.stations[code];
  if (!code || !b) return;
  try {
    const store = JSON.parse(localStorage.getItem(LV_STUDIO_STORAGE_KEY) || '{}');
    if (b.stack.length > 0) {
      store[code] = {
        ts: Date.now(),
        baseVersion: b.baseVersion,
        draftOv: b.draftOv,
        draftSpans: b.draftSpans,
        note: b.note || '',
      };
    } else {
      delete store[code];
    }
    localStorage.setItem(LV_STUDIO_STORAGE_KEY, JSON.stringify(store));
  } catch (_) {}
}

function _rsReadLocalDraft(code) {
  try {
    const store = JSON.parse(localStorage.getItem(LV_STUDIO_STORAGE_KEY) || '{}');
    return store[code] || null;
  } catch (_) {
    return null;
  }
}

function _rsClearLocalDraft(code) {
  try {
    const store = JSON.parse(localStorage.getItem(LV_STUDIO_STORAGE_KEY) || '{}');
    delete store[code];
    localStorage.setItem(LV_STUDIO_STORAGE_KEY, JSON.stringify(store));
  } catch (_) {}
}

/* ---------------- TRIAGE QUEUE BAR (TAB 9 TOP + STUDIO) ---------------- */

async function loadLvRepairQueue(filterKey = null, force = false) {
  const fk = filterKey || lvStudioState.queue.filter || 'all';
  lvStudioState.queue.filter = fk;
  if (lvStudioState.queue.loading && !force) return;
  lvStudioState.queue.loading = true;
  try {
    const res = await fetch(`/api/capacity/lv-repair-queue?filter=${encodeURIComponent(fk)}`);
    if (res.ok) {
      const data = await res.json();
      lvStudioState.queue.counts = data.counts || {};
      lvStudioState.queue.items = data.items || [];
      lvStudioState.queue.loaded = true;
    }
  } catch (_) {
  } finally {
    lvStudioState.queue.loading = false;
  }
  renderLvTriageQueueBar();
  if (lvStudioState.open) _rsRenderHeaderAndQueue();
}

function renderLvTriageQueueBar() {
  const host = document.getElementById('lvTriageQueueMount');
  if (!host) return;
  const q = lvStudioState.queue;
  const c = q.counts || {};
  const chips = [
    { key: 'all', lbl: `Tất cả (${c.total ?? '…'})` },
    { key: 'warn_topo', lbl: `⚠️ Lỗi Sơ đồ (${c.warn_topo ?? '…'})` },
    { key: 'vdrop_mismatch', lbl: `📉 Lệch ΔU (${c.vdrop_mismatch ?? '…'})` },
    { key: 'vdrop_green_trap', lbl: `🎭 Xanh giả (${c.vdrop_green_trap ?? '…'})` },
    { key: 'orphan_cust', lbl: `👥 KH lệch cột (${c.orphan_cust ?? '…'})` },
    { key: 'gps_outlier', lbl: `📍 Lệch GPS (${c.gps_outlier ?? '…'})` },
    { key: 'overlap', lbl: `🪆 Chồng cột (${c.overlap ?? '…'})` },
    { key: 'no_poles', lbl: `❓ Thiếu cột/Mã (${c.no_poles ?? '…'})` },
    { key: 'verified_clean', lbl: `🟢 Chuẩn Xanh (${c.verified_clean ?? '…'})` },
  ];
  const curCode = lvTabState?.code || '';
  const items = q.items || [];
  const optsHtml = items.slice(0, 450).map(it => {
    const isMiss = !it.ma_diem_do;
    const badge = isMiss ? '🔗 Chưa mã ĐĐ' : (it.is_verified_clean ? '🟢' : (it.warn_topo_cnt > 0 ? `⚠️${it.warn_topo_cnt}` : (it.vdrop_mismatch_cnt > 0 ? `📉${it.max_obs_err_pct}%` : '🟡')));
    const val = isMiss ? `__MISSING__:${it.id}` : it.ma_diem_do;
    return `<option value="${_rsEsc(val)}" ${it.ma_diem_do === curCode ? 'selected' : ''}>${badge} | ${_rsEsc(it.ten_tba)} (${_rsEsc(it.xt || it.ma_diem_do || 'Chưa ĐĐ')})</option>`;
  }).join('');

  host.innerHTML = `
    <div class="bg-white rounded-xl border border-slate-200 px-3 py-2.5 shadow-sm space-y-2">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-1.5 flex-wrap">
          <span class="text-[11px] font-extrabold text-[#164397] mr-1">🧰 Rà soát chuẩn hóa 0.4kV:</span>
          ${chips.map(ch => {
            const act = q.filter === ch.key;
            return `<button type="button" onclick="loadLvRepairQueue('${ch.key}', true)" class="px-2 py-0.5 rounded-full text-[11px] font-bold cursor-pointer border transition ${act ? 'bg-[#164397] text-white border-[#164397]' : 'bg-slate-50 text-slate-700 border-slate-200 hover:bg-slate-100'}">${_rsEsc(ch.lbl)}</button>`;
          }).join('')}
        </div>
        <div class="flex items-center gap-1.5 flex-wrap">
          <select id="lvQueueStationSel" onchange="onSelectLvQueueStation(this.value)" class="max-w-[320px] px-2 py-1 rounded-lg border border-slate-300 bg-white text-[11px] font-semibold">
            <option value="">-- Chọn từ Hàng đợi (${items.length}) --</option>
            ${optsHtml}
          </select>
          <button type="button" onclick="openNextErrorStationInStudio()" class="px-2.5 py-1 rounded-lg bg-amber-600 hover:bg-amber-700 text-white text-[11px] font-bold cursor-pointer">Trạm lỗi tiếp theo →</button>
          <button type="button" onclick="openLvRepairStudio()" class="px-3 py-1 rounded-lg bg-[#164397] hover:bg-[#103274] text-white text-[11px] font-extrabold cursor-pointer shadow-sm">🎯 Mở Repair Studio</button>
        </div>
      </div>
    </div>`;
}

function onSelectLvQueueStation(val) {
  if (!val) return;
  if (val.startsWith('__MISSING__:')) {
    const idNum = Number(val.split(':')[1] || 0);
    const row = (lvStudioState.queue.items || []).find(x => !x.ma_diem_do && x.id === idNum);
    if (row) {
      lvStudioState.pendingBindRow = row;
      openLvRepairStudio('');
    }
    return;
  }
  lvStudioState.pendingBindRow = null;
  if (lvTabState) {
    lvTabState.code = val;
    const sel = document.getElementById('lvTabStationSelect');
    if (sel) sel.value = val;
  }
  if (lvStudioState.open) {
    openLvRepairStudio(val);
  } else {
    runLvTabAnalysis();
  }
}

function openNextErrorStationInStudio() {
  const items = (lvStudioState.queue.items || []).filter(x => !x.is_verified_clean);
  if (!items.length) {
    return alert('🎉 Nhóm đang lọc không còn trạm cần sửa!');
  }
  const cur = _rsActiveCode() || lvTabState?.code || '';
  const idx = items.findIndex(x => x.ma_diem_do === cur);
  const nxt = items[(idx + 1) % items.length];
  if (!nxt.ma_diem_do) {
    lvStudioState.pendingBindRow = nxt;
    openLvRepairStudio('');
  } else {
    lvStudioState.pendingBindRow = null;
    openLvRepairStudio(nxt.ma_diem_do);
  }
}

/* ---------------- STUDIO OPEN / CLOSE / PREVIEW FETCH ---------------- */

async function openLvRepairStudio(codeOverride = null) {
  if (!lvStudioState.queue.loaded) loadLvRepairQueue(lvStudioState.queue.filter, false);
  const code = codeOverride !== null ? codeOverride : (lvTabState?.code || '');
  lvStudioState.open = true;
  lvStudioState.activeTarget = 'A';
  lvStudioState.cursorMode = 'inspect';
  lvStudioState.chainPoles = [];
  lvStudioState.dragSource = null;
  lvStudioState.selectedDiagId = null;
  lvStudioState.selectedItem = null;
  lvStudioState.lastCommitResult = null;
  lvStudioState.showRevisions = false;

  if (code) {
    lvStudioState.pendingBindRow = null;
    lvStudioState.stationCodeA = code;
    if (lvTabState && lvTabState.code !== code) {
      lvTabState.code = code;
      runLvTabAnalysis();
    }
  } else if (!lvStudioState.pendingBindRow && lvStudioState.stationCodeA) {
    // Keep existing A
  }

  _rsEnsureModalShell();
  document.getElementById('lvRepairStudioModal')?.classList.remove('hidden');

  if (lvStudioState.pendingBindRow) {
    await _rsLoadTthtSubstations();
    _rsRenderAll();
    return;
  }

  if (lvStudioState.stationCodeA) {
    await _rsFetchPreview(lvStudioState.stationCodeA, true);
  } else {
    _rsRenderAll();
  }
}

function closeLvRepairStudio() {
  lvStudioState.open = false;
  lvStudioState.cursorMode = 'inspect';
  lvStudioState.chainPoles = [];
  lvStudioState.dragSource = null;
  if (lvStudioState.map && lvStudioState._zoomHandler) {
    try { lvStudioState.map.off('zoomend', lvStudioState._zoomHandler); } catch (_) {}
    lvStudioState._zoomHandler = null;
  }
  if (lvStudioState.map) {
    try { lvStudioState.map.remove(); } catch (_) {}
    lvStudioState.map = null;
    lvStudioState.layerGroups = {};
    lvStudioState.mapStationRendered = '';
  }
  document.getElementById('lvRepairStudioModal')?.classList.add('hidden');
  if (typeof runLvTabAnalysis === 'function' && lvTabState?.code) {
    runLvTabAnalysis();
  }
}

async function _rsFetchPreview(code, initialLoad = false) {
  if (!code) return;
  const b = _rsGetBucket(code);
  b.loading = true;
  if (initialLoad && !b.preview) _rsRenderAll();

  const body = {
    ma_diem_do: code,
    scope: lvStudioState.scope,
    topo_override: (initialLoad && b.stack.length === 0) ? null : b.draftOv,
    span_wire_overrides: (initialLoad && b.stack.length === 0) ? null : b.draftSpans,
  };
  if (lvStudioState.scope === 'with_transfer' && lvStudioState.stationCodeB && lvStudioState.stationCodeB !== code) {
    const bB = _rsGetBucket(lvStudioState.stationCodeB);
    body.neighbor_code = lvStudioState.stationCodeB;
    body.neighbor_topo_override = bB.draftOv;
  }
  try {
    const res = await fetch('/api/capacity/lv-topology-preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const raw = await res.text();
    let data = null;
    try { data = JSON.parse(raw); } catch (_) { throw new Error(raw || 'Lỗi Preview'); }
    if (!res.ok) throw new Error(data.detail || 'Lỗi Preview');
    b.preview = data;
    if (initialLoad && b.stack.length === 0) {
      b.baseVersion = Number(data.version || 0);
      b.serverOv = _rsClone(data.topo_override || _rsEmptyOv(b.baseVersion));
      b.serverSpans = _rsClone(data.span_wire_overrides || []);
      b.draftOv = _rsClone(b.serverOv);
      b.draftSpans = _rsClone(b.serverSpans);
    }
    if (code === lvStudioState.stationCodeA && data.station && (!data.tree?.pole_map || Object.keys(data.tree.pole_map).length === 0)) {
      _rsLoadTthtSubstations();
    }
  } catch (err) {
    if (!b.preview) b.preview = { ok: false, guards: { ok: false, errors: [err.message || String(err)] } };
    else alert('❌ ' + (err.message || String(err)));
  } finally {
    b.loading = false;
  }
  _rsRenderAll();
}

async function _rsLoadTthtSubstations() {
  if (lvStudioState.tthtSubstations) return lvStudioState.tthtSubstations;
  try {
    const res = await fetch('/api/capacity/ttht-substations');
    if (res.ok) {
      const j = await res.json();
      lvStudioState.tthtSubstations = j.items || [];
    }
  } catch (_) {}
  return lvStudioState.tthtSubstations || [];
}

/* ---------------- DRAFT MUTATIONS & UNDO STACK ---------------- */

function _rsMutateDraft(label, mutatorFn, targetCode = null) {
  const code = targetCode || _rsActiveCode();
  const b = _rsGetBucket(code);
  if (!b) return;
  b.stack.push({
    label,
    draftOv: _rsClone(b.draftOv),
    draftSpans: _rsClone(b.draftSpans),
  });
  if (b.stack.length > 40) b.stack.shift();
  mutatorFn(b.draftOv, b.draftSpans, b);
  _rsSaveLocalDraft(code);
  _rsFetchPreview(code, false);
}

function undoLvStudioDraft() {
  const code = _rsActiveCode();
  const b = _rsGetBucket(code);
  if (!b || !b.stack.length) return;
  const prev = b.stack.pop();
  b.draftOv = prev.draftOv;
  b.draftSpans = prev.draftSpans;
  _rsSaveLocalDraft(code);
  _rsFetchPreview(code, false);
}

function discardLvStudioDraft() {
  const code = _rsActiveCode();
  const b = _rsGetBucket(code);
  if (!b) return;
  if (b.stack.length && !confirm('Hủy toàn bộ thay đổi nháp chưa lưu cho trạm này?')) return;
  b.draftOv = _rsClone(b.serverOv);
  b.draftSpans = _rsClone(b.serverSpans);
  b.stack = [];
  _rsClearLocalDraft(code);
  _rsFetchPreview(code, false);
}

function restoreLvStudioLocalDraft(code) {
  const saved = _rsReadLocalDraft(code);
  if (!saved) return;
  const b = _rsGetBucket(code);
  b.draftOv = _rsClone(saved.draftOv || _rsEmptyOv(b.baseVersion));
  b.draftSpans = _rsClone(saved.draftSpans || []);
  b.note = saved.note || '';
  b.stack = [{ label: 'Trước khôi phục', draftOv: _rsClone(b.serverOv), draftSpans: _rsClone(b.serverSpans) }];
  _rsFetchPreview(code, false);
}

function dismissLvStudioLocalDraft(code) {
  _rsClearLocalDraft(code);
  _rsRenderRightPane();
}

function _rsUpsertSpanInDraft(spans, poleFrom, poleTo, wireType) {
  const u = String(poleFrom || '').trim().toUpperCase();
  const v = String(poleTo || '').trim().toUpperCase();
  const w = String(wireType || '').trim().toUpperCase();
  const idx = spans.findIndex(sp => _rsPairEq([sp.pole_from, sp.pole_to], [u, v]));
  if (w === 'AUTO' || !w) {
    if (idx >= 0) spans.splice(idx, 1);
    return;
  }
  const obj = { pole_from: u, pole_to: v, wire_type: w };
  if (idx >= 0) spans[idx] = obj;
  else spans.push(obj);
}

/* ---------------- SPECIFIC REPAIR ACTIONS ---------------- */

function rsToggleMoreMenu(force = null) {
  lvStudioState.moreMenuOpen = force === null ? !lvStudioState.moreMenuOpen : Boolean(force);
  _rsRenderHeaderAndQueue();
}

function rsSetCursorMode(mode) {
  lvStudioState.cursorMode = lvStudioState.cursorMode === mode ? 'inspect' : mode;
  lvStudioState.chainPoles = [];
  lvStudioState.moreMenuOpen = false;
  if (lvStudioState.cursorMode !== 'drag_gps') lvStudioState.dragSource = null;
  _rsRenderHeaderAndQueue();
  _rsSyncMapCursor();
}

function rsToggleLayer(key) {
  lvStudioState.layers[key] = !lvStudioState.layers[key];
  _rsRenderHeaderAndQueue();
  _rsRenderStudioMap();
}

function rsSetRightTab(tab) {
  lvStudioState.rightTab = tab;
  if (tab === 'transfer' && lvStudioState.scope !== 'with_transfer') {
    lvStudioState.scope = 'with_transfer';
    _rsFetchPreview(_rsActiveCode(), false);
    return;
  }
  _rsRenderRightPane();
}

async function rsSwitchTargetStation(target, newCode = null) {
  if (target === 'B' && newCode) lvStudioState.stationCodeB = newCode;
  if (target === 'A' && newCode) lvStudioState.stationCodeA = newCode;
  lvStudioState.activeTarget = target;
  lvStudioState.selectedDiagId = null;
  lvStudioState.selectedItem = null;
  lvStudioState.cursorMode = 'inspect';
  lvStudioState.chainPoles = [];
  lvStudioState.moreMenuOpen = false;
  const code = _rsActiveCode();
  if (!code) {
    _rsRenderAll();
    return;
  }
  const b = _rsGetBucket(code);
  if (!b.preview) await _rsFetchPreview(code, true);
  else _rsRenderAll();
}

function rsFocusDiagnostic(diagId, keepActive = false) {
  const code = _rsActiveCode();
  const pv = _rsGetBucket(code)?.preview;
  if (!pv) return;
  if (!keepActive && lvStudioState.selectedDiagId === diagId) {
    lvStudioState.selectedDiagId = null;
    _rsRenderRightPane();
    _rsRenderStudioMap();
    return;
  }
  lvStudioState.selectedDiagId = diagId;
  const item = (pv.diagnostic_items || []).find(it => it.id === diagId);
  if (item && Array.isArray(item.bbox) && item.bbox.length === 2 && lvStudioState.map) {
    try {
      lvStudioState.map.flyToBounds(item.bbox, { padding: [70, 70], maxZoom: 19, duration: 0.4 });
    } catch (_) {}
  } else if (item && item.focus_nodes?.length && lvStudioState.map) {
    const pm = pv.tree?.pole_map || {};
    const pts = item.focus_nodes.map(n => pm[n]).filter(p => p?.lat && p?.lon).map(p => [Number(p.lat), Number(p.lon)]);
    if (pts.length) {
      try { lvStudioState.map.flyToBounds(pts, { padding: [70, 70], maxZoom: 19, duration: 0.4 }); } catch (_) {}
    }
  }
  if (item && item.focus_nodes && item.focus_nodes.length === 1) {
    lvStudioState.selectedItem = { kind: 'pole', so_cot: item.focus_nodes[0] };
    _rsRenderInspector();
  }
  _rsRenderRightPane();
  _rsRenderStudioMap();
}

function rsRunDiagnosticAction(diagId, actIdx) {
  const code = _rsActiveCode();
  const pv = _rsGetBucket(code)?.preview;
  if (!pv) return;
  const item = (pv.diagnostic_items || []).find(it => it.id === diagId);
  if (actIdx === -1 && item?.id) {
    _rsMutateDraft(`Ẩn cảnh báo ${item.code}`, ov => {
      if (!ov.dismissed_diagnostics.includes(item.id)) ov.dismissed_diagnostics.push(item.id);
    });
    return;
  }
  const act = item?.actions?.[actIdx];
  if (!act) return;

  if (act.type === 'connect_edge' && act.from && act.to) {
    _rsMutateDraft(`Nối ${act.from}↔${act.to}`, ov => {
      if (!ov.connect_edges.some(p => _rsPairEq(p, [act.from, act.to]))) ov.connect_edges.push([act.from, act.to]);
    });
  } else if (act.type === 'connect_bridge' && Array.isArray(act.pairs)) {
    _rsMutateDraft(`Nối đoạn đứt (${act.pairs.length})`, ov => {
      act.pairs.forEach(([u, v]) => {
        if (u && v && !ov.connect_edges.some(p => _rsPairEq(p, [u, v]))) ov.connect_edges.push([u, v]);
      });
    });
  } else if (act.type === 'mark_open_switch' && act.from && act.to) {
    _rsMutateDraft(`Đặt Điểm mở NO ${act.from}↔${act.to}`, ov => {
      if (!ov.open_switches.some(p => _rsPairEq(p, [act.from, act.to]))) ov.open_switches.push([act.from, act.to]);
    });
  } else if (act.type === 'remove_edge' && act.from && act.to) {
    _rsMutateDraft(`Xóa cạnh ${act.from}↔${act.to}`, ov => {
      if (!ov.remove_edges.some(p => _rsPairEq(p, [act.from, act.to]))) ov.remove_edges.push([act.from, act.to]);
    });
  } else if ((act.type === 'uncross_rewire' || act.type === 'uncross_swap_edges') && Array.isArray(act.remove) && Array.isArray(act.connect)) {
    _rsMutateDraft('1-Click Uncross cạnh chéo', ov => {
      act.remove.forEach(p => {
        if (!ov.remove_edges.some(x => _rsPairEq(x, p))) ov.remove_edges.push([p[0], p[1]]);
      });
      act.connect.forEach(p => {
        if (!ov.connect_edges.some(x => _rsPairEq(x, p))) ov.connect_edges.push([p[0], p[1]]);
      });
    });
  } else if (act.type === 'swap_gps' || act.type === 'swap_pole_coords') {
    const uA = act.pole_a || act.poles?.[0];
    const uB = act.pole_b || act.poles?.[1];
    const pm = pv.tree?.pole_map || {};
    const p1 = pm[uA], p2 = pm[uB];
    if (uA && uB && p1?.lat && p1?.lon && p2?.lat && p2?.lon) {
      _rsMutateDraft(`Hoán đổi GPS ${uA}↔${uB}`, ov => {
        ov.pole_coords[uA] = { lat: Number(p2.lat), lon: Number(p2.lon) };
        ov.pole_coords[uB] = { lat: Number(p1.lat), lon: Number(p1.lon) };
      });
    }
  } else if (act.type === 'merge_poles' && act.src && act.dst) {
    _rsMutateDraft(`Gộp ${act.src} → ${act.dst}`, ov => {
      ov.merged_poles[act.src] = act.dst;
    });
  } else if (act.type === 'snap_tba_to_cluster' || act.type === 'move_tba_to_cluster_root' || act.type === 'move_tba_coords') {
    const pm = pv.tree?.pole_map || {};
    const hub = (pv.tree?.feeders || []).map(f => f.root_pole).find(r => pm[r]?.lat && pm[r]?.lon) || Object.keys(pm).find(k => pm[k]?.lat && pm[k]?.lon);
    if (hub && pm[hub]) {
      _rsMutateDraft(`Dịch ghim TBA về cột ${hub}`, ov => {
        ov.tba_coords = { lat: Number(pm[hub].lat), lon: Number(pm[hub].lon) };
        ov.root_pole = hub;
      });
    }
  } else if (act.type === 'drag_pole_gps' && act.so_cot) {
    const p = pv.tree?.pole_map?.[act.so_cot];
    if (p?.lat && p?.lon) {
      lvStudioState.cursorMode = 'drag_gps';
      lvStudioState.dragSource = { kind: 'pole', so_cot: act.so_cot, label: `Cột ${act.so_cot}`, origLat: Number(p.lat), origLon: Number(p.lon) };
      lvStudioState.selectedItem = { kind: 'pole', so_cot: act.so_cot };
      if (lvStudioState.map) {
        try { lvStudioState.map.panTo([Number(p.lat), Number(p.lon)], { animate: true }); } catch (_) {}
      }
      _rsRenderHeaderAndQueue();
      _rsSyncMapCursor();
      _rsRenderInspector();
    }
  } else if (act.type === 'remap_cust_to_root' && Array.isArray(act.ma_ddos)) {
    const pm = pv.tree?.pole_map || {};
    const ovCur = _rsGetBucket(code).draftOv;
    const hub = ovCur.root_pole
      || Object.keys(pm).find(k => (pm[k].feeder || '').toUpperCase() === 'TBA_TU')
      || (pv.tree?.feeders || []).find(f => f.feeder !== 'TBA_TU' && f.root_pole)?.root_pole
      || Object.keys(pm)[0];
    if (!hub) return alert('Chưa có cột nào trên lưới để gắn KH.');
    _rsMutateDraft(`Gắn ${act.ma_ddos.length} KH Txxx -> ${hub}`, ov => {
      act.ma_ddos.forEach(ddo => { ov.customer_pole_map[ddo] = hub; });
    });
  } else if (act.type === 'set_open_mode' || act.type === 'inspect_feeder_wires') {
    if (act.feeder) {
      lvStudioState.selectedItem = { kind: 'tba', focusFeeder: act.feeder };
      _rsRenderInspector();
    }
  } else if (act.type === 'dismiss_anomaly' && item?.id) {
    _rsMutateDraft(`Ẩn cảnh báo ${item.code}`, ov => {
      if (!ov.dismissed_diagnostics.includes(item.id)) ov.dismissed_diagnostics.push(item.id);
    });
  }
}

function rsRunSafeAutoFixPreview() {
  const code = _rsActiveCode();
  const pv = _rsGetBucket(code)?.preview;
  if (!pv) return;
  const diags = pv.diagnostic_items || [];
  let changes = 0;
  const pm = pv.tree?.pole_map || {};
  const b = _rsGetBucket(code);
  const hub = b.draftOv.root_pole
    || Object.keys(pm).find(k => (pm[k].feeder || '').toUpperCase() === 'TBA_TU')
    || (pv.tree?.feeders || []).find(f => f.feeder !== 'TBA_TU' && f.root_pole)?.root_pole
    || '';

  _rsMutateDraft('Safe Auto-Fix Preview', ov => {
    diags.forEach(it => {
      if (it.code === 'DISCONNECTED_POLES' && Array.isArray(it.actions)) {
        it.actions.forEach(a => {
          if (a.type === 'connect_bridge' && Array.isArray(a.pairs) && (a.distance_m == null || Number(a.distance_m) <= 45)) {
            a.pairs.forEach(([u, v]) => {
              if (u && v && !ov.connect_edges.some(p => _rsPairEq(p, [u, v]))) {
                ov.connect_edges.push([u, v]);
                changes++;
              }
            });
          }
        });
      }
      if (it.id === 'UNMATCHED_CUST:T_HUB' && hub && Array.isArray(it.actions)) {
        it.actions.forEach(a => {
          if (a.type === 'remap_cust_to_root' && Array.isArray(a.ma_ddos)) {
            a.ma_ddos.forEach(ddo => { ov.customer_pole_map[ddo] = hub; changes++; });
          }
        });
      }
      if (it.code === 'GPS_CLUSTER_OFFSET' && hub && pm[hub]?.lat && pm[hub]?.lon && !ov.tba_coords) {
        ov.tba_coords = { lat: Number(pm[hub].lat), lon: Number(pm[hub].lon) };
        changes++;
      }
    });
  });
  if (!changes) {
    undoLvStudioDraft();
    alert('ℹ️ Không có lỗi an toàn nào có thể tự vá nhanh ở trạm này (các lỗi phức tạp cần kỹ sư chọn trực tiếp).');
  }
}

/* ---------------- COMMIT / ROLLBACK / RESYNC FIREBASE / JSON / DOCX ---------------- */

async function commitLvStudioRepair() {
  if (_rsIsGuest()) {
    if (typeof openAdminPinModal === 'function') {
      openAdminPinModal('Cần nhập PIN Quản trị (811912) để ghi vĩnh viễn vào CSDL & Firebase. Khách có thể Xuất Đề Xuất .json!');
    }
    return;
  }
  const code = _rsActiveCode();
  const b = _rsGetBucket(code);
  if (!code || !b?.preview) return;
  if (!b.preview.guards?.ok) {
    return alert('❌ Chưa đạt Hard Guards: ' + (b.preview.guards?.errors || []).join('; '));
  }
  const noteEl = document.getElementById('lvStudioCommitNote');
  const note = (noteEl ? noteEl.value : b.note || '').trim();
  const btn = document.getElementById('lvStudioCommitBtn');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Đang lưu...'; }
  try {
    const res = await fetch('/api/capacity/lv-repair-commit', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ma_diem_do: code,
        expected_version: b.baseVersion,
        topo_override: b.draftOv,
        span_wire_overrides: b.draftSpans,
        note,
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (res.status === 409) {
      if (confirm(`⚠️ XUNG ĐỘT PHIÊN BẢN (409): ${data.detail}\nBấm OK để tải lại bản mới nhất từ server.`)) {
        b.stack = [];
        await _rsFetchPreview(code, true);
      }
      return;
    }
    if (!res.ok) throw new Error(data.detail || `Lỗi lưu (${res.status})`);
    lvStudioState.lastCommitResult = data;
    b.baseVersion = Number(data.version || (b.baseVersion + 1));
    b.serverOv = _rsClone(b.draftOv);
    b.serverSpans = _rsClone(b.draftSpans);
    b.stack = [];
    _rsClearLocalDraft(code);
    await _rsFetchPreview(code, true);
    loadLvRepairQueue(lvStudioState.queue.filter, true);
    if (data.synced_firebase === false) {
      alert('⚠️ Đã lưu SQLite cục bộ thành công nhưng ĐẨY FIREBASE THẤT BẠI! Bấm nút "☁️ Đẩy lại Firebase" ngay trên thanh cảnh báo.');
    }
  } catch (err) {
    alert('❌ ' + (err.message || String(err)));
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '💾 Lưu Chính Thức'; }
  }
}

async function resyncLvStudioFirebase() {
  const code = _rsActiveCode();
  if (!code) return;
  try {
    const res = await fetch(`/api/capacity/lv-repair-resync-fb/${encodeURIComponent(code)}`, { method: 'POST' });
    const d = await res.json().catch(() => ({}));
    if (d.synced_firebase) {
      lvStudioState.lastCommitResult = { ...(lvStudioState.lastCommitResult || {}), synced_firebase: true };
      _rsRenderRightPane();
      alert('✅ Đã đồng bộ lại Firebase RTDB thành công!');
    } else {
      alert('❌ Vẫn chưa đẩy được lên Firebase RTDB — kiểm tra kết nối mạng.');
    }
  } catch (e) {
    alert('❌ Lỗi kết nối Firebase: ' + (e.message || e));
  }
}

async function toggleLvStudioRevisions() {
  lvStudioState.showRevisions = !lvStudioState.showRevisions;
  if (lvStudioState.showRevisions && _rsActiveCode()) {
    try {
      const res = await fetch(`/api/capacity/lv-repair-revisions/${encodeURIComponent(_rsActiveCode())}`);
      if (res.ok) {
        const d = await res.json();
        lvStudioState.revisions = d.revisions || [];
      }
    } catch (_) {}
  }
  _rsRenderRightPane();
}

async function rollbackLvStudioRevision(revId) {
  if (_rsIsGuest()) {
    if (typeof openAdminPinModal === 'function') openAdminPinModal('Nhập PIN Quản trị để khôi phục Revision cũ.');
    return;
  }
  const code = _rsActiveCode();
  if (!code || !confirm(`Khôi phục sơ đồ trạm ${code} về trạng thái trước Revision #${revId}?`)) return;
  try {
    const res = await fetch('/api/capacity/lv-repair-rollback', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ma_diem_do: code, rev_id: Number(revId) }),
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(d.detail || 'Rollback thất bại');
    const b = _rsGetBucket(code);
    b.stack = [];
    _rsClearLocalDraft(code);
    lvStudioState.showRevisions = false;
    await _rsFetchPreview(code, true);
    loadLvRepairQueue(lvStudioState.queue.filter, true);
  } catch (err) {
    alert('❌ ' + (err.message || String(err)));
  }
}

function exportLvStudioProposalJson() {
  const code = _rsActiveCode();
  const b = _rsGetBucket(code);
  if (!code || !b) return;
  const pkg = {
    type: 'tuyan_lv_repair_proposal_v2',
    exported_at: new Date().toISOString(),
    ma_diem_do: code,
    ten_tba: b.preview?.station?.ten_tba || code,
    expected_version: b.baseVersion,
    topo_override: b.draftOv,
    span_wire_overrides: b.draftSpans,
    note: document.getElementById('lvStudioCommitNote')?.value || b.note || '',
  };
  const blob = new Blob([JSON.stringify(pkg, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `De_xuat_Sua_04kV_${code}.json`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

function importLvStudioProposalJson(inputEl) {
  const file = inputEl?.files?.[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = async () => {
    try {
      const pkg = JSON.parse(String(reader.result || '{}'));
      if (!pkg.ma_diem_do || !pkg.topo_override) throw new Error('File JSON không đúng chuẩn Đề xuất Repair Studio v2');
      lvStudioState.stationCodeA = pkg.ma_diem_do;
      lvStudioState.activeTarget = 'A';
      await _rsFetchPreview(pkg.ma_diem_do, true);
      const b = _rsGetBucket(pkg.ma_diem_do);
      b.stack.push({ label: 'Trước nhập JSON', draftOv: _rsClone(b.draftOv), draftSpans: _rsClone(b.draftSpans) });
      b.draftOv = { ..._rsEmptyOv(b.baseVersion), ...pkg.topo_override, version: b.baseVersion };
      b.draftSpans = Array.isArray(pkg.span_wire_overrides) ? pkg.span_wire_overrides : [];
      b.note = pkg.note || 'Nhập từ gói đề xuất JSON';
      _rsSaveLocalDraft(pkg.ma_diem_do);
      await _rsFetchPreview(pkg.ma_diem_do, false);
    } catch (e) {
      alert('❌ ' + (e.message || e));
    } finally {
      inputEl.value = '';
    }
  };
  reader.readAsText(file);
}

function copyLvStudioQlvhChecklist() {
  const code = _rsActiveCode();
  const pv = _rsGetBucket(code)?.preview;
  if (!pv) return;
  const st = pv.station || {};
  const list = pv.ttht_action_checklist || [];
  const txt = [
    `[PHIẾU ĐỀ NGHỊ CẬP NHẬT TTHT / CMIS — 0.4kV REPAIR STUDIO]`,
    `TBA: ${st.ten_tba || code} (${code} | TTHT: ${st.ttht_ma_tram || '—'} | XT: ${st.xt || '—'})`,
    `Chỉ số mô phỏng: ΔU max ${pv.metrics_before?.vdrop_max_pct}% → ${pv.metrics_after?.vdrop_max_pct}% | Tổn thất ${pv.metrics_before?.loss_kw} → ${pv.metrics_after?.loss_kw} kW`,
    `--------------------------------------------------`,
    list.length
      ? list.map((it, i) => `${i + 1}. [${it.system || 'TTHT'}] ${it.action}: ${it.detail}`).join('\n')
      : 'Không có sai lệch cần cập nhật thêm.',
  ].join('\n');
  navigator.clipboard.writeText(txt).then(() => alert('✅ Đã chép Phiếu Đề nghị QLVH TTHT/CMIS vào Clipboard!'));
}

async function rsBindMissingStation(tthtMaTram) {
  const row = lvStudioState.pendingBindRow;
  if (_rsIsGuest()) {
    if (typeof openAdminPinModal === 'function') openAdminPinModal('Nhập PIN Quản trị để ánh xạ mã TTHT.');
    return;
  }
  const code = row?.ma_diem_do || document.getElementById('rsBindMaDiemDoInp')?.value?.trim() || _rsActiveCode();
  if (!code) return alert('❌ Trạm này đang trống Mã điểm đo (ma_diem_do) trong master_tba — hãy nhập mã PC08EE... của điểm đo trước hoặc cập nhật Tab 8.');
  try {
    const res = await fetch('/api/capacity/ttht-bind-station', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ttht_ma_tram: tthtMaTram, ma_diem_do: code, note: row?.ten_tba || '' }),
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(d.detail || 'Ánh xạ thất bại');
    alert(`✅ Đã ánh xạ ${tthtMaTram} ↔ ${code} (${d.synced_poles || 0} cột).`);
    lvStudioState.pendingBindRow = null;
    lvStudioState.stationCodeA = code;
    await loadLvRepairQueue(lvStudioState.queue.filter, true);
    await _rsFetchPreview(code, true);
  } catch (e) {
    alert('❌ ' + (e.message || e));
  }
}

/* ---------------- SHELL RENDERING ---------------- */

function _rsEnsureModalShell() {
  if (document.getElementById('lvRepairStudioModal')) return;
  const el = document.createElement('div');
  el.id = 'lvRepairStudioModal';
  el.className = 'fixed inset-0 z-[10020] bg-slate-900/65 backdrop-blur-[1px] flex flex-col hidden';
  el.innerHTML = `
    <div class="w-full h-full bg-slate-100 flex flex-col overflow-hidden">
      <div id="lvStudioHeader" class="bg-white border-b border-slate-200 px-3 py-2 shrink-0 relative z-[700]"></div>
      <div id="lvStudioBody" class="flex-1 min-h-0 grid grid-cols-1 lg:grid-cols-12">
        <div id="lvStudioMapPane" class="lg:col-span-7 relative bg-slate-200 min-h-[360px]">
          <div id="lvStudioMap" class="w-full h-full"></div>
          <div id="lvStudioFloatTools" class="absolute top-2.5 left-12 z-[640] flex flex-wrap items-center gap-1 bg-white/95 backdrop-blur px-2 py-1.5 rounded-xl border border-slate-300 shadow-lg max-w-[calc(100%-320px)]"></div>
          <div id="lvStudioFloatLayers" class="absolute top-2.5 right-2.5 z-[640] flex flex-wrap items-center justify-end gap-1 bg-white/95 backdrop-blur px-2 py-1.5 rounded-xl border border-slate-300 shadow-lg"></div>
          <div id="lvStudioMapEmpty" class="hidden absolute inset-0 z-[610] bg-slate-200 flex items-center justify-center text-xs text-slate-600 font-semibold">Chưa có tọa độ bản đồ — hãy dùng bảng Ánh xạ bên phải.</div>
          <div id="lvStudioCursorBanner" class="hidden absolute top-14 left-1/2 -translate-x-1/2 z-[650] bg-rose-700 text-white text-xs font-bold px-3.5 py-1.5 rounded-full shadow-lg flex items-center gap-2"></div>
          <div id="lvStudioInspector" class="hidden absolute bottom-3 right-3 z-[620] w-[340px] max-w-[92vw] max-h-[75%] overflow-y-auto bg-white/95 backdrop-blur rounded-xl border-2 border-[#164397] shadow-2xl p-3 text-xs"></div>
          <div id="lvStudioMapLegend" class="hidden sm:block absolute bottom-2 left-2 z-[550] bg-white/95 backdrop-blur border border-slate-300 rounded-lg px-2.5 py-1 text-[10px] text-slate-700 shadow pointer-events-none"></div>
        </div>
        <div id="lvStudioRightPane" class="lg:col-span-5 bg-white border-l border-slate-200 flex flex-col min-h-0"></div>
      </div>
    </div>`;
  document.body.appendChild(el);
}

function _rsRenderAll() {
  if (!lvStudioState.open) return;
  _rsRenderHeaderAndQueue();
  _rsRenderStudioMap();
  _rsRenderInspector();
  _rsRenderRightPane();
}

function _rsRenderHeaderAndQueue() {
  const hdr = document.getElementById('lvStudioHeader');
  if (!hdr) return;
  const code = _rsActiveCode();
  const b = _rsGetBucket(code);
  const pv = b?.preview;
  const st = pv?.station || lvStudioState.pendingBindRow || {};
  const isDraft = (b?.stack?.length || 0) > 0;
  const guest = _rsIsGuest();
  const neighbors = (lvTabState?.data?.station?.ma_diem_do === lvStudioState.stationCodeA ? lvTabState.data.neighbors : []) || [];
  const nbOpts = [`<option value="">-- Chọn Trạm Nhận B --</option>`].concat(
    neighbors.map(n => `<option value="${_rsEsc(n.ma_diem_do)}" ${lvStudioState.stationCodeB === n.ma_diem_do ? 'selected' : ''}>${_rsEsc(n.ten_tba)} (${n.distance_m}m • ${n.cur_pct}%)</option>`),
    (lvStudioState.queue.items || []).filter(q => q.ma_diem_do && q.ma_diem_do !== lvStudioState.stationCodeA).slice(0, 60)
      .map(q => `<option value="${_rsEsc(q.ma_diem_do)}" ${lvStudioState.stationCodeB === q.ma_diem_do ? 'selected' : ''}>${_rsEsc(q.ten_tba)} (${q.ma_diem_do})</option>`)
  ).join('');

  hdr.innerHTML = `
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex flex-wrap items-center gap-2 min-w-0">
        <span class="px-2 py-0.5 rounded-md bg-[#164397] text-white text-[11px] font-extrabold whitespace-nowrap">⚡ Chuẩn hóa 0.4kV</span>
        <span class="font-extrabold text-slate-900 text-sm truncate">${_rsEsc(st.ten_tba || code || 'Chọn trạm')}</span>
        ${code ? `<span title="Mã ĐĐ: ${_rsEsc(code)}" class="text-[11px] px-2 py-0.5 rounded-full bg-slate-100 text-slate-700 font-semibold whitespace-nowrap">${st.is_single_phase ? '1 Pha 230V' : '3 Pha 400V'} • Bản v${b?.baseVersion ?? 0}</span>` : ''}
        ${lvStudioState.activeTarget === 'B' ? `<span class="px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-900 text-[11px] font-bold">Đang sửa Trạm Nhận B</span>` : ''}
        <button type="button" onclick="openNextErrorStationInStudio()" class="px-2.5 py-1 rounded-lg bg-amber-100 hover:bg-amber-200 border border-amber-300 text-amber-950 text-[11px] font-bold cursor-pointer whitespace-nowrap">Trạm tiếp theo →</button>
      </div>
      <div class="flex flex-wrap items-center gap-1.5 relative">
        ${isDraft ? `<input id="lvStudioCommitNote" type="text" value="${_rsEsc(b.note || '')}" oninput="_rsGetBucket(_rsActiveCode()).note=this.value" placeholder="Ghi chú đính chính..." class="hidden sm:block w-40 px-2 py-1 rounded-lg border border-slate-300 text-[11px]">` : ''}
        ${isDraft ? `<button type="button" onclick="undoLvStudioDraft()" class="px-2.5 py-1 rounded-lg border border-amber-400 bg-amber-50 hover:bg-amber-100 text-amber-900 text-[11px] font-bold cursor-pointer">↩️ Hoàn tác (${b?.stack?.length || 0})</button>` : ''}
        <button id="lvStudioCommitBtn" type="button" onclick="commitLvStudioRepair()" class="px-3 py-1 rounded-lg ${guest ? 'bg-amber-600 hover:bg-amber-700' : 'bg-emerald-600 hover:bg-emerald-700'} text-white text-[11px] font-extrabold cursor-pointer shadow-sm">${guest ? '🔒 Mở PIN để Lưu' : '💾 Lưu Chính Thức'}</button>
        <button type="button" onclick="rsToggleMoreMenu()" class="px-2.5 py-1 rounded-lg bg-slate-100 hover:bg-slate-200 border border-slate-300 text-slate-800 text-[11px] font-bold cursor-pointer">⚙️ Công cụ khác ▾</button>
        <button type="button" onclick="closeLvRepairStudio()" class="px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-900 text-white text-[11px] font-bold cursor-pointer">✕ Đóng</button>
        ${lvStudioState.moreMenuOpen ? `<div class="absolute right-0 top-full mt-1.5 w-80 bg-white rounded-xl border border-slate-300 shadow-2xl p-2.5 z-[800] text-xs space-y-2">
          <div class="pb-2 border-b border-slate-100 space-y-1.5">
            <div class="text-[10px] font-bold uppercase tracking-wide text-slate-500">Chuyển đổi Trạm Nguồn A / Nhận B</div>
            <div class="inline-flex rounded-lg border border-slate-300 overflow-hidden text-[11px] w-full">
              <button type="button" onclick="rsSwitchTargetStation('A')" class="flex-1 py-1 font-bold cursor-pointer ${lvStudioState.activeTarget === 'A' ? 'bg-[#164397] text-white' : 'bg-white text-slate-700'}">Nguồn A</button>
              <button type="button" onclick="rsSwitchTargetStation('B')" class="flex-1 py-1 font-bold cursor-pointer ${lvStudioState.activeTarget === 'B' ? 'bg-emerald-700 text-white' : 'bg-white text-slate-700'}">Nhận B</button>
            </div>
            <select onchange="if(this.value) rsSwitchTargetStation('B', this.value)" class="w-full px-2 py-1 rounded-lg border border-slate-300 bg-white text-[11px] font-semibold">${nbOpts}</select>
          </div>
          <div class="grid grid-cols-1 gap-1">
            <button type="button" onclick="rsToggleMoreMenu(false); rsRunSafeAutoFixPreview()" class="text-left px-2.5 py-1.5 rounded-lg bg-violet-50 hover:bg-violet-100 text-violet-950 font-bold cursor-pointer">🪄 Tự sửa nháp các lỗi an toàn</button>
            ${isDraft ? `<button type="button" onclick="rsToggleMoreMenu(false); discardLvStudioDraft()" class="text-left px-2.5 py-1.5 rounded-lg bg-rose-50 hover:bg-rose-100 text-rose-900 font-bold cursor-pointer">🗑️ Hủy toàn bộ nháp đang sửa</button>` : ''}
            <button type="button" onclick="rsToggleMoreMenu(false); toggleLvStudioRevisions()" class="text-left px-2.5 py-1.5 rounded-lg hover:bg-slate-100 text-slate-800 font-semibold cursor-pointer">📜 Lịch sử &amp; Khôi phục phiên bản</button>
            <button type="button" onclick="rsToggleMoreMenu(false); copyLvStudioQlvhChecklist()" class="text-left px-2.5 py-1.5 rounded-lg hover:bg-slate-100 text-slate-800 font-semibold cursor-pointer">📋 Sao chép Phiếu QLVH thực địa</button>
            <button type="button" onclick="rsToggleMoreMenu(false); if(typeof exportLvScenarioDocx==='function') exportLvScenarioDocx()" class="text-left px-2.5 py-1.5 rounded-lg hover:bg-slate-100 text-slate-800 font-semibold cursor-pointer">📄 Xuất DOCX Nháp</button>
            ${code ? `<button type="button" onclick="rsToggleMoreMenu(false); closeLvRepairStudio(); if(typeof switchTab==='function'){switchTab('lv-investment'); if(typeof selectInvStation==='function') selectInvStation('${_rsEsc(code)}');}" class="text-left px-2.5 py-1.5 rounded-lg hover:bg-slate-100 text-slate-800 font-semibold cursor-pointer">📈 Mở bảng ĐTXD của trạm này</button>` : ''}
            <div class="flex gap-1.5 pt-1 border-t border-slate-100">
              <button type="button" onclick="rsToggleMoreMenu(false); exportLvStudioProposalJson()" class="flex-1 px-2 py-1 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-800 text-[11px] font-semibold cursor-pointer">📤 Xuất .json</button>
              <label class="flex-1 text-center px-2 py-1 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-800 text-[11px] font-semibold cursor-pointer">📥 Nhập .json<input type="file" accept=".json" onchange="rsToggleMoreMenu(false); importLvStudioProposalJson(this)" class="hidden"></label>
            </div>
          </div>
        </div>` : ''}
      </div>
    </div>`;

  const modeBtn = (k, lbl, tip) => {
    const on = lvStudioState.cursorMode === k;
    return `<button type="button" onclick="rsSetCursorMode('${k}')" title="${_rsEsc(tip)}" class="px-2 py-1 rounded-lg text-[11px] font-bold cursor-pointer border whitespace-nowrap ${on ? 'bg-rose-600 text-white border-rose-700 shadow-sm' : 'bg-white text-slate-700 border-slate-200 hover:bg-slate-100'}">${lbl}</button>`;
  };
  const layerBtn = (k, lbl, tip) => {
    const on = lvStudioState.layers[k];
    return `<button type="button" onclick="rsToggleLayer('${k}')" title="${_rsEsc(tip)}" class="px-2 py-1 rounded-lg text-[11px] font-semibold cursor-pointer border whitespace-nowrap ${on ? 'bg-sky-100 text-[#164397] border-sky-400 font-bold' : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-100'}">${lbl}</button>`;
  };

  const floatTools = document.getElementById('lvStudioFloatTools');
  if (floatTools) {
    floatTools.innerHTML = `
      ${modeBtn('inspect', '👆 Chọn', 'Bấm chọn cột, đoạn dây hoặc ghim trạm để xem chi tiết')}
      ${modeBtn('chain', '🔗 Nối dây', 'Bấm lần lượt các cột cần nối dây với nhau')}
      ${modeBtn('open_switch', '✂️ Điểm mở NO', 'Bấm vào khoảng dây để đặt hoặc gỡ điểm mở thường hở')}
      ${modeBtn('drag_gps', '📍 Dời GPS', 'Bấm cột hoặc trạm rồi chọn vị trí mới trên bản đồ')}
      ${modeBtn('add_pole', '➕ Thêm cột', 'Bấm lên bản đồ để cấy thêm cột mới')}`;
  }
  const floatLayers = document.getElementById('lvStudioFloatLayers');
  if (floatLayers) {
    floatLayers.innerHTML = `
      ${layerBtn('obsVdrop', '📊 Hiện ΔU khớp', 'Bật để hiện thêm các điểm đo xa đang khớp xanh (điểm lệch đỏ luôn hiện)')}
      ${layerBtn('neighborGhost', '👻 Trạm kề', 'Hiện lưới trạm lân cận để tham chiếu nối dây')}
      ${layerBtn('labels', '🏷️ Tên cột', 'Hiện hoặc ẩn nhãn tên cột trên bản đồ')}
      ${layerBtn('satellite', '🛰️ Vệ tinh', 'Chuyển nền bản đồ vệ tinh')}`;
  }

  const banner = document.getElementById('lvStudioCursorBanner');
  if (banner) {
    let hint = '';
    if (lvStudioState.cursorMode === 'chain') {
      hint = lvStudioState.chainPoles.length
        ? `🔗 Đang nối dây từ <b>${_rsEsc(lvStudioState.chainPoles[lvStudioState.chainPoles.length - 1])}</b> (${lvStudioState.chainPoles.length} cột) — bấm cột tiếp theo để nối (Esc thoát)`
        : '🔗 Bấm vào cột đầu tiên trên bản đồ, sau đó bấm cột tiếp theo để nối dây';
    } else if (lvStudioState.cursorMode === 'open_switch') {
      hint = '✂️ Bấm vào khoảng dây cần đặt hoặc gỡ Điểm mở thường hở (NO)';
    } else if (lvStudioState.cursorMode === 'drag_gps') {
      hint = lvStudioState.dragSource
        ? `📍 Đang dời <b>${_rsEsc(lvStudioState.dragSource.label)}</b> — bấm vào vị trí GPS mới trên bản đồ (Esc hủy)`
        : '📍 Bấm vào cột hoặc ghim TBA cần dời tọa độ trên bản đồ';
    } else if (lvStudioState.cursorMode === 'add_pole') {
      hint = '➕ Bấm lên vị trí bất kỳ trên bản đồ để cấy cột mới vào lưới';
    }
    banner.innerHTML = hint ? `<span>${hint}</span><button type="button" onclick="rsSetCursorMode('inspect')" class="px-1.5 py-0.5 rounded bg-white/20 hover:bg-white/30 text-[10px] cursor-pointer">Hủy</button>` : '';
    banner.classList.toggle('hidden', !hint);
  }
}

function _rsRenderKpiAndGuards() { _rsRenderRightPane(); }
function _rsRenderFocusBar() { _rsRenderRightPane(); }

/* ---------------- PERSISTENT LEAFLET MAP + SPIDERFY + 16PX HITBOX + TELEMETRY ---------------- */

function _rsSpiderfyClusterOffsets(poles, clusters) {
  const out = {};
  (clusters || []).forEach(cl => {
    const names = cl.poles || [];
    if (names.length < 2) return;
    const cLat = Number(cl.lat ?? cl.centroid_lat);
    const cLon = Number(cl.lon ?? cl.centroid_lon);
    if (!Number.isFinite(cLat) || !Number.isFinite(cLon)) return;
    const n = names.length;
    const radiusM = 4.8 + Math.min(n, 6) * 0.7;
    names.forEach((name, idx) => {
      const ang = (2 * Math.PI * idx) / n;
      const dLat = (radiusM * Math.cos(ang)) / 111320;
      const dLon = (radiusM * Math.sin(ang)) / (111320 * Math.cos((cLat * Math.PI) / 180));
      out[name] = { lat: cLat + dLat, lon: cLon + dLon, trueLat: cLat, trueLon: cLon };
    });
  });
  return out;
}

function _rsSyncMapCursor() {
  const m = lvStudioState.map;
  if (!m) return;
  const c = m.getContainer();
  if (!c) return;
  c.style.cursor = ['drag_gps', 'add_pole', 'chain'].includes(lvStudioState.cursorMode) ? 'crosshair' : '';
}

function _rsRenderStudioMap() {
  const mapEl = document.getElementById('lvStudioMap');
  const emptyEl = document.getElementById('lvStudioMapEmpty');
  if (!mapEl || typeof L === 'undefined') return;
  const code = _rsActiveCode();
  const b = _rsGetBucket(code);
  const pv = b?.preview;

  if (!pv?.station) {
    if (emptyEl) {
      emptyEl.textContent = b?.loading ? '⏳ Đang tải bản đồ trạm...' : 'Chưa có tọa độ bản đồ — hãy dùng bảng Ánh xạ bên phải.';
      emptyEl.classList.remove('hidden');
    }
    return;
  }
  if (emptyEl) emptyEl.classList.add('hidden');
  const st = pv.station;
  const poles = pv.tree?.poles_detail || [];
  const firstPoleWithGps = poles.find(p => p.lat && p.lon);
  const centerLat = Number(st.lat || firstPoleWithGps?.lat || 13.3);
  const centerLon = Number(st.lon || firstPoleWithGps?.lon || 109.2);

  if (!lvStudioState.map) {
    const map = L.map(mapEl, { maxZoom: 22 }).setView([centerLat, centerLon], 17);
    lvStudioState.map = map;
    lvStudioState.layerGroups = {
      neighborGhost: L.layerGroup().addTo(map),
      edges: L.layerGroup().addTo(map),
      hitboxes: L.layerGroup().addTo(map),
      focusHalo: L.layerGroup().addTo(map),
      poles: L.layerGroup().addTo(map),
      obsVdrop: L.layerGroup().addTo(map),
      rubberBand: L.layerGroup().addTo(map),
    };
    map.on('click', ev => {
      if (lvStudioState.cursorMode === 'drag_gps' && lvStudioState.dragSource) {
        const ds = lvStudioState.dragSource;
        const nLat = Number(ev.latlng.lat.toFixed(6)), nLon = Number(ev.latlng.lng.toFixed(6));
        lvStudioState.dragSource = null;
        lvStudioState.layerGroups.rubberBand.clearLayers();
        if (ds.kind === 'tba') {
          _rsMutateDraft('Dịch ghim TBA', ov => { ov.tba_coords = { lat: nLat, lon: nLon }; });
        } else {
          _rsMutateDraft(`Dịch GPS cột ${ds.so_cot}`, ov => { ov.pole_coords[ds.so_cot] = { lat: nLat, lon: nLon }; });
        }
      } else if (lvStudioState.cursorMode === 'add_pole') {
        const nLat = Number(ev.latlng.lat.toFixed(6)), nLon = Number(ev.latlng.lng.toFixed(6));
        const curPv = _rsGetBucket(_rsActiveCode())?.preview;
        const pList = curPv?.tree?.poles_detail || [];
        let nearest = '';
        let bestD = Infinity;
        pList.forEach(p => {
          if (p.lat && p.lon) {
            const dm = _rsDistM(nLat, nLon, Number(p.lat), Number(p.lon));
            if (dm < bestD) { bestD = dm; nearest = p.so_cot; }
          }
        });
        const defFd = (curPv?.tree?.pole_map?.[nearest]?.feeder && curPv.tree.pole_map[nearest].feeder !== 'TBA_TU') ? curPv.tree.pole_map[nearest].feeder : 'A';
        const existing = new Set(Object.keys(curPv?.tree?.pole_map || {}));
        let n = 1;
        while (existing.has(`${defFd}_NEW${n}`)) n++;
        const suggName = prompt(`Tên cột mới (viết hoa, không chứa $)${nearest ? ` — nối vào ${nearest} (${Math.round(bestD)}m)` : ''}:`, `${defFd}_NEW${n}`);
        if (!suggName || !suggName.trim()) return;
        const cleanName = suggName.trim().toUpperCase().replace(/\$/g, '_');
        _rsMutateDraft(`Thêm cột ${cleanName}`, ov => {
          ov.added_poles.push({ so_cot: cleanName, feeder: defFd, connect_to: nearest, lat: nLat, lon: nLon });
        });
      }
    });
    map.on('mousemove', ev => {
      lvStudioState._lastMouseLatLng = ev.latlng;
      if (lvStudioState._mouseMoveRaf) return;
      lvStudioState._mouseMoveRaf = requestAnimationFrame(() => {
        lvStudioState._mouseMoveRaf = 0;
        const rb = lvStudioState.layerGroups.rubberBand;
        if (!rb) return;
        rb.clearLayers();
        const ll = lvStudioState._lastMouseLatLng;
        if (!ll) return;
        let anchor = null;
        if (lvStudioState.cursorMode === 'drag_gps' && lvStudioState.dragSource) {
          anchor = [lvStudioState.dragSource.origLat, lvStudioState.dragSource.origLon];
        } else if (lvStudioState.cursorMode === 'chain' && lvStudioState.chainPoles.length) {
          const lastP = _rsGetBucket(_rsActiveCode())?.preview?.tree?.pole_map?.[lvStudioState.chainPoles[lvStudioState.chainPoles.length - 1]];
          if (lastP?.lat && lastP?.lon) anchor = [Number(lastP.lat), Number(lastP.lon)];
        }
        if (anchor) {
          const dM = Math.round(_rsDistM(anchor[0], anchor[1], ll.lat, ll.lng));
          const brg = _rsBearingDeg(anchor[0], anchor[1], ll.lat, ll.lng);
          L.polyline([anchor, [ll.lat, ll.lng]], { color: '#e11d48', weight: 2.5, dashArray: '5, 5', interactive: false }).addTo(rb)
            .bindTooltip(`${dM} m • ${brg}°`, { permanent: true, direction: 'top', className: 'text-[10px] font-extrabold text-rose-950 bg-rose-100 border border-rose-500 px-1.5 rounded shadow' })
            .openTooltip();
        }
      });
    });
  }

  const map = lvStudioState.map;
  _rsSyncMapCursor();
  const satUrl = 'https://mt{s}.google.com/vt/lyrs=s&x={x}&y={y}&z={z}';
  const osmUrl = 'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png';
  const wantUrl = lvStudioState.layers.satellite ? satUrl : osmUrl;
  if (!lvStudioState.tileLayer || lvStudioState.tileLayer._rsUrl !== wantUrl) {
    if (lvStudioState.tileLayer) map.removeLayer(lvStudioState.tileLayer);
    const tl = L.tileLayer(wantUrl, lvStudioState.layers.satellite
      ? { subdomains: ['0', '1', '2', '3'], maxNativeZoom: 20, maxZoom: 22 }
      : { maxNativeZoom: 19, maxZoom: 22 }
    ).addTo(map);
    tl._rsUrl = wantUrl;
    lvStudioState.tileLayer = tl;
  }

  // Clear all persistent groups WITHOUT removing map or losing zoom/pan!
  Object.values(lvStudioState.layerGroups).forEach(g => g.clearLayers());
  if (lvStudioState._zoomHandler) {
    map.off('zoomend', lvStudioState._zoomHandler);
    lvStudioState._zoomHandler = null;
  }

  const gNeighbor = lvStudioState.layerGroups.neighborGhost;
  const gEdges = lvStudioState.layerGroups.edges;
  const gHit = lvStudioState.layerGroups.hitboxes;
  const gHalo = lvStudioState.layerGroups.focusHalo;
  const gPoles = lvStudioState.layerGroups.poles;
  const gObs = lvStudioState.layerGroups.obsVdrop;

  const pmap = {};
  poles.forEach(p => { pmap[p.so_cot] = p; });
  const spiderOffsets = _rsSpiderfyClusterOffsets(poles, pv.overlap_clusters);
  const posOf = (sc) => {
    const sp = spiderOffsets[sc];
    if (sp) return [sp.lat, sp.lon];
    const p = pmap[sc];
    return (p && p.lat && p.lon) ? [Number(p.lat), Number(p.lon)] : null;
  };

  const activeDiag = (pv.diagnostic_items || []).find(it => it.id === lvStudioState.selectedDiagId);
  const focusNodeSet = new Set(activeDiag?.focus_nodes || []);
  const focusEdgeKeys = new Set((activeDiag?.focus_edges || []).map(p => (_rsNormalizePair(p[0], p[1]) || []).join('|')));
  const dimRest = Boolean(lvStudioState.layers.dimBackground && activeDiag);
  const colors = { A: '#2563eb', B: '#16a34a', C: '#dc2626', D: '#7c3aed', TBA_TU: '#475569' };
  const bounds = [[centerLat, centerLon]];

  // 1. Neighbor Ghost layer (from lvTabState.data.neighbor_grids when viewing A, or Station A when viewing B)
  if (lvStudioState.layers.neighborGhost && typeof lvTabState !== 'undefined' && lvTabState.data?.station?.ma_diem_do === lvStudioState.stationCodeA) {
    (lvTabState.data.neighbor_grids || []).forEach(ng => {
      if (ng.ma_diem_do === code) return;
      const nMap = {};
      (ng.poles || []).forEach(p => { nMap[p.so_cot] = p; });
      (ng.edges || []).forEach(e => {
        if (e.is_tie) return;
        const a = nMap[e.from], c = nMap[e.to];
        if (a?.lat && a?.lon && c?.lat && c?.lon) {
          L.polyline([[a.lat, a.lon], [c.lat, c.lon]], { color: '#64748b', weight: 1.5, dashArray: '3, 4', opacity: 0.4, interactive: false }).addTo(gNeighbor);
        }
      });
    });
  }

  // 2. Shared offset polylines + 16px Hitboxes for all tree spans, chord loops, tie switches & open switches
  const sharedOffsetPolylines = [];
  const _calcOffsetPts = (ptA, ptB, offsetPx) => {
    if (!offsetPx) return [ptA, ptB];
    const p1 = map.latLngToLayerPoint(ptA), p2 = map.latLngToLayerPoint(ptB);
    const dx = p2.x - p1.x, dy = p2.y - p1.y, len = Math.hypot(dx, dy) || 1;
    const nx = (-dy / len) * offsetPx, ny = (dx / len) * offsetPx;
    const o1 = map.layerPointToLatLng([p1.x + nx, p1.y + ny]), o2 = map.layerPointToLatLng([p2.x + nx, p2.y + ny]);
    return [[o1.lat, o1.lng], [o2.lat, o2.lng]];
  };
  lvStudioState._zoomHandler = () => {
    sharedOffsetPolylines.forEach(it => it.pl.setLatLngs(_calcOffsetPts(it.ptA, it.ptB, it.offsetPx)));
  };
  map.on('zoomend', lvStudioState._zoomHandler);

  const registerSpanClick = (hitboxPl, edgeObj) => {
    hitboxPl.on('click', ev => {
      L.DomEvent.stopPropagation(ev);
      if (lvStudioState.cursorMode === 'open_switch') {
        _rsMutateDraft(`${edgeObj.is_open_switch ? 'Gỡ' : 'Đặt'} Điểm mở NO ${edgeObj.from}↔${edgeObj.to}`, ov => {
          const i = ov.open_switches.findIndex(p => _rsPairEq(p, [edgeObj.from, edgeObj.to]));
          if (i >= 0) ov.open_switches.splice(i, 1);
          else ov.open_switches.push([edgeObj.from, edgeObj.to]);
        });
        return;
      }
      lvStudioState.selectedItem = { kind: 'span', edge: edgeObj };
      _rsRenderInspector();
      _rsRenderRightPane();
    });
  };

  // Group normal edges by undirected pair
  const spanGroups = new Map();
  (pv.tree?.edges || []).forEach(e => {
    if (!lvStudioState.layers.nameCollision && e.cross_station_collision) return;
    const ptA = posOf(e.from), ptB = posOf(e.to);
    if (!ptA || !ptB) return;
    if (e.is_open_switch || e.is_tie) {
      const col = e.is_open_switch ? '#0f172a' : '#06b6d4';
      const vis = L.polyline([ptA, ptB], { color: col, weight: e.is_open_switch ? 3.0 : 2.2, dashArray: '4, 6', opacity: 0.9 }).addTo(gEdges);
      vis.bindTooltip(e.is_open_switch ? `✂️ Điểm mở (NO): ${e.from} ↔ ${e.to}` : `🔗 Liên kết lộ: ${e.from} ↔ ${e.to}`, { sticky: true });
      const hit = L.polyline([ptA, ptB], { color: '#000', weight: 16, opacity: 0 }).addTo(gHit);
      registerSpanClick(hit, e);
      return;
    }
    const gk = (_rsNormalizePair(e.from, e.to) || [e.from, e.to]).join('||');
    if (!spanGroups.has(gk)) spanGroups.set(gk, { e, ptA, ptB, feeders: [] });
    const g = spanGroups.get(gk);
    const fds = (Array.isArray(e.shared_feeders) && e.shared_feeders.length >= 2) ? e.shared_feeders : [e.feeder];
    fds.forEach(f => { if (f && !g.feeders.includes(f)) g.feeders.push(f); });
  });

  spanGroups.forEach(({ e, ptA, ptB, feeders }) => {
    const kPair = (_rsNormalizePair(e.from, e.to) || []).join('|');
    const isFocused = focusEdgeKeys.has(kPair);
    const isSelected = lvStudioState.selectedItem?.kind === 'span' && _rsPairEq([lvStudioState.selectedItem.edge.from, lvStudioState.selectedItem.edge.to], [e.from, e.to]);
    const op = dimRest && !isFocused ? 0.25 : 0.92;
    const fdList = feeders.length ? feeders : [e.feeder];
    if (isFocused || isSelected) {
      L.polyline([ptA, ptB], { color: '#facc15', weight: 9, opacity: 0.75, interactive: false }).addTo(gHalo);
    }
    fdList.forEach((fd, idx) => {
      const off = fdList.length >= 2 ? (idx - (fdList.length - 1) / 2) * 4.5 : 0;
      const col = e.is_disconnected ? '#dc2626' : (colors[fd] || '#475569');
      const pl = L.polyline(_calcOffsetPts(ptA, ptB, off), { color: col, weight: e.wire_tier === 1 ? 3.5 : 2.6, dashArray: e.is_disconnected ? '5, 5' : null, opacity: op }).addTo(gEdges);
      if (off !== 0) sharedOffsetPolylines.push({ pl, ptA, ptB, offsetPx: off });
      const hit = L.polyline(_calcOffsetPts(ptA, ptB, off), { color: '#000', weight: 16, opacity: 0 }).addTo(gHit);
      if (off !== 0) sharedOffsetPolylines.push({ pl: hit, ptA, ptB, offsetPx: off });
      hit.bindTooltip(`${_rsEsc(e.from)} → ${_rsEsc(e.to)} | <b>${_rsEsc(e.wire_type || 'ABC70')}</b> · ${Math.round(e.length_m || 0)}m · ΔU=${e.vdrop_to_pct ?? 0}%`, { sticky: true });
      registerSpanClick(hit, e);
    });
  });

  // Chord loops (also 16px hitbox!)
  (pv.tree?.chord_loop_edges || []).forEach(c => {
    const ptA = posOf(c.from), ptB = posOf(c.to);
    if (!ptA || !ptB) return;
    const vis = L.polyline([ptA, ptB], { color: '#9333ea', weight: 2.6, dashArray: '4, 5', opacity: 0.9 }).addTo(gEdges);
    vis.bindTooltip(`🔁 Cạnh vòng TTHT: ${c.from} ↔ ${c.to} (${c.length_m || '?'}m)`, { sticky: true });
    const hit = L.polyline([ptA, ptB], { color: '#000', weight: 16, opacity: 0 }).addTo(gHit);
    registerSpanClick(hit, { ...c, is_chord_loop: true });
  });

  // Spider legs for <2m overlapped clusters
  Object.entries(spiderOffsets).forEach(([, sp]) => {
    L.polyline([[sp.trueLat, sp.trueLon], [sp.lat, sp.lon]], { color: '#475569', weight: 1.3, dashArray: '2, 2', interactive: false }).addTo(gEdges);
  });

  // 3. TBA Pin (click to inspect / drag GPS)
  const tbaMk = L.marker([centerLat, centerLon], {
    icon: L.divIcon({
      className: 'lv-studio-tba-pin',
      html: `<div style="width:26px;height:26px;border-radius:6px;background:#fff1f2;border:2.5px solid #be123c;display:flex;align-items:center;justify-content:center;font-weight:900;color:#9f1239;box-shadow:0 2px 6px rgba(0,0,0,0.35);">⚡</div>`,
      iconSize: [26, 26],
      iconAnchor: [13, 13],
    }),
    zIndexOffset: 900,
  }).addTo(gPoles);
  tbaMk.bindTooltip(`⚡ TBA`, { permanent: true, direction: 'top', offset: [0, -14], className: 'text-[10px] font-extrabold text-rose-900 bg-white/95 border border-rose-300 px-1.5 py-0.5 rounded shadow-sm' });
  tbaMk.bindPopup(`<b>⚡ TBA ${_rsEsc(st.ten_tba)}</b><br>Mang tải: ${st.cur_pct ?? 0}% • ${st.sdm ?? 0} kVA`);
  tbaMk.on('click', ev => {
    L.DomEvent.stopPropagation(ev);
    if (lvStudioState.cursorMode === 'drag_gps') {
      lvStudioState.dragSource = { kind: 'tba', label: st.ten_tba, origLat: centerLat, origLon: centerLon };
      _rsRenderHeaderAndQueue();
      return;
    }
    lvStudioState.selectedItem = { kind: 'tba' };
    _rsRenderInspector();
  });

  // 4. Pole markers
  poles.forEach(p => {
    const pos = posOf(p.so_cot);
    if (!pos) return;
    bounds.push(pos);
    const isSp = Boolean(spiderOffsets[p.so_cot]);
    const isFoc = focusNodeSet.has(p.so_cot) || lvStudioState.selectedItem?.so_cot === p.so_cot;
    if (isFoc) {
      L.circleMarker(pos, { radius: 13, color: '#facc15', weight: 3, fillColor: '#fde047', fillOpacity: 0.45, interactive: false }).addTo(gHalo);
    }
    const mk = L.circleMarker(pos, {
      radius: isSp ? 7.5 : (p.is_disconnected ? 7 : 5.5),
      color: p.is_disconnected ? '#dc2626' : (isSp ? '#7c3aed' : '#ffffff'),
      weight: (isSp || p.is_disconnected) ? 2.2 : 1.5,
      fillColor: colors[p.feeder] || '#475569',
      fillOpacity: dimRest && !isFoc ? 0.3 : 0.95,
    }).addTo(gPoles);
    if (lvStudioState.layers.labels || isSp || isFoc || p.is_disconnected) {
      mk.bindTooltip(`${_rsEsc(p.so_cot)}${p.is_disconnected ? ' 🔴' : ''}`, {
        permanent: true,
        direction: 'right',
        offset: [6, 0],
        className: 'text-[9.5px] font-bold text-slate-900 bg-white/90 border border-slate-300 px-1 rounded shadow-sm',
      });
    } else {
      mk.bindTooltip(`Cột ${_rsEsc(p.so_cot)} (Lộ ${_rsEsc(p.feeder)}) • ${p.cust_cnt} KH • ${p.subtree_kva} kVA • ΔU ${p.vdrop_pct ?? 0}%`);
    }
    mk.on('click', ev => {
      L.DomEvent.stopPropagation(ev);
      if (lvStudioState.cursorMode === 'drag_gps') {
        lvStudioState.dragSource = { kind: 'pole', so_cot: p.so_cot, label: `Cột ${p.so_cot}`, origLat: pos[0], origLon: pos[1] };
        _rsRenderHeaderAndQueue();
        return;
      }
      if (lvStudioState.cursorMode === 'chain') {
        const ch = lvStudioState.chainPoles;
        if (!ch.length) {
          ch.push(p.so_cot);
          _rsRenderHeaderAndQueue();
        } else if (ch[ch.length - 1] !== p.so_cot) {
          const prevC = ch[ch.length - 1];
          ch.push(p.so_cot);
          _rsMutateDraft(`Nối ${prevC}→${p.so_cot}`, ov => {
            if (!ov.connect_edges.some(x => _rsPairEq(x, [prevC, p.so_cot]))) ov.connect_edges.push([prevC, p.so_cot]);
          });
        }
        return;
      }
      lvStudioState.selectedItem = { kind: 'pole', so_cot: p.so_cot };
      _rsRenderInspector();
      _rsRenderRightPane();
    });
  });

  // 5. Vdrop Obs Layer: mặc định chỉ hiện điểm lệch >= 2.5% (đỏ); chỉ hiện điểm khớp xanh khi bật "Hiện ΔU khớp"
  (pv.vdrop_obs_points || []).forEach(op => {
    const err = Math.abs(Number(op.diff_pct || 0));
    const bad = err >= 2.5;
    if (!bad && !lvStudioState.layers.obsVdrop) return;
    const pos = posOf(op.so_cot);
    if (!pos) return;
    const bfsVal = op.bfs_pct ?? op.calc_pct ?? 0;
    const badge = L.marker(pos, {
      icon: L.divIcon({
        className: 'lv-obs-badge',
        html: `<div style="transform:translate(-50%,-135%);white-space:nowrap;padding:1px 5px;border-radius:4px;font-size:9px;font-weight:800;background:${bad ? '#fef2f2' : '#ecfdf5'};color:${bad ? '#991b1b' : '#065f46'};border:1.5px solid ${bad ? '#dc2626' : '#10b981'};box-shadow:0 1px 3px rgba(0,0,0,0.2);">${bad ? '⚠️ ' : ''}${_rsEsc(op.so_cot)}: Đo ${op.obs_pct}% | Tính ${bfsVal}%</div>`,
        iconSize: [0, 0],
      }),
      interactive: false,
      zIndexOffset: 700,
    }).addTo(gObs);
    void badge;
  });

  // Only fitBounds when switching to a brand new station — NEVER jitter zoom on preview reload!
  if (lvStudioState.mapStationRendered !== code) {
    lvStudioState.mapStationRendered = code;
    setTimeout(() => {
      try {
        map.invalidateSize();
        if (bounds.length > 1) map.fitBounds(bounds, { padding: [45, 45], maxZoom: 18 });
        else map.setView([centerLat, centerLon], 17);
      } catch (_) {}
    }, 60);
  } else {
    setTimeout(() => { try { map.invalidateSize(); } catch (_) {} }, 30);
  }

  const leg = document.getElementById('lvStudioMapLegend');
  if (leg) {
    leg.innerHTML = `<span><b>🔴 Đỏ đứt:</b> Đứt mạch</span> • <span><b>✂️ Đen đứt:</b> Điểm mở NO</span> • <span><b>🟣 Tím viền:</b> Trùng GPS &lt;2m</span> • <span><b>🔁 Tím đứt:</b> Mạch vòng</span>`;
  }
}

/* ---------------- CONTEXT INSPECTOR ---------------- */

function _rsRenderInspector() {
  const host = document.getElementById('lvStudioInspector');
  if (!host) return;
  const code = _rsActiveCode();
  const b = _rsGetBucket(code);
  const pv = b?.preview;
  const sel = lvStudioState.selectedItem;
  if (!pv || !sel) {
    host.classList.add('hidden');
    return;
  }
  host.classList.remove('hidden');

  if (sel.kind === 'pole') {
    const p = pv.tree?.pole_map?.[sel.so_cot] || (pv.tree?.poles_detail || []).find(x => x.so_cot === sel.so_cot);
    if (!p) { host.classList.add('hidden'); return; }
    const ov = b.draftOv;
    const custs = (pv.customers_by_pole || {})[p.so_cot] || [];
    const curFds = (ov.pole_feeders && ov.pole_feeders[p.so_cot])
      ? String(ov.pole_feeders[p.so_cot]).split(',').map(s => s.trim().toUpperCase()).filter(Boolean)
      : (Array.isArray(p.shared_feeders) && p.shared_feeders.length ? p.shared_feeders : [p.feeder].filter(Boolean));
    const nearbyOverlap = (pv.overlap_clusters || []).find(cl => (cl.poles || []).includes(p.so_cot));
    const mergeOpts = nearbyOverlap ? (nearbyOverlap.poles || []).filter(x => x !== p.so_cot) : [];
    const unmatched = pv.unmatched_customers || [];

    host.innerHTML = `
      <div class="flex items-start justify-between border-b pb-1.5 mb-2 gap-2">
        <div>
          <div class="font-extrabold text-[#164397] text-sm">📌 Cột ${_rsEsc(p.so_cot)}</div>
          <div class="text-[10px] text-slate-600">Lộ ${_rsEsc(curFds.join('+') || '?')} • Hạ lưu: <b>${p.subtree_kva ?? 0} kVA</b> • ΔU: <b>${p.vdrop_pct ?? 0}%</b></div>
        </div>
        <button type="button" onclick="lvStudioState.selectedItem=null; _rsRenderInspector()" class="px-1.5 py-0.5 rounded bg-slate-100 hover:bg-slate-200 font-bold cursor-pointer">✕</button>
      </div>
      <div class="space-y-2">
        <div class="flex flex-wrap gap-1">
          <button type="button" onclick="lvStudioState.cursorMode='drag_gps'; lvStudioState.dragSource={kind:'pole',so_cot:'${_rsEsc(p.so_cot)}',label:'Cột ${_rsEsc(p.so_cot)}',origLat:${Number(p.lat || 13.3)},origLon:${Number(p.lon || 109.2)}}; _rsRenderHeaderAndQueue(); _rsSyncMapCursor();" class="px-2 py-1 rounded bg-sky-100 hover:bg-sky-200 text-[#164397] font-bold text-[11px] cursor-pointer">📍 Dịch GPS</button>
          <button type="button" onclick="_rsMutateDraft('Đặt cột gốc ${_rsEsc(p.so_cot)}', ov => { ov.root_pole='${_rsEsc(p.so_cot)}'; })" class="px-2 py-1 rounded bg-emerald-100 hover:bg-emerald-200 text-emerald-900 font-bold text-[11px] cursor-pointer">⚡ Đặt làm Gốc TBA</button>
          <button type="button" onclick="_rsMutateDraft('Xóa cột ${_rsEsc(p.so_cot)}', ov => { if(!ov.deleted_poles.includes('${_rsEsc(p.so_cot)}')) ov.deleted_poles.push('${_rsEsc(p.so_cot)}'); })" class="px-2 py-1 rounded bg-rose-100 hover:bg-rose-200 text-rose-900 font-bold text-[11px] cursor-pointer">🗑️ Xóa cột</button>
        </div>
        <div class="bg-slate-50 border border-slate-200 rounded-lg p-2">
          <div class="font-bold text-[11px] text-slate-700 mb-1">Chủ quyền Lộ (nhiều lộ nếu đi chung):</div>
          <div class="flex flex-wrap gap-2">
            ${['A', 'B', 'C', 'D', 'TBA_TU'].map(fd => `<label class="inline-flex items-center gap-1 cursor-pointer"><input type="checkbox" class="rsPoleFdChk" value="${fd}" ${curFds.includes(fd) ? 'checked' : ''}> ${fd}</label>`).join('')}
            <button type="button" onclick="rsApplyInspectorPoleFeeders('${_rsEsc(p.so_cot)}')" class="ml-auto px-2 py-0.5 rounded bg-[#164397] text-white font-bold text-[10px] cursor-pointer">Áp Lộ</button>
          </div>
        </div>
        ${mergeOpts.length ? `<div class="bg-purple-50 border border-purple-200 rounded-lg p-2 flex items-center justify-between gap-2">
          <span class="text-[11px] font-bold text-purple-900">🪆 Trùng GPS &lt;2m với ${_rsEsc(mergeOpts.join(', '))}</span>
          <button type="button" onclick="_rsMutateDraft('Gộp ${_rsEsc(p.so_cot)} -> ${_rsEsc(mergeOpts[0])}', ov => { ov.merged_poles['${_rsEsc(p.so_cot)}']='${_rsEsc(mergeOpts[0])}'; })" class="px-2 py-0.5 rounded bg-purple-700 text-white font-bold text-[10px] cursor-pointer">Gộp vào ${_rsEsc(mergeOpts[0])}</button>
        </div>` : ''}
        ${unmatched.length ? `<div class="bg-amber-50 border border-amber-200 rounded-lg p-2 space-y-1">
          <div class="font-bold text-[11px] text-amber-950">Gắn ${unmatched.length} KH chưa khớp về cột này:</div>
          <select id="rsUnmatchedSel" class="w-full px-1.5 py-1 border rounded text-[11px] bg-white">
            <option value="__ALL__">📌 Gắn toàn bộ (${unmatched.length} KH) vào ${_rsEsc(p.so_cot)}</option>
            ${unmatched.map(u => `<option value="${_rsEsc(u.ma_ddo)}">${_rsEsc(u.so_cot_cmis || '?')} — ${_rsEsc(u.ten_khang || u.ma_ddo)}</option>`).join('')}
          </select>
          <button type="button" onclick="rsRemapUnmatchedToPole('${_rsEsc(p.so_cot)}')" class="px-2 py-0.5 rounded bg-amber-600 text-white font-bold text-[10px] cursor-pointer">Gắn KH vào ${_rsEsc(p.so_cot)}</button>
        </div>` : ''}
        <div class="text-[11px]">
          <div class="font-bold text-slate-700 mb-0.5">Khách hàng tại cột (${custs.length}):</div>
          ${custs.length ? `<div class="max-h-28 overflow-y-auto border rounded p-1 space-y-0.5 bg-white">${custs.map((cu, i) => `<div class="text-[10px] truncate">${i + 1}. ${_rsEsc(cu.ten_khang || cu.ma_ddo)} (${cu.so_pha}P)</div>`).join('')}</div>` : '<div class="text-slate-400 italic text-[10px]">Không có KH đấu tại cột.</div>'}
        </div>
      </div>`;
    return;
  }

  if (sel.kind === 'span') {
    const e = sel.edge;
    const curW = e.wire_type || 'ABC70';
    const edges = pv.tree?.edges || [];
    const ds = typeof _getLvSubtreeSpans === 'function' ? _getLvSubtreeSpans(edges, e.from, e.to, '') : [{ from: e.from, to: e.to }];
    const isOpen = Boolean(e.is_open_switch);
    host.innerHTML = `
      <div class="flex items-start justify-between border-b pb-1.5 mb-2 gap-2">
        <div>
          <div class="font-extrabold text-[#164397] text-sm">🧵 Khoảng ${_rsEsc(e.from)} → ${_rsEsc(e.to)}</div>
          <div class="text-[10px] text-slate-600">Lộ ${_rsEsc(e.feeder || '?')} • Dài <b>${Math.round(e.length_m || 0)}m</b> • Dây <b>${_rsEsc(curW)}</b> (${_rsEsc(e.wire_source || 'BM2')})</div>
        </div>
        <button type="button" onclick="lvStudioState.selectedItem=null; _rsRenderInspector()" class="px-1.5 py-0.5 rounded bg-slate-100 hover:bg-slate-200 font-bold cursor-pointer">✕</button>
      </div>
      <div class="space-y-2">
        <div>
          <label class="font-bold text-[11px] text-slate-700">Đổi tiết diện dây dẫn:</label>
          <select id="rsSpanWireSel" class="w-full mt-0.5 px-2 py-1 border rounded text-xs bg-white">
            ${LV_STUDIO_WIRE_OPTS.map(w => `<option value="${w}" ${w === curW ? 'selected' : ''}>${w === 'AUTO' ? '♻️ Tự động (BM2/ΔU)' : w}</option>`).join('')}
          </select>
          <div class="flex flex-wrap gap-1.5 mt-1.5">
            <button type="button" onclick="rsApplySpanWire('${_rsEsc(e.from)}','${_rsEsc(e.to)}', false)" class="px-2 py-1 rounded bg-[#164397] text-white font-bold text-[11px] cursor-pointer">Áp 1 khoảng</button>
            ${ds.length > 1 ? `<button type="button" onclick="rsApplySpanWire('${_rsEsc(e.from)}','${_rsEsc(e.to)}', true)" class="px-2 py-1 rounded bg-emerald-600 text-white font-bold text-[11px] cursor-pointer">Áp cả nhánh (${ds.length})</button>` : ''}
          </div>
        </div>
        <div class="pt-1.5 border-t flex flex-wrap gap-1.5">
          <button type="button" onclick="_rsMutateDraft('${isOpen ? 'Gỡ' : 'Đặt'} Điểm mở NO ${_rsEsc(e.from)}↔${_rsEsc(e.to)}', ov => { const idx = ov.open_switches.findIndex(p => _rsPairEq(p, ['${_rsEsc(e.from)}','${_rsEsc(e.to)}'])); if(idx>=0) ov.open_switches.splice(idx,1); else ov.open_switches.push(['${_rsEsc(e.from)}','${_rsEsc(e.to)}']); })" class="px-2 py-1 rounded bg-slate-800 text-white font-bold text-[11px] cursor-pointer">${isOpen ? '🔗 Đóng lại (bỏ NO)' : '✂️ Đặt Điểm mở (NO)'}</button>
          <button type="button" onclick="_rsMutateDraft('Xóa cạnh ${_rsEsc(e.from)}↔${_rsEsc(e.to)}', ov => { if(!ov.remove_edges.some(p => _rsPairEq(p, ['${_rsEsc(e.from)}','${_rsEsc(e.to)}']))) ov.remove_edges.push(['${_rsEsc(e.from)}','${_rsEsc(e.to)}']); })" class="px-2 py-1 rounded bg-rose-600 text-white font-bold text-[11px] cursor-pointer">🗑️ Xóa cạnh sai</button>
        </div>
      </div>`;
    return;
  }

  if (sel.kind === 'tba') {
    const ov = b.draftOv;
    const fds = (pv.tree?.feeders || []).filter(f => f.feeder && f.feeder !== 'TBA_TU');
    const pmMode = ov.phase_mode_override || 'auto';
    host.innerHTML = `
      <div class="flex items-start justify-between border-b pb-1.5 mb-2 gap-2">
        <div class="font-extrabold text-[#164397] text-sm">⚡ TBA ${_rsEsc(pv.station?.ten_tba)}</div>
        <button type="button" onclick="lvStudioState.selectedItem=null; _rsRenderInspector()" class="px-1.5 py-0.5 rounded bg-slate-100 font-bold cursor-pointer">✕</button>
      </div>
      <div class="space-y-2 text-[11px]">
        <div>
          <label class="font-bold text-slate-700">Chế độ Pha MBA (khóa khi mất dòng CT Doxa2):</label>
          <select onchange="_rsMutateDraft('Đổi chế độ pha '+this.value, ov => { ov.phase_mode_override = this.value; })" class="w-full mt-0.5 px-2 py-1 border rounded bg-white">
            <option value="auto" ${pmMode === 'auto' ? 'selected' : ''}>Tự động (theo dòng đo 30d)</option>
            <option value="3p" ${pmMode === '3p' ? 'selected' : ''}>Khóa 3 Pha 4 dây (400V)</option>
            <option value="1p" ${pmMode === '1p' ? 'selected' : ''}>Khóa 1 Pha 2 dây (230V)</option>
          </select>
        </div>
        <div class="space-y-1">
          <div class="font-bold text-slate-700">Ép cỡ dây toàn Lộ (bền vững khi F5):</div>
          ${fds.map(f => {
            const curFw = (ov.feeder_wire_overrides && ov.feeder_wire_overrides[f.feeder]) || f.wire_type || 'AUTO';
            return `<div class="flex items-center justify-between gap-2">
              <span class="font-bold">Lộ ${_rsEsc(f.feeder)}</span>
              <select onchange="_rsMutateDraft('Ép dây Lộ ${_rsEsc(f.feeder)} -> '+this.value, ov => { if(this.value==='AUTO') delete ov.feeder_wire_overrides['${_rsEsc(f.feeder)}']; else ov.feeder_wire_overrides['${_rsEsc(f.feeder)}']=this.value; })" class="px-1.5 py-0.5 border rounded bg-white">
                ${LV_STUDIO_WIRE_OPTS.map(w => `<option value="${w}" ${w === curFw ? 'selected' : ''}>${w}</option>`).join('')}
              </select>
            </div>`;
          }).join('')}
        </div>
      </div>`;
  }
}

function rsApplyInspectorPoleFeeders(soCot) {
  const checked = Array.from(document.querySelectorAll('.rsPoleFdChk:checked')).map(el => el.value);
  if (!checked.length) return alert('Chọn ít nhất 1 lộ.');
  _rsMutateDraft(`Đổi Lộ ${soCot} -> ${checked.join(',')}`, ov => {
    ov.pole_feeders[soCot] = checked.join(',');
  });
}

function rsRemapUnmatchedToPole(soCot) {
  const val = document.getElementById('rsUnmatchedSel')?.value;
  const pv = _rsGetBucket(_rsActiveCode())?.preview;
  if (!val || !pv) return;
  const ddos = val === '__ALL__' ? (pv.unmatched_customers || []).map(u => u.ma_ddo) : [val];
  if (!ddos.length) return;
  _rsMutateDraft(`Gắn ${ddos.length} KH -> ${soCot}`, ov => {
    ddos.forEach(d => { ov.customer_pole_map[d] = soCot; });
  });
}

function rsApplySpanWire(poleFrom, poleTo, subtree = false) {
  const wireType = document.getElementById('rsSpanWireSel')?.value || 'ABC70';
  const pv = _rsGetBucket(_rsActiveCode())?.preview;
  const spans = subtree && typeof _getLvSubtreeSpans === 'function'
    ? _getLvSubtreeSpans(pv?.tree?.edges || [], poleFrom, poleTo, '')
    : [{ from: poleFrom, to: poleTo }];
  _rsMutateDraft(`Đổi dây ${wireType} (${spans.length} khoảng)`, (ov, spList) => {
    spans.forEach(sp => _rsUpsertSpanInDraft(spList, sp.from, sp.to, wireType));
  });
}

/* ---------------- RIGHT PANE: BINDING / SLD TREE / UNMATCHED / OBS / REVISIONS ---------------- */

function _rsRenderRightPane() {
  const host = document.getElementById('lvStudioRightPane');
  if (!host) return;
  const code = _rsActiveCode();
  const b = _rsGetBucket(code);
  const pv = b?.preview;

  // Case 1: Revisions History panel
  if (lvStudioState.showRevisions && code) {
    const revs = lvStudioState.revisions || [];
    host.innerHTML = `
      <div class="p-3 border-b bg-slate-50 flex items-center justify-between">
        <span class="font-extrabold text-xs text-[#164397]">📜 Lịch sử Revision &amp; Rollback — ${_rsEsc(code)}</span>
        <button type="button" onclick="toggleLvStudioRevisions()" class="px-2 py-0.5 rounded bg-white border text-xs font-bold cursor-pointer">← Quay lại</button>
      </div>
      <div class="flex-1 overflow-y-auto p-3 space-y-2 text-xs">
        ${revs.length ? revs.map(r => `<div class="border rounded-xl p-2.5 bg-white flex items-center justify-between gap-2">
          <div>
            <div class="font-bold text-slate-900">Version ${r.version} <span class="text-[10px] text-slate-500">(${_rsEsc(r.created_at)})</span></div>
            <div class="text-[11px] text-slate-600">${_rsEsc(r.note || 'Không có ghi chú')} • Bởi ${_rsEsc(r.author)}</div>
          </div>
          <button type="button" onclick="rollbackLvStudioRevision(${r.rev_id})" class="px-2.5 py-1 rounded-lg bg-amber-600 hover:bg-amber-700 text-white font-bold text-[11px] cursor-pointer">Khôi phục</button>
        </div>`).join('') : '<div class="text-center text-slate-400 py-8">Chưa có Revision nào được Commit.</div>'}
      </div>`;
    return;
  }

  // Case 2: Station missing ma_diem_do OR 0 poles -> Binding Card
  if (lvStudioState.pendingBindRow || (pv && (!pv.tree?.poles_detail || pv.tree.poles_detail.length === 0))) {
    const row = lvStudioState.pendingBindRow || pv?.station || {};
    const subs = lvStudioState.tthtSubstations || [];
    const q = _rsEsc((row.ten_tba || '').split('(')[0].trim());
    host.innerHTML = `
      <div class="p-4 space-y-3 overflow-y-auto text-xs">
        <div class="rounded-xl border-2 border-amber-400 bg-amber-50 p-3 space-y-1.5">
          <div class="font-extrabold text-amber-950 text-sm">🔗 Ánh xạ Trạm Thiếu Dữ Liệu TTHT</div>
          <div>Trạm: <b>${_rsEsc(row.ten_tba || code)}</b> • XT: <b>${_rsEsc(row.xt || '—')}</b> • Mã ĐĐ: <b class="font-mono">${_rsEsc(code || 'TRỐNG')}</b></div>
          ${!code ? `<div><label class="font-bold">Nhập Mã Điểm Đo (PC08EE...):</label><input id="rsBindMaDiemDoInp" type="text" placeholder="PC08EE..." class="mt-1 w-full px-2 py-1 border rounded bg-white"></div>` : ''}
          <div class="text-[11px] text-amber-900">Chọn trạm nguồn trong danh sách <b>ttht_all_substations</b> bên dưới để ánh xạ vĩnh viễn + đồng bộ cột anh em (không cần VPN khi đã có sẵn trên DB).</div>
        </div>
        <input id="rsTthtSubSearch" type="text" value="${q}" oninput="rsFilterTthtSubList()" placeholder="🔍 Lọc tên / mã TTHT..." class="w-full px-2.5 py-1.5 border rounded-lg bg-white text-xs">
        <div id="rsTthtSubList" class="space-y-1.5 max-h-[420px] overflow-y-auto">${_rsBuildTthtSubRowsHtml(subs, q)}</div>
      </div>`;
    if (!subs.length) _rsLoadTthtSubstations().then(() => _rsRenderRightPane());
    return;
  }

  if (!pv) {
    host.innerHTML = '<div class="p-6 text-center text-xs text-slate-400">⏳ Đang tải phân tích sơ đồ trạm...</div>';
    return;
  }

  const mb = pv.metrics_before || {}, ma = pv.metrics_after || {}, dt = pv.delta || {};
  const g = pv.guards || { ok: true, errors: [] };
  const savedDraft = code && b?.stack?.length === 0 ? _rsReadLocalDraft(code) : null;
  const fbFailed = lvStudioState.lastCommitResult && lvStudioState.lastCommitResult.synced_firebase === false;
  const fmtChg = (a, b2, unit) => (a !== undefined && b2 !== undefined && a !== b2) ? `${a}${unit} → <b>${b2}${unit}</b>` : `<b>${b2 ?? a ?? 0}${unit}</b>`;
  const diagItems = pv.diagnostic_items || [];
  const activeIssuesCount = diagItems.filter(it => !it.dismissed).length;

  const summaryHtml = `
    <div class="px-3 py-2 bg-slate-50 border-b border-slate-200 space-y-1.5 shrink-0">
      <div class="flex flex-wrap items-center justify-between gap-2 text-[11px]">
        <div class="flex flex-wrap items-center gap-x-3 gap-y-1 text-slate-700">
          <span>📉 ΔU Max: ${fmtChg(mb.vdrop_max_pct, ma.vdrop_max_pct, '%')}</span>
          <span>⚡ Tổn thất: ${fmtChg(mb.loss_kw, ma.loss_kw, ' kW')}</span>
          <span>🔌 Cô lập: <b class="${(ma.island_poles_cnt || 0) > 0 ? 'text-rose-700' : 'text-emerald-700'}">${ma.island_poles_cnt ?? 0} cột (${ma.disconnected_kva ?? 0} kVA)</b></span>
        </div>
        <span class="px-2 py-0.5 rounded-full font-bold text-[10px] ${g.ok ? 'bg-emerald-100 text-emerald-900 border border-emerald-300' : 'bg-rose-100 text-rose-900 border border-rose-400'}">${g.ok ? '✅ Sẵn sàng lưu' : '🛑 Chưa đạt điều kiện lưu'}</span>
      </div>
      ${!g.ok && g.errors?.length ? `<div class="px-2.5 py-1.5 rounded-lg bg-rose-50 border border-rose-300 text-[11px] text-rose-900 font-semibold">🛑 ${_rsEsc(g.errors.join(' • '))}</div>` : ''}
      ${fbFailed ? `<div class="px-2.5 py-1.5 rounded-lg bg-amber-50 border border-amber-400 text-[11px] text-amber-950 flex items-center justify-between gap-2"><span>⚠️ SQLite đã lưu nhưng đồng bộ Firebase thất bại!</span><button type="button" onclick="resyncLvStudioFirebase()" class="px-2 py-0.5 rounded bg-amber-600 text-white font-bold cursor-pointer">☁️ Đẩy lại</button></div>` : ''}
      ${savedDraft ? `<div class="px-2.5 py-1.5 rounded-lg bg-sky-50 border border-sky-300 text-[11px] text-sky-900 flex items-center justify-between gap-2"><span>💾 Còn bản nháp chưa lưu trên máy (${new Date(savedDraft.ts).toLocaleString('vi-VN')})</span><div class="flex gap-1"><button type="button" onclick="restoreLvStudioLocalDraft('${_rsEsc(code)}')" class="px-2 py-0.5 rounded bg-[#164397] text-white font-bold cursor-pointer">Khôi phục</button><button type="button" onclick="dismissLvStudioLocalDraft('${_rsEsc(code)}')" class="px-2 py-0.5 rounded bg-white border border-slate-300 text-slate-700 font-semibold cursor-pointer">Bỏ qua</button></div></div>` : ''}
    </div>`;

  const tabs = [
    { key: 'issues', lbl: `🔧 Việc cần sửa (${activeIssuesCount})` },
    { key: 'sld', lbl: `🌿 Cây Sơ đồ` },
    { key: 'obs', lbl: `📉 Soi ΔU (${(pv.vdrop_obs_points || []).length})` },
    { key: 'unmatched', lbl: `👥 KH Lệch cột (${(pv.unmatched_customers || []).length})` },
    { key: 'transfer', lbl: `🌐 Liên trạm` },
  ];
  const hdrTabs = `<div class="px-3 py-1.5 border-b border-slate-200 bg-white flex flex-wrap items-center gap-1.5 shrink-0">${tabs.map(t => {
    const on = lvStudioState.rightTab === t.key;
    const badgeAlert = t.key === 'issues' && activeIssuesCount > 0 && !on ? 'border-rose-300 bg-rose-50 text-rose-900' : 'bg-slate-50 border-slate-200 text-slate-700 hover:bg-slate-100';
    return `<button type="button" onclick="rsSetRightTab('${t.key}')" class="px-2.5 py-1 rounded-lg text-[11px] font-bold cursor-pointer border ${on ? 'bg-[#164397] text-white border-[#164397] shadow-sm' : badgeAlert}">${t.lbl}</button>`;
  }).join('')}</div>`;

  let bodyHtml = '';
  if (lvStudioState.rightTab === 'issues') {
    bodyHtml = _rsBuildIssuesTabHtml(pv);
  } else if (lvStudioState.rightTab === 'sld') {
    bodyHtml = _rsBuildSldTreeHtml(pv);
  } else if (lvStudioState.rightTab === 'unmatched') {
    const list = pv.unmatched_customers || [];
    const pm = pv.tree?.pole_map || {};
    const poleOpts = Object.keys(pm).sort().map(sc => `<option value="${_rsEsc(sc)}">${_rsEsc(sc)}</option>`).join('');
    bodyHtml = list.length ? `<div class="p-3 space-y-2 text-xs">
      <div class="text-[11px] text-slate-600">Các hộ dùng điện CMIS dưới đây chưa khớp tên cột trên bản đồ TTHT — chọn cột đích và bấm <b>Gắn</b>:</div>
      ${list.map(u => `<div class="border rounded-lg p-2 bg-slate-50 flex flex-wrap items-center justify-between gap-2">
        <div>
          <div class="font-bold text-slate-900">${_rsEsc(u.ten_khang || u.ma_ddo)} <span class="text-rose-700 font-mono">(${_rsEsc(u.so_cot_cmis || 'Trống')})</span></div>
          <div class="text-[10px] text-slate-500">${_rsEsc(u.ma_ddo)} • ${u.so_pha}P${u.suggested_poles?.length ? ` • Gợi ý: ${u.suggested_poles.map(_rsEsc).join(', ')}` : ''}</div>
        </div>
        <div class="flex items-center gap-1">
          <select id="rsUmSel_${_rsEsc(u.ma_ddo)}" class="px-1.5 py-1 border rounded bg-white text-[11px]">
            ${u.suggested_poles?.length ? u.suggested_poles.map(sp => `<option value="${_rsEsc(sp)}">⭐ ${_rsEsc(sp)}</option>`).join('') : ''}
            ${poleOpts}
          </select>
          <button type="button" onclick="_rsMutateDraft('Gắn KH ${_rsEsc(u.ma_ddo)}', ov => { const v=document.getElementById('rsUmSel_${_rsEsc(u.ma_ddo)}')?.value; if(v) ov.customer_pole_map['${_rsEsc(u.ma_ddo)}']=v; })" class="px-2 py-1 rounded bg-[#164397] text-white font-bold text-[11px] cursor-pointer">Gắn</button>
        </div>
      </div>`).join('')}
    </div>` : '<div class="p-6 text-center text-xs text-emerald-700 font-bold">✅ 100% khách hàng CMIS đã khớp đúng cột trên sơ đồ.</div>';
  } else if (lvStudioState.rightTab === 'obs') {
    const obs = (pv.vdrop_obs_points || []).slice().sort((a, b2) => Math.abs(b2.diff_pct || 0) - Math.abs(a.diff_pct || 0));
    bodyHtml = obs.length ? `<div class="p-3 overflow-x-auto"><table class="w-full text-[11px] border-collapse">
      <thead><tr class="bg-slate-100 text-left"><th class="p-1.5">Cột</th><th class="p-1.5">Lộ</th><th class="p-1.5">Cấp</th><th class="p-1.5">Đo Doxa2</th><th class="p-1.5">Tính BFS</th><th class="p-1.5">Lệch</th></tr></thead>
      <tbody>${obs.map(o => `<tr onclick="rsSelectAndZoomPole('${_rsEsc(o.so_cot)}')" class="border-b hover:bg-sky-50 cursor-pointer">
        <td class="p-1.5 font-bold text-[#164397]">${_rsEsc(o.so_cot)}</td>
        <td class="p-1.5">${_rsEsc(o.feeder)}</td>
        <td class="p-1.5">Cấp ${o.depth ?? 1}</td>
        <td class="p-1.5 font-semibold">${o.obs_pct}%</td>
        <td class="p-1.5 font-semibold">${o.bfs_pct ?? o.calc_pct ?? 0}%</td>
        <td class="p-1.5 font-extrabold ${Math.abs(o.diff_pct || 0) >= 2.5 ? 'text-rose-700' : 'text-emerald-700'}">${o.diff_pct > 0 ? '+' : ''}${o.diff_pct}%</td>
      </tr>`).join('')}</tbody>
    </table></div>` : '<div class="p-6 text-center text-xs text-slate-400">Chưa có điểm đo xa ΔU Doxa2 cho trạm này.</div>';
  } else if (lvStudioState.rightTab === 'transfer') {
    const ti = pv.transfer_impact;
    bodyHtml = ti ? `<div class="p-3 space-y-2 text-xs">
      <div class="font-bold text-[#164397]">🌐 Tác động phương án San tải với bản sửa hiện tại (${ti.neighbors_cnt} trạm lân cận):</div>
      ${(ti.all_scenarios || []).map(sc => `<div class="border rounded-xl p-2 bg-slate-50">
        <div class="font-bold">#${sc.rank} (${(sc.cuts || []).map(c => c.so_cot).join('+')}) — ${_rsEsc(sc.priority_label)}</div>
        <div class="text-[11px] text-slate-700">Chuyển: <b>${sc.transfer_kva} kVA</b> • Trạm A còn: <b>${sc.a_after_pct}%</b> • Tiết kiệm: <b>${sc.loss_saved_kw} kW</b></div>
      </div>`).join('') || '<div class="text-slate-500">Không tìm thấy kịch bản san tải phù hợp trong bán kính.</div>'}
    </div>` : '<div class="p-6 text-center text-xs text-slate-400">⏳ Đang tính tác động liên trạm...</div>';
  }

  host.innerHTML = `${summaryHtml}${hdrTabs}<div class="flex-1 overflow-y-auto">${bodyHtml}</div>`;
}

function _rsBuildIssuesTabHtml(pv) {
  const items = (pv.diagnostic_items || []).slice();
  if (!items.length) {
    return `<div class="p-6 text-center space-y-3">
      <div class="inline-flex items-center justify-center w-12 h-12 rounded-full bg-emerald-100 text-2xl">✅</div>
      <div class="font-extrabold text-sm text-emerald-900">Sơ đồ trạm đã chuẩn!</div>
      <div class="text-xs text-slate-600 max-w-sm mx-auto">Không phát hiện cột đứt mạch, trùng tọa độ GPS, lệch sụt áp đo xa hay khách hàng gắn sai cột trên trạm này.</div>
      <button type="button" onclick="rsSetRightTab('sld')" class="px-3 py-1.5 rounded-lg bg-[#164397] text-white text-xs font-bold cursor-pointer">Xem Sơ đồ Cây →</button>
    </div>`;
  }
  const sevRank = s => (s === 'error' ? 0 : (s === 'warning' ? 1 : 2));
  items.sort((a, b) => (Number(Boolean(a.dismissed)) - Number(Boolean(b.dismissed))) || (sevRank(a.severity) - sevRank(b.severity)));

  const sevMeta = s => {
    if (s === 'error') return { icon: '🔴', label: 'Nghiêm trọng', card: 'border-rose-300 bg-rose-50/70', tag: 'bg-rose-100 text-rose-900 border-rose-300' };
    if (s === 'warning') return { icon: '🟠', label: 'Cần kiểm tra', card: 'border-amber-300 bg-amber-50/70', tag: 'bg-amber-100 text-amber-900 border-amber-300' };
    return { icon: '🔵', label: 'Lưu ý', card: 'border-sky-300 bg-sky-50/70', tag: 'bg-sky-100 text-sky-900 border-sky-300' };
  };

  return `<div class="p-3 space-y-2.5">${items.map((it, idx) => {
    const m = sevMeta(it.severity);
    const isSel = it.id === lvStudioState.selectedDiagId;
    const ring = isSel ? 'ring-2 ring-[#164397] shadow-md' : 'shadow-sm';
    const dim = it.dismissed ? 'opacity-55' : '';
    const acts = (it.actions || []).map((a, ai) =>
      `<button type="button" onclick="rsRunDiagnosticAction('${_rsEsc(it.id)}', ${ai})" class="px-2.5 py-1 rounded-lg bg-[#164397] hover:bg-[#103274] text-white text-[11px] font-bold cursor-pointer">${_rsEsc(a.label || a.type)}</button>`
    ).join('');
    const dismissBtn = (it.dismissible && !it.dismissed)
      ? `<button type="button" onclick="rsRunDiagnosticAction('${_rsEsc(it.id)}', -1)" class="px-2 py-1 rounded-lg bg-white hover:bg-slate-100 border border-slate-300 text-slate-700 text-[11px] font-semibold cursor-pointer">✓ Đúng thực tế (Bỏ qua)</button>`
      : '';

    return `<div class="rounded-xl border p-3 transition ${m.card} ${ring} ${dim}">
      <div class="flex items-start justify-between gap-2">
        <div class="space-y-1 min-w-0">
          <div class="flex flex-wrap items-center gap-1.5">
            <span class="px-1.5 py-0.5 rounded-md border text-[10px] font-extrabold ${m.tag}">${m.icon} #${idx + 1} • ${m.label}</span>
            ${it.dismissed ? '<span class="text-[10px] font-bold text-slate-500">(Đã bỏ qua)</span>' : ''}
          </div>
          <div class="font-extrabold text-xs text-slate-900 leading-snug">${_rsEsc(it.title)}</div>
          <div class="text-[11px] text-slate-700 leading-relaxed">${_rsEsc(it.diagnosis_hint || '')}</div>
        </div>
      </div>
      <div class="mt-2.5 pt-2 border-t border-slate-200/70 flex flex-wrap items-center gap-1.5">
        <button type="button" onclick="rsFocusDiagnostic('${_rsEsc(it.id)}', true)" class="px-2 py-1 rounded-lg bg-white hover:bg-sky-50 border border-slate-300 text-[#164397] text-[11px] font-bold cursor-pointer">🎯 Soi vị trí</button>
        ${acts}
        ${dismissBtn}
      </div>
    </div>`;
  }).join('')}</div>`;
}

function _rsBuildTthtSubRowsHtml(subs, query) {
  const qn = String(query || '').toLowerCase();
  const filtered = (subs || []).filter(s => !qn || `${s.ttht_ma_tram} ${s.ttht_ten_tram} ${s.xuattuyen} ${s.matched_ma_diem_do || ''}`.toLowerCase().includes(qn)).slice(0, 60);
  return filtered.map(s => `<div class="border rounded-lg p-2 bg-white flex items-center justify-between gap-2">
    <div>
      <div class="font-bold text-slate-900">${_rsEsc(s.ttht_ten_tram || s.ttht_ma_tram)} <span class="text-[10px] font-mono text-slate-500">(${_rsEsc(s.ttht_ma_tram)})</span></div>
      <div class="text-[10px] text-slate-600">XT: ${_rsEsc(s.xuattuyen || '—')} • ${s.matched_ma_diem_do ? `Đã ghép: ${_rsEsc(s.matched_ma_diem_do)}` : '<span class="text-rose-700 font-bold">Chưa ghép ĐĐ</span>'}</div>
    </div>
    <button type="button" onclick="rsBindMissingStation('${_rsEsc(s.ttht_ma_tram)}')" class="px-2.5 py-1 rounded bg-[#164397] text-white font-bold text-[11px] cursor-pointer">Ghép</button>
  </div>`).join('') || '<div class="text-center text-slate-400 py-4">Không tìm thấy trạm TTHT phù hợp.</div>';
}

function rsFilterTthtSubList() {
  const box = document.getElementById('rsTthtSubList');
  const q = document.getElementById('rsTthtSubSearch')?.value || '';
  if (box) box.innerHTML = _rsBuildTthtSubRowsHtml(lvStudioState.tthtSubstations || [], q);
}

function _rsBuildSldTreeHtml(pv) {
  const t = pv.tree || {};
  const poles = t.poles_detail || [];
  if (!poles.length) return '<div class="p-4 text-xs text-slate-500">Chưa có cột hạ thế.</div>';
  const byFd = {}, chMap = {}, edgeByTo = {};
  const belongs = (p, fd) => (Array.isArray(p.shared_feeders) && p.shared_feeders.length >= 2) ? p.shared_feeders.includes(fd) : p.feeder === fd;
  poles.forEach(p => {
    const fds = (Array.isArray(p.shared_feeders) && p.shared_feeders.length >= 2) ? p.shared_feeders : [p.feeder];
    fds.forEach(fd => { if (fd) (byFd[fd] = byFd[fd] || []).push(p); });
    if (p.parent) (chMap[p.parent] = chMap[p.parent] || []).push(p);
  });
  (t.edges || []).forEach(e => { if (!e.is_tie && !e.is_open_switch && e.to) edgeByTo[e.to] = e; });
  const selPole = lvStudioState.selectedItem?.kind === 'pole' ? lvStudioState.selectedItem.so_cot : '';
  const discPoles = poles.filter(p => p.is_disconnected);
  const discBlock = discPoles.length ? `<div class="border-2 border-rose-300 rounded-xl p-2.5 bg-rose-50/70">
    <div class="font-extrabold text-xs text-rose-900 mb-1.5 flex items-center justify-between">
      <span>🔴 Cột đứt mạch chưa nối nguồn (${discPoles.length} cột)</span>
      <span class="text-[11px]">${discPoles.reduce((s, p) => s + Number(p.local_kva || p.subtree_kva || 0), 0).toFixed(2)} kVA</span>
    </div>
    <div class="space-y-1">${discPoles.map(p => `<button type="button" onclick="rsSelectAndZoomPole('${_rsEsc(p.so_cot)}')" class="w-full text-left px-2 py-1 rounded-lg border text-[11px] flex items-center justify-between gap-1.5 cursor-pointer ${p.so_cot === selPole ? 'bg-rose-700 text-white border-rose-800' : 'bg-white border-rose-200 hover:bg-rose-100 text-rose-950'}">
      <span>🔌 <b>${_rsEsc(p.so_cot)}</b> (Lộ ${_rsEsc(p.feeder || '?')})</span>
      <span class="num font-semibold">${p.subtree_kva ?? 0} kVA</span>
    </button>`).join('')}</div>
  </div>` : '';

  const renderNode = (p, lvl, fd, vis) => {
    if (vis.has(p.so_cot)) return '';
    vis.add(p.so_cot);
    const pad = Math.min(lvl * 10, 46);
    const isSel = p.so_cot === selPole;
    const isSh = Array.isArray(p.shared_feeders) && p.shared_feeders.length >= 2;
    const ei = edgeByTo[p.so_cot];
    const cls = isSel ? 'bg-[#164397] text-white border-[#164397]' : (p.is_disconnected ? 'bg-rose-50 border-rose-300 text-rose-950' : (isSh ? 'bg-fuchsia-50 border-fuchsia-300 text-slate-900' : 'bg-slate-50 border-slate-200 hover:bg-sky-50 text-slate-800'));
    const kids = (chMap[p.so_cot] || []).filter(k => belongs(k, fd) && !vis.has(k.so_cot));
    return `<div style="margin-left:${pad}px" class="my-1">
      <button type="button" onclick="rsSelectAndZoomPole('${_rsEsc(p.so_cot)}')" class="w-full text-left px-2 py-1 rounded-lg border text-[11px] flex items-center justify-between gap-1.5 cursor-pointer ${cls}">
        <span class="min-w-0 truncate">${lvl > 0 ? '└─ ' : '⚡ '}<b>${_rsEsc(p.so_cot)}</b>${isSh ? ` <span class="text-[9px] px-1 rounded bg-fuchsia-200 text-fuchsia-950">${_rsEsc(p.shared_feeders.join('+'))}</span>` : ''}${ei?.wire_type ? ` <span class="text-[9px] px-1 rounded bg-white/80 text-slate-700 border">${_rsEsc(ei.wire_type)}</span>` : ''}</span>
        <span class="num font-semibold whitespace-nowrap shrink-0">${p.subtree_kva ?? 0} kVA • ΔU ${p.vdrop_pct ?? 0}%</span>
      </button>
      ${kids.map(k => renderNode(k, lvl + 1, fd, vis)).join('')}
    </div>`;
  };

  return `<div class="p-3 space-y-2.5">${discBlock}${(t.feeders || []).map(f => {
    const fPoles = (byFd[f.feeder] || []).filter(p => !p.is_disconnected);
    const roots = fPoles.filter(p => !p.parent || !fPoles.some(x => x.so_cot === p.parent));
    const vis = new Set();
    return `<div class="border border-slate-200 rounded-xl p-2.5 bg-white">
      <div class="font-bold text-xs text-[#164397] mb-1 flex items-center justify-between">
        <span>${_rsEsc(f.feeder_label || `Lộ ${f.feeder}`)} <span class="text-[10px] font-normal text-slate-500">(${_rsEsc(f.wire_type || '')})</span></span>
        <span class="text-[11px] text-slate-600">${f.allocated_kva ?? 0} kVA</span>
      </div>
      ${roots.map(r => renderNode(r, 0, f.feeder, vis)).join('')}
    </div>`;
  }).join('')}</div>`;
}

function rsSelectAndZoomPole(soCot) {
  lvStudioState.selectedItem = { kind: 'pole', so_cot: soCot };
  const pm = _rsGetBucket(_rsActiveCode())?.preview?.tree?.pole_map || {};
  const p = pm[soCot];
  if (p?.lat && p?.lon && lvStudioState.map) {
    try { lvStudioState.map.panTo([Number(p.lat), Number(p.lon)], { animate: true }); } catch (_) {}
  }
  _rsRenderInspector();
  _rsRenderStudioMap();
  _rsRenderRightPane();
}

/* ---------------- GLOBAL KEYBOARD SHORTCUTS (ESC & CTRL+Z) ---------------- */

document.addEventListener('keydown', ev => {
  if (!lvStudioState.open) return;
  if (ev.key === 'Escape') {
    if (lvStudioState.dragSource || lvStudioState.cursorMode !== 'inspect') {
      rsSetCursorMode('inspect');
    } else if (lvStudioState.selectedDiagId) {
      lvStudioState.selectedDiagId = null;
      _rsRenderRightPane();
      _rsRenderStudioMap();
    } else if (lvStudioState.selectedItem) {
      lvStudioState.selectedItem = null;
      _rsRenderInspector();
      _rsRenderStudioMap();
    }
  } else if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'z') {
    const tag = (ev.target?.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea') return;
    ev.preventDefault();
    undoLvStudioDraft();
  }
});
