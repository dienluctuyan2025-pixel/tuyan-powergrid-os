/* VIPPRO Smart Search Engine: Accent Folding, Query DSL, Multi-Code Paste, Highlight, Recent/Saved Views, Ctrl+K OmniBar */
(function () {
  const RECENT_KEY = 'evn_recent_searches_v1';
  const SAVED_KEY = 'evn_saved_searches_v1';

  window.foldVi = function foldVi(s) {
    return String(s ?? '')
      .normalize('NFD')
      .replace(/[\u0300-\u036f]/g, '')
      .replace(/đ/g, 'd')
      .replace(/Đ/g, 'D')
      .toLowerCase()
      .trim();
  };

  window.compactVi = function compactVi(s) {
    return foldVi(s).replace(/[\s./_-]+/g, '');
  };

  function escHtml(s) {
    return String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  }

  function numCompare(val, op, target) {
    if (val === null || val === undefined || isNaN(val)) return false;
    const n = Number(val);
    if (op === '>') return n > target;
    if (op === '>=') return n >= target;
    if (op === '<') return n < target;
    if (op === '<=') return n <= target;
    return Math.abs(n - target) < 0.05;
  }

  function getSavedList() {
    try { return JSON.parse(localStorage.getItem(SAVED_KEY) || '[]'); } catch { return []; }
  }
  function setSavedList(list) {
    try { localStorage.setItem(SAVED_KEY, JSON.stringify(list.slice(0, 15))); } catch {}
  }
  function getRecentList() {
    try { return JSON.parse(localStorage.getItem(RECENT_KEY) || '[]'); } catch { return []; }
  }
  window.pushRecentSearch = function pushRecentSearch(q) {
    const clean = String(q || '').trim();
    if (clean.length < 2) return;
    const prev = getRecentList().filter(x => x !== clean);
    prev.unshift(clean);
    try { localStorage.setItem(RECENT_KEY, JSON.stringify(prev.slice(0, 8))); } catch {}
  };

  window.parseSmartQuery = function parseSmartQuery(raw) {
    const trimmed = String(raw || '').trim();
    if (!trimmed) return { empty: true, filters: [], textTokens: [], multiCodes: null, raw: '' };

    // Detect Multi-Code Paste from Excel (e.g. newlines, commas, semicolons, or multiple EVN/T.xxx codes)
    const rawParts = trimmed.split(/[\r\n,;\t]+|\s+/).map(x => x.trim()).filter(Boolean);
    const hasDelims = /[\r\n,;\t]/.test(trimmed);
    const codeLikeCnt = rawParts.filter(p => /^(pc\d+|ct\d+|t\.?\d+)/i.test(p) || /\d{5,}/.test(p)).length;
    if (rawParts.length >= 2 && (hasDelims || codeLikeCnt === rawParts.length)) {
      const codeSet = new Set(rawParts.map(p => compactVi(p)).filter(Boolean));
      return { empty: false, filters: [], textTokens: [], multiCodes: codeSet, raw: trimmed };
    }

    const filters = [];
    const textTokens = [];
    for (const tok of rawParts) {
      const fTok = foldVi(tok);
      const m = fTok.match(/^([a-z0-9_]+)(>=|<=|>|<|=|:)(.+)$/);
      if (m) {
        const [, key, op, valRaw] = m;
        const valNum = parseFloat(valRaw.replace(',', '.'));
        if (['xt', 'xuattuyen'].includes(key)) {
          filters.push(r => foldVi(r.xt).includes(valRaw) || compactVi(r.xt).includes(compactVi(valRaw)));
          continue;
        }
        if (['ma', 'madd', 'code'].includes(key)) {
          filters.push(r => compactVi(r.ma_diem_do).includes(compactVi(valRaw)));
          continue;
        }
        if (['ten', 'name'].includes(key)) {
          filters.push(r => foldVi(r.ten_dstb || r.ten_tba).includes(valRaw));
          continue;
        }
        if (['ht', 'hethong'].includes(key)) {
          filters.push(r => foldVi(r.he_thong) === valRaw || foldVi(r.he_thong).includes(valRaw));
          continue;
        }
        if (['tai', 'mangtai', 's', 'smax'].includes(key) && !isNaN(valNum)) {
          filters.push(r => numCompare(r.mang_tai_pct, op === ':' ? '>=' : op, valNum));
          continue;
        }
        if (['sk', 'suckhoe', 'health'].includes(key) && !isNaN(valNum)) {
          filters.push(r => numCompare(r.health_score, op === ':' ? '<=' : op, valNum));
          continue;
        }
        if (['i', 'imax', 'idm'].includes(key) && !isNaN(valNum)) {
          filters.push(r => numCompare(r.i_pct, op === ':' ? '>=' : op, valNum));
          continue;
        }
        if (['io', 'lepha', 'mcb'].includes(key) && !isNaN(valNum)) {
          filters.push(r => numCompare(r.io_pct, op === ':' ? '>=' : op, valNum));
          continue;
        }
        if (['cos', 'cosphi'].includes(key) && !isNaN(valNum)) {
          filters.push(r => numCompare(r.cosphi, op === ':' ? '<=' : op, valNum));
          continue;
        }
        if (['sdm', 'congsuat'].includes(key) && !isNaN(valNum)) {
          filters.push(r => numCompare(r.sdm, op === ':' ? '=' : op, valNum));
          continue;
        }
        if (['u', 'ap', 'volt'].includes(key) && !isNaN(valNum)) {
          filters.push(r => (op === '<' || op === '<=') ? numCompare(r.u_min, op, valNum) : numCompare(Math.max(r.va_max || 0, r.vb_max || 0, r.vc_max || 0), op === ':' ? '>=' : op, valNum));
          continue;
        }
        if (['lap', 'tansuat', 'freq'].includes(key)) {
          filters.push(r => foldVi(r.recurrence_level).includes(valRaw) || (valRaw === 'kinh_nien' && r.recurrence_level === 'Lặp lại thường xuyên'));
          continue;
        }
        if (['ngay', 'days'].includes(key) && !isNaN(valNum)) {
          filters.push(r => numCompare(r.days_full_load, op === ':' ? '>=' : op, valNum));
          continue;
        }
        if (['chuoi', 'streak'].includes(key) && !isNaN(valNum)) {
          filters.push(r => numCompare(r.max_streak_full, op === ':' ? '>=' : op, valNum));
          continue;
        }
        if (['tg', 'thoigian'].includes(key) && !isNaN(valNum)) {
          filters.push(r => numCompare(r.freq_sample_pct, op === ':' ? '>=' : op, valNum));
          continue;
        }
        if (['ngay_i', 'days_i'].includes(key) && !isNaN(valNum)) {
          filters.push(r => numCompare(r.days_i_overload, op === ':' ? '>=' : op, valNum));
          continue;
        }
        if (['itb', 'iavg'].includes(key) && !isNaN(valNum)) {
          filters.push(r => numCompare(r.i_avg_pct, op === ':' ? '>=' : op, valNum));
          continue;
        }
        if (['lech_ap', 'udev'].includes(key) && !isNaN(valNum)) {
          filters.push(r => numCompare(r.u_dev_pct, op === ':' ? '>=' : op, valNum));
          continue;
        }
      }
      if (fTok === 'trungtinh') { filters.push(r => r.neutral_shift_flag === true); continue; }
      if (fTok === 'mat_ap') { filters.push(r => r.has_outage_dip === true); continue; }
      if (fTok === 'gayquatai') { filters.push(r => (r.i_pct || 0) >= 100 && r.io_pct > 15 && r.loai_mba !== '1 pha'); continue; }
      if (fTok === 'kinhnien247') { filters.push(r => r.unb_pattern === 'Lệch kinh niên 24/7'); continue; }

      // Shorthand engineer flags
      if (fTok === '1pha' || fTok === '1p') { filters.push(r => r.loai_mba === '1 pha'); continue; }
      if (fTok === '3pha' || fTok === '3p') { filters.push(r => r.loai_mba === '3 pha'); continue; }
      if (fTok === 'rf' || fTok === 'spider') { filters.push(r => r.he_thong === 'RF'); continue; }
      if (fTok === 'dspm') { filters.push(r => r.he_thong === 'DSPM'); continue; }
      if (fTok === 'dubu') { filters.push(r => r.tinh_trang_cspk === 'Dư bù'); continue; }
      if (fTok === 'thieubu') { filters.push(r => r.tinh_trang_cspk === 'Thiếu bù'); continue; }
      if (fTok === 'codanbu' || fTok === 'danbu') { filters.push(r => r.vi_tri_bu === 'Có dàn bù' || r.has_bu_ha === true); continue; }
      if (fTok === 'matpha' || fTok === 'hongti') { filters.push(r => String(r.danh_gia_mcb || '').includes('mất pha')); continue; }
      if (fTok === 'quatai') { filters.push(r => r.danh_gia_smax === 'Quá tải' || String(r.qua_tai_cuon_day || '').includes('Quá tải')); continue; }
      if (fTok === 'daytai') { filters.push(r => r.danh_gia_smax === 'Đầy tải'); continue; }
      if (fTok === 'quaap') { filters.push(r => String(r.danh_gia_u || '').includes('Quá áp') || String(r.danh_gia_u || '').includes('Cao áp')); continue; }
      if (fTok === 'thapap') { filters.push(r => String(r.danh_gia_u || '').includes('Thấp áp')); continue; }
      if (fTok === 'nguycap') { filters.push(r => r.risk_level === 'Nguy cấp'); continue; }
      if (fTok === 'canhbao') { filters.push(r => r.risk_level === 'Cảnh báo'); continue; }
      if (fTok === 'trongma') { filters.push(r => !(r.ma_diem_do || '').trim()); continue; }

      textTokens.push(fTok);
    }

    return { empty: false, filters, textTokens, multiCodes: null, raw: trimmed };
  };

  window.matchSmartRow = function matchSmartRow(row, parsed) {
    if (!parsed || parsed.empty) return true;
    const codeCompact = compactVi(row.ma_diem_do);
    const mpCompact = compactVi(row.tba_xt || row.ma_phu);
    if (parsed.multiCodes) {
      return parsed.multiCodes.has(codeCompact) || (mpCompact && parsed.multiCodes.has(mpCompact));
    }
    for (const fn of parsed.filters) {
      if (!fn(row)) return false;
    }
    if (parsed.textTokens.length) {
      const nameStr = `${row.ten_dstb || row.ten_tba || ''} ${row.evn_ten || ''} ${row.tai_san || ''} ${row.note || ''}`;
      const codeStr = `${row.ma_diem_do || ''} ${row.tba_xt || row.ma_phu || ''} ${row.xt || ''}`;
      const nameFold = foldVi(nameStr);
      const codeFold = foldVi(codeStr);
      const allFold = `${nameFold} ${codeFold}`;
      const allComp = compactVi(`${nameStr} ${codeStr}`);
      const isMulti = parsed.textTokens.length >= 2;
      const escRe = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      for (const t of parsed.textTokens) {
        const tc = compactVi(t);
        if (isMulti && /^\d+$/.test(t)) {
          // In multi-word queries like "Phú Hạnh 5", match standalone number "5" in name/ma_phu, not inside "PC08EE05..."
          const numRe = new RegExp(`(?:^|[^0-9])${escRe(t)}(?:[^0-9]|$)`);
          if (!numRe.test(nameFold) && !numRe.test(foldVi(row.tba_xt || row.ma_phu || ''))) return false;
        } else if (isMulti && /^[a-z]{2,}$/.test(t)) {
          // Match word start so "hanh" matches "Hạnh", not "Thanh" / "Thạnh"
          const wordRe = new RegExp(`(?:^|[^a-z0-9])${escRe(t)}`);
          if (!wordRe.test(allFold)) return false;
        } else {
          if (!allFold.includes(t) && (!tc || !allComp.includes(tc))) return false;
        }
      }
    }
    return true;
  };

  window.highlightMatch = function highlightMatch(text, rawQuery) {
    const s = String(text ?? '');
    if (!rawQuery || !s) return escHtml(s);
    const parsed = typeof rawQuery === 'string' ? parseSmartQuery(rawQuery) : rawQuery;
    if (parsed.empty) return escHtml(s);
    const terms = [];
    if (parsed.multiCodes) parsed.multiCodes.forEach(c => { if (c.length >= 2) terms.push(c); });
    else parsed.textTokens.forEach(t => { if (t.length >= 2) terms.push(t); });
    if (!terms.length) return escHtml(s);

    // Map each char in original string to folded char offsets for safe accent-insensitive highlight
    const sFold = foldVi(s);
    let idx = -1, len = 0;
    for (const term of terms) {
      const pos = sFold.indexOf(term);
      if (pos >= 0) { idx = pos; len = term.length; break; }
    }
    if (idx < 0) return escHtml(s);
    // Approximate mapping works cleanly for Latin/Vietnamese precomposed text; normalize display string cleanly to NFC
    const nfc = s.normalize('NFC');
    const nfcFold = foldVi(nfc);
    const p2 = nfcFold.indexOf(terms.find(t => nfcFold.includes(t)) || '');
    if (p2 < 0) return escHtml(s);
    const tFound = terms.find(t => nfcFold.includes(t));
    const end = Math.min(nfc.length, p2 + tFound.length);
    return escHtml(nfc.slice(0, p2)) + `<mark class="bg-[#FFF200]/80 text-slate-900 rounded px-0.5 font-bold">${escHtml(nfc.slice(p2, end))}</mark>` + escHtml(nfc.slice(end));
  };

  // Floating shared popover anchored cleanly below active search box (never clipped by sticky/overflow containers)
  let popEl = null;
  let activeCfg = null;
  function ensurePopover() {
    if (popEl) return popEl;
    popEl = document.createElement('div');
    popEl.id = 'smartSearchPopover';
    popEl.className = 'hidden fixed z-[9998] bg-white rounded-xl shadow-2xl border border-slate-200 overflow-hidden text-xs';
    popEl.style.width = 'min(520px, calc(100vw - 24px))';
    document.body.appendChild(popEl);
    document.addEventListener('mousedown', (e) => {
      if (!popEl || popEl.classList.contains('hidden')) return;
      if (popEl.contains(e.target)) return;
      if (activeCfg && activeCfg.input.contains(e.target)) return;
      popEl.classList.add('hidden');
    });
    return popEl;
  }

  function positionPopover(input) {
    const el = ensurePopover();
    const r = input.getBoundingClientRect();
    const pw = Math.min(520, window.innerWidth - 24);
    let left = r.right - pw;
    if (left < 12) left = Math.max(12, r.left);
    if (left + pw > window.innerWidth - 12) left = window.innerWidth - pw - 12;
    let top = r.bottom + 6;
    if (top + 340 > window.innerHeight) top = Math.max(8, r.top - 340);
    el.style.left = `${left}px`;
    el.style.top = `${top}px`;
    el.classList.remove('hidden');
  }

  function renderPopover(cfg) {
    activeCfg = cfg;
    const q = cfg.input.value.trim();
    const el = ensurePopover();
    const saved = getSavedList();
    const recent = getRecentList();
    const sourceRows = cfg.isMaster ? (typeof masterItems !== 'undefined' ? masterItems : []) : (typeof allTba !== 'undefined' ? allTba : []);
    const parsed = parseSmartQuery(q);

    const syntaxChips = ['xt:476', 'tải>80', 'io>30', 'sk<65', 'cos<0.85', 'i>100', '1pha', 'rf', 'dubu', 'matpha'];
    let html = `<div class="px-3 py-2 bg-[#EFF5FF] border-b border-blue-200 flex flex-wrap items-center justify-between gap-1.5">
      <span class="font-bold text-[#164397] text-[11px]">Cú pháp VIPPRO • Dán nhiều mã từ Excel được</span>
      <span class="text-[10px] text-slate-500">Enter: Lọc bảng • Ctrl+K: Tìm toàn hệ thống</span>
    </div>`;

    if (!q) {
      html += `<div class="p-3 space-y-3 max-h-80 overflow-y-auto">
        <div>
          <div class="text-[10px] font-bold uppercase text-slate-400 mb-1.5">Gợi ý cú pháp bấm nhanh</div>
          <div class="flex flex-wrap gap-1">${syntaxChips.map(c => `<button type="button" data-ss-fill="${escHtml(c)}" class="px-2 py-0.5 rounded bg-slate-100 hover:bg-blue-100 text-[#164397] font-mono font-semibold border border-slate-200" data-tip="Điền nhanh từ khóa tìm kiếm này vào ô tìm kiếm.">${c}</button>`).join('')}</div>
        </div>`;
      if (saved.length) {
        html += `<div>
          <div class="text-[10px] font-bold uppercase text-amber-600 mb-1">⭐ Nhóm đã lưu (${saved.length})</div>
          <div class="space-y-1">${saved.map(s => `<div class="flex items-center justify-between gap-2 px-2 py-1 rounded-lg bg-amber-50/70 hover:bg-amber-100 border border-amber-200/70">
            <button type="button" data-ss-fill="${escHtml(s.query)}" class="text-left flex-1 font-semibold text-slate-800 truncate" data-tip="Điền nhanh từ khóa tìm kiếm này vào ô tìm kiếm.">${escHtml(s.name)} <span class="font-mono text-[10px] text-slate-500 ml-1">${escHtml(s.query)}</span></button>
            <button type="button" data-ss-delsave="${escHtml(s.id)}" class="text-rose-500 hover:text-rose-700 font-bold px-1" data-tip="Xóa tìm kiếm đã lưu này.">✕</button>
          </div>`).join('')}</div>
        </div>`;
      }
      if (recent.length) {
        html += `<div>
          <div class="text-[10px] font-bold uppercase text-slate-400 mb-1">🕒 Tìm gần đây</div>
          <div class="flex flex-wrap gap-1">${recent.map(r => `<button type="button" data-ss-fill="${escHtml(r)}" class="px-2 py-1 rounded-md bg-slate-50 hover:bg-sky-50 border border-slate-200 text-slate-700 font-medium" data-tip="Điền nhanh từ khóa tìm kiếm này vào ô tìm kiếm.">${escHtml(r)}</button>`).join('')}</div>
        </div>`;
      }
      html += `</div>`;
    } else {
      const matched = sourceRows.filter(r => matchSmartRow(r, parsed));
      const topStations = matched.slice(0, 7);
      const xtSet = [...new Set(sourceRows.map(r => r.xt).filter(x => x && (foldVi(x).includes(foldVi(q)) || compactVi(x).includes(compactVi(q)))))].slice(0, 4);
      const isSaved = saved.some(s => s.query === q);

      html += `<div class="p-2.5 space-y-2 max-h-80 overflow-y-auto">
        <div class="flex items-center justify-between px-1 text-[11px]">
          <span class="font-bold text-slate-700">${parsed.multiCodes ? `Đang đối chiếu <b>${parsed.multiCodes.size}</b> mã dán từ Excel` : `Tìm thấy <b class="text-[#164397]">${matched.length}</b> kết quả phù hợp`}</span>
          <button type="button" data-ss-save="${escHtml(q)}" class="px-2 py-0.5 rounded border ${isSaved ? 'bg-amber-100 border-amber-300 text-amber-800' : 'bg-white border-slate-300 text-slate-700 hover:bg-amber-50'} font-semibold" data-tip="Lưu lại từ khóa tìm kiếm này để dùng nhanh lần sau.">${isSaved ? '★ Đã ghim' : '☆ Lưu bộ tìm'}</button>
        </div>`;

      if (!cfg.isMaster && xtSet.length) {
        html += `<div class="pt-1 border-t border-slate-100">
          <div class="text-[10px] font-bold uppercase text-slate-400 px-1 mb-1">Xuất tuyến khớp (nhấp để soi XT 360°)</div>
          <div class="flex flex-wrap gap-1.5 px-1">${xtSet.map(xt => `<button type="button" data-ss-feeder="${escHtml(xt)}" class="px-2.5 py-1 rounded-lg bg-sky-50 hover:bg-sky-100 text-[#164397] border border-sky-200 font-bold" data-tip="Lọc nhanh toàn bộ các TBA thuộc xuất tuyến này.">🗼 ${highlightMatch(xt, q)}</button>`).join('')}</div>
        </div>`;
      }

      if (topStations.length) {
        html += `<div class="pt-1 border-t border-slate-100">
          <div class="text-[10px] font-bold uppercase text-slate-400 px-1 mb-1">${cfg.isMaster ? 'TBA Master khớp (nhấp sửa chi tiết)' : 'Trạm biến áp khớp (nhấp mở Hồ sơ TBA 360°)'}</div>
          <div class="divide-y divide-slate-100">${topStations.map(r => {
            const code = r.ma_diem_do || '—';
            const name = r.ten_dstb || r.ten_tba || '—';
            const mp = r.tba_xt || r.ma_phu || '—';
            const extra = cfg.isMaster
              ? `<span class="text-[10px] text-slate-500">${escHtml(r.xt || '')} • ${r.sdm ?? '—'} kVA</span>`
              : `<span class="font-bold num ${r.mang_tai_pct >= 100 ? 'text-rose-600' : r.mang_tai_pct >= 80 ? 'text-amber-600' : 'text-emerald-700'}">${r.mang_tai_pct ?? '—'}%</span>`;
            const act = cfg.isMaster ? `data-ss-master-id="${r.id}"` : `data-ss-open="${escHtml(r.he_thong)}|${escHtml(code)}"`;
            return `<button type="button" ${act} class="w-full text-left px-2 py-1.5 hover:bg-sky-50 flex items-center justify-between gap-2 rounded-lg" data-tip="Thực hiện thao tác: •.">
              <div class="min-w-0">
                <div class="font-semibold text-slate-800">${highlightMatch(name, q)} <span class="text-[10px] font-mono text-slate-500 ml-1">${highlightMatch(mp, q)}</span></div>
                <div class="text-[10px] text-slate-500 font-mono">${highlightMatch(code, q)} • ${highlightMatch(r.xt || '', q)}</div>
              </div>
              <div class="shrink-0 flex items-center gap-1.5">${!cfg.isMaster && r.health_score !== undefined ? healthPill(r.health_score) : ''}${extra}</div>
            </button>`;
          }).join('')}</div>
        </div>`;
      } else {
        html += `<div class="p-3 text-center text-slate-400">Không có trạm nào khớp — thử bỏ dấu hoặc kiểm tra lại cú pháp (vd: <span class="font-mono">xt:476 tải&gt;80</span>)</div>`;
      }
      html += `</div>`;
    }

    el.innerHTML = html;
    el.querySelectorAll('[data-ss-fill]').forEach(btn => {
      btn.onclick = () => {
        const val = btn.getAttribute('data-ss-fill');
        const cur = cfg.input.value.trim();
        // If clicking syntax chip inside empty input vs non-empty
        cfg.input.value = (cur && syntaxChips.includes(val) && !cur.includes(val)) ? `${cur} ${val}` : val;
        pushRecentSearch(cfg.input.value);
        cfg.onApply();
        renderPopover(cfg);
      };
    });
    el.querySelectorAll('[data-ss-save]').forEach(btn => {
      btn.onclick = () => {
        const qSave = btn.getAttribute('data-ss-save');
        const list = getSavedList();
        const existsIdx = list.findIndex(x => x.query === qSave);
        if (existsIdx >= 0) list.splice(existsIdx, 1);
        else {
          const label = prompt('Đặt tên ngắn cho nhóm tìm kiếm yêu thích này:', qSave);
          if (!label) return;
          list.unshift({ id: String(Date.now()), name: label.trim(), query: qSave });
        }
        setSavedList(list);
        renderPopover(cfg);
      };
    });
    el.querySelectorAll('[data-ss-delsave]').forEach(btn => {
      btn.onclick = () => {
        const id = btn.getAttribute('data-ss-delsave');
        setSavedList(getSavedList().filter(x => x.id !== id));
        renderPopover(cfg);
      };
    });
    el.querySelectorAll('[data-ss-open]').forEach(btn => {
      btn.onclick = () => {
        const [ht, code] = btn.getAttribute('data-ss-open').split('|');
        pushRecentSearch(cfg.input.value);
        popEl.classList.add('hidden');
        if (typeof openDrawer === 'function') openDrawer(ht, code);
      };
    });
    el.querySelectorAll('[data-ss-feeder]').forEach(btn => {
      btn.onclick = () => {
        const xt = btn.getAttribute('data-ss-feeder');
        pushRecentSearch(cfg.input.value);
        popEl.classList.add('hidden');
        if (typeof openFeederDrawer === 'function') openFeederDrawer(xt);
      };
    });
    el.querySelectorAll('[data-ss-master-id]').forEach(btn => {
      btn.onclick = () => {
        const id = parseInt(btn.getAttribute('data-ss-master-id'), 10);
        popEl.classList.add('hidden');
        if (typeof openMasterModal === 'function') openMasterModal(id);
      };
    });

    positionPopover(cfg.input);
  }

  window.updateSmartSearchBadge = function updateSmartSearchBadge(inputId, count, total) {
    const input = document.getElementById(inputId);
    if (!input || !input.parentElement) return;
    const clr = input.parentElement.querySelector('[data-ss-clear]');
    const cnt = input.parentElement.querySelector('[data-ss-count]');
    const hasQ = Boolean(input.value.trim());
    if (clr) clr.classList.toggle('hidden', !hasQ);
    if (cnt) {
      cnt.classList.toggle('hidden', !hasQ);
      cnt.textContent = `${count}/${total}`;
    }
  };

  window.attachSmartSearch = function attachSmartSearch(inputId, opts) {
    const input = document.getElementById(inputId);
    if (!input || input.dataset.ssBound) return;
    input.dataset.ssBound = '1';

    // Wrap input cleanly with Clear button & live count pill without breaking parent flex layout
    const wrap = document.createElement('div');
    wrap.className = 'relative inline-flex items-center';
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);
    input.classList.add('pr-16');

    const countSpan = document.createElement('span');
    countSpan.setAttribute('data-ss-count', '1');
    countSpan.className = 'hidden absolute right-6 text-[10px] font-bold text-[#164397] bg-blue-50 px-1 rounded pointer-events-none num';
    wrap.appendChild(countSpan);

    const clrBtn = document.createElement('button');
    clrBtn.type = 'button';
    clrBtn.setAttribute('data-ss-clear', '1');
    clrBtn.title = 'Xóa tìm kiếm';
    clrBtn.textContent = '✕';
    clrBtn.className = 'hidden absolute right-1.5 text-slate-400 hover:text-rose-600 text-xs font-bold px-1';
    clrBtn.onclick = () => {
      input.value = '';
      opts.onApply();
      input.focus();
      renderPopover(cfg);
    };
    wrap.appendChild(clrBtn);

    const cfg = { input, ...opts };
    input.addEventListener('focus', () => renderPopover(cfg));
    input.addEventListener('input', () => { opts.onApply(); renderPopover(cfg); });
    input.addEventListener('paste', (e) => {
      const txt = (e.clipboardData || window.clipboardData)?.getData('text');
      if (txt && txt.includes('\n')) {
        e.preventDefault();
        input.value = txt.split(/[\r\n]+/).map(s => s.trim()).filter(Boolean).join(', ');
        opts.onApply();
        renderPopover(cfg);
      }
    });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        pushRecentSearch(input.value);
        if (popEl) popEl.classList.add('hidden');
        opts.onApply();
      } else if (e.key === 'Escape' && popEl) {
        popEl.classList.add('hidden');
      }
    });
  };

  // GLOBAL COMMAND OMNI-SEARCH (Ctrl+K or /)
  let omniIdx = 0;
  let omniActions = [];

  window.openOmniSearch = function openOmniSearch() {
    const m = document.getElementById('cmdOmniModal');
    const inp = document.getElementById('omniInput');
    if (!m || !inp) return;
    m.classList.remove('hidden');
    inp.value = '';
    omniIdx = 0;
    renderOmniResults('');
    setTimeout(() => inp.focus(), 20);
  };

  window.closeOmniSearch = function closeOmniSearch() {
    const m = document.getElementById('cmdOmniModal');
    if (m) m.classList.add('hidden');
  };

  function runOmniItem(item) {
    closeOmniSearch();
    if (item.type === 'station') openDrawer(item.ht, item.code);
    else if (item.type === 'feeder') openFeederDrawer(item.xt);
    else if (item.type === 'tab') switchTab(item.tab);
    else if (item.type === 'filter_tba') {
      pushRecentSearch(item.query);
      switchTab('overview');
      const f = document.getElementById('fSearch');
      if (f) { f.value = item.query; resetPageAndRender(); }
    } else if (item.type === 'export') {
      document.getElementById('exportLink')?.click();
    }
  }

  window.renderOmniResults = function renderOmniResults(rawQ) {
    const body = document.getElementById('omniResults');
    if (!body) return;
    const q = (rawQ || '').trim();
    omniActions = [];

    const tabs = [
      { label: 'Mở Tab: Tổng quan & Sức khỏe', tab: 'exec' },
      { label: 'Mở Tab: 1. Mang tải & Đỉnh tải MBA', tab: 'overview' },
      { label: 'Mở Tab: 2. Cảnh báo Quá tải Cuộn dây (Iđm)', tab: 'overload' },
      { label: 'Mở Tab: 3. Giám sát Điện áp TBA', tab: 'voltage' },
      { label: 'Mở Tab: 4. Mất cân bằng pha (Io%)', tab: 'unbalance' },
      { label: 'Mở Tab: 5. CSPK Xuất tuyến & KPI', tab: 'cspk-xt' },
      { label: 'Mở Tab: 6. Chi tiết Bù CSPK TBA', tab: 'cspk-tba' },
      { label: 'Mở Tab: Master DU LIEU TBA (Thêm/Sửa thủ công)', tab: 'master' },
      { label: 'Mở Tab: Đồng bộ EVN, Bronze Parquet & Lịch 06:00', tab: 'sync' },
    ];

    if (!q) {
      getSavedList().slice(0, 5).forEach(s => omniActions.push({ type: 'filter_tba', query: s.query, title: `⭐ ${s.name}`, sub: `Bộ tìm đã lưu: ${s.query}`, right: 'Lọc Tab 1' }));
      getRecentList().slice(0, 4).forEach(r => omniActions.push({ type: 'filter_tba', query: r, title: `🕒 ${r}`, sub: 'Tìm kiếm gần đây', right: 'Lọc Tab 1' }));
      tabs.forEach(t => omniActions.push({ type: 'tab', tab: t.tab, title: t.label, sub: 'Chuyển nhanh màn hình', right: 'Tab' }));
      omniActions.push({ type: 'export', title: '📥 Xuất Báo cáo Excel Toàn kỳ', sub: 'Tải xuống file .xlsx hiện hành', right: 'Excel' });
    } else {
      const parsed = parseSmartQuery(q);
      omniActions.push({ type: 'filter_tba', query: q, title: `🔍 Lọc bảng TBA với truy vấn: "${escHtml(q)}"`, sub: 'Áp dụng tìm kiếm / đa mã lên Tab 1. Mang tải & Đỉnh tải', right: 'Enter' });

      const fItems = (typeof feederData !== 'undefined' ? feederData.items : []) || [];
      fItems.filter(x => foldVi(x.xt).includes(foldVi(q)) || compactVi(x.xt).includes(compactVi(q))).slice(0, 4).forEach(x => {
        omniActions.push({ type: 'feeder', xt: x.xt, title: `🗼 Xuất tuyến ${x.xt} (${x.ma_diem_do})`, sub: `Thiếu Q: ${x.thieu_pct}% • Dư Q: ${x.du_pct}% • ${x.danh_gia}`, right: 'XT 360°' });
      });

      const tItems = (typeof allTba !== 'undefined' ? allTba : []) || [];
      tItems.filter(r => matchSmartRow(r, parsed)).slice(0, 10).forEach(r => {
        omniActions.push({
          type: 'station', ht: r.he_thong, code: r.ma_diem_do,
          title: `${r.ten_dstb} (${r.tba_xt || '—'})`,
          sub: `${r.ma_diem_do} • ${r.xt || ''} • ${r.he_thong} • Tải ${r.mang_tai_pct ?? '—'}% • SK ${r.health_score}`,
          right: 'TBA 360°',
        });
      });

      tabs.filter(t => foldVi(t.label).includes(foldVi(q))).slice(0, 4).forEach(t => {
        omniActions.push({ type: 'tab', tab: t.tab, title: t.label, sub: 'Chuyển màn hình', right: 'Tab' });
      });
    }

    omniIdx = Math.max(0, Math.min(omniIdx, Math.max(0, omniActions.length - 1)));
    body.innerHTML = omniActions.map((a, idx) => `
      <button type="button" data-omni-idx="${idx}" class="w-full text-left px-4 py-2.5 flex items-center justify-between gap-3 border-b border-slate-100 transition ${idx === omniIdx ? 'bg-[#EFF5FF] text-[#164397]' : 'hover:bg-slate-50 text-slate-800'}" data-tip="Mở ngay hồ sơ chi tiết hoặc chuyển tới TBA/Xuất tuyến này.">
        <div class="min-w-0">
          <div class="text-xs font-bold truncate">${a.title.startsWith('⭐') || a.title.startsWith('🕒') || a.title.startsWith('🔍') || a.title.startsWith('🗼') || a.title.startsWith('📥') || a.title.startsWith('Mở') ? a.title : highlightMatch(a.title, q)}</div>
          <div class="text-[11px] text-slate-500 truncate">${a.sub}</div>
        </div>
        <span class="shrink-0 px-2 py-0.5 rounded bg-white border border-slate-200 text-[10px] font-bold text-slate-600">${a.right}</span>
      </button>`).join('') || '<div class="p-6 text-center text-xs text-slate-400">Không tìm thấy kết quả phù hợp</div>';

    body.querySelectorAll('[data-omni-idx]').forEach(btn => {
      btn.onclick = () => runOmniItem(omniActions[parseInt(btn.getAttribute('data-omni-idx'), 10)]);
    });
  };

  window.initOmniSearch = function initOmniSearch() {
    const inp = document.getElementById('omniInput');
    if (inp && !inp.dataset.bound) {
      inp.dataset.bound = '1';
      inp.addEventListener('input', () => { omniIdx = 0; renderOmniResults(inp.value); });
      inp.addEventListener('paste', (e) => {
        const txt = (e.clipboardData || window.clipboardData)?.getData('text');
        if (txt && txt.includes('\n')) {
          e.preventDefault();
          inp.value = txt.split(/[\r\n]+/).map(s => s.trim()).filter(Boolean).join(', ');
          omniIdx = 0;
          renderOmniResults(inp.value);
        }
      });
      inp.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowDown') { e.preventDefault(); omniIdx = Math.min(omniActions.length - 1, omniIdx + 1); renderOmniResults(inp.value); }
        else if (e.key === 'ArrowUp') { e.preventDefault(); omniIdx = Math.max(0, omniIdx - 1); renderOmniResults(inp.value); }
        else if (e.key === 'Enter' && omniActions[omniIdx]) { e.preventDefault(); runOmniItem(omniActions[omniIdx]); }
        else if (e.key === 'Escape') closeOmniSearch();
      });
    }

    document.addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        openOmniSearch();
      } else if (e.key === '/' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) {
        e.preventDefault();
        openOmniSearch();
      }
    });
  };
})();
