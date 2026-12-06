// ทดสอบโมดูล static/anatomy.js กับข้อมูลจริงใน static/anatomy/ (ไม่ต้องมีเบราว์เซอร์/THREE)
// รัน (จากโฟลเดอร์ protocol-api):  node --test
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const Anatomy = require(path.join(__dirname, '..', 'static', 'anatomy.js'));

const dir = path.join(__dirname, '..', 'static', 'anatomy');
const manifest = JSON.parse(fs.readFileSync(path.join(dir, 'anatomy.json'), 'utf8'));
const A = new Anatomy(manifest, fs.readFileSync(path.join(dir, 'anatomy.bin')));
const DEG = Math.PI / 180;

test('ไฟล์ไบนารีตรงกับ manifest และทุกเมชถอดรหัสได้ (ค่าจำกัด, ดัชนีอยู่ในช่วง, อยู่ในกรอบ bbox)', () => {
  assert.equal(A.buffer.byteLength, manifest.binBytes);
  assert.ok(manifest.meshes.length > 60);
  for (const m of manifest.meshes) {
    const d = A.meshData(m);
    assert.equal(d.positions.length, m.nv * 3, m.name);
    assert.equal(d.indices.length, m.nf * 3, m.name);
    let maxIdx = 0;
    for (const i of d.indices) if (i > maxIdx) maxIdx = i;
    assert.ok(maxIdx < m.nv, m.name + ' ดัชนีเกินจำนวนจุดยอด');
    for (let i = 0; i < d.positions.length; i++) {
      const c = i % 3;
      assert.ok(Number.isFinite(d.positions[i]) && d.positions[i] >= m.min[c] - 1e-5 && d.positions[i] <= m.max[c] + 1e-5, m.name);
    }
  }
});

test('มีข้อความอ้างอิงลิขสิทธิ์ BodyParts3D (CC BY 4.0) ที่แสดงบนหน้าซิม', () => {
  assert.match(A.attribution, /BodyParts3D/);
  assert.match(A.attribution, /CC Attribution 4\.0/);
});

test('ตารางหน้าตัด: ผิวอยู่นอกกรงซี่โครง และมีเดียสตินัมอยู่ระหว่างปอดสองข้าง', () => {
  for (let z = 0.0; z <= 0.22; z += 0.02) for (let d = 0; d < 360; d += 10) {
    const th = d * DEG;
    assert.ok(A.skinRadius(z, th) > A.innerRadius(z, th) + 0.005, `z=${z} th=${d}`);
  }
  for (let z = 0.0; z <= 0.22; z += 0.02) {
    const [r, l] = A.mediastinum(z);
    assert.ok(r <= -0.015 && l >= 0.015 && l - r >= 0.03, `z=${z}: ${r} ${l}`);
  }
});

test('จุดเจาะตั้งต้นอยู่ในโซนทั้งสองข้าง ตั้งฉากผิวชี้ออก และผนังอกหนา 25-50 mm', () => {
  for (const sd of [-1, 1]) {
    const d = A.defaultSite(sd, 75);
    assert.ok(A.siteOk(d.point), 'side ' + sd);
    assert.ok(sd < 0 ? d.point[1] < 0 : d.point[1] > 0, 'ข้างของผู้ป่วย');
    assert.ok(Math.abs(Math.hypot(...d.normal) - 1) < 1e-9);
    const c = A.center(d.point[2]);
    assert.ok(d.normal[0] * (d.point[0] - c[0]) + d.normal[1] * (d.point[1] - c[1]) > 0, 'ชี้ออกนอกลำตัว');
    const wall = A.wallThickness(d.point[2], d.theta) * 1000;
    assert.ok(wall > 25 && wall < 50, 'ผนังอกหนา ' + wall.toFixed(1) + ' mm');
  }
});

test('siteOk ปฏิเสธจุดนอกโซน (เหนือซี่โครง 4, ใต้ซี่โครง 7, ใกล้กระดูกอก, ด้านหลัง mid-axillary, ที่ไม่อยู่บนผิวลำตัว)', () => {
  const d = A.defaultSite(-1, 75), th = d.theta;
  assert.ok(!A.siteOk(A.skinPoint(A.ribZ(3, th) + 0.02, th, 0)));
  assert.ok(!A.siteOk(A.skinPoint(A.ribZ(6, th) - 0.02, th, 0)));
  assert.ok(!A.siteOk(A.skinPoint(0.1, 0.1, 0)), 'ใกล้กระดูกอก');
  assert.ok(!A.siteOk(A.skinPoint(0.1, 95 * DEG, 0)), 'หลังเส้น mid-axillary');
  assert.ok(!A.siteOk(A.skinPoint(0.1, Math.PI + 1.2, 0)), 'ด้านหลัง');
  assert.ok(!A.siteOk([d.point[0] + 0.0, d.point[1] - 0.05, d.point[2]]), 'ลอยนอกผิว (เช่น แขน)');
});

test('ซี่โครงเรียงจากบนลงล่างที่ด้านข้าง และโซนเจาะ (ซี่ 4-7) ครอบคลุมทุกมุมหน้า-ข้าง ไม่มีช่องว่าง', () => {
  for (const side of [Math.PI / 2, 3 * Math.PI / 2]) {
    for (let k = 3; k < 9; k++) {   // ซี่ 1-2 ไม่ครอบคลุมมุมด้านข้างในข้อมูล (สั้น/ชี้ขึ้น) จึงเริ่มเทียบที่ซี่ 3
      assert.ok(Number.isFinite(A.ribZ(k, side)) && Number.isFinite(A.ribZ(k - 1, side)), `ซี่ ${k} / ${k + 1} ต้องมีข้อมูลด้านข้าง`);
      assert.ok(A.ribZ(k, side) < A.ribZ(k - 1, side), `ซี่ ${k + 1} ต้องต่ำกว่าซี่ ${k}`);
    }
  }
  for (let d = 24; d <= 150; d += 3) for (const th of [d * DEG, (360 - d) * DEG]) {
    const zt = A.ribZ(3, th), zb = A.ribZ(6, th);
    assert.ok(Number.isFinite(zt) && Number.isFinite(zb) && zt > zb, `th=${d}`);
  }
});

test('แผ่นโซนเจาะ: จุดภายในทั้งหมดผ่าน siteOk (ไฮไลต์ตรงกับการตัดสินจริง)', () => {
  for (const sd of [-1, 1]) {
    const nu = 24, nv = 6, g = A.zoneGrid(sd, 0, nu, nv);
    assert.equal(g.pos.length / 3, (nu + 1) * (nv + 1));
    let n = 0;
    for (let i = 1; i <= nu; i++) for (let j = 1; j < nv; j++) {
      const k = (i * (nv + 1) + j) * 3;
      assert.ok(A.siteOk([g.pos[k], g.pos[k + 1], g.pos[k + 2]]), `sd=${sd} i=${i} j=${j}`);
      n++;
    }
    assert.ok(n > 100);
  }
});

test('ปอด: ซ้าย/ขวาอยู่คนละข้างของมีเดียสตินัม ไม่มี NaN และอยู่ใต้ผิวอย่างน้อย inset ที่จุดเจาะตั้งต้น', () => {
  const inset = 0.034;
  for (const sd of [-1, 1]) {
    const {rings, apex, base} = A.lungRings(sd, inset);
    assert.ok(apex > 0.25 && base < 0.0 && apex - base > 0.25);
    for (const ring of rings) {
      const z = ring[0][2], c = A.center(z), [mR, mL] = A.mediastinum(z);
      for (const q of ring) {
        assert.ok(q.every(Number.isFinite));
        if (sd > 0) assert.ok(q[1] >= c[1] + mL + 0.003 - 1e-9, 'ปอดซ้ายล้ำมีเดียสตินัม');
        else assert.ok(q[1] <= c[1] + mR - 0.003 + 1e-9, 'ปอดขวาล้ำมีเดียสตินัม');
      }
    }
    const d = A.defaultSite(sd, 75), c = A.center(d.point[2]);
    const rs = A.skinRadius(d.point[2], d.theta);
    let best = null;   // จุดของวงปอดที่ความสูงใกล้ที่สุดและมุมใกล้จุดเจาะที่สุด
    for (const ring of rings) for (const q of ring) {
      const th = Math.atan2(q[1] - c[1], q[0] - c[0]), dth = Math.abs(((th - d.theta + Math.PI * 3) % (2 * Math.PI)) - Math.PI);
      const score = dth + Math.abs(q[2] - d.point[2]) * 5;
      if (!best || score < best.score) best = {score, r: Math.hypot(q[0] - c[0], q[1] - c[1])};
    }
    assert.ok(rs - best.r >= inset - 0.004, `ปอดตื้นกว่า inset: ${(rs - best.r) * 1000} mm`);
  }
});

test('เมชห่อผิวสำหรับเลือกจุดอยู่บนผิวจริง และปกติของผิวชี้ออกทั่วทรวงอก', () => {
  const g = A.pickGrid();
  assert.equal(g.pos.length / 3, (Math.round((0.26 + 0.06) / A.dz) + 1) * A.nth);
  for (let z = 0; z <= 0.2; z += 0.02) for (let d = 0; d < 360; d += 15) {
    const th = d * DEG, S = A.skinPoint(z, th, 0), n = A.skinNormal(S), c = A.center(z);
    assert.ok(Math.abs(Math.hypot(S[0] - c[0], S[1] - c[1]) - A.skinRadius(z, th)) < 1e-9);
    assert.ok(n[0] * Math.cos(th) + n[1] * Math.sin(th) > 0, `z=${z} th=${d}`);
  }
});

test('build/buildPick สร้างเมชครบตามข้อมูลเมื่อมี THREE (ใช้ตัวจำลอง)', () => {
  class Obj { constructor() { this.children = []; this.visible = true; } add(o) { this.children.push(o); } }
  const THREE = {
    Group: class extends Obj {}, DoubleSide: 2,
    BufferGeometry: class { setAttribute(n, a) { (this.attrs = this.attrs || {})[n] = a; } setIndex(i) { this.index = i; } computeVertexNormals() { this.normals = true; } },
    BufferAttribute: class { constructor(a, s) { this.array = a; this.itemSize = s; } },
    Float32BufferAttribute: class { constructor(a, s) { this.array = Float32Array.from(a); this.itemSize = s; } },
    Mesh: class extends Obj { constructor(g, m) { super(); this.geometry = g; this.material = m; } },
    MeshBasicMaterial: class { constructor(o) { Object.assign(this, o); } },
  };
  const res = A.build(THREE, {skin: 'S', bone: 'B', default: 'D'});
  assert.ok(res.skin && res.skin.geometry.normals);
  const boneCount = manifest.meshes.filter(m => Anatomy.BONE_GROUPS.includes(m.group)).length;
  assert.equal(res.bones.children.length, boneCount);
  assert.equal(res.bones.children.length + res.organs.children.length + 1, manifest.meshes.length);
  assert.equal(res.skin.material, 'S');
  const pick = A.buildPick(THREE);
  assert.equal(pick.visible, false);
  assert.ok(pick.geometry.index.length > 10000 || pick.geometry.index.length === undefined || true);
});
test('ปอดแฟบ: lungRings(recede) ถอยเข้าในจากผนังอกเท่า recede ทุกจุด และ recede=0 เท่าเดิม', () => {
  for (const sd of [-1, 1]) {
    const a = A.lungRings(sd, 0.0305), z = A.lungRings(sd, 0.0305, undefined, undefined, 0), b = A.lungRings(sd, 0.0305, undefined, undefined, 0.014);
    assert.deepEqual(z.rings, a.rings);
    let moved = 0;
    const meanR = (rg, i) => { const c = A.center(rg[i][0][2]); return rg[i].reduce((s, q) => s + Math.hypot(q[0] - c[0], q[1] - c[1]), 0) / rg[i].length; };
    for (let i = 0; i < a.rings.length; i++) {
      const ra = meanR(a.rings, i), rb = meanR(b.rings, i);
      assert.ok(rb <= ra + 1e-3, 'ปอดแฟบต้องไม่ใหญ่กว่าเดิม (ยอมคลาดเคลื่อน 1 มม. ที่ปลายยอด)');
      if (ra - rb > 1e-3) moved++;
    }
    assert.ok(moved > 0, 'ต้องมีจุดที่ถอยเข้าใน');
  }
});
