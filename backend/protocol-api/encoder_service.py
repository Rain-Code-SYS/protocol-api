"""บริการเอนโค้ดเดอร์ฝั่ง backend สำหรับหน้า Settings (แทนส่วน I/O ของ encoder_debugger.py)

- อ่านสตรีม DATA (ts;enc1..3;force;volt;dac;duty;pwm) + PING/PONG ด้วย EncoderStreamReader.poll() ใน thread แยก เก็บเฉพาะค่าล่าสุด
- เก็บ/โหลด config ของแต่ละข้อต่อ (encoder_id, cpr, offset, home_val, invert) ใน encoder_config.json (migrate รูปแบบเก่า ppr/Slider_MOTOR ตอนโหลด)
- ไม่เปิดพอร์ตเองตอนสตาร์ตเซิร์ฟเวอร์: ต้องสั่ง connect เพราะพอร์ต Serial เปิดได้ทีละโปรแกรม
  (ไม่งั้นจะแย่งพอร์ตกับ serial_bridge.py / encoder_debugger.py)
"""
import copy
import json
import math
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import encoder_reader
from encoder_reader import EncoderStreamReader, env_flag

try:  # ค่าเดียวกับ reader (single source) ถ้า reader ใหม่ยังไม่มาก็ใช้ค่าตามสัญญา
    from encoder_reader import BAUD_RATE
except ImportError:  # pragma: no cover
    BAUD_RATE = 2000000

CONFIG_FILE = "encoder_config.json"
ENCODERS = ("Enc_1", "Enc_2", "Enc_3")
JOINTS = ("Joint_YAW", "Joint_PITCH", "Linear_INS")
JOINT_UNITS = {"Joint_YAW": "deg", "Joint_PITCH": "deg", "Linear_INS": "mm"}
LEGACY_JOINT_NAMES = {"Slider_MOTOR": "Linear_INS"}   # รับชื่อเก่าเฉพาะตอน migrate
PULLEY_PD_MM = 19.01
ENC_CPR = 1600          # yaw/pitch (ยังไม่ยืนยัน)
LINEAR_CPR = 2400       # Linear: encoder E38-S6-600 (600 PPR x4) ต่างจาก reference
TS_RESET_MARGIN_MS = 1000
MAX_HOME_ABS = 1e6             # |home_val| สูงสุด (deg/mm) กัน overflow/ค่าเพี้ยน
PING_PERIOD_S = 0.02            # ~50 Hz
# ค่าตั้งต้นตาม reference (encoder_debugger / encoder_config.json) + home_val ตาม MIGRATION_SPEC §10
DEFAULT_CONFIG: Dict[str, Dict[str, Any]] = {
    "Joint_YAW": {"encoder_id": "Enc_3", "cpr": ENC_CPR, "offset": 0, "home_val": 0.0, "invert": False},
    "Joint_PITCH": {"encoder_id": "Enc_2", "cpr": ENC_CPR, "offset": 0, "home_val": 63.5, "invert": True},
    "Linear_INS": {"encoder_id": "Enc_1", "cpr": LINEAR_CPR, "offset": 0, "home_val": -10.0, "invert": False},
}


# ล็อกค่าฮาร์ดแวร์: encoder_id / cpr / home_val / invert ยึดตาม DEFAULT_CONFIG เสมอ (หน้า Settings ไม่ให้ผู้ใช้แก้แล้ว)
# จะเปลี่ยนค่าเหล่านี้ให้แก้ DEFAULT_CONFIG ด้านบน; offset ยังเก็บต่อผู้ใช้ (ตั้งโดย Set Zero) | ENCODER_UNLOCK=1 = ปลดล็อก (ใช้ตอนทดสอบ/ปรับเทียบ)
LOCKED_FIELDS = ("encoder_id", "cpr", "home_val", "invert")
HARDWARE_LOCKED = not env_flag("ENCODER_UNLOCK")


def _apply_lock(cfg: Dict[str, Dict[str, Any]]) -> None:
    if HARDWARE_LOCKED:
        for joint, item in cfg.items():
            for f in LOCKED_FIELDS:
                item[f] = DEFAULT_CONFIG[joint][f]


def _finite_or_none(v: Any) -> Any:
    """NaN/Inf ทำให้ JSON ตอบกลับพัง -> ส่ง None แทน"""
    return None if isinstance(v, float) and not math.isfinite(v) else v


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def home_counts(joint: str, home_val: float, cpr: int) -> int:
    """จำนวน count ของ home_val (สูตรตามสัญญา: deg -> h/360*cpr ; mm -> (2h/D)/(2pi)*cpr)"""
    if JOINT_UNITS[joint] == "mm":
        return int(round((2.0 * home_val / PULLEY_PD_MM) / (2.0 * math.pi) * cpr))
    return int(round(home_val / 360.0 * cpr))


def joint_value(joint: str, net: float, cpr: int) -> float:
    """net counts -> deg / mm"""
    theta = net / cpr * 2.0 * math.pi
    return theta * PULLEY_PD_MM / 2.0 if JOINT_UNITS[joint] == "mm" else math.degrees(theta)


def _is_old_format(loaded: Dict[str, Any]) -> bool:
    if any(k in loaded for k in LEGACY_JOINT_NAMES):
        return True
    for j in JOINTS:
        src = loaded.get(j)
        if isinstance(src, dict) and ("ppr" in src or "home_val" not in src):
            return True
    return False


def normalize_config(loaded: Any) -> Tuple[Dict[str, Dict[str, Any]], bool, Optional[Dict[str, Any]]]:
    """แปลง config ที่โหลดมา (ไฟล์/DB, รูปแบบใหม่หรือเก่า) -> (joints, needs_rezero, legacy)

    - รูปแบบเก่า (ppr / Slider_MOTOR / ไม่มี home_val): ใช้ค่า reference, offset=0, needs_rezero=True, เก็บของเดิมไว้ใน legacy
    - รูปแบบใหม่: เก็บเฉพาะค่าที่ผ่านการตรวจ (ค่าเสียใช้ค่าตั้งต้น) — idempotent
    """
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if not isinstance(loaded, dict):
        return cfg, True, None
    legacy = loaded.get("legacy") if isinstance(loaded.get("legacy"), dict) else None
    if _is_old_format(loaded):
        old = {k: v for k, v in loaded.items() if k not in ("legacy", "needs_rezero")}
        return cfg, True, (legacy or old)
    for joint, item in cfg.items():
        src = loaded.get(joint)
        if not isinstance(src, dict):
            continue
        if src.get("encoder_id") in ENCODERS:
            item["encoder_id"] = src["encoder_id"]
        cpr = src.get("cpr")
        if _is_num(cpr) and cpr >= 1 and float(cpr).is_integer():
            item["cpr"] = int(cpr)
        if _is_num(src.get("offset")):
            item["offset"] = int(src["offset"])
        hv = src.get("home_val")
        if _is_num(hv) and math.isfinite(hv) and abs(hv) <= MAX_HOME_ABS:
            item["home_val"] = float(hv)
        if isinstance(src.get("invert"), bool):
            item["invert"] = src["invert"]
    encs = [c["encoder_id"] for c in cfg.values()]
    if len(set(encs)) != len(encs):   # ไฟล์พัง: ใช้การจับคู่ตาม reference
        for j in cfg:
            cfg[j]["encoder_id"] = DEFAULT_CONFIG[j]["encoder_id"]
    _apply_lock(cfg)
    needs = loaded.get("needs_rezero")
    return cfg, (needs if isinstance(needs, bool) else False), legacy


def _is_ts_wrap(prev: int, ts: int) -> bool:
    """ts เป็น uint32 (หรือ int32 จาก ingest) ล้นรอบ: ค่าก่อนหน้าอยู่ใกล้ขอบ แล้วค่าใหม่กลับไปใกล้ 0 — ไม่ใช่บอร์ดรีเซ็ต"""
    return any(b - 60000 <= prev <= b and ts < 60000 for b in (2 ** 31, 2 ** 32))


def _port_sort_key(device: str):
    """เรียง COM3 ก่อน COM16 (ตามเลข ไม่ใช่ตามตัวอักษร)"""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", device)]


def list_serial_ports() -> List[Dict[str, str]]:
    """พอร์ต Serial ที่เครื่องเห็นอยู่ ณ ตอนนี้ [{device, description}] — คืน [] ถ้าไม่มี pyserial"""
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    ports = []
    for p in list_ports.comports():
        desc = p.description if p.description and p.description != "n/a" else ""
        ports.append({"device": p.device, "description": desc})
    return sorted(ports, key=lambda p: _port_sort_key(p["device"]))


class EncoderService:
    def __init__(self, config_file: str = CONFIG_FILE):
        self.config_file = config_file
        self.lock = threading.Lock()
        self.needs_rezero = True
        self.legacy: Optional[Dict[str, Any]] = None
        self._zeroed = set()   # ข้อต่อที่ Set Zero แล้วตั้งแต่ needs_rezero ถูกยก
        self._prev_ts = None   # ts ล่าสุดที่เคยเห็น (คงไว้ข้ามการ connect + เก็บใน config) ใช้ตรวจบอร์ดรีเซ็ตตอนไม่ได้เสียบ
        self.config = self._load()
        self.raw = {e: 0 for e in ENCODERS}
        self.timestamp = None
        self.last_rx = None  # เวลา (monotonic) ที่ได้รับตัวอย่างล่าสุด
        self.force_N = self.voltage_V = self.duty_pct = None
        self.dac_raw = self.pwm_raw = None
        self.rtt_ms = None
        self.board_resets = 0
        self.reset_at = None
        self.port = None
        self.baud = None
        self.error = None
        self.samples = 0       # จำนวนตัวอย่างที่แกะได้ตั้งแต่เชื่อมต่อ
        self.bad_lines = 0     # จำนวนบรรทัดที่ได้รับแต่แกะไม่ได้
        self.last_raw = None   # บรรทัดที่แกะไม่ได้ล่าสุด (ตัดสั้น)
        self._connected = False
        self._thread = None
        self._stop = None
        self._reader = None

    # ---------- config ----------
    def _load(self) -> Dict[str, Dict[str, Any]]:
        loaded = None
        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
            except (OSError, json.JSONDecodeError):
                loaded = None
        return self._apply_loaded(loaded)

    def _apply_loaded(self, loaded: Any) -> Dict[str, Dict[str, Any]]:
        cfg, self.needs_rezero, self.legacy = normalize_config(loaded)
        lt = loaded.get("last_ts") if isinstance(loaded, dict) else None
        self._prev_ts = int(lt) if _is_num(lt) and 0 <= lt <= 2 ** 32 else None
        return cfg

    @staticmethod
    def _merge_config(loaded: Any) -> Dict[str, Dict[str, Any]]:
        return normalize_config(loaded)[0]

    def _blob(self, cfg: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        blob: Dict[str, Any] = copy.deepcopy(cfg)
        blob["needs_rezero"] = self.needs_rezero
        if self._prev_ts is not None:
            blob["last_ts"] = self._prev_ts
        if self.legacy is not None:
            blob["legacy"] = self.legacy
        return blob

    def _save(self, cfg: Dict[str, Dict[str, Any]]):
        with open(self.config_file, "w", encoding="utf-8") as f:
            json.dump(self._blob(cfg), f, indent=4, ensure_ascii=False)

    def _flag_rezero(self):
        self.needs_rezero = True
        self._zeroed = set()

    def set_config(self, new: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        """ตรวจแล้วบันทึก encoder_id/cpr/home_val/invert ของแต่ละข้อต่อ (ส่งมาเฉพาะช่องที่จะเปลี่ยนก็ได้)

        offset คงเดิมถ้าไม่ส่งมา (ส่ง offset = ตั้งค่าตรงๆ ไม่ยก needs_rezero); ถ้าเปลี่ยนเอนโค้ดเดอร์ offset รีเซ็ตเป็น 0; เปลี่ยน encoder/cpr/invert = ต้อง Set Zero ใหม่
        """
        with self.lock:
            cfg = copy.deepcopy(self.config)
            invalidate = False
            for key, val in new.items():
                if key not in cfg:
                    raise ValueError(f"ไม่รู้จักข้อต่อ '{key}'")
                item = cfg[key]
                if val.get("encoder_id") is not None:
                    enc = val["encoder_id"]
                    if enc not in ENCODERS:
                        raise ValueError(f"เอนโค้ดเดอร์ '{enc}' ไม่ถูกต้อง (ใช้ได้: {', '.join(ENCODERS)})")
                    if enc != item["encoder_id"]:
                        item["offset"], invalidate = 0, True
                    item["encoder_id"] = enc
                if val.get("cpr") is not None:
                    cpr = val["cpr"]
                    if not isinstance(cpr, int) or isinstance(cpr, bool) or cpr < 1:
                        raise ValueError(f"CPR ของ '{key}' ต้องเป็นจำนวนเต็ม 1 ขึ้นไป")
                    invalidate = invalidate or cpr != item["cpr"]
                    item["cpr"] = cpr
                if val.get("home_val") is not None:
                    hv = val["home_val"]
                    if not _is_num(hv) or not math.isfinite(hv) or abs(hv) > MAX_HOME_ABS:
                        raise ValueError(f"home_val ของ '{key}' ต้องเป็นตัวเลขและ |ค่า| ไม่เกิน {MAX_HOME_ABS:g}")
                    item["home_val"] = float(hv)
                if val.get("invert") is not None:
                    if not isinstance(val["invert"], bool):
                        raise ValueError(f"invert ของ '{key}' ต้องเป็น true/false")
                    invalidate = invalidate or val["invert"] != item["invert"]
                    item["invert"] = val["invert"]
                if val.get("offset") is not None:   # เบราว์เซอร์ส่งหลัง Set Zero ฝั่งตัวเอง: ไม่ยก needs_rezero
                    off = val["offset"]
                    if not isinstance(off, int) or isinstance(off, bool) or abs(off) > 2 ** 32:
                        raise ValueError(f"offset ของ '{key}' ต้องเป็นจำนวนเต็ม")
                    item["offset"] = off
            if HARDWARE_LOCKED:   # ค่าที่ล็อกไว้ไม่เปลี่ยนตามที่ส่งมา (ไม่ถือว่าต้อง Set Zero ใหม่)
                _apply_lock(cfg)
                invalidate = False
            encs = [c["encoder_id"] for c in cfg.values()]
            if len(set(encs)) != len(encs):
                raise ValueError("เลือกเอนโค้ดเดอร์ซ้ำกันหลายข้อต่อ")
            old = (self.needs_rezero, self._zeroed)
            if invalidate:
                self._flag_rezero()
            try:
                self._save(cfg)  # เขียนสำเร็จก่อนค่อยเปลี่ยนในหน่วยความจำ
            except Exception:
                self.needs_rezero, self._zeroed = old
                raise
            self.config = cfg
            return copy.deepcopy(cfg)

    def _joint_view(self, joint: str, c: Dict[str, Any]) -> Dict[str, Any]:
        raw = self.raw[c["encoder_id"]]
        net = (raw - c["offset"]) * (-1 if c["invert"] else 1)
        return {"raw": raw, "net": net, "value": joint_value(joint, net, c["cpr"]), "unit": JOINT_UNITS[joint],
                "offset": c["offset"], "home_val": c["home_val"], "invert": c["invert"], "cpr": c["cpr"],
                "encoder_id": c["encoder_id"]}

    def zero(self, joint: str, home_val: Optional[float] = None) -> Dict[str, Any]:
        """Set Zero: offset = raw - home_counts(home_val) ให้ค่าที่แสดง = home_val แล้วบันทึก (Linear: ส่งคำสั่งไป firmware ด้วย)"""
        with self.lock:
            if joint not in self.config:
                raise KeyError(joint)
            if not self._connected or self.last_rx is None:
                raise RuntimeError("ยังไม่มีข้อมูลจากเอนโค้ดเดอร์ (ต้องเชื่อมต่อและได้รับข้อมูลก่อน)")
            if home_val is not None and (not _is_num(home_val) or not math.isfinite(home_val)
                                         or abs(home_val) > MAX_HOME_ABS):
                raise ValueError(f"home_val ต้องเป็นตัวเลขและ |ค่า| ไม่เกิน {MAX_HOME_ABS:g}")
            cfg = copy.deepcopy(self.config)
            c = cfg[joint]
            hv = float(c["home_val"] if home_val is None else home_val)
            hc = home_counts(joint, hv, c["cpr"])
            sign = -1 if c["invert"] else 1
            raw_offset = self.raw[c["encoder_id"]] - sign * hc   # offset เมื่อบอร์ดยังนับต่อจากเดิม
            # Linear + ZERO_ENC: บอร์ดจะตั้ง enc1 = sign*hc เอง -> net = hc ที่ offset = 0 (ถ้าเก็บ raw-hc จะลบซ้ำสองรอบ)
            zero_enc = joint == "Linear_INS" and env_flag("FIRMWARE_ZERO_ENC")
            cmd = None
            if joint == "Linear_INS":
                cmd = f"ZERO_ENC;{sign * hc}" if zero_enc else "RESET_MEM"
            c["offset"] = 0 if zero_enc else raw_offset
            if not HARDWARE_LOCKED:
                c["home_val"] = hv
            old = (self.needs_rezero, self._zeroed)
            self._zeroed = self._zeroed | {joint}
            if self._zeroed >= set(JOINTS):
                self.needs_rezero = False
            try:
                self._save(cfg)
            except Exception:
                self.needs_rezero, self._zeroed = old
                raise
            self.config = cfg
            view = self._joint_view(joint, c)
            # value/offset = ค่า "หลังบอร์ดทำตามคำสั่งแล้ว" (ZERO_ENC) เพื่อให้เบราว์เซอร์ใช้ตรงๆ หลังส่ง command เอง
            result = {"offset": c["offset"], "home_val": hv, "unit": view["unit"],
                      "value": joint_value(joint, hc, c["cpr"]) if zero_enc else view["value"]}
            if cmd is not None:
                result["command"] = cmd
                if zero_enc:
                    result["raw_offset"] = raw_offset   # offset ถ้าบอร์ดไม่ทำตามคำสั่ง (fallback)
                if self._reader is not None:
                    try:
                        self._reader.queue_command(cmd)
                    except Exception as exc:
                        self.error = f"ส่งคำสั่ง {cmd} ไม่ได้: {exc}"
                        if zero_enc:   # คำสั่งไม่ถึงบอร์ด: raw ไม่เปลี่ยน ใช้ offset แบบ raw-hc แทน
                            c["offset"] = result["offset"] = raw_offset
                            try:
                                self._save(cfg)
                            except Exception:
                                pass
                            result["value"] = self._joint_view(joint, c)["value"]
            return result

    # ---------- ตัวอย่างจากบอร์ด ----------
    def _apply_sample_locked(self, ts, e1, e2, e3, force_N=None, voltage_V=None, dac_raw=None,
                             duty_pct=None, pwm_raw=None) -> bool:
        """เก็บตัวอย่าง + ตรวจบอร์ดรีเซ็ตจาก ts ถอยหลัง (คืน True เมื่อพบรีเซ็ต) — เรียกขณะถือ lock"""
        reset = False
        prev = self._prev_ts
        if prev is not None and ts < prev - TS_RESET_MARGIN_MS and not _is_ts_wrap(prev, ts):
            reset = True
            self.board_resets += 1
            self.reset_at = time.time()
            self._flag_rezero()
        self.samples += 1
        self.raw.update(Enc_1=e1, Enc_2=e2, Enc_3=e3)
        self.timestamp = self._prev_ts = ts
        self.last_rx = time.monotonic()
        self.force_N, self.voltage_V, self.dac_raw = force_N, voltage_V, dac_raw
        self.duty_pct, self.pwm_raw = duty_pct, pwm_raw
        if reset:
            try:
                self._save(copy.deepcopy(self.config))
            except Exception:
                pass
        return reset

    # ---------- serial ----------
    @staticmethod
    def _resolve_port(port: Optional[str]) -> str:
        """ใช้พอร์ตที่ระบุ ถ้าไม่ระบุจะเลือกให้เองเมื่อเครื่องเห็นพอร์ตเดียวเท่านั้น"""
        if port and port.strip():
            return port.strip()
        found = [p["device"] for p in list_serial_ports()]
        if len(found) == 1:
            return found[0]
        if not found:
            raise RuntimeError("ไม่พบพอร์ต Serial ที่ต่ออยู่ (เสียบสายแล้วกดรีเฟรชรายชื่อพอร์ต)")
        raise RuntimeError(f"พบหลายพอร์ต ({', '.join(found)}) เลือกพอร์ตที่ต้องการก่อน")

    def connect(self, port: Optional[str] = None, baud: int = BAUD_RATE):
        self.disconnect()
        if encoder_reader.serial is None:
            raise RuntimeError("ไม่พบ pyserial — ติดตั้งด้วย: python -m pip install pyserial")
        port = self._resolve_port(port)
        reader = EncoderStreamReader(port=port, baud_rate=baud)
        if not reader.connect():  # มีหน่วงข้างใน จึงทำนอก lock
            raise RuntimeError(f"เปิดพอร์ต {port} ไม่ได้ (ไม่มีพอร์ตนี้ หรือมีโปรแกรมอื่นใช้อยู่)")
        stop = threading.Event()
        thread = threading.Thread(target=self._worker, args=(reader, stop), daemon=True)
        with self.lock:
            self.port, self.baud, self.error = port, baud, None
            self.timestamp = self.last_rx = None   # _prev_ts คงไว้: ts ต่ำลงหลังต่อใหม่ = บอร์ดถูกรีเซ็ตตอนไม่ได้เสียบ
            self.samples = self.bad_lines = 0
            self.last_raw = None
            self.rtt_ms = None
            self._connected, self._thread, self._stop, self._reader = True, thread, stop, reader
        thread.start()

    def disconnect(self):
        with self.lock:
            thread, stop = self._thread, self._stop
            self._thread = self._stop = self._reader = None
            self._connected = False
        if stop is not None:
            stop.set()
        if thread is not None:
            thread.join(timeout=3)

    def _worker(self, reader, stop):
        pings: Dict[Any, float] = {}
        last_ping = 0.0
        try:
            while not stop.is_set():
                now = time.monotonic()
                if now - last_ping >= PING_PERIOD_S:
                    last_ping = now
                    sent = reader.queue_ping()
                    pings[sent] = now
                    if len(pings) > 256:
                        pings.pop(next(iter(pings)))
                packets = reader.poll()
                if not packets:
                    time.sleep(0.002)
                    continue
                for kind, payload in packets:
                    if kind == "DATA":
                        ts, e1, e2, e3, *extra = payload
                        with self.lock:
                            self._apply_sample_locked(ts, e1, e2, e3, *extra)
                    elif kind == "PONG":
                        t0 = pings.pop(payload[0], None)
                        if t0 is not None:
                            with self.lock:
                                self.rtt_ms = (time.monotonic() - t0) * 1000.0
                    elif kind == "RAW_OTHER":
                        raw = str(payload).strip()
                        if raw:
                            with self.lock:
                                self.last_raw = raw[:80]
                with self.lock:
                    self.bad_lines = getattr(reader, "bad_lines", self.bad_lines)
        except Exception as exc:  # เช่น สายหลุดระหว่างอ่าน
            with self.lock:
                self.error = f"อ่าน Serial ไม่ได้: {exc}"
                self._connected = False
        finally:
            try:
                reader.close()
            except Exception:
                pass

    def state(self) -> Dict[str, Any]:
        with self.lock:
            age = None if self.last_rx is None else int((time.monotonic() - self.last_rx) * 1000)
            st = {
                "connected": self._connected,
                "port": self.port,
                "baud": self.baud,
                "error": self.error,
                "timestamp": self.timestamp,
                "ts": self.timestamp,
                "age_ms": age,
                "samples": self.samples,
                "bad_lines": self.bad_lines,
                "last_raw": self.last_raw,
                "raw": dict(self.raw),
                "force_N": _finite_or_none(self.force_N),
                "voltage_V": _finite_or_none(self.voltage_V),
                "dac_raw": self.dac_raw,
                "duty_pct": _finite_or_none(self.duty_pct),
                "pwm_raw": self.pwm_raw,
                "rtt_ms": _finite_or_none(self.rtt_ms),
                "board_resets": self.board_resets,
                "needs_rezero": self.needs_rezero,
                "firmware_zero_enc": env_flag("FIRMWARE_ZERO_ENC"),
                "config": copy.deepcopy(self.config),
                "joints": {j: self._joint_view(j, c) for j, c in self.config.items()},
            }
            if self.legacy is not None:
                st["legacy"] = copy.deepcopy(self.legacy)
            return st
