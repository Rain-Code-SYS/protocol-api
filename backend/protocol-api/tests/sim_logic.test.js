'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const L = require('../static/sim_logic.js');

const near = (a, b, e = 1e-6) => assert.ok(Math.abs(a - b) <= e, `${a} != ${b}`);

test('gain: คูณเฉพาะส่วนที่เข้าตัว และหนีบช่วง', () => {
  near(L.travelDepth(10, 1.5), 15); near(L.travelDepth(-10, 1.5), -10); near(L.travelDepth(0, 2), 0);
  assert.equal(L.clampGain(0.2), 1); assert.equal(L.clampGain(9), 3); assert.equal(L.clampGain('x'), L.DEFAULT_GAIN); assert.equal(L.clampGain('2'), 2);
});

test('ความลึกตั้งฉากผิว = x·cos(มุม): 0° เท่าเดิม, 60° ครึ่งหนึ่ง, 90° ศูนย์', () => {
  near(L.perpDepth(30, 0), 30); near(L.perpDepth(30, 60), 15, 1e-9); near(L.perpDepth(30, 90), 0, 1e-9); near(L.perpDepth(30, 120), 0);
  near(L.perpDepth(-5, 30), -5);   // อยู่นอกตัว: ไม่แปลง
  near(L.alongForPerp(15, 60), 30, 1e-9); assert.equal(L.alongForPerp(15, 90), Infinity);
  // ย้อนกลับได้
  near(L.perpDepth(L.alongForPerp(26.5, 37), 37), 26.5, 1e-9);
});

test('เข็มเอียงต้องวิ่งไกลกว่าถึงจะถึงเยื่อหุ้มปอด (ตามเรขาคณิต)', () => {
  const pleura = 26.5;
  assert.ok(L.alongForPerp(pleura, 0) < L.alongForPerp(pleura, 30));
  near(L.alongForPerp(pleura, 30), pleura / Math.cos(Math.PI / 6), 1e-9);
});

test('layers (ไม่มีเมช): ระนาบ — เยื่อหุ้ม = pleura/cos, ปอด = (lung+recede)/cos', () => {
  const L0 = L.layers({rayBase: undefined, tiltDeg: 0, pleuraMm: 26.5, lungMm: 30.5, recedeMm: 0});
  near(L0.pleuraA, 26.5); near(L0.lungA, 30.5); assert.equal(L0.mesh, false);
  const L60 = L.layers({rayBase: undefined, tiltDeg: 60, pleuraMm: 26.5, lungMm: 30.5, recedeMm: 12});
  near(L60.pleuraA, 53, 1e-9); near(L60.lungA, 85, 1e-9);
});

test('layers (มีเมช): เยื่อหุ้มอยู่หน้าผิวปอดปกติเท่าช่องว่าง, ปอดแฟบใช้ผิวของเคส, ยิงไม่โดน = ไม่ชนปอด', () => {
  const o = {tiltDeg: 0, pleuraMm: 26.5, lungMm: 30.5, recedeMm: 0};
  const a = L.layers({...o, rayBase: 46, rayCase: 46});
  near(a.pleuraA, 42); near(a.lungA, 46); assert.equal(a.mesh, true);
  const b = L.layers({...o, rayBase: 46, rayCase: 58});                 // ปอดแฟบ: ผิวปอดลึกขึ้น เยื่อหุ้มคงเดิม
  near(b.pleuraA, 42); near(b.lungA, 58);
  const c = L.layers({...o, tiltDeg: 60, rayBase: 92, rayCase: 92});    // ช่องว่าง 4 มม. ตามแกนเอียง = 8
  near(c.pleuraA, 84, 1e-9);
  const d = L.layers({...o, rayBase: null, rayCase: null});             // ไม่ชนปอด: เยื่อหุ้มแบบระนาบ ไม่มีปอด
  near(d.pleuraA, 26.5); assert.equal(d.lungA, Infinity);
  assert.equal(L.layers({...o, rayBase: 46, rayCase: null}).lungA, Infinity);
  near(L.layers({...o, rayBase: 3, rayCase: 3}).pleuraA, 0);            // ไม่ติดลบ
});

test('makeCase: สุ่มได้ครบทั้ง 2 ข้าง 2 ชนิด และ % อยู่ในช่วง, recede สัมพันธ์กับ %', () => {
  const sides = new Set(), kinds = new Set();
  for (let i = 0; i < 400; i++) {
    const c = L.makeCase(); sides.add(c.side); kinds.add(c.kind);
    assert.ok(c.collapsePct >= L.COLLAPSE_MIN && c.collapsePct <= L.COLLAPSE_MAX);
    near(c.recedeMm, L.recedeFor(c.collapsePct)); assert.ok(L.validCase(c));
  }
  assert.equal(sides.size, 2); assert.equal(kinds.size, 2);
  const lo = L.makeCase(() => 0), hi = L.makeCase(() => 0.999999);
  assert.equal(lo.collapsePct, 10); assert.equal(hi.collapsePct, 60); assert.equal(lo.side, 'L'); assert.equal(hi.side, 'R');
});

test('recedeFor: Light index ปรับขนาดให้ 50% = 20 มม. ตาม BTS', () => {
  near(L.RECEDE_K_MM, 20 / (1 - Math.cbrt(0.5)));
  near(L.recedeFor(50), 20);                                   // จุดยึด BTS
  near(L.recedeFor(0), 0); near(L.recedeFor(100), L.MAX_RECEDE_MM, 0.05);
  // ค่าที่ใช้อ้างอิงในรายงาน (ปัด 0.1 มม.)
  near(L.recedeFor(10), 3.3); near(L.recedeFor(20), 6.9); near(L.recedeFor(30), 10.9); near(L.recedeFor(40), 15.2); near(L.recedeFor(60), 25.5);
  // ไม่เป็นเส้นตรง: ช่วงหลังแฟบเพิ่มระยะเร็วกว่าช่วงแรก (ปริมาตรแปรตามระยะยกกำลังสาม)
  assert.ok(L.recedeFor(60) - L.recedeFor(50) > L.recedeFor(20) - L.recedeFor(10));
  // หนีบช่วง / ค่าไม่ใช่ตัวเลข
  near(L.recedeFor(-5), 0); near(L.recedeFor(150), L.recedeFor(100)); near(L.recedeFor('x'), 0);
  // ผิวปอดของเคสแฟบมากสุดยังอยู่ในระยะที่เข็มในซิมไปถึง (ผิวปอดปกติ 30.5 มม., ระยะชักจริง ~44 มม. × gain 1.6)
  assert.ok(30.5 + L.recedeFor(L.COLLAPSE_MAX) < 44 * L.DEFAULT_GAIN);
});

test('lungMmForSide: ข้างป่วยลึกขึ้น ข้างดีเท่าฐาน; ไม่มีเคส = ฐาน', () => {
  const c = {kind: 'effusion', side: 'L', collapsePct: 50, recedeMm: 20};
  near(L.lungMmForSide(c, 'L', 30.5), 50.5); near(L.lungMmForSide(c, 'R', 30.5), 30.5); near(L.lungMmForSide(null, 'L', 30.5), 30.5);
  assert.equal(L.sideOfLocalY(0.05), 'L'); assert.equal(L.sideOfLocalY(-0.05), 'R');
});

const goodReplay = () => ({
  v: 1, kind: 'needle-replay', gain: 1.5, target: {S: [0, 0, 0], N: [0, 0, 1], site: true, side: 'R'},
  case: {kind: 'effusion', side: 'R', collapsePct: 40, recedeMm: 9.6}, frames: [[0, 0, 90, -10], [100, 0, 90, 0], [200, 5, 80, 12]],
  result: {score: 80, result: 'success', angle: 90, depth_mm: 12, issues: []},
});

test('recorder: เก็บเฟรม, ตัดเฟรมที่ถี่/ซ้ำ, เวลาเทียบเฟรมแรก, build ผ่าน sanitize', () => {
  const r = L.createRecorder();
  for (let i = 0; i < 100; i++) r.add(5000 + i * 10, 1, 90, -10 + i * 0.5);   // 1 วินาที ที่ 100 Hz
  assert.ok(r.size <= 21 && r.size >= 15, 'ลดเหลือ ~20 Hz: ' + r.size);
  for (let i = 0; i < 300; i++) r.add(6000 + i * 10, 1, 90, 40);               // อยู่นิ่ง 3 วินาที: เก็บเฉพาะ keep-alive ทุก 1 วิ
  const n = r.size; assert.ok(n < 30, 'นิ่งต้องไม่บวมไฟล์: ' + n);
  const out = r.build({gain: 1.5, target: goodReplay().target, case: goodReplay().case});
  assert.equal(out.frames[0][0], 0); assert.equal(out.v, 1);
  assert.ok(L.sanitizeReplay(out));
  r.add(NaN, 0, 0, 0); r.add(1, Infinity, 0, 0); assert.equal(r.size, n);       // ค่าเพี้ยนไม่เข้า
});

test('recorder: จำกัดจำนวนเฟรมไม่ให้ใหญ่เกิน', () => {
  const r = L.createRecorder();
  for (let i = 0; i < L.REPLAY_MAX_FRAMES + 500; i++) r.add(i * 60, i % 7, 90, i % 11);
  assert.ok(r.size <= L.REPLAY_MAX_FRAMES);
});

test('sanitizeReplay: รับของดี ปฏิเสธของเสีย', () => {
  const ok = L.sanitizeReplay(goodReplay()); assert.ok(ok); assert.equal(ok.frames.length, 3); assert.equal(ok.gain, 1.5); assert.equal(ok.durationMs, 200);
  const bad = f => { const o = goodReplay(); f(o); return L.sanitizeReplay(o); };
  assert.equal(bad(o => { o.kind = 'x'; }), null);
  assert.equal(bad(o => { o.v = 2; }), null);
  assert.equal(bad(o => { o.frames = []; }), null);
  assert.equal(bad(o => { o.frames[1] = [100, 'a', 0, 0]; }), null);
  assert.equal(bad(o => { o.frames[1] = [100, 0, 0]; }), null);
  assert.equal(bad(o => { o.frames[2][0] = 50; }), null);             // เวลาถอย
  assert.equal(bad(o => { o.target.S = [0, 0]; }), null);
  assert.equal(bad(o => { o.case.side = 'X'; }), null);
  assert.equal(L.sanitizeReplay(null), null); assert.equal(L.sanitizeReplay('{}'), null);
  assert.equal(bad(o => { o.case = null; }).case, null);              // ไม่มีเคส (replay เก่า) ยังเล่นได้
  assert.equal(bad(o => { o.gain = 99; }).gain, 3);
  assert.ok(bad(o => { o.result.issues = ['iTilt', 5]; }).result.issues.length === 1);
});

test('frameAt: แทรกค่าเชิงเส้น, ปลายขอบ, และข้ามรอยต่อ ±180°', () => {
  const R = L.sanitizeReplay(goodReplay());
  near(L.frameAt(R, 50).depth_mm, -5); near(L.frameAt(R, -10).depth_mm, -10); near(L.frameAt(R, 999).depth_mm, 12);
  near(L.frameAt(R, 150).pitch_deg, 85); near(L.frameAt(R, 150).yaw_deg, 2.5);
  const W = L.sanitizeReplay({...goodReplay(), frames: [[0, 170, 0, 0], [100, -170, 0, 0]]});
  near(Math.abs(L.frameAt(W, 50).yaw_deg), 180, 1e-9);                 // ผ่าน 180 ไม่ใช่ย้อนผ่าน 0
});
test('ผิวเป็นของแข็ง: barrelClearance ตั้งฉากเผื่อ 90 มม., เอียงน้อยไม่ชน, เกือบขนานผิว/ชี้ออกชน', () => {
  assert.equal(L.barrelClearance(0, 0), 90);
  assert.ok(L.barrelClearance(10, 50) > 0);
  assert.ok(L.barrelClearance(89, 0) < 0);
  assert.ok(L.barrelClearance(120, 0) < 0);
});

test('solidPose: ชนผิว -> x <= 0 และ lift > 0; ชนกระดูก -> x หนีบที่ boneA; ไม่ชนอะไร -> ไม่เปลี่ยน', () => {
  assert.deepEqual(L.solidPose({x: 20, tiltDeg: 5, boneA: null}), {x: 20, blocked: false, lift: 0, bone: false});
  const b = L.solidPose({x: 20, tiltDeg: 5, boneA: 12});
  assert.equal(b.bone, true); assert.equal(b.x, 12);
  assert.equal(L.solidPose({x: 8, tiltDeg: 5, boneA: 12}).bone, false);
  const s = L.solidPose({x: 20, tiltDeg: 100});
  assert.equal(s.blocked, true); assert.ok(s.lift > 0); assert.ok(s.x <= 0);
});
