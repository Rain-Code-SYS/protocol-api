# MIGRATION_SPEC (Phase 0) — sync haptic needle simulator with low-level firmware reference

(เมื่อ approve จะบันทึกไฟล์นี้เป็น `backend/protocol-api/docs/MIGRATION_SPEC.md` ในขั้นแรกของ Phase 1; ตอนนี้อยู่ plan mode จึงเขียนที่นี่)

## 1. Context
Firmware ชุดใหม่ (STM32, USART2 2 Mbps) คำนวณแรงต้านเอง และส่ง telemetry `DATA;...` 10 ฟิลด์ที่ 500 Hz ส่วน backend/frontend เดิมยังใช้ 230400 baud, parser 4 ฟิลด์ (`ts;e1;e2;e3`), คำนวณแรงดัน V แล้วส่ง Trig3 กลับ, config/สูตร kinematics คนละชุดกับ reference และ Set Zero ไม่บอกมุมจริง เป้าหมาย: ทำให้ตรง reference (`reference/low-lvl/FINAL SOFTWARE-LOW-LVL/`, READ-ONLY) โดยไม่ทำให้ข้อมูลผู้ใช้เดิมพัง

## 2. สัญญา protocol (ยืนยันจาก firmware อ่านโค้ดแล้ว)
- USART2 PA2/PA3, **2,000,000 baud**, 8N1, ไม่มี flow control (`usart.c:43-51`; `comm_lib.py:8`)
- Board→Host: `DATA;ts_ms;enc1;enc2;enc3;force_mN;voltage_mV;dac_raw;duty_x10;pwm_raw\r\n` (`main.c:211`) ทุก ≥2 ms (`main.c:34,200`; 500 Hz คือเพดาน ไม่ได้ล็อกเป๊ะ); PONG มาก่อน DATA
  - สเกล host: force=mN/1000 N (0–12), volt=mV/1000 V (0–3.3, คำนวณจากแรง ไม่ใช่วัดจริง), duty=x10/10 %, dac 0–4095, pwm 0–8499
- Host→Board (`\n`, RX 64 B, overflow = ทิ้งบรรทัด `main.c:86-88`): `PING;<t_us>` → `PONG;<t_us>;<stm_tick_ms>` (payload เก็บได้ตัวล่าสุดตัวเดียว 48 B); `RESET_MEM` (prefix-match) → `Haptic_ResetMemory`
- Reader pattern (`comm_lib.py:7-113`): non-blocking `timeout=0`, `tx_queue` + lock + flush, อ่าน `in_waiting` ทั้งหมด, split `\n`, เก็บ DATA ล่าสุดต่อ poll, PONG/RAW_OTHER ส่งเป็น packet แยก; packet = `("DATA", 9-tuple)`, `("PONG",(sent_us,tick))`, `("RAW_OTHER",line)`; DATA ต้อง 10 parts, PONG 3 parts
- ping 50 Hz; RTT = (now_us − sent_us)/1000

## 3. สูตร (ยึด `encoder_debugger.py`)
- net = raw − offset; θ = net/cpr·2π; cpr yaw/pitch = 1600 (หลัง x4), Linear = 2400 (ดู §13)
- Linear: x_mm = θ·D/2, D = 19.01 mm (= π·D/cpr_linear = 0.025013 mm/count; Linear 2400 counts = 60.00 mm)
- Set Zero: offset = raw − home_counts; Yaw/Pitch home_counts = round(home_deg/360·cpr); Linear θ=2·home_mm/D → counts = round(θ/2π·cpr)
- Transform: pitch รอบ y แล้ว yaw รอบ z — `x1=x·cp+z·sp, z1=−x·sp+z·cp`; `x2=x1·cy−y1·sy, y2=x1·sy+y1·cy`; pivot (0,0,L_offset=0.01 m), ปลายเข็ม (0,0,L_offset+x) → R = Rz(yaw)·Ry(pitch) รอบจุดกำเนิด
- Pitch วัดจากแกนดิ่ง z (เข็มขนานพื้น = 90°), ตัวอย่าง config: Pitch home_val=90, offset 499
- Mapping (ค่าเริ่มต้นปัจจุบัน — สลับจาก reference ตาม §12): Enc_1=Linear_INS (TIM2 32-bit), Enc_3=Joint_YAW, Enc_2=Joint_PITCH (reference เดิม: Enc_2=Joint_YAW (TIM3), Enc_3=Joint_PITCH (TIM4))
- ความลึกจากผิวหนัง x = needle_mm/1000 − free_before (คงเดิม ตรวจกับสูตรใหม่)
- ค่าคงที่แหล่งเดียว: D=19.01, ENC_CPR=1600 (yaw/pitch), LINEAR_CPR=2400, L_OFFSET=0.01 (Python เป็นต้นทาง; JS สร้างค่าตรงกัน + เทสต์ล็อก)

## 4. สคีมา config ใหม่ + migration
```
{ "Joint_YAW":   {encoder_id:"Enc_3", cpr:1600, offset:int, home_val:0.0},
  "Joint_PITCH": {encoder_id:"Enc_2", cpr:1600, offset:int, home_val:90.0},
  "Linear_INS":  {encoder_id:"Enc_1", cpr:1600, offset:int, home_val:0.0} }
```
- API: `PUT /encoder/config` รับ home_val; `POST /encoder/zero/{joint}` รับ `{home_val?}` ตอบ `{offset, home_val, value(deg|mm)}`; `GET /encoder/state` เพิ่ม live deg/mm ต่อข้อต่อ + force/volt/dac/duty/pwm + rtt_ms
- Migration (โหลดแบบ lazy ตอนอ่าน ไม่แก้ DDL เพราะ `encoder_configs.data` เป็น JSON blob; `db.py` ไม่มี framework migration): ถ้าเจอ `ppr`/`Slider_MOTOR`/ไม่มี `home_val` → แปลงเป็นรูปใหม่ (ชื่อ/ช่อง map/cpr ตาม reference, home_val=0.0, offset เก่า **ทิ้งเป็น 0** เพราะ unit/zero ต่างความหมาย) + ตั้ง flag `needs_rezero=true` ให้ UI แจ้ง Set Zero ใหม่ ไม่ลบข้อมูลเดิม (เก็บ `legacy` ไว้ใน blob)
- `encoder_config.json` ที่ track ใน git ถูกอัปเดตเป็นค่า reference

## 5. ตารางเจ้าของไฟล์ (จาก gap-auditor)
| Agent | ไฟล์ / จุดหลัก |
|---|---|
| protocol-backend | `encoder_reader.py` (default baud :19, parse_line :44-62, read_data :64), `serial_bridge.py` (:21 BAUD, :39-53 parse, SEND_COMMANDS :24/:110), `main.py` (:266 baud, :336, :270-277 ingest, endpoint ping/telemetry), `protocols.json` (trig_protocol_2 :50-79 + เพิ่ม DATA/PING/PONG/RESET_MEM), `protocol_sdk/…/client.py` (:36 strict field count), `README` ของ SDK, tests: test_encoder.py, test_serial_bridge.py, telemetry_utils.py, test_lung_zone.py:117 |
| kinematics-core | `tissue_model.py` (PULLEY_PD_MM :45, AxisCalibration :47, calculate_kinematics :427, slider_counts/needle_travel_mm/depth_from_counts :442-459, process_encoder :500, V_MAX :28), `static/haptic_model.js` (:24-29 SLIDER_ZERO_AT_FULL_INSERTION, :191-243), `tests/gen_haptic_vectors.py`, `haptic_vectors.json`, **`tests/haptic_model.test.js` (ตอนนี้ไม่มี test เลย + เป็นสำเนาเก่า → เขียนใหม่ให้ `require` JS จริงและเทียบ vectors)**, test_tissue_model.py, test_haptic_vectors.py |
| calib-zero | `encoder_service.py` (DEFAULT_CONFIG :19-26, _merge_config :66-98, set_config :100, zero :122-133), `encoder_remote.py` (:31-44 DB), `db.py` (ไม่แตะ DDL), `encoder_config.json`, `main.py` endpoint `/encoder/config|zero` (:260-331, :420-433), tests: test_encoder_service.py, test_encoder_remote.py, test_encoder_config_link.py |
| frontend | `static/index.html`: Web Serial parser :861-990 (wsHandleLine :918), haptic send :867-917, Settings/Set Zero :787-848, :1001-1013, angle calc :1078-1088, SIM_YAW_OFFSET_DEG :1092-1112/:1478, i18n :632-655 |
| docs (ผม/qa) | README.md (:64-68 stale protocol 2, :79-82), DEPLOY.md (:20-29, "230400", อ้าง node --test ที่จริงไม่เทียบ) |
**ข้ามไฟล์ข้อมูลผู้ใช้**: users.json, sessions.json, attempts.json, app.db (attempts/sessions ถูก track ใน git — ห้ามแตะ)

## 6. จุดที่เจอเพิ่มและมีผลต่อสเปก
1. JS กับ Python **ไม่ตรงกันอยู่แล้ว**: JS บวก `sliderFullCounts()` (~60 mm) ส่วน Python ไม่ → ถูกแทนด้วย home_val ทั้งคู่
2. `node --test` ปัจจุบันไม่เทียบ JS↔Python จริง; `test_haptic_vectors.py` เทียบ Python กับไฟล์ที่ตัวเองสร้าง → ต้องสร้างเทสต์ JS ใหม่
3. **Firmware คำนวณแรงจาก `enc1` ดิบ ไม่มี offset** (`needle_haptic.c:149`) และไม่เคย `Encoder_Reset()`: Set Zero ฝั่ง Python ไม่ถูกส่งไป firmware → ความลึกที่ firmware ใช้คิดแรง นับจากบูต/รีเซ็ต ไม่ใช่จาก home ที่ผู้ใช้ตั้ง (ผลต่อแรงสัมผัสจริง)
4. Set Zero ฝั่ง host + `RESET_MEM` ไม่ผูกกัน; ไม่มี Python sender ของ RESET_MEM ใน reference
5. `fraction` 2 Mbps: Python `readline()` ต่อบรรทัดช้า/ไม่มี latest-wins → ย้ายไป poll แบบ comm_lib; Render mode: เบราว์เซอร์ถอดรหัสเต็มความเร็ว ส่ง `/encoder/ingest` ลดอัตรา (ปัจจุบัน 50 ms = 20 Hz) พร้อมฟิลด์ force/volt/rtt ใหม่ (ingest model ต้องขยาย)
6. `wsReadLoop` เคลียร์บัฟเฟอร์เมื่อ >4096 ตัวอักษร (อาจทิ้งบรรทัดดี) → ปรับเป็นตัดถึง `\n` ล่าสุด
7. Trig3: ตัดการส่งเป็นค่าเริ่มต้น (flag `HAPTIC_SEND_V` / checkbox เปิดได้); ส่วน host model สำหรับ touch/ปอด/คะแนน/Trig4 คงไว้ ใช้ depth จากสูตรใหม่; `process_encoder` ยังคืนค่า V ได้ แต่ bridge/browser ไม่เขียนกลับถ้า flag ปิด
8. Branch: auditor รายงานว่ามี `feat/lowlvl-sync` อยู่แล้ว ขณะที่ git status ตอนเริ่มบอก `main` → ตรวจก่อนสร้าง/สลับ; ห้าม force push
9. คำสั่งเทส: ไม่มี pytest config / package.json; ใช้ `venv\Scripts\python.exe -m pytest tests` (ต้องยืนยันว่า pytest ติดตั้งแล้ว ไม่งั้น unittest discover) และ `node --test`; pyserial/httpx ไม่อยู่ใน requirements.txt

## 7. ความเสี่ยง
- Port contention (serial_bridge / `/encoder/connect` / Web Serial / serial monitor) — ยังเป็นข้อจำกัด; ไม่แก้เกินสเปก
- บรรทัดขาดตอนเปิดพอร์ต: ทิ้งบรรทัดแรก + flush buffer; parser ต้องทน (นับ bad แต่ไม่ crash)
- ถ้ากด Set Zero ผิดจังหวะหลัง migration ผู้ใช้เก่าจะได้มุมเพี้ยน → UI banner `needs_rezero`
- ทิศบวก yaw/pitch ขึ้นกับสายเอนโค้ดเดอร์จริง ไม่มี sign flag ใน reference
- `haptic_vectors.json` (~16k บรรทัด) เปลี่ยนทั้งไฟล์ → diff ใหญ่ ต้อง commit แยก
- test_encoder_service/test_tissue_model มี assert ผูกกับค่าเก่า (2048/800/4096, zero 667, baud 115200/230400) ต้องเขียนใหม่

## 8. ข้อสมมติ/คำถามที่ต้องให้คุณยืนยัน (ก่อน Phase 1)
1. ทิศบวก yaw/pitch/linear ตรงกับฮาร์ดแวร์จริงตามสูตร reference (ไม่มี sign flag) — ยืนยัน/ต้องการ flag invert ต่อแกน?
2. **SIM_YAW_OFFSET_DEG=90**: สมมติว่าเกิดจากแกน yaw/ท่าเริ่มต้น — เมื่อใช้ get_transform ของ reference จะลบทิ้งและให้ home_val ตั้งท่า; ยืนยันว่า yaw=0 หมายถึงเข็มชี้ทิศไหนในฉาก 3D (ต้องดูฉากจริงตอน QA)
3. ข้อ 6.3: ให้ host ส่ง `RESET_MEM` พร้อมกับ Set Zero ของ Linear ไหม (reset x_max อย่างเดียว ไม่รีเซ็ต encoder ใน firmware) หรือปล่อยตามเดิมแล้วระบุเป็นข้อจำกัด? (ผมแนะนำ: เพิ่มปุ่ม/เรียก RESET_MEM ตอน Set Zero Linear แล้วจดข้อจำกัดเรื่อง firmware offset ไว้)
4. Migration: offset เก่า = 0 + บังคับให้ Set Zero ใหม่ (ตามที่ผมแนะนำ) ตกลงไหม?
5. ชื่อข้อต่อ `Slider_MOTOR` → `Linear_INS` ใน API/DB: แปลงชื่อเลย (แนะนำ) หรือรับทั้งสองชื่อชั่วคราว?
6. Trig3 flag: env var `HAPTIC_SEND_V=0` + toggle ใน Settings (default ปิด) — ตกลง?
7. ค่า D: 19.1 → 19.01 ทำให้ลึกเปลี่ยน ~0.5% และเวกเตอร์ทดสอบทั้งชุดเปลี่ยน — ยืนยัน
8. ให้สร้าง branch จาก main ใหม่ หรือใช้ `feat/lowlvl-sync` ที่มีอยู่?

## 9. แผน Phase 1 (หลัง approve) และการยืนยันผล
ลำดับ: เขียน MIGRATION_SPEC.md เข้า repo → สร้าง/สลับ branch → 4 agent เขียน (Sonnet) ขนาน ตามตารางเจ้าของไฟล์, คำขอข้ามเจ้าของลง `docs/HANDOFF.md` → qa-reviewer สร้าง fake STM32 (loopback/pty ปล่อย DATA 500 Hz, ตอบ PING/PONG, ทดสอบบรรทัดขาด/ขยะ) + รีวิว diff

Definition of Done / verification:
- grep ไม่เหลือ 230400/115200 ในโค้ด; เทสต์ล็อก baud = 2000000 ทุกจุด (reader, service default, bridge, API default)
- parser Python + JS: DATA 10 ฟิลด์, PONG, บรรทัดขาด/ขยะ; ฟิลด์ ts/enc1-3 อ่านได้เหมือนเดิม
- ไม่มีการเขียน V กลับบอร์ดเมื่อ flag ปิด (เทสต์ bridge + JS)
- เวกเตอร์: `gen_haptic_vectors.py` → `node --test` เทียบ JS=Python; ค่าอ้างอิงมือ Linear 2400 counts = π·19.01 = 60.00 mm (1731 counts = 43.08 mm), yaw/pitch 400 counts = 90°
- Set Zero round-trip: ตั้ง home_val แล้วค่าที่คืน/แสดง = home_val (deg และ mm); config เก่าโหลดได้ + needs_rezero
- รัน `venv\Scripts\python.exe -m pytest tests` และ `node --test` (ใน backend/protocol-api) ผ่านทั้งหมด + qa-reviewer รัน end-to-end กับ fake board
- รายงานทุก phase: ทำอะไร / ไฟล์ / ผลเทส / สิ่งที่ต้องตรวจกับฮาร์ดแวร์จริง (ทิศ yaw/pitch, home_val ที่ศูนย์จริง)

---
## 10. ภาคผนวกแก้สเปก (rev.2 — ตามคำสั่งผู้ใช้ก่อน Phase 1) — ทับข้อขัดแย้งกับ §3/§6/§8

### A) Linear zero ที่ hard stop, ตัด free_before
- firmware: x=0 คือผิวหนัง, x<0 คืออากาศ (`needle_haptic.c:149,168`) ไม่มี free_before
- Set Zero ของ Linear ทำที่ **จุดถอยสุด (hard stop)** ด้วย `home_val = -free_before = -10 mm` → default `Linear_INS.home_val = -10.0` (ไม่ใช่ 0.0 ใน §4)
  - home_counts = round(2·(-10)/19.01 /2π · 2400) = round(-10/0.025013) = **-402** (401.9) (ค่าอ้างอิงมือสำหรับเทสต์; ปัดตามสูตร round)
- ความลึก `x_mm = (raw - offset)·π·D/cpr + ...` = สูตร θ·D/2 ตรงๆ **ตัด `- free_before` ออก** จาก `depth_from_counts` (Python), JS `depthFromCounts`, และหน้า Simulation/`mechPoints`; `home_val` เป็นแหล่งเดียวของ offset ผิวหนัง
  - ระยะเข็มสำหรับวาด 3D: ปลายเข็ม = L_offset + (x_mm - home_val)/1000?  → **ต้องตรวจตอนทำ**: reference `encoder_debugger` วาดปลาย = L_offset + x_disp (x จาก home_val) ให้ใช้สูตรเดียวกับ reference แล้วระบุผลในรายงาน
  - `free_before` ใน TissueParams: คงเป็นเพียงค่า default ของ `home_val` ของ Linear (อ้างจุดเดียว) ไม่ใช้ในสูตรความลึกอีก; `free_after`/`needle_stroke` ตรวจให้สอดคล้อง
- โปรเจคแก้ firmware ไม่ได้ (reference READ-ONLY) → เขียน **`docs/FIRMWARE_ZERO_PATCH.md`** ร่างคำสั่งใหม่:
  - `ZERO_ENC;<counts>\n` → ตั้ง `enc1_val = <counts>` (ไม่ใช่รีเซ็ตเป็น 0) แล้ว `Haptic_ResetMemory()` (x_max/v/prev_x) เพื่อให้ firmware กับ host นับตรงกัน; parse เหมือน `PING;` (prefix match `ZERO_ENC;`, `strtol`, ตรวจ range, RX 64 B พอ)
  - host ส่ง `ZERO_ENC;<home_counts>` ตอน Set Zero ของ Linear (หลัง patch เท่านั้น — feature flag `FIRMWARE_ZERO_ENC=0` ค่าเริ่มต้นปิด; ปิด = ข้อจำกัดเดิมใน §6.3 และแสดงคำเตือนใน Settings)
  - เป็นเอกสารร่าง ยังไม่บังคับใช้/ไม่แตะ reference
- ทดแทน §8 ข้อ 3 (RESET_MEM ตอน Set Zero): ใช้ `RESET_MEM` เป็น fallback เมื่อ flag ปิด

### B) ตรวจบอร์ดรีเซ็ตจาก ts ถอยหลัง → needs_rezero
- encoder เริ่มนับ 0 ตอนบูต (offset ใน config จึงใช้ไม่ได้อีก) → host เทียบ `ts` ของ DATA ตัวติดกัน: ถ้า `ts < prev_ts - TS_RESET_MARGIN` (เช่น ถอยเกิน 1000 ms เพื่อกัน jitter/ล้ำลำดับ) ถือว่าบอร์ดรีเซ็ต
  - ตั้ง `needs_rezero=true` (ต่อผู้ใช้/ต่อ service), เพิ่ม `board_resets` counter + `reset_at`, บันทึกลง state; ล้างเมื่อ Set Zero ครบทุกข้อต่อ (หรือส่ง ZERO_ENC สำเร็จ)
  - ใช้ทั้ง Python reader/service และ Web Serial (JS) แล้วส่งสถานะขึ้น `/encoder/ingest`; แถบเตือนสีเด่นใน Settings + หน้า Simulation (th/en) "บอร์ดรีเซ็ต — กรุณา Set Zero ใหม่"
  - ts เป็น uint32 ms (wrap ~49.7 วัน): ตัดเงื่อนไข wrap ออกจากการตรวจ (ถอยแบบ wrap ไม่ใช่ reset จริง) ระบุในเทสต์
  - เทสต์: ฟีด ts 5000→20 ⇒ flag; ts ปกติ/ซ้ำ/ถอยเล็กน้อย ⇒ ไม่ flag; migrate config เก่า ⇒ flag เหมือนเดิม; Set Zero ⇒ ล้าง

### C) เกณฑ์ชั้นเนื้อเยื่อ = haptic_params ของ firmware (แหล่งเดียว)
- ค่าอ้างอิง (`needle_haptic.c:12-29`): `x_p=4.0, x_trans=12.0, x_pleura=25.0 mm, delta1=delta2=1.5 mm` (และ a/b, F_cut_fat ฯลฯ ของ firmware ไว้เป็นเอกสาร; host ใช้เฉพาะเกณฑ์ตำแหน่ง ไม่คำนวณแรง)
- host ใช้กำหนดโซน "ผิวหนัง/ไขมัน/กล้ามเนื้อ/เยื่อหุ้มปอด" สำหรับตรวจ touch/ปอด/คะแนน ใน `tissue_model.py` และ `haptic_model.js` จากค่าชุดเดียว (Python เป็นต้นทาง, JS ล็อกด้วยเวกเตอร์เทสต์); ปรับ/ตัดค่าที่ซ้ำใน age profile ของ host (ที่ขัดกับ 4/12/25/1.5) — **ตรวจตอนทำว่ากระทบ `x_lung`, `_validate_layout`, test_lung_zone แค่ไหน**
- **ข้อจำกัดที่ต้องจดใน docs/UI:** โปรไฟล์อายุ (เด็ก/ผู้ใหญ่ ฯลฯ) จาก Trig1 ส่งไป firmware ไม่ได้ (firmware ไม่มีคำสั่งตั้งพารามิเตอร์; `haptic_params` เป็นค่าคงที่ compile-time) → แรงที่รู้สึกเป็นโปรไฟล์เดียวเสมอ แม้โปรไฟล์อายุบน host เปลี่ยนเกณฑ์ตรวจ/คะแนน ให้ใช้ชุดเดียวกับ firmware เพื่อไม่ให้ภาพกับแรงไม่ตรงกัน

### ผลต่อ §8 (คำถาม)
- ข้อ 7 ขยาย: นอกจาก D 19.1→19.01 ยังเปลี่ยนนิยามศูนย์ Linear (home=-10 mm) และตัด free_before → เวกเตอร์ทดสอบเปลี่ยนทั้งชุด; ผู้ใช้เดิมต้อง Set Zero ใหม่ที่ hard stop (migration ตั้ง `needs_rezero=true` + home_val Linear = -10)
- คำถามยังเปิดอยู่: §8 ข้อ 1, 2, 4, 5, 6, 8 (ข้อ 3 ถูกแทนด้วย A)

---
## 11. การตัดสินใจของผู้ใช้ (FINAL — ทับ §8)
1. มี **sign flag ต่อแกน** (`invert: bool` ต่อข้อต่อ ใน config, default false; ใช้ในสูตร net = (raw-offset) * (-1 if invert)) ทั้ง Python/JS/UI Settings
2. หน้า Simulation: ท่า/ทิศปัจจุบัน "ถูกแล้ว" → รักษาท่าที่เห็นบนจอ Simulation เดิมไว้ (แม้จะลบ SIM_YAW_OFFSET_DEG ให้ผลลัพธ์ภาพเท่าเดิม โดยให้ home_val/transform ให้ท่าเดียวกัน). **หน้า Settings (mechPoints): ปลายเข็มต้องชี้ไปทาง -y** (ตอนท่าที่ตั้งศูนย์/ท่าอ้างอิงของภาพ) — ตรวจด้วยเทสต์/คำนวณเวกเตอร์ปลายเข็ม
3. (แทนด้วยข้อ A ใน §10)
4. config เก่า: offset=0 + needs_rezero=true — ตกลง
5. เปลี่ยนชื่อ Slider_MOTOR → Linear_INS เลย (รับชื่อเก่าเฉพาะตอน migrate)
6. Trig3: `HAPTIC_SEND_V` ค่าเริ่มต้นปิด + toggle ใน Settings — ตกลง
7. D=19.01 และนิยามศูนย์ Linear ใหม่ — ตกลง
8. ใช้ branch `feat/lowlvl-sync` ที่มีอยู่ (ปัจจุบันอยู่บนนี้ working tree สะอาด)

## 12. Decision: encoder mapping swapped vs reference (yaw=Enc_3, pitch=Enc_2)
- ค่าเริ่มต้น: Joint_YAW = Enc_3, Joint_PITCH = Enc_2, Linear_INS = Enc_1 (reference: yaw=Enc_2, pitch=Enc_3) — ต่างจาก reference โดยตั้งใจ
- เหตุผล: วัดจากเครื่องจริง (การเดินสาย encoder บนอุปกรณ์จริงสลับกัน)
- ใช้ทั้ง tissue_model.py, static/haptic_model.js, encoder_service.py DEFAULT_CONFIG, encoder_config.json; เทสต์ล็อกไว้ (tests/test_encoder_config_link.py DefaultMappingLockTests, tests/haptic_model.test.js)
- ยืนยันทิศ yaw แล้ว (ผู้ใช้): หมุนฐาน **ตามเข็มนาฬิกา** (มองจากด้านบน) ได้ Enc_3 ลดลง 147 counts (-33.1°) ซึ่งตรงกับ reference (yaw บวก = ทวนเข็ม) → Joint_YAW **ไม่ต้อง Invert** (ข้อสันนิษฐาน: มองจากด้านบน). pitch (Enc_2) ยังไม่ได้ทดสอบแยกแกน
- Linear stroke measured by user ~44 mm; needle_stroke=44, free_after=7 (superseded by §15: free_after=4, x_lung=30.5 mm); counts/mm calibration pending real-board measurement

## 13. Linear calibration: cpr 2400 (600 PPR x4)

- Linear encoder is E38-S6-600: 600 PPR x4 = **cpr 2400**, pulley D = 19.01 mm, belt 2GT -> pi*19.01/2400 = **0.025013 mm/count** (reference uses 1600 = 0.037326; Linear intentionally differs).
- Measured on the real device: hard stop ~-355 counts (-8.8 mm), full push ~+1370 counts (34.1 mm); stroke ~1731 counts = 43.1 mm vs vernier 44 mm.
- Linear home_val stays -10 mm: home_counts = round(2*(-10)/19.01/(2*pi)*2400) = **-402** (10/0.025013 = 401.9).
- Constants: `LINEAR_CPR = 2400` (tissue_model.py, JS mirror in static/haptic_model.js, encoder_service.py DEFAULT_CONFIG, encoder_config.json). `ENC_CPR = 1600` is kept for yaw/pitch.
- yaw/pitch cpr 1600 is **unverified** on hardware (do not change without measuring). Lock tests: test_tissue_model / test_encoder_service / haptic_model.test.js.
- Saved configs that already hold an explicit Linear cpr 1600 keep it until edited in Settings (re-Set Zero needed); legacy/old-format configs normalize to 2400.


## 14. Pitch invert default true + measured scale 4.214 counts/deg

- Measured on the real device with an inclinometer: Joint_PITCH (Enc_2) counts **decrease** when the arm bends down (tip lower, pitch from vertical increases). +66.65 deg (bent fully down) <-> e2 = -450; -39.9 deg (raised fully) <-> e2 = -1.
- Default `invert` is therefore **true for Joint_PITCH**; Joint_YAW stays false (CW rotation -> counts decrease matches the reference sign) and Linear_INS stays false. Applied in encoder_service.py DEFAULT_CONFIG, tissue_model.py axes, static/haptic_model.js axes, encoder_config.json; migrated/old configs get it via normalize_config (fills from DEFAULT_CONFIG). Set Zero with invert: offset = raw + home_counts (already handled in tissue_model.offset_for_zero / encoder_service.zero).
- Measured scale: 449 counts / 106.55 deg = **4.214 counts/deg** (cpr 1517 equivalent). cpr stays **1600** by user decision, so with 1600 the span reads 449/1600*360 = 101.0 deg, about 5% low vs the inclinometer. No cpr was changed.
- Recommendation: re-check later with a second independent reference (second inclinometer/protractor, or a known mechanical stop) before changing yaw/pitch cpr.
- Saved configs with an explicit pitch invert=false keep it until changed in Settings (re-Set Zero needed).
- Lock tests: tests/test_encoder_config_link.py PitchInvertDefaultTests, tests/haptic_model.test.js (default invert flags; 449-count span = +101.0 deg). Fake board: Trajectory.insertion pitch args are bend counts, Enc_2 carries the negative.

### §14.1 ข้อมูลวัด pitch ด้วยเครื่องวัดมุม (ผู้ใช้, อ้างอิงแนวระดับ/ขนานพื้นโลก)
- นิยาม: pitch (จากแกนดิ่ง) = 90° + ค่าที่เครื่องวัดมุมอ่าน (ก้ม = ปลายเข็มต่ำลง = อ่านบวก) — ข้อสมมติ: ด้านที่ทาบเครื่องวัดมุมขนานกับแกนเข็ม
- จุดวัด (e2 = Enc_2): เงยสุด -39.9° ↔ -1 | ขนานพื้น 0.0° ↔ -174 | ก้มสุด +66.65° ↔ -450
- ความชัน: เงย→ขนาน 4.336 counts/deg, ขนาน→ก้ม 4.141 counts/deg (เฉลี่ย 4.214; cpr 1600 = 4.444) — ไม่เป็นเส้นตรงเป๊ะ ±1° ที่จุดกลาง
- ที่ cpr 1600 และอ้างอิงท่าขนาน: ก้มสุดคลาด -4.5°, เงยสุดคลาด -1.0°; ที่ cpr 1517: ±1.2° — ผู้ใช้เลือกคง 1600 (ตัดสินใจใหม่ได้ภายหลัง)
- Set Zero ที่ท่าขนานพื้น: home_val = 90, invert=true → offset = raw + 400 = 226 (เครื่องนี้, ตอนวัด)

## 15. free_after 4 mm (was 8, then 7)

- free_after 4 mm (was 8, then 7): measured full push reaches ~33.0 mm depth (stroke ~1727 counts x 0.02488 mm/count = ~43.0 mm, minus 10 mm free travel before skin), so the lung zone (x_lung = 25 + 1.5 + 4 = **30.5 mm**) is reachable with ~2.5 mm margin; user decision. (With 7 mm, x_lung = 33.5 mm was never hit by a full push.)
- `needle_stroke` stays 0.044 and `_validate_layout` is unchanged (10 + 26.5 + 4 = 40.5 < 44; valid iff free_after < 7.5 mm). Thresholds 4/12/25/1.5 and all cpr unchanged.
- Applied in tissue_model.py and static/haptic_model.js (`free_after = 0.004`); haptic_vectors.json regenerated (sweep limited to 33 mm). Tests: test_lung_zone (max reachable ~33.0 mm computed from cpr/D, x_lung <= max_reach - 2 mm; Python + haptic_model.test.js), test_e2e_fake_board.test_full_push_enters_lung_zone (fake board pushes to 32 mm -> lung_hit).

## 16. Simulation realism (branch feat/sim-realism)
ตรรกะล้วนอยู่ใน `static/sim_logic.js` (เทสต์: `tests/sim_logic.test.js`, `tests/sim_step.test.js`)
1. **ตัวคูณการแทง (gain)** — ค่าเริ่มต้น 1.6 ปรับ 1.0–3.0 ที่ Settings (localStorage `sim.gain`) คูณเฉพาะส่วนที่เข็มเข้าตัว (ระยะ > 0)
   ใช้แค่ฝั่งภาพ/ตัดสินรอบ **firmware ไม่รู้จัก gain** (แรงคิดจากระยะจริง) จึงเลือก 1.6 ให้ตรงกับจุดเจาะตั้งต้น: เยื่อหุ้มปอดใน firmware ทะลุที่ ~26.5 มม. × 1.6 ≈ 42 มม. = ตำแหน่งเยื่อหุ้มปอดในเมชปอดจริงที่จุดนั้น
   ถ้าเปลี่ยนจุดเจาะ/ท่าคนไข้ ความหนาผนังอกต่างกัน แรงที่รู้สึกกับภาพจะคลาดเคลื่อนได้ (แก้จริงต้องแก้ firmware ให้รับค่าเกณฑ์ชั้นจาก host)
2. **ความลึกตั้งฉากผิว** — `xp = x·cos(tilt)` (tilt = มุมจากแนวตั้งฉากผิว) ใช้กับเกณฑ์ชั้นเนื้อเยื่อ, ลิมิตการเอียง, ความลึกที่บันทึก (`depth_mm`) และตัวเลขที่แสดง; การแตะผิว/ถอยพ้นผิวยังใช้ระยะตามแกนเข็ม
3. **ชนเมชปอดจริง** — ยิงรังสีจากจุดเจาะตามแกนเข็มกับเมชปอดในฉาก (`simRay`): ผิวปอด = จุดชน, เยื่อหุ้มปอด = หน้าผิวปอดปกติเท่าช่องว่างของโมเดลแรง (lung_mm − pleura_mm = 4 มม. ตามแกนเข็ม)
   ไม่มีฉาก 3D (หรือหน้าซ่อน) ใช้ระนาบแทน; เข็มที่พลาดปอดทั้งหมดไม่ชนปอด (ยังมีเยื่อหุ้มปอดแบบระนาบ)
4. **เคสสุ่มต่อรอบ** — ข้างที่ป่วย (ซ้าย/ขวา), ชนิด (น้ำ/ลม), % ปอดแฟบ 20–80 → ผิวปอดข้างนั้นถอยเข้าในจากผนังอก `recede = %·24 มม.` (`anatomy.lungRings(..., recede)`)
   เจาะข้างที่ไม่ป่วย = ล้มเหลว (`iSide`); เปลี่ยนจุดเจาะในรอบเดิมไม่สุ่มเคสใหม่ บันทึก `case` ลงผลรอบ
5. **Replay** — บันทึกท่าเข็มทั้งรอบ (≤ 20 Hz, ตัดเฟรมซ้ำ, ≤ 12,000 เฟรม) เป็น JSON `{v:1, kind:'needle-replay', gain, target, case, result, frames:[[t_ms, yaw, pitch, depth_raw_mm]]}`
   เก็บในตาราง `replays` ต่อบัญชี (`POST/GET/DELETE /replays`, ล่าสุด 100 รายการ/คน, ≤ 1.5 MB/ไฟล์) ผูกกับผลรอบด้วย `replay_id`
   เล่นซ้ำจากปุ่ม View ใน History, "ดู Replay รอบนี้" ในหน้า Simulation หรือเปิดไฟล์ `.json` เอง (ตัวเล่นรันตรรกะ/ฉากเดียวกับตอนทำจริง จึงเลื่อนไปเวลาใดก็ได้)

## 17. Pulley D back to 19.1 mm
D = 19.1 mm (was 19.01, §3/§13): 0.025013 mm/count, 2400 counts = 60.00 mm, Linear home -10 mm = **-400 counts** (earlier sections quoting 19.01 / -402 / 0.024884 are superseded).
Firmware `PULLEY_DIAMETER_MM` in needle_haptic.h must be changed to 19.1f together with `ENC1_CPR` 2400.0f, otherwise web depth and firmware force depth disagree by ~0.5%.

## 18. needle_stroke 38 mm and hard stop 5 mm before skin

- User update: the real needle now moves at most **38 mm** (`needle_stroke = 0.038`) and the hard stop is **5 mm** before the skin: Linear `home_val` = **-5 mm** (was -10), `free_before` = 5 mm, home_counts = round(-5/0.025013) = **-200** (`ZERO_ENC;-200`).
- Max depth from skin = 38 - 5 = 33 mm: pleura (26.5 mm) and lung (x_lung 30.5 mm, margin 2.5 mm) reachable; `_validate_layout` stays `free_before + x_lung < needle_stroke` (35.5 < 38).
- Applied in tissue_model.py / static/haptic_model.js (DEFAULT_HOME), encoder_service.py DEFAULT_CONFIG, encoder_config.json, tests (fake_board hard stop, e2e fixture, haptic_vectors regenerated).
- Existing users keep their saved Linear offset (computed for -10 mm): depth reads 5 mm too shallow until they press Set Zero at the hard stop again. Firmware patch (FIRMWARE_ZERO_PATCH.md): `ZERO_ENC;-200`.

## 19. Solid skin and bone in the simulation

- Bone solid: `simBoneRay` (index.html) raycasts from the puncture point along the needle axis against the rib/sternum/scapula/spine meshes (`G.ribs`); the needle tip cannot go past the bone (x clamped) and reaching it = failed attempt (`why = 'bone'`, messages simBone/iBone/coachBone). Checked on the real anatomy meshes: aiming at a rib hits at ~20-28 mm, 37 sampled points inside the 4th-6th intercostal zone (perpendicular) hit no bone.
- Skin solid: `SimLogic.barrelClearance/solidPose` (static/sim_logic.js) approximate the skin by the plane at the puncture point; if the syringe barrel (r 9 mm, 90-160 mm behind the tip) would sink below it (needle nearly parallel to the skin or pointing outward), insertion is blocked (x <= 0) and the needle is lifted onto the skin. Probe on the real meshes (18 sites in the 4th-6th intercostal zone x tilt 0-60 deg x 6 azimuths x depth 0/25/50 mm, 15 points on the barrel): 0 of 1944 poses put the barrel inside the torso mesh (curvature does not matter); the only intersections were with the arm hanging beside the torso at the mid-axillary (lateral) sites, so arms are treated as raised (not collided).
- Bone check covers the whole needle thickness: 5 parallel rays (centre + 4 at the 1.6 mm shaft radius), nearest hit wins.
- Tests: tests/sim_logic.test.js, tests/sim_step.test.js.

## 20. Mannequin: genital region removed, crotch smoothed

- The skin mesh of the BodyParts3D model had the male genitalia (protrusion up to ~50 mm over the surrounding surface at x 0.065-0.105 m, z -0.43..-0.29 m, |y| < 0.034 m). `tools/smooth_crotch.py` removes it: the target surface is built from the surrounding front skin (Laplace fill inside the box, so it joins the edge continuously) plus a 4 mm gentle mound; vertices of the skin mesh inside the window are moved onto it (all other meshes keep identical bytes; same vertex/face counts). Run `python tools/smooth_crotch.py` (needs numpy + scipy); `--check` reports whether a protrusion is left; `--preview DIR` writes before/after images (needs matplotlib). Re-run it after any regeneration with tools/build_anatomy.py.
- The window also covers the inguinal creases (the diagonal folds above the mound, |y| < 0.075 m, z -0.42..-0.27 m): the whole box is rebuilt from the surrounding skin, so the lower abdomen/groin reads as one smooth surface. Small residual artefacts remain only at the very top of the thigh gap (z about -0.41..-0.43 m, |y| about 0.04 m). Chest sites are unaffected (window is z < -0.245 m).

## 21. ผ้าคลุมผู้ป่วยตั้งแต่เอวลงไป (static/patient_drape.js)
- เหตุผล: เว็บใช้แสดงโชว์ต่อสาธารณะ (มีเด็กชม) จึงคลุมร่างกายส่วนล่างด้วยผ้าปูผืนเดียวแบบโรงพยาบาล
- สร้างจากจุดยอดผิวหุ่นจริง: แผนที่ความสูงผิวหน้า → ขึงข้ามซอก (max-filter) → เกลี่ย → +ช่องว่าง 4 มม. + ริ้วพับเชิงกำหนด (ไม่สุ่ม) ห้อยลงข้างเตียง 24 ซม. ชายผ้าไม่เท่ากัน ปลายผ้าเลยปลายเท้า ขอบบนที่เอว (z = -0.08) ม้วนพับ
- ขอบบนต่ำกว่าซี่โครงซี่ที่ 6 ด้านหน้า (z ≈ +0.09) กว่า 10 ซม. จึงไม่บังจุดเจาะ; ผ้าเป็นภาพอย่างเดียว (raycast ปิด, ไม่อยู่ใน G.pick/G.ribs) ไม่กระทบการชนผิว/กระดูก/ปอด
- แสดง/ซ่อนตามเลเยอร์ Skin; ทดสอบ: tests/patient_drape.test.js (ไม่ทะลุผิว/เบาะ, ขอบบน, ค่าไม่เพี้ยน)
- ยังไม่ได้ดูในเบราว์เซอร์จริง (ตรวจจากข้อมูลเมชและภาพเรนเดอร์จำลองเท่านั้น)
