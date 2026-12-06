"""ทดสอบ EncoderService (config, Set Zero, อ่านสตรีมใน thread) โดยไม่ต้องมีพอร์ตจริง"""
import json
import math
import os
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

import encoder_service
from encoder_service import DEFAULT_CONFIG, EncoderService, home_counts, normalize_config

_unlock = mock.patch.object(encoder_service, "HARDWARE_LOCKED", False)   # ทดสอบพฤติกรรมแก้ค่าได้; ตัวล็อกทดสอบใน test_encoder_lock.py


_PITCH_HOME = encoder_service.DEFAULT_CONFIG["Joint_PITCH"]["home_val"]


def setUpModule():
    _unlock.start()
    encoder_service.DEFAULT_CONFIG["Joint_PITCH"]["home_val"] = 90.0   # เทสต์กลไกเดิมอ้างท่าอ้างอิง reference (pitch 90°); ค่าจริงของผลิตภัณฑ์ทดสอบใน test_encoder_lock.py


def tearDownModule():
    encoder_service.DEFAULT_CONFIG["Joint_PITCH"]["home_val"] = _PITCH_HOME
    _unlock.stop()


class FakeReader:
    """reader จำลองตามสัญญา: poll() คืน packets, queue_ping()/queue_command() บันทึกไว้"""
    packets = []          # รายการ batch ของ packets ต่อการ poll
    ok = True
    instances = []

    def __init__(self, port="COM16", baud_rate=2000000):
        self.batches = [list(b) for b in FakeReader.packets]
        self.baud_rate = baud_rate
        self.pings, self.commands = [], []
        self.bad_lines, self.last_raw = 0, ""
        FakeReader.instances.append(self)

    def connect(self):
        return FakeReader.ok

    def queue_ping(self):
        self.pings.append(len(self.pings) + 1)
        self.last_ping = len(self.pings)
        return len(self.pings)

    def queue_command(self, text):
        self.commands.append(text)

    def poll(self):
        if self.batches:
            return self.batches.pop(0)
        time.sleep(0.005)
        return []

    def close(self):
        pass


def D(ts, e1=0, e2=0, e3=0, force=0.0, volt=0.0, dac=0, duty=0.0, pwm=0):
    return ("DATA", (ts, e1, e2, e3, force, volt, dac, duty, pwm))


def _jload(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def wait_for(cond, timeout=1.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def feed(svc, ts, e1=0, e2=0, e3=0):
    with svc.lock:
        svc._apply_sample_locked(ts, e1, e2, e3)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "encoder_config.json")
        self.svc = EncoderService(self.path)
        FakeReader.packets, FakeReader.ok, FakeReader.instances = [], True, []
        for p in (mock.patch.object(encoder_service, "EncoderStreamReader", FakeReader),
                  mock.patch.object(encoder_service.encoder_reader, "serial", object())):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.svc.disconnect)
        self.addCleanup(self.tmp.cleanup)

    def live(self, **raw):
        """ทำให้ service อยู่ในสถานะมีข้อมูลสด (ไม่ต้องใช้ thread)"""
        self.svc._connected = True
        feed(self.svc, 1000, raw.get("e1", 0), raw.get("e2", 0), raw.get("e3", 0))

    def test_defaults_without_file(self):
        self.assertEqual(self.svc.config, DEFAULT_CONFIG)
        self.assertTrue(self.svc.state()["needs_rezero"])
        self.assertEqual(self.svc.config["Linear_INS"]["home_val"], -10.0)
        self.assertEqual({j: c["encoder_id"] for j, c in self.svc.config.items()},
                         {"Joint_YAW": "Enc_3", "Joint_PITCH": "Enc_2", "Linear_INS": "Enc_1"})

    def test_loads_partial_and_bad_file(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"Joint_YAW": {"encoder_id": "Enc_2", "cpr": 2000, "offset": 7, "home_val": 5, "invert": True},
                       "Joint_PITCH": {"encoder_id": "Enc_9", "cpr": -1, "home_val": 1}, "Linear_INS": {"home_val": float("nan")},
                       "needs_rezero": False}, f)
        cfg = EncoderService(self.path).config
        # Yaw ขอ Enc_2 ซ้ำกับ Pitch (ค่าตั้งต้น) -> ทั้งชุดกลับไปจับคู่ encoder ตามค่าเริ่มต้น (yaw=Enc_3) แต่ค่าอื่นที่ใช้ได้ยังอยู่
        self.assertEqual(cfg["Joint_YAW"], {"encoder_id": "Enc_3", "cpr": 2000, "offset": 7, "home_val": 5.0, "invert": True})
        self.assertEqual(cfg["Joint_PITCH"]["cpr"], 1600)
        self.assertEqual(cfg["Linear_INS"]["home_val"], -10.0)
        with open(self.path, "w") as f:
            f.write("{not json")
        self.assertEqual(EncoderService(self.path).config, DEFAULT_CONFIG)

    # ---------- migration ----------
    OLD = {"Joint_YAW": {"encoder_id": "Enc_1", "ppr": 2048, "offset": 11},
           "Joint_PITCH": {"encoder_id": "Enc_2", "ppr": 800, "offset": 0},
           "Slider_MOTOR": {"encoder_id": "Enc_3", "ppr": 4096, "offset": 667}}

    def test_migrates_old_file(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.OLD, f)
        svc = EncoderService(self.path)
        self.assertEqual(svc.config, DEFAULT_CONFIG)
        self.assertTrue(svc.needs_rezero)
        self.assertEqual(svc.legacy, self.OLD)
        self.assertNotIn("Slider_MOTOR", svc.config)
        self.assertEqual(svc.state()["legacy"], self.OLD)
        with open(self.path, encoding="utf-8") as f:      # ยังไม่เขียนทับจนกว่าผู้ใช้จะแก้
            self.assertEqual(json.load(f), self.OLD)

    def test_migration_is_idempotent_and_keeps_legacy_after_save(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.OLD, f)
        svc = EncoderService(self.path)
        svc.set_config({"Joint_YAW": {"home_val": 3}})
        saved = _jload(self.path)
        self.assertEqual(saved["legacy"], self.OLD)
        self.assertTrue(saved["needs_rezero"])
        again = EncoderService(self.path)
        self.assertEqual(again.config, svc.config)
        self.assertEqual(again.legacy, self.OLD)
        self.assertEqual(normalize_config(saved)[0], svc.config)

    def test_default_config_cpr_locked(self):
        # Linear differs from the reference (E38-S6-600: 600 PPR x4 = 2400); yaw/pitch 1600 unverified
        self.assertEqual({j: c["cpr"] for j, c in DEFAULT_CONFIG.items()},
                         {"Joint_YAW": 1600, "Joint_PITCH": 1600, "Linear_INS": 2400})
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "encoder_config.json"), encoding="utf-8") as f:
            shipped = json.load(f)
        self.assertEqual(shipped["Linear_INS"]["cpr"], 2400)

    def test_missing_home_val_triggers_migration(self):
        old = {j: {"encoder_id": c["encoder_id"], "cpr": 1600, "offset": 9} for j, c in DEFAULT_CONFIG.items()}
        cfg, needs, legacy = normalize_config(old)
        self.assertEqual((cfg, needs, legacy), (DEFAULT_CONFIG, True, old))

    # ---------- validation ----------
    def test_set_config_saves_and_keeps_offset(self):
        self.svc.config["Joint_YAW"]["offset"] = 50
        self.svc.set_config({"Joint_YAW": {"cpr": 2000, "home_val": 15.5, "invert": True}})
        self.assertEqual(self.svc.config["Joint_YAW"],
                         {"encoder_id": "Enc_3", "cpr": 2000, "offset": 50, "home_val": 15.5, "invert": True})
        saved = _jload(self.path)
        self.assertEqual(saved["Joint_YAW"]["cpr"], 2000)
        self.assertTrue(saved["needs_rezero"])

    def test_changing_encoder_resets_offset(self):
        self.svc.config["Joint_YAW"]["offset"] = 50
        self.svc.config["Joint_PITCH"]["offset"] = 60
        self.svc.set_config({"Joint_YAW": {"encoder_id": "Enc_2"}, "Joint_PITCH": {"encoder_id": "Enc_3"}})
        self.assertEqual((self.svc.config["Joint_YAW"]["offset"], self.svc.config["Joint_PITCH"]["offset"]), (0, 0))
        self.assertEqual(self.svc.config["Linear_INS"]["offset"], 0)

    def test_home_val_change_alone_does_not_flag_rezero(self):
        self.svc.needs_rezero = False
        self.svc.set_config({"Joint_YAW": {"home_val": 5}})
        self.assertFalse(self.svc.needs_rezero)

    def test_invalid_config_rejected_and_unchanged(self):
        bad = [{"Nope": {"encoder_id": "Enc_1"}},
               {"Joint_YAW": {"encoder_id": "Enc_9"}},
               {"Joint_YAW": {"cpr": 0}},
               {"Joint_YAW": {"cpr": 1.5}},
               {"Joint_YAW": {"cpr": True}},
               {"Joint_YAW": {"home_val": float("inf")}},
               {"Joint_YAW": {"home_val": float("nan")}},
               {"Joint_YAW": {"home_val": "x"}},
               {"Joint_YAW": {"invert": "yes"}},
               {"Joint_YAW": {"encoder_id": "Enc_2"}}]  # ซ้ำกับ Pitch (Enc_2)
        for body in bad:
            with self.subTest(body=body):
                with self.assertRaises(ValueError):
                    self.svc.set_config(body)
        self.assertEqual(self.svc.config, DEFAULT_CONFIG)
        self.assertFalse(os.path.exists(self.path))

    # ---------- zero ----------
    def test_zero_requires_data(self):
        with self.assertRaises(RuntimeError):
            self.svc.zero("Joint_YAW")
        self.live()
        with self.assertRaises(KeyError):
            self.svc.zero("nope")
        with self.assertRaises(ValueError):
            self.svc.zero("Joint_YAW", float("nan"))

    def test_home_counts_reference_values(self):
        self.assertEqual(home_counts("Joint_YAW", 0, 1600), 0)
        self.assertEqual(home_counts("Joint_PITCH", 90, 1600), 400)
        self.assertEqual(home_counts("Linear_INS", -10, 2400), -402)

    def test_zero_round_trip_deg_and_mm(self):
        self.live(e1=5000, e2=777, e3=-1234)   # yaw = Enc_3, pitch = Enc_2
        r = self.svc.zero("Joint_YAW")
        self.assertEqual((r["offset"], r["home_val"], r["unit"]), (-1234, 0.0, "deg"))
        self.assertAlmostEqual(r["value"], 0.0)
        r = self.svc.zero("Joint_PITCH", 45)
        self.assertEqual(r["offset"], 777 + 200)   # pitch invert: offset = raw + home_counts
        self.assertAlmostEqual(r["value"], 45.0)
        self.assertEqual(self.svc.config["Joint_PITCH"]["home_val"], 45.0)
        r = self.svc.zero("Linear_INS")      # home -10 mm = -402 counts (cpr 2400: 10 / 0.024884 = 401.9)
        self.assertEqual(r["offset"], 5000 + 402)
        self.assertEqual(r["unit"], "mm")
        self.assertAlmostEqual(r["value"], -402 * math.pi * 19.01 / 2400, places=9)
        self.assertAlmostEqual(r["value"], -10.0, delta=0.5 * math.pi * 19.01 / 2400)
        st = self.svc.state()
        self.assertAlmostEqual(st["joints"]["Linear_INS"]["value"], r["value"])
        self.assertEqual(st["joints"]["Joint_PITCH"]["net"], 200)
        saved = _jload(self.path)
        self.assertEqual(saved["Linear_INS"]["offset"], 5402)

    def test_zero_with_invert(self):
        self.live(e2=100)
        self.svc.set_config({"Joint_PITCH": {"invert": True}})
        r = self.svc.zero("Joint_PITCH")
        self.assertAlmostEqual(r["value"], 90.0)
        self.assertEqual(self.svc.state()["joints"]["Joint_PITCH"]["net"], 400)

    def test_needs_rezero_clears_only_when_all_zeroed(self):
        self.live()
        self.assertTrue(self.svc.needs_rezero)
        self.svc.zero("Joint_YAW")
        self.svc.zero("Joint_YAW")
        self.svc.zero("Joint_PITCH")
        self.assertTrue(self.svc.state()["needs_rezero"])
        self.svc.zero("Linear_INS")
        self.assertFalse(self.svc.state()["needs_rezero"])
        self.assertFalse(_jload(self.path)["needs_rezero"])

    def test_linear_zero_queues_reset_mem_or_zero_enc(self):
        FakeReader.packets = [[D(10, 100, 0, 0)]]
        self.svc.connect("COM9")
        self.assertTrue(wait_for(lambda: self.svc.state()["samples"] == 1))
        rd = FakeReader.instances[-1]
        with mock.patch.dict(os.environ, {"FIRMWARE_ZERO_ENC": "0"}):
            self.svc.zero("Linear_INS")
        self.assertEqual(rd.commands, ["RESET_MEM"])
        self.svc.zero("Joint_YAW")
        self.assertEqual(rd.commands, ["RESET_MEM"])    # ข้อต่ออื่นไม่ส่งคำสั่ง
        with mock.patch.dict(os.environ, {"FIRMWARE_ZERO_ENC": "1"}):
            r = self.svc.zero("Linear_INS")
        self.assertEqual(rd.commands[-1], "ZERO_ENC;-402")
        self.assertEqual(r["command"], "ZERO_ENC;-402")

    # ---------- board reset ----------
    def test_ts_rollback_flags_rezero(self):
        self.live()
        for j in DEFAULT_CONFIG:
            self.svc.zero(j)
        self.assertFalse(self.svc.needs_rezero)
        feed(self.svc, 5000)
        feed(self.svc, 5000)       # ซ้ำ
        feed(self.svc, 4500)       # ถอยเล็กน้อย
        feed(self.svc, 4001)       # ถอยพอดีใกล้เกณฑ์ (-999)
        self.assertEqual((self.svc.board_resets, self.svc.needs_rezero), (0, False))
        feed(self.svc, 20)
        st = self.svc.state()
        self.assertEqual((st["board_resets"], st["needs_rezero"]), (1, True))
        self.assertTrue(_jload(self.path)["needs_rezero"])
        for j in DEFAULT_CONFIG:
            self.svc.zero(j)
        self.assertFalse(self.svc.state()["needs_rezero"])
        self.assertEqual(self.svc.state()["board_resets"], 1)   # counter ไม่ถูกล้าง

    def test_ts_wrap_is_not_a_reset(self):
        self.live()
        feed(self.svc, 2 ** 32 - 100)
        feed(self.svc, 50)
        feed(self.svc, 2 ** 31 - 100)
        feed(self.svc, -2 ** 31 + 5)
        self.assertEqual(self.svc.board_resets, 0)

    def test_stream_state_ping_pong_and_fields(self):
        FakeReader.packets = [[D(100, 10, -20, 30, 1.5, 0.8, 1000, 25.0, 500)],
                              [("PONG", (1, 4242)), ("RAW_OTHER", "hello\r\n")],
                              [D(110, 11, -21, 31, 2.5, 0.9, 1100, 26.0, 600)]]
        self.svc.connect("COM9", 115200)
        self.assertTrue(wait_for(lambda: self.svc.state()["ts"] == 110 and self.svc.state()["rtt_ms"] is not None))
        st = self.svc.state()
        self.assertTrue(st["connected"])
        self.assertEqual((st["port"], st["baud"]), ("COM9", 115200))
        self.assertEqual(st["raw"], {"Enc_1": 11, "Enc_2": -21, "Enc_3": 31})
        self.assertEqual((st["force_N"], st["voltage_V"], st["dac_raw"], st["duty_pct"], st["pwm_raw"]),
                         (2.5, 0.9, 1100, 26.0, 600))
        self.assertGreaterEqual(st["rtt_ms"], 0)
        self.assertEqual(st["last_raw"], "hello")
        self.assertTrue(FakeReader.instances[-1].pings)      # ส่ง PING อัตโนมัติ
        self.svc.disconnect()
        self.assertFalse(self.svc.state()["connected"])

    def test_ping_rate_about_50hz(self):
        self.svc.connect("COM9")
        time.sleep(0.5)
        n = len(FakeReader.instances[-1].pings)
        self.assertTrue(10 <= n <= 30, n)

    def test_connect_defaults_to_contract_baud(self):
        self.svc.connect("COM9")
        self.assertEqual(self.svc.state()["baud"], 2000000)
        self.assertEqual(FakeReader.instances[-1].baud_rate, 2000000)

    def test_connect_failure_and_missing_pyserial(self):
        FakeReader.ok = False
        with self.assertRaises(RuntimeError):
            self.svc.connect("COM9")
        self.assertFalse(self.svc.state()["connected"])
        with mock.patch.object(encoder_service.encoder_reader, "serial", None):
            with self.assertRaises(RuntimeError) as ctx:
                self.svc.connect()
        self.assertIn("pyserial", str(ctx.exception))

    def test_read_error_marks_disconnected(self):
        class Broken(FakeReader):
            def poll(self):
                raise OSError("unplugged")
        with mock.patch.object(encoder_service, "EncoderStreamReader", Broken):
            self.svc.connect("COM9")
            self.assertTrue(wait_for(lambda: not self.svc.state()["connected"]))
        self.assertIn("unplugged", self.svc.state()["error"])

    def test_bad_lines_counter_comes_from_reader(self):
        class Garbage(FakeReader):
            def poll(self):
                self.bad_lines = 3
                return [("RAW_OTHER", "hello world")]
        with mock.patch.object(encoder_service, "EncoderStreamReader", Garbage):
            self.svc.connect("COM9")
            self.assertTrue(wait_for(lambda: self.svc.state()["bad_lines"] == 3))
        st = self.svc.state()
        self.assertEqual((st["samples"], st["last_raw"]), (0, "hello world"))

    def test_silent_port_has_no_counts(self):
        self.svc.connect("COM9")
        time.sleep(0.05)
        st = self.svc.state()
        self.assertEqual((st["samples"], st["bad_lines"], st["last_raw"]), (0, 0, None))

    def test_good_samples_are_counted(self):
        FakeReader.packets = [[D(1, 1, 1, 1)], [D(2, 2, 2, 2)]]
        self.svc.connect("COM9")
        self.assertTrue(wait_for(lambda: self.svc.state()["samples"] == 2))

    # ---------- เลือกพอร์ตตามที่เสียบจริง (ไม่ฟิก COM) ----------
    def _ports(self, *devices):
        return mock.patch.object(encoder_service, "list_serial_ports",
                                 return_value=[{"device": d, "description": ""} for d in devices])

    def test_connect_without_port_uses_the_only_port(self):
        with self._ports("COM7"):
            self.svc.connect()
        self.assertEqual(self.svc.state()["port"], "COM7")

    def test_connect_without_port_fails_when_none_or_ambiguous(self):
        for devices in ((), ("COM3", "COM16")):
            with self.subTest(devices=devices), self._ports(*devices):
                with self.assertRaises(RuntimeError):
                    self.svc.connect()
                self.assertFalse(self.svc.state()["connected"])

    def test_explicit_port_is_never_replaced(self):
        with self._ports("COM7"):
            self.svc.connect("COM16")
        self.assertEqual(self.svc.state()["port"], "COM16")


class ListPortsTests(unittest.TestCase):
    @staticmethod
    def fake_pyserial(*items):
        ports = [types.SimpleNamespace(device=d, description=desc) for d, desc in items]
        list_ports = types.SimpleNamespace(comports=lambda: ports)
        return mock.patch.dict(sys.modules, {"serial": types.ModuleType("serial"),
                                             "serial.tools": types.SimpleNamespace(list_ports=list_ports)})

    def test_sorted_by_com_number_and_cleans_description(self):
        with self.fake_pyserial(("COM16", "STM32 Virtual ComPort"), ("COM3", "n/a"), ("COM4", "")):
            got = encoder_service.list_serial_ports()
        self.assertEqual([p["device"] for p in got], ["COM3", "COM4", "COM16"])
        self.assertEqual(got[0]["description"], "")
        self.assertEqual(got[2]["description"], "STM32 Virtual ComPort")

    def test_without_pyserial_returns_empty_list(self):
        with mock.patch.dict(sys.modules, {"serial": None}):
            self.assertEqual(encoder_service.list_serial_ports(), [])


if __name__ == "__main__":
    unittest.main()