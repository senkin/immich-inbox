'use strict';
/* Immich Inbox - the page.  No framework, no build step, no outside requests. */

const TOKEN = document.querySelector('meta[name=inbox-token]').content;
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const plural = (n, one, many) => `${n.toLocaleString()} ${n === 1 ? one : (many || one + 's')}`;
const store = { get(k, d) { try { const v = localStorage.getItem('inbox.' + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem('inbox.' + k, JSON.stringify(v)); } catch { /* private mode */ } } };

async function api(path, body) {
  const opt = body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Inbox-Token': TOKEN }, body: JSON.stringify(body) };
  const r = await fetch(path, opt);
  let j;
  try { j = await r.json(); } catch { j = { error: `${r.status} ${r.statusText}` }; }
  if (!r.ok || j.error) throw new Error(j.error || r.statusText);
  return j;
}

/* ---------------------------------------------------------------- state */
const S = {
  m: null, files: new Map(), albums: new Map(), groups: [], gOf: new Map(), dec: {},
  filter: store.get('filter', 'todo'), sel: new Set(), lastClick: null, focus: null, expanded: new Set(),
  undo: [], job: null, lb: null, zoom: store.get('zoom', 1), modal: null,
};
const TILES = [96, 132, 180, 240];

/* ---------------------------------------------------------------- dates */
const LOC = navigator.language || 'en';
const F = {
  day: new Intl.DateTimeFormat(LOC, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' }),
  dm: new Intl.DateTimeFormat(LOC, { day: 'numeric', month: 'short' }),
  dmy: new Intl.DateTimeFormat(LOC, { day: 'numeric', month: 'short', year: 'numeric' }),
  time: new Intl.DateTimeFormat(LOC, { hour: '2-digit', minute: '2-digit' }),
  full: new Intl.DateTimeFormat(LOC, { weekday: 'short', day: 'numeric', month: 'long', year: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' }),
};
const pd = s => s ? new Date(+s.slice(0, 4), +s.slice(5, 7) - 1, +s.slice(8, 10), +s.slice(11, 13) || 0, +s.slice(14, 16) || 0, +s.slice(17, 19) || 0) : null;
const sameDay = (a, b) => a.toDateString() === b.toDateString();
function rangeText(t0, t1) {
  const a = pd(t0), b = pd(t1);
  if (!a) return 'No date';
  if (sameDay(a, b)) return `${F.day.format(a)} · ${F.time.format(a)}${+a === +b ? '' : '–' + F.time.format(b)}`;
  if (a.getFullYear() === b.getFullYear()) return `${F.dm.format(a)} – ${F.day.format(b)}`;
  return `${F.dmy.format(a)} – ${F.dmy.format(b)}`;
}
function shortRange(t0, t1) {
  const a = pd(t0), b = pd(t1);
  if (!a) return 'empty';
  if (sameDay(a, b)) return F.dmy.format(a);
  if (a.getFullYear() === b.getFullYear()) return `${F.dm.format(a)} – ${F.dmy.format(b)}`;
  return `${F.dmy.format(a)} – ${F.dmy.format(b)}`;
}
const size = n => n > 1e9 ? (n / 1e9).toFixed(1) + ' GB' : n > 1e6 ? (n / 1e6).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1e3)) + ' KB';
const dur = s => s == null ? '' : `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, '0')}`;

/* ---------------------------------------------------------------- model */
function indexModel(m) {
  S.m = m;
  S.files = new Map(m.files.map(f => [f.i, f]));
  S.albums = new Map(m.albums.map(a => [a.id, a]));
  S.groups = m.groups;
  S.gOf = new Map();
  for (const g of S.groups) for (const id of g.files) S.gOf.set(id, g);
  S.dec = m.decisions || {};
  for (const id of [...S.sel]) if (!S.files.has(id)) S.sel.delete(id);
}
async function loadModel() {
  const m = await api('/api/model');
  if (m.loading) { renderLoading(); return false; }
  indexModel(m);
  renderAll();
  return true;
}

/* ---------------------------------------------------------------- helpers on files and groups */
const DUP_SHORT = { immich: 'In Immich', same: 'Duplicate', copy: 'Smaller copy', version: 'Version in Immich', trashed: 'Deleted in Immich' };
const isRedundant = f => !!f.dup && (['same', 'copy', 'trashed'].includes(f.dup.k) || (f.dup.k === 'version' && !f.dup.bigger));
const FILTERS = {
  todo: { label: 'To do', test: f => !S.dec[f.i] },
  all: { label: 'All', test: () => true },
  dups: { label: 'Duplicates', test: f => !!f.dup },
  decided: { label: 'Decided', test: f => !!S.dec[f.i] },
};
const gFiles = g => g.files.map(id => S.files.get(id)).filter(Boolean);
const visible = g => gFiles(g).filter(FILTERS[S.filter].test);
const albumName = d => d.a === 'album' ? (S.albums.get(d.id)?.n ?? 'album') : (S.m.new_albums[d.id]?.name ?? 'new album');
function decLabel(d) {
  if (!d) return '';
  if (d.a === 'album') return '→ ' + albumName(d);
  if (d.a === 'new') return '→ ' + albumName(d) + ' (new)';
  return { discard: 'Discard', later: 'Later', timeline: 'Import without album' }[d.a];
}
const decClass = d => !d ? '' : ({ album: 'd-album', new: 'd-new', discard: 'd-discard', later: 'd-later', timeline: 'd-album' }[d.a]);
const decKey = d => d ? d.a + ':' + (d.id || '') : '';
function albumMeta(a) {
  const bits = [shortRange(a.s, a.e), plural(a.c, 'photo')];
  if (a.cam && a.cam[0]) bits.push(a.cam[0]);
  if (a.pl) bits.push(a.pl);
  if (a.f) bits.push('folder ' + a.f);
  return bits.join(' · ');
}
const GENERIC_DIR = /^(\.|dcim|\d{3}[a-z_]{5}|\d{3}canon|\d{3}nikon|camera|photos?|pictures?|images?|img|misc|new|import(ed)?|upload(s)?|tmp|temp|unsorted|\d+|[a-z]?\d{2,4}[-_]\d{2}([-_]\d{2})?)$/i;
function dirName(g) {
  for (const d of g.dirs || []) {
    const last = d.split('/').filter(Boolean).pop();
    if (last && !GENERIC_DIR.test(last)) return last.replace(/_/g, ' ').replace(/\s+/g, ' ').trim();
  }
  return '';
}
function timeDistance(a, t0, t1) {           // hours between an album's period and [t0, t1]
  const as = pd(a.s), ae = pd(a.e), b0 = pd(t0), b1 = pd(t1);
  if (!as || !b0) return Infinity;
  if (ae < b0) return (b0 - ae) / 36e5;
  if (as > b1) return (as - b1) / 36e5;
  return 0;
}
function ctxTimes(ids) {
  const ts = ids.map(id => S.files.get(id)?.t).filter(Boolean).sort();
  return ts.length ? [ts[0], ts[ts.length - 1]] : [null, null];
}

/* ---------------------------------------------------------------- decisions */
async function decide(pairs, message) {
  pairs = pairs.filter(([ids]) => ids.length);
  if (!pairs.length) return;
  const prev = {};
  const touched = new Set();
  for (const [ids, d] of pairs) for (const id of ids) {
    if (!(id in prev)) prev[id] = S.dec[id] || null;
    if (d) S.dec[id] = d; else delete S.dec[id];
    touched.add(S.gOf.get(id)?.id);
  }
  S.undo.push(prev);
  if (S.undo.length > 50) S.undo.shift();
  afterChange(touched);
  try {
    for (const [ids, d] of pairs) await api('/api/decide', { ids, d });
    if (message) toast(message, () => undoLast());
  } catch (e) {
    toast('Could not save: ' + e.message, null, true);
    await loadModel();
  }
}
async function undoLast() {
  const prev = S.undo.pop();
  if (!prev) return toast('Nothing to undo');
  const by = new Map();
  for (const [id, d] of Object.entries(prev)) {
    const k = JSON.stringify(d);
    if (!by.has(k)) by.set(k, []);
    by.get(k).push(id);
  }
  const touched = new Set();
  for (const [k, ids] of by) {
    const d = JSON.parse(k);
    for (const id of ids) { if (d) S.dec[id] = d; else delete S.dec[id]; touched.add(S.gOf.get(id)?.id); }
  }
  afterChange(touched);
  try { for (const [k, ids] of by) await api('/api/decide', { ids, d: JSON.parse(k) }); toast('Undone'); }
  catch (e) { toast('Could not save: ' + e.message, null, true); await loadModel(); }
}
/* group-wide choices skip redundant duplicates: they are discarded instead */
function smartPairs(files, d) {
  if (!d || !['album', 'new', 'timeline'].includes(d.a)) return [[files.map(f => f.i), d]];
  return [[files.filter(f => !isRedundant(f)).map(f => f.i), d], [files.filter(isRedundant).map(f => f.i), { a: 'discard' }]];
}
function describe(pairs) {
  pairs = pairs.filter(([ids]) => ids.length);
  const what = d => !d ? 'undecided' : d.a === 'discard' ? 'discarded' : d.a === 'later' ? 'kept for later' : decLabel(d);
  if (pairs.length <= 2) return pairs.map(([ids, d]) => `${plural(ids.length, 'photo')} ${what(d)}`).join(', ');
  const into = pairs.filter(([, d]) => d && ['album', 'new', 'timeline'].includes(d.a));
  const n = into.reduce((s, [ids]) => s + ids.length, 0), disc = pairs.filter(([, d]) => d?.a === 'discard').reduce((s, [ids]) => s + ids.length, 0);
  return `${plural(n, 'photo')} → ${plural(new Set(into.map(([, d]) => decKey(d))).size, 'album')}${disc ? `, ${disc} discarded` : ''}`;
}
function applyToGroup(g, d) {
  const pairs = smartPairs(visible(g), d);
  decide(pairs, describe(pairs));
}
function applyToSelection(d) {
  const ids = [...S.sel];
  const pairs = [[ids, d]];
  clearSelection();
  decide(pairs, describe(pairs));
}
function acceptSuggestion(files) {          // each file goes to its own suggested album
  const by = new Map();
  for (const f of files) {
    if (!f.sg?.a) continue;
    if (!by.has(f.sg.a)) by.set(f.sg.a, []);
    by.get(f.sg.a).push(f);
  }
  const pairs = [];
  for (const [a, fs] of by) pairs.push(...smartPairs(fs, { a: 'album', id: a }));
  if (!pairs.length) return toast('No suggestion for these');
  decide(pairs, describe(pairs));
}

/* ---------------------------------------------------------------- rendering */
function renderAll() {
  const m = S.m;
  const nAll = m.files.length;
  $('#where').textContent = `${m.root} · ${plural(nAll, 'item')}`;
  $('#where').title = `Inbox folder: ${m.root}\nWork folder: ${m.work}`;
  $('#bar').hidden = false;
  document.documentElement.style.setProperty('--tile', TILES[S.zoom] + 'px');
  renderBanner();
  renderList();
}
function renderBanner() {
  const m = S.m, msgs = [];
  if (!m.immich.ok) msgs.push(`<b>Immich is not connected</b>: ${esc(m.immich.error || 'unknown error')}. Album suggestions and the import need it. <button class="small" data-act="rescan">Try again</button>`);
  if (m.immich.warning) msgs.push(`<b>Careful</b>: ${esc(m.immich.warning)}`);
  if (!m.caps.pil) msgs.push('Thumbnails are limited because Pillow is not installed (<code>pip install pillow</code>).');
  $('#banner').innerHTML = msgs.map(x => `<div>${x}</div>`).join('');
  $('#banner').hidden = !msgs.length;
}
function renderCounts() {
  const counts = {};
  for (const k of Object.keys(FILTERS)) counts[k] = 0;
  for (const f of S.m.files) for (const [k, flt] of Object.entries(FILTERS)) if (flt.test(f)) counts[k]++;
  $('#filters').innerHTML = Object.entries(FILTERS).map(([k, flt]) =>
    `<button role="tab" data-filter="${k}" class="${S.filter === k ? 'on' : ''}">${flt.label}<span class="n">${counts[k].toLocaleString()}</span></button>`).join('');
  const und = S.m.files.filter(f => !S.dec[f.i]);
  const conf = und.filter(f => f.sg?.a && f.sg.ok).length;
  const dups = und.filter(f => f.dup && (isRedundant(f) || f.dup.k === 'immich')).length;
  $('#quick').innerHTML = (conf ? `<button data-act="accept-confirmed" title="Every photo whose camera or place matches its suggested album">✓ Accept ${plural(conf, 'confirmed suggestion')}</button>` : '') +
    (dups ? `<button data-act="skip-dups" title="Files Immich already has, duplicates and smaller copies">Skip ${plural(dups, 'duplicate')}</button>` : '');
  const ready = Object.entries(S.dec).filter(([id, d]) => d.a !== 'later' && S.files.has(id)).length;
  const btn = $('#btn-import');
  btn.textContent = ready ? `Import ${ready.toLocaleString()}…` : 'Import';
  btn.disabled = !ready || !!S.job?.running;
}

let io = null;
function renderList() {
  renderCounts();
  const list = $('#list');
  if (io) io.disconnect();
  io = new IntersectionObserver(entries => {
    for (const e of entries) if (e.isIntersecting) { fillThumbs(e.target); io.unobserve(e.target); }
  }, { rootMargin: '1500px 0px' });
  const groups = S.groups.filter(g => visible(g).length);
  if (!S.m.files.length) {
    list.innerHTML = `<div class="empty"><h2>The inbox is empty</h2>No photos or videos in ${esc(S.m.root)}.</div>`;
    return;
  }
  if (!groups.length) {
    list.innerHTML = S.filter === 'todo'
      ? `<div class="empty"><h2>All done here ✓</h2>Every photo has a decision. Press <b>Import</b> when you are ready, or look through <a href="#" data-filter="decided">what you decided</a>.</div>`
      : `<div class="empty"><h2>Nothing to show</h2>No photo matches this view.</div>`;
    return;
  }
  list.innerHTML = groups.map(cardHTML).join('');
  for (const el of $$('.group', list)) io.observe(el);
  if (!S.focus || !groups.some(g => g.id === S.focus)) S.focus = groups[0].id;
  markFocus();
}
function cardHTML(g) {
  const all = gFiles(g), vis = visible(g);
  const videos = all.filter(f => f.k === 'video').length;
  const counts = [plural(all.length - videos, 'photo'), videos ? plural(videos, 'video') : ''].filter(Boolean).join(' · ');
  const meta = [];
  if (g.cams.length) meta.push(`<span>${esc(g.cams.join(', '))}</span>`);
  if (g.place) meta.push(`<span>${esc(g.place)}</span>`);
  if (g.dirs.length) meta.push(`<span title="${esc(g.dirs.join('\n'))}">from <code>${esc(g.dirs[0] || '(top folder)')}</code>${g.dirs.length > 1 ? ' …' : ''}</span>`);
  const st = groupStatus(g);
  const limit = S.expanded.has(g.id) ? Infinity : 60;
  const est = Math.ceil(Math.min(vis.length, limit) / Math.max(1, Math.floor(1100 / (TILES[S.zoom] + 6)))) * (TILES[S.zoom] + 6);
  return `<section class="group ${st.cls}" data-g="${g.id}" style="contain-intrinsic-size:auto ${est + 170}px">
    <div class="ghead">
      <div class="gtitle">${esc(rangeText(g.t0, g.t1))}<span class="count">${counts}</span></div>
      <div class="gmeta">${meta.join('')}</div>
      <div class="gstatus">${st.html}</div>
      <div class="gsug">${suggestionHTML(g)}</div>
      <div class="gactions">${actionsHTML(g)}</div>
    </div>
    <div class="thumbs" data-n="${Math.min(vis.length, limit)}" style="min-height:${est}px"></div>
    ${vis.length > limit ? `<button class="more ghost" data-act="expand">Show all ${vis.length.toLocaleString()}</button>` : ''}
    ${vis.length < all.length ? `<div class="showing">Showing ${vis.length} of ${all.length} (${esc(FILTERS[S.filter].label.toLowerCase())})</div>` : ''}
  </section>`;
}
function groupStatus(g) {
  const fs = gFiles(g), c = new Map();
  let todo = 0;
  for (const f of fs) {
    const d = S.dec[f.i];
    if (!d) { todo++; continue; }
    const k = decKey(d);
    if (!c.has(k)) c.set(k, { d, n: 0 });
    c.get(k).n++;
  }
  const parts = [...c.values()].sort((a, b) => b.n - a.n).map(x => `<b>${x.n}</b> ${esc(decLabel(x.d))}`);
  if (todo && todo < fs.length) parts.push(`${todo} to do`);
  let cls = '';
  if (!todo && c.size === 1) cls = 'st-' + ({ album: 'album', new: 'new', discard: 'discard', later: '', timeline: 'album' }[[...c.values()][0].d.a]);
  else if (c.size) cls = 'st-mixed';
  return { cls, html: parts.join('<br>') };
}
function suggestionHTML(g) {
  const all = gFiles(g);
  if (g.key) {
    const a = S.albums.get(g.key);
    if (!a) return '';
    const ok = g.ok, n = all.filter(f => f.sg?.a === g.key).length;
    const why = ok === n ? `<span class="why ok">✓ ${esc(g.why)}</span>` : ok ? `<span class="why">${esc(g.why)} · ${ok} of ${n} confirmed by camera or place</span>` : `<span class="why warn">${esc(g.why)}</span>`;
    const alts = g.alts.map(id => S.albums.get(id)).filter(Boolean).map(x => `<button class="chip" data-album="${x.id}" title="${esc(albumMeta(x))}">${esc(x.n)}</button>`).join('');
    return `<span class="label">Suggested</span><button class="chip main" data-album="${a.id}" title="${esc(albumMeta(a))}">${esc(a.n)}</button>${why}${alts ? `<span class="label">or</span>${alts}` : ''}`;
  }
  if (!g.t0) return `<span class="label">These files have no capture date, so no album can be suggested.</span>`;
  if (g.ref.length) {
    const [id, why] = g.ref[0], a = S.albums.get(id);
    if (a) return `<span class="label">Taken during</span><button class="chip" data-album="${a.id}" title="${esc(albumMeta(a))}">${esc(a.n)}</button><span class="why warn">but ${esc(why)}</span>`;
  }
  const near = [...S.albums.values()].filter(a => a.ed && a.s).map(a => [timeDistance(a, g.t0, g.t1), a])
    .filter(([d]) => d < 24 * 21).sort((x, y) => x[0] - y[0]).slice(0, 2);
  const chips = near.map(([d, a]) => `<button class="chip" data-album="${a.id}" title="${esc(albumMeta(a))}">${esc(a.n)} <span class="muted">${d < 48 ? Math.round(d) + ' h' : Math.round(d / 24) + ' days'} away</span></button>`).join('');
  return `<span class="label">No album covers these dates.</span>${chips ? `<span class="label">Close:</span>${chips}` : ''}`;
}
function actionsHTML(g) {
  const a = g.key && S.albums.get(g.key);
  const nm = dirName(g);
  const first = a
    ? `<button class="primary" data-act="accept">✓ Add to ${esc(a.n)}<kbd>A</kbd></button>`
    : `<button class="primary" data-act="new">+ New album${nm ? ` “${esc(nm)}”` : ''}…<kbd>N</kbd></button>`;
  return `${first}
    <button data-act="pick">${a ? 'Another album…' : 'Existing album…'}<kbd>O</kbd></button>
    ${a ? `<button data-act="new">+ New album…<kbd>N</kbd></button>` : ''}
    <button data-act="discard">Discard<kbd>X</kbd></button>
    <button data-act="later" class="ghost">Later<kbd>L</kbd></button>`;
}
function thumbHTML(f, g, uniform) {
  const d = S.dec[f.i];
  const badges = [];
  if (f.dup) badges.push(`<b class="dup" title="${esc(f.dup.why)}">${DUP_SHORT[f.dup.k] || 'Duplicate'}</b>`);
  if (f.k === 'video') badges.push(`<b class="vid">▶ ${dur(f.du)}</b>`);
  if (f.k === 'raw') badges.push(`<b>${esc(f.x.toUpperCase())}</b>`);
  if (!f.t && g.t0) badges.push('<b>no date</b>');
  const showDec = d && !uniform;
  return `<div class="th ${decClass(d)} ${S.sel.has(f.i) ? 'sel' : ''}" data-f="${f.i}" title="${esc(f.n)}${f.t ? ' · ' + esc(F.full.format(pd(f.t))) : ''}">
    <img loading="lazy" decoding="async" src="/t/${f.i}?v=${f.v}" alt="">
    <span class="badges">${badges.join('')}</span><span class="check"></span>
    <button class="open" data-act="open" title="Open (Enter)">⤢</button>
    ${showDec ? `<span class="dec">${esc(decLabel(d))}</span>` : ''}</div>`;
}
function fillThumbs(card) {
  const g = S.groups.find(x => x.id === card.dataset.g);
  const box = $('.thumbs', card);
  if (!g || !box || box.dataset.filled) return;
  const vis = visible(g);
  const limit = S.expanded.has(g.id) ? Infinity : 60;
  const decs = new Set(gFiles(g).map(f => decKey(S.dec[f.i])));
  box.innerHTML = vis.slice(0, limit).map(f => thumbHTML(f, g, decs.size === 1)).join('');
  box.dataset.filled = '1';
  box.style.minHeight = '';
}
function afterChange(groupIds) {
  renderCounts();
  const list = $('#list');
  let needFull = false;
  for (const gid of groupIds) {
    if (!gid) continue;
    const g = S.groups.find(x => x.id === gid);
    const el = list.querySelector(`.group[data-g="${gid}"]`);
    const show = g && visible(g).length;
    if (!el) { if (show) needFull = true; continue; }
    if (!show) {
      if (S.focus === gid) {
        const next = el.nextElementSibling?.dataset.g || el.previousElementSibling?.dataset.g;
        S.focus = next || null;
      }
      io.unobserve(el);
      el.remove();
      continue;
    }
    const tmp = document.createElement('div');
    tmp.innerHTML = cardHTML(g);
    const card = tmp.firstElementChild;
    el.replaceWith(card);
    fillThumbs(card);
  }
  if (needFull) { const y = window.scrollY; renderList(); window.scrollTo(0, y); return; }
  if (!list.querySelector('.group')) renderList();
  markFocus();
  renderSelbar();
  if (S.lb) renderLightboxSide();
}
function markFocus() {
  for (const el of $$('.group.focus')) el.classList.remove('focus');
  const el = S.focus && $(`.group[data-g="${S.focus}"]`);
  if (el) el.classList.add('focus');
}
function moveFocus(step) {
  const cards = $$('#list .group');
  if (!cards.length) return;
  let i = cards.findIndex(c => c.dataset.g === S.focus);
  i = i < 0 ? 0 : Math.max(0, Math.min(cards.length - 1, i + step));
  S.focus = cards[i].dataset.g;
  markFocus();
  cards[i].scrollIntoView({ block: 'start', behavior: 'smooth' });
}
const focusedGroup = () => S.groups.find(g => g.id === S.focus);

function renderLoading(st) {
  const list = $('#list');
  st = st || S.job || {};
  const pct = st.total ? Math.round(100 * st.done / st.total) : 0;
  list.innerHTML = `<div class="loading">
    <h2>${st.error ? 'Something went wrong' : 'Getting the inbox ready…'}</h2>
    <div class="muted">${esc(st.error || st.phase || 'Starting')}${st.total ? ` · ${st.done.toLocaleString()} / ${st.total.toLocaleString()}` : ''}${st.message ? ' · ' + esc(st.message) : ''}</div>
    <div class="progress ${st.total ? '' : 'indet'}"><i style="width:${pct}%"></i></div>
    <div class="muted" style="font-size:12px">The first run reads every file once; later runs start in seconds.</div>
  </div>`;
}

/* ---------------------------------------------------------------- selection */
function toggleSelect(id, range) {
  if (range && S.lastClick && S.gOf.get(S.lastClick) === S.gOf.get(id)) {
    const g = S.gOf.get(id), ids = visible(g).map(f => f.i);
    const a = ids.indexOf(S.lastClick), b = ids.indexOf(id);
    for (const x of ids.slice(Math.min(a, b), Math.max(a, b) + 1)) S.sel.add(x);
  } else if (S.sel.has(id)) S.sel.delete(id);
  else S.sel.add(id);
  S.lastClick = id;
  for (const el of $$('.th')) el.classList.toggle('sel', S.sel.has(el.dataset.f));
  renderSelbar();
}
function clearSelection() {
  S.sel.clear();
  for (const el of $$('.th.sel')) el.classList.remove('sel');
  renderSelbar();
}
function renderSelbar() {
  const bar = $('#selbar');
  if (!S.sel.size) { bar.hidden = true; return; }
  const fs = [...S.sel].map(id => S.files.get(id)).filter(Boolean);
  const sug = new Map();
  for (const f of fs) if (f.sg?.a) sug.set(f.sg.a, (sug.get(f.sg.a) || 0) + 1);
  const top = [...sug.entries()].sort((a, b) => b[1] - a[1])[0];
  const a = top && S.albums.get(top[0]);
  bar.innerHTML = `<span class="n">${plural(fs.length, 'selected', 'selected')}</span>
    ${a ? `<button class="primary" data-sel="album" data-id="${a.id}">✓ ${esc(a.n)}<kbd>A</kbd></button>` : ''}
    <button data-sel="pick">Album…<kbd>O</kbd></button>
    <button data-sel="new">+ New album…<kbd>N</kbd></button>
    <button data-sel="discard">Discard<kbd>X</kbd></button>
    <button data-sel="later" class="ghost">Later<kbd>L</kbd></button>
    <button data-sel="clear" class="ghost" title="Back to undecided">Undecide<kbd>U</kbd></button>
    <button data-sel="none" class="ghost">Deselect<kbd>Esc</kbd></button>`;
  bar.hidden = false;
}

/* ---------------------------------------------------------------- album picker */
function openPicker(ctx) {          // ctx: {ids, group, apply(d)}
  const [t0, t1] = ctxTimes(ctx.ids);
  const sug = new Map();
  for (const id of ctx.ids) {
    const f = S.files.get(id);
    if (f?.sg?.a) sug.set(f.sg.a, (sug.get(f.sg.a) || 0) + 1);
  }
  if (ctx.group) { for (const a of ctx.group.alts) if (!sug.has(a)) sug.set(a, 0); for (const [a] of ctx.group.ref) if (!sug.has(a)) sug.set(a, 0); }
  const editable = [...S.albums.values()].filter(a => a.ed);
  const st = { q: '', cur: 0, items: [] };
  const n = ctx.ids.length;
  showModal(`<h2>Add ${plural(n, 'photo')} to an album</h2>
    <div class="sub">${t0 ? esc(shortRange(t0, t1)) + ' · ' : ''}Type to search, or type a new name to create an album.</div>
    <input class="picker-search" id="pk-q" placeholder="Search albums or type a new album name" autocomplete="off">
    <div class="picker-list" id="pk-list"></div>
    <div class="foot"><span class="left">↑ ↓ to move · Enter to choose</span><button class="ghost" data-close>Cancel</button></div>`);
  const draw = () => {
    const q = st.q.trim().toLowerCase();
    const match = a => !q || a.n.toLowerCase().includes(q) || (a.f || '').toLowerCase().includes(q);
    const items = [];
    const add = (sec, list) => { if (list.length) { items.push({ sec }); items.push(...list); } };
    if (q && !editable.some(a => a.n.toLowerCase() === q) && !Object.values(S.m.new_albums).some(a => a.name.toLowerCase() === q))
      items.push({ create: st.q.trim() });
    if (!q) items.push({ create: '' });
    add('Suggested', [...sug.keys()].map(id => S.albums.get(id)).filter(a => a && a.ed && match(a)).map(a => ({ a })));
    add('New albums', Object.entries(S.m.new_albums).filter(([, a]) => !q || a.name.toLowerCase().includes(q)).map(([key, a]) => ({ nw: key, a })));
    const close = t0 ? editable.filter(a => !sug.has(a.id) && match(a)).map(a => [timeDistance(a, t0, t1), a]).filter(([d]) => d < 24 * 60)
      .sort((x, y) => x[0] - y[0]).slice(0, 8) : [];
    add('Close in time', close.map(([d, a]) => ({ a, d })));
    const shown = new Set(items.filter(x => x.a && !x.nw).map(x => x.a.id));
    const rest = editable.filter(a => !shown.has(a.id) && match(a)).sort((x, y) => x.n.localeCompare(y.n));
    add(q ? 'Matching albums' : 'All albums', rest.slice(0, 300).map(a => ({ a })));
    if (!q || 'without album'.includes(q) || 'no album'.includes(q)) add('Other', [{ timeline: true }]);
    st.items = items;
    const pickable = items.filter(x => !x.sec);
    st.cur = Math.max(0, Math.min(st.cur, pickable.length - 1));
    let k = -1;
    $('#pk-list').innerHTML = items.map(x => {
      if (x.sec) return `<div class="sec">${esc(x.sec)}</div>`;
      k++;
      const cls = `it ${k === st.cur ? 'cur' : ''}`;
      if (x.timeline) return `<div class="${cls}" data-k="${k}"><span class="nm">Import without an album</span><span class="meta">uploaded to Immich, shown in the timeline only</span></div>`;
      if ('create' in x) return `<div class="${cls} create" data-k="${k}"><span class="nm">+ ${x.create ? `Create new album “${esc(x.create)}”` : 'Create a new album…'}</span><span class="meta">${n} photos go to a new album${x.create ? '' : ' you name next'}</span></div>`;
      if (x.nw) return `<div class="${cls}" data-k="${k}"><span class="nm">${esc(x.a.name)}</span><span class="meta">new album · ${x.a.dest === 'folder' ? 'folder ' + esc(x.a.folder) : 'uploaded'}</span><span class="tag">new</span></div>`;
      return `<div class="${cls}" data-k="${k}"><span class="nm">${esc(x.a.n)}</span><span class="meta">${esc(albumMeta(x.a))}</span>${x.d !== undefined ? `<span class="tag">${x.d === 0 ? 'same dates' : x.d < 48 ? Math.round(x.d) + ' h away' : Math.round(x.d / 24) + ' days away'}</span>` : ''}</div>`;
    }).join('') || '<div class="it"><span class="meta">No album</span></div>';
    $('#pk-list .it.cur')?.scrollIntoView({ block: 'nearest' });
  };
  const choose = k => {
    const x = st.items.filter(i => !i.sec)[k];
    if (!x) return;
    if ('create' in x) return openNewAlbum(ctx, x.create);
    closeModal();
    ctx.apply(x.timeline ? { a: 'timeline' } : x.nw ? { a: 'new', id: x.nw } : { a: 'album', id: x.a.id });
  };
  const q = $('#pk-q');
  q.addEventListener('input', () => { st.q = q.value; st.cur = 0; draw(); });
  q.addEventListener('keydown', e => {
    const max = st.items.filter(i => !i.sec).length - 1;
    if (e.key === 'ArrowDown') { st.cur = Math.min(max, st.cur + 1); draw(); e.preventDefault(); }
    else if (e.key === 'ArrowUp') { st.cur = Math.max(0, st.cur - 1); draw(); e.preventDefault(); }
    else if (e.key === 'Enter') { choose(st.cur); e.preventDefault(); }
  });
  $('#pk-list').addEventListener('click', e => { const it = e.target.closest('.it[data-k]'); if (it) choose(+it.dataset.k); });
  draw();
  q.focus();
}

/* ---------------------------------------------------------------- new album */
function applyTemplate(template, name, first) {
  const m = name.match(/^(.*\S)\s+((?:19|20)\d\d)$/);
  let base = name, year = '';
  if (m && template.includes('{year}')) { base = m[1]; year = m[2]; }
  const d = pd(first);
  year = year || (d ? String(d.getFullYear()) : '');
  const p2 = x => String(x).padStart(2, '0');
  const out = template.replaceAll('{name_}', base.replace(/ /g, '_')).replaceAll('{name}', base).replaceAll('{year}', year)
    .replaceAll('{date}', d ? `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())}` : '')
    .replaceAll('{month}', d ? `${d.getFullYear()}-${p2(d.getMonth() + 1)}` : '');
  return out.replace(/[/\\:*?"<>|]/g, '_').trim().replace(/^\.+|\.+$/g, '') || 'New album';
}
function openNewAlbum(ctx, typed) {
  const m = S.m, s = m.settings;
  const [t0] = ctxTimes(ctx.ids);
  const year = t0 ? t0.slice(0, 4) : '';
  const root = s.dest_root || m.dest_root;
  const tmpl = s.folder_template || m.convention.template || '{name}';
  const dest0 = s.new_dest || (root ? 'folder' : 'upload');
  const name0 = typed || (ctx.group ? dirName(ctx.group) : '');
  const wantYear = m.convention.album_year && year;
  showModal(`<h2>New album</h2>
    <div class="sub">${plural(ctx.ids.length, 'photo')}${t0 ? ' from ' + esc(shortRange(...ctxTimes(ctx.ids))) : ''}</div>
    <label class="row"><span>Album name</span><input type="text" id="na-name" value="${esc(name0)}" placeholder="e.g. Paris trip ${esc(year)}" autocomplete="off"></label>
    ${wantYear ? `<label class="row"><span></span><span><input type="checkbox" id="na-year" checked> Add the year (${esc(year)}) when the name has none, like your other albums</span></label>` : ''}
    <div class="radio">
      <label><input type="radio" name="na-dest" value="folder" ${dest0 === 'folder' ? 'checked' : ''} ${root ? '' : 'disabled'}>
        <span>New folder in your external library${root ? `: <code>${esc(root)}/</code>` : ' (no library folder found: see Settings)'}</span></label>
      <label class="row" style="margin-left:24px" id="na-folder-row"><span>Folder name</span><input type="text" id="na-folder"></label>
      <label><input type="radio" name="na-dest" value="upload" ${dest0 === 'upload' ? 'checked' : ''}><span>Upload to Immich (no folder)</span></label>
    </div>
    <div class="hint" id="na-preview"></div>
    <div class="foot"><button class="ghost" data-back>Back</button><button class="primary" id="na-ok">Create and add</button></div>`);
  let folderEdited = false;
  const finalName = () => {
    let nm = $('#na-name').value.trim().replace(/\s+/g, ' ');
    if (nm && $('#na-year')?.checked && !/(?:^|\D)(19|20)\d\d$/.test(nm)) nm += ' ' + year;
    return nm;
  };
  const sync = () => {
    const nm = finalName();
    if (!folderEdited) $('#na-folder').value = nm ? applyTemplate(tmpl, nm, t0) : '';
    const dest = $('input[name=na-dest]:checked')?.value || 'upload';
    $('#na-folder-row').style.display = dest === 'folder' ? '' : 'none';
    $('#na-preview').innerHTML = nm ? `Album <b>${esc(nm)}</b>${dest === 'folder' ? ` in folder <code>${esc($('#na-folder').value)}</code>` : ', photos uploaded'}${m.convention.examples.length && dest === 'folder' ? ` <span class="muted">(named like “${esc(m.convention.examples[0][1])}”)</span>` : ''}` : '';
    $('#na-ok').disabled = !nm;
  };
  $('#na-name').addEventListener('input', sync);
  $('#na-year')?.addEventListener('change', sync);
  $('#na-folder').addEventListener('input', () => { folderEdited = true; sync(); });
  for (const r of $$('input[name=na-dest]')) r.addEventListener('change', sync);
  $('[data-back]').addEventListener('click', () => openPicker(ctx));
  const ok = async () => {
    const name = finalName();
    if (!name) return;
    const dest = $('input[name=na-dest]:checked')?.value || 'upload';
    try {
      const r = await api('/api/new-album', { name, folder: $('#na-folder').value || applyTemplate(tmpl, name, t0), dest });
      S.m.new_albums[r.key] = { name, folder: $('#na-folder').value, dest };
      closeModal();
      ctx.apply({ a: 'new', id: r.key });
    } catch (e) { toast(e.message, null, true); }
  };
  $('#na-ok').addEventListener('click', ok);
  $('#na-name').addEventListener('keydown', e => { if (e.key === 'Enter') ok(); });
  sync();
  $('#na-name').focus();
  $('#na-name').select();
}
function groupCtx(g) { return { ids: visible(g).map(f => f.i), group: g, apply: d => applyToGroup(g, d) }; }
function selCtx() { const ids = [...S.sel]; return { ids, group: S.gOf.get(ids[0]), apply: d => applyToSelection(d) }; }

/* ---------------------------------------------------------------- lightbox */
function openLightbox(id) {
  const ids = [];
  for (const el of $$('#list .group')) {
    const g = S.groups.find(x => x.id === el.dataset.g);
    if (g) ids.push(...visible(g).slice(0, S.expanded.has(g.id) ? Infinity : 60).map(f => f.i));
  }
  if (!ids.includes(id)) ids.unshift(id);
  S.lb = { ids, i: ids.indexOf(id) };
  $('#lightbox').hidden = false;
  document.body.style.overflow = 'hidden';
  renderLightbox();
}
function closeLightbox() {
  const v = $('#lb-media video');
  if (v) v.pause();
  $('#lightbox').hidden = true;
  document.body.style.overflow = '';
  const id = S.lb?.ids[S.lb.i];
  S.lb = null;
  const g = id && S.gOf.get(id);
  if (g) { S.focus = g.id; markFocus(); }
}
function lbStep(step) {
  if (!S.lb) return;
  S.lb.i = Math.max(0, Math.min(S.lb.ids.length - 1, S.lb.i + step));
  renderLightbox();
}
function renderLightbox() {
  const f = S.files.get(S.lb.ids[S.lb.i]);
  if (!f) return closeLightbox();
  const media = $('#lb-media');
  const playable = ['mp4', 'm4v', 'mov', 'webm'].includes(f.x.toLowerCase());
  if (f.k === 'video' && playable) media.innerHTML = `<video controls preload="metadata" poster="/t/${f.i}?v=${f.v}" src="/f/${f.i}"></video>`;
  else if (f.k === 'video') media.innerHTML = `<div class="noprev"><img src="/t/${f.i}?v=${f.v}" alt=""><p>${esc(f.x.toUpperCase())} videos can't play in the browser.</p></div>`;
  else media.innerHTML = `<img src="/p/${f.i}?v=${f.v}" alt="" onerror="this.outerHTML='<div class=noprev>No preview for this file type (${esc(f.x.toUpperCase())}).</div>'">`;
  const next = S.files.get(S.lb.ids[S.lb.i + 1]);
  if (next && next.k !== 'video') new Image().src = `/p/${next.i}?v=${next.v}`;
  $('#lb-prev').disabled = S.lb.i === 0;
  $('#lb-next').disabled = S.lb.i === S.lb.ids.length - 1;
  renderLightboxSide();
}
function renderLightboxSide() {
  const f = S.files.get(S.lb.ids[S.lb.i]);
  if (!f) return;
  const d = S.dec[f.i];
  const a = f.sg?.a && S.albums.get(f.sg.a);
  const rows = [];
  rows.push(['Taken', f.t ? esc(F.full.format(pd(f.t))) + (f.ts === 'sidecar' ? ' <span class="muted">(from .xmp)</span>' : '') : '<span class="muted">no date</span>']);
  if (f.c) rows.push(['Camera', esc(f.c)]);
  rows.push(['File', `${esc(f.x.toUpperCase())} · ${size(f.s)}${f.w ? ` · ${f.w}×${f.h}` : ''}${f.du ? ' · ' + dur(f.du) : ''}`]);
  if (f.g) rows.push(['Place', `<a href="https://www.openstreetmap.org/?mlat=${f.g[0]}&mlon=${f.g[1]}#map=14/${f.g[0]}/${f.g[1]}" target="_blank" rel="noopener noreferrer">${f.g[0].toFixed(4)}, ${f.g[1].toFixed(4)}</a>${S.gOf.get(f.i)?.place ? ' · ' + esc(S.gOf.get(f.i).place) : ''}`]);
  rows.push(['Folder', `<code>${esc(f.d || '(top)')}</code>`]);
  if (a) rows.push(['Suggested', `${esc(a.n)}<br><span class="muted">${esc(f.sg.why || '')}</span>`]);
  let cmp = '';
  if (f.dup) {
    const img = f.dup.a ? `<img src="/i/${f.dup.a}" alt="" loading="lazy">` : f.dup.of && S.files.get(f.dup.of) ? `<img src="/t/${f.dup.of}?v=${S.files.get(f.dup.of).v}" alt="">` : '';
    cmp = `<div class="cmp"><b>${esc(DUP_SHORT[f.dup.k] || 'Duplicate')}</b>: ${esc(f.dup.why)}${img ? '<div class="muted" style="margin-top:6px">The other copy:</div>' + img : ''}</div>`;
  }
  $('#lb-side').innerHTML = `<h3>${esc(f.n)}</h3><div class="pos">${S.lb.i + 1} of ${S.lb.ids.length}</div>
    <dl>${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('')}</dl>${cmp}
    <div class="cur">${d ? 'Decision: <b>' + esc(decLabel(d)) + '</b>' : 'No decision yet'}</div>
    <div class="acts">
      ${a ? `<button class="primary" data-lb="album" data-id="${a.id}">✓ Add to ${esc(a.n)}<kbd>A</kbd></button>` : ''}
      <button data-lb="pick">Album…<kbd>O</kbd></button>
      <button data-lb="new">+ New album…<kbd>N</kbd></button>
      <button data-lb="discard">Discard<kbd>X</kbd></button>
      <button data-lb="later">Later<kbd>L</kbd></button>
      ${d ? '<button data-lb="clear">Undecide<kbd>U</kbd></button>' : ''}
    </div>
    <p class="muted" style="font-size:12px;margin-top:14px">← → to move · a decision moves on to the next photo · Esc to close</p>`;
}
function lbDecide(d) {
  const id = S.lb.ids[S.lb.i];
  decide([[[id], d]]);
  if (S.lb.i < S.lb.ids.length - 1) lbStep(1); else renderLightboxSide();
}
function lbCtx() { const id = S.lb.ids[S.lb.i]; return { ids: [id], group: S.gOf.get(id), apply: d => lbDecide(d) }; }

/* ---------------------------------------------------------------- modals */
function showModal(html, wide) {
  const m = $('#modal');
  m.className = 'modal' + (wide ? ' wide' : '');
  m.innerHTML = html;
  $('#modal-back').hidden = false;
  S.modal = true;
  for (const b of $$('[data-close]', m)) b.addEventListener('click', closeModal);
}
function closeModal() { $('#modal-back').hidden = true; $('#modal').innerHTML = ''; S.modal = null; }

async function openImport() {
  let p;
  try { p = await api('/api/plan'); } catch (e) { return toast(e.message, null, true); }
  const s = p.summary, tot = k => s[k] || 0;
  const rows = p.targets.map(t => {
    const c = t.ops;
    const how = [c.place ? `${c.place} into folder` : '', c.upload ? `${c.upload} uploaded` : '', c.existing ? `${c.existing} already in Immich` : ''].filter(Boolean).join(', ');
    return `<tr><td>${esc(t.name)}${t.new ? ' <span class="chip new">new</span>' : ''}<div class="where">${t.where === 'upload' ? 'uploaded to Immich' : esc(t.where)}</div></td><td class="num">${how}</td></tr>`;
  }).join('');
  const moving = p.mode === 'move';
  showModal(`<h2>Import</h2>
    <div class="sub">Here is what will happen. Nothing has changed yet.</div>
    <div class="plan-sum">
      ${tot('place') + tot('upload') + tot('existing') ? `<div><b>${(tot('place') + tot('upload') + tot('existing')).toLocaleString()}</b><span>photos go into ${plural(p.targets.length, 'album')}${p.targets.some(t => t.new) ? ` (${p.targets.filter(t => t.new).length} new)` : ''}</span></div>` : ''}
      ${tot('keep') ? `<div><b>${tot('keep')}</b><span>are already in Immich and stay as they are</span></div>` : ''}
      ${tot('discard') ? `<div><b>${tot('discard').toLocaleString()}</b><span id="imp-disc">discarded: moved to <code>${esc(S.m.work)}/discarded</code></span></div>` : ''}
      <div><b>${p.later.toLocaleString()}</b><span>stay in the inbox for later</span></div>
    </div>
    ${p.warnings.length ? `<div class="warns">${p.warnings.map(w => `<div>⚠ ${esc(w)}</div>`).join('')}</div>` : ''}
    ${rows ? `<details ${p.targets.length <= 8 ? 'open' : ''}><summary>Albums (${p.targets.length})</summary><table class="plan-table"><tr><th>Album</th><th class="num">Photos</th></tr>${rows}</table></details>` : ''}
    <div class="radio" style="margin-top:14px">
      <label><input type="radio" name="imp-mode" value="move" ${moving ? 'checked' : ''}><span><b>Move</b> the files out of the inbox <span class="muted">(what is left is what you still have to sort)</span></span></label>
      <label><input type="radio" name="imp-mode" value="copy" ${moving ? '' : 'checked'}><span><b>Copy</b> them and leave the inbox folder as it is</span></label>
    </div>
    <div class="foot"><span class="left">You can undo the whole import afterwards.</span><button class="ghost" data-close>Cancel</button><button class="primary" id="imp-go">Import</button></div>`, true);
  const syncDisc = () => { const el = $('#imp-disc'); if (el) el.innerHTML = $('input[name=imp-mode]:checked').value === 'move' ? `discarded: moved to <code>${esc(S.m.work)}/discarded</code>` : 'discarded: left in the inbox folder, hidden here'; };
  for (const r of $$('input[name=imp-mode]')) r.addEventListener('change', syncDisc);
  $('#imp-go').addEventListener('click', async () => {
    const mode = $('input[name=imp-mode]:checked').value;
    try { await api('/api/import', { mode }); S.modal = 'progress'; showProgress('Importing'); poll(true); }
    catch (e) { toast(e.message, null, true); }
  });
}
function showProgress(title) {
  showModal(`<h2>${esc(title)}</h2><div class="sub" id="pr-phase">Starting…</div>
    <div class="progress indet" id="pr-bar"><i></i></div><div class="muted" id="pr-msg"></div>
    <div class="foot" id="pr-foot"><span class="left">You can close this: the work goes on in the background.</span><button class="ghost" data-close>Hide</button></div>`);
  S.modal = 'progress';
}
function updateProgress(st) {
  if (S.modal !== 'progress' || !$('#pr-phase')) return;
  $('#pr-phase').textContent = st.error ? 'Stopped: ' + st.error : st.phase + (st.total ? ` · ${st.done.toLocaleString()} / ${st.total.toLocaleString()}` : '');
  const bar = $('#pr-bar');
  bar.classList.toggle('indet', st.running && !st.total);
  $('i', bar).style.width = st.total ? Math.round(100 * st.done / st.total) + '%' : (st.running ? '' : '100%');
  $('#pr-msg').textContent = st.message || '';
  if (!st.running) {
    const waiting = (S.m?.imports || []).slice(-1)[0]?.waiting;
    $('#pr-foot').innerHTML = `${waiting ? '<button id="pr-finish">Finish now</button>' : ''}<button class="primary" data-close>Close</button>`;
    for (const b of $$('[data-close]', $('#pr-foot'))) b.addEventListener('click', closeModal);
    $('#pr-finish')?.addEventListener('click', () => finishImport(S.m.imports.slice(-1)[0].id));
  }
}
async function finishImport(id) {
  try { await api('/api/finish', { id }); showProgress('Finishing the import'); poll(true); } catch (e) { toast(e.message, null, true); }
}
function openHistory() {
  const imps = [...(S.m.imports || [])].reverse();
  const counts = c => [c.placed && `${c.placed} into album folders`, c.uploaded && `${c.uploaded} uploaded`, c.existing && `${c.existing} already in Immich`, c.discarded && `${c.discarded} discarded`].filter(Boolean).join(' · ') || 'nothing';
  showModal(`<h2>Imports</h2><div class="sub">Undo puts files back in the inbox, sends uploads to Immich's trash and deletes the albums the import created.</div>
    ${imps.length ? imps.map(r => `<div class="hist"><div class="h"><b>${esc(r.when)}</b><span class="st ${r.status}">${r.waiting ? 'waiting for Immich' : esc(r.status)}</span><span class="spacer"></span>
      ${r.waiting ? `<button class="small" data-finish="${r.id}">Finish</button>` : ''}
      ${r.status !== 'undone' && r.status !== 'running' ? `<button class="small danger" data-undo="${r.id}">Undo</button>` : ''}</div>
      <div class="muted" style="font-size:13px">${esc(counts(r.counts || {}))}${r.mode === 'copy' ? ' · copied' : ''}</div>
      ${r.albums?.length ? `<div style="font-size:13px">Albums: ${esc(r.albums.slice(0, 12).join(', '))}${r.albums.length > 12 ? '…' : ''}</div>` : ''}
      ${r.errors?.length ? `<details><summary>${plural(r.errors.length, 'problem')}</summary>${r.errors.map(e => `<div>${esc(e)}</div>`).join('')}</details>` : ''}</div>`).join('')
      : '<div class="empty">No imports yet.</div>'}
    <div class="foot"><button class="primary" data-close>Close</button></div>`, true);
  for (const b of $$('[data-undo]')) b.addEventListener('click', () => confirmUndo(b.dataset.undo));
  for (const b of $$('[data-finish]')) b.addEventListener('click', () => finishImport(b.dataset.finish));
}
function confirmUndo(id) {
  const r = (S.m.imports || []).find(x => x.id === id);
  showModal(`<h2>Undo the import of ${esc(r?.when || '')}?</h2>
    <div class="sub">Files it moved go back to the inbox, copies are deleted, uploads go to Immich's trash, photos come out of the albums it added them to and albums it created are deleted. Your decisions are kept, so you can import again.</div>
    <div class="foot"><button class="ghost" id="un-back">Back</button><button class="primary danger" id="un-go" style="background:var(--bad);border-color:var(--bad);color:#fff">Undo the import</button></div>`);
  $('#un-back').addEventListener('click', openHistory);
  $('#un-go').addEventListener('click', async () => {
    try { await api('/api/undo', { id }); showProgress('Undoing the import'); poll(true); } catch (e) { toast(e.message, null, true); }
  });
}
function openSettings() {
  const m = S.m, s = m.settings, c = m.convention;
  const roots = [...new Set([s.dest_root, ...m.dest_roots].filter(Boolean))];
  showModal(`<h2>Settings</h2><div class="sub">Changes apply to the suggestions straight away. Your decisions are kept.</div>
    <h3 style="font-size:14px;margin:16px 0 4px">Suggestions</h3>
    <label class="row"><span>Extra hours around an album<small>An album covers its first to last photo, widened by this</small></span><input type="number" id="st-margin_h" min="0" step="1" value="${s.margin_h}"></label>
    <label class="row"><span>Camera and place check</span><select id="st-check">
      <option value="normal" ${s.check === 'normal' ? 'selected' : ''}>Normal: a different camera or a far place is a doubt</option>
      <option value="strict" ${s.check === 'strict' ? 'selected' : ''}>Strict: suggest only when camera or place match</option>
      <option value="off" ${s.check === 'off' ? 'selected' : ''}>Off: dates only</option></select></label>
    <label class="row"><span>Same place within (km)</span><input type="number" id="st-max_km" min="0" step="5" value="${s.max_km}"></label>
    <label class="row"><span>Ignore albums longer than (days)<small>“Best of” and favourites albums</small></span><input type="number" id="st-max_span_d" min="0" step="1" value="${s.max_span_d}"></label>
    <label class="row"><span>New group after a pause of (hours)</span><input type="number" id="st-gap_h" min="0" step="1" value="${s.gap_h}"></label>
    <h3 style="font-size:14px;margin:18px 0 4px">New albums</h3>
    <label class="row"><span>New albums go</span><select id="st-new_dest">
      <option value="" ${!s.new_dest ? 'selected' : ''}>Automatic (folder when a library folder is known)</option>
      <option value="folder" ${s.new_dest === 'folder' ? 'selected' : ''}>Into a new folder of the external library</option>
      <option value="upload" ${s.new_dest === 'upload' ? 'selected' : ''}>Uploaded to Immich</option></select></label>
    <label class="row"><span>Library folder<small>Where new album folders are made</small></span><input type="text" id="st-dest_root" list="st-roots" value="${esc(s.dest_root || m.dest_root || '')}"><datalist id="st-roots">${roots.map(r => `<option value="${esc(r)}">`).join('')}</datalist></label>
    <label class="row"><span>Folder names<small>{name} {name_} {year} {date} {month}${c.pairs ? `; detected from ${c.matches} of ${c.pairs} albums` : ''}</small></span><input type="text" id="st-folder_template" value="${esc(s.folder_template || c.template)}"></label>
    ${c.examples.length ? `<div class="hint" style="margin-left:222px">e.g. album “${esc(c.examples[0][0])}” is in folder “${esc(c.examples[0][1])}”</div>` : ''}
    <label class="row"><span>RAW files go to<small>Empty: next to the other photos</small></span><input type="text" id="st-raw_dir" value="${esc(s.raw_dir)}" placeholder="e.g. RAW → library/RAW/album folder"></label>
    <div class="foot"><button class="left ghost" id="st-rescan">Look for new files</button><button class="ghost" data-close>Cancel</button><button class="primary" id="st-save">Save</button></div>`, true);
  $('#st-save').addEventListener('click', async () => {
    const body = {};
    for (const k of ['margin_h', 'max_km', 'max_span_d', 'gap_h']) body[k] = +$('#st-' + k).value;
    for (const k of ['check', 'new_dest', 'dest_root', 'folder_template', 'raw_dir']) body[k] = $('#st-' + k).value.trim();
    if (body.folder_template === c.template) body.folder_template = '';
    if (body.dest_root === m.dest_root && !s.dest_root) body.dest_root = '';
    try { await api('/api/settings', body); closeModal(); await loadModel(); toast('Settings saved'); } catch (e) { toast(e.message, null, true); }
  });
  $('#st-rescan').addEventListener('click', rescan);
}
async function rescan() {
  try { await api('/api/rescan', {}); closeModal(); renderLoading({ phase: 'Looking for new files' }); poll(true); } catch (e) { toast(e.message, null, true); }
}
function openHelp() {
  const k = [['J / ↓', 'Next group'], ['K / ↑', 'Previous group'], ['A', 'Add to the suggested album'], ['O', 'Choose another album'],
    ['N', 'New album'], ['X', 'Discard'], ['L', 'Later'], ['U', 'Undecide'], ['Enter', 'Open the first photo'], ['Click', 'Select a photo (Shift: a range)'],
    ['Double-click', 'Open a photo'], ['Z', 'Undo the last decision'], ['− / +', 'Thumbnail size'], ['1 2 3 4', 'To do · All · Duplicates · Decided'], ['Esc', 'Deselect / close']];
  showModal(`<h2>Keyboard</h2><div class="sub">With photos selected, A O N X L U apply to them; otherwise to the highlighted group.</div>
    <div class="help-grid">${k.map(([a, b]) => `<kbd>${a}</kbd><span>${b}</span>`).join('')}</div>
    <p class="muted" style="font-size:13px;margin-top:16px">Choices made for a whole group skip duplicates Immich already has a better copy of: those are discarded. Select a photo to decide for it alone.</p>
    <div class="foot"><span class="left">Immich Inbox ${esc(S.m?.version || '')}</span><button class="primary" data-close>Close</button></div>`);
}

/* ---------------------------------------------------------------- status polling */
let pollTimer = null;
async function poll(soon) {
  clearTimeout(pollTimer);
  if (soon) { pollTimer = setTimeout(poll, 300); return; }
  let st;
  try { st = await api('/api/status'); } catch { pollTimer = setTimeout(poll, 3000); return; }
  const was = S.job;
  S.job = st;
  renderJob(st);
  updateProgress(st);
  if (!S.m) {
    if (st.running) renderLoading(st);
    else if (st.error) renderLoading(st);
    else await loadModel();
  } else if (was && was.running && !st.running) {
    await loadModel();
    if (S.modal !== 'progress') toast(st.error ? 'Stopped: ' + st.error : (st.message || 'Done'), null, !!st.error);
    updateProgress(st);
  }
  pollTimer = setTimeout(poll, st.running ? 700 : 4000);
}
function renderJob(st) {
  const el = $('#job');
  if (st.running) {
    const pct = st.total ? Math.round(100 * st.done / st.total) : 0;
    el.innerHTML = `<span>${esc(st.phase)}${st.total ? ` ${st.done.toLocaleString()}/${st.total.toLocaleString()}` : '…'}</span><span class="bar-mini"><i style="width:${pct}%"></i></span>`;
  } else if (st.prefetch && st.prefetch.total && st.prefetch.done < st.prefetch.total) {
    el.innerHTML = `<span title="Thumbnails are made in the background">Preparing thumbnails ${st.prefetch.done.toLocaleString()}/${st.prefetch.total.toLocaleString()}</span>`;
  } else el.innerHTML = '';
  $('#btn-import').disabled = st.running || $('#btn-import').textContent === 'Import';
}

/* ---------------------------------------------------------------- toast */
let toastTimer = null;
function toast(msg, undo, err) {
  const t = $('#toast');
  t.className = 'toast' + (err ? ' err' : '');
  t.innerHTML = `<span>${esc(msg)}</span>${undo ? '<button id="toast-undo">Undo <kbd>Z</kbd></button>' : ''}`;
  t.hidden = false;
  if (undo) $('#toast-undo').addEventListener('click', () => { t.hidden = true; undo(); });
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, err ? 8000 : 4000);
}

/* ---------------------------------------------------------------- events */
document.addEventListener('click', e => {
  const t = e.target;
  const filt = t.closest('[data-filter]');
  if (filt) { e.preventDefault(); setFilter(filt.dataset.filter); return; }
  const z = t.closest('[data-zoom]');
  if (z) return zoom(+z.dataset.zoom);
  if (t.closest('[data-act="accept-confirmed"]')) return acceptSuggestion(S.m.files.filter(f => !S.dec[f.i] && f.sg?.a && f.sg.ok));
  if (t.closest('[data-act="skip-dups"]')) {
    const ids = S.m.files.filter(f => !S.dec[f.i] && f.dup && (isRedundant(f) || f.dup.k === 'immich')).map(f => f.i);
    return decide([[ids, { a: 'discard' }]], `${plural(ids.length, 'duplicate')} discarded`);
  }
  if (t.closest('[data-act="rescan"]')) return rescan();
  const sel = t.closest('[data-sel]');
  if (sel) return selAction(sel.dataset.sel, sel.dataset.id);
  const lb = t.closest('[data-lb]');
  if (lb) return lbAction(lb.dataset.lb, lb.dataset.id);
  const card = t.closest('.group');
  if (card) {
    const g = S.groups.find(x => x.id === card.dataset.g);
    if (S.focus !== g.id) { S.focus = g.id; markFocus(); }
    const th = t.closest('.th');
    if (th) {
      if (t.closest('[data-act="open"]')) return openLightbox(th.dataset.f);
      return toggleSelect(th.dataset.f, e.shiftKey);
    }
    const chip = t.closest('[data-album]');
    if (chip) return applyToGroup(g, { a: 'album', id: chip.dataset.album });
    const act = t.closest('[data-act]')?.dataset.act;
    if (act) groupAction(g, act);
  }
});
document.addEventListener('dblclick', e => {
  const th = e.target.closest('.th');
  if (th) openLightbox(th.dataset.f);           // the two clicks before it have toggled the selection back
});
document.addEventListener('error', e => {
  const img = e.target;
  if (img.tagName === 'IMG' && img.closest('.th')) {
    const f = S.files.get(img.closest('.th').dataset.f);
    img.outerHTML = `<span class="ph">${esc(f ? f.x : '?')}</span>`;
  }
}, true);
$('#btn-import').addEventListener('click', openImport);
$('#btn-history').addEventListener('click', () => S.m && openHistory());
$('#btn-settings').addEventListener('click', () => S.m && openSettings());
$('#btn-help').addEventListener('click', openHelp);
$('#lb-close').addEventListener('click', closeLightbox);
$('#lb-prev').addEventListener('click', () => lbStep(-1));
$('#lb-next').addEventListener('click', () => lbStep(1));
$('#modal-back').addEventListener('mousedown', e => { if (e.target.id === 'modal-back' && S.modal !== 'progress') closeModal(); });

function groupAction(g, act) {
  if (act === 'accept') return acceptSuggestion(visible(g));
  if (act === 'pick') return openPicker(groupCtx(g));
  if (act === 'new') return openNewAlbum(groupCtx(g), '');
  if (act === 'discard') return applyToGroup(g, { a: 'discard' });
  if (act === 'later') return applyToGroup(g, { a: 'later' });
  if (act === 'clear') return applyToGroup(g, null);
  if (act === 'expand') { S.expanded.add(g.id); afterChange(new Set([g.id])); }
}
function selAction(act, id) {
  if (!S.sel.size) return;
  if (act === 'album') return applyToSelection({ a: 'album', id });
  if (act === 'pick') return openPicker(selCtx());
  if (act === 'new') return openNewAlbum(selCtx(), '');
  if (act === 'discard') return applyToSelection({ a: 'discard' });
  if (act === 'later') return applyToSelection({ a: 'later' });
  if (act === 'clear') return applyToSelection(null);
  if (act === 'none') return clearSelection();
}
function lbAction(act, id) {
  if (act === 'album') return lbDecide({ a: 'album', id });
  if (act === 'pick') return openPicker(lbCtx());
  if (act === 'new') return openNewAlbum(lbCtx(), '');
  if (act === 'discard') return lbDecide({ a: 'discard' });
  if (act === 'later') return lbDecide({ a: 'later' });
  if (act === 'clear') return lbDecide(null);
}
function setFilter(k) {
  if (!FILTERS[k]) return;
  S.filter = k;
  store.set('filter', k);
  clearSelection();
  renderList();
  window.scrollTo(0, 0);
}
function zoom(step) {
  S.zoom = Math.max(0, Math.min(TILES.length - 1, S.zoom + step));
  store.set('zoom', S.zoom);
  document.documentElement.style.setProperty('--tile', TILES[S.zoom] + 'px');
}

document.addEventListener('keydown', e => {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const typing = /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement?.tagName);
  if (S.modal) {
    if (e.key === 'Escape') closeModal();
    return;
  }
  if (typing || !S.m) return;
  if (e.key === 'Enter' && document.activeElement?.tagName === 'BUTTON') return;
  const k = e.key.toLowerCase();
  if (S.lb) {
    const f = S.files.get(S.lb.ids[S.lb.i]);
    const map = { arrowleft: () => lbStep(-1), arrowright: () => lbStep(1), escape: closeLightbox,
      a: () => f?.sg?.a && lbDecide({ a: 'album', id: f.sg.a }), o: () => openPicker(lbCtx()), n: () => openNewAlbum(lbCtx(), ''),
      x: () => lbDecide({ a: 'discard' }), l: () => lbDecide({ a: 'later' }), u: () => lbDecide(null), z: undoLast };
    if (map[k]) { e.preventDefault(); map[k](); }
    return;
  }
  const g = focusedGroup();
  const hasSel = S.sel.size > 0;
  const actions = {
    j: () => moveFocus(1), arrowdown: () => moveFocus(1), k: () => moveFocus(-1), arrowup: () => moveFocus(-1),
    a: () => { if (!hasSel) return g && groupAction(g, 'accept'); const fs = [...S.sel].map(id => S.files.get(id)); clearSelection(); acceptSuggestion(fs); },
    o: () => hasSel ? openPicker(selCtx()) : g && openPicker(groupCtx(g)),
    n: () => hasSel ? openNewAlbum(selCtx(), '') : g && openNewAlbum(groupCtx(g), ''),
    x: () => hasSel ? applyToSelection({ a: 'discard' }) : g && groupAction(g, 'discard'),
    l: () => hasSel ? applyToSelection({ a: 'later' }) : g && groupAction(g, 'later'),
    u: () => hasSel ? applyToSelection(null) : g && groupAction(g, 'clear'),
    enter: () => { const f = g && visible(g)[0]; if (f) openLightbox(f.i); },
    escape: () => clearSelection(), z: undoLast, '?': openHelp, '-': () => zoom(-1), '+': () => zoom(1), '=': () => zoom(1),
    1: () => setFilter('todo'), 2: () => setFilter('all'), 3: () => setFilter('dups'), 4: () => setFilter('decided'),
  };
  const fn = actions[k] || actions[e.key];
  if (fn) { e.preventDefault(); fn(); }
});

/* ---------------------------------------------------------------- go */
renderLoading({ phase: 'Connecting' });
poll();
