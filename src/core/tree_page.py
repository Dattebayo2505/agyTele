"""HTML template for the `/tree` page: one offline, self-contained mobile document.

`render_html` fills two tokens with `str.replace`: `__TITLE__` (HTML-escaped folder
name) and `__TREE_DATA__` (the JSON payload, every `<` written as `\\u003c`).
"""

PAGE_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<title>__TITLE__</title>
<style>
:root{--sans:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;--mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
*{box-sizing:border-box}
body{margin:0;background:#111418;color:#e6e9ed;font-family:var(--sans)}
button{font-family:var(--sans);cursor:pointer}
[hidden]{display:none!important}
.wrap{max-width:720px;margin:0 auto}
.head{position:sticky;top:0;z-index:2;padding:20px 16px 10px;display:flex;flex-direction:column;gap:6px;background:#181c21;border-bottom:1px solid #262c33}
.top{display:flex;align-items:center;justify-content:space-between;gap:8px}
h1{margin:0;font-size:30px;line-height:1.05;letter-spacing:-.02em;font-weight:700;overflow-wrap:anywhere}
.tb{height:30px;display:inline-flex;align-items:center;gap:6px;padding:0 10px;border-radius:8px;border:1px solid #333b44;background:transparent;color:#c9d1d9;font-size:13px;font-weight:500;flex:none}
.tb[aria-pressed="true"]{border-color:#6cb6ff;background:#6cb6ff;color:#111418}
.summary{font-size:13px;color:#9aa3ad}
.mono{font-family:var(--mono);color:#c9d1d9}
.counts{display:flex;flex-wrap:wrap;column-gap:14px;font-size:13px;color:#c9d1d9}
.counts b{font-weight:600}
.banner{padding:6px 10px;border-radius:8px;background:#3a2a12;color:#f7cf6b;font-size:13px}
.sr{position:absolute;left:-9999px}
.search{margin-top:6px;height:40px;width:100%;border:1px solid #333b44;border-radius:10px;padding:0 12px;font:16px var(--sans);color:#e6e9ed;background:#111418}
.search::placeholder{color:#7d8792}
.bar{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:2px}
.chips{display:flex;gap:6px}
.chip{height:28px;padding:0 10px;border-radius:999px;border:1px solid #333b44;background:transparent;color:#c9d1d9;font-size:13px;font-weight:500}
.chip[aria-pressed="true"]{border-color:#e6e9ed;background:#e6e9ed;color:#111418}
.seg{display:flex;gap:2px;padding:2px;border-radius:8px;background:#232931}
.seg button{height:26px;padding:0 10px;border:0;border-radius:6px;background:transparent;color:#c9d1d9;font-size:13px;font-weight:500}
.seg button[aria-checked="true"]{background:#e6e9ed;color:#111418}
.list{padding:4px 0 84px}
.row{width:100%;min-height:40px;display:flex;align-items:center;gap:8px;border:0;text-align:left;color:#e6e9ed;padding:0 14px 0 12px;
  background:repeating-linear-gradient(90deg,transparent 0 17px,#262c33 17px 18px) no-repeat 3px 0/var(--gw,0px) 100%,var(--bg,transparent);
  -webkit-touch-callout:none;-webkit-user-select:none;user-select:none;touch-action:manipulation}
.row.picked{--bg:#1d2a36}
.row:focus-visible,.chip:focus-visible,.seg button:focus-visible,.search:focus-visible,.tb:focus-visible,.btn:focus-visible{outline:2px solid #6cb6ff;outline-offset:-2px}
.check{flex:none;width:18px;height:18px;border-radius:5px;border:2px solid #4a525b;display:inline-flex;align-items:center;justify-content:center}
.picked .check{border-color:#6cb6ff;background:#6cb6ff}
.chev{flex:none;color:#7d8792;transition:transform .15s}
.chev.open{transform:rotate(90deg)}
.chev.repo{opacity:.35}
.folder{flex:none;color:#8b98a8}
.gap{flex:none;width:16px}
.tile{flex:none;width:18px;height:18px;border-radius:4px;display:inline-flex;align-items:center;justify-content:center;font:600 9px var(--mono);color:#111418}
.name{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font:400 14px var(--mono)}
.dir .name{font-weight:500}
.dot{flex:none;width:8px;height:8px;border-radius:50%;background:#f0b429}
.meta{flex:none;font:13px var(--mono);color:#8a939d;white-space:nowrap}
.badge{flex:none;width:20px;height:20px;border-radius:5px;display:inline-flex;align-items:center;justify-content:center;font:600 12px var(--mono);border:1px solid}
.empty{padding:32px 16px;text-align:center;font-size:15px;color:#9aa3ad}
.foot{padding:14px 16px 0;font-size:13px;color:#7d8792}
.float{position:fixed;left:12px;right:12px;max-width:696px;margin:0 auto;z-index:3}
.selbar{bottom:12px;padding:6px 6px 6px 14px;border-radius:12px;background:#e6e9ed;color:#111418;display:flex;align-items:center;gap:6px}
.selbar span{flex:1;font-size:14px;font-weight:500}
.btn{height:32px;padding:0 10px;border:0;border-radius:8px;background:transparent;color:#111418;font-size:14px;font-weight:500}
.btn.dark{padding:0 12px;background:#111418;color:#e6e9ed;font-weight:600}
.toast{bottom:52px;padding:12px 14px;border-radius:12px;background:#2b323a;color:#e6e9ed;font-size:14px;display:flex;gap:8px;align-items:center;box-shadow:0 6px 20px rgba(0,0,0,.4)}
.selecting .toast{bottom:66px}
.toast span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.toast b{font-weight:500;font-family:var(--mono)}
.offscreen{position:fixed;top:0;left:-9999px;opacity:0}
.dlg{position:fixed;inset:0;z-index:4;background:rgba(0,0,0,.6);display:flex;align-items:center;justify-content:center;padding:16px}
.dlg-box{width:100%;max-width:520px;padding:16px;border-radius:12px;background:#181c21;border:1px solid #333b44;display:flex;flex-direction:column;gap:10px}
.dlg-box p{margin:0;font-size:14px;color:#c9d1d9}
.dlg-box textarea{width:100%;min-height:96px;padding:10px;border:1px solid #333b44;border-radius:8px;background:#111418;color:#e6e9ed;font:14px var(--mono);resize:vertical}
.dlg-box .btn{align-self:flex-end;background:#e6e9ed}
</style>
</head>
<body>
<div class="wrap">
  <header class="head">
    <div class="top">
      <h1 id="root"></h1>
      <button type="button" class="tb" id="sel-toggle" aria-pressed="false">
        <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><rect x="1.5" y="2" width="5" height="5" rx="1" fill="none" stroke="currentColor" stroke-width="1.4"/><path d="M2.8 4.5l1 1 1.6-1.8" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"/><rect x="1.5" y="9" width="5" height="5" rx="1" fill="none" stroke="currentColor" stroke-width="1.4"/><path d="M9 4.5h5.5M9 11.5h5.5" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>
        <span id="sel-label">Select</span>
      </button>
    </div>
    <div class="summary" id="summary"></div>
    <div class="counts" id="counts" hidden>
      <span><b style="color:#f0b429" id="c-m"></b> modified</span>
      <span><b style="color:#4cc38a" id="c-u"></b> untracked</span>
      <span><b style="color:#9aa3ad" id="c-i"></b> git-ignored</span>
    </div>
    <div class="banner" id="truncated" hidden>List was cut short at 20,000 entries.</div>
    <label for="q" class="sr">Search files</label>
    <input id="q" class="search" type="search" placeholder="Search by name" autocomplete="off">
    <div class="bar">
      <div class="chips" role="group" aria-label="Filter">
        <button type="button" class="chip" id="f-all" aria-pressed="true">All</button>
        <button type="button" class="chip" id="f-changed" aria-pressed="false"></button>
      </div>
      <div class="seg" role="radiogroup" aria-label="Copy as">
        <button type="button" role="radio" data-fmt="path" aria-checked="true">Path</button>
        <button type="button" role="radio" data-fmt="at" aria-checked="false">@mention</button>
      </div>
    </div>
  </header>
  <main class="list">
    <div id="rows"></div>
    <div class="empty" id="empty" hidden>Nothing here matches.</div>
    <div class="foot" id="skipped" hidden></div>
  </main>
</div>
<div class="float selbar" id="selbar" hidden>
  <span id="sel-count"></span>
  <button type="button" class="btn" id="sel-clear">Clear</button>
  <button type="button" class="btn dark" id="sel-copy">Copy</button>
</div>
<div class="float toast" id="toast" role="status" hidden>
  <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true" style="flex:none;color:#4cc38a"><path d="M3 8.5l3 3 7-7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>
  <span>Copied <b id="toast-text"></b></span>
</div>
<div class="dlg" id="dlg" role="dialog" aria-modal="true" aria-labelledby="dlg-title" hidden>
  <div class="dlg-box">
    <p id="dlg-title">Copying is blocked here. Select the text and copy it yourself.</p>
    <textarea id="dlg-text" readonly></textarea>
    <button type="button" class="btn" id="dlg-close">Close</button>
  </div>
</div>
<script>
const DATA = __TREE_DATA__;
const META = DATA.meta;
const COLORS = { py: '#6aa7e0', md: '#aab4bf', json: '#e5c15a', yml: '#f08a5a', toml: '#d99a6c', lock: '#d99a6c', ps1: '#6cd09a', cmd: '#6cd09a', sh: '#6cd09a' };
const BADGE = { M: '#f0b429', U: '#4cc38a', I: '#7d8792', R: '#6b8fb8' };
const NAME = { M: '#f7cf6b', U: '#7ee0ad', I: '#7d8792' };
const ICONS = {
  check: '<svg width="11" height="11" viewBox="0 0 16 16" aria-hidden="true"><path d="M3 8.5l3 3 7-7" fill="none" stroke="#111418" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  chev: '<svg class="chev" width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M6 4l4 4-4 4" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  folder: '<svg class="folder" width="18" height="18" viewBox="0 0 20 20" aria-hidden="true"><path d="M2.5 5.5a1.5 1.5 0 0 1 1.5-1.5h4l1.6 2H16a1.5 1.5 0 0 1 1.5 1.5v7.5A1.5 1.5 0 0 1 16 16.5H4A1.5 1.5 0 0 1 2.5 15z" fill="currentColor"/></svg>',
};
for (const k in ICONS) {
  const t = document.createElement('template');
  t.innerHTML = ICONS[k];
  ICONS[k] = t.content.firstChild;
}

const $ = (id) => document.getElementById(id);
const state = { open: new Set(), q: '', changed: false, fmt: 'path', selecting: false, sel: new Set() };
let rows = [];

const isChange = (g) => g === 'M' || g === 'U';
const forced = () => !!state.q.trim() || state.changed;

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

function human(b) {
  const units = ['B', 'KB', 'MB', 'GB'];
  let i = 0;
  while (b >= 1024 && i < units.length - 1) { b /= 1024; i++; }
  return i ? b.toFixed(b < 10 ? 1 : 0) + ' ' + units[i] : b + ' B';
}

function asFmt(p, f) {
  const s = f === 'at' ? '@' + p : p;
  return s.includes(' ') ? '"' + s + '"' : s;
}

// One pass gives every node its relative path and marks folders holding M/U files.
let changedCount = 0;
(function prep(n, path) {
  n.p = path;
  for (const k of n.c || []) {
    prep(k, path ? path + '/' + k.n : k.n);
    if (k.d ? k.dirty : isChange(k.g)) n.dirty = true;
    if (!k.d && isChange(k.g)) changedCount++;
  }
})(DATA.tree, '');

function rowEl(r, i) {
  const { k, depth, open } = r;
  const picked = state.sel.has(k.p);
  const b = el('button', 'row' + (k.d ? ' dir' : '') + (picked ? ' picked' : ''));
  b.type = 'button';
  b.dataset.i = i;
  b.style.paddingLeft = 12 + depth * 18 + 'px';
  b.style.setProperty('--gw', depth * 18 + 'px');
  if (state.selecting) {
    b.setAttribute('aria-pressed', String(picked));
    b.append(el('span', 'check'));
    b.lastChild.append(ICONS.check.cloneNode(true));
  } else if (k.d && !k.r) {
    b.setAttribute('aria-expanded', String(open));
  }
  if (k.d) {
    const chev = ICONS.chev.cloneNode(true);
    chev.classList.toggle('open', open);
    chev.classList.toggle('repo', !!k.r);
    b.append(chev, ICONS.folder.cloneNode(true));
  } else {
    const ext = k.n.includes('.') ? k.n.split('.').pop().toLowerCase() : '';
    const tile = el('span', 'tile', (ext || 'f').slice(0, 2));
    tile.style.background = k.g === 'I' ? '#4a525b' : (Object.prototype.hasOwnProperty.call(COLORS, ext) ? COLORS[ext] : '#8b98a8');
    b.append(el('span', 'gap'), tile);
  }
  const name = el('span', 'name', k.n);
  name.style.color = NAME[k.g] || '#e6e9ed';
  b.append(name);
  if (k.d && k.dirty && !open) {
    b.append(el('span', 'dot'));
    b.lastChild.setAttribute('aria-label', 'has changes');
  }
  b.append(el('span', 'meta', k.r ? 'repo' : k.d ? String((k.c || []).length) : human(k.s || 0)));
  const code = k.r ? 'R' : k.g;
  if (code) {
    const badge = el('span', 'badge', code);
    badge.style.color = badge.style.borderColor = BADGE[code];
    b.append(badge);
  }
  return b;
}

function render() {
  const q = state.q.trim().toLowerCase();
  const filtering = forced();
  const test = (n) => (!q || n.n.toLowerCase().includes(q)) && (!state.changed || isChange(n.g));
  const keep = new Set();
  // While filtering, a node stays when it matches or holds a match, and its folders open.
  const mark = (n) => {
    let hit = test(n);
    for (const k of n.c || []) if (mark(k)) hit = true;
    if (hit) keep.add(n);
    return hit;
  };
  if (filtering) mark(DATA.tree);
  rows = [];
  const walk = (n, depth) => {
    for (const k of n.c || []) {
      if (filtering && !keep.has(k)) continue;
      const open = !!k.d && !k.r && (filtering || state.open.has(k.p));
      rows.push({ k, depth, open });
      if (open) walk(k, depth + 1);
    }
  };
  walk(DATA.tree, 0);
  const frag = document.createDocumentFragment();
  rows.forEach((r, i) => frag.append(rowEl(r, i)));
  $('rows').replaceChildren(frag);
  $('empty').hidden = rows.length > 0;
  syncControls();
}

function syncControls() {
  document.body.classList.toggle('selecting', state.selecting);
  $('sel-toggle').setAttribute('aria-pressed', String(state.selecting));
  $('sel-label').textContent = state.selecting ? 'Done' : 'Select';
  $('f-all').setAttribute('aria-pressed', String(!state.changed));
  $('f-changed').setAttribute('aria-pressed', String(state.changed));
  for (const b of document.querySelectorAll('[data-fmt]')) b.setAttribute('aria-checked', String(b.dataset.fmt === state.fmt));
  $('selbar').hidden = !state.selecting;
  $('sel-count').textContent = state.sel.size + ' selected';
}

let toastTimer;
function toast(text) {
  $('toast-text').textContent = text;
  $('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, 2000);
}

function legacyCopy(text) {
  const ta = el('textarea', 'offscreen');
  ta.value = text;
  ta.setAttribute('readonly', '');
  document.body.append(ta);
  ta.select();
  ta.setSelectionRange(0, text.length);  // iOS Safari ignores select() alone
  try { return document.execCommand('copy'); } catch (e) { return false; } finally { ta.remove(); }
}

async function copy(text) {
  if (navigator.clipboard && window.isSecureContext) {
    try { await navigator.clipboard.writeText(text); return toast(text); } catch (e) { /* fall through */ }
  }
  if (legacyCopy(text)) return toast(text);
  const ta = $('dlg-text');
  ta.value = text;
  $('dlg').hidden = false;
  ta.focus();
  ta.select();
  ta.setSelectionRange(0, text.length);
}

// Long press copies; moving more than 10px is a scroll, so it cancels.
let hold = null, held = false, sx = 0, sy = 0;
const list = $('rows');
const rowOf = (e) => { const b = e.target.closest('.row'); return b ? rows[b.dataset.i] : null; };
const cancelHold = () => { clearTimeout(hold); hold = null; };
list.addEventListener('pointerdown', (e) => {
  held = false;
  cancelHold();
  const r = rowOf(e);
  if (!r || state.selecting) return;
  sx = e.clientX; sy = e.clientY;
  hold = setTimeout(() => { hold = null; held = true; copy(asFmt(r.k.p, state.fmt)); }, 500);
});
list.addEventListener('pointermove', (e) => {
  if (hold && Math.hypot(e.clientX - sx, e.clientY - sy) > 10) cancelHold();
});
for (const t of ['pointerup', 'pointerleave', 'pointercancel']) list.addEventListener(t, cancelHold);
list.addEventListener('contextmenu', (e) => { if (e.target.closest('.row')) e.preventDefault(); });
list.addEventListener('click', (e) => {
  const r = rowOf(e);
  if (held) { held = false; return; }
  if (!r) return;
  const p = r.k.p;
  if (state.selecting) {
    if (!state.sel.delete(p)) state.sel.add(p);
  } else if (r.k.d && !r.k.r && !forced()) {
    if (!state.open.delete(p)) state.open.add(p);
  } else return;
  render();
});

$('q').addEventListener('input', (e) => { state.q = e.target.value; render(); });
$('f-all').addEventListener('click', () => { state.changed = false; render(); });
$('f-changed').addEventListener('click', () => { state.changed = true; render(); });
for (const b of document.querySelectorAll('[data-fmt]')) b.addEventListener('click', () => { state.fmt = b.dataset.fmt; syncControls(); });
$('sel-toggle').addEventListener('click', () => { state.selecting = !state.selecting; state.sel.clear(); render(); });
$('sel-clear').addEventListener('click', () => { state.sel.clear(); render(); });
$('sel-copy').addEventListener('click', () => {
  if (state.sel.size) copy([...state.sel].map((p) => asFmt(p, state.fmt)).join(' '));
});
$('dlg-close').addEventListener('click', () => { $('dlg').hidden = true; });

(function header() {
  $('root').textContent = META.root;
  const parts = [META.folders + ' folders', META.files + ' files', human(META.bytes)];
  const sum = $('summary');
  sum.append(parts.join(' · '));
  if (META.branch) sum.append(' · ', el('span', 'mono', META.branch));
  sum.append(' · ' + META.generated);
  if (META.git) {
    const c = META.counts || {};
    $('c-m').textContent = c.M || 0;
    $('c-u').textContent = c.U || 0;
    $('c-i').textContent = c.I || 0;
    $('counts').hidden = false;
    $('f-changed').textContent = 'Changed ' + changedCount;
  } else {
    $('f-changed').hidden = true;
  }
  $('truncated').hidden = !META.truncated;
  if (META.skipped && META.skipped.length) {
    $('skipped').textContent = 'Not shown: ' + META.skipped.join(', ');
    $('skipped').hidden = false;
  }
})();
render();
</script>
</body>
</html>
"""
