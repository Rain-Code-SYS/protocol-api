// สโมคเทสต์การผูกโมเดลร่างกายจริงเข้ากับฉาก 3D ใน static/index.html: ดึงฟังก์ชันจริงจากไฟล์ไปรันกับ THREE จำลอง
// ตรวจว่า simAttachAnatomy สลับฉากครบ จุดเจาะตั้งต้นอยู่ในโซน และปอด/เตียงถูกสร้างตามโมเดลจริง (ไม่ใช่การตรวจภาพ)
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const Anatomy = require(path.join(__dirname, '..', 'static', 'anatomy.js'));
const SkinWindow = require(path.join(__dirname, '..', 'static', 'skin_window.js'));

const html = fs.readFileSync(path.join(__dirname, '..', 'static', 'index.html'), 'utf8').replace(/\r/g, '');

function extractFunction(name) {
  const start = html.indexOf('function ' + name + '(');
  assert.ok(start >= 0, 'ไม่พบ function ' + name);
  let i = html.indexOf('{', html.indexOf(')', start)), depth = 0;
  for (let j = i; j < html.length; j++) {
    const c = html[j];
    if (c === '{') depth++;
    else if (c === '}' && --depth === 0) return html.slice(start, j + 1);
  }
  throw new Error('วงเล็บไม่สมดุล: ' + name);
}

// ---- THREE จำลอง (เท่าที่ใช้) ----
class V3 {
  constructor(x = 0, y = 0, z = 0) { this.x = x; this.y = y; this.z = z; }
  clone() { return new V3(this.x, this.y, this.z); }
  applyQuaternion(q) { return q.rotate(this); }
  copy(v) { this.x = v.x; this.y = v.y; this.z = v.z; return this; }
  set(x, y, z) { this.x = x; this.y = y; this.z = z; return this; }
  normalize() { const m = Math.hypot(this.x, this.y, this.z) || 1; this.x /= m; this.y /= m; this.z /= m; return this; }
}
class Obj { constructor() { this.children = []; this.visible = true; this.position = new V3(); } add(o) { this.children.push(o); o.parent = this; } remove(o) { this.children = this.children.filter(c => c !== o); }
  traverse(fn) { fn(this); this.children.forEach(c => (c.traverse ? c.traverse(fn) : fn(c))); } }
const RY = -Math.PI / 2;                                   // patient.rotation.y
const rot = (v, s) => new V3(v.x * Math.cos(RY) + s * v.z * Math.sin(RY), v.y, -s * v.x * Math.sin(RY) + v.z * Math.cos(RY));
const quat = {rotate: v => rot(v, 1)};
const THREE = {
  Group: class extends Obj { constructor() { super(); this.quaternion = quat; } localToWorld(v) { return rot(v, 1); } worldToLocal(v) { return rot(v, -1); } updateMatrixWorld() {} },
  Mesh: class extends Obj { constructor(g, m) { super(); this.geometry = g; this.material = m; } },
  BufferGeometry: class { setAttribute() {} setIndex(i) { this.index = i; } computeVertexNormals() {} },
  BufferAttribute: class { constructor(a) { this.array = a; } },
  Float32BufferAttribute: class { constructor(a) { this.array = a; } },
  MeshBasicMaterial: class { constructor(o) { Object.assign(this, o); } },
  MeshPhongMaterial: class { constructor(o) { Object.assign(this, o); } },
  Vector3: V3, DoubleSide: 2, Color: class { constructor(h) { this.hex = h; } set(h) { this.hex = h; return this; } },
};

const dir = path.join(__dirname, '..', 'static', 'anatomy');
const A = new Anatomy(JSON.parse(fs.readFileSync(path.join(dir, 'anatomy.json'), 'utf8')), fs.readFileSync(path.join(dir, 'anatomy.bin')));

function makeSandbox() {
  const patient = new THREE.Group(), scene = new THREE.Group();
  const old = n => { const g = new THREE.Group(); g.tag = n; patient.add(g); return g; };
  const mat = (color, opacity) => ({color, opacity});
  const credit = {hidden: true, textContent: ''}, calls = [], roomCalls = [];
  const sandbox = {
    THREE, ANAT: null, console, Math, Float32Array,
    SIM_SITE: Anatomy.SITE, simApplyLight() {}, SkinWindow, SKIN_WINDOW: {radius: 0.055, soft: 0.55, alpha: 0.14, tint: 0xdff0ff, tintAmount: 0.6}, SKIN_WINDOW_AT_TARGET: true,
    $: id => (id === 'simCredit' ? credit : {}),
    simRender: () => calls.push('render'),
    document: {createElement: () => ({getContext: () => ({})})},
    ProcedureRoom: {
      layout: o => { roomCalls.push(o); return {lamp: {}}; },
      build: (T, L, o) => { const g = new T.Group(); g.name = 'room-' + roomCalls.length; g.built = o; return g; },
    },
    simGL: {
      patient, scene, mat, skinMat: () => mat(0xf1c9a8, 0.3), lungMat: mat(0xe58a9a, 0.8), lungMm: 7, userPicked: false,
      skin: old('skin'), body: old('body'), ribs: old('ribs'), zone: old('zone'), lungs: old('lungs'),
      target: (() => { const g = new THREE.Group(); g.add(new THREE.Mesh(null, {color: 1, transparent: false})); g.add(new THREE.Mesh(null, {color: 2, transparent: false})); return g; })(),
      bed: new THREE.Mesh(null, null), ray: {origin: null, dir: null, set(o, d) { this.origin = o; this.dir = d; }, intersectObject(obj) {
        this.picked = obj; return [{point: new V3(this.origin.x + this.dir.x * 0.3, this.origin.y + this.dir.y * 0.3, this.origin.z + this.dir.z * 0.3)}]; }},
    },
    simTarget: null, SIM_PICK_ANYWHERE: true, simReplay: null, SIM_LUNG_INSET_MM: 30.5, SimLogic: require('../static/sim_logic.js'),
  };
  sandbox.tubeGeo = rings => ({rings});
  scene.updateMatrixWorld = () => {};
  vm.createContext(sandbox);
  const code = ['simAttachAnatomy', 'simBuildLungs', 'simSetTarget', 'simHit', 'simBuildRoom']
    .map(extractFunction).join('\n') + '\nfunction simSiteOk(p){ return ANAT.siteOk(p, SIM_SITE); }\nfunction skinNormal(p){ return ANAT.skinNormal(p); }';
  vm.runInContext(code, sandbox);
  return {sandbox, credit, calls, roomCalls};
}

test('simAttachAnatomy สลับฉากเป็นโมเดลจริง: ผิว/กระดูก/อวัยวะ/โซน/เมชเลือกจุด/เตียง/เครดิต', () => {
  const {sandbox, credit, calls} = makeSandbox();
  vm.runInContext('simAttachAnatomy', sandbox)(A);
  const G = sandbox.simGL, P = G.patient;
  assert.equal(vm.runInContext('ANAT', sandbox), A);
  assert.ok(G.skin.geometry && !G.skin.tag);                       // ผิวใหม่ (ไม่ใช่กลุ่มเดิม)
  assert.ok(!P.children.some(c => c.tag), 'ชิ้นส่วนสูตรเดิมต้องถูกถอดออกหมด');
  for (const part of [G.skin, G.body, G.ribs, G.zone, G.lungs, G.pick]) assert.ok(P.children.includes(part));
  assert.equal(G.pick.visible, false);
  assert.equal(G.zone.children.length, 2);
  assert.equal(G.lungs.children.length, 2);                        // organs + lungsDyn
  assert.equal(G.lungMm, -1);                                      // บังคับสร้างปอดใหม่ในเฟรมถัดไป
  assert.equal(G.bed.position.z, A.landmarks.backX - 0.01);
  assert.equal(credit.hidden, false);
  assert.match(credit.textContent, /BodyParts3D/);
  assert.ok(calls.includes('render'));
});

test('จุดเจาะตั้งต้นหลังสลับโมเดล: ยิงรังสีกับเมชห่อผิว อยู่ในโซน และเวกเตอร์ตั้งฉากเป็นพิกัดโลก', () => {
  const {sandbox} = makeSandbox();
  vm.runInContext('simAttachAnatomy', sandbox)(A);
  const T = vm.runInContext('simTarget', sandbox), G = sandbox.simGL;
  assert.ok(T, 'ต้องมี simTarget');
  assert.equal(T.site, true);
  assert.equal(G.ray.picked, G.pick, 'ต้องยิงกับเมชห่อผิว ไม่ใช่ผิวที่มีแขน');
  assert.ok(Math.abs(Math.hypot(...T.N) - 1) < 1e-9);
  const d = A.defaultSite(-1, 75), S = G.patient.localToWorld(new V3(...d.point));
  assert.ok(Math.hypot(T.S[0] - S.x, T.S[1] - S.y, T.S[2] - S.z) < 1e-9);
  assert.ok(T.S[1] < 0, 'ด้านขวาของผู้ป่วย = -Y ในโลก');
  assert.ok(T.N[2] < 0.6, 'ผนังอกด้านข้าง: ปกติไม่ชี้ขึ้นตรงๆ');
});

test('ไม่เขียนทับจุดเจาะที่ผู้ใช้เลือกไว้แล้ว', () => {
  const {sandbox} = makeSandbox();
  sandbox.simGL.userPicked = true;
  vm.runInContext('simAttachAnatomy', sandbox)(A);
  assert.equal(vm.runInContext('simTarget', sandbox), null);
});

test('simBuildLungs (โมเดลจริง): สร้างปอดซ้าย/ขวาลง lungsDyn และจำค่า recede; ข้างที่แฟบมีเมชปกติซ่อนไว้เพิ่ม', () => {
  const {sandbox} = makeSandbox();
  vm.runInContext('simAttachAnatomy', sandbox)(A);
  vm.runInContext('simBuildLungs', sandbox)(0);
  const G = sandbox.simGL;
  assert.equal(G.lungsDyn.children.length, 2);
  assert.equal(G.lungMm, 0); assert.equal(G.lungMmR, 0);
  assert.equal(G.lungMeshes.length, 2); assert.equal(G.baseLungMeshes.length, 2);
  vm.runInContext('simBuildLungs', sandbox)(0, 14);               // ปอดขวาแฟบ 14 มม.
  assert.equal(G.lungsDyn.children.length, 3);                     // ล้างของเดิมก่อนสร้างใหม่ + เมชปกติ (ซ่อน) ของข้างที่แฟบ
  assert.equal(G.lungMm, 0); assert.equal(G.lungMmR, 14);
  assert.equal(G.baseLungMeshes[1], G.lungMeshes[1]);              // ข้างปกติ (ซ้าย, sd=+1) ใช้เมชเดียวกัน
  assert.notEqual(G.baseLungMeshes[0], G.lungMeshes[0]);           // ข้างขวาแฟบ: เมชปกติแยก และซ่อน
  assert.equal(G.baseLungMeshes[0].visible, false);
});

test('ห้องทำหัตถการ: สร้างตามหลังผู้ป่วยจริงและโปรไฟล์ขา แทนเตียงเดิม และสร้างใหม่โดยถอดห้องเดิมออก', () => {
  const {sandbox, roomCalls} = makeSandbox();
  const G = sandbox.simGL;
  vm.runInContext('simBuildRoom', sandbox)();                       // ก่อนโหลดโมเดลจริง: ผังตั้งต้น
  assert.equal(roomCalls.length, 1);
  assert.equal(roomCalls[0].backX, undefined);
  assert.equal(G.bed.visible, false, 'เตียงเดิมต้องถูกซ่อน');
  const first = G.room;
  assert.ok(G.scene.children.includes(first));
  vm.runInContext('simAttachAnatomy', sandbox)(A);                  // หลังโหลดโมเดลจริง: สร้างห้องใหม่
  assert.equal(roomCalls.length, 2);
  assert.equal(roomCalls[1].backX, A.landmarks.backX);
  assert.equal(roomCalls[1].env, A.manifest.env);
  assert.ok(G.room !== first && G.scene.children.includes(G.room));
  assert.ok(!G.scene.children.includes(first), 'ห้องเดิมต้องถูกถอดออก');
  assert.equal(typeof G.room.built.canvas, 'function');             // ตัวสร้างพื้นผิวภาพ (จอมอนิเตอร์/นาฬิกา/เงา)
});

test('ผิวทึบแสง: ใช้วัสดุ SkinWindow, วาดหลังอวัยวะภายใน, วงเป้าหมาย/โซนเจาะวาดหลังผิว', () => {
  const {sandbox} = makeSandbox();
  vm.runInContext('simAttachAnatomy', sandbox)(A);
  const G = sandbox.simGL;
  assert.ok(G.skinWin instanceof SkinWindow);
  assert.equal(G.skin.material, G.skinWin.material);
  assert.equal(G.skin.renderOrder, 5);
  const inner = [...G.ribs.children, ...G.lungs.children[0].children];
  assert.ok(inner.length > 40 && inner.every(m => (m.renderOrder || 0) < 5), 'อวัยวะภายในต้องวาดก่อนผิว');
  for (const grp of [G.target, G.zone]) grp.traverse(c => {
    if (c.material) { assert.equal(c.renderOrder, 10); assert.equal(c.material.transparent, true); }
  });
  assert.equal(G.zone.children.length, 2);
});

test('simRender: หน้าต่างรอบเข็มตามจุดเจาะ/ปลายเข็ม และเปิดรอบจุดเจาะเมื่อยังไม่มีเข็ม (SKIN_WINDOW_AT_TARGET)', () => {
  const line = html.split('\n').find(l => l.includes('if (G.skinWin) {'));
  assert.ok(line, 'ไม่พบบรรทัดที่อัปเดตหน้าต่างใน simRender');
  const run = (d, atTarget) => {
    const calls = [], G = {skinWin: {setSegment: (a, b) => calls.push(['seg', a, b]), clear: () => calls.push(['clear'])}};
    const T = {S: [1, 2, 3]}, tip = d ? [4, 5, 6] : T.S;
    vm.runInNewContext(line, {G, d, T, tip, SKIN_WINDOW_AT_TARGET: atTarget});
    return calls;
  };
  assert.deepEqual(run({u: 1}, true), [['seg', [1, 2, 3], [4, 5, 6]]]);
  assert.deepEqual(run({u: 1}, false), [['seg', [1, 2, 3], [4, 5, 6]]]);
  assert.deepEqual(run(null, true), [['seg', [1, 2, 3], [1, 2, 3]]]);
  assert.deepEqual(run(null, false), [['clear']]);
});

test('ค่า SKIN_WINDOW ใน index.html: specular ต่ำ ไม่ทำให้ผิวมันวาว', () => {
  const m = /const SKIN_WINDOW = (\{[^;]*\});/.exec(html);
  assert.ok(m, 'ไม่พบ SKIN_WINDOW');
  const cfg = vm.runInNewContext('(' + m[1].replace(/\/\/[^\n]*/g, '') + ')');
  assert.ok(cfg.shininess <= 10);
  for (const sh of [16, 8, 0]) assert.ok(((cfg.specular >> sh) & 255) <= 0x10);
  assert.ok(cfg.radius > 0.03 && cfg.alpha > 0 && cfg.alpha < 0.7);
});

test('index.html โหลด skin_window.js ก่อนใช้งาน และไม่มีผ้าคลุมผู้ป่วยในห้อง', () => {
  assert.ok(html.includes('<script src="/static/skin_window.js"></script>'));
  assert.ok(html.indexOf('/static/skin_window.js') < html.indexOf('function simAttachAnatomy'));
  assert.ok(!/kind: 'drape'/.test(fs.readFileSync(path.join(__dirname, '..', 'static', 'procedure_room.js'), 'utf8')));
});
test('index.html โหลด patient_drape.js ก่อนใช้ และผ้าคลุมไม่อยู่ในกลุ่มที่ใช้ยิงรังสี (G.pick/G.ribs)', () => {
  assert.ok(html.includes('<script src="/static/patient_drape.js"></script>'));
  assert.ok(html.indexOf('/static/patient_drape.js') < html.indexOf('function simAttachAnatomy'));
  assert.ok(/G\.drape\.visible = simLayers\.skin/.test(html));
});

test('ตัวปรับความสว่างห้อง: มีแถบเลื่อนใน Settings, คูณความสว่างไฟทุกดวงจากค่าตั้งต้น และสีผิว F2C4A1', () => {
  assert.ok(/id="simLight"[^>]*type="range"|type="range" id="simLight"/.test(html));
  const lights = [{isLight: true, intensity: 0.7, userData: {}}, {isLight: true, intensity: 0.5, userData: {}}, {isLight: false, intensity: 9, userData: {}}];
  const sb = {simGL: {scene: {traverse: fn => lights.forEach(fn)}}, simLightK: 0.5};
  vm.runInNewContext(extractFunction('simApplyLight') + ';simApplyLight(); sb.k = 1;', Object.assign(sb, {sb}));
  assert.ok(Math.abs(lights[0].intensity - 0.35) < 1e-9 && Math.abs(lights[1].intensity - 0.25) < 1e-9);
  assert.equal(lights[2].intensity, 9);
  sb.simLightK = 1; vm.runInNewContext(extractFunction('simApplyLight') + ';simApplyLight();', sb);
  assert.ok(Math.abs(lights[0].intensity - 0.7) < 1e-9, 'กลับไปค่าเดิมได้ ไม่สะสม');
  assert.ok(/color: 0xF2C4A1/.test(html));
});
