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
  assert.equal(D.layer, D.rows * D.cols);
  assert.equal(P.length, 2 * D.layer * 3);   // ชั้นบน + ชั้นล่าง (ผ้ามีความหนา)
  assert.equal(D.uvs.length, 2 * D.layer * 2);
  for (const v of P) assert.ok(Number.isFinite(v));
  for (const i of D.indices) assert.ok(i < 2 * D.layer);
});

test('ขอบบนที่เอวต่ำกว่าช่องซี่โครงที่เจาะได้ทุกจุด (ไม่บังจุดเจาะ)', () => {
  let zmax = -Infinity;
  for (let k = 2; k < P.length; k += 3) zmax = Math.max(zmax, P[k]);
  assert.ok(zmax <= PatientDrape.DEFAULTS.topZ + 0.012);
    // ซี่โครงซี่ที่ 6 (ribBot) ด้านหน้า: z = ribZ0(5) - ribDrop(5) ต้องสูงกว่าขอบผ้าอย่างน้อย 10 ซม.
  const rib6Front = (0.278 - 0.023 * 5) - (0.02 + 0.011 * 5);
  assert.ok(rib6Front - zmax > 0.10, 'ขอบผ้า ' + zmax + ' ใกล้ซี่โครง ' + rib6Front);
  // ขอบล่างผ้าถึงเลยปลายเท้า
  let zmin = Infinity;
  for (let k = 2; k < P.length; k += 3) zmin = Math.min(zmin, P[k]);
  assert.ok(zmin <= man.env.footZ - 0.1);
});

test('ผ้าทั้งสองชั้นอยู่เหนือผิวหุ่นตั้งแต่เอวลงไป (ไม่ทะลุเข้าตัว) และหนาไม่ใช่กระดาษ', () => {
  const span = D.endZ - D.topZ;
  let n = 0, pierce = 0, thin = 0, cells = 0;
  for (let k = 0; k < skin.length; k += 3) {
    const x = skin[k], y = skin[k + 1], z = skin[k + 2];
    if (z > D.topZ - 0.02 || z < D.endZ) continue;
    const i = Math.round((z - D.topZ) / span * (D.rows - 1)), W = D.halfW[i];
    if (Math.abs(y) > W - 0.01) continue;
    if (z < -0.05 && z > -0.54 && Math.abs(y) > PatientDrape.torsoEdge(z) + 0.02) continue;   // แขน: ตรวจแยกในเทสต์ถัดไป
    const j = Math.round((y + W) / (2 * W) * (D.topN - 1)), idx = i * D.cols + D.sideN + j;
    n++;
    if (P[idx * 3] < x - 0.0005 || P[(D.layer + idx) * 3] < x - 0.0005) pierce++;
  }
  for (let idx = 0; idx < D.layer; idx++) { cells++; if (Math.hypot(P[idx * 3] - P[(D.layer + idx) * 3], P[idx * 3 + 1] - P[(D.layer + idx) * 3 + 1], P[idx * 3 + 2] - P[(D.layer + idx) * 3 + 2]) < 0.0035) thin++; }
  assert.ok(n > 3000);
  assert.equal(pierce, 0, 'ผิวหุ่นทะลุผ้า ' + pierce + ' จุด');
  assert.equal(thin, 0, 'ผ้าบางกว่า 3.5 มม. ' + thin + '/' + cells + ' จุด');
});

test('ไม่คลุมมือ/แขน: ยอดแขนพ้นผ้าอย่างน้อย 1 ซม. (เฉลี่ยทุกบล็อก ~2.5 ซม. ของแขน; แขนวางบนผ้า)', () => {
  const span = D.endZ - D.topZ, bins = new Map();
  for (let k = 0; k < skin.length; k += 3) {
    const x = skin[k], y = skin[k + 1], z = skin[k + 2];
    if (!(z < -0.05 && z > -0.54 && Math.abs(y) > PatientDrape.torsoEdge(z) + 0.02) || Math.abs(y) > 0.3) continue;
    const i = Math.round((z - D.topZ) / span * (D.rows - 1)), W = D.halfW[i];
    const j = Math.round((y + W) / (2 * W) * (D.topN - 1)), key = Math.round(i / 4) * 1000 + Math.round(j / 4);
    const b = bins.get(key) || {top: -Infinity, sum: 0, n: 0, cols: new Set()};
    b.top = Math.max(b.top, x);
    for (let di = -2; di <= 2; di++) for (let dj = -2; dj <= 2; dj++) { const col = (i + di) * D.cols + D.sideN + j + dj; if (!b.cols.has(col)) { b.cols.add(col); b.sum += P[col * 3]; b.n++; } }
    bins.set(key, b);
  }
  assert.ok(bins.size > 30);
  let bad = 0;
  for (const b of bins.values()) if (b.sum / b.n > b.top - 0.01) bad++;
  assert.ok(bad <= 1, 'ผ้าคลุมยอดแขน ' + bad + ' บล็อก');   // ปลายนิ้ว/ขอบแขนบางมาก อนุโลม 1 บล็อก
});

test('ผ้าไม่ทะลุเบาะเตียง: ส่วนบนเตียงสูงกว่าผิวเบาะ ส่วนที่ห้อยอยู่นอกขอบเตียง', () => {
  const backX = man.landmarks.backX, hw = PatientDrape.DEFAULTS.halfWidth;
  for (let i = 0; i < D.rows; i++) for (let j = 0; j < D.cols; j++) {
    const k = (i * D.cols + j) * 3, x = P[k], y = P[k + 1];
    if (j >= D.sideN && j < D.sideN + D.topN) assert.ok(x > backX, 'ผ้าบนเตียงต่ำกว่าผิวเบาะ');
    else if (x < backX - 0.001) assert.ok(Math.abs(y) > hw, 'ผ้าที่ต่ำกว่าเบาะต้องอยู่นอกขอบเตียง ' + y);
  }
});

test('ผลลัพธ์ซ้ำได้เสมอ (ไม่ใช้สุ่ม) และ mesh() ไม่ให้รังสีจับผ้า', () => {
  const D2 = PatientDrape.build(skin, {backX: man.landmarks.backX});
  assert.deepEqual(Array.from(D2.positions.slice(0, 300)), Array.from(P.slice(0, 300)));
  const THREE = {
    BufferGeometry: class { setAttribute() {} setIndex() {} computeVertexNormals() {} },
    BufferAttribute: class {}, CanvasTexture: class {}, RepeatWrapping: 1000, MeshPhongMaterial: class { constructor(o) { Object.assign(this, o); } }, DoubleSide: 2,
    Mesh: class { constructor(g, m) { this.geometry = g; this.material = m; } },
  };
  const me = PatientDrape.mesh(THREE, D);
  assert.equal(me.name, 'patient-drape');
  assert.equal(me.material.side, 2);
  assert.equal(me.raycast(), undefined);
});
