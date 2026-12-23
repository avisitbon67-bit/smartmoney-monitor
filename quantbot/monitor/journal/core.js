// מנוע היומן: חישובים, ייבוא וקריאת שורה. בלי DOM, כדי שיהיה אפשר לבדוק ולהעביר לאפליקציה.
const Core = (() => {
  const pad = n => String(n).padStart(2, '0');
  const dstr = d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const now = () => { const d = new Date(); return `${dstr(d)}T${pad(d.getHours())}:${pad(d.getMinutes())}`; };
  const toDate = s => { const m = /^(\d+)-(\d+)-(\d+)(?:T(\d+):(\d+))?/.exec(s || ''); return m ? new Date(+m[1], m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0)) : null; };
  const addDays = (s, n) => { const d = toDate(s); d.setDate(d.getDate() + n); return dstr(d); };
  const weekOf = s => { const d = toDate(s); d.setDate(d.getDate() - d.getDay()); return dstr(d); };
  const sum = a => a.reduce((x, y) => x + y, 0);
  const mean = a => a.length ? sum(a) / a.length : 0;
  const sd = a => { if (a.length < 2) return 0; const m = mean(a); return Math.sqrt(sum(a.map(x => (x - m) ** 2)) / (a.length - 1)); };
  const rng = seed => () => { seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
  const hash = s => { let h = 5381, g = 52711; for (const c of s) { h = h * 33 ^ c.charCodeAt(0); g = g * 31 ^ c.charCodeAt(0); } return (h >>> 0).toString(36) + (g >>> 0).toString(36); };

  // עסקה גולמית -> עסקה עם חישובים. exits: [{p,q,t}], side: 1 לונג, -1 שורט
  function calc(t, setups = []) {
    const ex = (t.exits || []).filter(e => e.p > 0 && e.q > 0), mult = t.mult || 1;
    const out = sum(ex.map(e => e.q)), closed = t.k !== 'miss' && t.qty > 0 && out >= t.qty - 1e-9;
    const gross = sum(ex.map(e => (e.p - t.entry) * e.q * t.side * mult)), pnl = gross - (t.fees || 0);
    const risk = t.stop > 0 && (t.entry - t.stop) * t.side > 0 ? (t.entry - t.stop) * t.side * t.qty * mult : null;
    const last = ex.reduce((a, e) => e.t && e.t > a ? e.t : a, '') || t.in;
    const avgExit = out ? sum(ex.map(e => e.p * e.q)) / out : null;
    const s = setups.find(x => x.id === t.setup), unchecked = s && t.checks ? s.rules.filter((_, i) => t.checks[i] === false) : [];
    const mfe = t.best > 0 ? (t.best - t.entry) * t.side : null;
    return { ...t, mult, ex, out, left: Math.max(0, t.qty - out), closed, pnl, risk, avgExit, last, day: (last || '').slice(0, 10),
      R: closed && risk ? pnl / risk : null,
      planR: risk && t.target > 0 ? (t.target - t.entry) * t.side / ((t.entry - t.stop) * t.side) : null,
      capture: mfe > 0 && avgExit ? (avgExit - t.entry) * t.side / mfe : null,
      mins: closed && t.in && last ? (toDate(last) - toDate(t.in)) / 6e4 : null,
      clean: !(t.tags || []).length && !unchecked.length, unchecked };
  }

  function stats(ts, start = 0) {
    const c = ts.filter(t => t.closed).sort((a, b) => a.last < b.last ? -1 : a.last > b.last ? 1 : 0);
    const w = c.filter(t => t.pnl > 0), l = c.filter(t => t.pnl < 0), rs = c.filter(t => t.R != null).map(t => t.R);
    let eq = 0, peak = 0, dd = 0, ddp = 0, ce = 0, run = 0, worst = 0;
    const curve = c.map(t => {
      eq += t.pnl; if (t.clean) ce += t.pnl; peak = Math.max(peak, eq); dd = Math.max(dd, peak - eq);
      if (start + peak > 0) ddp = Math.max(ddp, (peak - eq) / (start + peak));
      run = t.pnl < 0 ? run + 1 : 0; worst = Math.max(worst, run); return { t: t.last, eq, clean: ce, id: t.id };
    });
    const gw = sum(w.map(t => t.pnl)), gl = -sum(l.map(t => t.pnl)), n = c.length;
    return { n, w: w.length, l: l.length, net: eq, cleanNet: ce, wr: n ? w.length / n : 0, wrCI: wilson(w.length, n), pf: gl ? gw / gl : gw ? Infinity : 0,
      avgW: mean(w.map(t => t.pnl)), avgL: gl / (l.length || 1), exp: n ? eq / n : 0, rs, avgR: mean(rs), dd, ddp, worst, curve,
      disc: n ? c.filter(t => t.clean).length / n : 0, cleanN: c.filter(t => t.clean).length, list: c, fees: sum(c.map(t => t.fees || 0)) };
  }
  function wilson(k, n) { if (!n) return [0, 1]; const z = 1.96, p = k / n, d = 1 + z * z / n, m = (p + z * z / 2 / n) / d, h = z * Math.sqrt(p * (1 - p) / n + z * z / 4 / n / n) / d; return [Math.max(0, m - h), Math.min(1, m + h)]; }

  // האם יש יתרון אמיתי או שזה עדיין רעש? רווח סמך 95% לממוצע R
  function edge(rs) {
    const n = rs.length, m = mean(rs), s = sd(rs), h = n > 1 ? 1.96 * s / Math.sqrt(n) : Infinity;
    const need = m && s ? Math.ceil((1.96 * s / m) ** 2) : null;
    return { n, m, lo: m - h, hi: m + h, need, v: n < 20 ? 'few' : m - h > 0 ? 'yes' : m + h < 0 ? 'no' : 'unsure' };
  }

  const DOW = ['ראשון', 'שני', 'שלישי', 'רביעי', 'חמישי', 'שישי', 'שבת'];
  // ערך אחיד לעסקה: R אם יש סטופ ברוב העסקאות, אחרת יחס להפסד הממוצע
  function valuer(c) { const r = c.filter(t => t.R != null); if (r.length >= c.length * .7) return t => t.R; const l = c.filter(t => t.pnl < 0), u = mean(l.map(t => -t.pnl)) || 1; return t => t.pnl / u; }
  function afterLosses(c) { // כמה הפסדים כבר היו באותו יום לפני הכניסה
    const m = {}; for (const t of c) m[t.id] = c.filter(o => o !== t && o.last.slice(0, 10) === (t.in || '').slice(0, 10) && o.last <= t.in && o.pnl < 0).length; return m;
  }
  function groups(c, name) {
    const al = afterLosses(c), f = {
      setup: t => t.setup ? [t.setup] : [], tag: t => t.tags || [], emo: t => t.emo ? [t.emo] : [], sym: t => [t.sym], side: t => [t.side > 0 ? 'לונג' : 'שורט'],
      dow: t => t.in ? ['יום ' + DOW[toDate(t.in).getDay()]] : [], hour: t => /T(?!00:00)/.test(t.in) ? [t.in.slice(11, 13) + ':00–' + pad((+t.in.slice(11, 13) + 1) % 24) + ':00'] : [],
      after: t => [al[t.id] >= 2 ? 'אחרי 2 הפסדים ומעלה באותו יום' : al[t.id] === 1 ? 'אחרי הפסד אחד באותו יום' : 'לפני שהיה הפסד ביום'],
      hold: t => t.mins == null ? [] : [t.mins < 15 ? 'פחות מ-15 דקות' : t.mins < 60 ? '15–60 דקות' : t.mins < 390 ? 'שעה עד סוף היום' : 'יותר מיום מסחר']
    }[name], g = {}, val = valuer(c);
    for (const t of c) for (const k of f(t)) (g[k] = g[k] || []).push(t);
    return Object.entries(g).map(([k, a]) => {
      const v = a.map(val).filter(x => x != null), set = new Set(a), o = c.filter(t => !set.has(t)).map(val).filter(x => x != null);
      const se = Math.sqrt(sd(v) ** 2 / (v.length || 1) + sd(o) ** 2 / (o.length || 1)), tt = v.length > 1 && o.length > 1 && se ? (mean(v) - mean(o)) / se : 0;
      return { dim: name, k, n: a.length, pnl: sum(a.map(t => t.pnl)), wr: a.filter(t => t.pnl > 0).length / a.length, v: mean(v), o: mean(o), tt,
        // בודקים עשרות חתכים, ולכן הרף גבוה מהרגיל
        conf: v.length >= 30 && Math.abs(tt) >= 3 ? 3 : v.length >= 12 && Math.abs(tt) >= 2 ? 2 : 1 };
    }).sort((a, b) => b.pnl - a.pnl);
  }
  function insights(c) {
    const all = ['setup', 'tag', 'emo', 'dow', 'hour', 'after', 'side', 'sym'].flatMap(d => groups(c, d)).filter(g => g.n >= 5 && g.n <= c.length * .9);
    const sc = g => Math.abs(g.v - g.o) * Math.sqrt(g.n) * (g.conf + 1);
    return { leaks: all.filter(g => g.pnl < 0 && g.v < g.o).sort((a, b) => sc(b) - sc(a)), strong: all.filter(g => g.pnl > 0 && g.v > g.o && g.dim !== 'tag').sort((a, b) => sc(b) - sc(a)) };
  }
  const mistakes = c => groups(c, 'tag').sort((a, b) => a.pnl - b.pnl);

  // מה היה קורה אילו. הכללים מופעלים לפי סדר הכניסה, רק עם מידע שהיה ידוע באותו רגע
  function whatif(c, r) {
    const al = afterLosses(c), per = {}, out = [];
    for (const t of [...c].sort((a, b) => a.in < b.in ? -1 : 1)) {
      const d = (t.in || '').slice(0, 10);
      if (r.clean && !t.clean) continue;
      if (r.maxLoss && al[t.id] >= r.maxLoss) continue;
      if (r.maxDay && (per[d] || 0) >= r.maxDay) continue;
      if (r.setup && t.setup !== r.setup) continue;
      if (r.noTag && (t.tags || []).includes(r.noTag)) continue;
      if (r.noDow !== '' && r.noDow != null && toDate(t.in).getDay() === +r.noDow) continue;
      per[d] = (per[d] || 0) + 1;
      out.push(r.cap && t.R != null && t.R < -1 ? { ...t, pnl: -t.risk, R: -1 } : t);
    }
    return out;
  }
  function monte(rs, riskPct, n = 100, paths = 1000, seed = 7) {
    const rnd = rng(seed), step = Array.from({ length: n + 1 }, () => []), dds = [];
    for (let p = 0; p < paths; p++) { let b = 1, pk = 1, dd = 0; step[0].push(1);
      const pool = rs.map(() => rs[Math.floor(rnd() * rs.length)]); // מדגם חדש לכל מסלול: גם היתרון עצמו לא ידוע בוודאות
      for (let i = 1; i <= n; i++) { b = Math.max(0, b * (1 + pool[Math.floor(rnd() * pool.length)] * riskPct / 100)); pk = Math.max(pk, b); dd = Math.max(dd, 1 - b / pk); step[i].push(b); } dds.push(dd); }
    const q = (a, x) => a[Math.min(a.length - 1, Math.floor(x * a.length))], band = step.map(a => { a.sort((x, y) => x - y); return [q(a, .05), q(a, .5), q(a, .95)]; });
    dds.sort((x, y) => x - y);
    return { band, lossP: step[n].filter(x => x < 1).length / paths, dd50: q(dds, .5), dd95: q(dds, .95), dd20: dds.filter(x => x >= .2).length / paths };
  }

  // גודל פוזיציה לפי סיכון
  function size({ bal, pct, entry, stop, mult = 1, frac }) {
    const per = Math.abs(entry - stop) * mult; if (!(per > 0) || !(bal > 0)) return null;
    const raw = bal * pct / 100 / per, qty = frac ? Math.floor(raw * 1e4) / 1e4 : Math.floor(raw);
    return { qty, risk: qty * per, cost: qty * entry * mult, share: qty * entry * mult / bal };
  }
  // רמזור לפני עסקה: רק לפי הכללים שהסוחר קבע לעצמו
  function gate(ts, set, bal, at = now()) {
    const day = at.slice(0, 10), td = ts.filter(t => t.closed && t.day === day).sort((a, b) => a.last < b.last ? -1 : 1), pnl = sum(td.map(t => t.pnl));
    const opened = ts.filter(t => t.k !== 'miss' && (t.in || '').slice(0, 10) === day).length, lim = bal * set.dayLoss / 100;
    let run = 0; for (let i = td.length - 1; i >= 0 && td[i].pnl < 0; i--) run++;
    const lastL = run ? td[td.length - 1].last : null, mins = lastL ? (toDate(at) - toDate(lastL)) / 6e4 : null, it = [];
    if (set.dayLoss) it.push({ k: 'loss', lv: pnl <= -lim ? 2 : pnl <= -lim * .7 ? 1 : 0, used: Math.max(0, -pnl), lim, pnl });
    if (set.maxDay) it.push({ k: 'count', lv: opened >= set.maxDay ? 2 : opened === set.maxDay - 1 ? 1 : 0, used: opened, lim: set.maxDay });
    if (set.maxRow) it.push({ k: 'row', lv: run >= set.maxRow ? 2 : run && run === set.maxRow - 1 ? 1 : 0, used: run, lim: set.maxRow });
    if (set.cool) it.push({ k: 'cool', lv: mins != null && mins < set.cool ? 1 : 0, left: mins != null ? Math.max(0, Math.ceil(set.cool - mins)) : 0 });
    return { items: it, lv: Math.max(0, ...it.map(i => i.lv)), pnl, opened, run };
  }

  // "קניתי 40 TSLA ב-250 סטופ 245 יעד 262" -> שדות
  function parseLine(s) {
    const o = {}; let x = ' ' + s.replace(/(\d),(?=\d{3}\b)/g, '$1').replace(/[$₪]/g, '') + ' ';
    const take = (re, key) => { x = x.replace(re, (_, a) => { o[key] = parseFloat(a); return ' '; }); };
    if (/שורט|short/i.test(x)) o.side = -1; else if (/לונג|long|קני|buy/i.test(x)) o.side = 1;
    x = x.replace(/שורט|לונג|קניתי|קנייה|מכרתי בחסר|\b(short|long|buy|bought)\b/gi, ' ');
    const N = '[\\s:=-]*(?:ב-?|על|at|@)?[\\s]*(\\d+(?:\\.\\d+)?)';
    take(RegExp('(?:סטופ(?:\\s*לוס)?|stop(?:\\s*loss)?|\\bsl\\b)' + N, 'i'), 'stop');
    take(RegExp('(?:יעד|טייק|target|\\btp\\b)' + N, 'i'), 'target');
    take(RegExp('(?:יציאה|יצאתי|מכרתי|סגרתי|exit|sold)' + N, 'i'), 'exit');
    take(RegExp('(?:כמות|qty)' + N, 'i'), 'qty');
    take(/(\d+(?:\.\d+)?)\s*(?:מניות|יחידות|יח'?|חוזים|shares)/i, 'qty');
    take(RegExp('(?:כניסה|נכנסתי|entry)' + N, 'i'), 'entry');
    take(/(?:\sב-?\s?|@\s*|\sat\s+)(\d+(?:\.\d+)?)/i, 'entry');
    const m = /(?:(\d+(?:\.\d+)?)\s+)?\b([A-Za-z][A-Za-z.]{0,9}(?:\/[A-Za-z]{3,4})?)\b/.exec(x);
    if (m) { o.sym = m[2].toUpperCase(); if (m[1] && o.qty == null) { o.qty = +m[1]; x = x.replace(m[0], ' '); } }
    for (const n of (x.match(/\d+(?:\.\d+)?/g) || []).map(Number)) { if (o.entry == null) o.entry = n; else if (o.qty == null) o.qty = n; }
    if (o.side == null && o.stop && o.entry) o.side = o.stop < o.entry ? 1 : -1;
    return o;
  }

  // ---------- ייבוא ----------
  function csv(text) {
    text = text.replace(/^\uFEFF/, ''); const l0 = text.split('\n').slice(0, 5).join('\n'), dl = ['\t', ';', ','].map(d => [d, l0.split(d).length]).sort((a, b) => b[1] - a[1])[0][0];
    const rows = []; let r = [], c = '', q = false;
    for (let i = 0; i < text.length; i++) { const ch = text[i];
      if (q) { if (ch === '"') { if (text[i + 1] === '"') { c += '"'; i++; } else q = false; } else c += ch; }
      else if (ch === '"') q = true; else if (ch === dl) { r.push(c.trim()); c = ''; }
      else if (ch === '\n') { r.push(c.trim()); if (r.some(Boolean)) rows.push(r); r = []; c = ''; } else if (ch !== '\r') c += ch; }
    r.push(c.trim()); if (r.some(Boolean)) rows.push(r); return rows;
  }
  const COLS = {
    sym: /^(symbol|ticker|instrument|סימול|סימבול|נייר|שם נייר|שם הנייר)/i, side: /^(side|action|buy\/sell|b\/s|direction|type|פעולה|סוג פעולה|כיוון)/i,
    entry: /^(entry ?price|avg\.? ?entry|open ?price|buy ?price|מחיר כניסה|שער כניסה)/i, exit: /^(exit ?price|avg\.? ?exit|close ?price|sell ?price|מחיר יציאה|שער יציאה)/i,
    in: /^(entry ?(date|time)|open ?(date|time)|opened|תאריך כניסה)/i, out: /^(exit ?(date|time)|close ?(date|time)|closed|תאריך יציאה)/i,
    qty: /^(filled ?(qty|quantity)|qty|quantity|shares|filled|size|volume|contracts|כמות)/i, price: /^(t\. ?price|(avg|average|fill|filled|exec\w*|trade)\.? ?(fill )?price|price|שער|מחיר)/i,
    dt: /^(date\/?time|date ?& ?time|(exec\w*|fill\w*|filled|trade|run|activity) ?(date|time)|date|תאריך)/i, tm: /^(time|שעה)$/i, fee: /(comm|fee|עמלה|עמלות)/i, cat: /^(asset (category|class)|סוג נכס)/i
  };
  function sniff(rows) {
    if (rows.some(r => r[0] === 'Trades' && r[1] === 'Header')) { // דוח פעילות של Interactive Brokers
      const h = rows.find(r => r[0] === 'Trades' && r[1] === 'Header');
      return { ib: true, head: h, body: rows.filter(r => r[0] === 'Trades' && r[1] === 'Data' && r[2] === 'Order'), map: { ...map(h) } };
    }
    let bi = 0, bs = -1; rows.slice(0, 20).forEach((r, i) => { const s = Object.keys(map(r)).length; if (s > bs) { bs = s; bi = i; } });
    return { head: rows[bi] || [], body: rows.slice(bi + 1), map: map(rows[bi] || []) };
  }
  function map(h) { const m = {}, used = new Set(); for (const k in COLS) { const i = h.findIndex((x, j) => !used.has(j) && COLS[k].test(x)); if (i >= 0) { m[k] = i; used.add(i); } } return m; }
  const num = s => { if (s == null) return NaN; s = String(s).replace(/[$₪\s\u200e\u200f+]/g, ''); const neg = /^\(.*\)$/.test(s); s = s.replace(/[(),]/g, ''); const v = s === '' ? NaN : Number(s); return neg ? -v : v; };
  function dateOrder(v) { let d = 0, m = 0; for (const s of v) { const x = /^(\d{1,2})[/.-](\d{1,2})[/.-]\d{2,4}/.exec(s || ''); if (x) { if (+x[1] > 12) d++; if (+x[2] > 12) m++; } } const any = v.some(s => /^\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}/.test(s || '')); return !any ? 'iso' : d && !m ? 'dmy' : m && !d ? 'mdy' : '?'; }
  function pdate(s, ord) {
    s = String(s || '').trim(); let y, mo, d, m;
    if (m = /^(\d{4})-?\/?(\d{2})-?\/?(\d{2})/.exec(s)) [, y, mo, d] = m;
    else if (m = /^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2})/.exec(s)) { y = m[3].length === 2 ? '20' + m[3] : m[3]; [mo, d] = ord === 'dmy' ? [m[2], m[1]] : [m[1], m[2]]; }
    else return null;
    if (+mo < 1 || +mo > 12 || +d < 1 || +d > 31) return null;
    const rest = s.slice(m[0].length); let h = 0, mi = 0, t;
    if (t = /(\d{1,2}):(\d{2})(?::\d{2}(?:\.\d+)?)?\s*(am|pm)?/i.exec(rest)) { h = +t[1]; mi = +t[2]; if (/pm/i.test(t[3] || '') && h < 12) h += 12; if (/am/i.test(t[3] || '') && h === 12) h = 0; }
    else if (t = /^[;\s](\d{2})(\d{2})(\d{2})$/.exec(rest)) { h = +t[1]; mi = +t[2]; }
    if (h > 23 || mi > 59) return null;
    return `${y}-${pad(mo)}-${pad(d)}T${pad(h)}:${pad(mi)}`;
  }
  // שעון ניו יורק -> ישראל, כולל השבועות שבהם הזזת השעון שונה
  const wall = (ms, tz) => { const p = {}; for (const x of new Intl.DateTimeFormat('en-US', { timeZone: tz, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }).formatToParts(ms)) p[x.type] = x.value; return `${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}`; };
  function nyToIl(s) { if (!s || /T00:00$/.test(s)) return s; const want = Date.parse(s + ':00Z'); let ms = want; for (let i = 0; i < 3; i++) ms += want - Date.parse(wall(ms, 'America/New_York') + ':00Z'); return wall(ms, 'Asia/Jerusalem'); }
  const isOpt = (s, cat) => /option/i.test(cat || '') || /\d{6}[CP]\d{8}$/.test(s.replace(/\s/g, '')) || /\s\d{2}[A-Z]{3}\d{2}\s[\d.]+\s[CP]$/.test(s);
  function build(body, m, { ord = 'mdy', ny } = {}) {
    const bad = [], fix = s => ny ? nyToIl(s) : s, g = (r, k) => m[k] == null || m[k] === '' ? undefined : r[m[k]], round = m.entry != null && m.entry !== '' && m.exit != null && m.exit !== '';
    const when = (r, k) => fix(pdate(g(r, k) + (k === 'dt' && m.tm != null && m.tm !== '' ? ' ' + g(r, 'tm') : ''), ord));
    const ex = [], done = [];
    body.forEach((r, i) => {
      const sym = (g(r, 'sym') || '').toUpperCase().trim(), q0 = num(g(r, 'qty')), sd = (g(r, 'side') || '').trim(), fee = Math.abs(num(g(r, 'fee'))) || 0;
      const sg = /^(b|bot|bought|buy|long|קני)/i.test(sd) ? 1 : /^(s|sld|sold|sell|short|מכיר)/i.test(sd) ? -1 : 0, mult = isOpt(sym, g(r, 'cat')) ? 100 : 1;
      if (round) { const en = num(g(r, 'entry')), xt = num(g(r, 'exit')), a = when(r, m.in != null && m.in !== '' ? 'in' : 'dt'), b = m.out != null && m.out !== '' ? when(r, 'out') : a;
        if (!sym || !(Math.abs(q0) > 0) || !(en > 0) || !(xt > 0) || !a) return bad.push(i);
        done.push({ k: 'real', sym, side: sg || (q0 < 0 ? -1 : 1), qty: Math.abs(q0), entry: en, fees: fee, in: a, exits: [{ p: xt, q: Math.abs(q0), t: b || a }], mult }); return; }
      const p = num(g(r, 'price')), t = when(r, 'dt'), s = q0 < 0 ? -1 : sg || (sd ? 0 : 1);
      if (!sym || !(Math.abs(q0) > 0) || !(p > 0) || !t || !s) return bad.push(i);
      ex.push({ sym, s, q: Math.abs(q0), p, t, fee, mult, i });
    });
    return { trades: ids(round ? done : match(ex), 'csv'), bad, execs: ex.length };
  }
  function ids(trades, src) { const seen = {}; for (const t of trades) { const b = hash([t.sym, t.side, t.in].join('|')); seen[b] = (seen[b] || 0) + 1; t.id = 't_i' + b + (seen[b] > 1 ? '-' + seen[b] : ''); t.src = src; } return trades; }
  // ביצועים שהגיעו מהשרת. ccy: מטבע היומן. עסקאות במטבע אחר לא מעורבבות בסכומים
  function fromExecs(list, src, ccy) {
    const info = { orphans: 0, other: 0 }, ex = [];
    for (const e of list) { if (ccy && e.ccy && e.ccy !== ccy) { info.other++; continue; } ex.push({ ...e, t: e.tz === 'ny' ? nyToIl(e.t) : e.tz === 'utc' ? wall(Date.parse(e.t + ':00Z'), 'Asia/Jerusalem') : e.t }); }
    return { trades: ids(match(ex, info), src), ...info };
  }
  // מיזוג לתוך היומן: המחירים מהברוקר, וההערות, הסטופ והטעויות של הסוחר נשארות. עסקה שנרשמה ביד מתאחדת עם זו מהברוקר
  const OWN = ['stop', 'target', 'setup', 'tags', 'emo', 'note', 'img', 'checks', 'best', 'type'];
  function merge(docs, trades, skip = {}) {
    const out = {}, by = {}, st = { added: 0, updated: 0, joined: 0 }, used = new Set(), all = Object.keys(docs).filter(k => k.startsWith('t_')); for (const k of all) if (docs[k].bid) by[docs[k].bid] = k;
    for (const t of trades) {
      const { id, ...v } = t; if (skip[id]) continue; let k = by[id] || (docs[id] ? id : null), join = false;
      if (!k) { k = all.find(x => { const d = docs[x]; return !used.has(x) && !d.src && !d.bid && d.k !== 'miss' && d.sym === t.sym && d.side === t.side && (d.in || '').slice(0, 10) === t.in.slice(0, 10) && Math.abs(d.qty - t.qty) < 1e-6 && Math.abs(d.entry - t.entry) <= t.entry * .005; }); join = !!k; }
      const p = k && docs[k], m = { ...v, ...(p ? Object.fromEntries(OWN.filter(x => p[x] != null).map(x => [x, p[x]])) : {}) }; k = k || id; used.add(k); if (k !== id) m.bid = id;
      if (p && !join && same(p, m)) continue; out[k] = m; st[!p ? 'added' : join ? 'joined' : 'updated']++;
    }
    return { docs: out, ...st };
  }
  const same = (a, b) => ['qty', 'entry', 'fees', 'in', 'side', 'mult'].every(k => a[k] === b[k]) && JSON.stringify((a.exits || []).map(e => [e.p, e.q, e.t])) === JSON.stringify((b.exits || []).map(e => [e.p, e.q, e.t]));

  // ביצועים בודדים -> עסקאות שלמות, מפוזיציה אפס עד פוזיציה אפס
  function match(ex, info = {}) {
    // קובץ שמסודר מהחדש לישן: הופכים, כדי ששורות מאותה דקה יישארו בסדר הנכון
    if (ex.length > 1 && ex[0].t > ex[ex.length - 1].t) ex = [...ex].reverse();
    const pos = {}, out = [];
    for (const e of [...ex].sort((a, b) => a.t < b.t ? -1 : a.t > b.t ? 1 : 0)) {
      let q = e.q, p = pos[e.sym];
      while (q > 1e-9) {
        if (!p && e.oc === 'C') { info.orphans = (info.orphans || 0) + 1; break; } // סגירה של פוזיציה שנפתחה לפני תחילת הדוח
        if (!p) { p = pos[e.sym] = { k: 'real', sym: e.sym, side: e.s, qty: 0, entry: 0, fees: 0, in: e.t, exits: [], mult: e.mult, _o: 0 }; out.push(p); }
        const fee = x => e.fee * x / e.q;
        if (e.s === p.side) { p.entry = (p.entry * p.qty + e.p * q) / (p.qty + q); p.qty += q; p._o += q; p.fees += fee(q); q = 0; }
        else { const c = Math.min(q, p._o); p.exits.push({ p: e.p, q: c, t: e.t }); p._o -= c; p.fees += fee(c); q -= c; if (p._o < 1e-9) { delete pos[e.sym]; p = null; } }
      }
    }
    for (const t of out) { delete t._o; t.entry = +t.entry.toFixed(6); t.fees = +t.fees.toFixed(4); }
    return out;
  }

  const SETUPS = [
    { id: 's_break', name: 'פריצה', rules: ['המחיר פרץ רמה ברורה', 'נפח המסחר גבוה מהרגיל', 'הסטופ מתחת לרמה שנפרצה', 'סיכוי/סיכון של 2 לפחות'] },
    { id: 's_pull', name: 'תיקון במגמה', rules: ['המגמה הגדולה בכיוון שלי', 'המחיר חזר לאזור תמיכה או ממוצע', 'ראיתי סימן שהתיקון נגמר'] },
    { id: 's_rev', name: 'היפוך', rules: ['תנועה חדה ומתוחה לכיוון אחד', 'נר היפוך ברמה חשובה', 'גודל פוזיציה קטן מהרגיל'] },
    { id: 's_news', name: 'דוח או חדשות', rules: ['קראתי את הידיעה עצמה', 'חיכיתי לתנועה הראשונה', 'יש סטופ לפני הכניסה'] }
  ];
  const TAGS = ['רדפתי אחרי המחיר', 'מסחר נקמה', 'בלי סטופ', 'הזזתי את הסטופ', 'גודל גדול מדי', 'יצאתי מוקדם מדי', 'לא היה בתוכנית', 'מסחר מתוך שעמום'];
  const EMOS = ['רגוע', 'בטוח בעצמי', 'חושש', 'לחוץ לא לפספס', 'כועס', 'עייף'];
  const DEF = { bal: 10000, cur: '$', risk: 1, dayLoss: 3, maxDay: 4, maxRow: 2, cool: 15, fee: 0, tags: TAGS };

  function demo(today = dstr(new Date())) {
    const r = rng(41), pick = a => a[Math.floor(r() * a.length)], docs = { settings: { ...DEF, bal: 25000, onb: 1, demo: 1 }, setups: { list: SETUPS } };
    const px = { NVDA: 182, TSLA: 412, AAPL: 268, AMD: 214, META: 655, PLTR: 178, AMZN: 226, MSFT: 482, COIN: 251, SPY: 681 }, ed = { s_break: [.6, 2.1], s_pull: [.66, 1.9], s_rev: [.4, 1.6], s_news: [.5, 1.8] };
    let id = 0;
    for (let back = 74; back >= 1; back--) {
      const day = addDays(today, -back), wd = toDate(day).getDay(); if (wd === 0 || wd === 6 || r() < .22) continue;
      const n = 1 + Math.floor(r() * 2.6); let losses = 0, min = 16 * 60 + 35 + Math.floor(r() * 50);
      for (let j = 0; j < n + (losses ? 1 : 0); j++) {
        const sym = pick(Object.keys(px)), side = r() < .74 ? 1 : -1, setup = pick(['s_break', 's_break', 's_pull', 's_pull', 's_pull', 's_rev', 's_news']), tags = [];
        let emo = pick(['רגוע', 'רגוע', 'בטוח בעצמי', 'חושש']);
        if (losses && r() < .55) { tags.push('מסחר נקמה'); emo = 'כועס'; } else if (r() < .16) { tags.push('רדפתי אחרי המחיר'); emo = 'לחוץ לא לפספס'; } else if (r() < .1) tags.push('יצאתי מוקדם מדי');
        const big = tags.includes('מסחר נקמה'); if (big && r() < .4) tags.push('גודל גדול מדי');
        const [wp, wr] = ed[setup], bad = big || tags.includes('רדפתי אחרי המחיר'), win = r() < (bad ? .24 : wp);
        const entry = +(px[sym] * (.93 + r() * .14)).toFixed(2), sdist = entry * (.008 + r() * .009), stop = +(entry - side * sdist).toFixed(2), qty = Math.max(1, Math.round((tags.includes('גודל גדול מדי') ? 420 : 235) / sdist));
        const R = win ? (tags.includes('יצאתי מוקדם מדי') ? .3 + r() * .4 : wr * (.55 + r() * .95)) : -(bad ? .95 + r() * .6 : .7 + r() * .35), hold = 12 + Math.floor(r() * (win ? 170 : 70)), exit = +(entry + side * sdist * R).toFixed(2);
        const hm = x => `${pad(Math.floor(x / 60))}:${pad(x % 60)}`, st = Math.min(min, 22 * 60 + 20), en = Math.min(st + hold, 22 * 60 + 58), rules = SETUPS.find(s => s.id === setup).rules;
        const t = { k: 'real', sym, side, qty, entry, stop, target: +(entry + side * sdist * 2).toFixed(2), fees: 2, in: `${day}T${hm(st)}`, exits: [{ p: exit, q: qty, t: `${day}T${hm(en)}` }], setup, tags, emo, checks: rules.map(() => !(bad && r() < .4)), mult: 1, best: +(entry + side * sdist * (Math.max(R, 0) + .15 + r() * .9)).toFixed(2), note: '' };
        docs['t_d' + ++id] = t; if (!win) losses++; min = en + 8 + Math.floor(r() * 45); if (min > 22 * 60 + 15) break;
      }
    }
    docs['t_o1'] = { k: 'real', sym: 'AMD', side: 1, qty: 40, entry: 216.4, stop: 211.2, target: 228, fees: 1, in: addDays(today, -1) + 'T21:10', exits: [], setup: 's_pull', tags: [], emo: 'רגוע', mult: 1, note: 'דוגמה לעסקה פתוחה' };
    docs['t_m1'] = { k: 'miss', sym: 'NVDA', side: 1, qty: 30, entry: 181, stop: 177.5, target: 189, fees: 0, in: addDays(today, -3) + 'T17:05', exits: [{ p: 188.2, q: 30, t: '' }], setup: 's_break', tags: [], mult: 1, note: 'ראיתי את הפריצה ולא נכנסתי, כי הפסדתי בעסקה קודמת' };
    docs['w_' + weekOf(today)] = { focus: 'מסחר נקמה', start: weekOf(today) };
    return docs;
  }
  return { pad, dstr, now, toDate, addDays, weekOf, sum, mean, sd, hash, calc, stats, wilson, edge, groups, insights, mistakes, whatif, monte, size, gate, parseLine, csv, sniff, COLS, dateOrder, pdate, nyToIl, build, match, fromExecs, merge, SETUPS, TAGS, EMOS, DEF, DOW, demo };
})();
if (typeof module !== 'undefined') module.exports = Core;
