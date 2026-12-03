// openbox simulator page: talks to sim.py (/sim/*), draws the cabinet with three.js from hardware/cut/model-data.js
const $ = (s, el = document) => el.querySelector(s);
const el = (tag, attrs = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') e.className = v;
    else if (k === 'text') e.textContent = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined && v !== false) e.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids) if (c != null) e.append(c);
  return e;
};

async function post(url, body) {
  const r = await fetch(url, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body ?? {}) });
  let data = null;
  try { data = await r.json(); } catch { /* empty */ }
  if (!r.ok) throw new Error((data && (data.detail || data.message)) || `HTTP ${r.status}`);
  return data;
}

let S = { fw: null, db: {}, chats: {}, log: [], scanner: {}, autoplay: {} };
let chatVersion = -1;

// =============================================================== chats
const PHOTO_FIELDS = {
  student_id: { title: 'รูปบัตรนักเรียน', pass: 'อ่านบัตรออก', fields: [['name', 'ชื่อในบัตร', 'สมชาย ใจดี'], ['code', 'เลขประจำตัว', '64001']] },
  order: { title: 'รูปคำสั่งซื้อ', pass: 'อ่านคำสั่งซื้อออก', fields: [['platform', 'แอป', 'Shopee'], ['order_id', 'เลขคำสั่งซื้อ', 'SH24120001'],
    ['shop', 'ร้าน', 'ร้านทดสอบ'], ['recipient_name', 'ชื่อผู้รับ', 'สมชาย ใจดี'], ['tracking_no', 'เลขพัสดุ', 'TH0001']] },
  slip: { title: 'รูปสลิป', pass: 'SlipOK ผ่าน', fields: [['amount', 'ยอดเงิน (บาท)', '35'], ['ref', 'เลขอ้างอิงสลิป', '']] },
  rider_card: { title: 'รูปบัตรพนักงาน', pass: 'อ่านบัตรออก', fields: [['name', 'ชื่อในบัตร', 'ไรเดอร์ทดสอบ'],
    ['company', 'บริษัท', 'Kerry Express'], ['employee_id', 'รหัสพนักงาน', 'K1234']] },
  other: { title: 'รูปอื่น (ไม่ใช่สิ่งที่บอทขอ)', pass: null, fields: [] },
};

function photoDefaults(kind) {
  const d = Object.fromEntries(PHOTO_FIELDS[kind].fields.map(([k, , v]) => [k, v]));
  if (kind === 'slip') {
    d.ref = 'SIM' + Date.now().toString().slice(-8);
    const due = (S.db.reservations || []).find(r => r.status === 'AWAITING_PAYMENT');
    if (due) d.amount = String(due.amount_due_thb);
  }
  return d;
}

function setupChat(key) {
  const root = $(`#chat-${key}`);
  const form = $('.photo-form', root);
  const input = $('.composer input', root);
  let openKind = null;

  const send = async (text) => {
    try { await post(`/sim/chat/${key}/text`, { text }); } catch (e) { flashMsg(root, e.message); }
  };
  $('.composer', root).addEventListener('submit', e => {
    e.preventDefault();
    const t = input.value.trim();
    if (!t) return;
    input.value = '';
    send(t);
  });

  const closeForm = () => {
    form.hidden = true; form.replaceChildren(); openKind = null;
    root.querySelectorAll('.quick [data-photo]').forEach(b => b.setAttribute('aria-expanded', 'false'));
  };
  const openForm = (kind, btn) => {
    if (openKind === kind) return closeForm();
    closeForm();
    openKind = kind; btn.setAttribute('aria-expanded', 'true');
    const spec = PHOTO_FIELDS[kind], d = photoDefaults(kind);
    const grid = el('div', { class: 'fields' });
    for (const [k, label] of spec.fields) grid.append(el('label', {}, label, el('input', { name: k, value: d[k] })));
    if (spec.pass) {
      const fs = el('fieldset', { class: 'pf' }, el('legend', { text: 'ผลที่ระบบจะตอบ' }),
        el('label', {}, el('input', { type: 'radio', name: 'ok', value: '1', checked: true }), ' ' + spec.pass),
        el('label', {}, el('input', { type: 'radio', name: 'ok', value: '0' }), ' ไม่ผ่าน'));
      grid.append(fs);
    }
    grid.append(el('div', { class: 'formbtns' },
      el('button', { type: 'button', class: 'btn ghost small', text: 'ยกเลิก', onclick: closeForm }),
      el('button', { type: 'submit', class: 'btn small', text: 'ส่งรูป' })));
    form.replaceChildren(el('p', { class: 'hint', text: spec.title + ': ไม่มี AI หรือ SlipOK ถูกเรียก ข้อมูลนี้ฝังในรูปแทนสิ่งที่ AI จะอ่านได้' }), grid);
    form.hidden = false;
    const first = form.querySelector('input'); if (first) first.focus();
  };
  form.addEventListener('keydown', e => { if (e.key === 'Escape') { const k = openKind; closeForm(); root.querySelector(`[data-photo="${k}"]`)?.focus(); } });
  form.addEventListener('submit', async e => {
    e.preventDefault();
    const fd = new FormData(form), desc = { sim: openKind, ok: fd.get('ok') === '1' };
    for (const [k] of PHOTO_FIELDS[openKind].fields) desc[k] = (fd.get(k) || '').trim();
    if (desc.amount !== undefined) desc.amount = Number(desc.amount) || 0;
    try { await post(`/sim/chat/${key}/photo`, desc); closeForm(); } catch (err) { flashMsg(root, err.message); }
  });

  root.querySelectorAll('.quick button').forEach(b => {
    if (b.dataset.text) b.addEventListener('click', () => send(b.dataset.text));
    else { b.setAttribute('aria-expanded', 'false'); b.addEventListener('click', () => openForm(b.dataset.photo, b)); }
  });
}

function flashMsg(root, text) {
  const list = $('.msgs', root);
  list.append(el('li', { class: 'empty', text: 'ส่งไม่ได้: ' + text }));
  list.scrollTop = list.scrollHeight;
}

function fmtTime(t) { return new Date(t * 1000).toLocaleTimeString('th-TH', { hour12: false }); }

const lastCount = {};
function renderChat(key) {
  const root = $(`#chat-${key}`), list = $('.msgs', root), c = S.chats[key];
  if (!c) return;
  const grew = c.messages.length !== (lastCount[key] ?? -1);
  lastCount[key] = c.messages.length;
  const atBottom = grew || list.scrollHeight - list.scrollTop - list.clientHeight < 40;
  const toBottom = () => { list.scrollTop = list.scrollHeight; };
  list.replaceChildren();
  if (!c.messages.length) list.append(el('li', { class: 'empty', text: 'ยังไม่มีข้อความ เริ่มด้วย /start' }));
  for (const m of c.messages) {
    const li = el('li', { class: 'msg ' + (m.from === 'user' ? 'user' : 'bot') });
    if (m.file_id) {
      const fromBot = m.from === 'bot';
      li.append(el('img', { class: 'photo', src: `/sim/photo/${key}/${m.file_id}`, width: 150, height: fromBot ? 150 : 113,
        alt: fromBot ? 'QR รับของ' : PHOTO_FIELDS[m.photo?.sim]?.title || 'รูป', onload: () => { if (atBottom) toBottom(); } }));
      if (m.photo && m.photo.sim !== 'other') li.append(el('span', { class: 'tag' + (m.photo.ok ? '' : ' no'), text: m.photo.ok ? 'ตั้งให้ผ่าน' : 'ตั้งให้ไม่ผ่าน' }));
    }
    if (m.contact) li.append(document.createTextNode('แชร์เบอร์โทร ' + m.contact.phone_number));
    if (m.text) li.append(document.createTextNode(m.text));
    if (m.caption) li.append(document.createTextNode(m.caption));
    li.append(el('span', { class: 'meta', text: fmtTime(m.t) + (m.edited ? ' แก้ไขแล้ว' : '') }));
    if (m.inline && m.inline.length) {
      const kb = el('div', { class: 'inline' });
      for (const row of m.inline) {
        const r = el('div', { class: 'inline-row' });
        for (const b of row) r.append(el('button', { type: 'button', text: b.text, onclick: async () => {
          try { await post(`/sim/chat/${key}/press`, { message_id: m.id, data: b.callback_data }); } catch (e) { flashMsg(root, e.message); }
        } }));
        kb.append(r);
      }
      li.append(kb);
    }
    list.append(li);
  }
  if (atBottom) toBottom();
  const rk = $('.replykb', root);
  rk.replaceChildren();
  rk.hidden = !c.keyboard;
  for (const row of c.keyboard || []) for (const b of row) {
    rk.append(el('button', { type: 'button', text: b.text, onclick: async () => {
      try {
        if (b.request_contact) await post(`/sim/chat/${key}/contact`);
        else await post(`/sim/chat/${key}/text`, { text: b.text });
      } catch (e) { flashMsg(root, e.message); }
    } }));
  }
}

// =============================================================== doors
const DOORS = { S: { name: 'ประตูเล็ก', box: 'box-2' }, L: { name: 'ประตูใหญ่', box: 'box-1' } };
const PHASE = { LOCKED: 'ล็อกอยู่', UNLOCKING: 'servo ปลดล็อก', OPENING: 'กำลังเปิด', OPEN: 'เปิดอยู่', LATCHING: 'กำลังล็อก',
  RELEASED: 'ปลดล็อกค้างไว้' };
const doorEls = {};

function setupDoors() {
  const host = $('#doors');
  for (const [k, d] of Object.entries(DOORS)) {
    const grams = el('input', { type: 'number', min: '1', step: '50', value: k === 'S' ? '400' : '900', 'aria-label': `น้ำหนักพัสดุที่จะใส่${d.name} (กรัม)` });
    const msg = el('p', { class: 'door-msg', role: 'status' });
    const act = (action, body) => async () => {
      try { const r = await post(`/sim/cabinet/${k}/${action}`, body && body()); msg.textContent = r.ok ? '' : r.message; }
      catch (e) { msg.textContent = e.message; }
    };
    const phase = el('span', { class: 'phase' });
    const facts = el('dl', { class: 'facts' });
    const card = el('div', { class: 'door' },
      el('div', { class: 'door-head' }, el('b', { text: `${d.name} (${d.box})` }), phase),
      facts,
      el('div', { class: 'door-btns' },
        el('button', { type: 'button', class: 'btn small', text: 'ดันประตูปิด', onclick: act('shut') }),
        el('button', { type: 'button', class: 'btn ghost small', text: 'ลองดึงประตู', onclick: act('pull') }),
        grams, el('span', { class: 'hint', text: 'กรัม' }),
        el('button', { type: 'button', class: 'btn ghost small', text: 'ใส่พัสดุ', onclick: act('put', () => ({ grams: Number(grams.value) || 500 })) }),
        el('button', { type: 'button', class: 'btn ghost small', text: 'หยิบพัสดุออก', onclick: act('take') })),
      msg);
    host.append(card);
    doorEls[k] = { card, phase, facts, msg };
  }
}

function renderDoors() {
  const fw = S.fw; if (!fw) return;
  for (const [k, e] of Object.entries(doorEls)) {
    const d = fw.doors[k];
    e.phase.textContent = PHASE[d.phase] || d.phase;
    e.phase.className = 'phase' + (d.phase === 'LOCKED' ? ' locked' : d.phase === 'OPEN' || d.phase === 'RELEASED' ? ' open' : '');
    if (e.lastPhase !== d.phase) { if (e.lastPhase) e.msg.textContent = ''; e.lastPhase = d.phase; }
    e.card.classList.toggle('flash', d.pull_blocked);
    if (d.pull_blocked) e.msg.textContent = 'ดึงไม่ออก แขน servo ล็อกประตูไว้';
    const parcels = fw.parcels[k];
    const rows = [
      ['ประตู', `${d.angle.toFixed(0)}° ${d.angle < 0.5 ? '(ปิดสนิท)' : ''}`],
      ['แขน servo', d.servo < 1 ? 'ตั้งขึ้น (ล็อก)' : d.servo > 89 ? (d.released ? 'ลงค้างไว้ (ไม่ล็อก)' : 'ลง (ปลดล็อก)') : `${d.servo.toFixed(0)}°`],
      ['โซลินอยด์', d.solenoid ? 'ดัน' : 'พัก'],
      ['มอเตอร์', d.motor > 0 ? 'หมุนเปิด' : d.motor < 0 ? 'หมุนปิด (เปิดค้างนานเกิน)' : 'หยุด'],
      ['limit switch', d.switch ? 'ถูกกด (ประตูปิด)' : 'ปล่อย'],
      ['ของข้างใน', parcels.length ? parcels.map(g => g + ' ก.').join(', ') : 'ไม่มี'],
    ];
    e.facts.replaceChildren(...rows.flatMap(([a, b]) => [el('dt', { text: a }), el('dd', { text: b })]));
  }
}

// =============================================================== scan point, clock, admin
function setupPanels() {
  for (const b of document.querySelectorAll('[data-hours], [data-reset]')) {
    b.addEventListener('click', async () => {
      try { await post('/sim/clock', b.dataset.reset ? { reset: true } : { add_hours: Number(b.dataset.hours) }); }
      catch (e) { $('#clock-state').textContent = 'เลื่อนเวลาไม่ได้: ' + e.message; }
    });
  }
  for (const b of document.querySelectorAll('[data-force]')) {
    b.addEventListener('click', async () => {
      $('#force-msg').textContent = '';
      try { await post('/sim/force-open/' + b.dataset.force); $('#force-msg').textContent = `เปิด ${b.dataset.force} แล้ว`; }
      catch (e) { $('#force-msg').textContent = e.message; }
    });
  }
  const qr = which => async () => {
    $('#scan-msg').textContent = '';
    try { await post('/sim/scanner/qr', { which }); } catch (e) { $('#scan-msg').textContent = e.message; }
  };
  $('#qr-latest').addEventListener('click', qr('latest'));
  $('#qr-fake').addEventListener('click', qr('fake'));
  const form = $('#label-form');
  $('#label-fill').addEventListener('click', () => {
    const r = (S.db.reservations || []).find(x => x.status === 'WAITING_DROP') || (S.db.reservations || [])[0];
    $('#scan-msg').textContent = r ? '' : 'ยังไม่มีออเดอร์ในระบบ ให้ลูกค้าจองก่อน';
    if (!r) return;
    form.recipient_name.value = r.recipient_name || '';
    form.tracking_no.value = r.tracking_no || '';
    form.phone_last4.value = r.phone_last4 || '';
  });
  form.addEventListener('submit', async e => {
    e.preventDefault();
    const fd = new FormData(form), desc = { ok: fd.get('ok') === '1' };
    for (const k of ['recipient_name', 'phone_last4', 'tracking_no', 'carrier']) desc[k] = (fd.get(k) || '').trim();
    $('#scan-msg').textContent = '';
    try { await post('/sim/scanner/label', desc); } catch (err) { $('#scan-msg').textContent = err.message; }
  });
  $('#b-reset').addEventListener('click', async () => {
    const b = $('#b-reset'); b.disabled = true; setSys('กำลังเริ่มใหม่ทั้งระบบ...', '');
    try { await post('/sim/reset'); } catch (e) { setSys('เริ่มใหม่ไม่สำเร็จ: ' + e.message, 'bad'); }
    b.disabled = false; chatVersion = -1;
  });
  $('#b-auto').addEventListener('click', async () => {
    const running = S.autoplay?.running;
    try { await post(running ? '/sim/autoplay/stop' : '/sim/autoplay'); } catch (e) { setSys(e.message, 'bad'); }
  });
}

function renderPanels(full) {
  const sc = S.scanner || {};
  $('#scanner').classList.toggle('armed', !!sc.mode);
  $('#label-send').disabled = sc.mode !== 'drop';
  $('#qr-latest').disabled = $('#qr-fake').disabled = sc.mode !== 'pickup';
  const LAST = { refused: 'QR ล่าสุดใช้ไม่ได้ กล่องไม่เปิด', unread: 'อ่าน QR ล่าสุดไม่ออก', ok: 'QR ล่าสุดถูกต้อง เปิดกล่องแล้ว' };
  $('#scan-state').textContent = sc.mode === 'drop' ? `โหมดส่งของ: รอฉลากพัสดุ เหลือ ${sc.left} วินาที`
    : sc.mode === 'pickup' ? `โหมดรับของ: รอ QR เหลือ ${sc.left} วินาที` + (sc.last && sc.last !== 'ok' ? ` (${LAST[sc.last]})` : '')
    : 'ปิดอยู่ (ไรเดอร์ส่ง /drop หรือลูกค้ากดรับของ ถึงจะเปิด)' + (sc.last === 'ok' ? ` ${LAST.ok}` : '');
  const h = S.clock_hours || 0;
  $('#clock-state').textContent = h ? `เลื่อนไปแล้ว +${h.toFixed(0)} ชม. จากเวลาจริง` : 'เวลาจริง';
  if (S.door_max) $('#door-rule').textContent = `ประตูที่เปิดค้างเกิน ${S.door_max} วินาที มอเตอร์จะปิดและล็อกเอง (ตัวจำลองย่อเวลา ของจริง 10 นาที)`;
  $('.dot[data-k=customer]').classList.toggle('on', !!S.polling?.customer);
  $('.dot[data-k=rider]').classList.toggle('on', !!S.polling?.rider);
  if (!full) return;

  const ad = $('#admin'); ad.replaceChildren();
  const riders = S.db.riders || [];
  if (!riders.length) ad.append(el('li', { class: 'hint', text: 'ยังไม่มีไรเดอร์สมัคร' }));
  const RS = { PENDING_APPROVAL: 'รออนุมัติ', APPROVED: 'อนุมัติแล้ว', REJECTED: 'ไม่อนุมัติ' };
  for (const r of riders) {
    const li = el('li', {}, el('span', {}, `${r.name || '-'} `, el('span', { class: 'st', text: RS[r.status] || r.status || '' })));
    if (r.status === 'PENDING_APPROVAL') {
      const go = a => async () => { try { await post(`/sim/admin/${r.tg_user_id}/${a}`); } catch (e) { li.append(el('span', { class: 'st', text: e.message })); } };
      li.append(el('span', { class: 'door-btns' },
        el('button', { type: 'button', class: 'btn small', text: 'อนุมัติ', onclick: go('approve') }),
        el('button', { type: 'button', class: 'btn ghost small', text: 'ไม่อนุมัติ', onclick: go('reject') })));
    }
    ad.append(li);
  }

  const lg = $('#log'), atTop = lg.scrollTop < 20;
  lg.replaceChildren(...[...(S.log || [])].reverse().map(x => el('li', {}, el('small', { text: fmtTime(x.t) + ' ' }), el('b', { text: WHO[x.who] || x.who }), x.text)));
  if (atTop) lg.scrollTop = 0;

  const ap = S.autoplay || {};
  $('#b-auto').textContent = ap.running ? 'หยุดเทสต์อัตโนมัติ' : 'รันเทสต์อัตโนมัติ';
  if (ap.lines && ap.lines.length) {
    $('#auto-panel').hidden = false;
    const pre = $('#auto'), stick = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 30;
    pre.textContent = ap.lines.join('\n');
    if (stick) pre.scrollTop = pre.scrollHeight;
  }
  renderTables();
}
const WHO = { system: 'ระบบ', customer: 'ลูกค้า', rider: 'ไรเดอร์', cabinet: 'ตู้', scanner: 'จุดสแกน', admin: 'แอดมิน', ai: 'แทน AI',
  telegram: 'Telegram', clock: 'เวลา' };
const thTime = iso => iso ? new Date(iso).toLocaleString('th-TH', { timeZone: 'Asia/Bangkok', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '';

function table(caption, rows, cols) {
  const t = el('table', {}, el('caption', { text: caption }));
  t.append(el('tr', {}, ...cols.map(([, h]) => el('th', { text: h }))));
  if (!rows || !rows.length) t.append(el('tr', {}, el('td', { colspan: cols.length, class: 'hint', text: 'ว่าง' })));
  for (const r of rows || []) t.append(el('tr', {}, ...cols.map(([k, , f]) => el('td', { text: f ? f(r[k], r) : r[k] ?? '' }))));
  return t;
}
function renderTables() {
  const db = S.db || {};
  $('#tables').replaceChildren(
    table('กล่อง', db.boxes, [['label', 'กล่อง'], ['size', 'ขนาด'], ['status', 'สถานะ']]),
    table('การจอง', db.reservations, [['id', 'id'], ['customer', 'ลูกค้า'], ['box_size', 'ขนาด'], ['status', 'สถานะ'],
      ['recipient_name', 'ผู้รับ'], ['tracking_no', 'เลขพัสดุ'], ['amount_due_thb', 'ค่าเช่า'],
      ['paid_until', 'ฝากได้ถึง', v => thTime(v)],
      ['has_qr', 'QR รับของ', (v, r) => !v ? '' : r.pickup_code_used_at ? 'ใช้แล้ว' : 'ใช้ได้']]),
    table('รอบฝากของของไรเดอร์', db.drops, [['id', 'id'], ['status', 'สถานะ'], ['reservation_id', 'การจอง'], ['note', 'หมายเหตุ']]),
    table('เหตุการณ์ล่าสุด', (db.events || []).slice(0, 10), [['ts', 'เวลา'], ['kind', 'เหตุการณ์'], ['detail_json', 'รายละเอียด']]),
  );
}

// =============================================================== serial + iPad + top line
function renderSerial() {
  const ol = $('#serial'), lines = S.fw?.serial || [];
  const key = lines.length ? lines[lines.length - 1].t + lines[lines.length - 1].line + lines.length : '';
  if (ol.dataset.key === key) return;
  ol.dataset.key = key;
  const stick = ol.scrollHeight - ol.scrollTop - ol.clientHeight < 30;
  ol.replaceChildren(...lines.map(x => el('li', {}, el('small', { text: fmtTime(x.t) }),
    el('span', { class: x.dir, text: (x.dir === 'rx' ? 'RPi > ' : 'STM32 > ') + x.line }))));
  if (!lines.length) ol.append(el('li', { class: 'hint', text: 'ยังไม่มีอะไรวิ่งบนสาย' }));
  if (stick) ol.scrollTop = ol.scrollHeight;
}

const BOX_TEXT = {
  FREE: ['ว่าง', ''], OPEN_FOR_DROP: ['ไรเดอร์ใส่ของได้', 'ใส่พัสดุแล้วดันประตูปิด'],
  STORED: ['มีของรอรับ', 'กด /pickup ในบอทลูกค้า'], OPEN_FOR_PICKUP: ['หยิบของได้', 'หยิบของแล้วดันประตูปิด'],
  ABANDONED: ['ปลดล็อกแล้ว', 'ไม่ได้จ่ายค่าฝาก ตู้ไม่รับประกันของ'], FAULT: ['ประตูมีปัญหา', 'แจ้งแอดมินแล้ว'],
};
function renderIpad() {
  const boxes = S.db.boxes || [], fw = S.fw;
  const scr = $('#ipad');
  const now = new Date().toLocaleTimeString('th-TH', { hour: '2-digit', minute: '2-digit' });
  const head = el('div', { class: 'ip-title' }, 'openbox', el('span', { text: now }));
  const grid = el('div', { class: 'ip-boxes' });
  for (const b of boxes) {
    const k = b.size === 'large' ? 'L' : 'S';
    const [t, sub] = BOX_TEXT[b.status] || [b.status, ''];
    const open = fw && fw.doors[k].angle > 0.5;
    grid.append(el('div', { class: 'ip-box' + (b.status.startsWith('OPEN') || b.status === 'ABANDONED' || b.status === 'FAULT' ? ' busy' : b.status === 'STORED' ? ' stored' : '') },
      el('b', { text: `${b.label} ${b.size === 'large' ? 'ใหญ่' : 'เล็ก'}` }),
      el('p', { class: 'big', text: t }), el('p', { class: 'hint', text: open ? 'ประตูเปิดอยู่' : sub })));
  }
  const kids = [head, grid];
  const mode = S.scanner?.mode;
  if (mode === 'drop') kids.push(el('div', { class: 'ip-scan', text: `วางฉลากพัสดุใต้กล้องที่จุดสแกน (เหลือ ${S.scanner.left} วินาที)` }));
  else if (mode === 'pickup') kids.push(el('div', { class: 'ip-scan', text: `ส่อง QR รับของที่จุดสแกน (เหลือ ${Math.ceil(S.scanner.left / 60)} นาที)` }));
  scr.replaceChildren(...kids);
}

function setSys(text, cls) { const s = $('#sysline'); s.textContent = text; s.className = 'sysline ' + (cls || ''); }
function renderSys() {
  const p = S.procs || {}, names = { api: 'api', 'customer-bot': 'บอทลูกค้า', 'courier-bot': 'บอทไรเดอร์' };
  const down = Object.entries(p).filter(([, v]) => !v).map(([k]) => names[k] || k);
  if (!Object.keys(p).length) setSys('กำลังเริ่มระบบ...', '');
  else if (down.length) setSys('หยุดทำงาน: ' + down.join(', ') + ' (ดู log ใน sim/run/)', 'bad');
  else if (S.polling?.customer && S.polling?.rider) setSys(`พร้อม: openbox-api จริง + บอทจริง 2 ตัว, STM32 จำลองที่ ${S.fw?.port || ''}, น้ำหนักบนถาด ${S.fw?.weight ?? 0} ก.`, 'ok');
  else setSys('รอบอทเชื่อมต่อ...', '');
}

// =============================================================== stream
function connect() {
  const es = new EventSource('/sim/stream');
  es.onmessage = ev => {
    const s = JSON.parse(ev.data);
    const full = 'db' in s;
    Object.assign(S, s);
    renderDoors(); renderSerial(); renderPanels(full); renderSys();
    if (full) {
      renderIpad();
      if (s.chat_version !== chatVersion) { chatVersion = s.chat_version; renderChat('customer'); renderChat('rider'); }
    }
    if (window.__cab) window.__cab.update(S.fw);
  };
  es.onerror = () => setSys('ต่อ sim.py ไม่ได้ (ปิดไปแล้ว?) กำลังลองใหม่...', 'bad');
}

setupChat('customer'); setupChat('rider'); setupDoors(); setupPanels(); connect();

// =============================================================== 3D cabinet
(async () => {
  const msg = $('#view-msg');
  let THREE, OrbitControls;
  try {
    THREE = await import('three');
    ({ OrbitControls } = await import('three/addons/controls/OrbitControls.js'));
  } catch { msg.textContent = 'โหลด three.js ไม่ได้ (ต้องต่อเน็ต) ส่วนอื่นของหน้ายังใช้ได้'; return; }
  try { window.__cab = buildCabinet(THREE, OrbitControls); msg.hidden = true; }
  catch (e) { console.error(e); msg.textContent = 'เปิดโมเดลไม่ได้ (เบราว์เซอร์นี้อาจปิด WebGL อยู่)'; }
})();

function buildCabinet(THREE, OrbitControls) {
  const M = window.MODEL;
  const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const host = $('#view');
  const V = (x, y, z) => new THREE.Vector3(x, y, -z);   // model z points to the back, three.js z to the viewer
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  host.appendChild(renderer.domElement);
  const scene = new THREE.Scene();
  scene.background = new THREE.Color('#F8F9FF');
  const camera = new THREE.PerspectiveCamera(32, 1, 5, 9000);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = !reduced;
  scene.add(new THREE.HemisphereLight(0xffffff, 0x8f97bd, 1.5));
  const key = new THREE.DirectionalLight(0xffffff, 1.7); key.position.set(-400, 900, 800); scene.add(key);
  const fill = new THREE.DirectionalLight(0xffffff, 0.7); fill.position.set(900, -500, -700); scene.add(fill);

  const WOOD = { cab: '#D7B78A', door: '#E7D1AC', tray: '#C7A06A', tower: '#DCBD92', mech: '#CDAA7B' };
  const woodMats = [], edgeMat = new THREE.LineBasicMaterial({ color: '#5B4630', transparent: true, opacity: 0.55 });
  const woodMat = {};
  for (const [g, c] of Object.entries(WOOD)) {
    woodMat[g] = new THREE.MeshStandardMaterial({ color: c, roughness: 0.9, transparent: true });
    woodMats.push(woodMat[g]);
  }
  const axis = k => k === 0 ? [1, 0, 0] : k === 1 ? [0, 1, 0] : [0, 0, -1];
  function flipWinding(g) {
    for (const name of ['position', 'normal', 'uv']) {
      const at = g.getAttribute(name); if (!at) continue;
      const s = at.itemSize, a = at.array;
      for (let i = 0; i < at.count; i += 3) for (let k = 0; k < s; k++) {
        const i1 = (i + 1) * s + k, i2 = (i + 2) * s + k, t = a[i1]; a[i1] = a[i2]; a[i2] = t;
      }
      at.needsUpdate = true;
    }
  }
  function plateGeom(p) {
    const shape = new THREE.Shape(p.outer.map(([a, b]) => new THREE.Vector2(a, b)));
    for (const h of p.holes) shape.holes.push(new THREE.Path(h.map(([a, b]) => new THREE.Vector2(a, b))));
    const g = new THREE.ExtrudeGeometry(shape, { depth: p.t, bevelEnabled: false, curveSegments: 6 });
    const c = axis(p.pq[0]), d = axis(p.pq[1]), n = axis(p.n);
    const m = new THREE.Matrix4().set(c[0], d[0], n[0], n[0] * p.lo, c[1], d[1], n[1], n[1] * p.lo,
                                      c[2], d[2], n[2], n[2] * p.lo, 0, 0, 0, 1);
    if (p.mat) m.set(...p.mat.slice(0, 8), ...p.mat.slice(8).map(v => -v), 0, 0, 0, 1);   // slanted piece (scan hood): its own axes, z flipped like axis()
    g.applyMatrix4(m);
    if (m.determinant() < 0) flipWinding(g);
    return g;
  }
  const pivots = {};
  for (const [code, d] of Object.entries(M.doors)) {
    const g = new THREE.Group(); g.position.copy(V(d.xa, 0, M.zd)); scene.add(g);
    pivots[code] = g; pivots[d.rib] = g;
  }
  const doorPivot = { S: pivots.D1, L: pivots.D2 };
  const addTo = (obj, door) => {
    if (door && pivots[door]) { const p = pivots[door]; obj.position.sub(p.position); p.add(obj); } else scene.add(obj);
  };
  const woodMeshes = {};
  for (const p of M.plates) {
    const g = plateGeom(p);
    const mesh = new THREE.Mesh(g, woodMat[p.group]);
    (woodMeshes[p.group] ||= []).push(mesh);
    mesh.add(new THREE.LineSegments(new THREE.EdgesGeometry(g, 25), edgeMat));
    addTo(mesh, pivots[p.code] ? p.code : null);
  }

  const KIND = { tt: '#F2C230', servo: '#2F5FD0', sol: '#9AA3AE', metal: '#A7ADB6', switch: '#2A2D3A', printed: '#B9C3E8',
                 board: '#2E7D4F', bluepill: '#1F4FA8', rpi: '#2E7D4F', cell: '#C9CED4', dark: '#2A2D3A', jack: '#3A3E4E',
                 ipad: '#1D2030', cam: '#2A2D3A', led: '#FFF1A6' };
  const mat = kind => {
    const metal = kind === 'metal' || kind === 'cell';
    const m = new THREE.MeshStandardMaterial({ color: KIND[kind] || '#888', roughness: metal ? 0.45 : 0.7, metalness: metal ? 0.35 : 0 });
    if (kind === 'led') { m.emissive = new THREE.Color('#FFE27A'); m.emissiveIntensity = 0.2; }
    return m;
  };
  const parts = {};
  for (const pt of M.parts) {
    const group = new THREE.Group(), meshes = [];
    for (const pr of pt.prims) {
      let geo, pos;
      if (pr.b) {
        const [x0, y0, z0, x1, y1, z1] = pr.b;
        geo = new THREE.BoxGeometry(x1 - x0, y1 - y0, z1 - z0); pos = V((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2);
      } else {
        const [x, z, r, y0, y1] = pr.cy;
        geo = new THREE.CylinderGeometry(r, r, y1 - y0, 20); pos = V(x, (y0 + y1) / 2, z);
      }
      const m = new THREE.Mesh(geo, mat(pr.k || pt.kind));
      m.position.copy(pos); group.add(m); meshes.push(m);
    }
    addTo(group, pt.door);
    parts[pt.id] = { meshes, group };
  }
  const WIRE = { bundle: '#7A4CC2', cell: '#2A9D5C', uart: '#2547F5', usb: '#4A4F63', p12: '#D62828', p5: '#E07B00', pdc: '#1E2233' };
  for (const w of M.wires) {
    const path = new THREE.CurvePath();
    for (let i = 0; i + 1 < w.pts.length; i++) path.add(new THREE.LineCurve3(V(...w.pts[i]), V(...w.pts[i + 1])));
    scene.add(new THREE.Mesh(new THREE.TubeGeometry(path, Math.max(8, w.pts.length * 10), w.r, 8, false),
      new THREE.MeshStandardMaterial({ color: WIRE[w.kind], roughness: 0.6 })));
  }

  // moving bits: servo arm (prims 3,4 of sv*), solenoid rod + finger (prims 1,3,4 of so*), switch lever (prim 2 of ls*)
  const ARM_X = { S: M.doors.D1.lock, L: M.doors.D2.lock };
  const arms = {}, sols = {}, levers = {}, ledMat = parts.led.meshes[0].material;
  for (const k of ['S', 'L']) {
    const arm = new THREE.Group(); arm.position.copy(V(ARM_X[k], 22.9, 0)); scene.add(arm);
    for (const i of [3, 4]) { const m = parts['sv' + k].meshes[i]; m.position.sub(arm.position); arm.add(m); }
    arms[k] = arm;
    sols[k] = [1, 3, 4].map(i => { const m = parts['so' + k].meshes[i]; return { m, z: m.position.z }; });
    const lv = parts['ls' + k].meshes[2]; levers[k] = { m: lv, y: lv.position.y };
  }

  // parcels on the tray (top of tray at y = 68), small box x 6..206, large x 212..452
  const boxMid = d => (d.xa - 10 + d.x1) / 2;
  const PARCEL = { S: { x: boxMid(M.doors.D1), w: 120, h: 70, d: 150 }, L: { x: boxMid(M.doors.D2), w: 170, h: 90, d: 190 } };
  const parcelMat = new THREE.MeshStandardMaterial({ color: '#E9B25A', roughness: 0.85 });
  const tapeMat = new THREE.MeshStandardMaterial({ color: '#C98F3A', roughness: 0.8 });
  const parcelGroups = { S: new THREE.Group(), L: new THREE.Group() };
  Object.values(parcelGroups).forEach(g => scene.add(g));
  const parcelCount = { S: -1, L: -1 };
  function syncParcels(k, list) {
    if (parcelCount[k] === list.length) return;
    parcelCount[k] = list.length;
    const g = parcelGroups[k]; g.clear();
    const P = PARCEL[k];
    list.forEach((_, i) => {
      const h = Math.min(P.h, (M.clear - 12) / Math.max(1, list.length));
      const box = new THREE.Mesh(new THREE.BoxGeometry(P.w - i * 8, h - 2, P.d - i * 10), parcelMat);
      box.position.copy(V(P.x, M.floor + h * i + h / 2, M.size[2] / 2));
      const tape = new THREE.Mesh(new THREE.BoxGeometry(14, h - 1.6, P.d - i * 10 + 0.4), tapeMat);
      tape.position.copy(box.position);
      g.add(box, tape);
    });
  }

  // wood opacity
  const op = $('#opacity');
  // opacity 0 or an unticked group hides that wood completely, outlines too
  const woodBoxes = [...document.querySelectorAll('#wood-groups input')];
  const applyOpacity = () => {
    const v = op.value / 100;
    for (const m of woodMats) { m.opacity = v; m.depthWrite = v > 0.95; m.needsUpdate = true; }
    edgeMat.opacity = 0.15 + 0.45 * v;
    for (const b of woodBoxes) for (const m of woodMeshes[b.value] || []) m.visible = v > 0 && b.checked;
  };
  op.addEventListener('input', applyOpacity);
  for (const b of woodBoxes) b.addEventListener('change', applyOpacity);
  applyOpacity();

  const VIEWS = {
    front: { pos: [M.size[0] / 2, 300, 1150], at: [M.size[0] / 2, 230, -M.size[2] / 2] },
    over: { pos: [M.size[0] + 260, 680, 820], at: [M.size[0] / 2 - 40, 180, -M.size[2] / 2] },
    mech: { pos: [M.doors.D2.lock + 120, 150, 300], at: [M.doors.D2.lock - 40, 25, 0] },
  };
  const setView = name => {
    const v = VIEWS[name];
    const at = new THREE.Vector3(...v.at), dir = new THREE.Vector3(...v.pos).sub(at);
    dir.multiplyScalar(Math.max(1, 1.25 / camera.aspect));   // narrow screens: step back so the whole cabinet fits
    camera.position.copy(at).add(dir); controls.target.copy(at); controls.update();
    document.querySelectorAll('.seg button').forEach(b => b.classList.toggle('on', b.dataset.view === name));
  };
  document.querySelectorAll('.seg button').forEach(b => b.addEventListener('click', () => setView(b.dataset.view)));

  const resize = () => {
    const w = host.clientWidth, h = host.clientHeight; if (!w || !h) return;
    renderer.setSize(w, h, false);
    renderer.domElement.style.width = w + 'px'; renderer.domElement.style.height = h + 'px';
    camera.aspect = w / h; camera.updateProjectionMatrix();
  };
  new ResizeObserver(resize).observe(host); resize();
  setView('front');

  let target = null;
  const cur = { S: { angle: 0, servo: 0, sol: 0 }, L: { angle: 0, servo: 0, sol: 0 } };
  const loop = () => {
    if (target) {
      for (const k of ['S', 'L']) {
        const d = target.doors[k], c = cur[k], a = reduced ? 1 : 0.35;
        c.angle += (d.angle - c.angle) * a; c.servo += (d.servo - c.servo) * a; c.sol += ((d.solenoid ? 1 : 0) - c.sol) * a;
        doorPivot[k].rotation.y = -c.angle * Math.PI / 180;
        arms[k].rotation.z = c.servo * Math.PI / 180;
        for (const s of sols[k]) s.m.position.z = s.z + 10 * c.sol;
        levers[k].m.position.y = levers[k].y + (d.switch ? 0 : 2.5);
        syncParcels(k, target.parcels[k]);
      }
      ledMat.emissiveIntensity = S.scanner?.mode ? 1.4 : 0.2;
    }
    controls.update();
    renderer.render(scene, camera);
    requestAnimationFrame(loop);
  };
  loop();
  return { update(fw) { target = fw; } };
}
