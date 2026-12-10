"""ทดสอบระยะฟรีของเข็ม (ฮาร์ดสต็อป -10 mm ถึงผิว / หลังทะลุเยื่อหุ้มปอด 4 mm), ชั้นปอด (เริ่ม 30.5 mm) และ Trig Protocol 4 (lung_hit)"""
import math
import os
import tempfile
import unittest
from unittest import mock

import requests

from tests.helpers import load_schemas, offline_client
from tissue_model import LINEAR_CPR, PULLEY_PD_MM, TissueResistanceModel

MM = 0.001


def make_model():
    """โมเดลความละเอียดสูง (cpr 3.6M) ตัดผล quantization ออกจากเทสต์ฟิสิกส์; ค่า offset = 0 → depth = linear_mm ตรงๆ"""
    model = TissueResistanceModel()
    model.client = offline_client()
    for axis in model.axes.values():
        axis.cpr = 3_600_000.0
    return model


def enc_for_depth(model, x):
    """enc1 (ช่อง Linear_INS) ที่ทำให้เข็มลึก x เมตร (ปัดขึ้นกัน floating-point ให้ไม่ตื้นกว่า x)"""
    cal = model.axes["linear"]
    counts_per_mm = cal.cpr / (3.141592653589793 * model.pulley_pd_mm)
    c = round(x * 1000.0 * counts_per_mm)
    while model.depth_from_linear_mm(model.joint_values(c, 0, 0)["linear_mm"]) < x:
        c += 1
    return c


class LayoutTests(unittest.TestCase):
    def test_default_distances(self):
        m = make_model()
        self.assertAlmostEqual(m.free_before, 10 * MM)           # = -DEFAULT_HOME["Linear_INS"] เท่านั้น (ไม่อยู่ในสูตรความลึก)
        self.assertAlmostEqual(m.free_after, 4 * MM)
        self.assertAlmostEqual(m.x_pleura + m.delta2, 26.5 * MM)  # ผิว → ทะลุเยื่อหุ้มปอด = 25 + 1.5 mm (haptic_params)
        self.assertAlmostEqual(m.x_lung, 30.5 * MM)             # เริ่มโดนปอด
        self.assertLess(m.free_before + m.x_lung, m.needle_stroke)  # 40.5 mm < 44 mm

    def test_lung_reachable_within_real_stroke(self):
        m = make_model()
        self.assertAlmostEqual(m.needle_stroke, 44 * MM)
        # measured on the real device: ~1727 counts x (pi*D/LINEAR_CPR) mm/count = ~43.0 mm stroke; minus 10 mm free travel
        stroke_mm = 1727 * math.pi * PULLEY_PD_MM / LINEAR_CPR
        max_reach = (stroke_mm - m.free_before / MM) * MM
        self.assertAlmostEqual(max_reach, 33.2 * MM, delta=0.1 * MM)
        self.assertLess(m.x_lung, max_reach)
        self.assertLessEqual(m.x_lung, max_reach - 2 * MM)   # margin >= 2 mm (30.5 vs ~33.2)
        self.assertGreater(m.needle_stroke - m.free_before, m.x_lung)

    def test_layout_exceeding_stroke_rejected(self):
        m = make_model()
        m.free_after = 0.020
        with self.assertRaises(ValueError):
            m.apply_age(1)

    def test_zone_thresholds_are_firmware_haptic_params(self):
        m = make_model()
        for code in (0, 1, 2):
            m.apply_age(code)   # โปรไฟล์อายุไม่เปลี่ยนเกณฑ์ตำแหน่งอีก
            self.assertEqual((m.x_p, m.x_trans, m.x_pleura, m.delta1, m.delta2),
                             (0.004, 0.012, 0.025, 0.0015, 0.0015))

    def test_layout_validation_uses_hard_stop_span(self):
        m = make_model()
        m.free_after = 0.0065   # 10 + 26.5 + 6.5 = 43 < 44 ยังผ่าน (ผ่านเมื่อ free_after < 7.5 mm)
        m.apply_age(1)
        m.free_after = 0.0085   # 10 + 26.5 + 8.5 = 45 >= 44 → ไม่ผ่าน
        with self.assertRaises(ValueError):
            m.apply_age(1)

    def test_depth_mapping(self):
        m = make_model()
        self.assertAlmostEqual(m.depth_from_linear_mm(-10.0), -10 * MM)   # x = linear_mm ตรงๆ ไม่มี free_before
        for x in (-5 * MM, 0.0, 2 * MM, 26 * MM, 30.5 * MM):
            with self.subTest(x=x):
                c = enc_for_depth(m, x)
                self.assertAlmostEqual(m.pose(c, 0, 0)["depth_mm"], x / MM, places=3)


class FreeZoneForceTests(unittest.TestCase):
    def test_no_force_before_skin_contact(self):
        m = make_model()
        for v in (0.0, 0.05, -0.05):
            with self.subTest(v=v):
                self.assertEqual(m.calculate_f_total(-5 * MM, v, 0.0), 0.0)

    def test_friction_only_in_free_zone_after_pleura(self):
        m = make_model()
        v = 0.1
        expected = m.b_fric * v + m.c_fric
        self.assertAlmostEqual(m.calculate_f_total(30 * MM, v, 30 * MM), expected)

    def test_cavity_friction_can_be_disabled(self):
        m = make_model()
        m.cavity_friction = False
        self.assertEqual(m.calculate_f_total(30 * MM, 0.1, 30 * MM), 0.0)

    def test_lung_force_starts_beyond_30_5mm(self):
        m = make_model()
        at_boundary = m.calculate_f_total(m.x_lung, 0.0, m.x_lung)
        self.assertEqual(at_boundary, 0.0)  # ยังไม่เกิน → ไม่มีแรงปอด (v=0 → ไม่มีเสียดทาน)
        inside = m.calculate_f_total(31 * MM, 0.0, 31 * MM)
        self.assertAlmostEqual(inside, m.k_lung * 0.5 * MM)

    def test_lung_retract_uses_hysteresis(self):
        m = make_model()
        spring = m.k_lung * 0.5 * MM
        v = -0.05
        pull = m.calculate_f_total(31 * MM, v, 31 * MM)
        # ถอยเข็ม: แรงสปริงเหลือ gamma_lung เท่า + แรงเสียดทานขาออก
        self.assertAlmostEqual(pull, m.gamma_lung * spring + m.f_fric_out(31 * MM, v))


class LungFlagTests(unittest.TestCase):
    def run_depths(self, model, depths):
        for x in depths:
            model._test_ts = getattr(model, "_test_ts", 0) + 10  # timestamp เดินหน้าทีละ 10 ms
            model.process_encoder(model._test_ts, enc_for_depth(model, x), 0, 0)

    def test_threshold_between_30_4_and_30_6mm(self):
        m = make_model()
        with mock.patch.object(m, "_notify_lung") as notify:
            self.run_depths(m, [-5 * MM, 10 * MM, 25 * MM, 30.4 * MM])
            notify.assert_not_called()
            self.assertFalse(m.lung_hit)
            self.run_depths(m, [30.6 * MM])
            notify.assert_called_once_with(True)
            self.assertTrue(m.lung_hit)

    def test_sends_only_on_state_change_and_clears_on_retract(self):
        m = make_model()
        with mock.patch.object(m, "_notify_lung") as notify:
            self.run_depths(m, [30.6 * MM, 31 * MM, 32 * MM])  # อยู่ในปอดต่อเนื่อง
            self.assertEqual(notify.call_args_list, [mock.call(True)])
            self.run_depths(m, [28 * MM, 20 * MM])  # ถอยออก
            self.assertEqual(notify.call_args_list, [mock.call(True), mock.call(False)])

    def test_reset_clears_flag_for_api(self):
        m = make_model()
        with mock.patch.object(m, "_notify_lung") as notify:
            self.run_depths(m, [32 * MM])
            notify.reset_mock()
            m.reset_state()
            notify.assert_called_once_with(False)

    def test_first_sample_has_zero_velocity(self):
        m = make_model()
        self.assertIsNone(m.process_encoder(1000, enc_for_depth(m, 2 * MM), 0, 0))   # send_v ปิด: ไม่มีคำสั่ง แต่ยังคำนวณ
        # ตัวอย่างแรก v = 0 → มีแต่แรงสปริงผิวหนัง (ไม่มีแรงเสียดทานพุ่งผิดปกติ)
        r = m.last_step
        self.assertEqual(r["v"], 0.0)
        self.assertAlmostEqual(r["f_total"], m.k_skin * r["x"])
        self.assertAlmostEqual(r["volt"], m.k_skin * 2 * MM / 12.0 * 3.3, delta=0.0006)

    def test_post_sends_protocol4_value(self):
        m = make_model()
        with mock.patch("tissue_model.requests.post") as post:
            m._post_lung_flag(True)
            m._post_lung_flag(False)
        urls = [c.args[0] for c in post.call_args_list]
        self.assertEqual(urls, ["http://127.0.0.1:8000/protocols/trig_protocol_4/ingest"] * 2)
        self.assertEqual([c.kwargs["json"] for c in post.call_args_list], [{"value": 1}, {"value": 0}])

    def test_post_failure_does_not_raise(self):
        m = make_model()
        with mock.patch("tissue_model.requests.post", side_effect=requests.ConnectionError("down")):
            m._post_lung_flag(True)  # ต้องไม่ throw (ไม่ให้ลูปฮาร์ดแวร์ล้ม)

    def test_notify_runs_in_daemon_thread(self):
        m = make_model()
        with mock.patch("tissue_model.threading.Thread") as thread:
            m._notify_lung(True)
        self.assertTrue(thread.call_args.kwargs["daemon"])
        thread.return_value.start.assert_called_once()


class Protocol4SchemaTests(unittest.TestCase):
    def setUp(self):
        self.client = offline_client()

    def test_decode_and_encode(self):
        self.assertEqual(self.client.decode_bitfield("trig_protocol_4", 0), {"lung_hit": 0})
        self.assertEqual(self.client.decode_bitfield("trig_protocol_4", 1), {"lung_hit": 1})
        self.assertEqual(self.client.encode_bitfield("trig_protocol_4", {"lung_hit": 1}), 1)

    def test_values_outside_one_bit_rejected(self):
        for bad in (-1, 2, 3, 127):
            with self.subTest(value=bad):
                with self.assertRaises(ValueError):
                    self.client.decode_bitfield("trig_protocol_4", bad)


def _api_available():
    try:
        import fastapi.testclient  # noqa: F401
        import pydantic
        return int(pydantic.VERSION.split(".")[0]) >= 2
    except Exception:
        return False


@unittest.skipUnless(_api_available(), "ต้องติดตั้ง fastapi, httpx และ pydantic>=2 เพื่อทดสอบ API")
class Protocol4ApiTests(unittest.TestCase):
    def setUp(self):
        import main
        from fastapi.testclient import TestClient

        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            mock.patch.object(main, "DB_FILE", os.path.join(self.tmp.name, "protocols.json")),
            mock.patch.object(main, "SESSIONS_FILE", os.path.join(self.tmp.name, "sessions.json")),
            mock.patch.dict(main.protocols_db, load_schemas(), clear=True),
            mock.patch.object(main, "sessions_db", []),
        ]
        for p in self.patches:
            p.start()
        self.http = TestClient(main.app)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def test_ingest_1_and_0(self):
        for value in (1, 0):
            r = self.http.post("/protocols/trig_protocol_4/ingest", json={"value": value})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["settings"], {"lung_hit": value})
        sessions = self.http.get("/sessions").json()
        self.assertEqual([s["settings"]["lung_hit"] for s in sessions], [1, 0])
        self.assertTrue(all(s["protocol_id"] == "trig_protocol_4" for s in sessions))

    def test_ingest_2_rejected_without_session(self):
        r = self.http.post("/protocols/trig_protocol_4/ingest", json={"value": 2})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.http.get("/sessions").json(), [])

    def test_protocol4_does_not_disturb_latest_protocol1_session(self):
        self.http.post("/protocols/trig_protocol_1/ingest", json={"value": 41})
        self.http.post("/protocols/trig_protocol_4/ingest", json={"value": 1})
        p1 = [s for s in self.http.get("/sessions").json() if s["protocol_id"] == "trig_protocol_1"]
        self.assertEqual(p1[-1]["settings"]["age"], 1)


if __name__ == "__main__":
    unittest.main()