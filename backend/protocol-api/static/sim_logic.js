/*
 * SimLogic: ตรรกะล้วนของหน้า Simulation (ไม่แตะ DOM / THREE / เครือข่าย) ใช้ได้ทั้งเบราว์เซอร์และ Node (tests/sim_logic.test.js)
 *
 *  1) ตัวคูณการแทง (gain): ระยะเข็มจริงสั้น (stroke 38 มม.) แต่ผนังอกจริงหนา → คูณระยะที่เข็มเข้าตัว (เฉพาะส่วนที่ > 0) ในโปรแกรม
 *  2) ความลึกตั้งฉากผิว = ระยะตามแกนเข็ม × cos(มุมเอียงจากแนวตั้งฉากผิว) — เกณฑ์ชั้นเนื้อเยื่อ (เยื่อหุ้มปอด/ปอด) วัดตั้งฉากผิว
 *  3) ระยะถึงเยื่อหุ้มปอด/ปอดตามแกนเข็ม: ใช้ผลยิงรังสีกับเมชปอดในฉากถ้ามี ไม่งั้นใช้ระนาบ (ความลึกตั้งฉาก / cos)
 *  4) เคสสุ่ม: ปอดข้างที่มีลม/น้ำในโพรงเยื่อหุ้มปอดจะแฟบ ผิวปอดถอยห่างผนังอก (recede) ตามสัดส่วนที่แฟบ
 *  5) บันทึก/เล่นซ้ำ (replay) เป็น JSON: เก็บท่าเข็มตามเวลาของทั้งรอบ
 *
 * หมายเหตุ: firmware คำนวณแรงจากระยะเข็มจริง (ไม่รู้จัก gain/เคสสุ่ม) ภาพบนจอจึงอาจไม่ตรงกับแรงที่รู้สึกเมื่อ gain ≠ 1
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.SimLogic = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  const DEFAULT_GAIN = 1.6, GAIN_MIN = 1, GAIN_MAX = 3;
  const COLLAPSE_MIN = 10, COLLAPSE_MAX = 60;      // % ที่ปอดแฟบ (สุ่มในช่วงนี้): เกิน 60% ผิวปอดลึกเกินระยะที่เข็มในซิมไปถึง
  // % ปอดแฟบ → ระยะผิวปอดถอยจากผนังอก (มม.) ตาม Light index: % = 100 × (1 − (D_lung / D_hemithorax)^3)
  // → ระยะ = K × (1 − (1 − %/100)^(1/3)) โดยเลือก K ให้ 50% = 20 มม. ตามเกณฑ์ BTS (MacDuff et al., Thorax 2010; 2 ซม. ที่ระดับขั้วปอด ≈ 50%)
  const BTS_ANCHOR_PCT = 50, BTS_ANCHOR_MM = 20;
  const RECEDE_K_MM = BTS_ANCHOR_MM / (1 - Math.cbrt(1 - BTS_ANCHOR_PCT / 100));   // ≈ 96.9 มม.
  const MAX_RECEDE_MM = RECEDE_K_MM;                // แฟบ 100% (ปอดยุบหมด) = ถอยเต็ม K
  const KINDS = ['effusion', 'pneumothorax'];       // น้ำ / ลม ในโพรงเยื่อหุ้มปอด
  const REPLAY_VERSION = 1, REPLAY_HZ = 20, REPLAY_MAX_FRAMES = 12000, REPLAY_MAX_MS = 15 * 60 * 1000;
  const TAU_DEG = 180 / Math.PI;

  const num = (v, d) => (typeof v === 'number' && isFinite(v) ? v : d);
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const round = (v, n) => { const k = Math.pow(10, n); return Math.round(v * k) / k; };

  /** ตัวคูณการแทงที่ใช้ได้ (นอกช่วง/ไม่ใช่ตัวเลข = ค่าเริ่มต้น หรือหนีบเข้าช่วง) */
  function clampGain(g) {
    const v = typeof g === 'string' ? parseFloat(g) : g;
    return typeof v === 'number' && isFinite(v) ? clamp(v, GAIN_MIN, GAIN_MAX) : DEFAULT_GAIN;
  }
  /** ระยะเข็มในโปรแกรม (มม.): ส่วนที่เข้าตัว (>0) คูณ gain, ส่วนที่ลอยในอากาศ (<=0) ไม่คูณ */
  function travelDepth(rawMm, gain) {
    const r = num(rawMm, 0);
    return r > 0 ? r * clampGain(gain) : r;
  }
  /** ความลึกตั้งฉากผิว (มม.) จากระยะตามแกนเข็ม x และมุมเอียงจากแนวตั้งฉากผิว (องศา); เอียง >= 90° = ไม่ลงลึก (0) */
  function perpDepth(x, tiltDeg) {
    if (!(x > 0)) return num(x, 0);
    return Math.max(0, x * Math.cos(clamp(num(tiltDeg, 0), 0, 180) / TAU_DEG));
  }
  /** ระยะตามแกนเข็มที่ตรงกับความลึกตั้งฉาก perp (มม.); เอียงมากจนเกือบขนานผิว = Infinity */
  function alongForPerp(perp, tiltDeg) {
    const c = Math.cos(clamp(num(tiltDeg, 0), 0, 180) / TAU_DEG);
    return c > 1e-3 ? perp / c : Infinity;
  }
  /**
   * ระยะตามแกนเข็ม (มม.) ถึงเยื่อหุ้มปอด (pleuraA) และผิวปอด (lungA) ของข้างที่เข็มชี้ไป
   *  - มีเมช (rayBase/rayCase ไม่ใช่ undefined): ผิวปอดปกติ = rayBase (null = ยิงไม่ชนปอด), ผิวปอดของเคส = rayCase (ข้างที่แฟบลึกกว่า)
   *    เยื่อหุ้มปอด = หน้าผิวปอดปกติเท่าช่องว่าง (lungMm − pleuraMm) ตามแกนเข็ม เพื่อให้ทุกชั้นผูกกับกายวิภาคในฉากจริง
   *  - ไม่มีเมช: ระนาบตั้งฉากผิว (ระยะตั้งฉาก / cos มุมเอียง), ปอดข้างที่แฟบลึกกว่าปกติ recedeMm
   */
  function layers(o) {
    const planarPleura = alongForPerp(o.pleuraMm, o.tiltDeg);
    if (o.rayBase === undefined) return {pleuraA: planarPleura, lungA: alongForPerp(o.lungMm + num(o.recedeMm, 0), o.tiltDeg), mesh: false};
    if (o.rayBase === null) return {pleuraA: planarPleura, lungA: Infinity, mesh: true};   // เข็มไม่ผ่านปอดเลย: ยังมีเยื่อหุ้มปอดแบบระนาบ ไม่ชนปอด
    const gapA = alongForPerp(o.lungMm - o.pleuraMm, o.tiltDeg);
    const pleuraA = Math.max(0, o.rayBase - gapA);
    const lungA = o.rayCase === null || o.rayCase === undefined ? Infinity : Math.max(o.rayCase, o.rayBase);
    return {pleuraA, lungA, mesh: true};
  }

  const NEEDLE_MM = 90, BARREL_MM = 70, BARREL_R_MM = 9;   // เข็มยาว 90 มม. + กระบอกฉีดยา (ยาว 70 รัศมี 9) ตามโมเดลเข็มในฉาก
  /**
   * ผิวหนังเป็นของแข็ง: กระบอกฉีดยาต้องไม่จมลงใต้ผิว. ประมาณผิวเป็นระนาบที่จุดเจาะ แล้วหาระยะสูงสุดที่ขอบล่างของกระบอก (ปลายหน้า/ท้าย)
   * ลอยพ้นระนาบ (มม.; ติดลบ = ทะลุผิว). x = ระยะปลายเข็มตามแกน (>0 = เข้าตัว), tiltDeg = เอียงจากแนวตั้งฉากผิว (>90 = เข็มชี้ออกนอกตัว)
   */
  function barrelClearance(tiltDeg, x, o) {
    o = o || {};
    const L = num(o.needleMm, NEEDLE_MM), B = num(o.barrelMm, BARREL_MM), R = num(o.radiusMm, BARREL_R_MM);
    const a = clamp(num(tiltDeg, 0), 0, 180) / TAU_DEG, c = Math.cos(a), s = Math.sin(a), xx = num(x, 0);
    return Math.min((L - xx) * c, (L + B - xx) * c) - R * s;
  }
  /**
   * ท่าเข็มเมื่อผิว/กระดูกเป็นของแข็ง: คืน {x, blocked, lift, bone}
   *  - กระบอกชนผิว (barrelClearance < 0): เข็มแทงเข้าไม่ได้ (x ถูกหนีบ <= 0) และภาพยกเข็มขึ้นตามแนวตั้งฉากผิว lift มม. ให้วางบนผิวแทนการจมเข้าไป
   *  - boneA = ระยะตามแกนเข็มถึงกระดูกที่ใกล้สุด (Infinity/null = ไม่ชน): ปลายเข็มทะลุกระดูกไม่ได้ (x ถูกหนีบที่ boneA) และ bone = true เมื่อปลายชนกระดูก
   */
  function solidPose(o) {
    let x = num(o.x, 0);
    const clr = barrelClearance(o.tiltDeg, x, o), blocked = clr < 0;
    let lift = 0, bone = false;
    if (blocked) { lift = -clr; x = Math.min(x, 0); }
    const b = o.boneA;
    if (typeof b === 'number' && isFinite(b) && x >= b && x > 0) { bone = true; x = b; }
    return {x, blocked, lift, bone};
  }

  /** ปอดซ้ายที่ผิวลำตัว y > 0 (พิกัดตัวผู้ป่วย: +y = ซ้าย, sd=+1) */
  function sideOfLocalY(y) { return num(y, 0) > 0 ? 'L' : 'R'; }
  function recedeFor(collapsePct) {
    const p = clamp(num(collapsePct, 0), 0, 100) / 100;
    return round(RECEDE_K_MM * (1 - Math.cbrt(1 - p)), 1);
  }

  /** สุ่มเคส: ข้างที่ป่วย, ชนิด (น้ำ/ลม), % ที่ปอดแฟบ → ผิวปอดข้างนั้นถอยลึกเพิ่ม recedeMm */
  function makeCase(rand) {
    const r = typeof rand === 'function' ? rand : Math.random;
    const collapsePct = Math.round(COLLAPSE_MIN + r() * (COLLAPSE_MAX - COLLAPSE_MIN));
    return {kind: KINDS[r() < 0.5 ? 0 : 1], side: r() < 0.5 ? 'L' : 'R', collapsePct, recedeMm: recedeFor(collapsePct)};
  }
  function validCase(c) {
    return !!c && KINDS.includes(c.kind) && (c.side === 'L' || c.side === 'R') && isFinite(c.collapsePct) && isFinite(c.recedeMm);
  }
  /** ระยะผิวหนัง→ผิวปอด (ตั้งฉาก, มม.) ของข้าง side ('L'|'R'): ข้างที่ป่วยลึกเพิ่ม recedeMm, ข้างดีเท่าค่าฐาน */
  function lungMmForSide(c, side, baseMm) {
    return validCase(c) && c.side === side ? baseMm + c.recedeMm : baseMm;
  }

  // ---- Replay ----
  /** ตัวบันทึก: add(tMs, yaw, pitch, depthRaw) เก็บเมื่อเปลี่ยนเกินเกณฑ์หรือเว้นเกิน 1 วินาที, ไม่เกิน REPLAY_HZ; เวลาเทียบเฟรมแรก */
  function createRecorder() {
    const frames = []; let t0 = null, lastT = -Infinity, last = null, full = false;
    return {
      add(tMs, yaw, pitch, depthRaw) {
        if (full || !isFinite(tMs) || !isFinite(yaw) || !isFinite(pitch) || !isFinite(depthRaw)) return;
        if (t0 === null) t0 = tMs;
        const t = Math.round(tMs - t0);
        if (t > REPLAY_MAX_MS || frames.length >= REPLAY_MAX_FRAMES) { full = true; return; }
        if (t - lastT < 1000 / REPLAY_HZ) return;
        const f = [t, round(yaw, 1), round(pitch, 1), round(depthRaw, 1)];
        const same = last && Math.abs(f[1] - last[1]) < 0.15 && Math.abs(f[2] - last[2]) < 0.15 && Math.abs(f[3] - last[3]) < 0.15;
        if (same && t - lastT < 1000) return;
        frames.push(f); lastT = t; last = f;
      },
      /** จำนวนเฟรมที่เก็บแล้ว */
      get size() { return frames.length; },
      build(meta) {
        return Object.assign({v: REPLAY_VERSION, kind: 'needle-replay', hz: REPLAY_HZ}, meta, {
          durationMs: frames.length ? frames[frames.length - 1][0] : 0, frames: frames.map(f => f.slice()),
        });
      },
    };
  }

  /** ตรวจ/ทำความสะอาด JSON replay (จากไฟล์หรือเซิร์ฟเวอร์): คืน null ถ้าใช้ไม่ได้ */
  function sanitizeReplay(o) {
    if (!o || typeof o !== 'object' || o.kind !== 'needle-replay' || o.v !== REPLAY_VERSION || !Array.isArray(o.frames)) return null;
    if (o.frames.length < 1 || o.frames.length > REPLAY_MAX_FRAMES) return null;
    const frames = [];
    let prev = -1;
    for (const f of o.frames) {
      if (!Array.isArray(f) || f.length !== 4 || !f.every(x => typeof x === 'number' && isFinite(x))) return null;
      if (f[0] < prev) return null;       // เวลาต้องไม่ถอยหลัง
      prev = f[0]; frames.push([f[0], f[1], f[2], f[3]]);
    }
    const vec = a => Array.isArray(a) && a.length === 3 && a.every(x => typeof x === 'number' && isFinite(x));
    const tg = o.target;
    if (!tg || !vec(tg.S) || !vec(tg.N)) return null;
    const c = o.case === undefined || o.case === null ? null : o.case;
    if (c !== null && !validCase(c)) return null;
    const str = (v, d) => (typeof v === 'string' ? v.slice(0, 80) : d);
    return {
      v: REPLAY_VERSION, kind: 'needle-replay', hz: REPLAY_HZ, startedAt: num(o.startedAt, 0),
      durationMs: frames[frames.length - 1][0], gain: clampGain(o.gain),
      procedure: str(o.procedure, 'Thoracentesis'), age: str(o.age, 'Adult'), difficulty: str(o.difficulty, 'Medium'),
      caseType: str(o.caseType, 'Basic'), mode: str(o.mode, 'Guide'),
      target: {S: tg.S.slice(), N: tg.N.slice(), site: !!tg.site, side: tg.side === 'L' || tg.side === 'R' ? tg.side : null},
      case: c ? {kind: c.kind, side: c.side, collapsePct: c.collapsePct, recedeMm: c.recedeMm} : null,
      result: o.result && typeof o.result === 'object' ? {
        score: num(o.result.score, 0), result: o.result.result === 'success' ? 'success' : 'failed', angle: num(o.result.angle, 0),
        depth_mm: num(o.result.depth_mm, 0), issues: Array.isArray(o.result.issues) ? o.result.issues.filter(s => typeof s === 'string').slice(0, 20) : [],
      } : null,
      frames,
    };
  }

  /** ท่าเข็ม ณ เวลา tMs (เทียบเฟรมแรก) แทรกค่าเชิงเส้นระหว่างเฟรม; yaw/pitch แทรกแบบสั้นที่สุดข้ามรอยต่อ ±180° */
  function frameAt(replay, tMs) {
    const F = replay.frames, n = F.length;
    if (tMs <= F[0][0]) return {yaw_deg: F[0][1], pitch_deg: F[0][2], depth_mm: F[0][3]};
    if (tMs >= F[n - 1][0]) return {yaw_deg: F[n - 1][1], pitch_deg: F[n - 1][2], depth_mm: F[n - 1][3]};
    let lo = 0, hi = n - 1;
    while (hi - lo > 1) { const m = (lo + hi) >> 1; if (F[m][0] <= tMs) lo = m; else hi = m; }
    const a = F[lo], b = F[hi], k = b[0] === a[0] ? 0 : (tMs - a[0]) / (b[0] - a[0]);
    const ang = (p, q) => { return p + ((((q - p + 540) % 360) + 360) % 360 - 180) * k; };
    const wrap = v => (((v + 540) % 360) + 360) % 360 - 180;
    return {yaw_deg: wrap(ang(a[1], b[1])), pitch_deg: wrap(ang(a[2], b[2])), depth_mm: a[3] + (b[3] - a[3]) * k};
  }

  return {
    DEFAULT_GAIN, GAIN_MIN, GAIN_MAX, COLLAPSE_MIN, COLLAPSE_MAX, MAX_RECEDE_MM, RECEDE_K_MM, BTS_ANCHOR_PCT, BTS_ANCHOR_MM, KINDS,
    REPLAY_VERSION, REPLAY_HZ, REPLAY_MAX_FRAMES, REPLAY_MAX_MS,
    clampGain, travelDepth, perpDepth, alongForPerp, barrelClearance, solidPose, layers, sideOfLocalY, recedeFor, makeCase, validCase, lungMmForSide,
    createRecorder, sanitizeReplay, frameAt,
  };
});