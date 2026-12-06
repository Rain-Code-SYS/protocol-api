"""ทดสอบการใช้ encoder_config.json (ชุดเดียวกับหน้า Settings) กับ TissueResistanceModel (สคีมา cpr/offset/home_val/invert)"""
import json
import math
import os
import tempfile
import time
import unittest
from unittest import mock

import encoder_service

import requests

from encoder_service import DEFAULT_CONFIG, EncoderService, home_counts
from tests.helpers import offline_client
from tissue_model import ENCODER_CONFIG_AXES, TissueResistanceModel, joint_value

# CONFIG ด้านล่างเป็นค่าตั้งเอง (yaw=Enc_2, pitch=Enc_3) ซึ่งต่างจากค่าเริ่มต้น (yaw=Enc_3, pitch=Enc_2) โดยตั้งใจ
CONFIG = {
    "Joint_YAW": {"encoder_id": "Enc_2", "cpr": 1600, "offset": 100, "home_val": 0.0, "invert": False},
    "Joint_PITCH": {"encoder_id": "Enc_3", "cpr": 1600, "offset": 0, "home_val": 90.0, "invert": True},
    "Linear_INS": {"encoder_id": "Enc_1", "cpr": 1600, "offset": 50, "home_val": -10.0, "invert": False},
}

_unlock = mock.patch.object(encoder_service, "HARDWARE_LOCKED", False)   # ทดสอบพฤติกรรมแก้ค่าได้; ตัวล็อกทดสอบใน test_encoder_lock.py


_PITCH_HOME = encoder_service.DEFAULT_CONFIG["Joint_PITCH"]["home_val"]


def setUpModule():
    _unlock.start()
    encoder_service.DEFAULT_CONFIG["Joint_PITCH"]["home_val"] = 90.0   # เทสต์กลไกเดิมอ้างท่าอ้างอิง reference (pitch 90°); ค่าจริงของผลิตภัณฑ์ทดสอบใน test_encoder_lock.py


def tearDownModule():
    encoder_service.DEFAULT_CONFIG["Joint_PITCH"]["home_val"] = _PITCH_HOME
    _unlock.stop()


def make_model():
    model = TissueResistanceModel()
    model.client = offline_client()
    return model


def axis_tuple(c):
    return (c.channel, c.cpr, c.offset, c.home_val, c.invert)


class ApplyEncoderConfigTests(unittest.TestCase):
    def test_maps_joints_to_axes(self):
        m = make_model()
        m.apply_encoder_config(CONFIG)
        self.assertEqual(axis_tuple(m.axes["yaw"]), ("enc2", 1600.0, 100, 0.0, False))
        self.assertEqual(axis_tuple(m.axes["pitch"]), ("enc3", 1600.0, 0, 90.0, True))
        self.assertEqual(axis_tuple(m.axes["linear"]), ("enc1", 1600.0, 50, -10.0, False))

    def test_extra_top_level_keys_are_ignored(self):
        m = make_model()
        m.apply_encoder_config({**CONFIG, "needs_rezero": True, "legacy": {"x": 1}})
        self.assertEqual(m.axes["yaw"].offset, 100)

    def test_invalid_config_leaves_model_untouched(self):
        bad_cases = {
            "missing joint": {k: v for k, v in CONFIG.items() if k != "Joint_YAW"},
            "unknown encoder": {**CONFIG, "Joint_YAW": {**CONFIG["Joint_YAW"], "encoder_id": "Enc_9"}},
            "zero cpr": {**CONFIG, "Joint_YAW": {**CONFIG["Joint_YAW"], "cpr": 0}},
            "duplicate encoder": {**CONFIG, "Joint_YAW": {**CONFIG["Joint_YAW"], "encoder_id": "Enc_3"}},
        }
        for name, cfg in bad_cases.items():
            with self.subTest(case=name):
                m = make_model()
                before = {a: axis_tuple(c) for a, c in m.axes.items()}
                with self.assertRaises((KeyError, ValueError)):
                    m.apply_encoder_config(cfg)
                self.assertEqual(before, {a: axis_tuple(c) for a, c in m.axes.items()})

    def test_defaults_match_reference(self):
        m = make_model()
        self.assertEqual({a: c.channel for a, c in m.axes.items()}, {"yaw": "enc3", "pitch": "enc2", "linear": "enc1"})
        self.assertEqual({a: c.cpr for a, c in m.axes.items()}, {"yaw": 1600.0, "pitch": 1600.0, "linear": 2400.0})


class LoadersTests(unittest.TestCase):
    def test_load_from_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "encoder_config.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(CONFIG, f)
            m = make_model()
            self.assertEqual(m.load_encoder_config(path), CONFIG)
            self.assertEqual(m.axes["yaw"].offset, 100)

    def test_tracked_config_file_is_reference_config(self):
        """encoder_config.json ที่ track ใน git = ค่า reference และโมเดลโหลดได้"""
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "encoder_config.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        expected = {j: {**c, **({"home_val": _PITCH_HOME} if j == "Joint_PITCH" else {})} for j, c in DEFAULT_CONFIG.items()}   # ค่าจริงของผลิตภัณฑ์ (ไม่ใช่ที่ hook ของโมดูลปรับเป็น 90)
        self.assertEqual({k: data[k] for k in DEFAULT_CONFIG}, expected)
        self.assertTrue(data["needs_rezero"])
        make_model().apply_encoder_config(data)

    def test_load_from_api(self):
        m = make_model()
        fake = mock.Mock()
        fake.json.return_value = {"connected": True, "config": CONFIG, "raw": {}}
        with mock.patch("tissue_model.requests.get", return_value=fake) as get:
            m.apply_encoder_config_from_api()
        self.assertTrue(get.call_args.args[0].endswith("/encoder/state"))
        self.assertTrue(m.axes["pitch"].invert)
        self.assertEqual(m.axes["pitch"].channel, "enc3")


class DefaultMappingLockTests(unittest.TestCase):
    """ล็อกการจับคู่ encoder เริ่มต้น: Joint_YAW = Enc_3, Joint_PITCH = Enc_2, Linear_INS = Enc_1
    ต่างจาก reference (yaw=Enc_2, pitch=Enc_3) โดยตั้งใจ — วัดจากเครื่องจริง (ดู docs/MIGRATION_SPEC.md §12)"""
    EXPECTED = {"Joint_YAW": "Enc_3", "Joint_PITCH": "Enc_2", "Linear_INS": "Enc_1"}

    def test_service_default_config(self):
        self.assertEqual({j: c["encoder_id"] for j, c in DEFAULT_CONFIG.items()}, self.EXPECTED)

    def test_model_default_axes(self):
        m = make_model()
        self.assertEqual({a: c.channel for a, c in m.axes.items()}, {"yaw": "enc3", "pitch": "enc2", "linear": "enc1"})
        j = m.joint_values(0, -400, 200)    # Enc_2 (pitch invert) = pitch 90 deg, Enc_3 = yaw 45 deg
        self.assertAlmostEqual(j["pitch_deg"], 90.0)
        self.assertAlmostEqual(j["yaw_deg"], 45.0)

    def test_shipped_encoder_config_json(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "encoder_config.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual({j: data[j]["encoder_id"] for j in self.EXPECTED}, self.EXPECTED)


class BackendDefaultsTests(unittest.TestCase):
    def test_model_defaults_equal_backend_defaults(self):
        """หน้า Settings (backend) กับค่าตั้งต้นของโมเดลต้องตรงกัน"""
        m = make_model()
        for joint, axis in ENCODER_CONFIG_AXES.items():
            cal, cfg = m.axes[axis], DEFAULT_CONFIG[joint]
            with self.subTest(joint=joint):
                self.assertEqual((cal.channel, cal.cpr, cal.home_val, cal.invert),
                                 (cfg["encoder_id"].lower().replace("_", ""), float(cfg["cpr"]), cfg["home_val"], cfg["invert"]))

    def test_service_zero_makes_model_read_home_val(self):
        """Set Zero ใน service แล้วโมเดลที่ใช้ config นั้นอ่านค่า = home_val (ตรงกันทั้งสองฝั่ง)"""
        with tempfile.TemporaryDirectory() as tmp:
            svc = EncoderService(os.path.join(tmp, "c.json"))
            svc._connected, svc.last_rx = True, time.monotonic()
            svc.raw.update(Enc_1=777, Enc_2=-333, Enc_3=1234)
            for j in DEFAULT_CONFIG:
                svc.zero(j)
            m = make_model()
            m.apply_encoder_config(svc.state()["config"])
            jv = m.joint_values(777, -333, 1234)
            self.assertAlmostEqual(jv["yaw_deg"], 0.0, places=6)
            self.assertAlmostEqual(jv["pitch_deg"], 90.0, places=6)
            self.assertAlmostEqual(jv["linear_mm"], home_counts("Linear_INS", -10.0, 2400) * math.pi * 19.01 / 2400, places=6)


class AutoSyncTests(unittest.TestCase):
    @staticmethod
    def api(config):
        resp = mock.Mock()
        resp.json.return_value = {"config": config}
        return mock.patch("tissue_model.requests.get", return_value=resp)

    def test_new_config_is_applied_at_next_sample(self):
        m = make_model()
        self.assertEqual(m.axes["yaw"].offset, 0)
        with self.api(CONFIG):
            self.assertTrue(m.fetch_encoder_config())
        self.assertEqual(m.axes["yaw"].offset, 0)
        m.process_encoder(1000, 0, 0, 0)
        self.assertEqual(m.axes["yaw"].offset, 100)
        with self.api(CONFIG):
            self.assertFalse(m.fetch_encoder_config())

    def test_api_down_keeps_current_config(self):
        m = make_model()
        with mock.patch("tissue_model.requests.get", side_effect=requests.ConnectionError("down")):
            self.assertFalse(m.fetch_encoder_config())
        m.process_encoder(1000, 0, 0, 0)
        self.assertEqual(m.axes["yaw"].cpr, 1600.0)

    def test_invalid_config_is_ignored_and_not_retried(self):
        m = make_model()
        bad = {**CONFIG, "Joint_YAW": {**CONFIG["Joint_YAW"], "encoder_id": "Enc_9"}}
        with self.api(bad):
            self.assertTrue(m.fetch_encoder_config())
        with mock.patch("builtins.print"):
            m.process_encoder(1000, 0, 0, 0)
        self.assertEqual(m.axes["yaw"].channel, "enc3")
        with self.api(bad):
            self.assertFalse(m.fetch_encoder_config())

    def test_background_thread_polls_until_stopped(self):
        m = make_model()
        with mock.patch.object(m, "fetch_encoder_config") as fetch:
            m.start_encoder_config_sync(0.005)
            end = time.time() + 1
            while fetch.call_count < 3 and time.time() < end:
                time.sleep(0.005)
            m.stop_encoder_config_sync()
            time.sleep(0.05)
            count = fetch.call_count
            time.sleep(0.05)
        self.assertGreaterEqual(count, 3)
        self.assertEqual(fetch.call_count, count)


class PoseTests(unittest.TestCase):
    def test_pose_has_no_side_effects(self):
        m = make_model()
        with mock.patch.object(m, "_notify_lung") as notify:
            m.pose(0, 0, 4000)
        notify.assert_not_called()

    def test_pose_keys(self):
        p = make_model().pose(0, 0, 0)
        for k in ("pitch_deg", "yaw_deg", "depth_mm", "pleura_mm", "lung_mm"):
            self.assertIn(k, p)


class PitchInvertDefaultTests(unittest.TestCase):
    """Measured on the real device with an inclinometer: Joint_PITCH (Enc_2) counts DEcrease when the arm bends down
    (+66.65 deg <-> e2 = -450, -39.9 deg <-> e2 = -1; 449 counts / 106.55 deg = 4.214 counts/deg, cpr kept 1600).
    So default invert: pitch True; yaw False (CW rotation -> counts decrease = reference sign); linear False."""

    def test_default_invert_flags(self):
        self.assertEqual({j: c["invert"] for j, c in DEFAULT_CONFIG.items()},
                         {"Joint_YAW": False, "Joint_PITCH": True, "Linear_INS": False})
        m = make_model()
        self.assertEqual({a: c.invert for a, c in m.axes.items()}, {"yaw": False, "pitch": True, "linear": False})
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "encoder_config.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual({j: data[j]["invert"] for j in DEFAULT_CONFIG}, {"Joint_YAW": False, "Joint_PITCH": True, "Linear_INS": False})

    def test_migrated_config_gets_pitch_invert_true(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "c.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"Joint_PITCH": {"encoder_id": "Enc_2", "ppr": 400, "offset": 5}}, f)
            self.assertTrue(EncoderService(path).config["Joint_PITCH"]["invert"])

    def test_hand_computed_span_449_counts_is_101_deg(self):
        cal = make_model().axes["pitch"]
        lo = joint_value("Joint_PITCH", -450, cal.offset, cal.cpr, cal.invert)
        hi = joint_value("Joint_PITCH", -1, cal.offset, cal.cpr, cal.invert)
        self.assertAlmostEqual(lo, 450 / 1600 * 360)
        self.assertAlmostEqual(hi, 1 / 1600 * 360)
        self.assertAlmostEqual(lo - hi, 449 / 1600 * 360)      # = +101.025 deg: bending down (counts fall) increases pitch
        self.assertAlmostEqual(lo - hi, 101.0, delta=0.03)


if __name__ == "__main__":
    unittest.main()
