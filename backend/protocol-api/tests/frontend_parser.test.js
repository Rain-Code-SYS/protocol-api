const test = require('node:test');
const assert = require('node:assert/strict');
const P = require('../static/serial_parser.js');

test('baud constant', () => assert.equal(P.BAUD_RATE, 2000000));

test('DATA 10 fields scaled', () => {
  const r = P.parseDataLine('DATA;1234;100;-200;300;1500;1650;2048;425;3612\r');
  assert.deepEqual(r, {legacy: false, ts: 1234, enc1: 100, enc2: -200, enc3: 300,
    force_N: 1.5, voltage_V: 1.65, dac_raw: 2048, duty_pct: 42.5, pwm_raw: 3612});
});

test('legacy 4 fields accepted', () => {
  assert.deepEqual(P.parseDataLine('10;1;2;3'), {legacy: true, ts: 10, enc1: 1, enc2: 2, enc3: 3});
});

test('truncated / garbage lines -> null', () => {
  for (const l of ['', '   ', 'DATA;1;2;3', 'DATA;1;2;3;4;5;6;7;8', 'DATA;1;2;3;4;5;6;7;8;', 'DATA;1;2;3;4;5;6;7;8;9;10',
    'ATA;1;2;3;4;5;6;7;8;9', 'DATA;1;2;x;4;5;6;7;8;9', '\x00\xff;;;', '1;2;3', '1;2;3;4;5', 'hello world', 'DATA;1.5;2;3;4;5;6;7;8;9'])
    assert.equal(P.parseDataLine(l), null, JSON.stringify(l));
  assert.equal(P.parseDataLine(null), null);
});

test('PONG', () => {
  assert.deepEqual(P.parsePongLine('PONG;123456;789\r'), {sent_us: 123456, tick_ms: 789});
  for (const l of ['PONG;1', 'PONG;a;2', 'PONG;1;2;3', 'PON', 'DATA;1;2;3;4;5;6;7;8;9']) assert.equal(P.parsePongLine(l), null);
});

test('trimBuffer keeps data after last newline', () => {
  const big = 'x'.repeat(5000);
  assert.equal(P.trimBuffer(big + '\nDATA;1;2', 4096), 'DATA;1;2');
  assert.equal(P.trimBuffer('abc', 4096), 'abc');
  assert.equal(P.trimBuffer(big, 4096).length, 256);
});

test('board reset detector', () => {
  const d = new P.BoardResetDetector();
  assert.equal(d.feed(5000), false);
  assert.equal(d.feed(5002), false);
  assert.equal(d.feed(5002), false);     // ซ้ำ
  assert.equal(d.feed(4500), false);     // ถอยเล็กน้อย (< margin)
  assert.equal(d.needsRezero, false);
  assert.equal(d.feed(20), true);        // 5000 -> 20 = รีเซ็ต
  assert.equal(d.resets, 1); assert.equal(d.needsRezero, true);
  d.clear(); assert.equal(d.needsRezero, false); assert.equal(d.resets, 1);
});

test('BoardResetDetector: uint32/int32 wrap is not a reset, real reset near the edge is', () => {
  const d = new P.BoardResetDetector();
  d.feed(2 ** 32 - 10); assert.equal(d.feed(5), false);
  assert.equal(d.resets, 0); assert.equal(d.needsRezero, false);
  const e = new P.BoardResetDetector();
  e.feed(2 ** 31 - 3); assert.equal(e.feed(100), false);
  const f = new P.BoardResetDetector();
  f.feed(2 ** 32 - 10); assert.equal(f.feed(500000), true);
  const g = new P.BoardResetDetector();
  g.feed(3000000); assert.equal(g.feed(20), true);
  assert.equal(P.isTsWrap(2 ** 32 - 60001, 5), false);
  assert.equal(P.isTsWrap(2 ** 32 - 60000, 59999), true);
  assert.equal(P.isTsWrap(2 ** 32 - 10, 60000), false);
});
