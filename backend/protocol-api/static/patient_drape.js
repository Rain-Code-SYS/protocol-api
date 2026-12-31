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
    endZ: -1.42,          // ปลายผ้าด้านเท้า (เลยปลายเท้า -1.17)
    halfWidth: 0.31,      // ครึ่งความกว้างเบาะเตียง
    padThickness: 0.09,
    hang: 0.24,           // ผ้าห้อยลงข้างเตียงต่ำกว่าผิวเบาะเท่าใด
    rimSink: 0.007,          // ขอบเอวกดลงต่ำกว่าระดับปกติเท่านี้ (ผ้าแตะผิว)
    gap: 0.0035,           // ผ้าลอยพ้นผิวหนังเท่านี้ (ผ้าหนา ~8 มม. ชั้นล่างยังพ้นผิวอีก 4 มม.)
    thick: 0.003,         // ความหนาผ้า (ชั้นบน-ล่าง) หนาขึ้นที่ขอบพับ
    cell: 0.012,          // ขนาดช่องแผนที่ความสูง
    cols: 120, rows: 150, // ความละเอียดตาข่ายผ้า (ข้ามตัว x ตามความยาว)
    slope: 1.6,           // ความชันที่ผ้าตกลงจากจุดสูง (สูง/ระยะ)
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

  // ขอบด้านข้างของลำตัว/สะโพก (|y|) ที่ระดับ z: ถัดออกไปเป็นแขนที่วางข้างตัว (วัดจากผิวหุ่น: แขนเริ่มที่ ~ +4 ซม.)
  const TORSO_EDGE = [[0.05, 0.18], [-0.05, 0.16], [-0.10, 0.14], [-0.15, 0.15], [-0.20, 0.16], [-0.30, 0.17], [-0.54, 0.17], [-0.75, 0.19]];
  function torsoEdge(z) {
    const T = TORSO_EDGE; if (z >= T[0][0]) return T[0][1]; if (z <= T[T.length - 1][0]) return T[T.length - 1][1];
    for (let i = 1; i < T.length; i++) if (z >= T[i][0]) { const t = (z - T[i][0]) / (T[i - 1][0] - T[i][0]); return T[i][1] + (T[i - 1][1] - T[i][1]) * t; }
    return T[0][1];
  }

  /** แผนที่ความสูงผิวหน้า h(y,z) (ค่า x สูงสุดของจุดยอดผิวในแต่ละช่อง) ในกรอบ y∈[-ymax,ymax], z∈[zmin,zmax] */
  function heightMap(pos, o) {
    const c = o.cell, ymax = o.halfWidth + 0.05, zmin = o.endZ, zmax = o.topZ + 0.1;
    const ny = Math.ceil(2 * ymax / c) + 1, nz = Math.ceil((zmax - zmin) / c) + 1;
    const H = new Float32Array(nz * ny).fill(-Infinity), arm = new Float32Array(nz * ny).fill(Infinity), zone = new Uint8Array(nz * ny);
    const inArm = (y, z) => z < 0.02 && z > -0.75 && Math.abs(y) > torsoEdge(z) + 0.02;   // แขน/มือที่วางข้างตัว: ไม่คลุม
    for (let iz = 0; iz < nz; iz++) for (let iy = 0; iy < ny; iy++) if (inArm(iy * c - ymax, zmin + iz * c)) zone[iz * ny + iy] = 1;
    for (let k = 0; k < pos.length; k += 3) {
      const y = pos[k + 1], z = pos[k + 2];
      if (z < zmin || z > zmax || Math.abs(y) > ymax) continue;
      const iy = Math.round((y + ymax) / c), iz = Math.round((z - zmin) / c), idx = iz * ny + iy;
      if (inArm(y, z)) { if (pos[k] < arm[idx]) arm[idx] = pos[k]; continue; }   // arm = ผิวด้านล่างสุดของแขนในช่อง
      if (pos[k] > H[idx]) H[idx] = pos[k];
    }
    return {H, arm, zone, ny, nz, c, ymax, zmin, zmax};
  }

  /** เติมช่องว่าง (ไม่มีจุดยอด) ด้วยค่าเฉลี่ยเพื่อนบ้าน แล้ว max-filter ให้ผ้าขึงข้ามซอกแคบ และเกลี่ยให้เรียบ */
  function smoothMap(m, floorX, spread, blur, slope, steepSide) {
    const {ny, nz} = m;
    let H = Float32Array.from(m.H, (v, i) => (m.zone[i] ? floorX : v === -Infinity ? NaN : v));   // ช่องแขน = ระดับเบาะ (ไม่เติมจากลำตัว)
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
    const fill = pass(H, 1, {init: -Infinity, step: (a, v) => Math.max(a, v), done: a => a});                       // ผิวหุ่นจริง (เติมช่องแล้ว): ผ้าห้ามต่ำกว่านี้ และไม่สูงกว่ามาก
    const MAX = {init: -Infinity, step: (a, v) => Math.max(a, v), done: a => a};
    const AVG = {init: 0, step: (a, v) => a + v, done: (a, n) => a / n};
    const MIN = {init: Infinity, step: (a, v) => Math.min(a, v), done: a => a};
    const armD = pass(m.arm, 1, MIN);                      // ผิวล่างสุดของแขน (ขยาย 1 ช่อง: ไม่ใช่จุดยอดห่าง ๆ จึงไม่เป็นฟันหวี)
    const under = i => armD[i] !== Infinity && (m.zone[i] || m.arm[i] !== Infinity);
    // แขนลอยเหนือเตียง: ผ้าตกลงข้างลำตัวใต้แขน ห้ามสูงเกินผิวล่างของแขน (ไม่กินแขน ไม่คลุมแขน)
    const cap = () => { for (let i = 0; i < H.length; i++) if (under(i)) H[i] = Math.min(H[i], armD[i] - 0.03); };
    // ผ้าตกลงตามแรงโน้มถ่วง = ขยายผิวด้วย "กรวย" ลาดชัน slope (สูง/ระยะ): ผ้าถูกค้ำที่จุดสูง แล้วลาดลงรอบข้างและขึงข้ามซอกแคบ
    // ช่วงสะโพก-เอว (แขนอยู่ข้างตัว) ผ้าตกตั้งชันตามข้างลำตัวลงถึงเตียง เหมือนผ้าคลุมตัวจริง ส่วนช่วงขาลาดนุ่มตามค่า slope
    const sr = Float32Array.from({length: nz}, (_, iz) => { const z = m.zmin + iz * m.c; return (slope + (slope * 4 - slope) * (1 - smooth(-0.7, -0.82, z))) * (1 + 1.5 * smooth(-0.85, -1.0, z)); });   // ปลายเท้า: ส่วนที่ไม่ได้คลุมเท้าผ้าตกลงตรง ๆ ไม่เป็นเนินเขา
    const srY = Float32Array.from({length: nz}, (_, iz) => { const z = m.zmin + iz * m.c; return (slope + (slope * 4 - slope) * (1 - smooth(-0.7, -0.82, z))) * (1 + 1.5 * smooth(-0.85, -1.0, z)); });   // ด้านข้างตกชัน: ที่เท้าชันขึ้นอีก ไม่ให้ผ้าพองไปถึงขอบเตียง
    const relax = (z, y, i, dz, dy, k) => { const zz = z + dz, yy = y + dy; if (zz < 0 || zz >= nz || yy < 0 || yy >= ny) return; const sl = !steepSide ? sr[z] : dz === 0 ? srY[z] : dy === 0 ? sr[z] : 0.5 * (srY[z] + sr[z]); const v = H[zz * ny + yy] - k * m.c * sl; if (v > H[i]) H[i] = v; };
    const R2 = Math.SQRT2;
    for (let rep = 0; rep < 2; rep++) {
      for (let z = 0; z < nz; z++) for (let y = 0; y < ny; y++) { const i = z * ny + y; relax(z, y, i, -1, 0, 1); relax(z, y, i, 0, -1, 1); relax(z, y, i, -1, -1, R2); relax(z, y, i, -1, 1, R2); }
      for (let z = nz - 1; z >= 0; z--) for (let y = ny - 1; y >= 0; y--) { const i = z * ny + y; relax(z, y, i, 1, 0, 1); relax(z, y, i, 0, 1, 1); relax(z, y, i, 1, 1, R2); relax(z, y, i, 1, -1, R2); }
    }
    cap();
    // ผ้าจริงเรียบกว่าผิวหุ่นมาก: เกลี่ยแรง ๆ ให้เป็นผืนนุ่ม แล้วยกกลับเฉพาะเท่าที่จำเป็นให้พ้นผิวจริง (ยกด้วยพื้นผิว "ส่วนขาด" ที่เกลี่ยแล้ว ไม่ใช่ตามยอดแหลมทีละช่อง)
    const target = Float32Array.from(H);
    let B = H; for (let k = 0; k < blur; k++) B = pass(B, 1, AVG);
    const rawF = Float32Array.from(m.H, (v, i) => (v === -Infinity || m.zone[i] ? -Infinity : v));
    const deficit = new Float32Array(H.length); for (let i = 0; i < H.length; i++) deficit[i] = Math.max(0, rawF[i] - B[i]);
    const D = pass(pass(deficit, 1, MAX), 1, AVG);        // เฉลี่ยรัศมีเท่ากับตัวขยาย ⇒ ไม่ต่ำกว่าส่วนขาดจริง
    const CR = 5;
    const closed = pass(pass(fill, CR, MAX), CR, MIN);         // ปิดร่อง (closing): ผ้าขึงข้ามร่องแคบระหว่างขา ไม่จมลงไปในร่อง ส่วนนูนยังแนบผิว
    H = Float32Array.from(B, (v, i) => Math.max(v, fill[i], closed[i]));   // ผ้านุ่มแต่ไม่ลอยเกินผิว: ยกเฉพาะจุดที่ต่ำกว่าผิวจริงให้พอดีผิว
    // ช่วงปลายเท้า: ผ้าไม่ตามนิ้วเท้า/ส้นเท้าทีละส่วน ให้เป็นโดมนุ่ม ๆ คลุมเท้า (เกลี่ยแรง + ยกให้พ้นผิว)
    let Bh = target; for (let k = 0; k < 3; k++) Bh = pass(Bh, 2, AVG);
    const closedF = pass(pass(fill, 10, MAX), 10, MIN);       // เท้าสองข้างรวมเป็นเนินเดียว ไม่เป็นสองยอดแหลม
    const Dh = pass(pass(deficit.map((_, i) => Math.max(0, rawF[i] - Bh[i])), 3, MAX), 3, AVG);
    for (let z = 0; z < nz; z++) { const w = smooth(-0.88, -1.05, m.zmin + z * m.c); if (!w) continue; for (let y = 0; y < ny; y++) { const i = z * ny + y; H[i] = H[i] * (1 - w) + Math.max(Bh[i] + Dh[i], fill[i], closedF[i]) * w; } }
    void target;
    cap();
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
    const sm = smoothMap(raw, padTopX, 0, 2, o.slope);
    const smSide = smoothMap(raw, padTopX, 0, 2, o.slope, true);   // ใช้เฉพาะชายผ้าที่ห้อยข้างตัว: ไม่บานออกข้างเท้า    // ขึงข้ามซอก ~5 ซม. แล้วเกลี่ย: ผ้าไม่แนบทุกส่วนโค้งของขา
    const R = o.rows, Cn = o.cols, hw = o.halfWidth;
    const topN = Math.round(Cn * 0.62), sideN = Math.floor((Cn - topN) / 2);
    const total = sideN * 2 + topN, N = R * total;
    const C = new Float32Array(N * 2 * 3).fill(1), P = new Float32Array(N * 2 * 3), U = new Float32Array(N * 2 * 2), halfW = new Float32Array(R);
    const zTop = o.topZ, zEnd = o.endZ, edgeX = padTopX + o.gap, smTop = sm;
    const topX = (y, z, map) => {
      const sm = map || smTop;                       // ความสูงผ้าบนเตียงที่ (y,z): ผิวที่เกลี่ยแล้ว + ช่องว่าง + ริ้วพับ (เป็นบวกเสมอ)
      const eW = map ? 1 : smooth(hw - 0.09, hw, Math.abs(y));   // ใกล้ขอบเตียง: ค่อย ๆ เปลี่ยนไปใช้พื้นผิวเดียวกับชายผ้าด้านข้าง (ไม่เป็นขั้น/ยอดแหลมตรงรอยต่อ)
      const base = Math.max(map ? sample(sm, y, z) + o.gap : sample(sm, y, z) * (1 - eW) + sample(smSide, y, z) * eW + o.gap, edgeX);
      const slack = 0.6;   // ความนุ่มของผ้าคงที่ (ไม่ผูกกับยอดแหลมของผิวหุ่นเพื่อไม่ให้เป็นปื้น ๆ)
      // รอยย่นแบบผ้าจริง: บนทางลาด ผ้าย่นเป็นสันพับยาวขนานแนวลาด (ห่างกัน ~2-3 ซม.) ยิ่งลาดชันยิ่งชัด; ทางราบแทบไม่ย่น
      const e = 0.02, gy = (sample(sm, y + e, z) - sample(sm, y - e, z)) / (2 * e), gz = (sample(sm, y, z + e) - sample(sm, y, z - e)) / (2 * e);
      const gm = Math.hypot(gy, gz), th = Math.atan2(gz, gy), ca = Math.cos(th), sa = Math.sin(th);
      const along = y * ca + z * sa, across = -y * sa + z * ca;
      const steep = 0.3 + 0.7 * smooth(0.25, 1.1, gm);
      const rn = vnoise(across * 36 + 2 * vnoise(along * 9, across * 5, o.seed + 20), along * 7, o.seed + 21), ridge = Math.pow(1 - rn * rn, 3);   // สันพับ (โค้งต่อเนื่อง ไม่เป็นสันคมจนตาข่ายแสดงไม่ทัน)
      const onPad = 1 - smooth(0.005, 0.04, base - padTopX);   // ส่วนที่นอนบนเบาะ: กดลงให้แนบเบาะ ไม่ลอย
      return base - 0.003 * onPad + (1 - 0.6 * onPad) * (0.0018 * (1 + vnoise(y * 5, z * 3, o.seed + 1)) + 0.0008 * (1 + vnoise(y * 9 + 3, z * 6, o.seed + 3)))                         // ลอนผ้าใหญ่นุ่ม ๆ
        + (0.005 * steep) * ridge                                                // สันพับตามแนวลาด
        + 0.0007 * (1 + vnoise(y * 14, z * 11, o.seed + 14));                              // ผิวผ้าไม่เรียบสนิท
    };
    for (let i = 0; i < R; i++) {
      const z = zTop + (zEnd - zTop) * i / (R - 1);
      const tail = smooth(-1.17, -1.26, z), dz = zTop - z;
      const zFall = -1.357, tC = smooth(0, 1, (z - zFall) / (zEnd - zFall));   // ปลายเตียงอยู่ราว z -1.35: ผ้าตกลงเป็นม่านที่ปลายเตียง
      const cDrop = edgeX + 0.001 - hangX;   // ม่านลึกเท่าชายผ้าด้านข้าง ขอบล่างต่อกันพอดี
      const m = 0, W = hw;                                 // ผ้ากว้างเต็มเตียงตลอด: แขนอยู่เหนือผ้า (ผ้าลู่ลงใต้แขน) ไม่ต้องเว้นขอบ
      halfW[i] = W;
      let run = 0, px = 0, py = 0;
      for (let j = 0; j < total; j++) {
        let y, x, shade = 1;
        if (j >= sideN && j < sideN + topN) {
          const f = (j - sideN) / (topN - 1);
          y = -W + 2 * W * f; x = topX(y, z);
          if (tail > 0) x = x * (1 - tail) + (edgeX + 0.001) * tail;
          const band = smooth(0, 0.012, dz) * (1 - smooth(0.05, 0.068, dz));   // ขอบบนที่เอว: ผ้าพับทบลงมาเป็นแถบหนาราว 6 ซม.
          x += 0.003 * band * (0.85 + 0.15 * vnoise(y * 12, z * 6, o.seed + 30)) + 0.004 * Math.exp(-Math.pow((dz - 0.066) / 0.006, 2));   // มีสันรอยพับที่ขอบล่างของแถบ
          const bz = Math.sin(Math.PI * clamp((-1.2 - z) / 0.14, 0, 1));   // ผ้ากองยู่ ๆ บนเตียงก่อนถึงปลายเตียง
          x += bz * (1 - smooth(W - 0.16, W - 0.07, Math.abs(y))) * (0.008 + 0.008 * (0.5 + 0.5 * vnoise(y * 2, z * 22, o.seed + 40)));   // สันพับพาดขวางเตียง (ไม่เป็นก้อนกลม ๆ)
          shade = 0.86 + 0.14 * smooth(0.0, 0.18, x - padTopX);   // ผ้าที่แนบผิวเข้มกว่าเล็กน้อย (เงาสัมผัส) ส่วนที่ขึงลอยสว่างกว่า
        } else {
          const left = j >= sideN + topN, sgn = left ? 1 : -1;
          const f = left ? 1 - (j - sideN - topN + 1) / sideN : j / sideN;   // f=1 ที่ขอบบนตัว/เตียง, 0 ที่ชายผ้า
          const xe = topX(sgn * W, z, smSide);
          const kh = smooth(hw - 0.03, hw, W);                      // ห้อยลงต่ำกว่าเบาะได้เฉพาะเมื่อผ้ากว้างถึงขอบเตียง (ไม่งั้นชายผ้าจะจมเบาะ)
          const hem = Math.min(xe, (hangX + 0.05 * vnoise(z * 6, 2.5, o.seed + 2)) * kh + (padTopX + 0.008) * (1 - kh));
          const w = Math.pow(1 - f, 0.7), calm = ((1 - m) + 0.12 * m) * (1 - 0.9 * smooth(-0.8, -1.15, z));   // ปลายเท้า/ปลายเตียง: ชายผ้าตกเรียบ ไม่พองออกด้านข้าง
          const folds = (vnoise(z * 7, 1.5, o.seed + 5) * 0.05 + vnoise(z * 16, 4.5, o.seed + 6) * 0.024 + vnoise(z * 34, 7.5, o.seed + 8) * 0.005) * w * calm;
          const bell = Math.sin(Math.PI * Math.min(1, (1 - f) * 1.2)) * 0.012 * calm;   // ชายผ้าพลิ้วออกด้านข้าง
          x = hem + (xe - hem) * (1 - Math.pow(1 - f, 1.6));                         // โค้งตกแบบผ้า ไม่ใช่ผนังตรง
          y = sgn * (W + 0.004 + 0.008 * (1 - f) * calm + bell + Math.max(0, folds + 0.012 * w * calm));   // ผ้าไม่ย้อนเข้าเตียง: ร่องผ้าเป็นการพองออกด้านนอกอย่างเดียว
          x += 0.012 * vnoise(z * 13, f * 4, o.seed + 11) * w * calm;
          if (tail > 0) x = x * (1 - tail) + Math.min(x, edgeX) * tail;
          shade = 0.62 + 0.38 * Math.pow(f, 0.8) + 0.2 * w * (clamp(folds / 0.04, -1, 1) - 0.25);   // ชายผ้าห้อยลึกใต้เตียงอยู่ในเงา
        }
        x -= o.rimSink * (1 - smooth(0, 0.07, dz)) * smooth(0.004, 0.03, x - padTopX);        // ขอบเอวจมลงแตะผิวหุ่น (ผ้าทั้งผืนเลื่อนลงที่ขอบบน ไม่ให้ลอยเป็นขอบตั้ง)
        let zv = z;
        if (tC > 0) {   // ม่านผ้าที่ปลายเตียง: ตกลงตรง ๆ มีริ้วพับแนวตั้ง
          const pl = 0.5 + 0.5 * vnoise(y * 17, 3.3, o.seed + 50), pl2 = 0.5 + 0.5 * vnoise(y * 9 + 5, 7.7, o.seed + 51);
          x = Math.max(Math.min(x, edgeX + 0.001 - cDrop * (0.9 + 0.1 * pl) * tC), hangX);
          zv = zFall - 0.008 * tC - 0.012 * tC * pl2;
        }
        const k = (i * total + j);
        C[k * 3] = C[k * 3 + 1] = C[k * 3 + 2] = shade; C[(N + k) * 3] = C[(N + k) * 3 + 1] = C[(N + k) * 3 + 2] = shade * 0.8;
        P[k * 3] = x; P[k * 3 + 1] = y; P[k * 3 + 2] = zv;
        if (j) run += Math.hypot(x - px, y - py); px = x; py = y;
        U[k * 2] = run / 0.05; U[k * 2 + 1] = (tC > 0 ? zFall - cDrop * tC : z) / 0.05;
      }
    }
    // ชั้นล่างของผ้า: เลื่อนเข้าด้านในตามเส้นตั้งฉากผิว (ผ้ามีความหนา ขอบพับเห็นเป็นแท่ง ไม่ใช่กระดาษ)
    for (let i = 0; i < R; i++) for (let j = 0; j < total; j++) {
      const k = i * total + j, iN = Math.min(i + 1, R - 1), iP = Math.max(i - 1, 0), jN = Math.min(j + 1, total - 1), jP = Math.max(j - 1, 0);
      const a = [P[(iN * total + j) * 3] - P[(iP * total + j) * 3], P[(iN * total + j) * 3 + 1] - P[(iP * total + j) * 3 + 1], P[(iN * total + j) * 3 + 2] - P[(iP * total + j) * 3 + 2]];
      const b = [P[(i * total + jN) * 3] - P[(i * total + jP) * 3], P[(i * total + jN) * 3 + 1] - P[(i * total + jP) * 3 + 1], P[(i * total + jN) * 3 + 2] - P[(i * total + jP) * 3 + 2]];
      let n = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
      const l = Math.hypot(n[0], n[1], n[2]) || 1; n = n.map(v => v / l);
      if (j >= sideN && j < sideN + topN && n[0] < 0) n = n.map(v => -v);
      const dz = o.topZ - P[k * 3 + 2];
      const th = o.thick * (1 + 0.9 * smooth(0, 0.012, dz) * (1 - smooth(0.05, 0.068, dz)));
      for (let c = 0; c < 3; c++) P[(N + k) * 3 + c] = P[k * 3 + c] - n[c] * th;
      U[(N + k) * 2] = U[k * 2]; U[(N + k) * 2 + 1] = U[k * 2 + 1];
    }
    const idxs = [];
    for (let i = 0; i < R - 1; i++) for (let j = 0; j < total - 1; j++) {
      const a = i * total + j, b = a + 1, c = a + total, d = c + 1;
      idxs.push(a, c, b, b, c, d);                         // ชั้นบน
      idxs.push(N + a, N + b, N + c, N + b, N + d, N + c);  // ชั้นล่าง (หันกลับ)
    }
    const strip = (t0, t1, u0, u1) => idxs.push(t0, u0, t1, t1, u0, u1);   // แถบปิดขอบระหว่างชั้นบน-ล่าง
    for (let j = 0; j < total - 1; j++) {
      strip(j, j + 1, N + j, N + j + 1);
      const e = (R - 1) * total + j; strip(e + 1, e, N + e + 1, N + e);
    }
    for (let i = 0; i < R - 1; i++) {
      const l = i * total, r = i * total + total - 1;
      strip(l + total, l, N + l + total, N + l);
      strip(r, r + total, N + r, N + r + total);
    }
    return {rows: R, cols: total, sideN, topN, positions: P, uvs: U, colors: C, indices: Uint32Array.from(idxs), layer: N, halfW, topZ: zTop, endZ: zEnd, surface: sm};
  }

  /** ผ้า THREE.Mesh (ภาพเท่านั้น ไม่ถูกยิงรังสี): mat = วัสดุ (ไม่ใส่ = ผ้าฝ้ายฟ้าอ่อนด้าน มีลายทอ), canvas = () => canvas สำหรับลายทอ */
  function weave(THREE, canvas) {
    if (!canvas) return null;
    const cv = canvas(); cv.width = cv.height = 64;
    const g = cv.getContext('2d'); g.fillStyle = '#e9f1f4'; g.fillRect(0, 0, 64, 64);
    for (let k = 0; k < 64; k += 4) { g.fillStyle = 'rgba(80,120,140,0.035)'; g.fillRect(k, 0, 2, 64); g.fillRect(0, k, 64, 2); }
    const tex = new THREE.CanvasTexture(cv); tex.wrapS = tex.wrapT = THREE.RepeatWrapping;
    return tex;
  }
  function mesh(THREE, data, mat, canvas) {
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(data.positions, 3));
    if (data.uvs) g.setAttribute('uv', new THREE.BufferAttribute(data.uvs, 2));
    if (data.colors) g.setAttribute('color', new THREE.BufferAttribute(data.colors, 3));
    g.setIndex(new THREE.BufferAttribute(data.indices, 1));
    g.computeVertexNormals();
    const map = weave(THREE, canvas);
    const m = mat || new THREE.MeshPhongMaterial({color: map ? 0xffffff : 0xb9d6e2, map: map || null, vertexColors: !!data.colors, shininess: 5, specular: 0x1c1c1c, side: THREE.DoubleSide});
    const me = new THREE.Mesh(g, m);
    me.name = 'patient-drape';
    me.raycast = function () {};                         // ไม่ให้เมาส์/รังสีจับผ้า
    return me;
  }

  return {build, mesh, torsoEdge, DEFAULTS};
});
