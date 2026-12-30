// ทดสอบ static/skin_window.js: สูตรหน้าต่างมองทะลุผิว (เหมือน GLSL), การแทรก shader, uniforms และค่าตั้งต้นของผิวทึบ
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('path');
const SkinWindow = require(path.join(__dirname, '..', 'static', 'skin_window.js'));

class V3 { constructor(x = 0, y = 0, z = 0) { this.x = x; this.y = y; this.z = z; } set(x, y, z) { this.x = x; this.y = y; this.z = z; return this; } }
class Color { constructor(h) { this.hex = h; } set(h) { this.hex = h; return this; } }
class Phong { constructor(o) { Object.assign(this, o); } dispose() { this.disposed = true; } }
const THREE = {Vector3: V3, Color, MeshPhongMaterial: Phong, DoubleSide: 2};
const SHADER = () => ({
  uniforms: {},
  vertexShader: '#include <common>\nvoid main(){\n#include <begin_vertex>\n}',
  fragmentShader: '#include <common>\nvoid main(){\nvec4 diffuseColor = vec4(1.0);\n#include <alphamap_fragment>\n#include <alphatest_fragment>\n}',
});

test('distToSegment: ระยะถึงเส้นตรงจำกัด (กลางเส้น / เลยปลาย / เส้นเสื่อมเป็นจุด)', () => {
  const D = SkinWindow.distToSegment;
  assert.equal(D([0, 1, 0], [-1, 0, 0], [1, 0, 0]), 1);
  assert.ok(Math.abs(D([3, 0, 0], [-1, 0, 0], [1, 0, 0]) - 2) < 1e-12);
  assert.ok(Math.abs(D([0, 3, 4], [0, 0, 0], [0, 0, 0]) - 5) < 1e-12);
});

test('windowWeight: 1 ในแกนหน้าต่าง, 0 นอกรัศมี, ลดลงเรื่อยๆ ที่ขอบนุ่ม และ soft คมกว่าเมื่อค่าน้อย', () => {
  const W = SkinWindow.windowWeight, R = 0.055;
  assert.equal(W(0, R, 0.55), 1);
  assert.equal(W(R, R, 0.55), 0);
  assert.equal(W(R * 2, R, 0.55), 0);
  assert.equal(W(R * 0.45, R, 0.55), 1);                       // ขอบนุ่มเริ่มที่ (1-soft)*R
  let prev = 1;
  for (let d = R * 0.45; d <= R; d += R / 50) { const w = W(d, R, 0.55); assert.ok(w <= prev + 1e-12); prev = w; }
  assert.ok(Math.abs(W(R * 0.725, R, 0.55) - 0.5) < 1e-9);    // กึ่งกลางของ smoothstep = 0.5
  assert.equal(W(R * 0.9, R, 0.05), 1);                       // ขอบคม (soft น้อย): ยังโปร่งเต็มที่จนใกล้ขอบ
  assert.ok(W(R * 0.9, R, 0.9) < 0.1);                        // ขอบนุ่มมาก: ไล่ระดับตั้งแต่ใกล้แกน จึงจางลงมากแล้ว
});

test('วัสดุผิว: ทึบเป็นค่าตั้งต้น (transparent เพื่อผสมสีในหน้าต่างเท่านั้น), สองด้าน, สีผิว', () => {
  const w = new SkinWindow(THREE, {});
  const m = w.material;
  assert.equal(m.transparent, true);
  assert.equal(m.side, THREE.DoubleSide);
  assert.equal(m.color, SkinWindow.DEFAULTS.color);
  assert.equal(w.uniforms.uSwOn.value, 0, 'ไม่มีหน้าต่างจนกว่าจะกำหนดเส้นเข็ม');
  assert.ok(SkinWindow.DEFAULTS.alpha > 0 && SkinWindow.DEFAULTS.alpha < 0.3, 'ในหน้าต่างต้องโปร่งแต่ไม่หายไปเลย');
  assert.ok(SkinWindow.DEFAULTS.radius > 0.03 && SkinWindow.DEFAULTS.radius < 0.1);
});

test('ผิวไม่สว่างจ้า: สีผิวไม่ขาวเกิน, แสงสะท้อน (specular) ต่ำมาก และเงาไม่คมเป็นจุด', () => {
  const c = SkinWindow.DEFAULTS.color, r = (c >> 16) & 255, g = (c >> 8) & 255, b = c & 255;
  assert.equal(c, 0xF2C4A1, 'สีผิวตามที่ผู้ใช้กำหนด');
  assert.ok(r < 0xff && g < 0xd0 && b < 0xb0, 'สีผิวต้องไม่ขาวโพลน');   // ความสว่างรวมคุมด้วยตัวปรับความสว่างห้อง
  assert.ok(r > g && g > b, 'ยังเป็นโทนสีผิว');
  const s = SkinWindow.DEFAULTS.specular;
  assert.ok(((s >> 16) & 255) <= 0x10 && ((s >> 8) & 255) <= 0x10 && (s & 255) <= 0x10, 'specular ต้องต่ำมาก');
  assert.ok(SkinWindow.DEFAULTS.shininess <= 10);
  const m = new SkinWindow(THREE, {}).material;
  assert.equal(m.specular, SkinWindow.DEFAULTS.specular);
  assert.equal(m.shininess, SkinWindow.DEFAULTS.shininess);
});

test('onBeforeCompile แทรกตัวแปร/ฟังก์ชัน/สูตรหน้าต่างใน shader ของ MeshPhong และส่ง uniforms เข้าไป', () => {
  const w = new SkinWindow(THREE, {});
  const sh = SHADER();
  w.material.onBeforeCompile(sh);
  for (const u of ['uSwA', 'uSwB', 'uSwR', 'uSwSoft', 'uSwAlpha', 'uSwTint', 'uSwTintAmt', 'uSwOn']) {
    assert.ok(sh.uniforms[u] && sh.uniforms[u] === w.uniforms[u], u);
    assert.ok(sh.fragmentShader.includes(u), 'fragment ขาด ' + u);
  }
  assert.ok(sh.vertexShader.includes('varying vec3 vSkinWorld;') && sh.fragmentShader.includes('varying vec3 vSkinWorld;'));
  assert.ok(sh.vertexShader.includes('modelMatrix * vec4(transformed, 1.0)'), 'ต้องส่งพิกัดโลกของจุดบนผิว');
  assert.ok(sh.fragmentShader.includes('float swDist(vec3 p, vec3 a, vec3 b)'));
  assert.ok(sh.fragmentShader.includes('smoothstep(uSwR * (1.0 - uSwSoft), uSwR'));
  assert.ok(sh.fragmentShader.includes('if (!gl_FrontFacing) swW = 0.0;'), 'ด้านในของเปลือกผิวต้องทึบเสมอ');
  assert.ok(sh.fragmentShader.includes('diffuseColor.a = mix(1.0, uSwAlpha, swW);'));
  // โค้ดหน้าต่างต้องอยู่หลัง alphatest (หลัง diffuseColor ถูกสร้าง) และก่อนจบ main
  assert.ok(sh.fragmentShader.indexOf('#include <alphatest_fragment>') < sh.fragmentShader.indexOf('float swW'));
  assert.equal(w.material.customProgramCacheKey(), 'skin-window-v1');
});

test('shader ที่ไม่มีจุดแทรก: เตือนใน console ไม่ล้ม', () => {
  const w = new SkinWindow(THREE, {});
  const warns = [], orig = console.warn;
  console.warn = (...a) => warns.push(a.join(' '));
  try { w.material.onBeforeCompile({uniforms: {}, vertexShader: 'void main(){}', fragmentShader: 'void main(){}'}); } finally { console.warn = orig; }
  assert.equal(warns.length, 1);
  assert.match(warns[0], /SkinWindow/);
});

test('setSegment / clear / setOptions: อัปเดต uniforms (พิกัดโลก)', () => {
  const w = new SkinWindow(THREE, {});
  w.setSegment([1, 2, 3], [4, 5, 6]);
  assert.deepEqual([w.uniforms.uSwA.value.x, w.uniforms.uSwA.value.y, w.uniforms.uSwA.value.z], [1, 2, 3]);
  assert.deepEqual([w.uniforms.uSwB.value.x, w.uniforms.uSwB.value.y, w.uniforms.uSwB.value.z], [4, 5, 6]);
  assert.equal(w.uniforms.uSwOn.value, 1);
  w.setSegment([7, 8, 9]);                                      // ยังไม่มีเข็ม: เปิดหน้าต่างรอบจุดเจาะ
  assert.deepEqual([w.uniforms.uSwB.value.x, w.uniforms.uSwB.value.y, w.uniforms.uSwB.value.z], [7, 8, 9]);
  w.clear();
  assert.equal(w.uniforms.uSwOn.value, 0);
  w.setSegment(null);
  assert.equal(w.uniforms.uSwOn.value, 0);
  w.setOptions({radius: 0.08, soft: 5, alpha: 0.3, tint: 0xffffff, tintAmount: 0.2});
  assert.equal(w.uniforms.uSwR.value, 0.08);
  assert.equal(w.uniforms.uSwSoft.value, 0.95, 'soft ถูกจำกัดช่วง');
  assert.equal(w.uniforms.uSwAlpha.value, 0.3);
  assert.equal(w.uniforms.uSwTint.value.hex, 0xffffff);
  assert.equal(w.uniforms.uSwTintAmt.value, 0.2);
});

test('ค่าตั้งต้นกำหนดผ่านตัวสร้างได้ และ dispose ปล่อยวัสดุ', () => {
  const w = new SkinWindow(THREE, {radius: 0.07, alpha: 0.2, color: 0xaa8866});
  assert.equal(w.uniforms.uSwR.value, 0.07);
  assert.equal(w.uniforms.uSwAlpha.value, 0.2);
  assert.equal(w.material.color, 0xaa8866);
  w.dispose();
  assert.equal(w.material.disposed, true);
});