"""ตัวช่วยสร้างข้อความเอนโค้ดเดอร์ 'timestamp;enc1;enc2;enc3' สำหรับเทสต์ (ตาม tissue_model แบบ reference)

ช่อง: linear = enc1, yaw = enc2, pitch = enc3 (ตาม model.axes) | ความลึก x = linear_mm ตรงๆ (ไม่มี free_before)
"""
import math

import tissue_model
from tissue_model import home_counts, offset_for_zero

HI_RES_CPR = 3_600_000   # 0.0001 deg/count และ pi*D/cpr = 0.0000166 mm/count (ตัดผล quantization ออกจากเทสต์ฟิสิกส์)


def high_resolution(model, cpr=HI_RES_CPR):
    """ตั้ง cpr สูงทุกแกน และ Set Zero ของ Linear ที่ raw 0 = hard stop (home_val -10 mm) ให้ raw = offset + counts ของความลึก"""
    for axis in model.axes.values():
        axis.cpr = float(cpr)
    lin = model.axes["linear"]
    lin.offset = offset_for_zero(0, home_counts("Linear_INS", lin.home_val, lin.cpr, model.pulley_pd_mm), lin.invert)
    return model


def deg_to_counts(model, axis_name, deg):
    """raw ของ yaw/pitch ที่ให้ joint_value = deg (offset ของแกนนั้นเป็น 0 ในเทสต์)"""
    axis = model.axes[axis_name]
    net = deg * axis.cpr / 360.0
    return round(axis.offset + (-net if axis.invert else net))


def mm_to_raw(model, mm):
    """raw ของ Linear ที่ให้ linear_mm = mm"""
    lin = model.axes["linear"]
    net = mm / (math.pi * model.pulley_pd_mm / lin.cpr)
    return round(lin.offset + (-net if lin.invert else net))


def make_line(model, slider_counts, ts_ms, yaw_deg=0.0, pitch_deg=0.0):
    """สร้างบรรทัด 'ts;enc1;enc2;enc3' โดยจับคู่ช่องตาม model.axes | slider_counts = raw ของ Linear (ดู slider_counts_for_depth)"""
    values = {
        model.axes["pitch"].channel: deg_to_counts(model, "pitch", pitch_deg),
        model.axes["yaw"].channel: deg_to_counts(model, "yaw", yaw_deg),
        model.axes["linear"].channel: int(slider_counts),
    }
    return f"{ts_ms};{values['enc1']};{values['enc2']};{values['enc3']}"


def slider_counts_for_depth(model, x):
    """raw ของ Linear ที่ทำให้เข็มอยู่ลึก x (เมตร) จากผิวหนัง (ปัดขึ้นกันตกชั้นเพราะ floating-point)"""
    c = mm_to_raw(model, x * 1000.0)
    step = -1 if model.axes["linear"].invert else 1
    while model.depth_from_linear_mm(model.joint_values(*_enc_for_linear(model, c))["linear_mm"]) < x:
        c += step
    return c


def _enc_for_linear(model, raw):
    vals = {model.axes["linear"].channel: raw, model.axes["yaw"].channel: 0, model.axes["pitch"].channel: 0}
    return vals["enc1"], vals["enc2"], vals["enc3"]


def expected_voltage(model, enc, v, x_max):
    """V ที่ควรได้จาก enc=(enc1, enc2, enc3) เมื่อความเร็ว v (m/s) และความลึกสูงสุดก่อนหน้า x_max (m): คำนวณซ้ำจากฟังก์ชันของโมเดล ไม่แตะสถานะ"""
    x = model.depth_from_linear_mm(model.joint_values(*enc)["linear_mm"])
    f = model.calculate_f_total(x, v, max(x_max, x))
    return model.voltage_from_force(f)
