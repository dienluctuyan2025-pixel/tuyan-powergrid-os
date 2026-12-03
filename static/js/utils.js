/* Shared state, formatters, badges, and instant EVN header tooltip (#thTooltip) */
let allTba = [], feederData = { kpi: {}, items: [] }, auditData = {};
let currentTab = 'exec', sysSeg = '', audMode = 'thieu', periodMode = '1m', execActionFilter = '';
let sortKey = 'health_score', sortAsc = true, page = 1, pageSize = 25;
let masterItems = [], mPage = 1, mPageSize = 25;
let xtStatusFilter = '';
const charts = {};

const fmt = (n, d = 2) => (n === null || n === undefined || isNaN(n)) ? '—' : Number(n).toLocaleString('vi-VN', { maximumFractionDigits: d });
const fmtFixed = (n, d = 1) => (n === null || n === undefined || isNaN(n)) ? '—' : Number(n).toLocaleString('vi-VN', { minimumFractionDigits: d, maximumFractionDigits: d });
const fmtDate = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
const fmtDt = (s) => {
  if (!s) return '—';
  const m = String(s).trim().match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?/);
  if (!m) return String(s);
  const d = `${m[3]}/${m[2]}/${m[1]}`;
  return m[4] ? `${d} ${m[4]}:${m[5]}` : d;
};
const fmtPeakHour = (h) => (h === null || h === undefined) ? '—' : `${String(h).padStart(2, '0')}h–${String((h + 1) % 24).padStart(2, '0')}h`;
const fmtTrend = (v) => {
  if (v === null || v === undefined) return '—';
  const s = fmt(Math.abs(v), 1);
  if (v > 5) return `<span class="text-[#ED1C24] font-bold">↗ +${s}% (Tăng)</span>`;
  if (v < -5) return `<span class="text-[#10B981] font-bold">↘ -${s}% (Giảm)</span>`;
  return `<span class="text-slate-500">→ ${v > 0 ? '+' : v < 0 ? '-' : ''}${s}% (Ổn định)</span>`;
};
const fmtCos = (c, ky) => {
  if (c === null || c === undefined) return '—';
  const cls = c < 0.85 ? 'text-[#ED1C24] font-bold' : (c < 0.90 ? 'text-[#F58220] font-bold' : 'text-[#10B981] font-bold');
  const kyTxt = (ky !== null && ky !== undefined) ? fmt(ky, 2) : '—';
  return `<span class="${cls}">${fmt(c, 2)}</span><span class="text-[10px] text-slate-400 font-normal ml-1">(Kỳ ${kyTxt})</span>`;
};
function recurrenceBadge(level) {
  if (!level || level === 'Không chạm ≥80%' || level === 'Đầu nguồn') return '<span class="text-slate-400">—</span>';
  if (level === 'Lặp lại thường xuyên') return '<span class="inline-block px-2 py-0.5 rounded-md border bg-rose-100 text-rose-800 border-rose-300 text-[11px] font-bold whitespace-nowrap">Lặp thường xuyên</span>';
  if (level === 'Lặp lại định kỳ') return '<span class="inline-block px-2 py-0.5 rounded-md border bg-amber-100 text-amber-800 border-amber-300 text-[11px] font-semibold whitespace-nowrap">Lặp định kỳ</span>';
  if (level === 'Đột biến đơn lẻ') return '<span class="inline-block px-2 py-0.5 rounded-md border bg-sky-50 text-sky-700 border-sky-200 text-[11px] font-semibold whitespace-nowrap">Đột biến</span>';
  if (level === 'Non tải dài hạn') return '<span class="inline-block px-2 py-0.5 rounded-md border bg-slate-100 text-slate-600 border-slate-300 text-[11px] font-semibold whitespace-nowrap">Non tải dài hạn</span>';
  return badge(level);
}

function badge(text) {
  if (!text) return '—';
  const t = String(text).toLowerCase();
  let cls = 'bg-slate-100 text-slate-700 border-slate-200';
  if (t.includes('mất pha') || t.includes('hỏng ti')) cls = 'bg-purple-50 text-purple-700 border-purple-200';
  else if (t.includes('quá tải 1 pha') || t.includes('đầy tải') || t.includes('cao áp') || t.includes('dấu hiệu') || t.includes('thiếu bù') || t.includes('cần kiểm tra') || t === 'mất cân bằng pha' || t === 'theo dõi') cls = 'bg-amber-50 text-amber-700 border-amber-200';
  else if (t.includes('quá tải') || t.includes('cực đoan') || t.includes('thấp áp') || t.includes('vượt') || t.includes('xấu') || t.includes('dư bù') || t.includes('mất cân bằng pha lớn') || t.includes('lỗi') || t === 'cảnh báo' || t === 'nguy cấp') cls = 'bg-rose-50 text-rose-700 border-rose-200';
  else if (t.includes('bình thường') || t.includes('ổn định') || t === 'cân bằng pha' || t.includes('có dàn bù') || t === 'tốt') cls = 'bg-emerald-50 text-emerald-700 border-emerald-200';
  else if (t.includes('đầu nguồn') || t.includes('trung/cao') || t.includes('1 pha')) cls = 'bg-sky-50 text-sky-700 border-sky-200';
  return `<span class="inline-block px-2 py-0.5 rounded-md border ${cls} text-[11px] font-semibold whitespace-nowrap">${text}</span>`;
}

function healthPill(score) {
  const col = score >= 82 ? 'bg-emerald-100 text-emerald-800 border-emerald-300' : score >= 65 ? 'bg-amber-100 text-amber-800 border-amber-300' : 'bg-rose-100 text-rose-800 border-rose-300';
  return `<span class="inline-block px-2 py-0.5 rounded-full border ${col} font-extrabold num">${score}</span>`;
}

const htPill = (ht) => `<span class="inline-block px-1.5 py-0.5 rounded text-[10px] font-bold ${ht === 'DSPM' ? 'bg-[#164397]/10 text-[#164397]' : 'bg-[#F58220]/15 text-[#b45309]'}">${ht}</span>`;

function initHeaderTooltips() {
  if (document.getElementById('thTooltip')) return;
  const tipEl = document.createElement('div');
  tipEl.id = 'thTooltip';
  tipEl.className = 'hidden fixed z-[9999] max-w-xs px-3 py-2 rounded-lg bg-[#0F2F52] text-white text-[11px] leading-relaxed shadow-xl border border-[#164397] pointer-events-none';
  document.body.appendChild(tipEl);

  const posTip = (rect) => {
    tipEl.classList.remove('hidden');
    const tw = tipEl.offsetWidth || 260, thH = tipEl.offsetHeight || 60;
    let left = rect.left + rect.width / 2 - tw / 2;
    left = Math.max(8, Math.min(window.innerWidth - tw - 8, left));
    let top = rect.bottom + 6;
    if (top + thH > window.innerHeight - 8) top = Math.max(8, rect.top - thH - 6);
    tipEl.style.left = `${left}px`;
    tipEl.style.top = `${top}px`;
  };

  let tipAt = 0, lastEl = null;
  const resolveEl = (target) => {
    if (!target || typeof target.closest !== 'function') return null;
    const direct = target.closest('[data-tip]');
    if (direct) return direct;
    const titledBtn = target.closest('button[title], a[title]');
    if (titledBtn && titledBtn.getAttribute('title')) {
      titledBtn.dataset.tip = titledBtn.getAttribute('title');
      titledBtn.removeAttribute('title');
      return titledBtn;
    }
    return null;
  };
  const showTip = (el) => {
    if (!el || !el.dataset.tip) return;
    lastEl = el;
    tipAt = Date.now();
    const rawLabel = (el.dataset.tipTitle || el.textContent || '').replace(/[▲▼]/g, '').trim();
    const label = rawLabel.length > 60 ? rawLabel.slice(0, 57) + '...' : rawLabel;
    tipEl.innerHTML = (label ? `<div class="font-bold text-[#FFF200] mb-0.5">${label}</div>` : '')
      + `<div class="text-slate-100">${el.dataset.tip}</div>`;
    posTip(el.getBoundingClientRect());
  };

  document.addEventListener('mouseover', (e) => showTip(resolveEl(e.target)));
  document.addEventListener('mousemove', (e) => {
    const el = resolveEl(e.target);
    if (!el) { if (!tipEl.classList.contains('hidden')) tipEl.classList.add('hidden'); lastEl = null; return; }
    if (el !== lastEl || tipEl.classList.contains('hidden')) showTip(el);
  });
  document.addEventListener('mouseout', (e) => {
    const el = resolveEl(e.target);
    if (!el) return;
    if (e.relatedTarget && el.contains(e.relatedTarget)) return;
    lastEl = null;
    tipEl.classList.add('hidden');
  });
  document.addEventListener('scroll', () => { if (Date.now() - tipAt > 200) tipEl.classList.add('hidden'); }, true);
}
