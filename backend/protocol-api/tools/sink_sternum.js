#!/usr/bin/env node
/* แก้โมเดลกระดูกอก (static/anatomy): กดกระดูกอก/ปลายลิ้นปี่ที่โผล่พ้นผิวหนังหรือบางกว่า 3 มม. ให้จมอยู่ใต้ผิว (เมชอื่นไม่แตะ)
 * รัน (จากโฟลเดอร์ protocol-api):  node tools/sink_sternum.js          # แก้ anatomy.bin + anatomy.json ในที่เดิม
 *                                  node tools/sink_sternum.js --check  # แค่รายงาน ไม่เขียนไฟล์ (exit 1 ถ้ายังโผล่)
 * ทำซ้ำได้ปลอดภัย (ใส่เครื่องหมาย "mods" ใน anatomy.json) | ถ้าสร้างโมเดลใหม่ด้วย tools/build_anatomy.py ต้องรันสคริปต์นี้ต่ออีกครั้ง
 * พิกัดผู้ป่วย (เมตร): x = หน้า(+), y = ซ้าย, z = บน  | วิธี: ยิงรังสีแกน +x จากจุดยอดกระดูกอกไปชนผิว ถ้าห่างผิวน้อยกว่า MARGIN ให้ลด x ลง */
const fs = require('fs'), path = require('path');
const dir = path.join(__dirname, '..', 'static', 'anatomy');
const Anatomy = require(path.join(__dirname, '..', 'static', 'anatomy.js'));
const MARK = 'sternum-sink-v1', MARGIN = 0.003;
const check = process.argv.includes('--check');
const man = JSON.parse(fs.readFileSync(path.join(dir, 'anatomy.json'), 'utf8'));
const raw = fs.readFileSync(path.join(dir, 'anatomy.bin'));
const A = new Anatomy(man, raw);
const sk = A.meshData(man.meshes.find(m => m.group === 'skin')), sp = sk.positions, si = sk.indices;
function skinX(y, z) {   // x สูงสุดของผิวที่จุด (y,z) | -9 = ไม่มีผิว
  let best = -9;
  for (let t = 0; t < si.length; t += 3) {
    const a = si[t] * 3, b = si[t + 1] * 3, c = si[t + 2] * 3;
    const y0 = sp[a + 1], z0 = sp[a + 2], y1 = sp[b + 1], z1 = sp[b + 2], y2 = sp[c + 1], z2 = sp[c + 2];
    if (Math.max(y0, y1, y2) < y || Math.min(y0, y1, y2) > y || Math.max(z0, z1, z2) < z || Math.min(z0, z1, z2) > z) continue;
    const dd = (y1 - y0) * (z2 - z0) - (y2 - y0) * (z1 - z0);
    if (Math.abs(dd) < 1e-14) continue;
    const u = ((y - y0) * (z2 - z0) - (y2 - y0) * (z - z0)) / dd, v = ((y1 - y0) * (z - z0) - (y - y0) * (z1 - z0)) / dd;
    if (u >= -1e-9 && v >= -1e-9 && u + v <= 1 + 1e-9) { const x = sp[a] + u * (sp[b] - sp[a]) + v * (sp[c] - sp[a]); if (x > best) best = x; }
  }
  return best;
}
let moved = 0, worst = 0;
const out = Buffer.from(raw);
for (const m of man.meshes.filter(q => q.group === 'sternum')) {
  const p = A.meshData(m).positions;
  for (let i = 0; i < p.length; i += 3) {
    const h = skinX(p[i + 1], p[i + 2]);
    if (h < -5 || h - p[i] >= MARGIN) continue;
    worst = Math.max(worst, p[i] - (h - MARGIN)); moved++;
    const q = Math.round(((h - MARGIN) - m.min[0]) / (m.max[0] - m.min[0]) * 65535);
    out.writeUInt16LE(Math.max(0, q), m.vOff + (i / 3) * 6);
  }
}
console.log('sternum vertices within ' + MARGIN * 1000 + ' mm of the skin (or through it):', moved, '| deepest push', (worst * 1000).toFixed(1), 'mm');
if (check) process.exit(moved && !(man.mods || []).includes(MARK) ? 1 : 0);
if ((man.mods || []).includes(MARK) || !moved) { console.log('nothing to do'); process.exit(0); }
fs.writeFileSync(path.join(dir, 'anatomy.bin'), out);
man.mods = [...new Set([...(man.mods || []), MARK])].sort();
fs.writeFileSync(path.join(dir, 'anatomy.json'), JSON.stringify(man));
console.log('written');
