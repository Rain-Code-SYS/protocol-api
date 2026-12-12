// ตรวจตรรกะตัดสินรอบในหน้า Simulation (simDerive/simStep ตัวจริงจาก static/index.html): ตัวคูณการแทง, ความลึกตั้งฉากผิว (cos มุม),
// ปอดแฟบตามเคส, เจาะผิดข้าง และการชนเมชปอดด้วยการยิงรังสี (THREE จำลอง)
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const SimLogic = require('../static/sim_logic.js');
const HapticModel = require('../static/haptic_model.js');

const html = fs.readFileSync(path.join(__dirname, '..', 'static', 'index.html'), 'utf8').replace(/\r/g, '');
function fn(name) {
  const start = html.indexOf('function ' + name + '(');
  assert.ok(start >= 0, 'ไม่พบ function ' + name);
  let i = html.indexOf('{', html.indexOf(')', start)), depth = 0;
  for (let j = i; j < html.length; j++) { const c = html[j]; if (c === '{') depth++; else if (c === '}' && --depth === 0) return html.slice(start, j + 1); }
  throw new Error(name);
}
const simNewSrc = (() => { const a = html.indexOf('const simNew = '); return html.slice(a, html.indexOf('});', a) + 3); })();

function make({gain = 1.5, kase = null, side = 'R', diff = 1, base, ray, bone} = {}) {   // base/ray = ระยะรังสีชนเมชปอดปกติ/ปอดตามเคส (null = ไม่ชน, ไม่ใส่ = ไม่มีเมช)
  const finished = [];
  const sb = {
    SimLogic, HapticModel, console, Math, isFinite,
    SIM: {zeroAt: 45, tol: 10}, SIM_RULES: [{tilt: 10, tiltNear: 5, time: null}, {tilt: 10, tiltNear: 5, time: 60}, {tilt: 5, tiltNear: 2, time: 30}],
    TILT_TAPER_MM: 10, simDiff: diff, simReplay: null, simTut: () => false, simGain: gain, SIM_SCENE_ROT_Z: Math.PI / 2,
    simTarget: {S: [0, 0, 0], N: [0, 0, 1], site: true, side}, simPose: null, simGL: null,
    simSfx: () => {}, simFinish: () => finished.push(1), haptic: {model: {resetState() {}}}, simNow: () => sb.now,
    now: 0,
  };
  if (base !== undefined) {
    sb.THREE = {Vector3: class { constructor(x, y, z) { this.x = x; this.y = y; this.z = z; } normalize() { return this; } },
      Raycaster: class { intersectObjects(M) { const d = M[0].dist; return d === null ? [] : [{distance: d / 1000}]; } }};
    sb.simGL = {lungMeshes: [{dist: ray === undefined ? base : ray}], baseLungMeshes: [{dist: base}], lungsDyn: {updateMatrixWorld() {}}};
  }
  if (bone !== undefined) {   // กระดูกจำลอง: ระยะรังสีชนกระดูก (มม.) | null = ไม่ชน
    sb.THREE = sb.THREE || {Vector3: class { constructor(x, y, z) { this.x = x; this.y = y; this.z = z; } normalize() { return this; } }, Raycaster: class {}};
    sb.THREE.Raycaster.prototype.intersectObject = function (o) { return o.dist === null ? [] : [{distance: o.dist / 1000}]; };
    sb.simGL = sb.simGL || {};
    sb.simGL.ribs = {dist: bone, updateMatrixWorld() {}};
  }
  vm.createContext(sb);
  vm.runInContext('var simBoneKey = "", simBoneVal = Infinity, SIM_SHAFT_R_MM = 1.6;\n' + ['simNeedleDir', 'simRay', 'simBoneRay', 'simDerive', 'simTiltLimit', 'simStep'].map(fn).join('\n') + '\n' + simNewSrc + '\nvar simRun = simNew();', sb);
  sb.simRun.armed = true; sb.simRun.case = kase;
  const pose = (depth, tilt = 0) => ({yaw_deg: 0, pitch_deg: 180 - tilt, depth_mm: depth, pleura_mm: 26.5, lung_mm: 30.5});
  const feed = (depth, tilt = 0) => { sb.now += 33; sb.simPose = pose(depth, tilt); vm.runInContext('simStep()', sb); return sb.simRun; };
  return {sb, feed, finished, run: () => sb.simRun};
}
const sweep = (m, from, to, tilt = 0, step = 0.1) => { for (let d = from; d <= to + 1e-9; d += step) m.feed(d, tilt); return m.run(); };

test('ตั้งฉาก gain 1.5: ถึงเยื่อหุ้มปอดที่ระยะจริง 26.5/1.5 และชนปอดที่ 30.5/1.5', () => {
  const m = make();
  let r = sweep(m, -10, 17.5);
  assert.equal(r.phase, 'inserted');
  r = sweep(m, 17.6, 17.8); assert.equal(r.phase, 'success');
  r = sweep(m, 17.9, 20.2); assert.equal(r.phase, 'success');
  r = sweep(m, 20.3, 20.6); assert.equal(r.phase, 'failed'); assert.equal(r.why, 'lung');
});

test('gain 1: เหมือนเดิมทุกประการ (เยื่อหุ้ม 26.5, ปอด 30.5 ตามแกนเข็มตั้งฉาก)', () => {
  const m = make({gain: 1});
  assert.equal(sweep(m, -10, 26.4).phase, 'inserted');
  assert.equal(sweep(m, 26.5, 30.4).phase, 'success');
  assert.equal(sweep(m, 30.5, 30.6).why, 'lung');
});

test('เอียง 60°: ต้องแทงยาวขึ้น 2 เท่าถึงจะถึงเยื่อหุ้มปอด (ความลึกตั้งฉาก = x·cos)', () => {
  const m = make({gain: 1});
  let r = sweep(m, -10, 26.5, 60);
  assert.equal(r.phase, 'inserted', 'ระยะ 26.5 ตามแกนเข็ม = ตั้งฉากแค่ 13.25 ยังไม่ถึง');
  assert.ok(Math.abs(r.maxX - 13.25) < 0.01, 'maxX = ความลึกตั้งฉาก: ' + r.maxX);
  r = sweep(m, 26.6, 53.1, 60);
  assert.equal(r.phase, 'success');
});

test('ปอดข้างที่แฟบ: ลึกขึ้นตามเคส ไม่ชนที่ 30.5 แต่ชนที่ 30.5 + recede', () => {
  const kase = {kind: 'effusion', side: 'R', collapsePct: 50, recedeMm: 12};
  const m = make({gain: 1, kase, side: 'R'});
  assert.equal(sweep(m, -10, 40).phase, 'success');          // เลย 30.5 มาแล้วแต่ยังไม่โดนปอด
  assert.equal(sweep(m, 40.1, 42.6).why, 'lung');            // 30.5 + 12 = 42.5
});

test('เจาะผิดข้าง (ข้างที่เคสไม่ได้ป่วย) = ล้มเหลวทันทีที่เข็มแตะผิว', () => {
  const m = make({kase: {kind: 'pneumothorax', side: 'L', collapsePct: 40, recedeMm: 9.6}, side: 'R'});
  const r = sweep(m, -10, 1);
  assert.equal(r.phase, 'failed'); assert.equal(r.why, 'side');
  assert.equal(make({kase: {kind: 'effusion', side: 'R', collapsePct: 40, recedeMm: 9.6}, side: 'R'}).feed(1).phase, 'inserted');   // ข้างถูก
});

test('ชนเมชปอดจริง (รังสี): เยื่อหุ้มอยู่หน้าผิวปอด 4 มม. แล้วชนที่ผิวปอด ไม่ใช่ระนาบ 26.5/30.5', () => {
  const m = make({gain: 1, base: 46});
  assert.equal(sweep(m, -10, 41.9).phase, 'inserted');       // ระนาบเดิมจะสำเร็จที่ 26.5 แล้ว แต่ผิวปอดจริงลึกกว่า
  assert.equal(sweep(m, 42, 45.9).phase, 'success');
  assert.equal(sweep(m, 46, 46.2).why, 'lung');
});

test('ปอดแฟบ (เมชของเคสลึกกว่า): เยื่อหุ้มคงเดิม ชนปอดลึกขึ้นตามที่แฟบ', () => {
  const m = make({gain: 1, base: 46, ray: 58, kase: {kind: 'effusion', side: 'R', collapsePct: 50, recedeMm: 12}});
  assert.equal(sweep(m, -10, 41.9).phase, 'inserted');
  assert.equal(sweep(m, 42, 57.9).phase, 'success');
  assert.equal(sweep(m, 58, 58.2).why, 'lung');
});

test('เข็มพลาดปอด (ยิงไม่ชน): ผ่านเยื่อหุ้มแบบระนาบแล้วไม่ชนปอดแม้ลึกเท่าใด', () => {
  const m = make({gain: 1, base: null});
  assert.equal(sweep(m, -10, 26.4).phase, 'inserted');
  assert.equal(sweep(m, 26.5, 44).phase, 'success');
});

test('ความเร็วใช้ระยะเข็มจริง ไม่คูณ gain และ ความลึกที่บันทึก = ตั้งฉากผิว', () => {
  const m = make({gain: 2});
  sweep(m, -10, 5, 0, 0.25);
  const r = m.run();
  assert.ok(Math.abs(r.maxX - 10) < 0.3, 'raw 5 mm × gain 2 = 10 mm: ' + r.maxX);
});

test('ถอยเข็มก่อนถึงเยื่อหุ้มปอด = จบรอบ (short) และสั่งบันทึกครั้งเดียว', () => {
  const m = make({gain: 1});
  sweep(m, -10, 10);
  const r = m.feed(-1);
  assert.equal(r.phase, 'failed'); assert.equal(r.why, 'short'); assert.equal(r.done, true);
  assert.equal(m.finished.length, 1);
  m.feed(5); assert.equal(m.finished.length, 1);     // จบแล้วไม่ประมวลผลต่อ
});
test('กระดูกเป็นของแข็ง: เข็มชนกระดูกที่ 12 มม. = พลาด (why=bone) และปลายเข็มลึกเกินกระดูกไม่ได้', () => {
  const m = make({gain: 1, bone: 12});
  let r = sweep(m, -10, 11.9);
  assert.equal(r.phase, 'inserted');
  r = sweep(m, 12, 12.2);
  assert.equal(r.phase, 'failed'); assert.equal(r.why, 'bone');
  assert.ok(r.maxX <= 12.0001);   // ถึงกระดูกแล้วไม่ลึกกว่านี้
});

test('ไม่มีกระดูกขวางแนวเข็ม: ผลเหมือนเดิม (ถึงเยื่อหุ้มปอดสำเร็จ)', () => {
  const m = make({gain: 1, bone: null});
  assert.equal(sweep(m, -10, 26.6).phase, 'success');
});

test('กระดูกอยู่ลึกกว่าเยื่อหุ้มปอด (หลังทะลุเยื่อ) ถ้าปลายถึงกระดูกก็พลาดเช่นกัน', () => {
  const m = make({gain: 1, bone: 40, base: null});
  assert.equal(sweep(m, -10, 30).phase, 'success');
  const r = sweep(m, 30.1, 40.1);
  assert.equal(r.phase, 'failed'); assert.equal(r.why, 'bone');
});

test('ผิวเป็นของแข็ง: เข็มชี้ออกนอกตัว (เอียง > 90°) แทงเข้าไม่ได้ และกระบอกถูกยกขึ้นจากผิว', () => {
  const m = make({gain: 1});
  const r = sweep(m, -10, 20, 100);
  assert.equal(r.phase, 'idle');
  m.sb.simPose = {yaw_deg: 0, pitch_deg: 80, depth_mm: 20, pleura_mm: 26.5, lung_mm: 30.5};
  const d = vm.runInContext('simDerive(simPose)', m.sb);
  assert.equal(d.blocked, true); assert.ok(d.lift > 0); assert.ok(d.x <= 0);
});
