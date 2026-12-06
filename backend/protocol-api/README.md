Markdown
# Hardware & Software Protocol Schema Registry API & SDK

ระบบศูนย์กลางจัดการโครงสร้างโปรโตคอลการสื่อสาร (Schema Registry) ระหว่าง **3D Simulation Software**, **Tissue Resistance Model (Python)** และ **Haptic Device Hardware**

---

## 📌 โครงสร้างโปรเจกต์ (Project Structure)

```text
protocol-api/
├── main.py                # FastAPI Server หลักสำหรับบริหารจัดการ Schema
├── register_protocols.py  # สคริปต์สำหรับลงทะเบียน Trig Protocols (1, 2, 3)
├── tissue_model.py        # โมเดลคำนวณแรงต้านเนื้อเยื่อ (Tissue Resistance Model)
├── protocols.json         # ไฟล์เก็บข้อมูล Schema แบบถาวร (Persistence Data)
├── .gitignore             # กำหนดไฟล์ที่ไม่ต้องการ Push ขึ้น Git
└── protocol_sdk/          # Python Client Library (SDK) สำหรับโมดูลอื่นนำไปเรียกใช้
    ├── protocol_sdk/
    │   ├── __init__.py
    │   └── client.py
    └── setup.py
```
⚙️ การติดตั้งและการรันเซิร์ฟเวอร์ (API Setup)
1. ติดตั้ง Dependencies และเปิดใช้งาน FastAPI Server
```
DOS
# ติดตั้งแพ็กเกจที่จำเป็น
pip install fastapi uvicorn requests setuptools

# เริ่มรันเซิร์ฟเวอร์
uvicorn main:app --reload
```
```
API URL: http://127.0.0.1:8000

Interactive Docs (Swagger UI): http://127.0.0.1:8000/docs
```

2. ลงทะเบียนโปรโตคอลเริ่มต้น (Trig Protocols)
เปิด Terminal หน้าต่างใหม่ แล้วสั่งรันสคริปต์เพื่อบันทึกสคีมาเข้าสู่ระบบ:
```
DOS
python register_protocols.py
```
📦 การติดตั้งและเรียกใช้งาน Client SDK (protocol_sdk)
1. การติดตั้ง SDK
ติดตั้งแบบ Editable (สำหรับพัฒนาในเครื่อง local):
```
DOS
pip install -e ./protocol_sdk
```
ติดตั้งจาก GitHub Repository (สำหรับทีมงานท่านอื่น):
```
DOS
pip install git+[https://github.com/Rain-Code-SYS/protocol-api.git#subdirectory=protocol_sdk](https://github.com/Rain-Code-SYS/protocol-api.git#subdirectory=protocol_sdk)
```
2. ตัวอย่างการนำไปใช้ใน Tissue Resistance Model (tissue_model.py)
```Python
from protocol_sdk.client import ProtocolClient

# 1. เชื่อมต่อกับ FastAPI Server
client = ProtocolClient(base_url="[http://127.0.0.1:8000](http://127.0.0.1:8000)")

# 2. จำลองข้อมูล Telemetry จาก Haptic Device (firmware ชุดใหม่ส่ง DATA 10 ฟิลด์ @2000000 baud:
#    DATA;ts_ms;enc1;enc2;enc3;force_mN;voltage_mV;dac_raw;duty_x10;pwm_raw — ดู protocols.json และ docs/MIGRATION_SPEC.md)
#    ตัวอย่างด้านล่างใช้รูปแบบ Trig Protocol 2 (pitch;yaw;theta2;touch) แบบเดิมเพื่อสาธิต SDK เท่านั้น ไม่ใช่รูปแบบที่บอร์ดส่งจริงแล้ว
raw_serial_data = "0.0;15.0;10.0;1"

# 3. ถอดรหัสข้อความ String เป็น Dictionary ตาม Schema อัตโนมัติ
telemetry = client.parse_message("trig_protocol_2", raw_serial_data)
print("Parsed Telemetry:", telemetry)
# Output: {'pitch': 0.0, 'yaw': 15.0, 'theta2': 10.0, 'touch': 1}

# 4. นำค่าพิกัด/มุมไปคำนวณใน Tissue Resistance Model
theta2 = telemetry["theta2"]
touch = telemetry["touch"]

# ตัวอย่างการคำนวณค่าแรงต้านและ Control Gains
force = 15.0 * theta2 + 0.5 if touch == 1 else 0.0

# 5. แปลงข้อมูลคำสั่งเป็น String (Trig Protocol 3: แรงดัน V ค่าเดียว 0-3.3 V) — ปัจจุบันปิดเป็นค่าเริ่มต้น เพราะ firmware คุมแรงเอง (เปิดด้วย HAPTIC_SEND_V=1 หรือ toggle ใน Settings)
command_data = {"V": min(3.3, round(force * 0.1, 3))}
command_string = client.build_message("trig_protocol_3", command_data)
print("Command String:", command_string)
# Output: "1.505"
```

📋 สรุปรายการโปรโตคอลในระบบ (Protocol Reference)

Protocol ID : [trig_protocol_1,trig_protocol_2,trig_protocol_3]
ชื่อโปรโตคอล : [Simulation Practice Settings,Haptic Device Telemetry,Haptic Control Voltage Output]
รูปแบบ (Format) : [JSON,Delimited,Delimited]
Delimiter : [-,;,;]
รายละเอียดฟิลด์ : [[age, difficulty, case_type, practice_mode],[p, y, z, zdot, touch, bp, by],[V]]

## โมเดลร่างกายจริง (BodyParts3D)

```text
tools/build_anatomy.py    สร้าง static/anatomy/ จากไฟล์ OBJ ของ BodyParts3D (ลดโพลีกอน + แปลงเป็นพิกัดผู้ป่วยของซิม)
tools/bp3d_lib.py         ตัวช่วยอ่าน OBJ / ลดโพลีกอน / ตัดหน้าตัด
tools/anatomy_io.py       อ่านไฟล์ที่สร้างกลับเป็น numpy (ใช้ในเทสต์)
static/anatomy.js         โหลดและใช้ข้อมูลในเบราว์เซอร์ (จุดเจาะจากแนวซี่โครงจริง ปอด เมชห่อผิวสำหรับเลือกจุด)
static/procedure_room.js  ห้องทำหัตถการรอบเตียง (เตียง หมอน ผ้าคลุม โคมผ่าตัด แท่งเครื่องมือ เสาน้ำเกลือ จอมอนิเตอร์ เคาน์เตอร์ ประตู)
static/anatomy/           anatomy.json, anatomy.bin, ATTRIBUTION.txt
```

ข้อมูลกายวิภาค: BodyParts3D, © The Database Center for Life Science, CC Attribution 4.0 International
(https://dbarchive.biosciencedbc.jp/en/bodyparts3d/lic.html) ข้อมูลถูกดัดแปลงตามที่ระบุใน `static/anatomy/ATTRIBUTION.txt`
## รันเทสต์

```
# Python (ไม่ต้องติดตั้ง pytest; ตั้ง UTF-8 บน Windows กันข้อความไทยทำให้ print ล้ม)
set PYTHONUTF8=1
venv\Scripts\python.exe -m unittest discover tests

# JavaScript (ใน backend/protocol-api)
node --test
```

- `tests/test_anatomy_data.py` จะถูกข้ามถ้าไม่มี numpy (ใช้เฉพาะตอนสร้างข้อมูลกายวิภาค `tools/`)
- หลังแก้สูตรใน `tissue_model.py` ให้รัน `python -m tests.gen_haptic_vectors` เพื่อสร้าง `tests/haptic_vectors.json` ใหม่ แล้วรัน `node --test` เทียบ Python กับ JS
- เทสต์ end-to-end ใช้บอร์ดจำลอง `tests/fake_board.py` (ไม่ต้องมีฮาร์ดแวร์) ส่วนค่าสอบเทียบกับเครื่องจริงและการตัดสินใจอยู่ใน `docs/MIGRATION_SPEC.md` (§12-§15) และการแก้ firmware ใน `docs/FIRMWARE_ZERO_PATCH.md`

## Simulation: ตัวคูณการแทง, เคสสุ่ม, Replay
- Settings → "ระยะการแทงในโปรแกรม" ตั้งตัวคูณระยะเข็มที่เข้าตัว (ค่าเริ่มต้น 1.6) — firmware ยังคิดแรงจากระยะจริง
- แต่ละรอบสุ่มคนไข้: ข้างที่ปอดแฟบ น้ำ/ลม และ % ที่แฟบ (ผิวปอดข้างนั้นลึกขึ้น) เจาะข้างที่ไม่ป่วยถือว่าล้มเหลว
- ความลึกวัดตั้งฉากผิว (x·cos มุมเอียง) และปลายเข็มชนเมชปอดจริง
- Replay: ทุกรอบถูกบันทึกเป็น JSON ต่อบัญชี เปิดดูจากปุ่ม View ในหน้า History หรือโหลดไฟล์ `.json` ที่ดาวน์โหลดไว้ ดูรายละเอียดใน `docs/MIGRATION_SPEC.md` §16
