/*
 * HapticModel: พอร์ต JavaScript ของ TissueResistanceModel (tissue_model.py) สำหรับคำนวณแรงต้านเนื้อเยื่อ
 * ในเครื่องผู้ใช้ (ไม่ผ่านเซิร์ฟเวอร์) เพื่อให้ลูป "อ่านเอนโค้ดเดอร์ -> คำนวณแรงดัน V -> เขียนกลับบอร์ด" หน่วงน้อยที่สุด
 *
 * - ไม่แตะ DOM / เครือข่าย / Web Serial เลย: ใช้ได้ทั้งในเบราว์เซอร์ (<script>), Web Worker (importScripts), Node และแอปเดสก์ท็อป (Electron/Tauri)
 * - สูตรต้องตรงกับ tissue_model.py เสมอ: tests/haptic_vectors.json สร้างจากโค้ด Python แล้ว tests/haptic_model.test.js เทียบผล
 *   ถ้าแก้ tissue_model.py ให้รัน  python tests/gen_haptic_vectors.py  แล้ว  node --test
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.HapticModel = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  // ค่าตั้งต้นสำหรับทดลอง (placeholder) เหมือน AGE_SKIN_PROFILES ใน tissue_model.py (ไม่มี x_p ต่อกลุ่มอายุแล้ว: ใช้ HAPTIC_* ชุดเดียว)
  const AGE_SKIN_PROFILES = {
    0: {label: 'Pediatric', k_skin: 800.0},
    1: {label: 'Adult', k_skin: 1200.0},
    2: {label: 'Geriatric', k_skin: 1000.0},
  };
  const ENCODER_CONFIG_AXES = {Joint_YAW: 'yaw', Joint_PITCH: 'pitch', Linear_INS: 'linear'};
  const AXIS_JOINTS = {yaw: 'Joint_YAW', pitch: 'Joint_PITCH', linear: 'Linear_INS'};
  const RAD = Math.PI / 180;
  // ค่าคงที่แหล่งเดียว: ชื่อ/ค่าเดียวกับ tissue_model.py (Python เป็นต้นทาง ล็อกด้วย tests/haptic_vectors.json)
  const PULLEY_PD_MM = 19.1;     // D (mm) | linear_mm = theta * D / 2  (Linear: 2400 counts = pi*D = 60.00 mm)
  const ENC_CPR = 1600;           // counts ต่อรอบ (หลัง x4) ของ yaw/pitch (ยังไม่ยืนยัน)
  const LINEAR_CPR = 2400;        // Linear: E38-S6-600 (600 PPR x4) ต่างจาก reference
  const L_OFFSET_M = 0.01;        // pivot -> จุดเริ่มเข็มบนแกน z (m)
  const HAPTIC_X_P = 4.0, HAPTIC_X_TRANS = 12.0, HAPTIC_X_PLEURA = 25.0, HAPTIC_DELTA = 1.5;   // mm = haptic_params ของ firmware
  const DEFAULT_HOME = {Joint_YAW: 0.0, Joint_PITCH: 90.0, Linear_INS: -5.0};   // deg, deg, mm (Linear = hard stop -5 mm)
  const JOINT_UNITS = {Joint_YAW: 'deg', Joint_PITCH: 'deg', Linear_INS: 'mm'};
  // Trig Protocol 3 (แรงดัน V) ปิดเป็นค่าเริ่มต้น: firmware คำนวณแรงเอง | V = clamp(|F|, 0, F_FULL_SCALE_N) / F_FULL_SCALE_N * V_MAX
  const V_MAX = 3.3, F_FULL_SCALE_N = 12.0;

  // ---------- kinematics (ตรงกับ encoder_debugger.py / tissue_model.py) ----------
  function checkJoint(joint) {
    if (!(joint in DEFAULT_HOME)) throw new Error("ข้อต่อ '" + joint + "' ไม่มี");
  }
  /** Python round(): ปัดครึ่งไปหาเลขคู่ (banker's) */
  function pyRound(x) {
    const f = Math.floor(x), d = x - f;
    if (d < 0.5) return f;
    if (d > 0.5) return f + 1;
    return f % 2 === 0 ? f : f + 1;
  }
  /** มุม (rad) = (raw - offset) * (invert ? -1 : 1) / cpr * 2pi */
  function theta(raw, offset = 0, cpr = ENC_CPR, invert = false) {
    if (!(cpr > 0)) throw new Error('cpr ต้องมากกว่า 0');
    const net = (raw - offset) * (invert ? -1 : 1);
    return net / cpr * 2.0 * Math.PI;
  }
  /** ตำแหน่งเข็ม/ความลึก x (mm) = theta * D / 2 (x = 0 ผิวหนัง, ไม่มี free_before) */
  function linearMm(raw, offset = 0, cpr = ENC_CPR, invert = false, dMm = PULLEY_PD_MM) {
    return theta(raw, offset, cpr, invert) * dMm / 2.0;
  }
  /** Joint_YAW / Joint_PITCH = องศา, Linear_INS = mm */
  function jointValue(joint, raw, offset = 0, cpr = ENC_CPR, invert = false) {
    checkJoint(joint);
    const th = theta(raw, offset, cpr, invert);
    return joint === 'Linear_INS' ? linearMm(raw, offset, cpr, invert) : th * (180.0 / Math.PI);
  }
  /** counts ของ home_val: องศา -> round(h/360*cpr) ; Linear mm -> round((2h/D)/(2pi)*cpr) */
  function homeCounts(joint, homeVal, cpr = ENC_CPR, dMm = PULLEY_PD_MM) {
    checkJoint(joint);
    if (joint === 'Linear_INS') return pyRound(((2.0 * homeVal) / dMm) / (2.0 * Math.PI) * cpr);
    return pyRound(homeVal / 360.0 * cpr);
  }
  /** offset สำหรับ Set Zero: ปกติ raw - homeCnt (ตาม reference) ; invert: raw + homeCnt */
  function offsetForZero(raw, homeCnt, invert = false) {
    return invert ? Math.trunc(raw) + Math.trunc(homeCnt) : Math.trunc(raw) - Math.trunc(homeCnt);
  }
  /** หมุน pitch รอบ y แล้ว yaw รอบ z (ตรงกับ encoder_debugger.get_transform) คืน array ของ [x, y, z] */
  function getTransform(points, yawRad, pitchRad) {
    const cy = Math.cos(yawRad), sy = Math.sin(yawRad), cp = Math.cos(pitchRad), sp = Math.sin(pitchRad);
    return points.map(([x, y, z]) => {
      const x1 = x * cp + z * sp, z1 = -x * sp + z * cp;
      return [x1 * cy - y * sy, x1 * sy + y * cy, z1];
    });
  }
  /** ปลายเข็ม (m) = getTransform([[0, 0, L_OFFSET_M + linearMm/1000]]) */
  function needleTip(yawRad, pitchRad, linearMmVal) {
    return getTransform([[0.0, 0.0, L_OFFSET_M + linearMmVal / 1000.0]], yawRad, pitchRad)[0];
  }

  /** ข้อความตัวเลขแบบเดียวกับ str(float) ของ Python ("12.0", "1e-05") เพื่อให้คำสั่งที่ส่งบอร์ดเหมือน serial_bridge.py ทุกไบต์ */
  function pyFloat(x) {
    if (Number.isNaN(x)) return 'nan';
    if (!Number.isFinite(x)) return x > 0 ? 'inf' : '-inf';
    if (x === 0) return Object.is(x, -0) ? '-0.0' : '0.0';
    const sign = x < 0 ? '-' : '';
    const [mant, expStr] = Math.abs(x).toExponential().split('e');   // ตัวเลขนัยสำคัญสั้นที่สุดที่คืนค่าเดิมได้ (เหมือน repr)
    const digits = mant.replace('.', '');
    const e = parseInt(expStr, 10);
    if (e >= -4 && e < 16) {
      if (e >= digits.length - 1) return sign + digits + '0'.repeat(e - (digits.length - 1)) + '.0';
      if (e >= 0) return sign + digits.slice(0, e + 1) + '.' + digits.slice(e + 1);
      return sign + '0.' + '0'.repeat(-e - 1) + digits;
    }
    const m = digits.length > 1 ? digits[0] + '.' + digits.slice(1) : digits;
    const ae = Math.abs(e);
    return sign + m + 'e' + (e < 0 ? '-' : '+') + (ae < 10 ? '0' + ae : String(ae));
  }

  class HapticModel {
    constructor() {
      // --- ขอบเขตความลึกของแต่ละชั้น (เมตร) ---
      this.x_p = HAPTIC_X_P / 1000.0;
      this.delta1 = HAPTIC_DELTA / 1000.0;
      this.x_trans = HAPTIC_X_TRANS / 1000.0;
      this.x_pleura = HAPTIC_X_PLEURA / 1000.0;
      this.delta2 = HAPTIC_DELTA / 1000.0;
      // --- ความแข็ง ---
      this.k_skin = 1200.0;
      this.k_muscle = 800.0;
      // --- แรงตัด / เสียดทาน ---
      this.f_cut_fat = 1.2;
      this.f_cut_pleura = 2.5;
      this.b_fric = 5.0;
      this.c_fric = 0.5;
      // --- hysteresis ---
      this.gamma_h = 0.35;
      this.gamma_hm = 0.45;
      // --- ระยะฟรีและปอด ---
      this.needle_stroke = 0.038;   // ระยะเคลื่อนที่สูงสุด 38 mm (เครื่องปัจจุบัน; เดิม 44 mm)
      this.free_before = -DEFAULT_HOME.Linear_INS / 1000.0;   // ใช้เป็นแค่ค่าตั้งต้น home_val ของ Linear ไม่อยู่ในสูตรความลึก
      this.free_after = 0.004;   // ฟรีหลังทะลุ 4 mm => x_lung 30.5 mm
      this.cavity_friction = true;
      this.pulley_pd_mm = PULLEY_PD_MM;   // D: Pulley PD (mm)
      this.k_lung = 400.0;
      this.gamma_lung = 0.5;
      // --- เอนโค้ดเดอร์ (ตรงกับ reference): Enc_1 = Linear_INS, Enc_3 = Joint_YAW, Enc_2 = Joint_PITCH (สลับจาก reference ตามการเดินสายเครื่องจริง), cpr yaw/pitch 1600, Linear 2400 ---
      this.axes = {
        yaw: {channel: 'enc3', cpr: ENC_CPR, offset: 0, home_val: DEFAULT_HOME.Joint_YAW, invert: false},
        pitch: {channel: 'enc2', cpr: ENC_CPR, offset: 0, home_val: DEFAULT_HOME.Joint_PITCH, invert: true},
        linear: {channel: 'enc1', cpr: LINEAR_CPR, offset: 0, home_val: DEFAULT_HOME.Linear_INS, invert: false},
      };
      this.last_step = null;     // ผลของ step() ล่าสุด
      this.send_v = false;       // Trig3 (แรงดัน V) ปิดเป็นค่าเริ่มต้น: processEncoder คืน null จนกว่าจะ setSendV(true)
      this.touch = 1;            // 1 = ต้านแรง, 0 = ปลดล็อก
      this.prev_x = null;
      this.prev_ts_ms = null;
      this.prev_v = 0.0;
      this.x_max = 0.0;
      this.lung_hit = false;
      this.onLungChange = null;  // ฟังก์ชัน (hit:boolean) เรียกเมื่อสถานะโดนปอดเปลี่ยน (ใช้ส่งต่อให้ซิมูเลชันภายนอก/แอป)
      this.age_code = 1;
      this._validateLayout(this.x_p);
    }

    /** เปิด/ปิดการสร้างคำสั่ง Trig3 (V) — ค่าเริ่มต้นปิด */
    setSendV(on) { this.send_v = !!on; }

    get x_lung() { return this.x_pleura + this.delta2 + this.free_after; }

    _validateLayout(x_p) {
      if (x_p + this.delta1 >= this.x_trans) throw new Error('x_p + delta1 ต้องน้อยกว่า x_trans');
      if (this.x_trans >= this.x_pleura) throw new Error('x_trans ต้องน้อยกว่า x_pleura');
      if (this.free_before + this.x_lung >= this.needle_stroke) throw new Error('ระยะฟรี + ชั้นเนื้อเยื่อ เกินระยะกดสูงสุดของเข็ม');
    }

    /** เริ่มรอบการแทงใหม่: ล้างตำแหน่ง/เวลาก่อนหน้า ความลึกสูงสุด และสถานะปอด */
    resetState() {
      this.prev_x = null;
      this.prev_ts_ms = null;
      this.prev_v = 0.0;
      this.x_max = 0.0;
      this._setLungState(false);
    }

    _setLungState(hit) {
      if (hit !== this.lung_hit) {
        this.lung_hit = hit;
        if (typeof this.onLungChange === 'function') this.onLungChange(hit);
      }
    }

    /** 0 = Pediatric, 1 = Adult, 2 = Geriatric */
    applyAge(code) {
      const profile = AGE_SKIN_PROFILES[code];
      if (!profile) throw new Error('age code ' + code + ' ไม่ถูกต้อง (ต้องเป็น 0, 1 หรือ 2)');
      this._validateLayout(this.x_p);
      this.k_skin = profile.k_skin;
      this.age_code = code;
    }

    /** config รูปแบบ encoder_config.json / GET /encoder/state ต่อข้อต่อ {encoder_id, cpr, offset, home_val, invert}: ตรวจครบก่อนค่อยเปลี่ยน แล้วเริ่มรอบใหม่ */
    applyEncoderConfig(config) {
      const updates = {};
      for (const joint of Object.keys(ENCODER_CONFIG_AXES)) {
        const item = config && config[joint];
        if (!item || typeof item !== 'object') throw new Error("encoder config ขาดข้อต่อ '" + joint + "'");
        const channel = String(item.encoder_id === undefined ? '' : item.encoder_id).toLowerCase().replace(/_/g, '');
        if (!['enc1', 'enc2', 'enc3'].includes(channel)) throw new Error("'" + joint + "' ใช้ encoder_id '" + item.encoder_id + "' ซึ่งไม่มี");
        const cpr = item.cpr;
        if (typeof cpr !== 'number' || !(cpr > 0)) throw new Error("CPR ของ '" + joint + "' ต้องมากกว่า 0");
        const home = item.home_val === undefined || item.home_val === null ? DEFAULT_HOME[joint] : item.home_val;
        if (typeof home !== 'number' || !Number.isFinite(home)) throw new Error("home_val ของ '" + joint + "' ต้องเป็นตัวเลข");
        updates[ENCODER_CONFIG_AXES[joint]] = {channel, cpr, offset: Math.trunc(Number(item.offset === undefined ? 0 : item.offset)),
          home_val: home, invert: !!item.invert};
      }
      const channels = Object.values(updates).map(u => u.channel);
      if (new Set(channels).size !== channels.length) throw new Error('encoder config เลือกเอนโค้ดเดอร์ซ้ำกันหลายข้อต่อ');
      for (const axis of Object.keys(updates)) Object.assign(this.axes[axis], updates[axis]);
      this.resetState();
    }

    // ---------- ส่วนประกอบของแรง ----------
    f_skin(x) { return this.k_skin * x; }
    f_muscle(x) { return this.k_muscle * (x - this.x_trans); }
    f_fric_in(x, v) { return this.b_fric * v + (v > 0 ? this.c_fric : 0.0); }
    f_fric_out(x, v) { return this.b_fric * Math.abs(v) + this.c_fric; }
    f_blend1(x) {
      const ratio = (x - this.x_p) / this.delta1;
      return (1.0 - ratio) * this.f_skin(this.x_p) + ratio * this.f_cut_fat;
    }
    f_blend2(x) {
      const ratio = (x - this.x_pleura) / this.delta2;
      return (1.0 - ratio) * this.f_cut_pleura + ratio * 0.0;
    }

    /** แรงต้านรวมตามความลึก x, ความเร็ว v, ความลึกสูงสุด x_max (Piecewise Model เดียวกับ Python) */
    calculateFTotal(x, v, x_max) {
      if (x < 0) return 0.0;
      if (x >= 0 && x < this.x_p && x_max < this.x_p) {
        return v >= 0 ? this.f_skin(x) + this.f_fric_in(x, v) : this.gamma_h * this.f_skin(x) + this.f_fric_out(x, v);
      } else if (this.x_p <= x && x < this.x_p + this.delta1 && v >= 0) {
        return this.f_blend1(x) + this.f_fric_in(x, v);
      } else if (this.x_p + this.delta1 <= x && x < this.x_trans && v >= 0) {
        return this.f_cut_fat + this.f_fric_in(x, v);
      } else if (this.x_trans <= x && x < this.x_pleura) {
        return v >= 0 ? this.f_cut_fat + this.f_muscle(x) + this.f_fric_in(x, v)
                      : this.gamma_hm * this.f_muscle(x) + this.f_fric_out(x, v);
      } else if (this.x_pleura <= x && x < this.x_pleura + this.delta2 && v >= 0) {
        return this.f_blend2(x) + this.f_fric_in(x, v);
      } else if (x > this.x_lung) {
        const spring = this.k_lung * (x - this.x_lung);
        return v >= 0 ? spring + this.f_fric_in(x, v) : this.gamma_lung * spring + this.f_fric_out(x, v);
      }
      if (!this.cavity_friction) return 0.0;
      return v >= 0 ? this.f_fric_in(x, v) : this.f_fric_out(x, v);
    }

    // ---------- Kinematics ----------
    rawForAxis(axis, enc1, enc2, enc3) {
      const counts = {enc1, enc2, enc3};
      const ax = this.axes[axis];
      if (!(ax.channel in counts)) throw new Error("แกน '" + axis + "' ชี้ไปที่ช่อง '" + ax.channel + "' ซึ่งไม่มี");
      return counts[ax.channel];
    }

    /** {yaw_deg, pitch_deg, linear_mm} จาก raw counts ตาม this.axes (ไม่ wrap) */
    jointValues(enc1, enc2, enc3) {
      const out = {};
      for (const [axis, key] of [['yaw', 'yaw_deg'], ['pitch', 'pitch_deg']]) {
        const a = this.axes[axis];
        out[key] = jointValue(AXIS_JOINTS[axis], this.rawForAxis(axis, enc1, enc2, enc3), a.offset, a.cpr, a.invert);
      }
      const a = this.axes.linear;
      out.linear_mm = linearMm(this.rawForAxis('linear', enc1, enc2, enc3), a.offset, a.cpr, a.invert, this.pulley_pd_mm);
      return out;
    }

    /** ความลึก x (เมตร) = linear_mm / 1000 ตรงๆ */
    depthFromLinearMm(mm) { return mm / 1000.0; }

    /** ท่าของเข็มจากเอนโค้ดเดอร์ (ไม่มี side effect) สำหรับวาดหน้า Simulation */
    pose(enc1, enc2, enc3) {
      const j = this.jointValues(enc1, enc2, enc3);
      const wrap = a => (((a + 180.0) % 360.0) + 360.0) % 360.0 - 180.0;
      return {
        pitch_deg: wrap(j.pitch_deg), yaw_deg: wrap(j.yaw_deg), depth_mm: j.linear_mm,
        pleura_mm: (this.x_pleura + this.delta2) * 1000.0, lung_mm: this.x_lung * 1000.0,
      };
    }

    _velocity(x, timestamp_ms) {
      let v;
      if (this.prev_ts_ms === null || timestamp_ms < this.prev_ts_ms) v = 0.0;      // ตัวอย่างแรก/บอร์ดรีเซ็ตนาฬิกา
      else if (timestamp_ms === this.prev_ts_ms) return this.prev_v;               // ms เดียวกัน: ใช้ความเร็วล่าสุด
      else v = (x - this.prev_x) / ((timestamp_ms - this.prev_ts_ms) / 1000.0);
      this.prev_x = x;
      this.prev_ts_ms = timestamp_ms;
      this.prev_v = v;
      return v;
    }

    /** ประมวลผลตัวอย่าง 1 ชุด คืนตัวเลขดิบ {volt, x, v, f_total} (คำนวณ touch/ปอด/x_max เสมอ ไม่ว่า send_v จะเปิดหรือไม่) */
    step(timestamp_ms, enc1, enc2, enc3, touch) {
      if (touch === undefined || touch === null) touch = this.touch;
      const x = this.depthFromLinearMm(this.jointValues(enc1, enc2, enc3).linear_mm);
      const v = this._velocity(x, timestamp_ms);
      this.x_max = Math.max(this.x_max, x);
      this._setLungState(x > this.x_lung);
      const f_total = this.calculateFTotal(x, v, this.x_max);
      const volt = touch === 0 ? 0.0 : HapticModel.voltageFromForce(f_total);   // touch = 0 (ไม่สัมผัส) = ปล่อยแรง = 0 V
      this.last_step = {volt, x, v, f_total};
      return this.last_step;
    }

    /** แรง (N) -> แรงดัน 0-V_MAX ปัดทศนิยม 3 ตำแหน่ง (ขั้นตอนเดียวกับ voltage_from_force ใน Python) */
    static voltageFromForce(force_n) {
      const v = Math.min(V_MAX, Math.abs(force_n) / F_FULL_SCALE_N * V_MAX);
      return Math.floor(v * 1000.0 + 0.5) / 1000.0;
    }

    /** คำสั่ง Trig Protocol 3 ("V") พร้อมส่งบอร์ด (ต่อท้ายด้วย \n เอง) | null เมื่อ send_v ปิด (ค่าเริ่มต้น) = ห้ามเขียนลงพอร์ต */
    processEncoder(timestamp_ms, enc1, enc2, enc3, touch) {
      const r = this.step(timestamp_ms, enc1, enc2, enc3, touch);
      return this.send_v ? pyFloat(r.volt) : null;
    }
  }

  HapticModel.AGE_SKIN_PROFILES = AGE_SKIN_PROFILES;
  HapticModel.pyFloat = pyFloat;
  Object.assign(HapticModel, {
    PULLEY_PD_MM, ENC_CPR, LINEAR_CPR, L_OFFSET_M, HAPTIC_X_P, HAPTIC_X_TRANS, HAPTIC_X_PLEURA, HAPTIC_DELTA,
    DEFAULT_HOME, JOINT_UNITS, V_MAX, F_FULL_SCALE_N, ENCODER_CONFIG_AXES,
    theta, linearMm, jointValue, homeCounts, offsetForZero, getTransform, needleTip, pyRound,
  });
  /** คำสั่งปล่อยแรง: V = 0 ใช้ตอนหยุดแรงสะท้อนกลับ/ตัดการเชื่อมต่อ */
  HapticModel.RELEASE_COMMAND = '0.0';
  return HapticModel;
});