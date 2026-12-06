"""QA defect fixes D1,D3-D7,L1,L2 (python side). D1 e2e lives in test_e2e_fake_board.py."""
import json
import math
import os
import shutil
import tempfile
import unittest
from unittest import mock

import encoder_service

import encoder_reader
import serial_bridge
import tissue_model
from encoder_reader import EncoderStreamReader, env_flag
from encoder_service import EncoderService
from tests.fake_board import FakeBoard, FakeSerialModule
from tests.helpers import offline_client
from tests.test_e2e_fake_board import Pos, ServiceBase, wait_for

_unlock = mock.patch.object(encoder_service, "HARDWARE_LOCKED", False)   # ทดสอบพฤติกรรมแก้ค่าได้; ตัวล็อกทดสอบใน test_encoder_lock.py


_PITCH_HOME = encoder_service.DEFAULT_CONFIG["Joint_PITCH"]["home_val"]


def setUpModule():
    _unlock.start()
    encoder_service.DEFAULT_CONFIG["Joint_PITCH"]["home_val"] = 90.0   # เทสต์กลไกเดิมอ้างท่าอ้างอิง reference (pitch 90°); ค่าจริงของผลิตภัณฑ์ทดสอบใน test_encoder_lock.py


def tearDownModule():
    encoder_service.DEFAULT_CONFIG["Joint_PITCH"]["home_val"] = _PITCH_HOME
    _unlock.stop()


class ZeroEncOffsetTests(unittest.TestCase):
    """D1 (unit level, no thread): offset after ZERO_ENC honours invert."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        p = mock.patch.dict(os.environ, {"FIRMWARE_ZERO_ENC": "1"})
        p.start()
        self.addCleanup(p.stop)
        self.svc = EncoderService(os.path.join(self.tmp, "c.json"))
        self.svc._connected, self.svc.last_rx = True, 1.0
        self.svc.raw["Enc_1"] = 500

    def test_browser_mode_result_reports_post_command_offset(self):
        r = self.svc.zero("Linear_INS")
        self.assertEqual((r["command"], r["offset"], r["raw_offset"]), ("ZERO_ENC;-402", 0, 902))
        self.assertAlmostEqual(r["value"], -10.0, delta=0.02)

    def test_invert_sends_signed_counts_and_offset_zero(self):
        self.svc.set_config({"Linear_INS": {"invert": True}})
        r = self.svc.zero("Linear_INS")
        self.assertEqual((r["command"], r["offset"]), ("ZERO_ENC;402", 0))
        self.svc.raw["Enc_1"] = 402                       # what the board reports after the command
        self.assertAlmostEqual(self.svc.state()["joints"]["Linear_INS"]["value"], -10.0, delta=0.02)

    def test_queue_failure_falls_back_to_raw_offset(self):
        self.svc._reader = mock.Mock()
        self.svc._reader.queue_command.side_effect = OSError("gone")
        r = self.svc.zero("Linear_INS")
        self.assertEqual(r["offset"], 902)
        self.assertEqual(self.svc.config["Linear_INS"]["offset"], 902)
        self.assertIn("ZERO_ENC", self.svc.error)


class ConfigOffsetTests(unittest.TestCase):
    """D3 / L1"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.path = os.path.join(self.tmp, "c.json")
        self.svc = EncoderService(self.path)
        self.svc._connected, self.svc.last_rx = True, 1.0

    def test_offset_applied_without_reflagging_and_persists(self):
        for j in ("Joint_YAW", "Joint_PITCH", "Linear_INS"):
            self.svc.zero(j)
        self.assertFalse(self.svc.needs_rezero)
        self.svc.set_config({"Joint_YAW": {"offset": 123}})
        self.assertFalse(self.svc.needs_rezero)
        self.assertEqual(EncoderService(self.path).config["Joint_YAW"]["offset"], 123)
        # hand-edited file
        with open(self.path, encoding="utf-8") as f:
            blob = json.load(f)
        blob["Joint_PITCH"]["offset"] = -77
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(blob, f)
        self.assertEqual(EncoderService(self.path).config["Joint_PITCH"]["offset"], -77)

    def test_bad_offset_rejected(self):
        for bad in (1.5, True, 2 ** 40):
            with self.assertRaises(ValueError):
                self.svc.set_config({"Joint_YAW": {"offset": bad}})

    def test_home_val_bounds(self):   # L1
        for bad in (float("nan"), float("inf"), 1e9):
            with self.assertRaises(ValueError):
                self.svc.zero("Joint_YAW", bad)
            with self.assertRaises(ValueError):
                self.svc.set_config({"Joint_YAW": {"home_val": bad}})
        self.svc.zero("Joint_YAW", 1e6)


class HttpTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        import main
        self.main = main
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.svc = EncoderService(os.path.join(self.tmp, "c.json"))
        p = mock.patch.object(main, "encoder_service", self.svc)
        p.start()
        self.addCleanup(p.stop)
        self.client = TestClient(main.app)

    def test_put_config_offset(self):
        r = self.client.put("/encoder/config", json={"Joint_YAW": {"offset": 55}})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["config"]["Joint_YAW"]["offset"], 55)
        self.assertEqual(self.client.put("/encoder/config", json={"Joint_YAW": {"offset": 1.5}}).status_code, 422)

    def test_zero_home_val_out_of_range_is_4xx(self):
        self.svc._connected, self.svc.last_rx = True, 1.0
        for bad in (1e9, "NaN", "Infinity"):
            r = self.client.post("/encoder/zero/Joint_YAW", content=json.dumps({"home_val": bad}).replace('"NaN"', "NaN").replace('"Infinity"', "Infinity"),
                                 headers={"content-type": "application/json"})
            self.assertIn(r.status_code, (400, 422), (bad, r.status_code))

    def test_ingest_validation(self):   # D4 / D7
        m = self.main
        base = dict(timestamp=1, enc1=0, enc2=0, enc3=0)
        m.EncoderIngest(**{**base, "timestamp": 2 ** 32 - 1})
        m.EncoderIngest(**{**base, "force_N": 20, "voltage_V": 5, "duty_pct": 100, "rtt_ms": 0, "dac_raw": 4095, "pwm_raw": 65535})
        bad = [{"timestamp": 2 ** 32 + 1}, {"force_N": float("nan")}, {"force_N": float("inf")}, {"force_N": -1}, {"force_N": 21},
               {"voltage_V": float("nan")}, {"voltage_V": 5.1}, {"voltage_V": -0.1}, {"duty_pct": 101}, {"duty_pct": -1},
               {"duty_pct": float("-inf")}, {"rtt_ms": -1}, {"rtt_ms": float("inf")}, {"dac_raw": -1}, {"pwm_raw": -5},
               {"dac_raw": 2 ** 31}, {"pwm_raw": 2 ** 31}]
        for extra in bad:
            with self.assertRaises(ValueError, msg=str(extra)):
                m.EncoderIngest(**{**base, **extra})

    def test_ingest_http_422_and_state_json_safe(self):
        m = self.main
        m.app.dependency_overrides[m.current_user] = lambda: "u1"
        self.addCleanup(m.app.dependency_overrides.clear)
        hub = mock.Mock()
        with mock.patch.object(m, "encoder_hub", hub):
            r = self.client.post("/encoder/ingest", content='{"timestamp":1,"enc1":0,"enc2":0,"enc3":0,"force_N":NaN}',
                                 headers={"content-type": "application/json"})
            self.assertEqual(r.status_code, 422)
            hub.get.return_value.ingest.assert_not_called()
            r = self.client.post("/encoder/ingest", json={"timestamp": 2 ** 32 - 5, "enc1": 0, "enc2": 0, "enc3": 0})
            self.assertEqual(r.status_code, 200)
        self.svc.force_N, self.svc.rtt_ms = float("nan"), float("inf")   # even legacy bad values never break /encoder/state
        r = self.client.get("/encoder/state")
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()["force_N"])
        self.assertIsNone(r.json()["rtt_ms"])


class ReconnectResetTests(ServiceBase, unittest.TestCase):
    """D5"""

    def test_power_cycle_while_unplugged_flags_rezero(self):
        self.connect()
        self.pump(2000)
        self.zero_all()
        self.assertFalse(self.svc.state()["needs_rezero"])
        self.svc.disconnect()
        self.board.reset_board()                          # board power-cycled while unplugged
        self.connect()
        st = self.svc.state()
        self.assertEqual((st["board_resets"], st["needs_rezero"]), (1, True))

    def test_reconnect_same_boot_does_not_flag(self):
        self.connect()
        self.zero_all()
        self.svc.disconnect()
        self.board.advance(50)
        self.connect()
        self.assertFalse(self.svc.state()["needs_rezero"])

    def test_last_ts_persists_with_config(self):
        self.connect()
        self.pump(500)
        self.zero_all()
        self.svc.disconnect()
        svc2 = EncoderService(self.path)
        self.assertIsNotNone(svc2._prev_ts)
        svc2._connected = True
        svc2._apply_sample_locked(10, 0, 0, 0)
        self.assertTrue(svc2.needs_rezero)


class PortErrorTests(unittest.TestCase):
    """D6"""

    def make(self):
        self.board = FakeBoard(Pos(), auto_advance_ms=2)
        self.mod = FakeSerialModule(self.board)
        p = mock.patch.object(encoder_reader, "serial", self.mod)
        p.start()
        self.addCleanup(p.stop)
        r = EncoderStreamReader("FAKE", 2000000)
        self.assertTrue(r.connect())
        return r

    def test_poll_reraises_read_error(self):
        r = self.make()
        r.poll()
        self.board.read = mock.Mock(side_effect=self.mod.SerialException("device disconnected"))
        with self.assertRaises(self.mod.SerialException):
            r.poll()

    def test_poll_reraises_oserror_from_in_waiting(self):
        r = self.make()
        with mock.patch.object(type(self.board), "in_waiting", new_callable=mock.PropertyMock) as pm:
            pm.side_effect = OSError("gone")
            with self.assertRaises(OSError):
                r.poll()

    def test_write_error_propagates(self):
        r = self.make()
        self.board.write = mock.Mock(side_effect=self.mod.SerialException("write failed"))
        r.queue_ping()
        with self.assertRaises(self.mod.SerialException):
            r.flush_tx()

    def test_garbage_and_partial_data_still_tolerated(self):
        r = self.make()
        self.board.inject(b"\xff\xfe garbage\nDATA;12;1\n")
        r.poll()
        self.assertGreaterEqual(r.bad_lines, 1)

    def test_bridge_handles_serial_exception(self):
        board = FakeBoard(Pos(), auto_advance_ms=2)
        mod = FakeSerialModule(board)
        calls = {"n": 0}
        orig = board.read

        def read(size=1):
            calls["n"] += 1
            if calls["n"] > 3:
                raise mod.SerialException("unplugged")
            return orig(size)
        board.read = read
        patches = [mock.patch.object(encoder_reader, "serial", mod), mock.patch.object(serial_bridge, "serial", mod),
                   mock.patch.object(serial_bridge, "client", offline_client()),
                   mock.patch.object(serial_bridge, "SYNC_ENCODER_CONFIG", False),
                   mock.patch.object(tissue_model, "requests"), mock.patch("builtins.print")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        serial_bridge.run_bridge(max_samples=10 ** 6)       # returns instead of raising / spinning
        self.assertFalse(board.is_open)

    def test_service_worker_marks_disconnected(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        r = self.make()
        svc = EncoderService(os.path.join(tmp, "c.json"))
        self.addCleanup(svc.disconnect)
        svc.connect("FAKE")
        self.board.read = mock.Mock(side_effect=self.mod.SerialException("cable pulled"))
        self.board.advance(10)
        self.assertTrue(wait_for(lambda: not svc.state()["connected"]))
        self.assertIn("cable pulled", svc.state()["error"])


class EnvFlagTests(unittest.TestCase):
    """L2"""

    def test_same_parsing(self):
        for v, want in (("1", True), ("true", True), ("YES", True), ("on", True), (" On ", True), ("0", False), ("", False), ("no", False)):
            with mock.patch.dict(os.environ, {"HAPTIC_SEND_V": v}):
                self.assertEqual(env_flag("HAPTIC_SEND_V"), want, v)
        self.assertIs(serial_bridge.env_flag, tissue_model.env_flag)


if __name__ == "__main__":
    unittest.main()
