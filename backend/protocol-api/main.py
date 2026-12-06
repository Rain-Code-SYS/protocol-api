from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator
from typing import Dict, List, Literal, Optional
import json
import math
import time
import os

from protocol_sdk.client import ProtocolClient
import threading

from auth_service import AuthError, AuthService
from db import Database
from encoder_reader import BAUD_RATE
from encoder_remote import DbEncoderService, EncoderHub
from encoder_service import EncoderService, list_serial_ports
from tissue_model import TissueResistanceModel

app = FastAPI(
    title="Hardware/Software Protocol Schema API",
    description="API สำหรับจัดการและแชร์โครงสร้าง JSON Protocol Schemas",
    version="1.1.0"
)


@app.exception_handler(RequestValidationError)
async def _validation_error_handler(request, exc: RequestValidationError):
    """422 แบบเดิม แต่ตัด 'input'/'ctx' ออก: ค่า NaN/Inf ที่ถูกปฏิเสธจะทำให้ JSON ตอบกลับพัง (กลายเป็น 500)"""
    errors = [{k: v for k, v in e.items() if k in ("type", "loc", "msg")} for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": errors})


# อนุญาตให้ UI (ที่เสิร์ฟจาก Flask :5000 หรือเปิดไฟล์ตรงๆ) ยิง request ข้าม origin มาที่ backend นี้ได้
EXTRA_ORIGINS = [o.strip() for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5000",
        "http://127.0.0.1:5000",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "null",  # กรณีเปิด index.html จากไฟล์โดยตรง (file://)
        *EXTRA_ORIGINS,
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)

DB_FILE = "protocols.json"
SESSIONS_FILE = "sessions.json"

def load_db() -> Dict[str, dict]:
    if os.path.exists(DB_FILE):
        with open(DB_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

def save_db(data: Dict[str, dict]) -> None:
    with open(DB_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def load_sessions() -> List[dict]:
    if os.path.exists(SESSIONS_FILE):
        with open(SESSIONS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []

def save_sessions(data: List[dict]) -> None:
    with open(SESSIONS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

# Schema/session ของโปรโตคอลยังเก็บเป็นไฟล์ JSON (protocols.json อยู่ใน Git อยู่แล้ว ส่วน sessions.json เป็นแค่ log ชั่วคราว)
protocols_db: Dict[str, dict] = load_db()
sessions_db: List[dict] = load_sessions()

# ใช้ SDK สำหรับ decode/encode โดยอ่าน Schema จาก protocols_db ในหน่วยความจำ (ไม่ยิง HTTP กลับมาที่ตัวเอง)
sdk_client = ProtocolClient()

# ข้อมูลที่ต้องอยู่ถาวร (บัญชีผู้ใช้ + ประวัติ /attempts) เก็บในฐานข้อมูล:
# ตั้ง DATABASE_URL = PostgreSQL บนคลาวด์ / ไม่ตั้ง = SQLite ไฟล์ app.db ในเครื่อง
database = Database()
auth = AuthService(database)

# คีย์ผู้ดูแล: ถ้าตั้ง ADMIN_KEY ไว้ การเพิ่ม/ลบ Schema (POST/DELETE /protocols) ต้องส่ง header X-Admin-Key
# (กันคนแปลกหน้าลบโปรโตคอลบนเว็บสาธารณะ) ไม่ตั้ง = ไม่ตรวจ (ใช้ในเครื่อง)
ADMIN_KEY = os.environ.get("ADMIN_KEY", "")

def require_admin(x_admin_key: Optional[str] = Header(default=None)):
    if ADMIN_KEY and x_admin_key != ADMIN_KEY:
        raise HTTPException(status_code=403, detail="ต้องใช้คีย์ผู้ดูแล")

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
STATIC_INDEX = os.path.join(STATIC_DIR, "index.html")
# ไฟล์ฝั่งเบราว์เซอร์ที่หน้าเว็บโหลด เช่น /static/haptic_model.js (โมเดลแรงสะท้อนกลับที่รันในเครื่องผู้ใช้)
if os.path.isdir(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# อ่านเอนโค้ดเดอร์ + config สำหรับหน้า Settings (ไม่เปิดพอร์ตเองจนกว่าจะเรียก /encoder/connect)
encoder_service = EncoderService()           # โหมดเครื่องเดียว: บริดจ์/เครื่องแล็บที่เปิดพอร์ตฝั่งเซิร์ฟเวอร์ (เรียกโดยไม่ล็อกอิน)
encoder_hub = EncoderHub(database)           # โหมดเว็บ: เบราว์เซอร์ของแต่ละบัญชีอ่านบอร์ดเอง (Web Serial) แล้วส่งมา /encoder/ingest

# โมเดลสำหรับคำนวณท่าเข็ม/ความลึกให้หน้า Simulation (ใช้เฉพาะ pose() ที่ไม่มี side effect)
sim_model = TissueResistanceModel()
sim_lock = threading.Lock()

def decode_with_schema(protocol_id: str, value: int) -> Dict[str, int]:
    if protocol_id not in protocols_db:
        raise HTTPException(status_code=404, detail=f"Protocol '{protocol_id}' not found")
    # ป้อน Schema ล่าสุดเข้า cache ของ SDK เพื่อเลี่ยงการเรียก HTTP กลับมาที่ตัวเอง
    sdk_client._cache[protocol_id] = protocols_db[protocol_id]
    return sdk_client.decode_bitfield(protocol_id, value)

class FieldSchema(BaseModel):
    name: str
    data_type: str
    byte_length: Optional[int] = None
    description: Optional[str] = None
    # --- เฉพาะ format_type == "bitfield" ---
    bit_offset: Optional[int] = Field(default=None, ge=0)
    bit_width: Optional[int] = Field(default=None, ge=1)
    max_value: Optional[int] = Field(default=None, ge=0)

class ProtocolSchema(BaseModel):
    protocol_id: str
    name: str
    version: str
    format_type: str
    delimiter: Optional[str] = ";"
    prefix: Optional[str] = None  # ตัวนำหน้าข้อความ (เช่น DATA) ของ firmware_* schema
    bit_width: Optional[int] = Field(default=None, ge=1)  # ความกว้างรวมของ bitfield (เช่น 7)
    fields: List[FieldSchema]

    @model_validator(mode="after")
    def validate_bitfield(self):
        """ตรวจความถูกต้องของ Schema แบบ bitfield ก่อนบันทึก (ผิดจะตอบ 422)"""
        if self.format_type.lower() != "bitfield":
            return self

        if self.bit_width is None:
            raise ValueError("bitfield schema ต้องระบุ bit_width รวม")

        names = [f.name for f in self.fields]
        if len(names) != len(set(names)):
            raise ValueError("ชื่อฟิลด์ซ้ำกันใน bitfield schema")

        used = 0  # bitmask ของบิตที่ถูกใช้ไปแล้ว ไว้ตรวจการทับซ้อน
        for f in self.fields:
            if f.bit_offset is None or f.bit_width is None:
                raise ValueError(f"ฟิลด์ '{f.name}' ต้องระบุ bit_offset และ bit_width")
            if f.bit_offset + f.bit_width > self.bit_width:
                raise ValueError(
                    f"ฟิลด์ '{f.name}' ล้นความกว้างรวม {self.bit_width} บิต"
                )
            if f.max_value is not None and f.max_value > (1 << f.bit_width) - 1:
                raise ValueError(
                    f"ฟิลด์ '{f.name}' มี max_value {f.max_value} เกินที่ {f.bit_width} บิตเก็บได้"
                )
            mask = ((1 << f.bit_width) - 1) << f.bit_offset
            if used & mask:
                raise ValueError(f"ฟิลด์ '{f.name}' ใช้บิตทับกับฟิลด์อื่น")
            used |= mask
        return self

def schema_to_dict(schema: ProtocolSchema) -> dict:
    """แปลงเป็น dict สำหรับเก็บลง protocols.json (ตัดคีย์ bit_* ที่ไม่เกี่ยวข้องกับ delimited ออก)"""
    data = schema.model_dump()
    if data["format_type"].lower() != "bitfield":
        data.pop("bit_width", None)
        for f in data["fields"]:
            for key in ("bit_offset", "bit_width", "max_value"):
                f.pop(key, None)
    return data

@app.get("/")
def read_root():
    """เสิร์ฟหน้าเว็บ (static/index.html) จากโดเมนเดียวกับ API; ถ้าไม่มีไฟล์ก็ตอบสถานะ"""
    if os.path.exists(STATIC_INDEX):
        return FileResponse(STATIC_INDEX)
    return {"status": "online", "message": "Protocol Schema API Ready"}

@app.get("/health")
def health():
    return {"status": "online"}

@app.post("/protocols", dependencies=[Depends(require_admin)])
def save_protocol(schema: ProtocolSchema):
    protocols_db[schema.protocol_id] = schema_to_dict(schema)
    save_db(protocols_db)  # บันทึกลงไฟล์ protocols.json ถาวร
    return {"status": "success", "protocol_id": schema.protocol_id}

@app.get("/protocols")
def list_protocols():
    return list(protocols_db.values())

@app.get("/protocols/{protocol_id}")
def get_protocol(protocol_id: str):
    if protocol_id not in protocols_db:
        raise HTTPException(status_code=404, detail="Protocol not found")
    return protocols_db[protocol_id]

@app.delete("/protocols/{protocol_id}", dependencies=[Depends(require_admin)])
def delete_protocol(protocol_id: str):
    if protocol_id not in protocols_db:
        raise HTTPException(status_code=404, detail="Protocol not found")
    del protocols_db[protocol_id]
    save_db(protocols_db)  # บันทึกการอัปเดตลงไฟล์ protocols.json
    return {"status": "success", "message": f"Protocol '{protocol_id}' deleted"}

# =========================================================================
# รับข้อมูลจริง (runtime) จาก UI — Trig Protocol 1 (INT 7 บิตแบบอัดบิต)
# =========================================================================
class Trig1Ingest(BaseModel):
    value: int
    procedure: Optional[str] = None

@app.post("/protocols/trig_protocol_1/ingest")
def ingest_trig1(body: Trig1Ingest):
    """รับค่าที่ UI ส่งมา (เช่น {"value": 41, "procedure": "thoracentesis"}),
    แกะบิตตาม Schema trig_protocol_1 แล้วเก็บเป็น session"""
    try:
        settings = decode_with_schema("trig_protocol_1", body.value)
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))

    session = {
        "protocol_id": "trig_protocol_1",
        "raw_value": body.value,
        "procedure": body.procedure,
        "settings": settings,
    }
    sessions_db.append(session)
    save_sessions(sessions_db)

    print(f"[Trig1] 0b{body.value:07b} ({body.value}) proc={body.procedure} -> {settings}")
    return {"ok": True, "settings": settings, "procedure": body.procedure}

# =========================================================================
# รับสถานะโดนปอดจาก tissue_model — Trig Protocol 4 (bitfield 1 บิต: 1 = โดนปอด, 0 = ไม่โดน)
# =========================================================================
class Trig4Ingest(BaseModel):
    value: int

@app.post("/protocols/trig_protocol_4/ingest")
def ingest_trig4(body: Trig4Ingest):
    """รับ {"value": 1} หรือ {"value": 0} แล้วแกะตาม Schema trig_protocol_4 เก็บเป็น session"""
    try:
        settings = decode_with_schema("trig_protocol_4", body.value)
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))

    session = {
        "protocol_id": "trig_protocol_4",
        "raw_value": body.value,
        "settings": settings,
    }
    sessions_db.append(session)
    save_sessions(sessions_db)

    print(f"[Trig4] lung_hit={settings['lung_hit']}")
    return {"ok": True, "settings": settings}

@app.get("/sessions")
def list_sessions():
    return sessions_db

# =========================================================================
# เอนโค้ดเดอร์ (หน้า Settings): config, ค่าสด, Set Zero, เชื่อมต่อ Serial
# =========================================================================
class EncoderJointConfig(BaseModel):
    encoder_id: Optional[str] = None
    cpr: Optional[int] = Field(default=None, ge=1)
    home_val: Optional[float] = Field(default=None, allow_inf_nan=False)
    invert: Optional[bool] = None
    offset: Optional[int] = Field(default=None, ge=-2 ** 32, le=2 ** 32)   # เบราว์เซอร์ส่งหลัง Set Zero ฝั่งตัวเอง (ไม่ยก needs_rezero)

class EncoderZeroBody(BaseModel):
    home_val: Optional[float] = Field(default=None, allow_inf_nan=False)   # ไม่ระบุ = ใช้ home_val ใน config

class EncoderConnectBody(BaseModel):
    port: Optional[str] = None                  # ไม่ระบุ = เลือกให้เองเมื่อเครื่องเห็นพอร์ตเดียว
    baud: int = Field(default=BAUD_RATE, ge=1)

_I32 = 2 ** 31
_RAW_MAX = 2 ** 20                                # dac/pwm: ค่าดิบของ timer/DAC 12-16 bit

class EncoderIngest(BaseModel):
    """ค่าที่เบราว์เซอร์อ่านจากบอร์ด (Trig Protocol 2: timestamp;enc1;enc2;enc3)"""
    timestamp: int = Field(ge=-_I32, le=2 ** 32)   # ts เป็น uint32 ms
    enc1: int = Field(ge=-_I32, le=_I32)
    enc2: int = Field(ge=-_I32, le=_I32)
    enc3: int = Field(ge=-_I32, le=_I32)
    bad_lines: Optional[int] = Field(default=None, ge=0, le=_I32)
    last_raw: Optional[str] = Field(default=None, max_length=200)
    ts: Optional[int] = Field(default=None, ge=-_I32, le=2 ** 32)   # ts ของ DATA (uint32 ms) ถ้าไม่ส่งใช้ timestamp
    force_N: Optional[float] = Field(default=None, ge=0, le=20, allow_inf_nan=False)
    voltage_V: Optional[float] = Field(default=None, ge=0, le=5, allow_inf_nan=False)
    dac_raw: Optional[int] = Field(default=None, ge=0, le=_RAW_MAX)
    duty_pct: Optional[float] = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    pwm_raw: Optional[int] = Field(default=None, ge=0, le=_RAW_MAX)
    rtt_ms: Optional[float] = Field(default=None, ge=0, le=1e7, allow_inf_nan=False)
    board_resets: Optional[int] = Field(default=None, ge=0, le=_I32)

def _bearer(authorization: Optional[str]) -> Optional[str]:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None

def optional_user(authorization: Optional[str] = Header(default=None)) -> Optional[str]:
    """ไม่ส่ง token = None (โหมดเครื่องเดียวแบบเดิม); ส่ง token ที่ใช้ไม่ได้ = 401"""
    token = _bearer(authorization)
    if token is None:
        return None
    user = auth.verify(token)
    if user is None:
        raise HTTPException(status_code=401, detail="กรุณาเข้าสู่ระบบ")
    return user

def current_user(authorization: Optional[str] = Header(default=None)) -> str:
    """dependency: คืนคีย์ผู้ใช้จาก token ไม่งั้นตอบ 401"""
    user = auth.verify(_bearer(authorization))
    if user is None:
        raise HTTPException(status_code=401, detail="กรุณาเข้าสู่ระบบ")
    return user

def _enc(user: Optional[str]) -> EncoderService:
    """ล็อกอินแล้ว = สถานะเอนโค้ดเดอร์ของบัญชีนั้น, ไม่ล็อกอิน = ตัวกลางของเครื่อง (เดิม)"""
    return encoder_hub.get(user) if user else encoder_service

@app.get("/encoder/state")
def encoder_state(user: Optional[str] = Depends(optional_user)):
    """config (encoder_id/cpr/offset/home_val/invert) + ค่า deg/mm ต่อข้อต่อ + force/volt/dac/duty/pwm/rtt + ค่า raw ล่าสุดของ Enc_1..3 + สถานะการเชื่อมต่อ"""
    return _enc(user).state()

@app.get("/encoder/ports")
def encoder_ports(user: Optional[str] = Depends(optional_user)):
    """พอร์ต Serial ฝั่งเซิร์ฟเวอร์ (โหมดเว็บไม่มี: เบราว์เซอร์เลือกพอร์ตเอง)"""
    return {"ports": [] if user else list_serial_ports()}

@app.put("/encoder/config")
def encoder_set_config(body: Dict[str, EncoderJointConfig], user: Optional[str] = Depends(optional_user)):
    try:
        cfg = _enc(user).set_config({k: v.model_dump(exclude_none=True) for k, v in body.items()})
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))
    return {"ok": True, "config": cfg}

@app.post("/encoder/zero/{joint}")
def encoder_zero(joint: str, body: Optional[EncoderZeroBody] = None, user: Optional[str] = Depends(optional_user)):
    try:
        res = _enc(user).zero(joint, body.home_val if body else None)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"ไม่รู้จักข้อต่อ '{joint}'")
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))
    except RuntimeError as err:
        raise HTTPException(status_code=409, detail=str(err))
    return {"ok": True, "joint": joint, **res}

@app.post("/encoder/connect")
def encoder_connect(body: EncoderConnectBody, user: Optional[str] = Depends(optional_user)):
    try:
        _enc(user).connect(body.port, body.baud)
    except RuntimeError as err:
        raise HTTPException(status_code=503, detail=str(err))
    return {"ok": True, "port": _enc(user).state()["port"]}

@app.post("/encoder/disconnect")
def encoder_disconnect(user: Optional[str] = Depends(optional_user)):
    _enc(user).disconnect()
    return {"ok": True}

@app.post("/encoder/ingest")
def encoder_ingest(body: EncoderIngest, user: str = Depends(current_user)):
    """เบราว์เซอร์ส่งค่าล่าสุดจากบอร์ดมาเก็บเป็นสถานะของบัญชีนี้ (ใช้กับหน้า Simulation / Set Zero)"""
    encoder_hub.get(user).ingest(
        body.ts if body.ts is not None else body.timestamp, body.enc1, body.enc2, body.enc3,
        body.bad_lines, body.last_raw, body.force_N, body.voltage_V, body.dac_raw, body.duty_pct,
        body.pwm_raw, body.rtt_ms, body.board_resets)
    return {"ok": True}

# =========================================================================
# บัญชีผู้ใช้: สมัคร / ล็อกอิน / ออกจากระบบ (ใช้ Bearer token ใน header Authorization)
# =========================================================================
class RegisterBody(BaseModel):
    email: str = Field(max_length=254)
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)

class LoginBody(BaseModel):
    login: str = Field(max_length=254)          # อีเมล หรือชื่อผู้ใช้
    password: str = Field(max_length=256)

def _auth_http_error(err: AuthError) -> HTTPException:
    return HTTPException(status_code=err.status, detail={"code": err.code, "message": str(err)})

@app.post("/auth/register")
def auth_register(body: RegisterBody):
    try:
        return auth.register(body.email, body.username, body.password)
    except AuthError as err:
        raise _auth_http_error(err)

@app.post("/auth/login")
def auth_login(body: LoginBody):
    try:
        return auth.login(body.login, body.password)
    except AuthError as err:
        raise _auth_http_error(err)

@app.post("/auth/logout")
def auth_logout(authorization: Optional[str] = Header(default=None)):
    auth.logout(_bearer(authorization))
    return {"ok": True}

@app.get("/auth/me")
def auth_me(user: str = Depends(current_user)):
    return {"username": auth.display_name(user)}

class AttemptIn(BaseModel):
    date: int                                   # epoch ms
    procedure: str
    age: str
    difficulty: str
    caseType: str
    mode: str
    score: int = Field(ge=0, le=100)            # คะแนนรวม: สำเร็จ = คะแนนมุมแทง, ไม่สำเร็จ (โดนปอด) = 0
    seconds: float = Field(ge=0)
    result: Literal["success", "failed"]
    angle: int = Field(ge=0, le=100)            # คะแนนมุมแทง ณ ตอนเข็มแตะผิว
    depth_mm: float
    force_feedback: bool = False
    issues: List[str] = Field(default_factory=list)   # รหัสข้อผิดพลาด/ข้อแนะนำของรอบนี้ เช่น iTilt, iLung, iTime
    case: Optional[dict] = None                 # เคสสุ่มของรอบ: {kind, side, collapsePct, recedeMm}
    replay_id: Optional[int] = None             # replay ของรอบนี้ (ตาราง replays) ใช้เปิดเล่นซ้ำจากหน้า History

# ---- Replay: บันทึกท่าเข็มทั้งรอบเป็น JSON ต่อบัญชี (ตาราง replays) ----
REPLAY_MAX_BYTES = 1_500_000      # ต่อไฟล์
REPLAY_MAX_FRAMES = 12000
REPLAY_KEEP = 100                 # เก็บล่าสุดต่อผู้ใช้ (กันฐานข้อมูลบวม)

class ReplayIn(BaseModel):
    data: dict

def _check_replay(d: dict) -> dict:
    """ตรวจโครงสร้าง replay แบบเบา ๆ (เนื้อหา frame ต้องเป็นตัวเลข 4 ช่องเรียงเวลา) แล้วคืน meta สำหรับรายการ"""
    frames = d.get("frames")
    if d.get("kind") != "needle-replay" or d.get("v") != 1 or not isinstance(frames, list) or not 1 <= len(frames) <= REPLAY_MAX_FRAMES:
        raise HTTPException(status_code=422, detail="replay ไม่ถูกต้อง")
    prev = -1.0
    for f in frames:
        if (not isinstance(f, list) or len(f) != 4
                or not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in f) or f[0] < prev):
            raise HTTPException(status_code=422, detail="replay ไม่ถูกต้อง")
        prev = f[0]
    res = d.get("result") if isinstance(d.get("result"), dict) else {}
    return {"startedAt": d.get("startedAt"), "durationMs": frames[-1][0], "procedure": d.get("procedure"), "difficulty": d.get("difficulty"),
            "score": res.get("score"), "result": res.get("result")}

@app.post("/replays")
def save_replay(body: ReplayIn, user: str = Depends(current_user)):
    meta = _check_replay(body.data)
    raw = json.dumps(body.data, ensure_ascii=False, separators=(",", ":"))
    if len(raw.encode("utf-8")) > REPLAY_MAX_BYTES:
        raise HTTPException(status_code=413, detail="replay ใหญ่เกินไป")
    database.execute("INSERT INTO replays (user_id, created, meta, data) VALUES (?, ?, ?, ?)",
                     (user, int(time.time() * 1000), json.dumps(meta, ensure_ascii=False), raw))
    new_id = database.query_one("SELECT MAX(id) FROM replays WHERE user_id = ?", (user,))[0]
    database.execute("DELETE FROM replays WHERE user_id = ? AND id NOT IN (SELECT id FROM replays WHERE user_id = ? ORDER BY id DESC LIMIT ?)",
                     (user, user, REPLAY_KEEP))
    return {"ok": True, "id": new_id}

@app.get("/replays")
def list_replays(user: str = Depends(current_user)):
    rows = database.query("SELECT id, created, meta FROM replays WHERE user_id = ? ORDER BY id", (user,))
    return [{"id": r[0], "created": r[1], **json.loads(r[2])} for r in rows]

@app.get("/replays/{replay_id}")
def get_replay(replay_id: int, user: str = Depends(current_user)):
    row = database.query_one("SELECT data FROM replays WHERE id = ? AND user_id = ?", (replay_id, user))
    if row is None:
        raise HTTPException(status_code=404, detail="ไม่พบ replay")
    return json.loads(row[0])

@app.delete("/replays/{replay_id}")
def delete_replay(replay_id: int, user: str = Depends(current_user)):
    database.execute("DELETE FROM replays WHERE id = ? AND user_id = ?", (replay_id, user))
    return {"ok": True}

@app.post("/attempts")
def save_attempt(body: AttemptIn, user: str = Depends(current_user)):
    database.execute(  # ผูกผลกับเจ้าของบัญชี เก็บถาวรในฐานข้อมูล
        "INSERT INTO attempts (user_id, data) VALUES (?, ?)",
        (user, json.dumps(body.model_dump(), ensure_ascii=False)),
    )
    count = database.query_one("SELECT COUNT(*) FROM attempts WHERE user_id = ?", (user,))[0]
    return {"ok": True, "count": count}

@app.get("/attempts")
def list_attempts(user: str = Depends(current_user)):
    """ส่งเฉพาะผลของผู้ใช้ที่ล็อกอินอยู่ (เรียงตามลำดับที่บันทึก)"""
    rows = database.query("SELECT data FROM attempts WHERE user_id = ? ORDER BY id", (user,))
    return [json.loads(r[0]) for r in rows]

@app.get("/simulation/pose")
def simulation_pose(user: Optional[str] = Depends(optional_user)):
    """ท่าเข็มปัจจุบันจากเอนโค้ดเดอร์ล่าสุด: pitch/yaw, depth_mm, pleura_mm, lung_mm + สถานะสตรีม
    ล็อกอินแล้วใช้ค่าและ config ของบัญชีนั้น ไม่ล็อกอินใช้ตัวกลางของเครื่อง (เดิม)"""
    svc = _enc(user)
    model, lock = (svc.sim_model, svc.sim_lock) if isinstance(svc, DbEncoderService) else (sim_model, sim_lock)
    st = svc.state()
    with lock:
        if model._applied_encoder_config != st["config"]:
            model.apply_encoder_config(st["config"])  # PPR / Set Zero / การสลับเอนโค้ดเดอร์จากหน้า Settings
        raw = st["raw"]
        pose = model.pose(raw["Enc_1"], raw["Enc_2"], raw["Enc_3"])
    live = st["connected"] and st["age_ms"] is not None and st["age_ms"] < 1500
    return {**pose, "connected": st["connected"], "live": live, "needs_rezero": st["needs_rezero"], "board_resets": st["board_resets"]}

@app.on_event("shutdown")
def _close_encoder():
    encoder_service.disconnect()