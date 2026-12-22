// node tests/journal.test.mjs : broker executions -> journal trades
import { createRequire } from 'node:module'; import assert from 'node:assert';
const C = createRequire(import.meta.url)('../quantbot/monitor/journal/core.js');
const x = (id, sym, s, q, p, t, o = {}) => ({ id, sym, s, q, p, fee: 1, t, tz: 'ny', mult: 1, oc: '', ccy: 'USD', ...o });
const E = [x('0', 'OLD', -1, 5, 9, '2026-01-05T09:30', { oc: 'C' }), x('1', 'AMD', 1, 100, 100, '2026-01-05T09:31', { oc: 'O' }), x('2', 'AMD', -1, 100, 102, '2026-01-05T10:31', { oc: 'C' }), x('3', 'TEVA', 1, 10, 50, '2026-01-05T09:31', { ccy: 'ILS' }), x('4', 'NVDA', -1, 10, 180, '2026-01-06T09:40', { oc: 'O' })];
const r = C.fromExecs(E, 'ibkr', 'USD'); assert.equal(r.trades.length, 2); assert.equal(r.orphans, 1); assert.equal(r.other, 1); assert.equal(r.trades[0].in, '2026-01-05T16:31'); assert.equal(C.calc(r.trades[0]).pnl, 198); assert.equal(r.trades[1].side, -1);
assert.equal(C.fromExecs([x('9', 'A', 1, 1, 1, '2026-07-01T14:30', { tz: 'utc' })], 'snap').trades[0].in, '2026-07-01T17:30');
// first sync, joining a trade typed by hand
const hand = { k: 'real', sym: 'AMD', side: 1, qty: 100, entry: 100.2, stop: 98, tags: ['x'], note: 'n', in: '2026-01-05T16:35', exits: [{ p: 102, q: 100, t: '2026-01-05T17:30' }], src: '' };
let docs = { t_h: hand }, m = C.merge(docs, r.trades); assert.deepEqual([m.added, m.joined], [1, 1]); assert.equal(m.docs.t_h.entry, 100); assert.equal(m.docs.t_h.stop, 98); assert.equal(m.docs.t_h.note, 'n'); Object.assign(docs, m.docs);
// same data again changes nothing; the open trade is closed later and keeps its notes
m = C.merge(docs, r.trades); assert.deepEqual([m.added, m.updated, m.joined], [0, 0, 0]);
const nv = Object.keys(docs).find(k => docs[k].sym === 'NVDA'); docs[nv].note = 'שורט';
m = C.merge(docs, C.fromExecs([...E, x('5', 'NVDA', 1, 10, 170, '2026-01-07T10:00', { oc: 'C' })], 'ibkr', 'USD').trades); assert.deepEqual([m.added, m.updated], [0, 1]); assert.equal(m.docs[nv].note, 'שורט'); assert.equal(C.calc(m.docs[nv]).pnl, 98);
// a deleted trade does not come back
delete docs[nv]; assert.equal(C.merge(docs, r.trades, { [nv]: 1 }).added, 0);
console.log('journal ok');
