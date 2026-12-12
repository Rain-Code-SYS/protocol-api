import copy
import json
import math
import os
import threading
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

import requests

from encoder_reader import env_flag
from protocol_sdk.client import ProtocolClient

# =============================================================================
# 👶🧑👴 โปรไฟล์ชั้นผิวหนังตามกลุ่มอายุ (ค่าของฟิลด์ `age` ใน Trig Protocol 1)
#   0 = Pediatric, 1 = Adult, 2 = Geriatric
#
# ⚠️ ค่า Pediatric / Geriatric เป็น "ค่าตั้งต้นสำหรับทดลอง" (placeholder) เพื่อให้เห็นความต่างของแต่ละเคส
#    ยังไม่ได้อ้างอิงงานวิจัยหรือการวัดจริง ควรปรับตามข้อมูลทางคลินิก/การ calibrate ฮาร์ดแวร์
#    ส่วน Adult เท่ากับค่าเดิมของโมเดล (k_skin=1200 N/m)
#   - k_skin : ความแข็งผิวหนัง (N/m)
# =============================================================================
AGE_SKIN_PROFILES: Dict[int, Dict[str, Any]] = {
    0: {"label": "Pediatric", "k_skin": 800.0},
    1: {"label": "Adult",     "k_skin": 1200.0},
    2: {"label": "Geriatric", "k_skin": 1000.0},
}
# หมายเหตุ: ไม่มี x_p ต่อโปรไฟล์อายุแล้ว — เกณฑ์ชั้นเนื้อเยื่อทุกกลุ่มอายุใช้ HAPTIC_* ชุดเดียวกับ firmware (ดูด้านล่าง)

# =============================================================================
# 🔩 ค่าคงที่แหล่งเดียว (Python เป็นต้นทาง, static/haptic_model.js ใช้ชื่อเดียวกัน, tests/haptic_vectors.json ล็อกให้ตรง)
#   อ้างอิง reference/low-lvl: encoder_debugger.py (D, cpr, L_offset) และ needle_haptic.c:12-29 (haptic_params)
# =============================================================================
PULLEY_PD_MM = 19.1     # D: เส้นผ่านศูนย์กลางพิตช์พูลเลย์ (mm) | linear_mm = theta * D / 2 (Linear: 2400 counts = pi*D = 60.00 mm)
ENC_CPR = 1600           # counts ต่อรอบ (หลัง x4) ของ yaw/pitch (ยังไม่ยืนยันกับเครื่องจริง)
# Linear ต่างจาก reference: encoder E38-S6-600 (600 PPR x4 = 2400 counts/rev) -> 0.025013 mm/count (วัดจริง ~1731 counts = 43.3 mm)
LINEAR_CPR = 2400
L_OFFSET_M = 0.01        # ระยะ pivot -> จุดเริ่มเข็มบนแกน z (m)
# เกณฑ์ชั้นเนื้อเยื่อ = haptic_params ของ firmware (mm) host ใช้ตรวจ touch / ปอด / คะแนน เท่านั้น ไม่ใช้คำนวณแรงของบอร์ด
HAPTIC_X_P = 4.0         # ผิวหนังขาด
HAPTIC_X_TRANS = 12.0    # เข้าชั้นกล้ามเนื้อ
HAPTIC_X_PLEURA = 25.0   # เยื่อหุ้มปอดขาด
HAPTIC_DELTA = 1.5       # ระยะผ่อนแรง delta1 = delta2
# ท่าตั้งศูนย์ (home_val) ของแต่ละข้อต่อ: Yaw/Pitch = องศา, Linear = mm (hard stop = -free_before = -5 mm, x = 0 คือผิวหนัง)
DEFAULT_HOME = {"Joint_YAW": 0.0, "Joint_PITCH": 90.0, "Linear_INS": -5.0}
JOINT_UNITS = {"Joint_YAW": "deg", "Joint_PITCH": "deg", "Linear_INS": "mm"}

# =============================================================================
# 🔌 เอาต์พุต Trig Protocol 3 (แรงดัน V): firmware คำนวณแรงเองแล้ว → host ไม่ส่ง V เป็นค่าเริ่มต้น (SEND_V = False)
#   เปิดด้วย env HAPTIC_SEND_V=1 (หรือ model.send_v = True) | V = clamp(|F|, 0, F_FULL_SCALE_N) / F_FULL_SCALE_N * V_MAX
#   F_FULL_SCALE_N = FORCE_MAX_N ของ firmware (12 N) | ปัด 3 ตำแหน่ง (1 mV) | ไม่ใช้ crank-slider / Jacobian แล้ว
# =============================================================================
V_MAX = 3.3
F_FULL_SCALE_N = 12.0
SEND_V = env_flag("HAPTIC_SEND_V")


def _check_joint(joint: str) -> None:
    if joint not in DEFAULT_HOME:
        raise ValueError(f"ข้อต่อ '{joint}' ไม่มี (ใช้ได้: {', '.join(DEFAULT_HOME)})")


def theta(raw: float, offset: float = 0, cpr: float = ENC_CPR, invert: bool = False) -> float:
    """มุม (rad) = (raw - offset) * (invert ? -1 : 1) / cpr * 2pi   (ตาม encoder_debugger.calculate_kinematics)"""
    if not cpr > 0:
        raise ValueError("cpr ต้องมากกว่า 0")
    net = (raw - offset) * (-1 if invert else 1)
    return net / cpr * 2.0 * math.pi


def linear_mm(raw: float, offset: float = 0, cpr: float = ENC_CPR, invert: bool = False,
              d_mm: float = PULLEY_PD_MM) -> float:
    """ตำแหน่งเข็ม (mm) = theta * D / 2  — เป็นความลึก x_mm ตรงๆ (x = 0 ผิวหนัง, x < 0 อากาศ; ไม่มี free_before)"""
    return theta(raw, offset, cpr, invert) * d_mm / 2.0


def joint_value(joint: str, raw: float, offset: float = 0, cpr: float = ENC_CPR, invert: bool = False) -> float:
    """ค่าข้อต่อ: Joint_YAW/Joint_PITCH = องศา, Linear_INS = mm"""
    _check_joint(joint)
    th = theta(raw, offset, cpr, invert)
    return linear_mm(raw, offset, cpr, invert) if joint == "Linear_INS" else math.degrees(th)


def home_counts(joint: str, home_val: float, cpr: float = ENC_CPR, d_mm: float = PULLEY_PD_MM) -> int:
    """counts ที่ตรงกับ home_val (ตาม home_val_to_counts ของ reference): องศา -> round(h/360*cpr); Linear mm -> round((2h/D)/(2pi)*cpr)"""
    _check_joint(joint)
    if joint == "Linear_INS":
        return int(round(((2.0 * home_val) / d_mm) / (2.0 * math.pi) * cpr))
    return int(round(home_val / 360.0 * cpr))


def offset_for_zero(raw: int, home_cnt: int, invert: bool = False) -> int:
    """offset ที่ทำให้ net = home_cnt ตอน raw ปัจจุบัน: ปกติ raw - home_cnt (ตาม reference) | invert: net = -(raw - offset) -> raw + home_cnt"""
    return int(raw) + int(home_cnt) if invert else int(raw) - int(home_cnt)


def get_transform(points, yaw_rad: float, pitch_rad: float):
    """หมุน pitch รอบ y แล้ว yaw รอบ z (ตรงกับ encoder_debugger.get_transform) คืน list ของ [x, y, z] (ไม่ transpose)"""
    cy, sy = math.cos(yaw_rad), math.sin(yaw_rad)
    cp, sp = math.cos(pitch_rad), math.sin(pitch_rad)
    out = []
    for (x, y, z) in points:
        x1 = x * cp + z * sp
        z1 = -x * sp + z * cp
        out.append([x1 * cy - y * sy, x1 * sy + y * cy, z1])
    return out


def needle_tip(yaw_rad: float, pitch_rad: float, linear_mm_val: float):
    """ปลายเข็ม (m) = get_transform([(0, 0, L_OFFSET + linear_mm/1000)]) (เหมือน reference: P_needle_tip = L_offset + x_disp)"""
    return tuple(get_transform([(0.0, 0.0, L_OFFSET_M + linear_mm_val / 1000.0)], yaw_rad, pitch_rad)[0])


@dataclass
class AxisCalibration:
    """config ของแกน 1 ข้อต่อ (รูปเดียวกับ encoder_config.json): net = (raw - offset) * (-1 if invert) ; home_val = ค่าตอน Set Zero"""
    channel: str                     # "enc1" | "enc2" | "enc3"
    cpr: float = float(ENC_CPR)
    offset: int = 0
    home_val: float = 0.0
    invert: bool = False


# ข้อต่อใน encoder_config.json (ไฟล์ที่หน้า Settings / backend แก้) → แกนใน model.axes
ENCODER_CONFIG_AXES = {"Joint_YAW": "yaw", "Joint_PITCH": "pitch", "Linear_INS": "linear"}
AXIS_JOINTS = {v: k for k, v in ENCODER_CONFIG_AXES.items()}


class TissueResistanceModel:
    def __init__(self, api_url="http://127.0.0.1:8000"):
        self.client = ProtocolClient(base_url=api_url)
        
        # =========================================================================
        # ⚙️ 1. กำหนดพารามิเตอร์ของชั้นเนื้อเยื่อ (สามารถปรับแก้ค่าได้ง่ายตรงนี้)
        # =========================================================================
        # --- ขอบเขตความลึกของแต่ละชั้น (หน่วย: เมตร) ---
        # ทั้งหมดมาจาก HAPTIC_* (= haptic_params ของ firmware: 4 / 12 / 25 / 1.5 mm) แหล่งเดียว
        self.x_p = HAPTIC_X_P / 1000.0           # ระยะแทงทะลุชั้นผิวหนัง Skin Puncture Depth
        self.delta1 = HAPTIC_DELTA / 1000.0      # ช่วงระยะ Blend หลังผิวหนังขาด
        self.x_trans = HAPTIC_X_TRANS / 1000.0   # จุดเปลี่ยนจากชั้นไขมันเข้าสู่ชั้นกล้ามเนื้อ
        self.x_pleura = HAPTIC_X_PLEURA / 1000.0 # ระยะจุดทะลุผ่านชั้นเยื่อหุ้มปอด Pleura
        self.delta2 = HAPTIC_DELTA / 1000.0      # ช่วงระยะ Blend หลังเยื่อหุ้มปอดขาด

        # --- ค่ายืดหยุ่นและความแข็ง (Stiffness / Elastic Modulus) ---
        self.k_skin = 1200.0   # ความแข็งชั้นผิวหนัง (N/m)
        self.k_muscle = 800.0  # ความแข็งชั้นกล้ามเนื้อ (N/m)

        # --- แรงตัดขาดและแรงเสียดทาน (Cutting Force & Friction) ---
        self.f_cut_fat = 1.2   # แรงตัดผ่านชั้นไขมัน (N)
        self.f_cut_pleura = 2.5# แรงตัดผ่านชั้นเยื่อหุ้มปอด (N)
        self.b_fric = 5.0      # ค่าความหนืดแรงเสียดทาน Viscous Friction Coefficient (N·s/m)
        self.c_fric = 0.5      # ค่าแรงเสียดทานจลน์คงที่ Coulomb Friction (N)

        # --- ค่าสัมพรรธ์คลายตัวตอนถอยเข็ม (Hysteresis Factors) ---
        self.gamma_h = 0.35    # สัดส่วนแรงเหลือเมื่อถอยเข็มออกจากชั้นผิวหนัง (0.0 - 1.0)
        self.gamma_hm = 0.45   # สัดส่วนแรงเหลือเมื่อถอยเข็มออกจากชั้นกล้ามเนื้อ (0.0 - 1.0)

        # --- ระยะฟรีของเข็มและโซนปอด (หน่วย: เมตร) ---
        # แกนความลึก x = 0 คือ "ผิวหนังด้านบนสุดที่เข็มเริ่มแตะ"  (x < 0 = เข็มยังลอยอยู่ในอากาศ)
        #   [ฟรีก่อนเจาะ 10 mm] → [ผิวหนัง..ทะลุเยื่อหุ้มปอด 26 mm] → [ฟรีหลังทะลุ 4 mm] → [ปอด]
        self.needle_stroke = 0.038   # ระยะเคลื่อนที่สูงสุดของเข็มจริง (38 mm ตามเครื่องปัจจุบัน; เดิม 44 mm)
        # free_before: ใช้เป็นแค่ค่าตั้งต้นของ home_val ของ Linear (= -free_before = -5 mm ที่ hard stop) ไม่อยู่ในสูตรความลึกอีก
        self.free_before = -DEFAULT_HOME["Linear_INS"] / 1000.0
        self.free_after = 0.004      # ระยะฟรีหลังทะลุเยื่อหุ้มปอด (4 mm) เกินจากนี้ = โดนปอด
        self.cavity_friction = True  # True = ในช่วงฟรีหลังทะลุยังมีแรงเสียดทานจากผนังอก (ตามโมเดลเดิม)
        self.pulley_pd_mm = PULLEY_PD_MM   # D: Pulley PD (mm) ใช้คำนวณ linear_mm = theta*D/2

        # --- ชั้นปอด (⚠️ ค่า placeholder ยังไม่ได้ calibrate) ---
        self.k_lung = 400.0          # ความแข็งเนื้อปอด (N/m)
        self.gamma_lung = 0.5        # สัดส่วนแรงเหลือเมื่อถอยเข็มออกจากปอด (0.0 - 1.0)

        # --- เอนโค้ดเดอร์ (DATA;ts;enc1;enc2;enc3;...) ตรงกับ reference: Enc_1 = Linear_INS, Enc_3 = Joint_YAW, Enc_2 = Joint_PITCH (สลับจาก reference ตามการเดินสายเครื่องจริง), cpr yaw/pitch 1600, Linear 2400 ---
        # แก้ในหน้า Settings (Set Zero / home_val / invert / สลับเอนโค้ดเดอร์) แล้วเรียก apply_encoder_config_from_api() ซิงก์ให้ตรงกัน
        self.axes: Dict[str, AxisCalibration] = {
            "yaw": AxisCalibration("enc3", home_val=DEFAULT_HOME["Joint_YAW"]),
            "pitch": AxisCalibration("enc2", home_val=DEFAULT_HOME["Joint_PITCH"], invert=True),
            "linear": AxisCalibration("enc1", cpr=float(LINEAR_CPR), home_val=DEFAULT_HOME["Linear_INS"]),
        }
        self.last_step: Optional[Dict[str, float]] = None   # ผลของ step() ล่าสุด (ไว้ให้เทสต์/ดีบัก)
        self.send_v = SEND_V   # True = process_encoder คืนคำสั่ง V (Trig3) | False (ค่าเริ่มต้น) = คืน None
        # Touch ไม่ได้มาจากเอนโค้ดเดอร์อีกแล้ว: 1 = สัมผัส/ต้านแรง (ค่าเดิมตอนใช้งาน), 0 = ไม่สัมผัส/ปลดล็อก
        # ถ้ามีเซนเซอร์แยก ให้ส่งค่าผ่านพารามิเตอร์ touch ของ process_encoder() หรือเซ็ต model.touch
        self.touch = 1

        # ตัวแปรเก็บสถานะการเคลื่อนที่ (เวลาอ้างอิงจาก timestamp ของเอนโค้ดเดอร์ หน่วย ms)
        self.prev_x: Optional[float] = None  # ความลึกครั้งก่อน (None = ยังไม่มีตัวอย่างแรก)
        self.prev_ts_ms: Optional[int] = None
        self.prev_v = 0.0
        self.x_max = 0.0       # ความลึกสูงสุดที่เคยแทงเข้าไปได้
        self.lung_hit = False  # สถานะล่าสุดที่ส่งให้ API (Trig Protocol 4)

        self._validate_layout(self.x_p)

        # --- การตั้งค่าเคสจาก Trig Protocol 1 (ค่าเริ่มต้น = Adult ตรงกับค่าคงที่ด้านบน) ---
        self.age_code = 1
        self.settings: Dict[str, int] = {}

        # ซิงก์ config เอนโค้ดเดอร์อัตโนมัติ (ดู start_encoder_config_sync)
        self._applied_encoder_config: Optional[Dict[str, Any]] = None
        self._pending_encoder_config: Optional[Dict[str, Any]] = None
        self._sync_stop = threading.Event()
        self._sync_thread: Optional[threading.Thread] = None

    # =========================================================================
    # 🔗 1.1 เชื่อม Trig Protocol 1 → พารามิเตอร์ของโมเดล
    # =========================================================================
    @property
    def x_lung(self):
        """ความลึกที่เริ่มสัมผัสปอด = ทะลุเยื่อหุ้มปอดครบ (x_pleura + delta2 = 26.5 mm) + ระยะฟรี 4 mm = 30.5 mm"""
        return self.x_pleura + self.delta2 + self.free_after

    def _validate_layout(self, x_p: float):
        """ตรวจว่าชั้นเนื้อเยื่อเรียงถูกและเข็มกดไปถึงปอดได้จริง"""
        if x_p + self.delta1 >= self.x_trans:
            raise ValueError("x_p + delta1 ต้องน้อยกว่า x_trans")
        if self.x_trans >= self.x_pleura:
            raise ValueError("x_trans ต้องน้อยกว่า x_pleura")
        # ช่วงเข็มวัดจาก hard stop (x = -free_before) ยาว needle_stroke: ต้องไปถึงการทะลุเยื่อหุ้มปอดได้
        # (ปอด x_lung อาจเลยปลายระยะชักจริง: ในซิมใช้ gain ชดเชย ส่วน firmware คิดแรงที่ระยะจริง)
        if self.free_before + self.x_lung >= self.needle_stroke:
            raise ValueError("ระยะฟรี + ชั้นเนื้อเยื่อ เกินระยะกดสูงสุดของเข็ม")

    def reset_state(self):
        """เริ่มรอบการแทงใหม่: ล้างตำแหน่ง/เวลาก่อนหน้า ความลึกสูงสุด และสถานะปอด"""
        self.prev_x = None
        self.prev_ts_ms = None
        self.prev_v = 0.0
        self.x_max = 0.0
        self._set_lung_state(False)

    # =========================================================================
    # 🫁 1.2 สถานะโดนปอด → ส่ง Trig Protocol 4 ให้ API (ส่งเฉพาะตอนสถานะเปลี่ยน)
    # =========================================================================
    def _set_lung_state(self, hit: bool):
        if hit != self.lung_hit:
            self.lung_hit = hit
            self._notify_lung(hit)

    def _notify_lung(self, hit: bool):
        """ส่งใน thread แยก เพื่อไม่ให้การยิง HTTP ไปบล็อกลูปคำนวณแรง"""
        threading.Thread(target=self._post_lung_flag, args=(hit,), daemon=True).start()

    def _post_lung_flag(self, hit: bool):
        value = self.client.encode_bitfield("trig_protocol_4", {"lung_hit": int(hit)})
        try:
            requests.post(
                f"{self.client.base_url}/protocols/trig_protocol_4/ingest",
                json={"value": value},
                timeout=1.0,
            )
        except requests.RequestException as err:
            print(f"[Lung] ส่งค่า lung_hit={int(hit)} ไปที่ API ไม่สำเร็จ: {err}")

    def apply_age(self, age_code: int):
        """ตั้งค่าชั้นผิวหนังตามกลุ่มอายุ (0=Pediatric, 1=Adult, 2=Geriatric)"""
        if age_code not in AGE_SKIN_PROFILES:
            raise ValueError(f"age code {age_code} ไม่ถูกต้อง (ต้องเป็น {sorted(AGE_SKIN_PROFILES)})")
        profile = AGE_SKIN_PROFILES[age_code]

        # กันตั้งค่าที่ทำให้ชั้นเนื้อเยื่อซ้อนกัน (ตรวจก่อนเขียนค่า จะได้ไม่ค้างสถานะครึ่งๆ กลางๆ)
        self._validate_layout(self.x_p)

        self.k_skin = profile["k_skin"]
        self.age_code = age_code

    def apply_settings(self, settings: Dict[str, int]):
        """รับ dict ที่แกะจาก Trig Protocol 1 แล้ว (age, difficulty, case_type, practice_mode)

        ตอนนี้ใช้เฉพาะ `age` กับชั้นผิวหนัง ส่วน difficulty/case_type/practice_mode เก็บไว้ใน
        self.settings เพื่อให้ขยายต่อได้ภายหลัง
        """
        if "age" not in settings:
            raise KeyError("settings ขาดฟิลด์ 'age'")
        self.apply_age(int(settings["age"]))
        self.settings = dict(settings)
        self.reset_state()

    def apply_protocol1_value(self, value: int):
        """รับเลข 7 บิตดิบของ Trig Protocol 1 → แกะด้วย SDK (ตรวจ 127/128 ให้) → ตั้งค่าโมเดล"""
        settings = self.client.parse_message("trig_protocol_1", value)
        self.apply_settings(settings)
        return settings

    def apply_latest_session(self):
        """ดึง session ล่าสุดของ trig_protocol_1 จาก API (GET /sessions) แล้วตั้งค่าโมเดล

        คืนค่า settings ที่ใช้ หรือ None ถ้ายังไม่มี session
        """
        resp = requests.get(f"{self.client.base_url}/sessions", timeout=5)
        resp.raise_for_status()
        sessions = [s for s in resp.json() if s.get("protocol_id") == "trig_protocol_1"]
        if not sessions:
            return None
        settings = sessions[-1]["settings"]
        self.apply_settings(settings)
        return settings

    # =========================================================================
    # 🎛️ 1.3 ใช้ config เอนโค้ดเดอร์ชุดเดียวกับหน้า Settings (encoder_config.json)
    #   Joint_YAW→yaw, Joint_PITCH→pitch, Linear_INS→linear | ต่อข้อต่อ: {encoder_id, cpr, offset, home_val, invert}
    #   คีย์ระดับบนสุดอื่น (needs_rezero, legacy ฯลฯ) ถูกข้าม | home_val ขาด = DEFAULT_HOME | invert ขาด = False
    # =========================================================================
    def apply_encoder_config(self, config: Dict[str, Dict[str, Any]]):
        """ตั้ง channel / cpr / offset / home_val / invert ของ model.axes จาก dict รูปแบบ encoder_config.json

        ตรวจครบทุกข้อต่อก่อนค่อยเปลี่ยน (ผิดข้อเดียว = ไม่แตะโมเดลเลย) แล้วเริ่มรอบการแทงใหม่ เพราะศูนย์เปลี่ยนแล้ว
        """
        updates = {}
        for joint, axis in ENCODER_CONFIG_AXES.items():
            item = config.get(joint)
            if not isinstance(item, dict):
                raise KeyError(f"encoder config ขาดข้อต่อ '{joint}'")
            channel = str(item.get("encoder_id", "")).lower().replace("_", "")  # "Enc_1" → "enc1"
            if channel not in ("enc1", "enc2", "enc3"):
                raise ValueError(f"'{joint}' ใช้ encoder_id '{item.get('encoder_id')}' ซึ่งไม่มี (ใช้ได้: Enc_1, Enc_2, Enc_3)")
            cpr = item.get("cpr")
            if isinstance(cpr, bool) or not isinstance(cpr, (int, float)) or cpr <= 0:
                raise ValueError(f"CPR ของ '{joint}' ต้องมากกว่า 0")
            home = item.get("home_val", DEFAULT_HOME[joint])
            if isinstance(home, bool) or not isinstance(home, (int, float)):
                raise ValueError(f"home_val ของ '{joint}' ต้องเป็นตัวเลข")
            updates[axis] = (channel, float(cpr), int(item.get("offset", 0)), float(home), bool(item.get("invert", False)))
        channels = [u[0] for u in updates.values()]
        if len(set(channels)) != len(channels):
            raise ValueError("encoder config เลือกเอนโค้ดเดอร์ซ้ำกันหลายข้อต่อ")
        for axis, (channel, cpr, offset, home, invert) in updates.items():
            cal = self.axes[axis]
            cal.channel, cal.cpr, cal.offset, cal.home_val, cal.invert = channel, cpr, offset, home, invert
        self._applied_encoder_config = copy.deepcopy(config)
        self.reset_state()

    def load_encoder_config(self, path: str = "encoder_config.json"):
        """อ่านไฟล์ encoder_config.json แล้วใช้กับโมเดล (ต้องเป็นไฟล์ที่ backend เขียน ไม่ใช่สำเนาเก่า)"""
        with open(path, "r", encoding="utf-8") as f:
            config = json.load(f)
        self.apply_encoder_config(config)
        return config

    def apply_encoder_config_from_api(self):
        """ดึง config ล่าสุดจาก backend (GET /encoder/state) แล้วใช้กับโมเดล — ไม่ต้องรู้ที่อยู่ไฟล์"""
        resp = requests.get(f"{self.client.base_url}/encoder/state", timeout=5)
        resp.raise_for_status()
        config = resp.json()["config"]
        self.apply_encoder_config(config)
        return config

    # --- ซิงก์อัตโนมัติ: thread คอยดึง config จาก API แล้วฝากไว้เป็น pending ---
    #     การเปลี่ยนค่าแกนจริงทำในลูปอ่านเอนโค้ดเดอร์ (ต้นของ process_encoder) ค่าจึงไม่เปลี่ยนกลางการคำนวณตัวอย่างเดียวกัน
    def fetch_encoder_config(self) -> bool:
        """ดึง config ล่าสุดจาก API (GET /encoder/state) ถ้าต่างจากที่ใช้อยู่จะเก็บเป็น pending แล้วคืน True
        ติดต่อ API ไม่ได้ = คืน False และใช้ค่าเดิมต่อ (ไม่ให้ลูปฮาร์ดแวร์ล้ม)"""
        try:
            resp = requests.get(f"{self.client.base_url}/encoder/state", timeout=2)
            resp.raise_for_status()
            config = resp.json()["config"]
        except (requests.RequestException, ValueError, KeyError):
            return False
        if config == self._applied_encoder_config:
            return False
        self._pending_encoder_config = config
        return True

    def _apply_pending_encoder_config(self):
        pending, self._pending_encoder_config = self._pending_encoder_config, None
        if pending is None:
            return
        try:
            self.apply_encoder_config(pending)
        except (KeyError, ValueError) as err:
            self._applied_encoder_config = copy.deepcopy(pending)  # จำไว้ว่าชุดนี้ใช้ไม่ได้ จะได้ไม่ลองซ้ำทุกรอบ
            print(f"[TissueModel] config เอนโค้ดเดอร์จาก API ใช้ไม่ได้ คงค่าเดิมไว้: {err}")

    def start_encoder_config_sync(self, interval: float = 1.0):
        """เริ่ม thread (daemon) ดึง config จาก API ทุก interval วินาที: แก้ PPR / Set Zero / สลับเอนโค้ดเดอร์ในหน้า Settings แล้วโมเดลจะใช้ค่าใหม่เอง"""
        if self._sync_thread is not None and self._sync_thread.is_alive():
            return
        self._sync_stop.clear()

        def loop():
            while not self._sync_stop.wait(interval):
                self.fetch_encoder_config()

        self._sync_thread = threading.Thread(target=loop, daemon=True)
        self._sync_thread.start()

    def stop_encoder_config_sync(self):
        self._sync_stop.set()

    # =========================================================================
    # 🧮 2. ฟังก์ชันย่อยสำหรับคำนวณส่วนประกอบของแรง (Sub-Force Calculations)
    # =========================================================================
    def f_skin(self, x):
        """แรงต้านการยืดของผิวหนัง"""
        return self.k_skin * x

    def f_muscle(self, x):
        """แรงต้านการยืดของชั้นกล้ามเนื้อ"""
        return self.k_muscle * (x - self.x_trans)

    def f_fric_in(self, x, v):
        """แรงเสียดทานขณะแทงเข็มเข้า (v >= 0)"""
        return self.b_fric * v + (self.c_fric if v > 0 else 0.0)

    def f_fric_out(self, x, v):
        """แรงเสียดทานขณะดึงเข็มออก (v < 0)"""
        return self.b_fric * abs(v) + self.c_fric

    def f_blend1(self, x):
        """ช่วงทรานซิชันเปลี่ยนผ่านหลังผิวหนังขาด (Transition Zone 1)"""
        ratio = (x - self.x_p) / self.delta1
        f_skin_max = self.f_skin(self.x_p)
        return (1.0 - ratio) * f_skin_max + ratio * self.f_cut_fat

    def f_blend2(self, x):
        """ช่วงทรานซิชันเปลี่ยนผ่านหลังเยื่อหุ้มปอดขาด (Transition Zone 2)"""
        ratio = (x - (self.x_pleura)) / self.delta2
        return (1.0 - ratio) * self.f_cut_pleura + ratio * 0.0

    # =========================================================================
    # 🎯 3. สมการแรงต้านรวม F_total(x, v, x_max) ตาม Piecewise Model
    # =========================================================================
    def calculate_f_total(self, x, v, x_max):
        """คำนวณแรงต้านรวมตามตำแหน่งความลึก (x), ความเร็ว (v) และ ความลึกสูงสุด (x_max)"""
        
        # 0. ระยะฟรีก่อนเจาะ: เข็มยังไม่แตะผิว (x < 0) ไม่มีแรงต้าน
        if x < 0:
            return 0.0

        # 1. ชั้นผิวหนัง (Skin Layer: 0 <= x < x_p)
        if 0 <= x < self.x_p and x_max < self.x_p:
            if v >= 0:
                return self.f_skin(x) + self.f_fric_in(x, v)
            else:
                return self.gamma_h * self.f_skin(x) + self.f_fric_out(x, v)

        # 2. ช่วงรอยต่อหลังผิวหนังขาด (Skin Puncture Blend Zone: x_p <= x < x_p + delta1)
        elif self.x_p <= x < (self.x_p + self.delta1) and v >= 0:
            return self.f_blend1(x) + self.f_fric_in(x, v)

        # 3. ชั้นไขมันใต้ผิวหนัง (Subcutaneous Fat Layer: x_p + delta1 <= x < x_trans)
        elif (self.x_p + self.delta1) <= x < self.x_trans and v >= 0:
            return self.f_cut_fat + self.f_fric_in(x, v)

        # 4. ชั้นกล้ามเนื้อ (Muscle Layer: x_trans <= x < x_pleura)
        elif self.x_trans <= x < self.x_pleura:
            if v >= 0:
                return self.f_cut_fat + self.f_muscle(x) + self.f_fric_in(x, v)
            else:
                return self.gamma_hm * self.f_muscle(x) + self.f_fric_out(x, v)

        # 5. ช่วงรอยต่อหลังเยื่อหุ้มปอดขาด (Pleura Puncture Blend Zone: x_pleura <= x < x_pleura + delta2)
        elif self.x_pleura <= x < (self.x_pleura + self.delta2) and v >= 0:
            return self.f_blend2(x) + self.f_fric_in(x, v)

        # 6. ชั้นปอด (Lung: x > x_lung) แรงสปริงเนื้อปอด + แรงเสียดทาน
        elif x > self.x_lung:
            lung_spring = self.k_lung * (x - self.x_lung)
            if v >= 0:
                return lung_spring + self.f_fric_in(x, v)
            else:
                return self.gamma_lung * lung_spring + self.f_fric_out(x, v)

        # 7. ระยะฟรีหลังทะลุเยื่อหุ้มปอด (x_pleura + delta2 <= x <= x_lung) / กรณีอื่นๆ
        else:
            if not self.cavity_friction:
                return 0.0
            if v >= 0:
                return self.f_fric_in(x, v)
            else:
                return self.f_fric_out(x, v)

    # =========================================================================
    # 🔄 4. คำนวณ Kinematics & ลูปหลัก
    # =========================================================================
    def raw_for_axis(self, axis: str, enc1: int, enc2: int, enc3: int) -> int:
        counts = {"enc1": enc1, "enc2": enc2, "enc3": enc3}
        channel = self.axes[axis].channel
        if channel not in counts:
            raise KeyError(f"แกน '{axis}' ชี้ไปที่ช่อง '{channel}' ซึ่งไม่มี (ใช้ได้: enc1, enc2, enc3)")
        return counts[channel]

    def joint_values(self, enc1: int, enc2: int, enc3: int) -> Dict[str, float]:
        """{"yaw_deg", "pitch_deg", "linear_mm"} จาก raw counts ตาม self.axes (ไม่ wrap)"""
        out = {}
        for axis, key in (("yaw", "yaw_deg"), ("pitch", "pitch_deg")):
            cal = self.axes[axis]
            out[key] = joint_value(AXIS_JOINTS[axis], self.raw_for_axis(axis, enc1, enc2, enc3), cal.offset, cal.cpr, cal.invert)
        cal = self.axes["linear"]
        out["linear_mm"] = linear_mm(self.raw_for_axis("linear", enc1, enc2, enc3), cal.offset, cal.cpr, cal.invert,
                                     self.pulley_pd_mm)
        return out

    def depth_from_linear_mm(self, mm: float) -> float:
        """ความลึก x (เมตร) = linear_mm / 1000 ตรงๆ (x = 0 ผิวหนัง, x < 0 = ลอยในอากาศ; home_val = -10 mm ที่ hard stop)"""
        return mm / 1000.0

    def pose(self, enc1: int, enc2: int, enc3: int) -> Dict[str, float]:
        """ท่าของเข็มจากเอนโค้ดเดอร์ (ไม่มี side effect: ไม่แตะสถานะความเร็ว/ปอด/API) สำหรับหน้า Simulation

        คืนมุม pitch/yaw (องศา, -180..180), ความลึก depth_mm จากผิว (ลบ = ยังไม่แตะ) และระยะที่ทะลุเยื่อหุ้มปอด/เริ่มโดนปอด (mm)
        """
        j = self.joint_values(enc1, enc2, enc3)
        wrap = lambda a: (a + 180.0) % 360.0 - 180.0
        return {"pitch_deg": wrap(j["pitch_deg"]), "yaw_deg": wrap(j["yaw_deg"]), "depth_mm": j["linear_mm"],
                "pleura_mm": (self.x_pleura + self.delta2) * 1000.0, "lung_mm": self.x_lung * 1000.0}

    def _velocity(self, x: float, timestamp_ms: int) -> float:
        """ความเร็วเข็ม (m/s) จากผลต่างความลึกและผลต่าง timestamp ของเอนโค้ดเดอร์"""
        # ตัวอย่างแรก หรือนาฬิกาบอร์ดรีเซ็ต (timestamp ถอยหลัง) → เริ่มอ้างอิงใหม่ v = 0 (กัน V พุ่ง)
        if self.prev_ts_ms is None or timestamp_ms < self.prev_ts_ms:
            v = 0.0
        # ตัวอย่างอยู่ใน ms เดียวกัน (dt = 0) → ใช้ความเร็วล่าสุด ไม่หารศูนย์
        elif timestamp_ms == self.prev_ts_ms:
            return self.prev_v
        else:
            v = (x - self.prev_x) / ((timestamp_ms - self.prev_ts_ms) / 1000.0)

        self.prev_x = x
        self.prev_ts_ms = timestamp_ms
        self.prev_v = v
        return v

    def process_telemetry(self, raw_serial_str):
        """รับข้อความดิบ 'timestamp;enc1;enc2;enc3' (Trig Protocol 2) แล้วคืนคำสั่ง Trig Protocol 3"""
        # 1. ถอดรหัสข้อความจากเอนโค้ดเดอร์ผ่าน SDK (ฟิลด์ไม่ครบหรือไม่ใช่จำนวนเต็ม → ValueError)
        t = self.client.parse_message("trig_protocol_2", raw_serial_str)
        return self.process_encoder(t["timestamp"], t["enc1"], t["enc2"], t["enc3"])

    @staticmethod
    def voltage_from_force(force_n: float) -> float:
        """แรง (N) → แรงดัน 0 – V_MAX (V) แบบเดียวกับ firmware (0–12 N → 0–3.3 V) ปัดทศนิยม 3 ตำแหน่ง (ทำเหมือนกันใน haptic_model.js)"""
        v = min(V_MAX, abs(force_n) / F_FULL_SCALE_N * V_MAX)
        return math.floor(v * 1000.0 + 0.5) / 1000.0

    def step(self, timestamp_ms: int, enc1: int, enc2: int, enc3: int, touch: Optional[int] = None) -> Dict[str, float]:
        """ประมวลผลตัวอย่าง 1 ชุด คืน dict {volt, x, v, f_total} (x = ความลึก เมตร) — คำนวณ touch/ปอด/x_max เสมอ ไม่ว่า send_v จะเปิดหรือไม่"""
        self._apply_pending_encoder_config()  # ใช้ config ใหม่ (ถ้ามี) ก่อนแปลง counts → ตำแหน่งของตัวอย่างนี้

        if touch is None:
            touch = self.touch

        x = self.depth_from_linear_mm(self.joint_values(enc1, enc2, enc3)["linear_mm"])
        v = self._velocity(x, timestamp_ms)
        self.x_max = max(self.x_max, x)

        # เกินระยะฟรีหลังทะลุเยื่อหุ้มปอด = โดนปอด → แจ้ง API (1 = โดนปอด, 0 = ไม่โดน)
        self._set_lung_state(x > self.x_lung)

        f_total = self.calculate_f_total(x, v, self.x_max)
        volt = 0.0 if touch == 0 else self.voltage_from_force(f_total)   # touch = 0 (ไม่สัมผัส) = ปล่อยแรง = 0 V
        self.last_step = {"volt": volt, "x": x, "v": v, "f_total": f_total}
        return self.last_step

    def process_encoder(self, timestamp_ms: int, enc1: int, enc2: int, enc3: int, touch: Optional[int] = None):
        """ประมวลผลตัวอย่างเอนโค้ดเดอร์ 1 ชุด  cmd = model.process_encoder(*sample)

        คำนวณสถานะ (touch / ปอด / x_max) เสมอ | คืนข้อความ Trig Protocol 3 ("V") เฉพาะเมื่อ send_v เปิด (HAPTIC_SEND_V=1) ไม่งั้นคืน None
        """
        r = self.step(timestamp_ms, enc1, enc2, enc3, touch)
        if not self.send_v:
            return None
        return self.client.build_message("trig_protocol_3", {"V": r["volt"]})


# --- ทดสอบจำลองการทำงาน ---
if __name__ == "__main__":
    model = TissueResistanceModel()

    # ตัวอย่างทดสอบ: ข้อความจากเอนโค้ดเดอร์ "timestamp(ms);enc1;enc2;enc3"
    # enc1 = Linear (cpr 2400, offset 0 → 100 counts = 2.49 mm) ค่าจริงต้องตั้ง offset/home_val ใน model.axes (Set Zero) ก่อน
    test_input = "1000;100;0;0"
    output_cmd = model.process_telemetry(test_input)   # None เมื่อ send_v ปิด (ค่าเริ่มต้น)

    print(f"📥 Input (timestamp;enc1;enc2;enc3): {test_input}")
    print(f"📤 Output Command (V, 0-3.3 V): {output_cmd}")