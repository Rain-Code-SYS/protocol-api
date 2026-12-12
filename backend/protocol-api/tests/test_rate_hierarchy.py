"""ทดสอบ "ความเร็ว 4 ระดับ": ยิ่งใกล้มือ ยิ่งต้องเร็ว

  1 kHz   คำนวณแรง (บนบอร์ด)          firmware: Encoder_Update + Haptic_Update ทุกลูป 1 ms
  ~500 Hz ส่งข้อมูลไปเบราว์เซอร์        firmware: TELEMETRY_PERIOD_MS = 2  -> DATA;... ทุก >= 2 ms
  50 Hz   PING วัดความหน่วง            host: PING ทุก 20 ms (Web Serial + serial_bridge)
  20 Hz   ส่งขึ้นคลาวด์ (/encoder/ingest) host: WS_SEND_MS = 50

ส่วน firmware อ่านจาก reference/ (READ-ONLY, ไม่แก้) — ข้ามเทสต์ถ้าไม่มีโฟลเดอร์นี้
ส่วนพฤติกรรมใช้ FakeBoard (นาฬิกาจำลอง ไม่ sleep จริง)
"""
import os
import re
import unittest

import encoder_reader
import serial_bridge
from tests.fake_board import FakeBoard, TELEMETRY_PERIOD_MS

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
FW_MAIN = os.path.join(ROOT, "reference", "low-lvl", "FINAL SOFTWARE-LOW-LVL", "PROJECT_STUDIO3", "Core", "Src", "main.c")
INDEX_HTML = os.path.join(HERE, "..", "static", "index.html")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def run_board(ms):
    """เดินนาฬิกาจำลอง ms มิลลิวินาที แล้วคืน (บอร์ด, รายการ ts ของ DATA)"""
    b = FakeBoard()
    for _ in range(ms):
        b.advance(1)
    return b, list(b.tick_log)


class FirmwareConstants(unittest.TestCase):
    """ล็อกค่าในโค้ด firmware จริง (อ่านอย่างเดียว) ให้ตรงกับตารางความเร็ว"""

    @classmethod
    def setUpClass(cls):
        if not os.path.exists(FW_MAIN):
            raise unittest.SkipTest("ไม่พบ reference firmware")
        cls.src = read(FW_MAIN)

    def test_telemetry_period_is_2ms_500hz(self):
        m = re.search(r"#define\s+TELEMETRY_PERIOD_MS\s+(\d+)U?", self.src)
        self.assertIsNotNone(m)
        self.assertEqual(int(m.group(1)), 2)

    def test_haptic_updated_every_main_loop_before_uart(self):
        """Encoder_Update + Haptic_Update อยู่ในลูปหลักก่อนส่ง UART (คอมเมนต์ระบุ 1 ms = 1 kHz)"""
        i_upd = self.src.index("Haptic_Update(enc1_val)")
        i_tx = self.src.index("TELEMETRY_PERIOD_MS", i_upd)
        self.assertLess(self.src.index("Encoder_Update();"), i_upd)
        self.assertLess(i_upd, i_tx)
        self.assertIn("1 kHz", self.src)

    def test_haptic_uses_dt_in_ms(self):
        """แรงคำนวณด้วย dt จริงเป็น ms (needle_haptic.c: dt = dt_ms/1000)"""
        hap = read(os.path.join(os.path.dirname(FW_MAIN), "needle_haptic.c"))
        self.assertIn("(float)dt_ms / 1000.0f", hap)


class Rate1kHzForce(unittest.TestCase):
    def test_force_state_recomputed_every_1ms(self):
        b = FakeBoard(trajectory=lambda t: (int(t), -400, 0))     # enc1 เพิ่ม 1 count/ms
        xs = []
        for _ in range(50):
            b.advance(1)
            xs.append(b.last_state["x_mm"])
        self.assertEqual(len(set(xs)), 50)                        # ค่า x เปลี่ยนทุก 1 ms (ไม่ใช่ทุก 2 ms)


class Rate500HzTelemetry(unittest.TestCase):
    def test_period_constant_is_2ms(self):
        self.assertEqual(TELEMETRY_PERIOD_MS, 2)

    def test_data_rate_about_500hz(self):
        _, ts = run_board(2000)
        self.assertGreaterEqual(len(ts), 990)                     # ~500 Hz x 2 s
        self.assertLessEqual(len(ts), 1001)

    def test_data_gap_never_below_2ms(self):
        _, ts = run_board(1000)
        gaps = [b - a for a, b in zip(ts, ts[1:])]
        self.assertTrue(gaps)
        self.assertGreaterEqual(min(gaps), 2)

    def test_telemetry_slower_than_force_loop(self):
        """1 kHz (แรง) ต้องเร็วกว่า ~500 Hz (ส่งข้อมูล) = ประมาณ 2 เท่า"""
        b, ts = run_board(1000)
        self.assertAlmostEqual(1000 / len(ts), 2.0, delta=0.1)


class Rate50HzPing(unittest.TestCase):
    def test_bridge_ping_interval_is_20ms(self):
        self.assertAlmostEqual(serial_bridge.PING_INTERVAL, 0.02)
        self.assertAlmostEqual(1 / serial_bridge.PING_INTERVAL, 50.0)

    def test_reader_sends_ping_command_format(self):
        self.assertIn("PING;", read(os.path.join(HERE, "..", "encoder_reader.py")))

    def test_browser_ping_interval_is_20ms(self):
        html = read(INDEX_HTML)
        self.assertEqual(int(re.search(r"WS_PING_MS\s*=\s*(\d+)", html).group(1)), 20)

    def test_board_answers_ping_with_pong_before_data(self):
        b = FakeBoard()
        b.write(b"PING;123\n")
        for _ in range(4):
            b.advance(1)
        out = b.read(b.in_waiting).decode()
        self.assertIn("PONG;123;", out)
        self.assertLess(out.index("PONG;123;"), out.index("DATA;") if "DATA;" in out else len(out))


class Rate20HzCloud(unittest.TestCase):
    def test_browser_upload_interval_is_50ms(self):
        html = read(INDEX_HTML)
        ms = int(re.search(r"WS_SEND_MS\s*=\s*(\d+)", html).group(1))
        self.assertEqual(ms, 50)
        self.assertAlmostEqual(1000 / ms, 20.0)

    def test_upload_is_latest_wins_and_skips_while_busy(self):
        """ไม่ส่งซ้อน (ws.sending) และส่งเฉพาะเมื่อมีข้อมูลใหม่ (ws.dirty) -> ไม่เกิน 20 Hz แม้ DATA มา 500 Hz"""
        body = read(INDEX_HTML)
        fn = body[body.index("async function wsSend()"):]
        fn = fn[:fn.index("function wsPing")]
        self.assertIn("ws.sending || !ws.dirty", fn)
        self.assertIn("ws.dirty = false", fn)


class Hierarchy(unittest.TestCase):
    def test_rates_strictly_decrease_from_hand_to_cloud(self):
        html = read(INDEX_HTML)
        ping_hz = 1000 / int(re.search(r"WS_PING_MS\s*=\s*(\d+)", html).group(1))
        cloud_hz = 1000 / int(re.search(r"WS_SEND_MS\s*=\s*(\d+)", html).group(1))
        data_hz = 1000 / TELEMETRY_PERIOD_MS
        force_hz = 1000 / 1
        self.assertGreater(force_hz, data_hz)
        self.assertGreater(data_hz, ping_hz)
        self.assertGreater(ping_hz, cloud_hz)
        self.assertEqual((force_hz, data_hz, ping_hz, cloud_hz), (1000, 500, 50, 20))


if __name__ == "__main__":
    unittest.main()
