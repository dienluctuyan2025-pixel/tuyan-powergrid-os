/* Tab 11: Quy hoạch & Thẩm định Đầu tư Xây dựng (ĐTXD) Lưới Hạ Áp 0.4kV */
(function () {
  const invState = {
    screening: null,
    filterType: 'needs',
    xtFilter: '',
    searchText: '',
    selectedCode: null,
    evalData: null,
    activeOptType: null,
    mapMode: 'option',
    map: null,
    mapLayers: null,
    legendCtrl: null,
    chartVdrop: null,
    chartCf: null,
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
      const xtSel = document.getElementById('invXtFilter');
      if (xtSel) {
        const xts = [...new Set((invState.screening.stations || []).map(s => s.xt).filter(Boolean))].sort();
        xtSel.innerHTML = '<option value="">Tất cả Xuất tuyến 22kV</option>' + xts.map(x => `<option value="${_esc(x)}">${_esc(x)}</option>`).join('');
      }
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

  window.onInvXtFilter = function (val) {
    invState.xtFilter = String(val || '').trim();
    renderInvScreening();
  };

  window.setInvMapMode = function (mode) {
    invState.mapMode = mode === 'heatmap' ? 'heatmap' : 'option';
    document.querySelectorAll('[data-invmapmode]').forEach(btn => {
      const act = btn.dataset.invmapmode === invState.mapMode;
      btn.className = `px-2 py-1 rounded-md text-[10px] font-bold cursor-pointer ${act ? 'bg-[#164397] text-white' : 'bg-slate-100 text-slate-700'}`;
    });
    renderInvMap();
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

    const pfEl = document.getElementById('invPortfolioBanner');
    const pf = invState.screening?.portfolio_summary;
    if (pfEl && pf) {
      const actPills = (pf.by_action || []).map(a =>
        `<span class="px-2.5 py-1 rounded-lg bg-white border border-blue-200 text-[11px]"><b class="text-[#164397]">${_esc(a.action)}</b>: <b>${a.count}</b> TBA (~${_fmtNum(a.est_capex_tr / 1000, 2)} tỷ)</span>`
      ).join('');
      const tr = pf.tiers || {};
      pfEl.innerHTML = `<div class="flex flex-wrap items-center justify-between gap-2 mb-2">
        <div class="font-extrabold text-[#164397] text-sm">🧭 ĐỊNH HƯỚNG ĐẦU TƯ XÂY DỰNG TOÀN ĐL TUY AN (${s.needs_investment ?? 0} TBA cần xử lý • Tổng khái toán ~${_fmtNum(pf.total_est_capex_ty, 1)} tỷ đồng)</div>
        <div class="flex flex-wrap items-center gap-1.5 text-[11px]">
          <span class="px-2 py-0.5 rounded bg-rose-100 text-rose-800 font-bold">Ưu tiên 1 (Khẩn cấp 2027): ${tr.urgent_2027 ?? 0} TBA</span>
          <span class="px-2 py-0.5 rounded bg-amber-100 text-amber-800 font-bold">Ưu tiên 2 (Kế hoạch 2028): ${tr.plan_2028 ?? 0} TBA</span>
          <span class="px-2 py-0.5 rounded bg-slate-100 text-slate-700 font-semibold">Theo dõi 2029: ${tr.watch_2029 ?? 0} TBA</span>
        </div>
      </div>
      <div class="flex flex-wrap items-center gap-2">${actPills}</div>`;
    }
  }

  function renderInvScreening() {
    const tbody = document.getElementById('invScreenTbody');
    if (!tbody || !invState.screening) return;
    const q = invState.searchText;
    const f = invState.filterType;
    const list = (invState.screening.stations || []).filter(st => {
      if (invState.xtFilter && st.xt !== invState.xtFilter) return false;
      if (f === 'needs' && st.recommended_action === 'Bình thường') return false;
      if (f === 'new_tba' && !String(st.recommended_action || '').includes('Cấy')) return false;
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
      const actStr = String(st.recommended_action || '');
      const actBadge = actStr.includes('Cấy')
        ? 'bg-blue-100 text-[#164397]'
        : (actStr.includes('0 đồng') ? 'bg-teal-100 text-teal-800' : (actStr === 'Bình thường' ? 'bg-emerald-50 text-emerald-700' : 'bg-amber-100 text-amber-800'));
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

  window.selectInvStation = async function (code, whatIfOpts) {
    invState.selectedCode = code;
    if (!whatIfOpts) invState.activeOptType = null;
    renderInvScreening();
    const box = document.getElementById('invEvalDetail');
    if (box) box.innerHTML = '<div class="p-6 text-center text-slate-400">⏳ Đang chạy BFS mô phỏng Cấy trạm mới / Nâng dây / NCS & Tính NPV, B/C, IRR...</div>';
    try {
      const payload = { ma_diem_do: code };
      if (whatIfOpts?.split_pole) payload.split_pole = whatIfOpts.split_pole;
      if (whatIfOpts?.new_tba_kva) payload.new_tba_kva = Number(whatIfOpts.new_tba_kva);
      if (whatIfOpts?.reconductor_wire) payload.reconductor_wire = whatIfOpts.reconductor_wire;
      if (whatIfOpts?.load_growth_pct) payload.load_growth_pct = Number(whatIfOpts.load_growth_pct);
      const resp = await fetch('/api/investment/evaluate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      invState.evalData = await resp.json();
      if (!invState.activeOptType) {
        invState.activeOptType = invState.evalData.recommended_option_type || (invState.evalData.options?.[0]?.type ?? null);
      }
      renderInvEvaluation(whatIfOpts || {});
      renderInvMap();
      renderInvCharts();
      renderInvCashflowAndTopo();
    } catch (e) {
      if (box) box.innerHTML = `<div class="p-4 rounded-xl bg-rose-50 border border-rose-200 text-rose-700 text-xs font-semibold">Không mô phỏng được trạm ${_esc(code)}: ${_esc(e.message)}</div>`;
    }
  };

  window.selectInvOptionType = function (optType) {
    invState.activeOptType = optType;
    renderInvEvaluation(window._lastInvWhatIf || {});
    renderInvMap();
    renderInvCashflowAndTopo();
  };

  window.rerunInvWhatIf = function () {
    if (!invState.selectedCode) return;
    const opts = {
      split_pole: document.getElementById('invWiSplitPole')?.value || '',
      new_tba_kva: document.getElementById('invWiNewSdm')?.value || '',
      reconductor_wire: document.getElementById('invWiWire')?.value || 'ABC95_70',
      load_growth_pct: document.getElementById('invWiGrowth')?.value || '5',
    };
    window._lastInvWhatIf = opts;
    selectInvStation(invState.selectedCode, opts);
  };

  function renderInvEvaluation(whatIfOpts = {}) {
    window._lastInvWhatIf = whatIfOpts;
    const banner = document.getElementById('invFeederBanner');
    const box = document.getElementById('invEvalDetail');
    const data = invState.evalData;
    if (!box || !data) return;
    const st = data.station || {};
    const opts = data.options || [];
    const recType = data.recommended_option_type;
    const cands = data.split_candidates || [];
    const fds = data.feeder_diagnostics || [];

    if (banner) {
      const fdRows = fds.map(f => {
        const radBad = f.max_radius_m > 600;
        const vdBad = f.max_vdrop_pct > 5;
        const badge = (radBad || vdBad)
          ? '<span class="px-2 py-0.5 rounded-full bg-rose-100 text-rose-700 text-[10px] font-bold">Vi phạm</span>'
          : '<span class="px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-700 text-[10px] font-bold">Đạt chuẩn</span>';
        return `<tr class="border-t border-slate-100">
          <td class="px-2 py-1.5 font-bold text-[#164397]">Lộ ${ _esc(f.feeder) }</td>
          <td class="px-2 py-1.5 text-right num">${f.poles_count}</td>
          <td class="px-2 py-1.5 text-right num">${_fmtNum(f.length_km, 2)} km</td>
          <td class="px-2 py-1.5 text-right num ${radBad ? 'text-rose-600 font-bold' : ''}">${_fmtNum(f.max_radius_m, 0)} m</td>
          <td class="px-2 py-1.5 text-right num">${_fmtNum(f.load_kva, 1)} kVA</td>
          <td class="px-2 py-1.5 text-right num ${vdBad ? 'text-rose-600 font-bold' : ''}">${_fmtNum(f.max_vdrop_pct, 2)}%</td>
          <td class="px-2 py-1.5 text-right num">${_fmtNum(f.loss_kw, 2)} kW</td>
          <td class="px-2 py-1.5 text-center">${badge}</td>
        </tr>`;
      }).join('');

      banner.innerHTML = `<div class="flex flex-wrap items-start justify-between gap-3 mb-3">
        <div>
          <div class="flex flex-wrap items-center gap-2">
            <span class="font-extrabold text-[#164397] text-sm">${_esc(st.ten_tba)}</span>
            <span class="px-2 py-0.5 rounded bg-slate-100 text-slate-700 font-bold text-[11px]">${_esc(st.xt)}</span>
            <span class="font-mono text-[11px] text-slate-500">${_esc(st.ma_diem_do)} • ${st.sdm_kva} kVA (${st.is_1p ? '1P 230V' : '3P 400V'})</span>
          </div>
          <div class="text-slate-700 mt-1">
            Hiện trạng: Tải <b>${_fmtNum(st.load_pct, 1)}%</b> (${_fmtNum(st.s_max_kva, 1)} kVA / ${_fmtNum(st.p_max_kw, 1)} kW)
            • Bán kính max <b class="${st.max_radius_m > 600 ? 'text-rose-600' : ''}">${_fmtNum(st.max_radius_m, 0)}m</b>
            • Sụt áp max <b class="${st.max_vdrop_pct > 5 ? 'text-rose-600' : ''}">${_fmtNum(st.max_vdrop_pct, 2)}%</b>
            • Tổn thất lưới <b>${_fmtNum(st.grid_loss_kw, 3)} kW</b> • Tổng ĐZHA <b>${_fmtNum(st.total_lv_km, 2)} km</b>
            • Số KH: <b>${_fmtNum(st.cust_count, 0)}</b>
          </div>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <button type="button" onclick="window.openInvTba360('${_esc(st.ma_diem_do)}')" class="px-3 py-1.5 rounded-lg bg-white border border-blue-300 text-[#164397] text-[11px] font-bold hover:bg-blue-50 cursor-pointer">🔍 Xem 360° TBA</button>
          <button type="button" onclick="if (typeof jumpToLvTransfer === 'function') jumpToLvTransfer('${_esc(st.ma_diem_do)}')" class="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-[11px] font-bold cursor-pointer">⚡ Kiểm tra san tải (Tab 9)</button>
          <button id="btnInvDocx" type="button" onclick="window.exportLvInvestmentDocx()" class="px-3 py-1.5 rounded-lg bg-[#164397] hover:bg-[#103274] text-white text-[11px] font-bold cursor-pointer">📄 Xuất Word Thẩm định</button>
        </div>
      </div>
      ${(() => {
        const recOpt = opts.find(o => o.type === recType);
        const worstFd = fds.slice().sort((a, b) => (b.max_vdrop_pct - a.max_vdrop_pct) || (b.max_radius_m - a.max_radius_m))[0];
        const tf = data.transfer_feasibility || {};
        const fc = data.forecast_2029 || {};
        const diagTxt = [];
        if (st.load_pct >= 80) diagTxt.push(`MBA mang tải cao <b>${_fmtNum(st.load_pct, 1)}%</b>`);
        if (worstFd && worstFd.max_radius_m > 600) diagTxt.push(`Lộ <b>${_esc(worstFd.feeder)}</b> bán kính dài <b>${_fmtNum(worstFd.max_radius_m, 0)}m</b> (&gt;600m)`);
        if (worstFd && worstFd.max_vdrop_pct > 5) diagTxt.push(`Sụt áp cuối Lộ <b>${_esc(worstFd.feeder)}</b> đạt <b>${_fmtNum(worstFd.max_vdrop_pct, 2)}%</b> (&gt;5%)`);
        const recSummary = recOpt ? `Đề xuất tối ưu: <b class="text-[#164397]">${_esc(recOpt.title)}</b> — TMĐT <b>${_fmtNum(recOpt.capex_tr, 1)} Tr.đ</b>, NPV <b>${_fmtNum(recOpt.financial?.npv_tr, 1)} Tr.đ</b>, B/C <b>${_fmtNum(recOpt.financial?.bc_ratio, 2)}</b>.` : '';
        const nbTop = (tf.neighbors || [])[0];
        const tfBadge = tf.can_transfer && nbTop
          ? `<span class="inline-block px-2 py-0.5 rounded bg-emerald-100 text-emerald-800 font-bold">✅ Có thể san tải Tab 9 sang ${_esc(nbTop.ten_tba)} (${_fmtNum(nbTop.dist_m, 0)}m, dư ${_fmtNum(nbTop.spare_kva, 0)} kVA)</span>`
          : `<span class="inline-block px-2 py-0.5 rounded bg-slate-100 text-slate-600 font-semibold">⚠️ Không có TBA lân cận đủ dự phòng san tải (bắt buộc ĐTXD)</span>`;
        const fcBadge = `<span class="inline-block px-2 py-0.5 rounded ${fc.will_overload_2029 ? 'bg-rose-100 text-rose-700 font-bold' : 'bg-blue-100 text-[#164397] font-semibold'}">📈 Dự báo năm 2029 (+${_fmtNum(fc.growth_pct, 0)}%/năm): Tải ${_fmtNum(fc.load_pct_2029, 1)}% (${_fmtNum(fc.s_max_2029_kva, 1)} kVA)</span>`;
        return `<div class="mb-3 rounded-xl bg-amber-50/80 border border-amber-200 px-3 py-2.5 text-[11px] text-slate-800 space-y-1.5">
          ${data.executive_direction ? `<div class="rounded-lg bg-[#164397] text-white px-2.5 py-1.5 font-bold text-xs">🎯 ${_esc(data.executive_direction)}</div>` : ''}
          <div><b>🩺 Chẩn đoán kỹ thuật:</b> ${diagTxt.length ? diagTxt.join(' • ') + '.' : 'Lưới vận hành sát ngưỡng.'} ${recSummary}</div>
          <div class="flex flex-wrap items-center gap-2 text-[10px]">${tfBadge}${fcBadge}</div>
        </div>`;
      })()}
      <div class="overflow-x-auto rounded-xl border border-slate-200">
        <table class="w-full text-[11px] text-left">
          <thead class="bg-slate-50 text-slate-600 uppercase text-[10px]">
            <tr>
              <th class="px-2 py-1.5">Lộ xuất tuyến</th>
              <th class="px-2 py-1.5 text-right">Số cột</th>
              <th class="px-2 py-1.5 text-right" data-tip="Đoạn đi chung + Đoạn đi riêng = Tổng chiều dài dọc theo lộ">Chiều dài (Chung+Riêng)</th>
              <th class="px-2 py-1.5 text-right" data-tip="Chiều dài đường dây từ TBA gốc tới cột xa nhất của lộ">Bán kính max</th>
              <th class="px-2 py-1.5 text-right">Phụ tải định mức</th>
              <th class="px-2 py-1.5 text-right">Sụt áp max</th>
              <th class="px-2 py-1.5 text-right">Tổn thất (kW)</th>
              <th class="px-2 py-1.5 text-center">Đánh giá lộ</th>
            </tr>
          </thead>
          <tbody>${fds.map(f => {
            const radBad = f.max_radius_m > 600;
            const vdBad = f.max_vdrop_pct > 5;
            const badge = (radBad || vdBad)
              ? '<span class="px-2 py-0.5 rounded-full bg-rose-100 text-rose-700 text-[10px] font-bold">Vi phạm</span>'
              : '<span class="px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-700 text-[10px] font-bold">Đạt chuẩn</span>';
            return `<tr class="border-t border-slate-100">
              <td class="px-2 py-1.5 font-bold text-[#164397]">Lộ ${_esc(f.feeder)}</td>
              <td class="px-2 py-1.5 text-right num">${f.poles_count}</td>
              <td class="px-2 py-1.5 text-right num">${_fmtNum(f.length_km, 2)} km <span class="text-[10px] text-slate-400">(${_fmtNum(f.shared_km, 2)}+${_fmtNum(f.own_km, 2)})</span></td>
              <td class="px-2 py-1.5 text-right num ${radBad ? 'text-rose-600 font-bold' : ''}">${_fmtNum(f.max_radius_m, 0)} m</td>
              <td class="px-2 py-1.5 text-right num">${_fmtNum(f.load_kva, 1)} kVA</td>
              <td class="px-2 py-1.5 text-right num ${vdBad ? 'text-rose-600 font-bold' : ''}">${_fmtNum(f.max_vdrop_pct, 2)}%</td>
              <td class="px-2 py-1.5 text-right num">${_fmtNum(f.loss_kw, 2)} kW</td>
              <td class="px-2 py-1.5 text-center">${badge}</td>
            </tr>`;
          }).join('') || '<tr><td colspan="8" class="p-3 text-center text-slate-400">Chưa tách lộ chi tiết</td></tr>'}</tbody>
        </table>
      </div>`;
    }

    const curSplit = whatIfOpts.split_pole || (opts.find(o => o.type === 'NEW_TBA')?.split_pole || '');
    const curSdm = String(whatIfOpts.new_tba_kva || '');
    const curWire = whatIfOpts.reconductor_wire || 'ABC95_70';
    const curGrowth = String(whatIfOpts.load_growth_pct || '5');

    const splitOptsHtml = ['<option value="">Tự động tối ưu</option>'].concat(
      cands.map(c => `<option value="${_esc(c.pole)}" ${curSplit === c.pole ? 'selected' : ''}>Cột ${_esc(c.pole)} (Lộ ${_esc(c.feeder)} • ${_fmtNum(c.load_kva, 1)} kVA • ${c.poles_count} cột)</option>`)
    ).join('');

    const optShortLabel = { RECONDUCTOR: 'Nâng tiết diện / Mạch 2', NEW_TBA: 'Cấy mới TBA', HYBRID: 'Kết hợp (Cấy TBA + Nâng dây)', UPGRADE_MBA: 'Nâng công suất MBA' };
    const cmMap = Object.fromEntries((data.criteria_matrix || []).map(x => [x.type, x]));
    const compRows = opts.map(o => {
      const f = o.financial || {};
      const a = o.after || {};
      const cm = cmMap[o.type] || {};
      const ldAft = (o.type === 'NEW_TBA' || o.type === 'HYBRID') ? `${_fmtNum(a.old_load_pct, 0)}% / ${_fmtNum(a.new_load_pct, 0)}%` : `${_fmtNum(a.load_pct, 1)}%`;
      const isRec = o.type === recType;
      const chk = `${cm.load_ok ? '✅' : '❌'}${cm.rad_ok ? '✅' : '❌'}${cm.vdrop_ok ? '✅' : '❌'}${cm.fin_ok ? '✅' : '⚠️'}`;
      return `<tr class="border-t border-slate-100 cursor-pointer hover:bg-blue-50/40 ${o.type === invState.activeOptType ? 'bg-blue-50/70' : ''}" onclick="window.selectInvOptionType('${_esc(o.type)}')">
        <td class="px-2 py-1.5 font-bold text-[#164397]">${_esc(optShortLabel[o.type] || o.type)} ${isRec ? '<span class="ml-1 text-[10px] text-amber-600">★</span>' : ''}</td>
        <td class="px-2 py-1.5 text-right num font-bold">${_fmtNum(o.capex_tr, 1)}</td>
        <td class="px-2 py-1.5 text-right num">${ldAft}</td>
        <td class="px-2 py-1.5 text-right num ${a.max_radius_m <= 600 ? 'text-emerald-700 font-bold' : 'text-rose-600'}">${_fmtNum(a.max_radius_m, 0)}m</td>
        <td class="px-2 py-1.5 text-right num ${a.vdrop_pct <= 5 ? 'text-emerald-700 font-bold' : 'text-rose-600'}">${_fmtNum(a.vdrop_pct, 2)}%</td>
        <td class="px-2 py-1.5 text-right num ${f.npv_tr > 0 ? 'text-emerald-700 font-bold' : ''}">${_fmtNum(f.npv_tr, 1)}</td>
        <td class="px-2 py-1.5 text-right num">${_fmtNum(f.bc_ratio, 2)}</td>
        <td class="px-2 py-1.5 text-center text-[10px]" data-tip="4 tiêu chí: Tải&lt;80% • Bán kính≤600m • Sụt áp≤5% • KTTC NPV&gt;0">${chk}</td>
      </tr>`;
    }).join('');

    const cards = opts.map(opt => {
      const fin = opt.financial || {};
      const cf = fin.cashflow_summary || {};
      const cb = opt.capex_breakdown || {};
      const bef = opt.before || {};
      const aft = opt.after || {};
      const isRec = opt.type === recType;
      const isActive = opt.type === invState.activeOptType;
      const okBadge = fin.is_feasible
        ? '<span class="px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-800 text-[10px] font-bold">Đạt hiệu quả tài chính</span>'
        : '<span class="px-2 py-0.5 rounded-full bg-amber-100 text-amber-800 text-[10px] font-bold">Giải quyết an toàn/áp</span>';
      const recBadge = isRec
        ? '<span class="px-2 py-0.5 rounded-full bg-[#164397] text-white text-[10px] font-bold">★ Khuyến nghị tối ưu</span>'
        : '';
      const loadLine = opt.type === 'NEW_TBA'
        ? `Tải sau tách: Trạm cũ <b>${_fmtNum(aft.old_load_pct, 1)}%</b> (${aft.old_sdm_kva} kVA) • Trạm mới <b>${_fmtNum(aft.new_load_pct, 1)}%</b> (${aft.new_sdm_kva} kVA)`
        : `Tải sau đầu tư: <b>${_fmtNum(aft.load_pct, 1)}%</b> (${aft.sdm_kva} kVA)`;
      return `<div onclick="window.selectInvOptionType('${_esc(opt.type)}')" class="rounded-xl border ${isActive ? 'border-[#164397] ring-2 ring-[#164397]/20 bg-blue-50/30' : 'border-slate-200 bg-white hover:border-slate-300'} p-3.5 shadow-sm space-y-2 cursor-pointer transition">
        <div class="flex flex-wrap items-start justify-between gap-2">
          <div class="text-xs font-bold text-[#164397]">${_esc(opt.title)}</div>
          <div class="flex flex-wrap items-center gap-1">${recBadge}${okBadge}</div>
        </div>
        <div class="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] bg-slate-50 rounded-lg p-2">
          <div><span class="text-slate-500">Khái toán TMĐT:</span><br><b class="text-slate-900 num">${_fmtNum(opt.capex_tr, 1)} Tr.đ</b></div>
          <div><span class="text-slate-500">Bán kính:</span><br><b>${_fmtNum(bef.max_radius_m, 0)}m → ${_fmtNum(aft.max_radius_m, 0)}m</b></div>
          <div><span class="text-slate-500">Sụt áp max:</span><br><b>${_fmtNum(bef.vdrop_pct, 2)}% → ${_fmtNum(aft.vdrop_pct, 2)}%</b></div>
          <div><span class="text-slate-500">TTĐN giảm/năm:</span><br><b class="text-emerald-700 num">${_fmtNum(opt.saved_loss_kwh_yr, 0)} kWh</b></div>
        </div>
        <div class="text-[11px] text-slate-700">${loadLine}</div>
        <div class="text-[10px] text-slate-500 bg-slate-50/70 rounded-lg px-2.5 py-1.5 flex flex-wrap gap-x-3 gap-y-0.5">
          <span>Chiết tính TMĐT: Thiết bị/MBA <b>${_fmtNum(cb.equipment_tr, 1)}</b> + 22kV <b>${_fmtNum(cb.mv_tr, 1)}</b> + 0.4kV <b>${_fmtNum(cb.lv_tr, 1)}</b> + Gián tiếp 21% <b>${_fmtNum(cb.indirect_tr, 1)}</b> Tr.đ</span>
          <span>• Dòng tiền năm 1: Lợi ích tổn thất <b>+${_fmtNum(cf.yr1_loss_ben_tr, 1)}</b> + Giải tỏa phụ tải <b>+${_fmtNum(cf.yr1_sales_ben_tr, 1)}</b> − O&amp;M <b>${_fmtNum(cf.om_yr_tr, 1)}</b> = <b>${_fmtNum(cf.yr1_net_tr, 1)} Tr.đ/năm</b></span>
        </div>
        <div class="flex flex-wrap items-center gap-3 pt-1 border-t border-slate-100 text-[11px]">
          <span data-tip="Giá trị hiện tại ròng 15 năm (lãi suất chiết khấu 5,26%/năm). NPV &gt; 0 là dự án có lãi.">NPV: <b class="${fin.npv_tr > 0 ? 'text-emerald-700' : 'text-slate-700'} num">${_fmtNum(fin.npv_tr, 1)} Tr.đ</b></span>
          <span data-tip="Tỷ số Lợi ích / Chi phí quy về hiện tại. B/C &gt; 1,0 là hiệu quả.">B/C: <b class="num">${_fmtNum(fin.bc_ratio, 2)}</b></span>
          <span data-tip="Tỷ suất hoàn vốn nội tại (%). IRR &gt; 5,26% là đạt chuẩn.">IRR: <b class="num">${_fmtNum(fin.irr_pct, 2)}%</b></span>
          <span data-tip="Số năm thu hồi vốn đầu tư (Thv ≤ 15 năm là hoàn vốn trong vòng đời dự án).">Hoàn vốn (Thv): <b class="num">${fin.payback_years != null ? _fmtNum(fin.payback_years, 2) + ' năm' : '>15 năm'}</b></span>
        </div>
        ${(opt.reconductor_segments && opt.reconductor_segments.length) ? `<details ${isActive ? 'open' : ''} onclick="event.stopPropagation()" class="mt-2 rounded-lg border border-orange-200 bg-orange-50/40 p-2.5 space-y-2">
          <summary class="cursor-pointer text-[11px] font-bold text-orange-800">📐 Hồ sơ Thiết kế Thi công: ${opt.reconductor_segments.length} đoạn tuyến (${opt.reconductor_spans?.length || 0} khoảng • ${_fmtNum(opt.reconductor_km, 3)} km) &amp; Bảng Vật tư (BOM)</summary>
          ${opt.reconductor_scenario ? `<div class="rounded bg-blue-50 border border-blue-200 px-2 py-1 text-[10px] text-[#164397]"><b>🧭 Kịch bản kéo dây:</b> ${_esc(opt.reconductor_scenario)}</div>` : ''}
          ${opt.construction_note ? `<div class="rounded bg-amber-100/70 border border-amber-300 px-2 py-1 text-[10px] text-amber-900"><b>⚠️ Biện pháp thi công:</b> ${_esc(opt.construction_note)}</div>` : ''}
          <div class="overflow-x-auto rounded border border-orange-200 bg-white">
            <table class="w-full text-[10px] text-left">
              <thead class="bg-orange-50 text-orange-900 uppercase">
                <tr>
                  <th class="px-1.5 py-1">Lộ</th>
                  <th class="px-1.5 py-1">Đoạn tuyến thiết kế</th>
                  <th class="px-1.5 py-1 text-right">Khoảng</th>
                  <th class="px-1.5 py-1 text-right">Dài</th>
                  <th class="px-1.5 py-1">Dây cũ → Mới</th>
                  <th class="px-1.5 py-1">Biện pháp</th>
                  <th class="px-1.5 py-1 text-right">I max</th>
                  <th class="px-1.5 py-1 text-right">TMĐT</th>
                </tr>
              </thead>
              <tbody>${opt.reconductor_segments.map(sg => `<tr class="border-t border-slate-100">
                <td class="px-1.5 py-1 font-bold text-[#164397]">${_esc(sg.feeder)}</td>
                <td class="px-1.5 py-1 font-mono font-bold">${_esc(sg.start_pole)} → ${_esc(sg.end_pole)}</td>
                <td class="px-1.5 py-1 text-right num">${sg.spans_count}</td>
                <td class="px-1.5 py-1 text-right num">${_fmtNum(sg.length_m, 0)}m</td>
                <td class="px-1.5 py-1">${_esc(sg.old_wire)} → <b class="text-orange-700">${_esc(sg.new_wire)}</b></td>
                <td class="px-1.5 py-1">${_esc(sg.method)}</td>
                <td class="px-1.5 py-1 text-right num">${_fmtNum(sg.i_max_a, 1)}A</td>
                <td class="px-1.5 py-1 text-right num">${_fmtNum(sg.capex_tr, 1)}</td>
              </tr>`).join('')}</tbody>
            </table>
          </div>
          ${(opt.reconductor_bom && opt.reconductor_bom.length) ? `<div class="overflow-x-auto rounded border border-slate-200 bg-white">
            <table class="w-full text-[10px] text-left">
              <thead class="bg-slate-50 text-slate-700 uppercase">
                <tr><th class="px-1.5 py-1">Vật tư thiết kế (BOM)</th><th class="px-1.5 py-1 text-center">ĐVT</th><th class="px-1.5 py-1 text-right">Khối lượng</th><th class="px-1.5 py-1">Ghi chú định mức</th></tr>
              </thead>
              <tbody>${opt.reconductor_bom.map(b => `<tr class="border-t border-slate-100">
                <td class="px-1.5 py-1 font-semibold">${_esc(b.item)}</td>
                <td class="px-1.5 py-1 text-center">${_esc(b.unit)}</td>
                <td class="px-1.5 py-1 text-right num font-bold text-[#164397]">${_fmtNum(b.qty, 0)}</td>
                <td class="px-1.5 py-1 text-slate-500">${_esc(b.note)}</td>
              </tr>`).join('')}</tbody>
            </table>
          </div>` : ''}
          <details class="rounded border border-slate-200 bg-white p-1.5">
            <summary class="cursor-pointer text-[10px] font-bold text-slate-600">Xem chi tiết ${opt.reconductor_spans?.length || 0} khoảng cột đơn lẻ</summary>
            <div class="mt-1.5 max-h-[180px] overflow-y-auto overflow-x-auto">
              <table class="w-full text-[10px] text-left">
                <thead class="bg-slate-50 text-slate-600 sticky top-0 uppercase">
                  <tr><th class="px-1.5 py-1">Lộ</th><th class="px-1.5 py-1">Khoảng cột</th><th class="px-1.5 py-1 text-right">Dài</th><th class="px-1.5 py-1">Dây cũ→Mới</th><th class="px-1.5 py-1 text-right">I (A)</th><th class="px-1.5 py-1 text-right">ΔU (%)</th><th class="px-1.5 py-1 text-right">TMĐT</th></tr>
                </thead>
                <tbody>${(opt.reconductor_spans || []).map(sp => `<tr class="border-t border-slate-100">
                  <td class="px-1.5 py-1 font-bold text-[#164397]">${_esc(sp.feeder)}</td>
                  <td class="px-1.5 py-1 font-mono">${_esc(sp.from)} → ${_esc(sp.to)}</td>
                  <td class="px-1.5 py-1 text-right num">${_fmtNum(sp.length_m, 0)}m</td>
                  <td class="px-1.5 py-1">${_esc(sp.old_wire)}→<b>${_esc(sp.new_wire)}</b></td>
                  <td class="px-1.5 py-1 text-right num">${_fmtNum(sp.i_amp, 1)}</td>
                  <td class="px-1.5 py-1 text-right num">${_fmtNum(sp.vdrop_before_pct, 2)}→<b>${_fmtNum(sp.vdrop_after_pct, 2)}</b></td>
                  <td class="px-1.5 py-1 text-right num">${_fmtNum(sp.capex_tr, 1)}</td>
                </tr>`).join('')}</tbody>
              </table>
            </div>
          </details>
        </details>` : ''}
        ${(!opt.reconductor_segments?.length && opt.design_bom?.length) ? `<details ${isActive ? 'open' : ''} onclick="event.stopPropagation()" class="mt-2 rounded-lg border border-blue-200 bg-blue-50/40 p-2.5 space-y-2">
          <summary class="cursor-pointer text-[11px] font-bold text-[#164397]">📐 Hồ sơ Thiết kế &amp; Bảng Vật tư dự kiến (${opt.design_bom.length} hạng mục)</summary>
          ${opt.construction_note ? `<div class="rounded bg-white border border-blue-200 px-2 py-1 text-[10px] text-slate-700"><b>🛠️ Phạm vi thi công:</b> ${_esc(opt.construction_note)}</div>` : ''}
          ${opt.tie_point_plan ? `<div class="rounded bg-emerald-50 border border-emerald-200 px-2 py-1.5 text-[10px] text-emerald-900 space-y-0.5">
            <div><b>🔗 Bài toán San tải Về sau (Tie-Point):</b> Lộ <b>${_esc(opt.tie_point_plan.feeder)}</b> • Điểm mở giữa cột <b>${_esc(opt.tie_point_plan.tie_pole_old_side)}</b> (Trạm cũ, dư <b>${_fmtNum(opt.tie_point_plan.old_spare_after_kva, 0)} kVA</b>) ↔ <b>${_esc(opt.tie_point_plan.tie_pole_new_side)}</b> (Trạm mới, dư <b>${_fmtNum(opt.tie_point_plan.new_spare_after_kva, 0)} kVA</b>) • Chênh áp <b>${_fmtNum(opt.tie_point_plan.vdrop_diff_pct, 2)}%</b> • Lệch tải 2 trạm <b>${_fmtNum(opt.tie_point_plan.load_balance_gap_pct, 1)}%</b></div>
          </div>` : ''}
          ${(opt.cluster_relief_neighbors && opt.cluster_relief_neighbors.length) ? `<div class="rounded bg-indigo-50 border border-indigo-200 px-2 py-1.5 text-[10px] text-indigo-900">
            <b>🏘️ Hỗ trợ san tải Cụm liên trạm quanh vị trí cấy:</b> ${opt.cluster_relief_neighbors.map(cn => `<span class="inline-block mr-2">• <b>${_esc(cn.ten_tba)}</b> (cách ${_fmtNum(cn.dist_from_hub_m, 0)}m, đang tải ${_fmtNum(cn.load_pct, 1)}%)</span>`).join('')}
          </div>` : ''}
          <div class="overflow-x-auto rounded border border-slate-200 bg-white">
            <table class="w-full text-[10px] text-left">
              <thead class="bg-slate-50 text-slate-700 uppercase">
                <tr><th class="px-1.5 py-1">Vật tư / Thiết bị (BOM)</th><th class="px-1.5 py-1 text-center">ĐVT</th><th class="px-1.5 py-1 text-right">KL</th><th class="px-1.5 py-1">Ghi chú thiết kế</th></tr>
              </thead>
              <tbody>${opt.design_bom.map(b => `<tr class="border-t border-slate-100">
                <td class="px-1.5 py-1 font-semibold">${_esc(b.item)}</td>
                <td class="px-1.5 py-1 text-center">${_esc(b.unit)}</td>
                <td class="px-1.5 py-1 text-right num font-bold text-[#164397]">${_fmtNum(b.qty, 0)}</td>
                <td class="px-1.5 py-1 text-slate-500">${_esc(b.note)}</td>
              </tr>`).join('')}</tbody>
            </table>
          </div>
        </details>` : ''}
      </div>`;
    }).join('');

    box.innerHTML = `<div class="space-y-3">
      <div class="overflow-x-auto rounded-xl border border-slate-200">
        <table class="w-full text-[11px] text-left">
          <thead class="bg-slate-50 text-slate-600 text-[10px] uppercase">
            <tr>
              <th class="px-2 py-1.5">Phương án</th>
              <th class="px-2 py-1.5 text-right">TMĐT (Tr.đ)</th>
              <th class="px-2 py-1.5 text-right">Tải sau ĐT</th>
              <th class="px-2 py-1.5 text-right">Bán kính</th>
              <th class="px-2 py-1.5 text-right">Sụt áp</th>
              <th class="px-2 py-1.5 text-right">NPV (Tr.đ)</th>
              <th class="px-2 py-1.5 text-right">B/C</th>
              <th class="px-2 py-1.5 text-center">4 Tiêu chí</th>
            </tr>
          </thead>
          <tbody>${compRows}</tbody>
        </table>
      </div>
      <div class="rounded-xl border border-slate-200 bg-slate-50/80 p-2.5 flex flex-wrap items-end gap-2 text-[11px]">
        <div class="flex-1 min-w-[160px]">
          <label class="block text-[10px] font-bold text-slate-500 mb-0.5">Cột cắt tách (Cấy TBA)</label>
          <select id="invWiSplitPole" class="w-full rounded-lg border border-slate-300 bg-white px-2 py-1 text-[11px]">${splitOptsHtml}</select>
        </div>
        <div>
          <label class="block text-[10px] font-bold text-slate-500 mb-0.5">MBA mới</label>
          <select id="invWiNewSdm" class="rounded-lg border border-slate-300 bg-white px-2 py-1 text-[11px]">
            <option value="" ${curSdm === '' ? 'selected' : ''}>Tự động</option>
            <option value="100" ${curSdm === '100' ? 'selected' : ''}>100 kVA</option>
            <option value="160" ${curSdm === '160' ? 'selected' : ''}>160 kVA</option>
            <option value="250" ${curSdm === '250' ? 'selected' : ''}>250 kVA</option>
            <option value="400" ${curSdm === '400' ? 'selected' : ''}>400 kVA</option>
          </select>
        </div>
        <div>
          <label class="block text-[10px] font-bold text-slate-500 mb-0.5">Dây nâng cấp</label>
          <select id="invWiWire" class="rounded-lg border border-slate-300 bg-white px-2 py-1 text-[11px]">
            <option value="ABC95" ${curWire === 'ABC95' ? 'selected' : ''}>ABC95</option>
            <option value="ABC95_70" ${curWire === 'ABC95_70' ? 'selected' : ''}>Mạch 2 ABC95+70</option>
            <option value="ABC95_95" ${curWire === 'ABC95_95' ? 'selected' : ''}>Mạch 2 ABC95+95</option>
          </select>
        </div>
        <div>
          <label class="block text-[10px] font-bold text-slate-500 mb-0.5">Tăng trưởng tải</label>
          <select id="invWiGrowth" class="rounded-lg border border-slate-300 bg-white px-2 py-1 text-[11px]">
            <option value="5" ${curGrowth === '5' ? 'selected' : ''}>5%/năm</option>
            <option value="7" ${curGrowth === '7' ? 'selected' : ''}>7%/năm</option>
            <option value="10" ${curGrowth === '10' ? 'selected' : ''}>10%/năm</option>
          </select>
        </div>
        <button type="button" onclick="window.rerunInvWhatIf()" class="px-3 py-1.5 rounded-lg bg-[#164397] text-white font-bold hover:bg-[#103274] cursor-pointer">↻ Mô phỏng lại</button>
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
      invState.legendCtrl = L.control({ position: 'bottomright' });
      invState.legendCtrl.onAdd = function () {
        const div = L.DomUtil.create('div', 'bg-white/95 backdrop-blur px-2.5 py-2 rounded-lg shadow border border-slate-200 text-[10px] leading-4 space-y-1');
        div.innerHTML = `
          <div><span class="inline-block w-2.5 h-2.5 rounded-full bg-[#164397] mr-1 align-middle"></span>TBA hiện hữu</div>
          <div><span class="inline-block w-2.5 h-2.5 rounded-full bg-[#dc2626] mr-1 align-middle"></span>TBA mới / Vùng tách</div>
          <div><span class="inline-block w-3 h-0.5 bg-[#ea580c] mr-1 align-middle"></span>Tuyến nâng tiết diện</div>
          <div><span class="inline-block w-2.5 h-2.5 rounded-full border-2 border-[#f59e0b] bg-white mr-1 align-middle"></span>Điểm cắt tách lưới</div>`;
        return div;
      };
      invState.legendCtrl.addTo(invState.map);
    }
    invState.mapLayers.clearLayers();
    const st = data.station || {};
    const pmap = {};
    (data.poles_detail || []).forEach(p => { if (p.lat && p.lon) pmap[p.so_cot] = p; });
    const isHeat = invState.mapMode === 'heatmap';
    const newOpt = (data.options || []).find(o => o.type === 'NEW_TBA' || o.type === 'HYBRID');
    const recOpt = (data.options || []).find(o => o.type === 'RECONDUCTOR');
    const showRecond = !isHeat && invState.activeOptType === 'RECONDUCTOR' && recOpt;
    const splitSet = new Set((!isHeat && !showRecond && newOpt?.split_poles_list) ? newOpt.split_poles_list : []);
    const recEdgeSet = new Set((!isHeat && showRecond && recOpt?.reconductor_edges) ? recOpt.reconductor_edges.map(x => `${x[0]}::${x[1]}`) : []);
    const bounds = [];

    const fdColors = { A: '#2563eb', B: '#059669', C: '#d97706', D: '#9333ea', E: '#0891b2' };
    (data.edges || []).forEach(e => {
      const pf = pmap[e.from], pt = pmap[e.to];
      if (!pf || !pt) return;
      const isRecSpan = recEdgeSet.has(`${e.from}::${e.to}`);
      const inSplit = splitSet.has(e.to);
      const isCutSpan = !isHeat && !showRecond && newOpt && e.to === newOpt.split_pole && !splitSet.has(e.from);
      let col = fdColors[e.feeder] || '#475569';
      let wt = 2.5;
      let dash = null;
      let op = 0.9;
      if (isHeat) {
        const vd = Number(e.vdrop_to_pct || 0);
        col = vd > 5.0 ? '#dc2626' : (vd > 3.0 ? '#f59e0b' : '#10b981');
        wt = vd > 5.0 ? 4.5 : 3;
      } else if (isCutSpan) {
        col = '#94a3b8';
        wt = 2;
        dash = '6,6';
        op = 0.65;
      } else {
        col = isRecSpan ? '#ea580c' : (inSplit ? '#dc2626' : col);
        wt = isRecSpan ? 5 : (inSplit ? 4 : 2.5);
      }
      L.polyline([[pf.lat, pf.lon], [pt.lat, pt.lon]], { color: col, weight: wt, opacity: op, dashArray: dash }).addTo(invState.mapLayers);
    });

    Object.values(pmap).forEach(p => {
      bounds.push([p.lat, p.lon]);
      const inSplit = splitSet.has(p.so_cot);
      const isCutPole = !showRecond && newOpt && p.so_cot === newOpt.split_pole;
      const m = L.circleMarker([p.lat, p.lon], {
        radius: isCutPole ? 7 : (inSplit ? 5 : 3.5),
        color: isCutPole ? '#f59e0b' : (inSplit ? '#b91c1c' : (p.vdrop_pct > 5 ? '#e11d48' : '#1e293b')),
        fillColor: inSplit ? '#ef4444' : (p.vdrop_pct > 5 ? '#fecdd3' : '#ffffff'),
        fillOpacity: 1, weight: isCutPole ? 3 : 1.5,
      }).bindTooltip(`${p.so_cot} (${_fmtNum(p.own_kva, 1)} kVA • ΔU=${_fmtNum(p.vdrop_pct, 2)}%)${isCutPole ? ' — ✂️ Điểm cắt tách' : ' — Bấm để thử cắt tách tại đây'}`);
      m.on('click', () => {
        if (st.ma_diem_do) {
          invState.activeOptType = 'NEW_TBA';
          selectInvStation(st.ma_diem_do, { ...(window._lastInvWhatIf || {}), split_pole: p.so_cot });
        }
      });
      m.addTo(invState.mapLayers);
    });

    if (st.lat && st.lon) {
      bounds.push([st.lat, st.lon]);
      L.circleMarker([st.lat, st.lon], {
        radius: 9, color: '#ffffff', fillColor: '#164397', fillOpacity: 1, weight: 2.5,
      }).bindTooltip(`<b>🏢 TBA Hiện hữu: ${_esc(st.ten_tba)}</b><br>${st.sdm_kva} kVA • Tải ${_fmtNum(st.load_pct, 1)}%`).addTo(invState.mapLayers);
    }

    if (!showRecond && newOpt && newOpt.hub_lat && newOpt.hub_lon) {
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

  function renderInvCharts() {
    const data = invState.evalData;
    if (!data || typeof Chart === 'undefined') return;
    const vp = data.voltage_profile || {};
    const pts = vp.points || [];
    const c1 = document.getElementById('invChartVdrop');
    if (c1 && pts.length) {
      if (invState.chartVdrop) invState.chartVdrop.destroy();
      invState.chartVdrop = new Chart(c1.getContext('2d'), {
        type: 'line',
        data: {
          labels: pts.map(x => `${x.pole} (${x.dist_m}m)`),
          datasets: [
            { label: `Sụt áp Lộ ${vp.feeder} (%)`, data: pts.map(x => x.vdrop_pct), borderColor: '#dc2626', backgroundColor: 'rgba(220,38,38,0.12)', fill: true, tension: 0.25, pointRadius: 2.5 },
            { label: 'Ngưỡng 5%', data: pts.map(() => 5.0), borderColor: '#f59e0b', borderDash: [5, 5], pointRadius: 0, fill: false },
          ],
        },
        options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { labels: { font: { size: 10 } } } }, scales: { x: { ticks: { maxTicksLimit: 8, font: { size: 9 } } }, y: { beginAtZero: true, ticks: { font: { size: 10 } } } } },
      });
    }

    const c2 = document.getElementById('invChartCashflow');
    const opts = data.options || [];
    const colors = { RECONDUCTOR: '#ea580c', NEW_TBA: '#164397', UPGRADE_MBA: '#059669' };
    const names = { RECONDUCTOR: 'Nâng dây', NEW_TBA: 'Cấy TBA mới', UPGRADE_MBA: 'Nâng CS MBA' };
    if (c2 && opts.length) {
      if (invState.chartCf) invState.chartCf.destroy();
      const yrs = (opts[0].financial?.cashflow_series || []).map(x => `Năm ${x.year}`);
      const datasets = opts.map(o => ({
        label: names[o.type] || o.type,
        data: (o.financial?.cashflow_series || []).map(x => x.cum_tr),
        borderColor: colors[o.type] || '#475569',
        tension: 0.2,
        pointRadius: 2,
        fill: false,
      }));
      datasets.push({ label: 'Điểm hòa vốn (0)', data: yrs.map(() => 0), borderColor: '#94a3b8', borderDash: [4, 4], pointRadius: 0, fill: false });
      invState.chartCf = new Chart(c2.getContext('2d'), {
        type: 'line',
        data: { labels: yrs, datasets },
        options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { labels: { font: { size: 10 } } } }, scales: { x: { ticks: { font: { size: 9 } } }, y: { ticks: { font: { size: 10 } } } } },
      });
    }
  }

  function renderInvCashflowAndTopo() {
    const data = invState.evalData;
    if (!data) return;
    const cfBox = document.getElementById('invCashflowTableBox');
    if (cfBox) {
      const actOpt = (data.options || []).find(o => o.type === invState.activeOptType) || (data.options || [])[0];
      const series = actOpt?.financial?.cashflow_series || [];
      if (!series.length) {
        cfBox.innerHTML = '<div class="text-slate-400">Không có dữ liệu dòng tiền.</div>';
      } else {
        const rows = series.map(r => `<tr class="border-t border-slate-100">
          <td class="px-2 py-1 font-bold">Năm ${r.year}</td>
          <td class="px-2 py-1 text-right num ${r.net_tr >= 0 ? 'text-emerald-700' : 'text-rose-600'}">${_fmtNum(r.net_tr, 2)}</td>
          <td class="px-2 py-1 text-right num font-bold ${r.cum_tr >= 0 ? 'text-emerald-700' : 'text-slate-700'}">${_fmtNum(r.cum_tr, 2)}</td>
        </tr>`).join('');
        cfBox.innerHTML = `<div class="text-[11px] font-bold text-[#164397] mb-1.5">${_esc(actOpt.title)}</div>
          <table class="w-full text-[11px] text-left">
            <thead class="bg-slate-50 text-slate-600 sticky top-0 text-[10px] uppercase">
              <tr><th class="px-2 py-1">Năm</th><th class="px-2 py-1 text-right">Dòng tiền ròng (Tr.đ)</th><th class="px-2 py-1 text-right">Lũy kế (Tr.đ)</th></tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>`;
      }
    }

    const topoBox = document.getElementById('invTopoTreeBox');
    if (topoBox) {
      const pInfo = Object.fromEntries((data.poles_detail || []).map(p => [p.so_cot, p]));
      const childrenByFd = {};
      const rootsByFd = {};
      const allToByFd = {};
      (data.edges || []).forEach(e => {
        if (e.is_tie || !e.feeder) return;
        (childrenByFd[e.feeder] = childrenByFd[e.feeder] || {});
        (childrenByFd[e.feeder][e.from] = childrenByFd[e.feeder][e.from] || []).push(e);
        (allToByFd[e.feeder] = allToByFd[e.feeder] || new Set()).add(e.to);
      });
      (data.edges || []).forEach(e => {
        if (e.is_tie || !e.feeder) return;
        if (!allToByFd[e.feeder].has(e.from)) {
          (rootsByFd[e.feeder] = rootsByFd[e.feeder] || new Set()).add(e.from);
        }
      });
      const renderNode = (fd, poleId, depth, seen) => {
        if (seen.has(poleId) || depth > 40) return '';
        seen.add(poleId);
        const p = pInfo[poleId] || { so_cot: poleId, own_kva: 0, vdrop_pct: 0 };
        const bad = p.vdrop_pct > 5;
        const ch = (childrenByFd[fd]?.[poleId] || []);
        const subHtml = ch.map(e => renderNode(fd, e.to, depth + 1, seen)).join('');
        return `<li class="relative pl-3 border-l border-slate-200 ml-1.5 my-0.5">
          <button type="button" onclick="window.selectInvStation('${_esc(data.station.ma_diem_do)}', { ...(window._lastInvWhatIf || {}), split_pole: '${_esc(poleId)}' })"
            class="px-1.5 py-0.5 rounded text-[10px] cursor-pointer ${bad ? 'bg-rose-50 text-rose-700 font-bold border border-rose-200' : 'hover:bg-blue-50 text-slate-700'}">
            <span class="font-mono font-bold">${_esc(poleId)}</span>
            <span class="text-slate-400">(${_fmtNum(p.own_kva, 1)}kVA • ΔU=${_fmtNum(p.vdrop_pct, 1)}%)</span>
          </button>
          ${subHtml ? `<ul class="mt-0.5">${subHtml}</ul>` : ''}
        </li>`;
      };
      const fdBlocks = Object.keys(rootsByFd).sort().map(fd => {
        const seen = new Set();
        const treeHtml = [...rootsByFd[fd]].map(r => renderNode(fd, r, 0, seen)).join('');
        return `<div class="mb-3"><div class="text-[11px] font-bold text-[#164397] mb-1">🌳 Lộ ${_esc(fd)}</div><ul>${treeHtml}</ul></div>`;
      }).join('');
      topoBox.innerHTML = fdBlocks || '<div class="text-slate-400">Không có cây topo.</div>';
    }
  }

  window.exportLvInvestmentDocx = async function () {
    if (!invState.selectedCode) return;
    const btn = document.getElementById('btnInvDocx');
    if (btn) { btn.disabled = true; btn.textContent = '⏳ Đang xuất Word...'; }
    try {
      const wi = window._lastInvWhatIf || {};
      const payload = { ma_diem_do: invState.selectedCode };
      if (wi.split_pole) payload.split_pole = wi.split_pole;
      if (wi.new_tba_kva) payload.new_tba_kva = Number(wi.new_tba_kva);
      if (wi.reconductor_wire) payload.reconductor_wire = wi.reconductor_wire;
      const resp = await fetch('/api/investment/export-docx', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `ThamDinh_DTXD_04kV_${invState.selectedCode}.docx`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (e) {
      alert('Lỗi xuất Word Thẩm định ĐTXD: ' + e.message);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '📄 Xuất Word Thẩm định'; }
    }
  };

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
