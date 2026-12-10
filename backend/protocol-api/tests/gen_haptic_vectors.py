"""สร้าง tests/haptic_vectors.json จาก tissue_model.py (Python) เป็นค่าอ้างอิงให้ static/haptic_model.js (JavaScript)

รัน (จากโฟลเดอร์ protocol-api):  python -m tests.gen_haptic_vectors
แล้วตรวจฝั่ง JS:                 node --test
แก้สูตรใน tissue_model.py เมื่อไร ให้รันสองคำสั่งนี้ซ้ำ (test_haptic_vectors.py จะเตือนถ้าไฟล์ JSON ไม่ตรงกับโค้ด Python)
"""
import json
import math
import os
import random

from tests.helpers import offline_client
from tissue_model import (ENC_CPR, LINEAR_CPR, PULLEY_PD_MM, TissueResistanceModel, get_transform, home_counts, joint_value,
                          linear_mm, needle_tip, offset_for_zero)

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "haptic_vectors.json")

DEFAULT_CONFIG = {
    "Joint_YAW": {"encoder_id": "Enc_3", "cpr": 1600, "offset": 0, "home_val": 0.0, "invert": False},
    "Joint_PITCH": {"encoder_id": "Enc_2", "cpr": 1600, "offset": 0, "home_val": 90.0, "invert": True},
    "Linear_INS": {"encoder_id": "Enc_1", "cpr": 2400, "offset": 0, "home_val": -10.0, "invert": False},
}
CUSTOM_CONFIG = {
    "Joint_YAW": {"encoder_id": "Enc_2", "cpr": 1600, "offset": 40, "home_val": 15.0, "invert": True},
    "Joint_PITCH": {"encoder_id": "Enc_1", "cpr": 2000, "offset": -30, "home_val": 90.0, "invert": False},
    "Linear_INS": {"encoder_id": "Enc_3", "cpr": 1600, "offset": 667, "home_val": -10.0, "invert": True},
}
FLOATS = [0.0, 0.5, 12.0, 1.505, 0.1 + 0.2, 1e-5, 2.5e-5, 0.0001, 0.00012345, 1.5e-7, 5e-324, 100.0,
          123456789.125, 1e15, 999999999999999.9, 1e16, 1.2345678901234567e17, 1e22, 1.7976931348623157e308]


def make_model():
    m = TissueResistanceModel()
    m.client = offline_client()
    m._notify_lung = lambda hit: None        # ไม่ยิง HTTP ไป API ตอนสร้างค่าอ้างอิง
    return m


def raw_from_net(cfg, net):
    """raw ที่ให้ net = (raw - offset) * (invert ? -1 : 1)"""
    return cfg["offset"] + (-net if cfg["invert"] else net)


def sample_values(config, x_mm, yaw_deg, pitch_deg):
    """raw counts (Enc_1..3) ที่ให้ความลึก x_mm (mm), yaw/pitch (deg) ตาม config"""
    vals = {}
    for joint, net in (("Joint_YAW", round(yaw_deg / 360.0 * config["Joint_YAW"]["cpr"])),
                       ("Joint_PITCH", round(pitch_deg / 360.0 * config["Joint_PITCH"]["cpr"])),
                       ("Linear_INS", round(x_mm / (math.pi * PULLEY_PD_MM / config["Linear_INS"]["cpr"])))):
        vals[config[joint]["encoder_id"]] = raw_from_net(config[joint], net)
    return vals["Enc_1"], vals["Enc_2"], vals["Enc_3"]


def build_case(name, config, apply_config, seed, send_v):
    rng = random.Random(seed)
    model = make_model()
    model.send_v = send_v
    steps = []
    if apply_config:
        model.apply_encoder_config(config)
        steps.append({"op": "config", "config": config})
    steps.append({"op": "send_v", "on": send_v})
    ts = 1000
    x_mm = -10.0                                     # ความลึก (mm) กวาดไป-กลับตั้งแต่อากาศถึงโซนปอด (30.5 mm; ลึกสุดจริง ~33 mm)
    direction = 1
    for i in range(400):
        if i in (0, 130, 260):                      # เปลี่ยนกลุ่มอายุ + เริ่มรอบใหม่
            age = (i // 130) % 3
            model.apply_age(age)
            model.reset_state()
            steps.append({"op": "age", "code": age})
            steps.append({"op": "reset"})
        if i == 200:
            model.reset_state()
            steps.append({"op": "reset"})
        x_mm += direction * rng.uniform(0.0, 1.5)
        if x_mm > 33:
            direction = -1
        if x_mm < -10:
            direction = 1
        ts += rng.choice([0, 1, 1, 2, 5, 10, 10, 20])
        if i == 330:
            ts = 20                                  # บอร์ดรีเซ็ตนาฬิกา
        yaw, pitch = rng.uniform(-200, 200), rng.uniform(-60, 120)
        e1, e2, e3 = sample_values(config, x_mm, yaw, pitch)
        touch = rng.choice([None, None, None, 1, 0])
        cmd = model.process_encoder(ts, e1, e2, e3, touch=touch)
        last = dict(model.last_step)
        pose = model.pose(e1, e2, e3)
        steps.append({"op": "sample", "ts": ts, "e": [e1, e2, e3], "touch": touch, "cmd": cmd, "step": last,
                      "pose": pose, "lung": model.lung_hit, "x_max": model.x_max})
    return {"name": name, "steps": steps}


def build_kinematics():
    rng = random.Random(11)
    joints = ("Joint_YAW", "Joint_PITCH", "Linear_INS")
    values = []
    for _ in range(120):
        joint = rng.choice(joints)
        cpr = rng.choice([1600, 2400, 2000, 800])
        raw, offset, invert = rng.randint(-5000, 5000), rng.randint(-800, 800), rng.choice([False, True])
        values.append({"joint": joint, "raw": raw, "offset": offset, "cpr": cpr, "invert": invert,
                       "value": joint_value(joint, raw, offset, cpr, invert),
                       "linear_mm": linear_mm(raw, offset, cpr, invert)})
    homes = [{"joint": j, "home_val": h, "cpr": c, "counts": home_counts(j, h, c)}
             for j, hs in (("Joint_YAW", (0.0, 90.0, -45.0, 12.34, 180.0, 0.1125)),
                           ("Joint_PITCH", (90.0, 0.0, 30.5, -90.0)),
                           ("Linear_INS", (-10.0, 0.0, 60.00, 25.0, -0.0187, 0.0187)))
             for h in hs for c in (1600, 2000, 2400)]
    zeros = [{"raw": r, "home_counts": h, "invert": inv, "offset": offset_for_zero(r, h, inv)}
             for r, h, inv in ((1000, -400, False), (1000, -400, True), (-5, 400, False), (-5, 400, True))]
    pts = [[0, 0, 0.01], [0, 0, -0.01], [0.006, 0, 0.005], [0.1, -0.2, 0.3], [0, 0, 0]]
    transforms = []
    for yaw, pitch in ((0.0, 0.0), (0.0, math.pi / 2), (-math.pi / 2, math.pi / 2), (0.3, 1.2), (-2.5, 0.7), (3.0, -1.0)):
        transforms.append({"yaw": yaw, "pitch": pitch, "points": pts, "out": get_transform(pts, yaw, pitch)})
    tips = [{"yaw": y, "pitch": p, "linear_mm": l, "tip": list(needle_tip(y, p, l))}
            for y, p, l in ((0.0, math.pi / 2, 0.0), (0.0, math.pi / 2, -10.0), (-math.pi / 2, math.pi / 2, 30.0),
                            (0.7, 1.3, 12.5), (-1.1, 0.4, -3.0))]
    return {"values": values, "homes": homes, "zeros": zeros, "transforms": transforms, "tips": tips}


def build_all_cases():
    return [build_case("default-config", DEFAULT_CONFIG, False, 1, False),
            build_case("custom-config", CUSTOM_CONFIG, True, 2, True)]


def main():
    data = {
        "constants": {"PULLEY_PD_MM": PULLEY_PD_MM, "ENC_CPR": ENC_CPR, "LINEAR_CPR": LINEAR_CPR},
        "floats": [[f, str(f)] for f in FLOATS] + [[f, str(f)] for f in
                 (random.Random(7).uniform(0, 1) * 10 ** random.Random(i).randint(-8, 20) for i in range(60))],
        "kinematics": build_kinematics(),
        "cases": build_all_cases(),
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print(f"wrote {OUT}: {sum(len(c['steps']) for c in data['cases'])} steps")


if __name__ == "__main__":
    main()
