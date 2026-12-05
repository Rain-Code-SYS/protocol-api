"""ทดสอบการเชื่อม Trig Protocol 1 (age) เข้ากับชั้นผิวหนังใน TissueResistanceModel"""
import unittest
from unittest import mock

from tests.helpers import offline_client
import math

import tissue_model
from tissue_model import (AGE_SKIN_PROFILES, DEFAULT_HOME, ENC_CPR, LINEAR_CPR, HAPTIC_DELTA, HAPTIC_X_P, HAPTIC_X_PLEURA,
                          HAPTIC_X_TRANS, L_OFFSET_M, PULLEY_PD_MM, TissueResistanceModel, get_transform, home_counts,
                          joint_value, linear_mm, needle_tip, offset_for_zero, theta)


def make_model():
    model = TissueResistanceModel()
    model.client = offline_client()  # ใช้ Schema จากไฟล์ ไม่ยิง HTTP
    return model


class AgeProfileTests(unittest.TestCase):
    def test_adult_profile_equals_original_defaults(self):
        m = make_model()
        self.assertEqual(m.k_skin, AGE_SKIN_PROFILES[1]["k_skin"])
        self.assertEqual(m.x_p, HAPTIC_X_P / 1000.0)

    def test_apply_age_sets_skin_parameters(self):
        m = make_model()
        for code, profile in AGE_SKIN_PROFILES.items():
            with self.subTest(age=profile["label"]):
                m.apply_age(code)
                self.assertEqual((m.k_skin, m.x_p, m.age_code), (profile["k_skin"], 0.004, code))   # x_p เท่ากันทุกกลุ่มอายุ

    def test_invalid_age_rejected_and_state_unchanged(self):
        m = make_model()
        m.apply_age(0)
        with self.assertRaises(ValueError):
            m.apply_age(3)
        self.assertEqual(m.age_code, 0)
        self.assertEqual(m.k_skin, AGE_SKIN_PROFILES[0]["k_skin"])

    def test_profiles_keep_layers_ordered(self):
        m = make_model()
        for code in AGE_SKIN_PROFILES:
            m.apply_age(code)
            self.assertLess(m.x_p + m.delta1, m.x_trans)
            self.assertLess(m.x_trans, m.x_pleura)


class SkinForceDiffersByAgeTests(unittest.TestCase):
    def skin_force(self, age, x=0.0015):
        m = make_model()
        m.apply_age(age)
        return m.calculate_f_total(x, 0.0, 0.0)  # v=0 → ไม่มีแรงเสียดทาน เหลือแรงสปริงผิวหนัง

    def test_same_depth_gives_different_force(self):
        ped, adult, ger = (self.skin_force(a) for a in (0, 1, 2))
        self.assertAlmostEqual(ped, 800.0 * 0.0015)
        self.assertAlmostEqual(adult, 1200.0 * 0.0015)
        self.assertAlmostEqual(ger, 1000.0 * 0.0015)
        self.assertEqual(len({round(ped, 6), round(adult, 6), round(ger, 6)}), 3)

    def test_puncture_peak_force_matches_profile(self):
        for code, profile in AGE_SKIN_PROFILES.items():
            with self.subTest(age=profile["label"]):
                m = make_model()
                m.apply_age(code)
                self.assertAlmostEqual(m.f_blend1(m.x_p), profile["k_skin"] * 0.004)

    def test_puncture_depth_is_firmware_4mm_for_every_age(self):
        # ทุกกลุ่มอายุทะลุผิวหนังที่ 4 mm (haptic_params.x_p) ต่างกันเฉพาะความแข็ง k_skin
        x = 0.0035
        for code in AGE_SKIN_PROFILES:
            with self.subTest(age=code):
                m = make_model()
                m.apply_age(code)
                self.assertTrue(x < m.x_p)
                self.assertAlmostEqual(m.calculate_f_total(x, 0.0, x - 1e-6), m.k_skin * x)
                self.assertTrue(m.x_p <= 0.0041 < m.x_p + m.delta1)


class HapticConstantsTests(unittest.TestCase):
    def test_contract_values(self):
        self.assertEqual((PULLEY_PD_MM, ENC_CPR, L_OFFSET_M), (19.01, 1600, 0.01))
        self.assertEqual(LINEAR_CPR, 2400)
        self.assertEqual((HAPTIC_X_P, HAPTIC_X_TRANS, HAPTIC_X_PLEURA, HAPTIC_DELTA), (4.0, 12.0, 25.0, 1.5))
        self.assertEqual(DEFAULT_HOME, {"Joint_YAW": 0.0, "Joint_PITCH": 90.0, "Linear_INS": -10.0})

    def test_model_zones_use_constants(self):
        m = make_model()
        self.assertAlmostEqual(m.x_p, 0.004)
        self.assertAlmostEqual(m.x_trans, 0.012)
        self.assertAlmostEqual(m.x_pleura, 0.025)
        self.assertAlmostEqual(m.delta1, 0.0015)
        self.assertAlmostEqual(m.delta2, 0.0015)
        self.assertAlmostEqual(m.x_lung, 0.0335)
        self.assertEqual(m.pulley_pd_mm, PULLEY_PD_MM)
        self.assertAlmostEqual(m.free_before, 0.010)   # = -home_val ของ Linear


class Protocol1LinkTests(unittest.TestCase):
    def test_apply_protocol1_value_decodes_and_configures(self):
        m = make_model()
        # age=0 (Pediatric), difficulty=2, case_type=1, practice_mode=1
        value = m.client.encode_bitfield(
            "trig_protocol_1", {"age": 0, "difficulty": 2, "case_type": 1, "practice_mode": 1}
        )
        settings = m.apply_protocol1_value(value)
        self.assertEqual(settings["age"], 0)
        self.assertEqual(m.k_skin, AGE_SKIN_PROFILES[0]["k_skin"])
        self.assertEqual(m.settings["difficulty"], 2)

    def test_127_and_128_rejected_before_changing_model(self):
        m = make_model()
        m.apply_age(2)
        for bad in (127, 128):
            with self.subTest(value=bad):
                with self.assertRaises(ValueError):
                    m.apply_protocol1_value(bad)
        self.assertEqual(m.age_code, 2)  # ไม่ถูกแตะ

    def test_apply_settings_resets_motion_state(self):
        m = make_model()
        m.x_max = 0.02
        m.prev_x = 0.03
        m.apply_settings({"age": 1, "difficulty": 0, "case_type": 0, "practice_mode": 0})
        self.assertEqual((m.x_max, m.prev_x), (0.0, None))

    def test_apply_settings_requires_age(self):
        with self.assertRaises(KeyError):
            make_model().apply_settings({"difficulty": 1})

    def test_apply_latest_session_uses_last_trig1_session(self):
        m = make_model()
        fake = mock.Mock()
        fake.json.return_value = [
            {"protocol_id": "trig_protocol_1", "settings": {"age": 0, "difficulty": 0, "case_type": 0, "practice_mode": 0}},
            {"protocol_id": "trig_protocol_1", "settings": {"age": 2, "difficulty": 1, "case_type": 0, "practice_mode": 0}},
        ]
        with mock.patch("tissue_model.requests.get", return_value=fake):
            settings = m.apply_latest_session()
        self.assertEqual(settings["age"], 2)
        self.assertEqual(m.k_skin, AGE_SKIN_PROFILES[2]["k_skin"])

    def test_apply_latest_session_returns_none_when_empty(self):
        m = make_model()
        fake = mock.Mock()
        fake.json.return_value = []
        with mock.patch("tissue_model.requests.get", return_value=fake):
            self.assertIsNone(m.apply_latest_session())


class KinematicsHandCalcTests(unittest.TestCase):
    """ค่าคำนวณมือ (ตาม encoder_debugger.py): theta = net/cpr*2pi ; linear = theta*D/2"""

    def test_linear_cpr_counts_is_one_pulley_circumference(self):
        # Linear encoder E38-S6-600: 600 PPR x4 = 2400 counts/rev (differs from the reference's 1600)
        self.assertAlmostEqual(theta(1600), 2 * math.pi)               # yaw/pitch default cpr 1600
        self.assertAlmostEqual(linear_mm(2400, cpr=LINEAR_CPR), math.pi * 19.01)
        self.assertAlmostEqual(linear_mm(2400, cpr=LINEAR_CPR), 59.72, places=2)
        self.assertAlmostEqual(linear_mm(1731, cpr=LINEAR_CPR), 43.08, delta=0.01)   # measured full stroke ~44 mm
        self.assertAlmostEqual(linear_mm(800), 29.86, places=2)

    def test_400_counts_is_90_degrees(self):
        self.assertAlmostEqual(joint_value("Joint_YAW", 400), 90.0)
        self.assertAlmostEqual(joint_value("Joint_PITCH", 400), 90.0)
        self.assertAlmostEqual(joint_value("Joint_YAW", -800), -180.0)

    def test_offset_and_invert(self):
        self.assertAlmostEqual(joint_value("Joint_YAW", 500, offset=100), 90.0)
        self.assertAlmostEqual(joint_value("Joint_YAW", 500, offset=100, invert=True), -90.0)
        self.assertAlmostEqual(linear_mm(1700, offset=100, invert=True), -math.pi * 19.01)
        self.assertAlmostEqual(theta(1000, cpr=2000), math.pi)
        with self.assertRaises(ValueError):
            theta(1, cpr=0)
        with self.assertRaises(ValueError):
            joint_value("Slider_MOTOR", 1)

    def test_home_counts(self):
        self.assertEqual(home_counts("Linear_INS", -10.0, LINEAR_CPR), -402)      # round(-10 / 0.024884) = -401.9
        self.assertEqual(home_counts("Joint_PITCH", 90.0), 400)
        self.assertEqual(home_counts("Joint_YAW", 0.0), 0)
        self.assertEqual(home_counts("Joint_YAW", 180.0), 800)
        self.assertEqual(home_counts("Joint_YAW", 90.0, cpr=2000), 500)
        self.assertEqual(home_counts("Linear_INS", PULLEY_PD_MM * math.pi, LINEAR_CPR), 2400)
        with self.assertRaises(ValueError):
            home_counts("nope", 1.0)

    def test_set_zero_round_trip_gives_home_value(self):
        for joint, raw, invert in (("Joint_PITCH", 12345, False), ("Joint_PITCH", 12345, True),
                                   ("Linear_INS", -999, False), ("Linear_INS", 777, True), ("Joint_YAW", 5, False)):
            with self.subTest(joint=joint, raw=raw, invert=invert):
                hv = DEFAULT_HOME[joint]
                cpr = LINEAR_CPR if joint == "Linear_INS" else ENC_CPR
                off = offset_for_zero(raw, home_counts(joint, hv, cpr), invert)
                got = joint_value(joint, raw, off, cpr, invert)
                self.assertAlmostEqual(got, hv, delta=0.05 if joint == "Linear_INS" else 0.1)

    def test_offset_for_zero_hand_values(self):
        self.assertEqual(offset_for_zero(1000, -402), 1402)
        self.assertEqual(offset_for_zero(1000, -402, invert=True), 598)


class TransformTests(unittest.TestCase):
    def assertPoint(self, got, want):
        for g, w in zip(got, want):
            self.assertAlmostEqual(g, w, places=9)

    def test_pitch_about_y_then_yaw_about_z(self):
        h = math.pi / 2
        self.assertPoint(get_transform([(0, 0, 1)], 0.0, h)[0], (1, 0, 0))      # pitch 90: +z -> +x
        self.assertPoint(get_transform([(0, 0, 1)], h, h)[0], (0, 1, 0))        # + yaw 90 -> +y
        self.assertPoint(get_transform([(0, 0, 1)], -h, h)[0], (0, -1, 0))      # yaw -90 -> -y
        self.assertPoint(get_transform([(1, 0, 0)], 0.0, h)[0], (0, 0, -1))     # +x -> -z
        self.assertPoint(get_transform([(0, 1, 0)], h, 0.0)[0], (-1, 0, 0))     # yaw อย่างเดียว +y -> -x
        self.assertPoint(get_transform([(0.1, 0.2, 0.3)], 0.0, 0.0)[0], (0.1, 0.2, 0.3))

    def test_matches_rz_ry_formula(self):
        yaw, pitch, p = 0.7, 1.3, (0.05, -0.02, 0.1)
        cy, sy, cp, sp = math.cos(yaw), math.sin(yaw), math.cos(pitch), math.sin(pitch)
        x1, z1 = p[0] * cp + p[2] * sp, -p[0] * sp + p[2] * cp
        self.assertPoint(get_transform([p], yaw, pitch)[0], (x1 * cy - p[1] * sy, x1 * sy + p[1] * cy, z1))

    def test_needle_tip(self):
        h = math.pi / 2
        self.assertPoint(needle_tip(0.0, 0.0, 0.0), (0, 0, L_OFFSET_M))
        self.assertPoint(needle_tip(0.0, h, 0.0), (0.01, 0, 0))
        self.assertPoint(needle_tip(0.0, h, -10.0), (0, 0, 0))                   # hard stop (home -10 mm) = ปลายเข็มที่จุดกำเนิด
        self.assertPoint(needle_tip(-h, h, 30.0), (0, -0.04, 0))                 # ท่า yaw -90, pitch 90: ชี้ -y ยาว 10+30 mm

    def test_home_pose_points_plus_x_so_settings_view_needs_yaw_minus_90_for_minus_y(self):
        # home (yaw 0, pitch 90) ปลายเข็มชี้ +x; หน้า Settings ต้องการ -y => หมุนภาพ yaw -90° (ดู HANDOFF)
        tip = needle_tip(0.0, math.pi / 2, 30.0)
        self.assertGreater(tip[0], 0)
        self.assertAlmostEqual(tip[1], 0.0)


class DepthFormulaTests(unittest.TestCase):
    """ความลึก x = linear_mm ตรงๆ (ไม่มี free_before): Linear home -10 mm ที่ hard stop, x = 0 ที่ผิวหนัง"""

    def test_default_axes_mapping(self):
        m = make_model()
        self.assertEqual({k: (a.channel, a.cpr, a.offset, a.home_val, a.invert) for k, a in m.axes.items()},
                         {"yaw": ("enc3", 1600.0, 0, 0.0, False), "pitch": ("enc2", 1600.0, 0, 90.0, True),
                          "linear": ("enc1", 2400.0, 0, -10.0, False)})

    def test_default_cpr_locked(self):
        # Linear differs from the reference (1600): encoder E38-S6-600 = 600 PPR x4 = 2400 counts/rev; yaw/pitch unverified
        m = make_model()
        self.assertEqual({k: a.cpr for k, a in m.axes.items()}, {"yaw": 1600.0, "pitch": 1600.0, "linear": 2400.0})
        self.assertEqual((ENC_CPR, LINEAR_CPR), (1600, 2400))
        self.assertEqual(home_counts("Joint_PITCH", 90.0), 400)   # 400 counts = 90 deg at cpr 1600

    def test_depth_is_linear_mm_without_free_before(self):
        m = make_model()
        self.assertAlmostEqual(m.pose(2400, 0, 0)["depth_mm"], 59.72, places=2)
        self.assertAlmostEqual(m.pose(0, 0, 0)["depth_mm"], 0.0)
        self.assertAlmostEqual(m.pose(-402, 0, 0)["depth_mm"], -10.0, delta=0.004)
        m.free_before = 0.5                              # เปลี่ยน free_before ไม่กระทบความลึก
        self.assertAlmostEqual(m.pose(-402, 0, 0)["depth_mm"], -10.0, delta=0.004)

    def test_depth_comes_from_linear_channel_not_other_encoders(self):
        m = make_model()
        a = m.pose(100, 0, 0)["depth_mm"]
        b = m.pose(100, 999, -999)["depth_mm"]
        self.assertAlmostEqual(a, b)
        self.assertAlmostEqual(a, 100 * math.pi * 19.01 / 2400)

    def test_pose_angles(self):
        m = make_model()
        p = m.pose(0, -400, 200)     # enc3 = yaw 45 deg, enc2 = pitch 90 deg (pitch invert: counts DEcrease when bending down)
        self.assertAlmostEqual(p["yaw_deg"], 45.0)
        self.assertAlmostEqual(p["pitch_deg"], 90.0)
        self.assertAlmostEqual(p["lung_mm"], 33.5)
        self.assertAlmostEqual(p["pleura_mm"], 26.5)

    def test_invert_flips_direction(self):
        m = make_model()
        m.apply_encoder_config(self.config(linear_invert=True))
        self.assertAlmostEqual(m.pose(-2400, 0, 0)["depth_mm"], 59.72, places=2)

    @staticmethod
    def config(linear_invert=False, linear_offset=0):
        return {
            "Joint_YAW": {"encoder_id": "Enc_2", "cpr": 1600, "offset": 0, "home_val": 0.0, "invert": False},
            "Joint_PITCH": {"encoder_id": "Enc_3", "cpr": 1600, "offset": 0, "home_val": 90.0, "invert": False},
            "Linear_INS": {"encoder_id": "Enc_1", "cpr": 2400, "offset": linear_offset, "home_val": -10.0,
                           "invert": linear_invert},
            "needs_rezero": False,
        }

    def test_apply_encoder_config_new_shape(self):
        m = make_model()
        m.apply_encoder_config(self.config(linear_offset=1402))
        self.assertEqual(m.axes["linear"].offset, 1402)
        self.assertAlmostEqual(m.pose(1402, 0, 0)["depth_mm"], 0.0)         # raw = offset -> ผิวหนัง
        self.assertAlmostEqual(m.pose(1000, 0, 0)["depth_mm"], -10.0, delta=0.004)   # raw = offset + home_counts

    def test_apply_encoder_config_missing_home_uses_default_and_old_shape_rejected(self):
        m = make_model()
        cfg = self.config()
        del cfg["Joint_PITCH"]["home_val"]
        m.apply_encoder_config(cfg)
        self.assertEqual(m.axes["pitch"].home_val, 90.0)
        old = {"Joint_YAW": {"encoder_id": "Enc_1", "ppr": 2048, "offset": 0},
               "Joint_PITCH": {"encoder_id": "Enc_2", "ppr": 800, "offset": 0},
               "Slider_MOTOR": {"encoder_id": "Enc_3", "ppr": 4096, "offset": 0}}
        with self.assertRaises(ValueError):
            m.apply_encoder_config(old)
        bad = self.config()
        bad["Joint_YAW"]["encoder_id"] = "Enc_1"       # ซ้ำกับ Linear
        with self.assertRaises(ValueError):
            m.apply_encoder_config(bad)
        self.assertEqual(m.axes["pitch"].home_val, 90.0)   # ผิด = ไม่แตะโมเดล

    def test_missing_joint_raises_key_error(self):
        cfg = self.config()
        del cfg["Linear_INS"]
        with self.assertRaises(KeyError):
            make_model().apply_encoder_config(cfg)


class SendVTests(unittest.TestCase):
    def test_default_off_returns_none_but_still_computes_state(self):
        self.assertFalse(tissue_model.SEND_V)
        m = make_model()
        self.assertFalse(m.send_v)
        self.assertIsNone(m.process_encoder(1000, 0, 0, 0))
        self.assertIsNone(m.process_encoder(1010, 1050, 0, 0))    # 1050 counts = 26.1 mm: ผ่านเยื่อหุ้มปอด
        self.assertGreater(m.x_max, 0.026)
        self.assertEqual(m.last_step["x"], m.x_max)

    def test_enabled_returns_protocol3_voltage(self):
        m = make_model()
        m.send_v = True
        self.assertEqual(m.process_encoder(1000, 0, 0, 0), "0.0")      # x = 0 v = 0 -> แรง 0
        out = m.process_encoder(1010, 100, 0, 0)                        # 2.49 mm ลึก
        self.assertEqual(len(out.split(";")), 1)
        self.assertGreater(float(out), 0.0)
        self.assertEqual(m.process_encoder(1020, 100, 0, 0, touch=0), "0.0")   # ปล่อยแรง

    def test_voltage_from_force(self):
        vf = TissueResistanceModel.voltage_from_force
        self.assertEqual(vf(0.0), 0.0)
        self.assertEqual(vf(6.0), 1.65)
        self.assertEqual(vf(-6.0), 1.65)
        self.assertEqual(vf(100.0), 3.3)
        self.assertEqual(vf(12.0), 3.3)

    def test_env_flag_parsing(self):
        import os
        import subprocess
        import sys
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for value, want in (("1", "True"), ("0", "False"), (None, "False")):
            env = {k: v for k, v in os.environ.items() if k != "HAPTIC_SEND_V"}
            if value is not None:
                env["HAPTIC_SEND_V"] = value
            out = subprocess.run([sys.executable, "-c", "import tissue_model; print(tissue_model.SEND_V)"],
                                 cwd=root, env=env, capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(out, want, value)


class TelemetryStillWorksTests(unittest.TestCase):
    def test_process_telemetry_returns_protocol3_message(self):
        m = make_model()
        m.apply_age(0)
        m.send_v = True
        out = m.process_telemetry("1000;100;0;0")  # timestamp;enc1;enc2;enc3
        self.assertEqual(len(out.split(";")), 1)   # Trig Protocol 3 = แรงดัน V ค่าเดียว
        self.assertTrue(0.0 <= float(out) <= 3.3)


if __name__ == "__main__":
    unittest.main()