"""End-to-end tests against a fake STM32 board (tests/fake_board.py) at 2,000,000 baud, no hardware, no real-time sleeping
for the board itself (fake clock).  Covers EncoderStreamReader, EncoderService, serial_bridge.run_bridge, tissue_model and
the Python half of the Python==JS parse check (tests/e2e_fixture.test.js is the node half).

Regenerate the node fixture with:  set UPDATE_E2E_FIXTURE=1  &  python -m unittest tests.test_e2e_fake_board
"""
import json
import math
import os
import re
import shutil
import tempfile
import time
import unittest
from unittest import mock

import encoder_reader
import encoder_service
import serial_bridge
import tissue_model
from encoder_reader import EncoderStreamReader, parse_data_line, parse_pong_line, parse_line
from encoder_service import EncoderService, DEFAULT_CONFIG
from tests.fake_board import FakeBoard, FakeSerialModule, Trajectory, MM_PER_COUNT, counts_for_mm
from tests.helpers import offline_client

BAUD = 2000000
FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "e2e_fixture.json")
OLD_CFG = {"Joint_YAW": {"encoder_id": "Enc_1", "ppr": 2048, "offset": 11},
           "Joint_PITCH": {"encoder_id": "Enc_2", "ppr": 800, "offset": 0},
           "Slider_MOTOR": {"encoder_id": "Enc_3", "ppr": 4096, "offset": 667}}

_unlock = mock.patch.object(encoder_service, "HARDWARE_LOCKED", False)   # ทดสอบพฤติกรรมแก้ค่าได้; ตัวล็อกทดสอบใน test_encoder_lock.py


_PITCH_HOME = encoder_service.DEFAULT_CONFIG["Joint_PITCH"]["home_val"]


def setUpModule():
    _unlock.start()
    encoder_service.DEFAULT_CONFIG["Joint_PITCH"]["home_val"] = 90.0   # เทสต์กลไกเดิมอ้างท่าอ้างอิง reference (pitch 90°); ค่าจริงของผลิตภัณฑ์ทดสอบใน test_encoder_lock.py


def tearDownModule():
    encoder_service.DEFAULT_CONFIG["Joint_PITCH"]["home_val"] = _PITCH_HOME
    _unlock.stop()


def wait_for(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False


class Pos:
    """Mutable encoder position (counts relative to boot) used as the fake board's trajectory."""

    def __init__(self, e1=0, e2=0, e3=0):
        self.v = [e1, e2, e3]

    def __call__(self, t_ms):
        return tuple(self.v)


# ------------------------------------------------------------------ reader level
class ReaderE2E(unittest.TestCase):
    def setUp(self):
        self.pos = Pos()
        self.board = FakeBoard(self.pos)
        self.mod = FakeSerialModule(self.board)
        p = mock.patch.object(encoder_reader, "serial", self.mod)
        p.start()
        self.addCleanup(p.stop)
        self.r = EncoderStreamReader(port="FAKE")
        self.assertTrue(self.r.connect())
        self.board.advance(2)
        self.assertEqual(self.r.poll(), [])          # first (possibly half) line after open is dropped by design

    def datas(self, packets):
        return [p for k, p in packets if k == "DATA"]

    def test_opens_at_2mbaud_nonblocking(self):
        kw = self.mod.open_kwargs[-1]
        self.assertEqual((kw["baudrate"], kw["timeout"]), (BAUD, 0))
        self.assertEqual(encoder_reader.BAUD_RATE, BAUD)

    def test_latest_data_wins_at_500hz_bursts(self):
        self.board.advance(100)                       # 50 DATA lines pending
        self.assertGreaterEqual(self.board.data_emitted, 50)
        pk = self.r.poll()
        d = self.datas(pk)
        self.assertEqual(len(d), 1)
        self.assertEqual(d[0][0], self.board._last_tx_tick)      # newest ts
        self.assertEqual(self.r.bad_lines, 0)
        self.board.advance(2)
        self.assertEqual(len(self.datas(self.r.poll())), 1)

    def test_data_rate_is_500hz(self):
        n0 = self.board.data_emitted
        self.board.advance(1000)
        self.assertEqual(self.board.data_emitted - n0, 500)

    def test_fields_scaled_force_volt_dac_duty_pwm(self):
        self.pos.v[0] = int(round(20.0 / MM_PER_COUNT))                    # stock firmware x_fw = raw*mm: muscle ~2.8 N
        self.board.advance(20)
        ts, e1, e2, e3, force, volt, dac, duty, pwm = self.datas(self.r.poll())[0]
        f = self.board.last_state["force_N"]
        self.assertAlmostEqual(force, int(f * 1000) / 1000.0, places=9)
        self.assertGreater(force, 2.0)
        self.assertLessEqual(force, 12.0)
        self.assertAlmostEqual(volt, force / 12.0 * 3.3, delta=0.002)
        self.assertAlmostEqual(dac, force / 12.0 * 4095, delta=1)
        self.assertAlmostEqual(duty, force / 12.0 * 100.0, delta=0.11)
        self.assertAlmostEqual(pwm, force / 12.0 * 8499, delta=2)
        self.assertEqual((e1, e2, e3), tuple(self.pos.v))
        self.assertEqual(parse_line(self.r.last_raw), (ts, e1, e2, e3))   # legacy-compatible 4-tuple from DATA

    def test_ping_pong_rtt_and_pong_before_data(self):
        sent = self.r.queue_ping()
        self.r.poll()                                             # flushes TX
        self.assertEqual(self.board.commands, [f"PING;{sent}"])
        self.board.advance(1)
        pk = self.r.poll()
        self.assertEqual(pk[0][0], "PONG")
        self.assertEqual(pk[0][1], (sent, self.board.tick_ms))
        self.board.advance(6)
        sent2 = self.r.queue_ping()
        self.r.poll()
        self.board.advance(1)
        self.board.advance(4)
        kinds = [k for k, _ in self.r.poll()]
        self.assertEqual(kinds[0], "PONG")                        # PONG packets come ahead of the (latest) DATA
        self.assertEqual(kinds[-1], "DATA")
        self.assertEqual(self.r.bad_lines, 0)
        # RTT as the service computes it
        rtt_ms = (time.perf_counter_ns() // 1000 - sent2) / 1000.0
        self.assertGreaterEqual(rtt_ms, 0)

    def test_only_latest_ping_payload_is_kept(self):
        a, b = self.r.queue_ping(), self.r.queue_ping()
        self.r.poll()
        self.board.advance(1)
        pongs = [p for k, p in self.r.poll() if k == "PONG"]
        self.assertEqual(pongs, [(b, self.board.tick_ms)])        # two PINGs before the loop ran -> one PONG (firmware keeps one)

    def test_line_split_across_reads(self):
        seen = []
        for k in range(60):
            self.board.advance(2)
            self.board.hold_back = 1 + (k * 7) % 40               # cut mid-line at varying places
            seen += [d[0] for d in self.datas(self.r.poll())]
        self.board.release()
        seen += [d[0] for d in self.datas(self.r.poll())]
        self.assertEqual(self.r.bad_lines, 0)
        self.assertEqual(seen[-1], self.board._last_tx_tick)
        self.assertEqual(seen, sorted(seen))

    def test_byte_at_a_time_delivery(self):
        self.board.chunk = 1
        n0 = len(self.board.tick_log)
        self.board.advance(20)                                    # 10 lines, ~600 bytes
        got = []
        for _ in range(2000):
            got += [d[0] for d in self.datas(self.r.poll())]
            if not self.board._tx:
                break
        got += [d[0] for d in self.datas(self.r.poll())]
        self.assertEqual(self.r.bad_lines, 0)
        self.assertEqual(got, self.board.tick_log[n0:])

    def test_garbage_truncated_and_recovery(self):
        self.board.inject(b"\xff\xfe\x00garbage;;;\r\n")
        self.board.inject(b"DATA;1;2\r\n")                        # short line
        self.board.truncate_next_data(18)                         # cut line without CRLF, glued to next
        self.board.advance(2)
        self.board.advance(2)
        pk = self.r.poll()
        raws = [p for k, p in pk if k == "RAW_OTHER"]
        self.assertGreaterEqual(len(raws), 3)                     # garbage, short, glued
        self.assertEqual(self.r.bad_lines, len(raws))
        self.board.advance(4)
        d = self.datas(self.r.poll())                             # stream recovers
        self.assertEqual(len(d), 1)
        self.assertEqual(self.r.bad_lines, len(raws))

    def test_rx_overflow_beyond_64_bytes(self):
        self.r.queue_command("A" * 100)                           # > 63 chars: firmware resets its index mid-line
        self.r.poll()
        self.assertGreaterEqual(self.board.rx_overflows, 1)
        self.r.queue_command("PING;" + "9" * 70)                  # too long: head dropped, tail is garbage, no PONG
        self.r.poll()
        self.board.advance(1)
        self.assertEqual([k for k, _ in self.r.poll() if k == "PONG"], [])
        sent = self.r.queue_ping()                                # next normal PING still works
        self.r.poll()
        self.board.advance(1)
        self.assertEqual([p for k, p in self.r.poll() if k == "PONG"], [(sent, self.board.tick_ms)])

    def test_stream_without_newlines_is_bounded(self):
        self.board.inject(b"x" * 70000)
        self.r.poll()
        self.assertLessEqual(len(self.r.rx_buffer), encoder_reader.MAX_RX_BUFFER)
        self.assertGreaterEqual(self.r.bad_lines, 1)
        self.board.advance(4)
        self.r.poll()                                             # does not crash

    def test_parsers_agree_on_fake_lines(self):
        self.board.advance(2)
        line = self.board._tx.decode().split("\r\n")[-2]
        self.assertEqual(len(parse_data_line(line)), 9)
        self.assertIsNone(parse_pong_line(line))


# ------------------------------------------------------------------ service level (thread + fake serial)
class ServiceBase:
    zero_enc_fw = False

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.path = os.path.join(self.tmp, "encoder_config.json")
        self.pos = Pos()
        self.board = FakeBoard(self.pos, zero_enc=self.zero_enc_fw)
        self.mod = FakeSerialModule(self.board)
        p = mock.patch.object(encoder_reader, "serial", self.mod)
        p.start()
        self.addCleanup(p.stop)
        self.svc = EncoderService(self.path)
        self.addCleanup(self.svc.disconnect)

    def connect(self):
        self.svc.connect("FAKE")
        self.pump(10)

    def pump(self, ms):
        """Advance fake time then wait until the service thread has absorbed the newest DATA."""
        self.board.advance(ms)
        target = self.board._last_tx_tick
        self.assertTrue(wait_for(lambda: self.svc.timestamp == target), f"service stuck at {self.svc.timestamp}, want {target}")

    def wait_rtt(self):
        end = time.time() + 3
        while self.svc.state()["rtt_ms"] is None and time.time() < end:
            self.pump(2)
            time.sleep(0.005)

    def zero_all(self):
        return {j: self.svc.zero(j) for j in ("Joint_YAW", "Joint_PITCH", "Linear_INS")}


class ServiceE2E(ServiceBase, unittest.TestCase):

    # ---- basics
    def test_connect_default_baud_and_state_fields(self):
        self.connect()
        self.assertEqual(self.mod.open_kwargs[-1]["baudrate"], BAUD)
        self.pos.v[0] = int(round(15.0 / MM_PER_COUNT))
        self.pump(20)
        self.wait_rtt()
        st = self.svc.state()
        self.assertEqual((st["baud"], st["connected"], st["port"]), (BAUD, True, "FAKE"))
        f = self.board.last_state["force_N"]
        self.assertAlmostEqual(st["force_N"], int(f * 1000) / 1000.0, places=9)
        self.assertAlmostEqual(st["voltage_V"], st["force_N"] / 12 * 3.3, delta=0.002)
        self.assertAlmostEqual(st["dac_raw"], st["force_N"] / 12 * 4095, delta=1)
        self.assertAlmostEqual(st["pwm_raw"], st["force_N"] / 12 * 8499, delta=2)
        self.assertAlmostEqual(st["duty_pct"], st["force_N"] / 12 * 100, delta=0.11)
        self.assertEqual(st["raw"], {"Enc_1": self.pos.v[0], "Enc_2": 0, "Enc_3": 0})
        self.assertIsNotNone(st["rtt_ms"])
        self.assertGreaterEqual(st["rtt_ms"], 0)
        self.assertEqual(st["bad_lines"], 0)
        for j in ("Joint_YAW", "Joint_PITCH", "Linear_INS"):
            self.assertIn(j, st["joints"])

    def test_latest_wins_in_service_after_burst(self):
        self.svc.connect("FAKE")
        self.board.advance(1000)                                   # 500 DATA lines before the thread can poll
        target = self.board._last_tx_tick
        self.assertTrue(wait_for(lambda: self.svc.timestamp == target))
        self.assertLessEqual(self.svc.samples, 4)                  # stale lines were discarded, not applied one by one
        self.assertEqual(self.svc.state()["bad_lines"], 0)

    # ---- Trig3 / commands
    def test_no_voltage_commands_by_default(self):
        self.connect()
        self.zero_all()
        self.pump(200)
        time.sleep(0.05)
        self.pump(10)
        text = bytes(self.board.rx_log).decode()
        lines = [l for l in text.split("\n") if l]
        self.assertTrue(lines)
        for l in lines:
            self.assertRegex(l, r"^(PING;\d+|RESET_MEM)$")
        self.assertIn("RESET_MEM", lines)
        self.assertTrue(any(l.startswith("PING;") for l in lines))
        self.assertEqual({c.split(";")[0] for c in self.board.commands} - {"PING", "RESET_MEM"}, set())

    # ---- Set Zero round trip
    def test_set_zero_round_trip_deg_and_mm(self):
        self.pos.v[:] = [0, 123, 37]                                 # Enc_2 = pitch, Enc_3 = yaw
        self.connect()
        self.assertTrue(self.svc.state()["needs_rezero"])
        r_yaw = self.svc.zero("Joint_YAW")                         # default home 0 deg
        self.assertEqual((r_yaw["offset"], r_yaw["home_val"], r_yaw["unit"]), (37, 0.0, "deg"))
        self.assertEqual(r_yaw["value"], 0.0)
        r_p = self.svc.zero("Joint_PITCH", 90.0)
        self.assertEqual(r_p["offset"], 123 + 400)   # pitch invert default: offset = raw + home_counts
        self.assertAlmostEqual(r_p["value"], 90.0, places=9)
        self.assertTrue(self.svc.state()["needs_rezero"])         # Linear not zeroed yet
        r_l = self.svc.zero("Linear_INS", -10.0)
        self.assertEqual(r_l["offset"], 0 + 402)                   # home_counts(-10 mm) = -402
        self.assertEqual(counts_for_mm(-10.0), -402)
        self.assertEqual(r_l["home_val"], -10.0)
        self.assertAlmostEqual(r_l["value"], -402 * MM_PER_COUNT, places=9)   # quantised: -10.003 mm, not -10
        self.assertAlmostEqual(r_l["value"], -10.0, delta=0.5 * MM_PER_COUNT)
        self.assertEqual(r_l["unit"], "mm")
        self.assertFalse(self.svc.state()["needs_rezero"])
        # live values after more data
        self.pos.v[0] = int(round(Trajectory.counts_for_depth(4.0)))
        self.pos.v[2] = 37 + 100                                    # yaw (Enc_3) +22.5 deg
        self.pump(10)
        j = self.svc.state()["joints"]
        self.assertAlmostEqual(j["Linear_INS"]["value"], 4.0, delta=MM_PER_COUNT)
        self.assertAlmostEqual(j["Joint_YAW"]["value"], 22.5, places=9)
        self.assertAlmostEqual(j["Joint_PITCH"]["value"], 90.0, places=9)
        # another mm home
        r5 = self.svc.zero("Linear_INS", 5.0)
        self.assertEqual(counts_for_mm(5.0), 201)
        self.assertAlmostEqual(r5["value"], 201 * MM_PER_COUNT, places=9)
        # persisted + reloaded
        again = EncoderService(self.path)
        self.assertEqual(again.config["Linear_INS"]["home_val"], 5.0)
        self.assertEqual(again.config["Joint_YAW"]["offset"], 37)

    def test_zero_linear_stock_firmware_sends_reset_mem(self):
        self.connect()
        r = self.svc.zero("Linear_INS")
        self.assertEqual(r["command"], "RESET_MEM")
        self.pump(4)
        self.assertTrue(wait_for(lambda: self.board.mem_resets == 1 or not self.pump(2)))
        self.assertIn("RESET_MEM", self.board.commands)

    def test_zero_before_data_is_refused(self):
        with self.assertRaises(RuntimeError):
            self.svc.zero("Linear_INS")

    # ---- board reset
    def test_ts_rollback_sets_needs_rezero_and_zero_clears(self):
        self.connect()
        self.pump(2000)
        self.zero_all()
        self.assertFalse(self.svc.state()["needs_rezero"])
        self.assertEqual(self.svc.state()["board_resets"], 0)
        self.board.reset_board()                                   # ts 7000 -> 0, encoders restart at 0
        self.pump(10)
        st = self.svc.state()
        self.assertEqual((st["board_resets"], st["needs_rezero"]), (1, True))
        self.assertTrue(st["ts"] < 100)
        self.pump(100)
        self.assertEqual(self.svc.state()["board_resets"], 1)      # keeps counting normally, no repeat
        self.zero_all()
        self.assertFalse(self.svc.state()["needs_rezero"])

    def test_small_rollback_and_uint32_wrap_are_not_resets(self):
        self.connect()
        self.pump(2000)
        self.board.reset_board(new_tick_ms=self.board.tick_ms - 500)   # 500 ms back: jitter, not a reset
        self.pump(10)
        self.assertEqual(self.svc.state()["board_resets"], 0)
        self.board.inject(b"DATA;4294967290;0;0;400;0;0;0;0;0\r\n")
        self.board.advance(0)
        self.assertTrue(wait_for(lambda: self.svc.timestamp == 4294967290))
        self.board.inject(b"DATA;5;0;0;400;0;0;0;0;0\r\n")
        self.assertTrue(wait_for(lambda: self.svc.timestamp == 5))
        self.assertEqual(self.svc.state()["board_resets"], 0)      # uint32 wrap is excluded from reset detection

    # ---- legacy migration
    def test_legacy_config_migrates_needs_rezero_and_keeps_user_data(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(OLD_CFG, f)
        with open(self.path, "rb") as f:
            before = f.read()
        svc = EncoderService(self.path)
        self.addCleanup(svc.disconnect)
        self.assertEqual(svc.config, DEFAULT_CONFIG)
        self.assertTrue(svc.state()["needs_rezero"])
        self.assertEqual(svc.state()["legacy"], OLD_CFG)
        with open(self.path, "rb") as f:
            self.assertEqual(f.read(), before)                     # nothing rewritten until the user acts
        svc.connect("FAKE")
        self.board.advance(10)
        self.assertTrue(wait_for(lambda: svc.timestamp == self.board._last_tx_tick))
        for j in ("Joint_YAW", "Joint_PITCH", "Linear_INS"):
            svc.zero(j)
        self.assertFalse(svc.state()["needs_rezero"])
        with open(self.path, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["legacy"], OLD_CFG)                 # old values never deleted
        self.assertNotIn("Slider_MOTOR", saved)
        self.assertEqual(saved["Linear_INS"]["home_val"], -10.0)

    def test_disconnect_closes_port(self):
        self.connect()
        self.svc.disconnect()
        self.assertFalse(self.board.is_open)


class ServiceZeroEncE2E(ServiceBase, unittest.TestCase):
    """Patched-firmware path (docs/FIRMWARE_ZERO_PATCH.md, env FIRMWARE_ZERO_ENC=1)."""
    zero_enc_fw = True

    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {"FIRMWARE_ZERO_ENC": "1"})
        p.start()
        self.addCleanup(p.stop)

    def test_zero_linear_sends_zero_enc_minus_402(self):
        self.connect()
        r = self.svc.zero("Linear_INS")
        self.assertEqual(r["command"], "ZERO_ENC;-402")
        self.assertTrue(wait_for(lambda: self.board.zero_enc_loads == [-402] or not self.pump(2)))
        self.assertEqual(self.board.mem_resets, 1)

    def test_host_value_stays_correct_after_zero_enc_DEFECT_D1(self):
        """DEFECT D1: zero() stores offset = raw - hc, but ZERO_ENC then makes the board report enc1 = hc, so the host value
        jumps by -offset (here -10 mm -> about -20 mm).  After ZERO_ENC the Linear offset must be 0."""
        self.connect()
        r = self.svc.zero("Linear_INS")
        self.assertTrue(wait_for(lambda: self.board.zero_enc_loads == [-402] or not self.pump(2)))
        self.pump(10)
        self.assertAlmostEqual(self.svc.state()["joints"]["Linear_INS"]["value"], r["value"], delta=0.05)


# ------------------------------------------------------------------ bridge + tissue model
class BridgeE2E(unittest.TestCase):
    def run_bridge(self, send_v, n=300):
        board = FakeBoard(Trajectory.insertion(), auto_advance_ms=2)
        mod = FakeSerialModule(board)
        patches = [mock.patch.object(encoder_reader, "serial", mod), mock.patch.object(serial_bridge, "serial", mod),
                   mock.patch.object(serial_bridge, "client", offline_client()),
                   mock.patch.object(serial_bridge, "SYNC_ENCODER_CONFIG", False),
                   mock.patch.object(serial_bridge, "SEND_V", send_v), mock.patch.object(tissue_model, "SEND_V", send_v),
                   mock.patch.object(tissue_model, "requests"), mock.patch("builtins.print")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        serial_bridge.run_bridge(max_samples=n)
        return board, mod

    def test_bridge_default_never_writes_voltage(self):
        board, mod = self.run_bridge(False)
        self.assertEqual(mod.open_kwargs[-1]["baudrate"], BAUD)
        self.assertGreaterEqual(board.data_emitted, 300)
        self.assertTrue(board.commands)
        self.assertEqual({c.split(";")[0] for c in board.commands}, {"PING"})
        self.assertFalse(board.is_open)

    def test_bridge_sends_voltage_only_when_flag_set(self):
        board, _ = self.run_bridge(True)
        volts = [c for c in board.commands if not c.startswith("PING;")]
        self.assertTrue(volts)
        for c in volts:
            self.assertTrue(0.0 <= float(c) <= 3.3, c)
        self.assertTrue(any(float(c) > 0 for c in volts))


class TissueFlowE2E(unittest.TestCase):
    """fake board -> reader -> Set Zero at hard stop -> tissue_model depth/zones."""

    def test_depth_and_layers_from_stream(self):
        traj = Trajectory.insertion()
        board = FakeBoard(traj)
        mod = FakeSerialModule(board)
        with mock.patch.object(encoder_reader, "serial", mod), mock.patch.object(tissue_model, "requests"):
            r = EncoderStreamReader(port="FAKE")
            r.connect()
            board.advance(2)
            r.poll()
            # Set Zero at the hard stop (t < 100 ms, enc1 = 0) with Linear home_val = -10 mm
            tmp = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
            svc = EncoderService(os.path.join(tmp, "c.json"))
            with svc.lock:
                svc._apply_sample_locked(1, *board.encoders())
            svc._connected = True
            for j in ("Joint_YAW", "Joint_PITCH", "Linear_INS"):
                svc.zero(j)
            m = tissue_model.TissueResistanceModel()
            m.apply_encoder_config(svc.config)
            self.assertEqual(m.axes["linear"].offset, 402)
            marks, errs = {}, []
            while board.now_ms < 1200:
                board.advance(2)
                for kind, p in r.poll():
                    if kind != "DATA":
                        continue
                    ts, e1, e2, e3 = p[:4]
                    step = m.step(ts, e1, e2, e3)
                    t = ts - 5000                                       # fake time of this sample
                    truth = (traj(t)[0] - Trajectory.counts_for_depth(0.0)) * MM_PER_COUNT   # depth below skin (mm)
                    errs.append(abs(step["x"] * 1000 - truth - (-402 * MM_PER_COUNT + 10.0)))
                    for name, tt in (("skin_puncture", 400), ("muscle", 600), ("pleura", 900)):
                        if abs(t - tt) <= 1:
                            marks[name] = step["x"] * 1000
                    if 40 <= t <= 41:
                        marks["hard_stop"] = (step["x"] * 1000, board.last_state["x_mm"])
            self.assertLess(max(errs), 0.03)
            self.assertAlmostEqual(marks["skin_puncture"], 4.0, delta=0.1)
            self.assertAlmostEqual(marks["muscle"], 12.0, delta=0.1)
            self.assertAlmostEqual(marks["pleura"], 25.0, delta=0.1)
            # host depth is -10.003 at the hard stop (x = 0 at the skin); stock firmware counts raw enc1 from boot (x = 0 there)
            self.assertAlmostEqual(marks["hard_stop"][0], -402 * MM_PER_COUNT, places=6)
            self.assertAlmostEqual(marks["hard_stop"][1], 0.0, places=9)
            self.assertIsNone(m.process_encoder(5000, 0, 0, 400))   # Trig3 off by default
            self.assertLess(m.x_pleura * 1000 + 1.5, m.x_lung * 1000)


    def test_full_push_enters_lung_zone(self):
        """fake board push to ~32 mm depth (max reachable ~33 mm on the real device) -> lung_hit, then retract clears it."""
        c = Trajectory.counts_for_depth
        traj = Trajectory([(0, 0, 0, 0), (100, 0, 0, 0), (600, c(32.0), 0, 0), (700, c(32.0), 0, 0), (1000, c(10.0), 0, 0)])
        board = FakeBoard(traj)
        mod = FakeSerialModule(board)
        with mock.patch.object(encoder_reader, "serial", mod), mock.patch.object(tissue_model, "requests"):
            r = EncoderStreamReader(port="FAKE")
            r.connect()
            board.advance(2)
            r.poll()
            tmp = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
            svc = EncoderService(os.path.join(tmp, "c.json"))
            with svc.lock:
                svc._apply_sample_locked(1, *board.encoders())
            svc._connected = True
            for j in ("Joint_YAW", "Joint_PITCH", "Linear_INS"):
                svc.zero(j)
            m = tissue_model.TissueResistanceModel()
            m.apply_encoder_config(svc.config)
            self.assertAlmostEqual(m.x_lung * 1000, 30.5)
            max_x, seen_lung, end_lung = -99.0, False, None
            with mock.patch.object(m, "_notify_lung"):
                while board.now_ms < 1100:
                    board.advance(2)
                    for kind, p in r.poll():
                        if kind != "DATA":
                            continue
                        step = m.step(p[0], p[1], p[2], p[3])
                        max_x = max(max_x, step["x"] * 1000)
                        seen_lung = seen_lung or m.lung_hit
                        end_lung = m.lung_hit
            self.assertAlmostEqual(max_x, 32.0, delta=0.1)
            self.assertLessEqual(max_x, 33.0)
            self.assertTrue(seen_lung)
            self.assertFalse(end_lung)   # retracted to 10 mm


# ------------------------------------------------------------------ python half of Python == JS parse
def build_fixture():
    """Deterministic stream from the fake board (with faults) + Python parse results + Python kinematics for the node test."""
    board = FakeBoard(Trajectory.insertion(yaw1=37, pitch1=400), boot_tick_ms=5000)
    chunks = []

    def take(n=None):
        data = board.read(len(board._tx) if n is None else n)
        if data:
            chunks.append(data)

    board.advance(10); take()
    board.advance(6)                                    # split a line mid-way (3 chunks)
    d = bytes(board._tx); board._tx.clear()
    chunks += [d[:23], d[23:41], d[41:]]
    board.advance(4); take()
    board.inject(b"\xff\x00garbage;;;\r\n"); board.inject(b"DATA;1;2\r\n"); board.inject(b"DATA;1;2;3;4;5;6;7;8;x\r\n")
    board.inject(b"PONG;12345;67\r\nPONG;bad\r\n")
    board.truncate_next_data(21)
    board.advance(4); take()
    board.advance(600); take()
    board.reset_board(); board.advance(20); take()      # ts rollback
    board.inject(b"10;1;2;3\r\n")                       # legacy 4-field line
    take()
    raw = b"".join(chunks)
    text = raw.decode("latin-1")
    lines = [l for l in re.split(r"\r?\n", text)]
    parsed = []
    cfg = {"offset": {"enc1": 402, "enc2": 523, "enc3": 37}}
    for l in lines:
        if not l.strip():
            continue
        item = {"raw": l}
        dpar = parse_data_line(l)
        ppar = parse_pong_line(l)
        if dpar:
            item["kind"] = "DATA"
            item["data"] = dict(zip(("ts", "enc1", "enc2", "enc3", "force_N", "voltage_V", "dac_raw", "duty_pct", "pwm_raw"), dpar))
            item["legacy4"] = list(parse_line(l))
            m = tissue_model
            j = {"yaw_deg": m.joint_value("Joint_YAW", dpar[3], 37, 1600, False),
                 "pitch_deg": m.joint_value("Joint_PITCH", dpar[2], 523, 1600, True),
                 "linear_mm": m.linear_mm(dpar[1], 402, 2400, False)}
            item["joints"] = j
            item["tip"] = list(m.needle_tip(math.radians(j["yaw_deg"]), math.radians(j["pitch_deg"]), j["linear_mm"]))
        elif ppar:
            item["kind"] = "PONG"
            item["pong"] = {"sent_us": ppar[0], "tick_ms": ppar[1]}
        else:
            l4 = parse_line(l)
            if l4:
                item["kind"] = "LEGACY"
                item["legacy4"] = list(l4)
            else:
                item["kind"] = "BAD"
        parsed.append(item)
    return {"baud": BAUD, "chunks": [c.decode("latin-1") for c in chunks], "lines": parsed,
            "config": {"Joint_YAW": {"encoder_id": "Enc_3", "cpr": 1600, "offset": 37, "home_val": 0.0, "invert": False},
                       "Joint_PITCH": {"encoder_id": "Enc_2", "cpr": 1600, "offset": 523, "home_val": 90.0, "invert": True},
                       "Linear_INS": {"encoder_id": "Enc_1", "cpr": 2400, "offset": 402, "home_val": -10.0, "invert": False}}}


class FixtureE2E(unittest.TestCase):
    def test_trajectory_puts_yaw_on_enc3_and_pitch_on_enc2(self):
        """default wiring (differs from the reference on purpose): Enc_3 = yaw, Enc_2 = pitch"""
        traj = Trajectory.insertion(yaw1=37, pitch1=400)
        e1, e2, e3 = traj(1100)
        self.assertEqual((e2, e3), (-400, 37))   # pitch invert: Enc_2 = -counts
        self.assertEqual(traj(0)[1:], (0, 0))

    def test_fixture_is_current_and_covers_all_kinds(self):
        fx = build_fixture()
        kinds = {l["kind"] for l in fx["lines"]}
        self.assertEqual(kinds, {"DATA", "PONG", "BAD", "LEGACY"})
        self.assertGreater(sum(1 for l in fx["lines"] if l["kind"] == "DATA"), 250)
        if os.environ.get("UPDATE_E2E_FIXTURE") == "1" or not os.path.exists(FIXTURE):
            with open(FIXTURE, "w", encoding="utf-8") as f:
                json.dump(fx, f, ensure_ascii=True, indent=0)
        with open(FIXTURE, encoding="utf-8") as f:
            self.assertEqual(json.load(f), json.loads(json.dumps(fx)), "stale tests/e2e_fixture.json (UPDATE_E2E_FIXTURE=1)")


if __name__ == "__main__":
    unittest.main()
