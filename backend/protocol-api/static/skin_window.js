/*
 * SkinWindow: ผิวหนังผู้ป่วยแบบทึบแสง (มองไม่เห็นด้านในตัว) ยกเว้น "หน้าต่าง" รอบเข็ม
 *   - นอกหน้าต่าง: ผิวทึบ 100% สีผิว
 *   - ในหน้าต่างรอบเข็ม (ระยะจากแนวเข็ม/จุดเจาะ <= radius): ผิวจางลงเป็นสีอ่อน (tint) และโปร่ง เห็นกระดูก/ปอด/หัวใจและปลายเข็มด้านใน
 *   - ขอบหน้าต่างไล่ระดับนุ่ม (soft) ด้านในผิว (หน้าหลังของเปลือกผิวฝั่งตรงข้าม) ยังทึบเสมอ ไม่เห็นเป็นรู
 *
 * ใช้กับ THREE r128: วัสดุเป็น MeshPhongMaterial ที่เติมโค้ด GLSL ผ่าน onBeforeCompile (ไม่ต้องมีเมชเสริม ไม่กระทบแสง/เงา)
 * พิกัดทั้งหมดเป็นพิกัดโลก (หน่วยเมตร) ตัวเมชผิวไม่ต้องอยู่กลุ่มพิเศษ
 *
 * ข้อกำหนดการวาด (ทำใน index.html):
 *   - วัสดุนี้ transparent = true เพื่อผสมสีในหน้าต่าง จึงต้องให้เมชผิวมี renderOrder สูงกว่าอวัยวะภายใน/เข็ม (วาดหลังสุด)
 *   - วงเป้าหมาย/โซนเจาะที่วางบนผิวต้องมี renderOrder สูงกว่าผิวอีก
 *
 * ส่วนที่ไม่แตะ THREE (distToSegment / windowWeight) ตรงกับสูตรใน GLSL และใช้เทสต์ใน Node ได้
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.SkinWindow = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  const DEFAULTS = {
    color: 0xcf9f80, shininess: 6, specular: 0x050505,    // ผิวทึบ: สีเข้มขึ้นเล็กน้อยกันไฟในห้องทำให้ผิวขาวโพลน, แทบไม่มีแสงสะท้อน (specular ต่ำ)
    radius: 0.055,        // เมตร: รัศมีหน้าต่างรอบแนวเข็ม
    soft: 0.55,           // สัดส่วนของรัศมีที่เป็นขอบนุ่ม (0.01 = ขอบคม, 0.95 = นุ่มมาก)
    alpha: 0.14,          // ความทึบของผิวกลางหน้าต่าง (0 = ใสสนิท)
    tint: 0xdff0ff,       // สีอ่อนของผิวในหน้าต่าง
    tintAmount: 0.6,      // สัดส่วนผสมสี tint ในหน้าต่าง (0..1)
  };

  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  /** ระยะจากจุด p ถึงเส้นตรงจำกัด a-b (เหมือน swDist ใน GLSL) */
  function distToSegment(p, a, b) {
    const ab = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
    const ap = [p[0] - a[0], p[1] - a[1], p[2] - a[2]];
    const t = clamp((ap[0] * ab[0] + ap[1] * ab[1] + ap[2] * ab[2]) / Math.max(ab[0] * ab[0] + ab[1] * ab[1] + ab[2] * ab[2], 1e-8), 0, 1);
    return Math.hypot(p[0] - (a[0] + ab[0] * t), p[1] - (a[1] + ab[1] * t), p[2] - (a[2] + ab[2] * t));
  }

  /** น้ำหนักหน้าต่าง 1 = กลางหน้าต่าง (โปร่งเต็มที่), 0 = นอกหน้าต่าง (ทึบ) เหมือน smoothstep ใน GLSL */
  function windowWeight(d, radius, soft) {
    const s = clamp(soft, 0.01, 0.95), e0 = radius * (1 - s);
    if (d >= radius) return 0;
    if (d <= e0) return 1;
    const t = (d - e0) / (radius - e0);
    return 1 - t * t * (3 - 2 * t);
  }

  const GLSL_COMMON = [
    'uniform vec3 uSwA; uniform vec3 uSwB; uniform float uSwR; uniform float uSwSoft; uniform float uSwAlpha;',
    'uniform vec3 uSwTint; uniform float uSwTintAmt; uniform float uSwOn;',
    'varying vec3 vSkinWorld;',
    'float swDist(vec3 p, vec3 a, vec3 b){ vec3 ab = b - a; float t = clamp(dot(p - a, ab) / max(dot(ab, ab), 1e-8), 0.0, 1.0); return length(p - (a + ab * t)); }',
  ].join('\n');

  const GLSL_FRAG = [
    'float swW = uSwOn * (1.0 - smoothstep(uSwR * (1.0 - uSwSoft), uSwR, swDist(vSkinWorld, uSwA, uSwB)));',
    'if (!gl_FrontFacing) swW = 0.0;',
    'diffuseColor.rgb = mix(diffuseColor.rgb, uSwTint, swW * uSwTintAmt);',
    'diffuseColor.a = mix(1.0, uSwAlpha, swW);',
  ].join('\n');

  class SkinWindow {
    constructor(THREE, opts) {
      this.THREE = THREE;
      this.opts = Object.assign({}, DEFAULTS, opts || {});
      const o = this.opts;
      this.uniforms = {
        uSwA: {value: new THREE.Vector3(0, 0, -1000)}, uSwB: {value: new THREE.Vector3(0, 0, -1000)},
        uSwR: {value: o.radius}, uSwSoft: {value: clamp(o.soft, 0.01, 0.95)}, uSwAlpha: {value: o.alpha},
        uSwTint: {value: new THREE.Color(o.tint)}, uSwTintAmt: {value: o.tintAmount}, uSwOn: {value: 0},
      };
      const mat = new THREE.MeshPhongMaterial({color: o.color, shininess: o.shininess, specular: o.specular, side: THREE.DoubleSide, transparent: true});
      mat.onBeforeCompile = shader => this._patch(shader);
      mat.customProgramCacheKey = () => 'skin-window-v1';
      this.material = mat;
    }

    _patch(shader) {
      Object.assign(shader.uniforms, this.uniforms);
      shader.vertexShader = shader.vertexShader
        .replace('#include <common>', '#include <common>\nvarying vec3 vSkinWorld;')
        .replace('#include <begin_vertex>', '#include <begin_vertex>\nvSkinWorld = (modelMatrix * vec4(transformed, 1.0)).xyz;');
      shader.fragmentShader = shader.fragmentShader
        .replace('#include <common>', '#include <common>\n' + GLSL_COMMON)
        .replace('#include <alphatest_fragment>', '#include <alphatest_fragment>\n' + GLSL_FRAG);
      if (!shader.fragmentShader.includes('swW') || !shader.vertexShader.includes('vSkinWorld')) {
        // เวอร์ชัน THREE ที่ shader ไม่มีจุดแทรกเหล่านี้: ผิวจะทึบทั้งตัวโดยไม่มีหน้าต่าง
        if (typeof console !== 'undefined') console.warn('[SkinWindow] แทรกโค้ดหน้าต่างใน shader ไม่สำเร็จ (THREE เวอร์ชันไม่ตรง r128?)');
      }
    }

    /** เปิดหน้าต่างรอบเส้นตรง a-b (พิกัดโลก [x,y,z]): ใส่จุดเจาะ S กับปลายเข็ม (ถ้ายังไม่มีเข็มใส่ S ทั้งสองค่า) */
    setSegment(a, b) {
      if (!a) { this.clear(); return; }
      const q = b || a, u = this.uniforms;
      u.uSwA.value.set(a[0], a[1], a[2]);
      u.uSwB.value.set(q[0], q[1], q[2]);
      u.uSwOn.value = 1;
    }

    clear() { this.uniforms.uSwOn.value = 0; }

    /** ปรับค่าตอนรัน: {radius, soft, alpha, tint, tintAmount} */
    setOptions(o) {
      Object.assign(this.opts, o || {});
      const u = this.uniforms, p = this.opts;
      u.uSwR.value = p.radius; u.uSwSoft.value = clamp(p.soft, 0.01, 0.95); u.uSwAlpha.value = p.alpha;
      u.uSwTint.value.set(p.tint); u.uSwTintAmt.value = p.tintAmount;
    }

    dispose() { this.material.dispose(); }
  }

  SkinWindow.DEFAULTS = DEFAULTS;
  SkinWindow.distToSegment = distToSegment;
  SkinWindow.windowWeight = windowWeight;
  SkinWindow.GLSL_COMMON = GLSL_COMMON;
  SkinWindow.GLSL_FRAG = GLSL_FRAG;
  return SkinWindow;
});