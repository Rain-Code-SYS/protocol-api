// ทดสอบผ้าคลุมผู้ป่วย (static/patient_drape.js): ขอบบนต่ำกว่าจุดเจาะ ไม่ทะลุผิวหุ่น ค่าไม่เพี้ยน และไม่ถูกยิงรังสี
// รัน (จากโฟลเดอร์ protocol-api):  node --test
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const Anatomy = require(path.join(__dirname, '..', 'static', 'anatomy.js'));
const PatientDrape = require(path.join(__dirname, '..', 'static', 'patient_drape.js'));

const dir = path.join(__dirname, '..', 'static', 'anatomy');
const man = JSON.parse(fs.readFileSync(path.join(dir, 'anatomy.json'), 'utf8'));
const A = new Anatomy(man, fs.readFileSync(path.join(dir, 'anatomy.bin')));
const skin = A.meshData(man.meshes.find(m => m.group === 'skin')).positions;
const D = PatientDrape.build(skin, {backX: man.landmarks.backX});
const P = D.positions;

test('ตาข่ายผ้าครบและไม่มีค่า NaN/Infinity', () => {
  assert.equal(P.length, D.rows * D.cols * 3);
  assert.equal(D.indices.length, (D.rows - 1) * (D.cols - 1) * 6);
  for (const v of P) assert.ok(Number.isFinite(v));
  for (const i of D.indices) assert.ok(i < D.rows * D.cols);
});

test('ขอบบนที่เอวต่ำกว่าช่องซี่โครงที่เจาะได้ทุกจุด (ไม่บังจุดเจาะ)', () => {
  let zmax = -Infinity;
  for (let k = 2; k < P.length; k += 3) zmax = Math.max(zmax, P[k]);
  assert.ok(zmax <= PatientDrape.DEFAULTS.topZ + 1e-6);
  // ซี่โครงซี่ที่ 6 (ribBot) ด้านหน้า: z = ribZ0(5) - ribDrop(5) ต้องสูงกว่าขอบผ้าอย่างน้อย 10 ซม.
  const rib6Front = (0.278 - 0.023 * 5) - (0.02 + 0.011 * 5);
  assert.ok(rib6Front - zmax > 0.10, 'ขอบผ้า ' + zmax + ' ใกล้ซี่โครง ' + rib6Front);
  // ขอบล่างผ้าถึงเลยปลายเท้า
  let zmin = Infinity;
  for (let k = 2; k < P.length; k += 3) zmin = Math.min(zmin, P[k]);
  assert.ok(zmin <= man.env.footZ - 0.1);
});

test('ผ้าอยู่เหนือผิวหุ่นทุกจุดตั้งแต่เอวลงไป (ไม่ทะลุเข้าตัว)', () => {
  const top = (i, j) => { const k = (i * D.cols + D.sideN + j) * 3; return [P[k], P[k + 1], P[k + 2]]; };
  const hw = PatientDrape.DEFAULTS.halfWidth, span = D.endZ - D.topZ;
  let n = 0, pierce = 0;
  for (let k = 0; k < skin.length; k += 3) {
    const x = skin[k], y = skin[k + 1], z = skin[k + 2];
    if (z > D.topZ - 0.02 || z < D.endZ || Math.abs(y) > hw) continue;
    const i = Math.round((z - D.topZ) / span * (D.rows - 1)), j = Math.round((y + hw) / (2 * hw) * (D.topN - 1));
    n++; if (top(i, j)[0] < x - 0.0005) pierce++;
  }
  assert.ok(n > 5000);
  assert.equal(pierce, 0, 'ผิวหุ่นทะลุผ้า ' + pierce + ' จุด');
});

test('ผ้าไม่ทะลุเบาะเตียง: ส่วนบนเตียงสูงกว่าผิวเบาะ ส่วนที่ห้อยอยู่นอกขอบเตียง', () => {
  const backX = man.landmarks.backX, hw = PatientDrape.DEFAULTS.halfWidth;
  for (let i = 0; i < D.rows; i++) for (let j = 0; j < D.cols; j++) {
    const k = (i * D.cols + j) * 3, x = P[k], y = P[k + 1];
    if (j >= D.sideN && j < D.sideN + D.topN) assert.ok(x > backX, 'ผ้าบนเตียงต่ำกว่าผิวเบาะ');
    else if (x < backX) assert.ok(Math.abs(y) > hw, 'ผ้าที่ต่ำกว่าเบาะต้องอยู่นอกขอบเตียง');
  }
});

test('ผลลัพธ์ซ้ำได้เสมอ (ไม่ใช้สุ่ม) และ mesh() ไม่ให้รังสีจับผ้า', () => {
  const D2 = PatientDrape.build(skin, {backX: man.landmarks.backX});
  assert.deepEqual(Array.from(D2.positions.slice(0, 300)), Array.from(P.slice(0, 300)));
  const THREE = {
    BufferGeometry: class { setAttribute() {} setIndex() {} computeVertexNormals() {} },
    BufferAttribute: class {}, MeshPhongMaterial: class { constructor(o) { Object.assign(this, o); } }, DoubleSide: 2,
    Mesh: class { constructor(g, m) { this.geometry = g; this.material = m; } },
  };
  const me = PatientDrape.mesh(THREE, D);
  assert.equal(me.name, 'patient-drape');
  assert.equal(me.material.side, 2);
  assert.equal(me.raycast(), undefined);
});
