// เทสต์ static/haptic_model.js (ตัวจริง ผ่าน require) เทียบกับ tests/haptic_vectors.json (สร้างจาก tissue_model.py) + ค่าคำนวณมือ
// รัน: node --test (จาก backend/protocol-api)   สร้างเวกเตอร์ใหม่: venv\Scripts\python.exe -m tests.gen_haptic_vectors
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const HapticModel = require('../static/haptic_model.js');

const vectors = JSON.parse(fs.readFileSync(path.join(__dirname, 'haptic_vectors.json'), 'utf8'));
const close = (a, b, tol = 1e-9) => Math.abs(a - b) <= tol * Math.max(1, Math.abs(b));
const closeArr = (a, b, tol = 1e-9) => a.length === b.length && a.every((v, i) => close(v, b[i], tol));

test('constants match the contract', () => {
  assert.equal(HapticModel.PULLEY_PD_MM, 19.01);
  assert.equal(HapticModel.ENC_CPR, 1600);
  assert.equal(HapticModel.LINEAR_CPR, 2400);
  assert.equal(HapticModel.L_OFFSET_M, 0.01);
  assert.equal(HapticModel.HAPTIC_X_P, 4.0);
  assert.equal(HapticModel.HAPTIC_X_TRANS, 12.0);
  assert.equal(HapticModel.HAPTIC_X_PLEURA, 25.0);
  assert.equal(HapticModel.HAPTIC_DELTA, 1.5);
  assert.deepEqual(HapticModel.DEFAULT_HOME, {Joint_YAW: 0.0, Joint_PITCH: 90.0, Linear_INS: -10.0});
  assert.equal(vectors.constants.PULLEY_PD_MM, HapticModel.PULLEY_PD_MM);
  assert.equal(vectors.constants.ENC_CPR, HapticModel.ENC_CPR);
  assert.equal(vectors.constants.LINEAR_CPR, HapticModel.LINEAR_CPR);
  assert.equal(HapticModel.SLIDER_ZERO_AT_FULL_INSERTION, undefined);
  assert.equal(new HapticModel().sliderFullCounts, undefined);
});

test('hand calc: Linear 2400 counts = pi*19.01 mm = 59.72 mm, 1731 counts = 43.08 mm, 400 yaw/pitch counts = 90 deg', () => {
  const L = HapticModel.LINEAR_CPR;
  assert.ok(Math.abs(HapticModel.linearMm(2400, 0, L) - 59.72) < 0.005);
  assert.ok(close(HapticModel.linearMm(2400, 0, L), Math.PI * 19.01));
  assert.ok(Math.abs(HapticModel.linearMm(1731, 0, L) - 43.08) < 0.01);
  assert.ok(close(HapticModel.jointValue('Joint_YAW', 400), 90.0));
  assert.ok(close(HapticModel.jointValue('Joint_PITCH', 400 + 100, 100), 90.0));       // offset หักก่อน
  assert.ok(close(HapticModel.jointValue('Joint_YAW', 400, 0, 1600, true), -90.0));    // invert
  assert.ok(close(HapticModel.linearMm(-402, 0, L), -402 * Math.PI * 19.01 / 2400));
  assert.ok(Math.abs(HapticModel.linearMm(-402, 0, L) + 10.0) < 0.004);
});

test('hand calc: home counts', () => {
  assert.equal(HapticModel.homeCounts('Linear_INS', -10, HapticModel.LINEAR_CPR), -402);
  assert.equal(HapticModel.homeCounts('Joint_PITCH', 90), 400);
  assert.equal(HapticModel.homeCounts('Joint_YAW', 0), 0);
  assert.equal(HapticModel.homeCounts('Joint_YAW', 180), 800);
  assert.equal(HapticModel.homeCounts('Linear_INS', 0), 0);
  assert.equal(HapticModel.offsetForZero(1000, -402, false), 1402);
  assert.equal(HapticModel.offsetForZero(1000, -402, true), 598);
  assert.equal(HapticModel.pyRound(0.5), 0);   // Python round(): ปัดครึ่งไปเลขคู่
  assert.equal(HapticModel.pyRound(1.5), 2);
  assert.equal(HapticModel.pyRound(-2.5), -2);
});

test('hand calc: transform of known points', () => {
  const h = Math.PI / 2;
  const near = (p, q) => assert.ok(closeArr(p.map(v => Math.abs(v) < 1e-12 ? 0 : v), q, 1e-9), JSON.stringify(p) + ' vs ' + JSON.stringify(q));
  near(HapticModel.getTransform([[0, 0, 1]], 0, h)[0], [1, 0, 0]);          // pitch 90: +z -> +x
  near(HapticModel.getTransform([[0, 0, 1]], h, h)[0], [0, 1, 0]);           // + yaw 90: +x -> +y
  near(HapticModel.getTransform([[0, 0, 1]], -h, h)[0], [0, -1, 0]);         // yaw -90 -> -y
  near(HapticModel.getTransform([[1, 0, 0]], 0, h)[0], [0, 0, -1]);          // pitch 90: +x -> -z
  near(HapticModel.getTransform([[0, 1, 0]], h, 0)[0], [-1, 0, 0]);          // yaw 90: +y -> -x
  near(HapticModel.needleTip(0, h, 0), [0.01, 0, 0]);                        // home-ish: tip = L_OFFSET along +x
  near(HapticModel.needleTip(-h, h, 30), [0, -0.04, 0]);                     // 10 mm + 30 mm toward -y
});

test('tissue zones come from the HAPTIC_* constants', () => {
  const m = new HapticModel();
  assert.ok(close(m.x_p, 0.004) && close(m.x_trans, 0.012) && close(m.x_pleura, 0.025));
  assert.ok(close(m.delta1, 0.0015) && close(m.delta2, 0.0015));
  assert.ok(close(m.x_lung, 0.0305));
  for (const code of [0, 1, 2]) { m.applyAge(code); assert.ok(close(m.x_p, 0.004)); }
});

test('lung zone is reachable within the real measured stroke (max depth ~33 mm, margin >= 2 mm)', () => {
  const m = new HapticModel();
  assert.ok(close(m.needle_stroke, 0.044));
  const strokeMm = 1727 * Math.PI * HapticModel.PULLEY_PD_MM / HapticModel.LINEAR_CPR;   // ~43.0 mm measured
  const maxReach = (strokeMm - m.free_before * 1000) / 1000;                              // ~33.0 mm
  assert.ok(Math.abs(maxReach - 0.033) < 0.0001);
  assert.ok(m.x_lung < maxReach);
  assert.ok(m.x_lung <= maxReach - 0.002);
  assert.ok(m.needle_stroke - m.free_before > m.x_lung);
});

test('default Linear home gives depth -10 mm, offset zero at hard stop gives x = 0 at skin', () => {
  const m = new HapticModel();
  m.applyEncoderConfig({
    Joint_YAW: {encoder_id: 'Enc_3', cpr: 1600, offset: 0, home_val: 0, invert: false},
    Joint_PITCH: {encoder_id: 'Enc_2', cpr: 1600, offset: 0, home_val: 90, invert: true},
    Linear_INS: {encoder_id: 'Enc_1', cpr: 2400, offset: 1402, home_val: -10, invert: false},
  });
  const p = m.pose(1000, -400, 0);   // (pitch invert) enc1 = raw 1000 -> net -402 -> -10 mm
  assert.ok(Math.abs(p.depth_mm + 10) < 0.004);
  assert.ok(close(p.pitch_deg, 90.0));
  assert.equal(m.pose(1402, -400, 0).depth_mm, 0);            // net 0 -> skin
});

test('default encoder mapping is yaw=Enc_3, pitch=Enc_2, linear=Enc_1 (INTENTIONALLY differs from the reference, which has yaw=Enc_2/pitch=Enc_3; measured on the real device)', () => {
  const m = new HapticModel();
  assert.deepEqual({yaw: m.axes.yaw.channel, pitch: m.axes.pitch.channel, linear: m.axes.linear.channel},
    {yaw: 'enc3', pitch: 'enc2', linear: 'enc1'});
  const j = m.jointValues(0, -400, 200);   // enc2 = pitch 90 deg (pitch invert), enc3 = yaw 45 deg
  assert.ok(close(j.pitch_deg, 90.0) && close(j.yaw_deg, 45.0));
  assert.ok(close(m.jointValues(2400, 0, 0).linear_mm, 59.72, 0.01));
});

test('Trig3 is off by default: state still computed, no command', () => {
  const m = new HapticModel();
  assert.equal(m.send_v, false);
  assert.equal(m.processEncoder(1000, 0, 0, 0), null);
  const touch = m.processEncoder(1010, 900, 0, 0);   // 900 counts = 22.4 mm deep
  assert.equal(touch, null);
  assert.ok(m.x_max > 0.02);
  m.setSendV(true);
  assert.equal(typeof m.processEncoder(1020, 600, 0, 0), 'string');
});

test('invalid configs rejected (old ppr/Slider_MOTOR shape included)', () => {
  const m = new HapticModel();
  assert.throws(() => m.applyEncoderConfig({}), /ขาดข้อต่อ/);
  assert.throws(() => m.applyEncoderConfig({
    Joint_YAW: {encoder_id: 'Enc_1', ppr: 2048, offset: 0}, Joint_PITCH: {encoder_id: 'Enc_2', ppr: 800, offset: 0},
    Slider_MOTOR: {encoder_id: 'Enc_3', ppr: 4096, offset: 0}}), /CPR/);
  assert.throws(() => m.applyEncoderConfig({
    Joint_YAW: {encoder_id: 'Enc_1', cpr: 1600}, Joint_PITCH: {encoder_id: 'Enc_1', cpr: 1600},
    Linear_INS: {encoder_id: 'Enc_3', cpr: 1600}}), /ซ้ำ/);
});

test('pyFloat floats match Python str()', () => {
  for (const [value, text] of vectors.floats) assert.equal(HapticModel.pyFloat(value), text);
});

test('kinematics vectors from Python', () => {
  const k = vectors.kinematics;
  for (const v of k.values) {
    assert.ok(close(HapticModel.jointValue(v.joint, v.raw, v.offset, v.cpr, v.invert), v.value), JSON.stringify(v));
    assert.ok(close(HapticModel.linearMm(v.raw, v.offset, v.cpr, v.invert), v.linear_mm), JSON.stringify(v));
  }
  for (const h of k.homes) assert.equal(HapticModel.homeCounts(h.joint, h.home_val, h.cpr), h.counts, JSON.stringify(h));
  for (const z of k.zeros) assert.equal(HapticModel.offsetForZero(z.raw, z.home_counts, z.invert), z.offset);
  for (const t of k.transforms) {
    const out = HapticModel.getTransform(t.points, t.yaw, t.pitch);
    t.out.forEach((p, i) => assert.ok(closeArr(out[i], p), JSON.stringify(t)));
  }
  for (const t of k.tips) assert.ok(closeArr(HapticModel.needleTip(t.yaw, t.pitch, t.linear_mm), t.tip), JSON.stringify(t));
});

for (const kase of vectors.cases) {
  test('model vectors: ' + kase.name, () => {
    const m = new HapticModel();
    let samples = 0;
    kase.steps.forEach((s, i) => {
      if (s.op === 'config') m.applyEncoderConfig(s.config);
      else if (s.op === 'send_v') m.setSendV(s.on);
      else if (s.op === 'age') m.applyAge(s.code);
      else if (s.op === 'reset') m.resetState();
      else {
        const cmd = m.processEncoder(s.ts, s.e[0], s.e[1], s.e[2], s.touch === null ? undefined : s.touch);
        assert.equal(cmd, s.cmd, 'cmd step ' + i);
        for (const key of Object.keys(s.step)) assert.ok(close(m.last_step[key], s.step[key]), key + ' step ' + i);
        const pose = m.pose(s.e[0], s.e[1], s.e[2]);
        for (const key of Object.keys(s.pose)) assert.ok(close(pose[key], s.pose[key]), key + ' step ' + i);
        assert.equal(m.lung_hit, s.lung, 'lung step ' + i);
        assert.ok(close(m.x_max, s.x_max), 'x_max step ' + i);
        samples++;
      }
    });
    assert.ok(samples > 300);
  });
}

// Lock: Linear differs from the reference (E38-S6-600 encoder, 600 PPR x4 = 2400 counts/rev); yaw/pitch stay 1600 (unverified)
test('default cpr is locked: Linear 2400, yaw/pitch 1600', () => {
  const m = new HapticModel();
  assert.deepEqual({yaw: m.axes.yaw.cpr, pitch: m.axes.pitch.cpr, linear: m.axes.linear.cpr}, {yaw: 1600, pitch: 1600, linear: 2400});
});

// Measured on the real device (inclinometer): Joint_PITCH (Enc_2) counts DEcrease when the arm bends down, so default invert = true.
// Yaw (confirmed CW rotation -> counts decrease, matches reference sign) and Linear stay false.
test('default invert flags: pitch true, yaw false, linear false (measured on device)', () => {
  const m = new HapticModel();
  assert.strictEqual(m.axes.pitch.invert, true);
  assert.strictEqual(m.axes.yaw.invert, false);
  assert.strictEqual(m.axes.linear.invert, false);
});

test('hand calc: pitch invert, raw -450 vs raw -1 span 449 counts = +101.0 deg (cpr 1600 kept)', () => {
  const m = new HapticModel();
  const a = m.axes.pitch;
  const lo = HapticModel.jointValue('Joint_PITCH', -450, a.offset, a.cpr, a.invert);
  const hi = HapticModel.jointValue('Joint_PITCH', -1, a.offset, a.cpr, a.invert);
  assert.ok(close(lo, 450 / 1600 * 360) && close(hi, 1 / 1600 * 360));
  assert.ok(close(lo - hi, 449 / 1600 * 360));   // = 101.025 deg; bending down (counts fall) INcreases pitch
  assert.ok(Math.abs(lo - hi - 101.0) < 0.03);
});
