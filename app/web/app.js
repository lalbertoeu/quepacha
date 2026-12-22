'use strict';
const $ = id => document.getElementById(id);
const el = (tag, cls, ...kids) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  n.append(...kids.filter(k => k != null && k !== ''));
  return n;
};
const store = {
  get(k, d) { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private window */ } },
};
const SVG = {
  search: '<circle cx="11" cy="11" r="6"/><path d="M20 20l-4.5-4.5"/>', back: '<path d="M15 5l-7 7 7 7"/>',
  up: '<path d="M5 15l7-7 7 7"/>', down: '<path d="M5 9l7 7 7-7"/>', next: '<path d="M9 5l7 7-7 7"/>',
  close: '<path d="M5 5l14 14M19 5L5 19"/>', theme: '<path d="M20 14A8 8 0 0 1 10 4a8 8 0 1 0 10 10z"/>',
  user: '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-5 4-7 8-7s8 2 8 7"/>',
  doc: '<path d="M6 3h8l4 4v14H6zM14 3v4h4"/>', save: '<path d="M12 4v11M7 11l5 5 5-5M5 20h14"/>',
  call: '<path d="M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a1 1 0 0 1-1 1A15 15 0 0 1 4 5a1 1 0 0 1 1-1z"/>',
};
// Only ever receives constants from this file.
const svg = (body, box = '0 0 24 24') => {
  const t = document.createElement('template');
  t.innerHTML = `<svg viewBox="${box}" aria-hidden="true">${body}</svg>`;
  return t.content.firstChild;
};
const PLAY = '<path d="M7 4l13 8-13 8z"/>', PAUSE = '<path d="M6 4h4v16H6zM14 4h4v16h-4z"/>';
const TICKS = '<path d="M1 6l3 3 6-7M6 8l1 1 6-7"/>';
const iconButton = (name, label, fn) => {
  const b = el('button', 'icon', svg(SVG[name]));
  b.title = label; b.setAttribute('aria-label', label); b.onclick = fn;
  return b;
};
for (const [id, i] of [['theme', 'theme'], ['settings', 'user'], ['back', 'back'], ['find', 'search'], ['fprev', 'up'], ['fnext', 'down'], ['down', 'down']]) $(id).append(svg(SVG[i]));

const CHUNK = 150;
let data = { chats: [], me: null, people: [], errors: [] };
let chat = null, from = 0, to = 0, player = null, hits = [], hit = -1, version = '';
const api = async p => { const r = await fetch(p); if (!r.ok) throw new Error(r.status); return r.json(); };

/* ---------- helpers ---------- */
const hash = s => { let h = 0; for (const c of s || '') h = (h * 31 + c.codePointAt(0)) >>> 0; return h % 8; };
const initials = s => (s.match(/[\p{L}\p{N}]+/gu) || ['?']).slice(0, 2).map(w => [...w][0].toUpperCase()).join('');
function avatar(s, photo, group) {
  const n = el('div', 'av h' + hash(s), initials(s));
  if (photo) {
    const i = el('img'); i.src = photo; i.alt = ''; i.loading = 'lazy';
    i.onerror = () => i.remove(); // the initials stay underneath
    n.append(i);
  }
  if (!group) return n;
  const dot = el('span', 'dot');
  dot.title = 'Grupo'; dot.setAttribute('role', 'img'); dot.setAttribute('aria-label', 'Grupo');
  return el('div', 'avw', n, dot);
}
const hhmm = ts => ts.slice(11, 16);
const dayKey = ts => ts.slice(0, 10);
const localDay = d => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
const daysAgo = k => Math.round((new Date(localDay(new Date())) - new Date(k)) / 864e5);
function dayLabel(ts) {
  const k = dayKey(ts), n = daysAgo(k), d = new Date(k + 'T12:00');
  if (n === 0) return 'Hoy';
  if (n === 1) return 'Ayer';
  if (n > 1 && n < 7) return d.toLocaleDateString('es', { weekday: 'long' });
  return d.toLocaleDateString('es', { day: 'numeric', month: 'long', year: 'numeric' });
}
const shortDate = ts => { const n = daysAgo(dayKey(ts)); return n === 0 ? hhmm(ts) : n > 0 && n < 7 ? dayLabel(ts) : new Date(ts).toLocaleDateString('es'); };
const secs = s => isFinite(s) ? `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}` : '0:00';
const KIND = { image: '📷 Foto', video: '🎥 Vídeo', gif: 'GIF', audio: '🎤 Audio', sticker: 'Sticker', contact: '👤 Contacto', file: '📄 Documento' };
function preview(m) {
  if (m.type === 'deleted') return '🚫 Mensaje eliminado';
  if (m.type === 'call') return '📞 ' + m.text;
  if (m.type === 'media') return m.kind === 'file' && m.filename ? '📄 ' + m.filename : KIND[m.kind] + (m.text ? ' · ' + m.text : '');
  return m.text;
}
const URL_RE = /\b(?:https?:\/\/|www\.)[^\s<>"]+[^\s<>".,;:!?)\]}'»]/gi;

function highlight(parent, text, q) {
  const low = text.toLowerCase();
  // Case folding can change lengths; then offsets would not match the original.
  if (!q || low.length !== text.length) return parent.append(text);
  let i = 0, j;
  while ((j = low.indexOf(q, i)) >= 0) { parent.append(text.slice(i, j), el('mark', '', text.slice(j, j + q.length))); i = j + q.length; }
  parent.append(text.slice(i));
}
function styled(parent, text, q) {
  const rx = /```([\s\S]+?)```|`([^`\n]+)`|(?<![\p{L}\p{N}*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\p{L}\p{N}*])|(?<![\p{L}\p{N}_])_(?=\S)([^_\n]+?)(?<=\S)_(?![\p{L}\p{N}_])|(?<![\p{L}\p{N}~])~(?=\S)([^~\n]+?)(?<=\S)~(?![\p{L}\p{N}~])/gu;
  let i = 0;
  for (const m of text.matchAll(rx)) {
    highlight(parent, text.slice(i, m.index), q);
    const code = m[1] ?? m[2], n = el(code != null ? 'code' : m[3] ? 'b' : m[4] ? 'i' : 's');
    if (code != null) highlight(n, code, q); else styled(n, m[3] ?? m[4] ?? m[5], q);
    parent.append(n);
    i = m.index + m[0].length;
  }
  highlight(parent, text.slice(i), q);
}
function rich(text, q) {
  const n = el('div', 'tx');
  if ([...text].length <= 8 && /^(?:\p{Extended_Pictographic}|\p{Emoji_Modifier}|‍|️|\s)+$/u.test(text)) n.classList.add('big');
  let i = 0;
  for (const m of text.matchAll(URL_RE)) {
    styled(n, text.slice(i, m.index), q);
    const a = el('a');
    highlight(a, m[0], q);
    a.href = /^http/i.test(m[0]) ? m[0] : 'https://' + m[0];
    a.target = '_blank'; a.rel = 'noopener noreferrer';
    n.append(a);
    i = m.index + m[0].length;
  }
  styled(n, text.slice(i), q);
  return n;
}

/* ---------- sidebar ---------- */
const seen = () => store.get('seen', {});
async function loadChats() {
  data = await api('/api/chats?seen=' + encodeURIComponent(JSON.stringify(seen())));
  version = data.version;
  const s = seen();
  for (const c of data.chats) s[c.id] ??= c.last.ts;
  store.set('seen', s);
  $('errors').replaceChildren(...data.errors.map(e => el('div', '', `Problema con «${e.file}»: ${e.error}`)));
  const total = data.chats.reduce((n, c) => n + c.unread, 0);
  document.title = (total ? `(${total}) ` : '') + 'Quepacha';
  await renderList();
}
function row(title, text, ts, on, badge, photo, group) {
  return el('button', 'row' + (on ? ' on' : '') + (badge ? ' new' : ''), avatar(title, photo, group),
    el('div', 'body',
      el('div', 'l', el('span', 't', title), el('time', '', shortDate(ts))),
      el('div', 'l', el('span', 'p', text), badge ? el('span', 'badge', String(badge)) : '')));
}
let searchSeq = 0;
async function renderList() {
  const seq = ++searchSeq, q = $('q').value.trim().toLowerCase(), out = [];
  const list = data.chats.filter(c => !q || c.title.toLowerCase().includes(q));
  for (const c of list) {
    const who = c.last.me ? '✓✓ ' : c.group && c.last.sender ? c.last.sender + ': ' : '';
    const r = row(c.title, who + preview(c.last), c.last.ts, chat?.id === c.id, c.unread, c.photo, c.group);
    r.onclick = () => openChat(c.id);
    out.push(r);
  }
  if (q.length >= 2) {
    const found = (await api('/api/search?q=' + encodeURIComponent(q))).hits;
    if (seq !== searchSeq) return;
    if (list.length) out.unshift(el('div', 'sec', 'Chats'));
    if (found.length) out.push(el('div', 'sec', 'Mensajes'));
    for (const h of found) {
      const r = row(h.title, (h.me ? 'Tú: ' : '') + preview(h), h.ts, false, 0, h.photo, h.group);
      r.onclick = () => openChat(h.chat, h.id);
      out.push(r);
    }
  }
  if (!out.length) out.push(el('div', 'none', q ? 'Sin resultados' : 'No hay chats. Deja los zip exportados en la carpeta.'));
  $('list').replaceChildren(...out);
}

/* ---------- conversation ---------- */
let openSeq = 0;
async function openChat(id, target) {
  const seq = ++openSeq, c = await api('/api/chat/' + id);
  if (seq !== openSeq) return;
  const fresh = chat?.id !== id;
  chat = c;
  if (fresh) { closeFind(); $('info').hidden = true; }
  $('empty').hidden = true; $('chat').hidden = false;
  document.body.classList.add('open');
  const last = c.messages[c.messages.length - 1], n = c.sources.length;
  $('head').replaceChildren(avatar(c.title, c.photo, c.group), el('div', '', el('b', '', c.title),
    el('small', '', `${n === 1 ? '1 exportación' : n + ' exportaciones'} · hasta el ${new Date(last.ts).toLocaleDateString('es')}`)));
  $('jump').min = dayKey(c.messages.find(m => m.type !== 'system')?.ts || last.ts);
  $('jump').max = dayKey(last.ts);
  const s = seen();
  s[id] = c.messages.reduce((a, m) => m.ts > a ? m.ts : a, s[id] || '');
  store.set('seen', s);
  if (target && c.messages.some(m => m.id === target)) { from = to = 0; show(target); } else tail();
  await loadChats();
}
let stick = false;
function keepBottom() { if (stick) $('msgs').scrollTop = $('msgs').scrollHeight; }
function tail() {
  to = chat.messages.length; from = Math.max(0, to - CHUNK);
  paint();
  stick = true; keepBottom();
}
function show(id) {
  const i = chat.messages.findIndex(m => m.id === id);
  if (i < 0) return;
  if (i < from || i >= to) {
    from = Math.max(0, i - CHUNK / 2); to = Math.min(chat.messages.length, i + CHUNK / 2);
    paint();
  }
  const n = $('msgs').querySelector(`[data-id="${id}"]`);
  stick = false;
  n.scrollIntoView({ block: 'center' });
  n.classList.remove('flash'); void n.offsetWidth; n.classList.add('flash');
}
function nodes(a, b) {
  const out = [], q = $('findbar').hidden ? '' : $('fq').value.trim().toLowerCase();
  for (let i = a; i < b; i++) {
    const m = chat.messages[i], p = chat.messages[i - 1];
    if (!p || dayKey(p.ts) !== dayKey(m.ts)) out.push(el('div', 'day', el('span', '', dayLabel(m.ts))));
    out.push(bubble(m, p, q));
  }
  return out;
}
function paint() { stop(); $('msgs').replaceChildren(...nodes(from, to)); }
function floatDay() {
  const b = $('msgs'), kids = b.children;
  let lo = 0, hi = kids.length - 1;
  while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (kids[mid].offsetTop <= b.scrollTop + 8) lo = mid; else hi = mid - 1; }
  const n = kids[lo];
  const m = n?.dataset.id && chat.messages.find(x => x.id === n.dataset.id);
  // Hidden while a real separator sits under it.
  $('float').hidden = !m || b.scrollTop < 8 || !!kids[lo + 1]?.matches('.day') && kids[lo + 1].offsetTop < b.scrollTop + 44;
  if (m) $('float').firstChild.textContent = dayLabel(m.ts);
}
let filling = false;
function scrolled() {
  const b = $('msgs');
  $('down').hidden = to === chat.messages.length && b.scrollHeight - b.scrollTop - b.clientHeight < 300;
  if (filling) return;
  filling = true;
  if (b.scrollTop < 400 && from > 0) {
    const a = Math.max(0, from - CHUNK), h = b.scrollHeight, t = b.scrollTop;
    b.prepend(...nodes(a, from));
    from = a;
    if (b.scrollTop === t) b.scrollTop = t + b.scrollHeight - h;
  }
  if (to < chat.messages.length && b.scrollHeight - b.scrollTop - b.clientHeight < 400) {
    const z = Math.min(chat.messages.length, to + CHUNK);
    b.append(...nodes(to, z));
    to = z;
  }
  floatDay();
  filling = false;
}
function bubble(m, p, q) {
  if (m.type === 'system') {
    const n = el('div', 'sys' + (/cifrad|encrypted/i.test(m.text) ? ' enc' : ''), el('span', '', m.text));
    n.dataset.id = m.id;
    return n;
  }
  const first = !p || p.type === 'system' || p.sender !== m.sender || dayKey(p.ts) !== dayKey(m.ts);
  const line = el('div', 'm' + (m.me ? ' me' : '') + (first ? ' first' : '')), b = el('div', 'b');
  line.dataset.id = m.id;
  if (chat.group && !m.me) line.append(first ? avatar(m.sender, chat.photos[m.sender]) : el('div', 'gap'));
  if (chat.group && !m.me && first) b.append(el('div', 'who c' + hash(m.sender), m.sender));
  if (m.type === 'media') media(m, b, line, q);
  else if (m.type === 'deleted') b.append(el('span', 'off', '🚫 ' + m.text));
  else if (m.type === 'call') b.append(el('div', 'doc', el('span', 'ic', svg(SVG.call)), el('span', '', m.text)));
  if (m.text && (m.type === 'text' || m.type === 'media')) b.append(rich(m.text, q));
  if (m.deleted && m.type !== 'deleted') b.append(el('div', 'gone', '🚫 Eliminado después; conservado de una exportación anterior'));
  const meta = el('span', 'meta', m.edited ? 'Editado ' : '', hhmm(m.ts), m.me ? svg(TICKS, '0 0 16 11') : '');
  meta.title = new Date(m.ts).toLocaleString('es');
  const t = b.lastElementChild;
  if (t?.matches('.tx:not(.big)')) t.append(meta); else b.append(meta);
  line.append(b);
  return line;
}
function media(m, b, line, q) {
  if (!m.url) return b.append(el('span', 'off', (KIND[m.kind] || 'Archivo') + ' no incluido en la exportación'));
  if (m.kind === 'image' || m.kind === 'video' || m.kind === 'gif') {
    b.classList.add('vis');
    if (!m.text && !m.deleted) b.classList.add('only');
    const w = el('button', 'ph');
    w.setAttribute('aria-label', KIND[m.kind]);
    if (m.kind === 'image' || /\.gif$/i.test(m.filename)) {
      const i = el('img'); i.loading = 'lazy'; i.alt = 'Foto'; i.src = m.url;
      // Formats the browser cannot decode (e.g. HEIC) become a download.
      i.onerror = () => { b.classList.remove('only'); w.replaceWith(fileCard(m, q)); };
      i.onload = keepBottom;
      w.append(i);
    } else {
      const v = el('video'); v.src = m.url + '#t=0.1'; v.muted = true; v.playsInline = true; v.preload = 'metadata';
      v.onloadedmetadata = keepBottom;
      if (m.kind === 'gif') { v.loop = true; lazy.observe(v); w.append(v, el('span', 'tag', 'GIF')); }
      else w.append(v, el('span', 'play', svg(PLAY)));
    }
    w.onclick = () => lightbox(m);
    b.append(w);
  } else if (m.kind === 'sticker') {
    line.classList.add('st');
    const i = el('img'); i.loading = 'lazy'; i.alt = 'Sticker'; i.src = m.url; b.append(i);
  } else if (m.kind === 'audio') audio(m, b);
  else b.append(fileCard(m, q));
}
function fileCard(m, q) {
  const name = el('span');
  highlight(name, m.filename, q);
  const a = el('a', 'doc', el('span', 'ic', svg(SVG.doc)), el('div', '', name, el('small', '', m.filename.split('.').pop().toUpperCase())));
  a.href = m.url; a.target = '_blank'; a.rel = 'noopener';
  return a;
}
const lazy = new IntersectionObserver(es => es.forEach(e => {
  const t = e.target;
  if (t.tagName === 'VIDEO') e.isIntersecting ? t.play().catch(() => {}) : t.pause();
  else if (e.isIntersecting) { lazy.unobserve(t); t.wave(); }
}));
const canOpus = !!new Audio().canPlayType('audio/ogg; codecs=opus');
const audioUrl = m => m.url + (/\.amr$/i.test(m.filename) || (!canOpus && /\.(opus|ogg)$/i.test(m.filename)) ? '?fmt=m4a' : '');
let decoder;
function audio(m, b) {
  const btn = el('button', '', svg(PLAY)), cv = el('canvas'), sp = el('button', 'sp', '1×'), dur = el('span', 'dur', '0:00');
  btn.setAttribute('aria-label', 'Reproducir audio'); sp.setAttribute('aria-label', 'Velocidad');
  const a = new Audio(); a.preload = 'none'; a.src = audioUrl(m);
  let bars = Array(44).fill(0.12), length = 0;
  const total = () => isFinite(a.duration) && a.duration || length;
  const draw = () => {
    const r = devicePixelRatio || 1, w = cv.clientWidth, h = cv.clientHeight, g = cv.getContext('2d');
    cv.width = w * r; cv.height = h * r; g.scale(r, r);
    const done = total() ? a.currentTime / total() : 0, step = w / bars.length;
    const css = getComputedStyle(document.documentElement);
    bars.forEach((v, i) => {
      g.fillStyle = css.getPropertyValue(i / bars.length < done ? '--accent' : '--soft').trim();
      const bh = Math.max(3, v * h);
      g.fillRect(i * step, (h - bh) / 2, Math.max(1.5, step - 2), bh);
    });
    dur.textContent = secs(a.currentTime || total());
  };
  a.onloadedmetadata = a.ontimeupdate = draw;
  a.onplay = () => btn.replaceChildren(svg(PAUSE));
  a.onpause = () => btn.replaceChildren(svg(PLAY));
  a.onended = () => { a.currentTime = 0; draw(); autoNext(m); };
  a.onerror = () => { dur.textContent = 'No se puede reproducir'; };
  btn.onclick = () => {
    if (!a.paused) return a.pause();
    if (player && player !== a) player.pause();
    player = a; a.play().catch(() => {});
  };
  sp.onclick = () => { a.playbackRate = { 1: 1.5, 1.5: 2, 2: 1 }[a.playbackRate]; sp.textContent = a.playbackRate + '×'; };
  cv.onclick = e => { if (total()) { a.currentTime = e.offsetX / cv.clientWidth * total(); draw(); } };
  cv.wave = async () => {
    draw();
    try {
      const buf = await (await fetch(audioUrl(m))).arrayBuffer();
      decoder ||= new OfflineAudioContext(1, 1, 44100);
      const pcm = await decoder.decodeAudioData(buf), ch = pcm.getChannelData(0), n = Math.floor(ch.length / bars.length);
      const peaks = bars.map((_, i) => { let s = 0; for (let k = i * n; k < (i + 1) * n; k += 8) s += ch[k] * ch[k]; return Math.sqrt(s); });
      const top = Math.max(...peaks) || 1;
      length = pcm.duration;
      bars = peaks.map(p => p / top);
    } catch { a.preload = 'metadata'; a.load(); /* keep the flat bars */ }
    draw();
  };
  lazy.observe(cv);
  b.append(el('div', 'au', btn, cv, sp), dur);
  b.playAudio = () => btn.click();
}
function autoNext(m) {
  const n = chat.messages[chat.messages.findIndex(x => x.id === m.id) + 1];
  if (n?.kind === 'audio' && n.url) $('msgs').querySelector(`[data-id="${n.id}"] .b`)?.playAudio?.();
}
function stop() { player?.pause(); player = null; }

/* ---------- lightbox ---------- */
const isVisual = x => x.url && ['image', 'video', 'gif'].includes(x.kind);
const isStill = x => x.kind === 'image' || x.kind === 'sticker' || /\.gif$/i.test(x.filename);
// Items from the gallery carry their own chat; the rest belong to the open one.
function lightbox(m, all = chat.messages.filter(isVisual)) {
  stop();
  let i = all.findIndex(x => x.id === m.id && x.chat === m.chat);
  const draw = () => {
    const x = all[i], view = el('div');
    if (isStill(x)) { const n = el('img'); n.src = x.url; n.alt = 'Foto'; view.append(n); }
    else {
      const n = el(x.kind === 'audio' ? 'audio' : 'video');
      n.src = x.kind === 'audio' ? audioUrl(x) : x.url; n.controls = true; n.autoplay = true; n.loop = x.kind === 'gif';
      view.append(n);
    }
    const save = el('a', 'icon', svg(SVG.save)); save.href = x.url + '?dl=1'; save.title = 'Descargar'; save.setAttribute('aria-label', 'Descargar');
    const from = [x.title, x.me ? 'Tú' : x.sender !== x.title && x.sender, new Date(x.ts).toLocaleString('es'), bytes(x.size), x.zip];
    $('box').replaceChildren(
      el('div', 'bar', el('span', '', from.filter(Boolean).join(' · ')), save,
        iconButton('search', 'Ver en el chat', () => { closeBox(); goTo(x); }), iconButton('close', 'Cerrar', closeBox)),
      el('div', 'stage', iconButton('back', 'Anterior', () => move(-1)), view, iconButton('next', 'Siguiente', () => move(1))));
  };
  const move = d => { if (all[i + d]) { i += d; draw(); } };
  $('box').move = move;
  draw();
  $('box').hidden = false;
}
async function goTo(x) {
  if (!x.chat) return show(x.id);
  await closeGallery();
  openChat(x.chat, x.id);
}
function closeBox() { $('box').hidden = true; $('box').replaceChildren(); }

/* ---------- media gallery ---------- */
const SECTIONS = [['', 'Todo'], ['image', 'Fotos'], ['video', 'Vídeos'], ['gif', 'GIF'], ['audio', 'Audios'], ['pdf', 'PDF'],
  ['file', 'Otros documentos'], ['sticker', 'Stickers'], ['contact', 'Contactos'], ['link', 'Enlaces']];
const ICON = { audio: '🎤', pdf: '📕', file: '📄', contact: '👤', image: '📷', video: '🎥', gif: '🎞️', sticker: '🏷️' };
let items = [], total = 0, sec = '', galSeq = 0, loading = false, stale = false;
const bytes = n => {
  if (n == null) return '';
  const u = ['B', 'KB', 'MB', 'GB'];
  let i = 0;
  while (n >= 1000 && i < 3) { n /= 1000; i++; }
  return n.toLocaleString('es', { maximumFractionDigits: n < 10 && i ? 1 : 0 }) + ' ' + u[i];
};
async function loadGallery(reset, keep = 0) {
  if (loading && !reset) return;
  loading = true;
  const seq = ++galSeq;
  const p = new URLSearchParams({ section: sec, sort: $('gsort').value, chat: $('gchat').value, from: $('gfrom').value,
    q: $('gq').value, group: $('ggroup').checked && sec !== 'link' ? 1 : '', offset: reset ? 0 : items.length, limit: Math.max(120, keep) });
  try {
    const r = await api('/api/gallery?' + p);
    if (seq !== galSeq) return;
    total = r.total;
    if (reset) { items = []; $('gitems').replaceChildren(); if (!keep) $('gscroll').scrollTop = 0; }
    items.push(...r.items);
    const links = sec === 'link';
    $('gitems').classList.toggle('links', links);
    $('gitems').append(...r.items.map(links ? linkCard : tile));
    $('gsum').textContent = links ? `${total.toLocaleString('es')} enlaces`
      : `${total.toLocaleString('es')} ${$('ggroup').checked ? 'archivos distintos' : 'archivos'} · ${bytes(r.bytes)}`;
    $('gend').className = total ? '' : 'none';
    $('gend').textContent = total ? '' : 'Sin resultados';
    // Links are not files: they stay out of "Todo".
    const sum = Object.entries(r.counts).reduce((a, [k, n]) => k === 'link' ? a : a + n, 0);
    $('gsec').replaceChildren(...SECTIONS.filter(([k]) => !k || k === sec || r.counts[k]).map(([k, t]) => {
      const b = el('button', k === sec ? 'on' : '', `${t} ${(k ? r.counts[k] || 0 : sum).toLocaleString('es')}`);
      b.onclick = () => setSection(k);
      return b;
    }));
  } finally {
    if (seq === galSeq) loading = false;
  }
  // The observer only fires on changes: keep filling tall screens.
  if (items.length < total && $('gend').getBoundingClientRect().top < innerHeight + 600) loadGallery(false);
}
function tile(x) {
  const opens = x.section === 'pdf' || x.section === 'file' || x.section === 'contact';
  const pic = el(opens ? 'a' : 'button', 'pic' + (x.kind === 'sticker' ? ' st' : ''));
  const big = el('div', 'big', ICON[x.section] || '📄', el('small', '', isVisual(x) || x.kind === 'sticker' ? '' : x.filename));
  pic.append(big);
  if (opens) { pic.href = x.url; pic.target = '_blank'; pic.rel = 'noopener'; }
  else pic.onclick = () => lightbox(x, items.filter(y => isVisual(y) || y.kind === 'audio' || y.kind === 'sticker'));
  if (isVisual(x) || x.kind === 'sticker') {
    // The small copy is cached on the server; the original only if it cannot make one.
    const i = el('img'); i.loading = 'lazy'; i.alt = x.filename; i.src = x.url + '?thumb=1';
    i.onload = () => { big.hidden = true; }; // transparent pictures must not show the icon through
    i.onerror = () => {
      i.onerror = () => i.remove(); // leaves the icon behind
      if (isStill(x) || x.kind === 'sticker') i.src = x.url; else i.remove();
    };
    pic.append(i);
    if (!isStill(x)) pic.append(el('span', 'play', svg(PLAY)));
  }
  const name = el('span', '', x.filename);
  name.title = x.filename;
  const date = el('span', '', `${new Date(x.ts).toLocaleDateString('es')} · ${bytes(x.size)}`);
  if (x.shares) {  // grouped: the same file, with every chat it went to
    const n = x.shares.length, list = el('div', 'shares', ...x.shares.slice(0, 2).map(shareTag));
    const more = n > 2 ? el('button', 'more', `Ver los ${n} chats`) : null;
    if (more) more.onclick = () => { list.append(...x.shares.slice(2).map(shareTag)); more.remove(); };
    return el('div', 'tile', pic, el('div', 'cap', name, date, n > 1 ? el('b', '', `En ${n} chats`) : '', list, more));
  }
  const who = x.me ? 'Tú' : x.sender;
  const src = el('button', 'src h' + hash(x.title), (x.group ? '👥 ' : '') + x.title);
  src.title = `Ver en el chat «${x.title}»\nEnviado por: ${who}\nArchivo: ${x.zip}`;
  src.onclick = () => goTo(x);
  return el('div', 'tile', pic, el('div', 'cap', src,
    el('span', '', x.me ? 'Enviado por ti' : x.group ? 'De ' + who : 'Recibido'), name, date));
}
function shareTag(s) {
  const who = s.me ? 'Tú' : s.sender;
  const b = el('button', 'src h' + hash(s.title), (s.group ? '👥 ' : '') + s.title);
  b.title = `Ver en el chat «${s.title}»\nEnviado por: ${who} · ${new Date(s.ts).toLocaleDateString('es')}\nArchivo: ${s.zip}`;
  b.onclick = () => goTo(s);
  return b;
}
function setSection(k) {
  sec = k;
  // Links have no size; files are never shared "more".
  const links = k === 'link';
  $('gmerge').hidden = links;
  for (const o of $('gsort').options) o.hidden = o.disabled = links ? ['big', 'small'].includes(o.value) : o.value === 'shared' && !$('ggroup').checked;
  if ($('gsort').selectedOptions[0].disabled) $('gsort').value = 'new';
  loadGallery(true);
}

/* ---------- links ---------- */
const previews = new Map(); // survives the repaints of the live refresh
function previewBox(p) {
  const img = p.image && el('img');
  if (img) { img.src = p.image; img.alt = ''; }
  const text = p.description && el('p', 'clamp', p.description);
  let more;
  if (p.description.length > 300 || p.description.split('\n').length > 5) {
    more = el('button', 'more', 'Ver más');
    more.onclick = () => { more.textContent = text.classList.toggle('clamp') ? 'Ver más' : 'Ver menos'; };
  }
  return el('div', 'pv', img, el('b', '', p.title), p.details.length && el('small', '', p.details.join(' · ')) || null, text, more);
}
function linkCard(x) {
  const a = el('a', 'url', x.url);
  a.href = x.url; a.target = '_blank'; a.rel = 'noopener noreferrer';
  let domain = x.url;
  try { domain = new URL(x.url).hostname.replace(/^www\./, ''); } catch { /* keep the text */ }
  const card = el('article', 'lcard', el('b', '', domain), a);
  if (previews.has(x.key)) card.append(previewBox(previews.get(x.key)));
  else {
    const b = el('button', 'more', 'Vista previa');
    b.title = 'Se conecta a la web del enlace';
    b.onclick = async () => {
      b.disabled = true; b.textContent = 'Cargando…';
      try {
        const r = await fetch('/api/preview', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key: x.key }) });
        if (!r.ok) throw new Error(r.status);
        previews.set(x.key, await r.json());
        b.replaceWith(previewBox(previews.get(x.key)));
      } catch {
        b.disabled = false; b.textContent = 'Sin vista previa · reintentar';
      }
    };
    card.append(b);
  }
  const share = s => {
    const who = s.me ? 'Tú' : s.sender;
    const tag = el('span', 'src h' + hash(s.title), (s.group ? '👥 ' : '') + s.title);
    const b = el('button', 'share', tag, el('span', '', `${who} · ${new Date(s.ts).toLocaleDateString('es')}`));
    b.title = 'Ver en el chat';
    b.onclick = () => goTo(s);
    return b;
  };
  const n = x.shares.length, list = el('div', 'shares', ...x.shares.slice(0, 3).map(share));
  if (n > 1) card.append(el('small', '', `Compartido ${n} veces`));
  card.append(list);
  if (n > 3) {
    const more = el('button', 'more', `Ver los ${n} envíos`);
    more.onclick = () => { list.append(...x.shares.slice(3).map(share)); more.remove(); };
    card.append(more);
  }
  return card;
}

function fillChats() {
  const now = $('gchat').value;
  const opt = (v, t) => { const o = el('option', '', t); o.value = v; return o; };
  $('gchat').replaceChildren(opt('', 'Todos los chats'),
    ...[...data.chats].sort((a, b) => a.title.localeCompare(b.title, 'es')).map(c => opt(c.id, c.title)));
  $('gchat').value = data.chats.some(c => c.id === now) ? now : '';
}
function openGallery() {
  stop();
  document.body.classList.add('gal'); $('gallery').hidden = false;
  fillChats();
  setSection(''); // always the files first: links only on request
}
async function closeGallery() {
  document.body.classList.remove('gal'); $('gallery').hidden = true;
  galSeq++; loading = false; items = [];
  $('gitems').replaceChildren();
  if (stale) { stale = false; await refresh(); }
}

/* ---------- info panel ---------- */
function renderInfo() {
  const ms = chat.messages, vis = ms.filter(isVisual).reverse();
  const docs = ms.filter(m => m.url && ['file', 'contact'].includes(m.kind)).reverse();
  const links = ms.flatMap(m => m.type === 'text' || m.type === 'media' ? [...m.text.matchAll(URL_RE)].map(x => [m, x[0]]) : []).reverse();
  const people = [...new Set(ms.filter(m => m.type !== 'system' && m.sender).map(m => m.sender))].sort();
  const sec = (t, ...k) => el('section', '', el('h3', '', t), ...k);
  const grid = el('div', 'grid', ...vis.slice(0, 60).map(m => {
    const still = m.kind === 'image' || /\.gif$/i.test(m.filename), n = el(still ? 'img' : 'video');
    n.src = still ? m.url + '?thumb=1' : m.url + '#t=0.1';
    if (still) { n.loading = 'lazy'; n.alt = ''; n.onerror = () => { n.onerror = null; n.src = m.url; }; } else { n.preload = 'metadata'; n.muted = true; }
    const b = el('button', '', n); b.setAttribute('aria-label', KIND[m.kind]); b.onclick = () => lightbox(m); return b;
  }));
  const jump = ([m, t]) => { const b = el('button', 'lk', t); b.title = 'Ver en el chat'; b.onclick = () => show(m.id); return b; };
  $('info').replaceChildren(...[
    el('div', 'bar', iconButton('close', 'Cerrar', () => { $('info').hidden = true; }), el('span', '', 'Info. del chat')),
    el('div', 'top', avatar(chat.title, chat.photo, chat.group), el('h2', '', chat.title), el('p', '', `${ms.filter(m => m.type !== 'system').length} mensajes`)),
    ...[['phones', 'Teléfono'], ['emails', 'Correo'], ['org', 'Empresa'], ['address', 'Dirección'], ['birthday', 'Cumpleaños']]
      .map(([k, t]) => chat.details[k]?.length && sec(t, ...chat.details[k].map(v => el('div', 'dt', v)))),
    vis.length && sec(`Fotos y vídeos (${vis.length})`, grid),
    docs.length && sec(`Documentos (${docs.length})`, ...docs.slice(0, 100).map(m => jump([m, m.filename]))),
    links.length && sec(`Enlaces (${links.length})`, ...links.slice(0, 100).map(jump)),
    chat.group && sec(`Participantes (${people.length})`, ...people.map(p => el('div', 'who2', avatar(p, chat.photos[p]), p === data.me ? `${p} (tú)` : p))),
    sec('Exportaciones fusionadas', el('ol', '', ...chat.sources.map(s => el('li', '', s)))),
  ].filter(Boolean));
}

/* ---------- find in chat ---------- */
function runFind() {
  const q = $('fq').value.trim().toLowerCase();
  hits = q ? chat.messages.filter(m => m.type !== 'system' && `${m.text}\n${m.filename || ''}`.toLowerCase().includes(q)).map(m => m.id) : [];
  hit = hits.length - 1;
  paint();
  if (hits.length) gotoHit(0); else $('fcount').textContent = q ? 'Sin resultados' : '';
}
function gotoHit(d) {
  if (!hits.length) return;
  hit = (hit + d + hits.length) % hits.length;
  $('fcount').textContent = `${hit + 1} de ${hits.length}`;
  show(hits[hit]);
}
function closeFind() {
  if ($('findbar').hidden) return;
  $('findbar').hidden = true; $('fq').value = ''; $('fcount').textContent = ''; hits = [];
  const b = $('msgs'), t = b.scrollTop;
  paint();
  b.scrollTop = t;
}

/* ---------- settings ---------- */
function settings() {
  const s = el('select');
  for (const p of data.people) { const o = el('option', '', p); o.value = p; o.selected = p === data.me; s.append(o); }
  const ok = el('button', 'ok', 'Guardar');
  ok.onclick = async () => {
    if (s.value && s.value !== data.me) {
      await fetch('/api/me', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ me: s.value }) });
      await refresh();
    }
    $('dlg').close();
  };
  s.setAttribute('aria-label', '¿Quién eres tú?');
  $('dlg').replaceChildren(el('b', '', '¿Quién eres tú?'), el('div', '', 'Tus mensajes salen a la derecha, en verde.'), s, ok);
  $('dlg').showModal();
}

/* ---------- live refresh ---------- */
async function refresh() {
  await loadChats();
  if (!$('gallery').hidden) {
    stale = true; // the hidden chat is repainted when coming back
    fillChats();
    return loadGallery(true, items.length);
  }
  if (!chat) return;
  if (!data.chats.some(c => c.id === chat.id)) {
    chat = null; stop(); closeBox();
    $('chat').hidden = true; $('info').hidden = true; $('empty').hidden = false;
    document.body.classList.remove('open');
    return;
  }
  const b = $('msgs'), bottom = b.scrollHeight - b.scrollTop - b.clientHeight < 80;
  const mid = [...b.querySelectorAll('[data-id]')].find(n => n.offsetTop + n.offsetHeight > b.scrollTop + b.clientHeight / 2);
  await openChat(chat.id, bottom ? null : mid?.dataset.id);
  if (!$('info').hidden) renderInfo();
}
async function poll() {
  try { if ((await api('/api/version')).version !== version) await refresh(); } catch { /* server stopped */ }
  setTimeout(poll, 4000);
}

/* ---------- events ---------- */
for (const b of document.querySelectorAll('[data-open]')) b.onclick = () => b.dataset.open === 'gallery' ? openGallery() : closeGallery();
for (const id of ['gsort', 'gchat', 'gfrom']) $(id).onchange = () => loadGallery(true);
$('ggroup').checked = store.get('group', false);
$('ggroup').onchange = () => { store.set('group', $('ggroup').checked); setSection(sec); };
let typing;
$('gq').oninput = () => { clearTimeout(typing); typing = setTimeout(() => loadGallery(true), 200); };
new IntersectionObserver(e => { if (e[0].isIntersecting && !$('gallery').hidden && items.length && items.length < total) loadGallery(false); },
  { root: $('gscroll'), rootMargin: '600px' }).observe($('gend'));
$('q').oninput = renderList;
$('msgs').onscroll = () => {
  if (!chat) return;
  const b = $('msgs');
  stick = b.scrollHeight - b.scrollTop - b.clientHeight < 60;
  scrolled();
};
$('down').onclick = tail;
$('back').onclick = () => document.body.classList.remove('open');
$('head').onclick = () => { $('info').hidden = !$('info').hidden; if (!$('info').hidden) renderInfo(); };
$('find').onclick = () => { if ($('findbar').hidden) { $('findbar').hidden = false; $('fq').focus(); } else closeFind(); };
$('fq').oninput = runFind;
$('fq').onkeydown = e => { if (e.key === 'Enter') gotoHit(e.shiftKey ? 1 : -1); };
$('fprev').onclick = () => gotoHit(-1);
$('fnext').onclick = () => gotoHit(1);
$('jump').onchange = e => { const m = chat.messages.find(x => x.type !== 'system' && dayKey(x.ts) >= e.target.value); if (e.target.value && m) show(m.id); };
$('settings').onclick = settings;
$('theme').onclick = () => { const t = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'; document.documentElement.dataset.theme = t; store.set('theme', t); };
document.documentElement.dataset.theme = store.get('theme', matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
document.addEventListener('keydown', e => {
  if (!$('box').hidden) {
    if (e.key === 'Escape') closeBox();
    if (e.key === 'ArrowLeft') $('box').move(-1);
    if (e.key === 'ArrowRight') $('box').move(1);
  } else if (e.key === 'Escape' && !$('dlg').open) { if (!$('findbar').hidden) closeFind(); else $('info').hidden = true; }
});
loadChats().catch(() => {}).then(poll);
