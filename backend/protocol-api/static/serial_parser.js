/*
 * SerialParser: ตัวแปลงบรรทัด telemetry จากบอร์ด STM32 (Web Serial) + ตัวตรวจบอร์ดรีเซ็ต — ไม่แตะ DOM/เครือข่าย ทดสอบด้วย node ได้
 * รูปแบบ (ตาม docs/MIGRATION_SPEC.md §2, เฟิร์มแวร์ main.c:211):
 *   DATA;ts_ms;enc1;enc2;enc3;force_mN;voltage_mV;dac_raw;duty_x10;pwm_raw   (10 ฟิลด์ ทั้งหมดเป็นจำนวนเต็ม)
 *   PONG;<sent_us>;<stm_tick_ms>                                             (ตอบ PING;<t_us>)
 *   ts;enc1;enc2;enc3                                                        (รูปแบบเก่า 4 ฟิลด์ ยังรับ)
 * บรรทัดขาด/ขยะ/จำนวนฟิลด์ไม่ครบ -> คืน null (ผู้เรียกนับเป็น bad แต่ไม่ crash)
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.SerialParser = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  const BAUD_RATE = 2000000;          // ค่าเดียวของ baud ฝั่งเบราว์เซอร์ (ต้องตรง encoder_reader.BAUD_RATE)
  const TS_RESET_MARGIN_MS = 1000;    // ts ถอยหลังเกินนี้ = บอร์ดรีเซ็ต (docs/HANDOFF.md)
  const MAX_BUF = 4096;
  const INT = /^[+-]?\d+$/;

  function ints(parts) {
    const out = new Array(parts.length);
    for (let i = 0; i < parts.length; i++) {
      const s = parts[i].trim();
      if (!INT.test(s)) return null;
      out[i] = Number(s);
    }
    return out;
  }

  /** DATA 10 ฟิลด์ (หรือรูปแบบเก่า 4 ฟิลด์ ts;e1;e2;e3) -> object | null. สเกล: force mN/1000, volt mV/1000, duty x10/10 */
  function parseDataLine(line) {
    if (typeof line !== 'string') return null;
    line = line.trim();
    if (!line) return null;
    const f = line.split(';');
    if (f[0] === 'DATA') {
      if (f.length !== 10) return null;               // ขาด/เกิน = บรรทัดเสียหาย
      const v = ints(f.slice(1));
      if (!v) return null;
      return {legacy: false, ts: v[0], enc1: v[1], enc2: v[2], enc3: v[3],
        force_N: v[4] / 1000, voltage_V: v[5] / 1000, dac_raw: v[6], duty_pct: v[7] / 10, pwm_raw: v[8]};
    }
    if (f.length === 4) {                             // รูปแบบเก่า: ts;e1;e2;e3
      const v = ints(f);
      if (!v) return null;
      return {legacy: true, ts: v[0], enc1: v[1], enc2: v[2], enc3: v[3]};
    }
    return null;
  }

  /** PONG;<sent_us>;<tick_ms> -> {sent_us, tick_ms} | null */
  function parsePongLine(line) {
    if (typeof line !== 'string') return null;
    const f = line.trim().split(';');
    if (f.length !== 3 || f[0] !== 'PONG') return null;
    const v = ints(f.slice(1));
    return v ? {sent_us: v[0], tick_ms: v[1]} : null;
  }

  /** ตัดบัฟเฟอร์ที่โตเกิน: เก็บข้อมูลหลัง \n/\r ตัวสุดท้าย (ถ้าไม่มีตัวคั่นเลย เก็บเฉพาะท้ายบัฟเฟอร์ เพราะบรรทัดจริงสั้นกว่านี้มาก) */
  function trimBuffer(buf, max) {
    max = max || MAX_BUF;
    if (buf.length <= max) return buf;
    const i = Math.max(buf.lastIndexOf('\n'), buf.lastIndexOf('\r'));
    return i >= 0 ? buf.slice(i + 1) : buf.slice(-256);
  }

  /** ts เป็น uint32/int32 ล้นรอบ (prev ใกล้ 2^31 หรือ 2^32 แล้ว ts กลับไปใกล้ 0) ไม่ใช่บอร์ดรีเซ็ต — ตรงกับ _is_ts_wrap ฝั่ง Python */
  function isTsWrap(prev, ts) {
    return ts < 60000 && [2 ** 31, 2 ** 32].some(b => prev >= b - 60000 && prev <= b);
  }

  /** ตรวจบอร์ดรีเซ็ตจาก ts ที่ถอยหลัง: ts < prev - margin. ts ซ้ำ/ถอยเล็กน้อย (<= margin) ไม่นับ */
  class BoardResetDetector {
    constructor(margin) { this.margin = margin === undefined ? TS_RESET_MARGIN_MS : margin; this.reset(); }
    reset() { this.prev = null; this.resets = 0; this.needsRezero = false; }
    /** ป้อน ts ของ DATA ตัวถัดไป -> true เมื่อเพิ่งตรวจพบรีเซ็ต */
    feed(ts) {
      let hit = false;
      if (this.prev !== null && ts < this.prev - this.margin && !isTsWrap(this.prev, ts)) { this.resets++; this.needsRezero = true; hit = true; }
      this.prev = ts;
      return hit;
    }
    clear() { this.needsRezero = false; }    // หลัง Set Zero ครบทุกข้อต่อ
  }

  return {BAUD_RATE, TS_RESET_MARGIN_MS, MAX_BUF, parseDataLine, parsePongLine, trimBuffer, isTsWrap, BoardResetDetector};
});
