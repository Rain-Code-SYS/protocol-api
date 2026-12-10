"""ทดสอบสถานะเอนโค้ดเดอร์แยกตามผู้ใช้ (โหมดเว็บ: เบราว์เซอร์ส่งค่ามา /encoder/ingest) โดยไม่ต้องมีพอร์ตจริง"""
import json
import os
import tempfile
import time
import unittest
from unittest import mock

import encoder_service

from auth_service import AuthService
from db import Database
from encoder_remote import DbEncoderService, EncoderHub
from encoder_service import DEFAULT_CONFIG

_unlock = mock.patch.object(encoder_service, "HARDWARE_LOCKED", False)   # ทดสอบพฤติกรรมแก้ค่าได้; ตัวล็อกทดสอบใน test_encoder_lock.py


_PITCH_HOME = encoder_service.DEFAULT_CONFIG["Joint_PITCH"]["home_val"]


def setUpModule():
    _unlock.start()
    encoder_service.DEFAULT_CONFIG["Joint_PITCH"]["home_val"] = 90.0   # เทสต์กลไกเดิมอ้างท่าอ้างอิง reference (pitch 90°); ค่าจริงของผลิตภัณฑ์ทดสอบใน test_encoder_lock.py


def tearDownModule():
    encoder_service.DEFAULT_CONFIG["Joint_PITCH"]["home_val"] = _PITCH_HOME
    _unlock.stop()


class RemoteEncoderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database("", sqlite_path=os.path.join(self.tmp.name, "app.db"))
        self.addCleanup(self.db._conn.close)       # Windows ลบไฟล์ที่ยังเปิดอยู่ไม่ได้
        auth = AuthService(self.db)
        self.alice = auth.verify(auth.register("alice@example.com", "alice", "secret1")["token"])
        self.bob = auth.verify(auth.register("bob@example.com", "bob", "secret1")["token"])
        self.hub = EncoderHub(self.db)

    def test_defaults_and_not_connected_before_any_data(self):
        st = self.hub.get(self.alice).state()
        self.assertEqual(st["config"], DEFAULT_CONFIG)
        self.assertFalse(st["connected"])
        self.assertTrue(st["needs_rezero"])
        with self.assertRaises(RuntimeError):
            self.hub.get(self.alice).zero("Joint_YAW")   # ยังไม่มีข้อมูลจากบอร์ด

    def test_ingest_marks_connected_and_sets_raw(self):
        svc = self.hub.get(self.alice)
        svc.ingest(100, 10, -20, 30, bad_lines=2, last_raw="x" * 200)
        st = svc.state()
        self.assertTrue(st["connected"])
        self.assertEqual((st["port"], st["timestamp"], st["samples"], st["bad_lines"]), ("Web Serial", 100, 1, 2))
        self.assertEqual(st["raw"], {"Enc_1": 10, "Enc_2": -20, "Enc_3": 30})
        self.assertEqual(len(st["last_raw"]), 80)
        self.assertLess(st["age_ms"], 1500)

    def test_users_are_isolated(self):
        a, b = self.hub.get(self.alice), self.hub.get(self.bob)
        a.ingest(1, 111, 222, 333)
        self.assertEqual(b.state()["raw"], {"Enc_1": 0, "Enc_2": 0, "Enc_3": 0})
        self.assertFalse(b.state()["connected"])
        self.assertIs(self.hub.get(self.alice), a)       # ได้ตัวเดิมทุกครั้ง

    def test_zero_saves_offset_per_user_and_survives_restart(self):
        a = self.hub.get(self.alice)
        a.ingest(1, 5, 6, 7)
        r = a.zero("Joint_PITCH")
        self.assertEqual(r["offset"], 6 + 400)         # pitch = Enc_2 (=6); home 90 deg = 400 counts
        self.assertAlmostEqual(r["value"], 90.0)
        self.assertEqual(self.hub.get(self.bob).config["Joint_PITCH"]["offset"], 0)
        again = EncoderHub(self.db).get(self.alice)      # รีสตาร์ตเซิร์ฟเวอร์ = สร้างใหม่จาก DB
        self.assertEqual(again.config["Joint_PITCH"]["offset"], 6 + 400)

    def test_set_config_persists_and_validates(self):
        a = self.hub.get(self.alice)
        a.set_config({"Joint_YAW": {"cpr": 1000, "home_val": 12.5, "invert": True}})
        got = EncoderHub(self.db).get(self.alice).config["Joint_YAW"]
        self.assertEqual((got["cpr"], got["home_val"], got["invert"]), (1000, 12.5, True))
        with self.assertRaises(ValueError):
            a.set_config({"Joint_YAW": {"encoder_id": "Enc_2"}})   # ซ้ำกับ Pitch (Enc_2)
        self.assertEqual(a.config["Joint_YAW"]["cpr"], 1000)

    OLD = {"Joint_YAW": {"encoder_id": "Enc_1", "ppr": 2048, "offset": 5},
           "Joint_PITCH": {"encoder_id": "Enc_2", "ppr": 800, "offset": 0},
           "Slider_MOTOR": {"encoder_id": "Enc_3", "ppr": 4096, "offset": 667}}

    def test_old_db_blob_is_migrated_on_load(self):
        self.db.execute("INSERT INTO encoder_configs (user_id, data) VALUES (?, ?)",
                        (self.alice, json.dumps(self.OLD)))
        a = self.hub.get(self.alice)
        st = a.state()
        self.assertEqual(st["config"], DEFAULT_CONFIG)
        self.assertTrue(st["needs_rezero"])
        self.assertEqual(st["legacy"], self.OLD)
        row = self.db.query_one("SELECT data FROM encoder_configs WHERE user_id = ?", (self.alice,))
        self.assertEqual(json.loads(row[0]), self.OLD)         # ไม่ลบข้อมูลเดิมจนกว่าจะบันทึกใหม่
        a.set_config({"Joint_YAW": {"home_val": 1}})            # บันทึกแล้ว legacy ยังอยู่ และโหลดซ้ำได้ผลเดิม
        again = EncoderHub(self.db).get(self.alice)
        self.assertEqual(again.legacy, self.OLD)
        self.assertEqual(again.config["Joint_YAW"]["home_val"], 1.0)
        self.assertTrue(again.needs_rezero)

    def test_ingest_stores_extended_fields_and_detects_reset_from_ts(self):
        a = self.hub.get(self.alice)
        a.ingest(5000, 1, 2, 3, force_N=1.2, voltage_V=0.5, dac_raw=100, duty_pct=10.0, pwm_raw=7, rtt_ms=3.5, board_resets=0)
        st = a.state()
        self.assertEqual((st["ts"], st["force_N"], st["voltage_V"], st["dac_raw"], st["duty_pct"], st["pwm_raw"], st["rtt_ms"]),
                         (5000, 1.2, 0.5, 100, 10.0, 7, 3.5))
        for j in DEFAULT_CONFIG:
            a.zero(j)
        self.assertFalse(a.state()["needs_rezero"])
        a.ingest(4500, 1, 2, 3)                 # ถอยเล็กน้อย = ไม่ใช่รีเซ็ต
        a.ingest(2 ** 32 - 10, 1, 2, 3)         # กระโดดไปข้างหน้า
        a.ingest(40, 1, 2, 3)                   # uint32 wrap = ไม่ใช่รีเซ็ต
        self.assertEqual(a.state()["board_resets"], 0)
        a.ingest(9000, 1, 2, 3)
        a.ingest(10, 1, 2, 3)                   # รีเซ็ตจริง
        st = a.state()
        self.assertEqual((st["board_resets"], st["needs_rezero"]), (1, True))
        self.assertTrue(json.loads(self.db.query_one("SELECT data FROM encoder_configs WHERE user_id = ?",
                                                     (self.alice,))[0])["needs_rezero"])

    def test_browser_reported_board_resets_flag_rezero(self):
        a = self.hub.get(self.alice)
        a.ingest(100, 0, 0, 0, board_resets=0)
        for j in DEFAULT_CONFIG:
            a.zero(j)
        a.ingest(200, 0, 0, 0, board_resets=2)
        st = a.state()
        self.assertEqual((st["board_resets"], st["needs_rezero"]), (2, True))

    def test_linear_zero_returns_firmware_command_for_browser(self):
        a = self.hub.get(self.alice)
        a.ingest(1, 0, 0, 0)
        with mock.patch.dict(os.environ, {"FIRMWARE_ZERO_ENC": "1"}):
            self.assertEqual(a.zero("Linear_INS")["command"], "ZERO_ENC;-400")
        with mock.patch.dict(os.environ, {"FIRMWARE_ZERO_ENC": "0"}):
            self.assertEqual(a.zero("Linear_INS")["command"], "RESET_MEM")

    def test_disconnect_and_server_side_connect(self):
        a = self.hub.get(self.alice)
        a.ingest(1, 1, 1, 1)
        a.disconnect()
        self.assertFalse(a.state()["connected"])
        with self.assertRaises(RuntimeError):
            a.connect("COM3")

    def test_stale_data_is_visible_via_age(self):
        a = self.hub.get(self.alice)
        a.ingest(1, 1, 1, 1)
        with mock.patch("encoder_service.time.monotonic", return_value=time.monotonic() + 5):
            self.assertGreater(a.state()["age_ms"], 1500)

    def test_each_user_has_own_sim_model(self):
        a, b = self.hub.get(self.alice), self.hub.get(self.bob)
        self.assertIsNot(a.sim_model, b.sim_model)
        a.sim_model.apply_encoder_config({**a.state()["config"], "Joint_YAW": {**a.state()["config"]["Joint_YAW"], "cpr": 1000}})
        self.assertEqual(b.sim_model.axes["yaw"].cpr, 1600.0)

    def test_pose_from_ingested_values(self):
        a = self.hub.get(self.alice)
        a.ingest(1, 0, 0, 0)
        st = a.state()
        a.sim_model.apply_encoder_config(st["config"])
        pose = a.sim_model.pose(*[st["raw"][k] for k in ("Enc_1", "Enc_2", "Enc_3")])
        self.assertIn("depth_mm", pose)


def _api_available():
    try:
        import fastapi.testclient  # noqa: F401
        import pydantic
        return int(pydantic.VERSION.split(".")[0]) >= 2
    except Exception:
        return False


@unittest.skipUnless(_api_available(), "ต้องติดตั้ง fastapi, httpx และ pydantic>=2 เพื่อทดสอบ API")
class IngestApiTests(unittest.TestCase):
    def setUp(self):
        import main
        from fastapi.testclient import TestClient

        self.tmp = tempfile.TemporaryDirectory()
        db = self.db = Database("", sqlite_path=os.path.join(self.tmp.name, "app.db"))
        self.patches = [mock.patch.object(main, "database", db), mock.patch.object(main, "auth", AuthService(db)),
                        mock.patch.object(main, "encoder_hub", EncoderHub(db))]
        for p in self.patches:
            p.start()
        self.http = TestClient(main.app)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.db._conn.close()
        self.tmp.cleanup()

    def signup(self, name):
        r = self.http.post("/auth/register", json={"email": f"{name}@example.com", "username": name, "password": "secret1"})
        return {"Authorization": "Bearer " + r.json()["token"]}

    def test_ingest_requires_login_and_validates(self):
        body = {"timestamp": 1, "enc1": 1, "enc2": 2, "enc3": 3}
        self.assertEqual(self.http.post("/encoder/ingest", json=body).status_code, 401)
        h = self.signup("alice")
        self.assertEqual(self.http.post("/encoder/ingest", json={**body, "enc1": 2 ** 40}, headers=h).status_code, 422)
        self.assertEqual(self.http.post("/encoder/ingest", json=body, headers=h).status_code, 200)

    def test_state_pose_and_zero_are_per_user(self):
        a, b = self.signup("alice"), self.signup("bob")
        self.http.post("/encoder/ingest", json={"timestamp": 1, "enc1": 5, "enc2": 6, "enc3": 7}, headers=a)
        self.assertEqual(self.http.get("/encoder/state", headers=a).json()["raw"]["Enc_2"], 6)
        self.assertFalse(self.http.get("/encoder/state", headers=b).json()["connected"])
        self.assertTrue(self.http.get("/simulation/pose", headers=a).json()["connected"])
        self.assertFalse(self.http.get("/simulation/pose", headers=b).json()["connected"])
        r = self.http.post("/encoder/zero/Joint_PITCH", headers=a).json()
        self.assertEqual((r["offset"], r["home_val"], r["unit"]), (6 + 400, 90.0, "deg"))
        r = self.http.post("/encoder/zero/Joint_PITCH", json={"home_val": 0}, headers=a).json()
        self.assertEqual((r["offset"], r["home_val"]), (6, 0.0))
        self.assertEqual(self.http.post("/encoder/zero/Joint_PITCH", json={"home_val": "x"}, headers=a).status_code, 422)
        self.assertEqual(self.http.post("/encoder/zero/Nope", headers=a).status_code, 404)
        self.assertEqual(self.http.post("/encoder/zero/Joint_PITCH", headers=b).status_code, 409)

    def test_api_state_config_and_extended_ingest(self):
        h = self.signup("alice")
        body = {"timestamp": 5000, "ts": 5000, "enc1": 1, "enc2": 2, "enc3": 3, "force_N": 0.5, "voltage_V": 1.1,
                "dac_raw": 9, "duty_pct": 12.5, "pwm_raw": 3, "rtt_ms": 2.0, "board_resets": 0}
        self.assertEqual(self.http.post("/encoder/ingest", json=body, headers=h).status_code, 200)
        st = self.http.get("/encoder/state", headers=h).json()
        self.assertEqual((st["force_N"], st["dac_raw"], st["rtt_ms"], st["board_resets"]), (0.5, 9, 2.0, 0))
        self.assertEqual(st["joints"]["Linear_INS"]["unit"], "mm")
        self.http.post("/encoder/ingest", json={**body, "ts": 10, "timestamp": 10}, headers=h)
        self.assertEqual(self.http.get("/encoder/state", headers=h).json()["board_resets"], 1)
        r = self.http.put("/encoder/config", json={"Joint_YAW": {"cpr": 2000, "home_val": 3.0, "invert": True}}, headers=h)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["config"]["Joint_YAW"]["cpr"], 2000)
        bad = self.http.put("/encoder/config", json={"Joint_YAW": {"encoder_id": "Enc_2"}}, headers=h)
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.http.put("/encoder/config", json={"Joint_YAW": {"cpr": 0}}, headers=h).status_code, 422)

    def test_static_files_are_served(self):
        js = self.http.get("/static/haptic_model.js")
        self.assertEqual(js.status_code, 200)
        self.assertIn("HapticModel", js.text)
        self.assertEqual(self.http.get("/").status_code, 200)

    def test_bad_token_is_401_but_no_token_uses_machine_wide_state(self):
        self.assertEqual(self.http.get("/encoder/state", headers={"Authorization": "Bearer nope"}).status_code, 401)
        self.assertEqual(self.http.get("/encoder/state").status_code, 200)   # โหมดเครื่องเดียว (บริดจ์/เครื่องแล็บ)


if __name__ == "__main__":
    unittest.main()