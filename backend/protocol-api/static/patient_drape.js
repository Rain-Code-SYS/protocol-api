/*
 * PatientDrape: ผ้าคลุมผู้ป่วยตั้งแต่เอวลงไปถึงปลายเท้า (ผ้าปู/ผ้าห่มผืนเดียวแบบโรงพยาบาล)
 *
 * - build(positions, opts) เป็นข้อมูลล้วน (ไม่แตะ THREE) จึงทดสอบใน Node ได้: รับจุดยอดผิวหุ่น (เฟรมผู้ป่วย: x = ด้านหน้า,
 *   y = ซ้ายของผู้ป่วย, z = ศีรษะ) แล้วคืนตาราง (rows x cols) ของจุดผ้า
 * - รูปทรง: ผ้าวางบนผิวหุ่น (สูงตามผิวที่ปรับให้เรียบ + ช่องว่างเล็กน้อย) ขึงข้ามช่องว่างระหว่างขา/ข้างลำตัวแทนที่จะแนบทุกซอก
 *   ทิ้งตัวลงข้างเตียงเป็นริ้วพับ และปลายผ้าด้านเท้าเลยปลายเท้าแล้วตกลงไปด้านข้างเตียง ขอบบนที่เอวม้วนพับหนาเล็กน้อย
 * - ไม่ใช้ในการยิงรังสี/ชนกระดูก/เข็ม: เป็นภาพเท่านั้น (ขอบบนต้องต่ำกว่าช่องซี่โครงที่เจาะได้ทั้งหมด ดู topZ)
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.PatientDrape = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  const DEFAULTS = {
    topZ: -0.08,          // ขอบบน (เอว) ต่ำกว่าซี่โครงซี่ที่ 6 ด้านหน้า (z ~ +0.09) เสมอ
    endZ: -1.30,          // ปลายผ้าด้านเท้า (เลยปลายเท้า -1.17)
    halfWidth: 0.31,      // ครึ่งความกว้างเบาะเตียง
    padThickness: 0.09,
    hang: 0.24,           // ผ้าห้อยลงข้างเตียงต่ำกว่าผิวเบาะเท่าใด
    gap: 0.004,           // ผ้าลอยพ้นผิวหนังเท่านี้
    cell: 0.012,          // ขนาดช่องแผนที่ความสูง
    cols: 120, rows: 150, // ความละเอียดตาข่ายผ้า (ข้ามตัว x ตามความยาว)
    seed: 7,
  };

  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const smooth = (a, b, x) => { const t = clamp((x - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); };
  // สัญญาณรบกวนเชิงกำหนด (ไม่ใช้ Math.random ผลซ้ำได้เสมอ)
  const hash = (i, j, s) => { let h = (i * 374761393 + j * 668265263 + s * 2147483647) | 0; h = (h ^ (h >>> 13)) * 1274126177 | 0; return ((h ^ (h >>> 16)) >>> 0) / 4294967296; };
  function vnoise(u, v, s) {
    const i = Math.floor(u), j = Math.floor(v), fu = u - i, fv = v - j, a = smooth(0, 1, fu), b = smooth(0, 1, fv);
    const n = (x, y) => hash(x, y, s) * 2 - 1;
    return (n(i, j) * (1 - a) + n(i + 1, j) * a) * (1 - b) + (n(i, j + 1) * (1 - a) + n(i + 1, j + 1) * a) * b;
  }

  /** แผนที่ความสูงผิวหน้า h(y,z) (ค่า x สูงสุดของจุดยอดผิวในแต่ละช่อง) ในกรอบ y∈[-ymax,ymax], z∈[zmin,zmax] */
  function heightMap(pos, o) {
    const c = o.cell, ymax = o.halfWidth + 0.05, zmin = o.endZ, zmax = o.topZ + 0.1;
    const ny = Math.ceil(2 * ymax / c) + 1, nz = Math.ceil((zmax - zmin) / c) + 1;
    const H = new Float32Array(nz * ny).fill(-Infinity);
    for (let k = 0; k < pos.length; k += 3) {
      const y = pos[k + 1], z = pos[k + 2];
      if (z < zmin || z > zmax || Math.abs(y) > ymax) continue;
      const iy = Math.round((y + ymax) / c), iz = Math.round((z - zmin) / c), idx = iz * ny + iy;
      if (pos[k] > H[idx]) H[idx] = pos[k];
    }
    return {H, ny, nz, c, ymax, zmin, zmax};
  }

  /** เติมช่องว่าง (ไม่มีจุดยอด) ด้วยค่าเฉลี่ยเพื่อนบ้าน แล้ว max-filter ให้ผ้าขึงข้ามซอกแคบ และเกลี่ยให้เรียบ */
  function smoothMap(m, floorX, spread, blur) {
    const {ny, nz} = m;
    let H = Float32Array.from(m.H, v => (v === -Infinity ? NaN : v));
    for (let it = 0; it < 40; it++) {          // เติมช่องว่างจากรอบข้าง
      let left = 0; const N = Float32Array.from(H);
      for (let z = 0; z < nz; z++) for (let y = 0; y < ny; y++) {
        const i = z * ny + y; if (!Number.isNaN(H[i])) continue;
        let s = 0, n = 0;
        for (const [dz, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
          const zz = z + dz, yy = y + dy; if (zz < 0 || zz >= nz || yy < 0 || yy >= ny) continue;
          const v = H[zz * ny + yy]; if (!Number.isNaN(v)) { s += v; n++; }
        }
        if (n) N[i] = s / n; else left++;
      }
      H = N; if (!left) break;
    }
    for (let i = 0; i < H.length; i++) if (Number.isNaN(H[i])) H[i] = floorX;
    const pass = (src, r, fn) => {               // ตัวกรองแบบแยกแกน รัศมี r ช่อง
      const out = new Float32Array(src.length);
      for (let z = 0; z < nz; z++) for (let y = 0; y < ny; y++) {
        let acc = fn.init;
        for (let d = -r; d <= r; d++) { const yy = clamp(y + d, 0, ny - 1); acc = fn.step(acc, src[z * ny + yy]); }
        out[z * ny + y] = fn.done(acc, 2 * r + 1);
      }
      const out2 = new Float32Array(src.length);
      for (let z = 0; z < nz; z++) for (let y = 0; y < ny; y++) {
        let acc = fn.init;
        for (let d = -r; d <= r; d++) { const zz = clamp(z + d, 0, nz - 1); acc = fn.step(acc, out[zz * ny + y]); }
        out2[z * ny + y] = fn.done(acc, 2 * r + 1);
      }
      return out2;
    };
    const MAX = {init: -Infinity, step: (a, v) => Math.max(a, v), done: a => a};
    const AVG = {init: 0, step: (a, v) => a + v, done: (a, n) => a / n};
    H = pass(H, spread, MAX);                    // ผ้าขึงข้ามซอก (ช่องระหว่างขา/ข้างเอว)
    for (let k = 0; k < 3; k++) H = pass(H, blur, AVG);
    const near = pass(Float32Array.from(m.H, v => (v === -Infinity ? floorX : v)), 1, MAX);   // การเกลี่ยทำยอดผิวต่ำลง: ห้ามต่ำกว่าผิวจริงในช่องข้างเคียง
    for (let i = 0; i < H.length; i++) H[i] = Math.max(H[i], near[i]);
    return Object.assign({}, m, {H});
  }

  function sample(m, y, z) {                      // bilinear
    const fy = clamp((y + m.ymax) / m.c, 0, m.ny - 1.001), fz = clamp((z - m.zmin) / m.c, 0, m.nz - 1.001);
    const iy = Math.floor(fy), iz = Math.floor(fz), a = fy - iy, b = fz - iz, g = (zz, yy) => m.H[zz * m.ny + yy];
    return (g(iz, iy) * (1 - a) + g(iz, iy + 1) * a) * (1 - b) + (g(iz + 1, iy) * (1 - a) + g(iz + 1, iy + 1) * a) * b;
  }

  /**
   * pos: Float32Array/Array จุดยอดผิว [x,y,z,...]; opts: ดู DEFAULTS + backX (ระดับหลังผู้ป่วย = ผิวเบาะ)
   * คืน {rows, cols, positions: Float32Array(rows*cols*3), indices: Uint32Array, topZ, ...}
   * แถว i = ตามความยาวตัว (z จากขอบบนลงปลายเท้า); คอลัมน์ j = ข้ามตัว (ข้างซ้ายของเตียงห้อยลง → บนตัว → ข้างขวาห้อยลง)
   */
  function build(pos, opts) {
    const o = Object.assign({}, DEFAULTS, opts || {});
    const backX = o.backX === undefined ? -0.12 : o.backX;
    const padTopX = backX, padBottomX = backX - o.padThickness, hangX = padBottomX - o.hang;
    const raw = heightMap(pos, o);
    for (let i = 0; i < raw.H.length; i++) if (raw.H[i] === -Infinity) raw.H[i] = padTopX;   // ช่องว่าง = ระดับเบาะ
    const sm = smoothMap(raw, padTopX + 0.01, 3, 2);    // ขึงข้ามซอก ~3 ช่อง (ราว 4 ซม.) แล้วเกลี่ย
    const R = o.rows, Cn = o.cols, hw = o.halfWidth;
    const topN = Math.round(Cn * 0.62), sideN = Math.floor((Cn - topN) / 2);   // จำนวนคอลัมน์บนเตียง / ต่อข้างที่ห้อยลง
    const total = sideN * 2 + topN, P = new Float32Array(R * total * 3);
    const zTop = o.topZ, zEnd = o.endZ;
    const edgeX = padTopX + 0.012;                       // ผ้าบนเบาะที่ไม่มีตัวทับ: สูงจากผิวเบาะเล็กน้อย
    for (let i = 0; i < R; i++) {
      const z = zTop + (zEnd - zTop) * i / (R - 1);
      const tail = smooth(-1.17, zEnd, z);               // ปลายด้านเท้า: ผ้าเลยปลายเท้าแล้วลู่ลงมาที่ผิวเบาะ
      const dz = zTop - z;                               // 0 ที่ขอบบน แล้วเป็นลบเมื่อลงไปทางเท้า
      for (let j = 0; j < total; j++) {
        let y, x;
        if (j >= sideN && j < sideN + topN) {            // บนเตียง: จากขอบขวา (y ลบ) ไปซ้าย
          const f = (j - sideN) / (topN - 1);
          y = -hw + 2 * hw * f;
          x = Math.max(sample(sm, y, z) + o.gap, edgeX);
          // ริ้วพับ: คลื่นยาวตามตัว + ริ้วเล็ก; ส่วนที่ผ้าไม่แนบตัว (ขึงข้ามซอก) พับมากกว่า
          const free = clamp((x - sample(raw, y, z)) * 60, 0, 1);
          x += 0.0095 + 0.0035 * vnoise(y * 22, z * 6, o.seed) + 0.002 * vnoise(y * 55, z * 20, o.seed + 3) + free * 0.004 * vnoise(y * 14, z * 9, o.seed + 9);   // ริ้วเป็นบวกเสมอ (ไม่ลึกลงเข้าตัว)
          if (tail > 0) x = x * (1 - tail) + (edgeX + 0.003) * tail;
          x += 0.008 * (1 - smooth(0, 0.05, -dz)) * (0.6 + 0.4 * Math.sin(y * 40));   // ขอบบนม้วนพับหนาเล็กน้อย
        } else {                                         // ห้อยลงข้างเตียง: f=1 ที่ขอบเบาะ, f=0 ที่ชายผ้า
          const left = j >= sideN + topN, sgn = left ? 1 : -1;
          const f = left ? 1 - (j - sideN - topN + 1) / sideN : j / sideN;
          const hem = hangX + 0.035 * vnoise(z * 6, 2.5, o.seed + 2);   // ชายผ้าไม่เท่ากันทั้งแนว
          x = hem + (edgeX - hem) * f;
          const w = Math.pow(1 - f, 0.8);                                 // ร่องผ้าตก: ยิ่งต่ำยิ่งชัด ความถี่ผสมสองขนาด
          const folds = (vnoise(z * 8, 1.5, o.seed + 5) * 0.03 + vnoise(z * 19, 4.5, o.seed + 6) * 0.012 + vnoise(z * 41, 7.5, o.seed + 8) * 0.004) * w;
          y = sgn * (hw + 0.004 + 0.02 * (1 - f)) + sgn * folds;
          x += 0.01 * vnoise(z * 15, f * 4, o.seed + 11) * w;
          if (tail > 0) x = x * (1 - tail) + Math.min(x, edgeX) * tail;
        }
        const idx = (i * total + j) * 3;
        P[idx] = x; P[idx + 1] = y; P[idx + 2] = z;
      }
    }
    const idxs = [];
    for (let i = 0; i < R - 1; i++) for (let j = 0; j < total - 1; j++) {
      const a = i * total + j, b = a + 1, c = a + total, d = c + 1;
      idxs.push(a, c, b, b, c, d);
    }
    return {rows: R, cols: total, sideN, topN, positions: P, indices: Uint32Array.from(idxs), topZ: zTop, endZ: zEnd, surface: sm};
  }

  /** ผ้า THREE.Mesh (ภาพเท่านั้น ไม่ถูกยิงรังสี): mat = วัสดุที่ส่งเข้ามา (ไม่ใส่ = ผ้าฟ้าอ่อนด้าน) */
  function mesh(THREE, data, mat) {
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(data.positions, 3));
    g.setIndex(new THREE.BufferAttribute(data.indices, 1));
    g.computeVertexNormals();
    const m = mat || new THREE.MeshPhongMaterial({color: 0x8fc3d6, shininess: 4, specular: 0x222222, side: THREE.DoubleSide});
    const me = new THREE.Mesh(g, m);
    me.name = 'patient-drape';
    me.raycast = function () {};                         // ไม่ให้เมาส์/รังสีจับผ้า
    return me;
  }

  return {build, mesh, DEFAULTS};
});
