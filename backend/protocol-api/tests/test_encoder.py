"""ทดสอบ Trig Protocol 2 แบบใหม่ (timestamp;enc1;enc2;enc3), EncoderStreamReader และการแปลง counts → มุมในโมเดล"""
import math
import types
import unittest
from unittest import mock

import encoder_reader
from encoder_reader import EncoderStreamReader
from tests.helpers import offline_client
from tests.telemetry_utils import (HI_RES_CPR, expected_voltage, high_resolution, make_line,
                                   slider_counts_for_depth)
from tissue_model import AxisCalibration, TissueResistanceModel

MM = 0.001


def make_model():
    model = TissueResistanceModel()
    model.client = offline_client()
    model.send_v = True   # process_encoder คืน V เฉพาะเมื่อเปิด
    return high_resolution(model)


class Protocol2SchemaTests(unittest.TestCase):
    def setUp(self):
        self.client = offline_client()

    def test_schema_layout(self):
        schema = self.client.get_schema("trig_protocol_2")
        self.assertEqual(schema["format_type"], "delimited")
        self.assertEqual(schema["delimiter"], ";")
        self.assertEqual([f["name"] for f in schema["fields"]], ["timestamp", "enc1", "enc2", "enc3"])
        self.assertTrue(all(f["data_type"] == "int" for f in schema["fields"]))

    def test_parse_valid_and_negative_counts(self):
        self.assertEqual(
            self.client.parse_message("trig_protocol_2", "15230;1024;-512;3071"),
            {"timestamp": 15230, "enc1": 1024, "enc2": -512, "enc3": 3071},
        )

    def test_wrong_field_count_rejected(self):
        for bad in ("1;2;3", "1;2;3;4;5", ""):
            with self.subTest(line=bad):
                with self.assertRaises(ValueError):
                    self.client.parse_message("trig_protocol_2", bad)

    def test_non_integer_rejected(self):
        for bad in ("1000;1.5;0;0", "abc;0;0;0", "1000;0;0;x"):
            with self.subTest(line=bad):
                with self.assertRaises(ValueError):
                    self.client.parse_message("trig_protocol_2", bad)

    def test_old_float_format_rejected(self):
        with self.assertRaises(ValueError):
            self.client.parse_message("trig_protocol_2", "0.0;15.0;10.0;1")


DATA_LINE = "DATA;15230;1024;-512;3071;1500;825;1024;250;2125"
DATA_TUPLE = (15230, 1024, -512, 3071, 1.5, 0.825, 1024, 25.0, 2125)


class ReaderParseLineTests(unittest.TestCase):
    def test_valid_legacy_lines(self):
        for line, expected in [
            ("15230;1024;-512;3071", (15230, 1024, -512, 3071)),
            ("15230;1024;-512;3071\r\n", (15230, 1024, -512, 3071)),
            ("  0;0;0;0  ", (0, 0, 0, 0)),
            ("1368950;-24;194;1321;0;0;0", (1368950, -24, 194, 1321)),  # ฟิลด์ต่อท้ายถูกข้าม
            (DATA_LINE, (15230, 1024, -512, 3071)),                     # DATA 10 ฟิลด์ -> 4 ค่าแรก
        ]:
            with self.subTest(line=line):
                self.assertEqual(encoder_reader.parse_line(line), expected)
                self.assertEqual(EncoderStreamReader.parse_line(line), expected)

    def test_invalid_lines_return_none(self):
        for line in ("", "\n", "1;2;3", "a;b;c;d", "1;2;3;4.5", "1,2,3,4", "1;2;3;x;0;0;0",
                     "DATA;1;2;3", "DATA;1;2;3;4;5;6;7;8", "DATA;1;2;3;4;5;6;7;8;9;10", "PONG;1;2"):
            with self.subTest(line=line):
                self.assertIsNone(encoder_reader.parse_line(line))


class ParseDataPongTests(unittest.TestCase):
    def test_baud_constant(self):
        self.assertEqual(encoder_reader.BAUD_RATE, 2000000)

    def test_valid_data_scaling(self):
        d = encoder_reader.parse_data_line(DATA_LINE + "\r\n")
        self.assertEqual(d, DATA_TUPLE)
        # force mN/1000, mV/1000, duty_x10/10
        self.assertEqual(encoder_reader.parse_data_line("DATA;1;2;3;4;12000;3300;4095;1000;8499")[4:],
                         (12.0, 3.3, 4095, 100.0, 8499))

    def test_bad_data(self):
        for line in ("", "DATA", "DATA;1;2;3;4;5;6;7;8", "DATA;1;2;3;4;5;6;7;8;x", "DATA;1;2;3;4;5;6;7;8;9;0",
                     "DATA;15230;1024;-51", "garbage", "\xffDATA;1;2;3;4;5;6;7;8;9x", "1;2;3;4"):
            with self.subTest(line=line):
                self.assertIsNone(encoder_reader.parse_data_line(line))

    def test_pong(self):
        self.assertEqual(encoder_reader.parse_pong_line("PONG;123456;7890\r\n"), (123456, 7890))
        for line in ("PONG;1", "PONG;1;2;3", "PONG;a;2", "PING;1;2", ""):
            with self.subTest(line=line):
                self.assertIsNone(encoder_reader.parse_pong_line(line))


class FakeSerial:
    """พอร์ตจำลอง: feed() ใส่ไบต์ที่จะ 'มาถึง', เก็บสิ่งที่เขียนใน written"""

    def __init__(self, chunks=()):
        self.buf = bytearray()
        for c in chunks:
            self.buf.extend(c)
        self.is_open = True
        self.reset_called = 0
        self.reset_out_called = 0
        self.written = []
        self.flushed = 0

    def feed(self, data):
        self.buf.extend(data)

    @property
    def in_waiting(self):
        return len(self.buf)

    def read(self, n):
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def write(self, data):
        self.written.append(data)

    def flush(self):
        self.flushed += 1

    def reset_input_buffer(self):
        self.reset_called += 1

    def reset_output_buffer(self):
        self.reset_out_called += 1

    def close(self):
        self.is_open = False


def reader_with(fake):
    r = EncoderStreamReader()
    r.ser = fake
    return r


class ReaderSerialTests(unittest.TestCase):
    def test_default_baud_is_2000000(self):
        r = EncoderStreamReader()
        self.assertEqual((r.port, r.baud_rate), ("COM16", 2000000))

    def test_poll_without_connection(self):
        self.assertEqual(EncoderStreamReader().poll(), [])
        r = reader_with(FakeSerial())
        r.ser.is_open = False
        self.assertEqual(r.poll(), [])

    def test_latest_data_wins_and_pong_separate(self):
        r = reader_with(FakeSerial([
            b"PONG;100;200\r\n",
            b"DATA;1;1;1;1;0;0;0;0;0\r\n",
            b"DATA;2;5;6;7;2500;1650;2048;500;4250\r\n",
        ]))
        self.assertEqual(r.poll(), [
            ("PONG", (100, 200)),
            ("DATA", (2, 5, 6, 7, 2.5, 1.65, 2048, 50.0, 4250)),
        ])
        self.assertEqual(r.poll(), [])

    def test_partial_line_is_kept_until_newline(self):
        r = reader_with(FakeSerial([b"DATA;15230;1024;-512;3071;15"]))
        self.assertEqual(r.poll(), [])
        r.ser.feed(b"00;825;1024;250;2125\n")
        self.assertEqual(r.poll(), [("DATA", DATA_TUPLE)])

    def test_garbage_and_truncated_become_raw_other(self):
        r = reader_with(FakeSerial([b"hello\n", b"\n", b"DATA;1;2;3\n", b"PONG;1\n", b"PONG;a;b\n",
                                    b"DATA;3;1;2;3;1000;0;0;0;0\n"]))
        pk = r.poll()
        self.assertEqual(pk[:-1], [("RAW_OTHER", "hello"), ("RAW_OTHER", "DATA;1;2;3"),
                                   ("RAW_OTHER", "PONG;1"), ("RAW_OTHER", "PONG;a;b")])
        self.assertEqual(pk[-1], ("DATA", (3, 1, 2, 3, 1.0, 0.0, 0, 0.0, 0)))
        self.assertEqual(r.bad_lines, 4)
        self.assertEqual(r.last_raw, "DATA;3;1;2;3;1000;0;0;0;0")

    def test_xff_prefix_bytes_ignored(self):
        r = reader_with(FakeSerial([b"\xffDATA;9;1;2;3;0;0;0;0;0\n"]))
        self.assertEqual(r.poll(), [("DATA", (9, 1, 2, 3, 0.0, 0.0, 0, 0.0, 0))])

    def test_commands_are_flushed_in_order(self):
        r = reader_with(FakeSerial())
        r.queue_command("RESET_MEM")
        sent_us = r.queue_ping()
        self.assertIsInstance(sent_us, int)
        r.poll()
        self.assertEqual(r.ser.written, [b"RESET_MEM\n", f"PING;{sent_us}\n".encode()])
        self.assertEqual(r.ser.flushed, 1)
        r.poll()
        self.assertEqual(len(r.ser.written), 2)  # คิวว่างแล้ว ไม่ส่งซ้ำ

    def test_rx_buffer_is_capped_without_newline(self):
        r = reader_with(FakeSerial([b"x" * (encoder_reader.MAX_RX_BUFFER + 5000)]))
        r.poll()
        self.assertLessEqual(len(r.rx_buffer), encoder_reader.MAX_RX_BUFFER)
        r.ser.feed(b"\nDATA;1;2;3;4;5;6;7;8;9\n")
        self.assertEqual(r.poll()[-1][0], "DATA")

    def test_read_data_compat(self):
        r = reader_with(FakeSerial([b"DATA;1000;1;2;3;0;0;0;0;0\n"]))
        self.assertEqual(r.read_data(), (1000, 1, 2, 3))
        self.assertIsNone(r.read_data())

    def test_connect_success_drops_first_partial_line(self):
        fake = FakeSerial()
        mod = types.SimpleNamespace(Serial=mock.Mock(return_value=fake), SerialException=OSError)
        with mock.patch.object(encoder_reader, "serial", mod):
            r = EncoderStreamReader(port="COM7")
            self.assertTrue(r.connect())
        mod.Serial.assert_called_once_with(port="COM7", baudrate=2000000, timeout=0, write_timeout=0.05)
        self.assertEqual((fake.reset_called, fake.reset_out_called), (1, 1))
        fake.feed(b"1;1;1;1;1;1;1;1;9\nDATA;5;1;2;3;0;0;0;0;0\n")  # ท่อนท้ายของบรรทัดที่ขาด
        self.assertEqual(r.poll(), [("DATA", (5, 1, 2, 3, 0.0, 0.0, 0, 0.0, 0))])

    def test_connect_failure(self):
        mod = types.SimpleNamespace(Serial=mock.Mock(side_effect=OSError("busy")), SerialException=OSError)
        with mock.patch.object(encoder_reader, "serial", mod):
            self.assertFalse(EncoderStreamReader().connect())

    def test_connect_without_pyserial(self):
        with mock.patch.object(encoder_reader, "serial", None):
            self.assertFalse(EncoderStreamReader().connect())

    def test_close(self):
        r = reader_with(FakeSerial())
        r.close()
        self.assertFalse(r.ser.is_open)
        r.close()  # ปิดซ้ำต้องไม่ error


class MainDefaultBaudTests(unittest.TestCase):
    def test_encoder_connect_body_default_baud(self):
        import main
        self.assertEqual(main.EncoderConnectBody().baud, 2000000)


class FirmwareSchemaTests(unittest.TestCase):
    def setUp(self):
        self.client = offline_client()

    def test_data_schema_parses_with_legacy_names(self):
        d = self.client.parse_message("firmware_data", DATA_LINE)
        self.assertEqual((d["timestamp"], d["enc1"], d["enc2"], d["enc3"]), (15230, 1024, -512, 3071))
        self.assertEqual((d["force_mN"], d["voltage_mV"], d["dac_raw"], d["duty_x10"], d["pwm_raw"]),
                         (1500, 825, 1024, 250, 2125))

    def test_data_schema_rejects_wrong_tag_or_count(self):
        for bad in ("XXXX;1;2;3;4;5;6;7;8;9", "DATA;1;2;3", "1;2;3;4;5;6;7;8;9;10"):
            with self.subTest(line=bad):
                with self.assertRaises(ValueError):
                    self.client.parse_message("firmware_data", bad)

    def test_ping_pong_reset(self):
        self.assertEqual(self.client.parse_message("firmware_pong", "PONG;5;6"), {"sent_us": 5, "stm_tick_ms": 6})
        self.assertEqual(self.client.parse_message("firmware_ping", "PING;77"), {"t_us": 77})
        self.assertEqual(self.client.build_message("firmware_ping", {"t_us": 77}), "PING;77")
        self.assertEqual(self.client.parse_message("firmware_reset_mem", "RESET_MEM"), {})
        self.assertEqual(self.client.build_message("firmware_reset_mem", {}), "RESET_MEM")
        self.assertEqual(self.client.parse_message("firmware_zero_enc", "ZERO_ENC;-268"), {"counts": -268})

    def test_legacy_protocol2_unchanged(self):
        with self.assertRaises(ValueError):
            self.client.parse_message("trig_protocol_2", DATA_LINE)



class AxisCalibrationTests(unittest.TestCase):
    """AxisCalibration + การจับคู่ช่อง (สูตร theta/linear_mm ครอบคลุมใน test_tissue_model.py)"""

    def test_defaults(self):
        a = AxisCalibration("enc1")
        self.assertEqual((a.channel, a.cpr, a.offset, a.home_val, a.invert), ("enc1", 1600.0, 0, 0.0, False))   # dataclass default; the model overrides Linear to 2400

    def test_default_channel_mapping(self):
        m = TissueResistanceModel()   # linear = enc1, yaw = enc3, pitch = enc2
        j = m.joint_values(2400, -400, 200)
        self.assertAlmostEqual(j["linear_mm"], 59.72, places=2)
        self.assertAlmostEqual(j["yaw_deg"], 45.0)
        self.assertAlmostEqual(j["pitch_deg"], 90.0)

    def test_unequal_cpr_per_axis(self):
        m = TissueResistanceModel()
        m.axes["pitch"].cpr = 2000
        m.axes["yaw"].cpr = 4096
        m.axes["linear"].cpr = 3200
        j = m.joint_values(1600, -500, 1024)   # linear: ครึ่งรอบ = pi*D/2 ; yaw (enc3) 1024/4096 = 90 ; pitch (enc2) 500/2000 = 90
        self.assertAlmostEqual(j["linear_mm"], math.pi * 19.01 / 2)
        self.assertAlmostEqual(j["yaw_deg"], 90.0)
        self.assertAlmostEqual(j["pitch_deg"], 90.0)

    def test_custom_mapping(self):
        m = TissueResistanceModel()
        m.axes["linear"].channel = "enc3"
        m.axes["pitch"].channel = "enc1"
        j = m.joint_values(-400, 0, 2400)   # (pitch invert) linear (now on enc3) cpr 2400
        self.assertAlmostEqual(j["pitch_deg"], 90.0)
        self.assertAlmostEqual(j["linear_mm"], 59.72, places=2)

    def test_unknown_channel_rejected(self):
        m = TissueResistanceModel()
        m.axes["yaw"].channel = "enc9"
        with self.assertRaises(KeyError):
            m.joint_values(0, 0, 0)

    def test_helpers_roundtrip_with_linear_home(self):
        m = make_model()
        self.assertEqual(m.axes["linear"].home_val, -10.0)
        raw0 = slider_counts_for_depth(m, 0.0)
        self.assertAlmostEqual(m.joint_values(raw0, 0, 0)["linear_mm"], 0.0, delta=1e-3)
        raw5 = slider_counts_for_depth(m, 5 * MM)
        self.assertAlmostEqual(m.joint_values(raw5, 0, 0)["linear_mm"], 5.0, delta=1e-3)
        self.assertGreaterEqual(m.joint_values(raw5, 0, 0)["linear_mm"], 5.0)
        # hard stop = home_val -10 mm: raw = offset + home_counts
        self.assertAlmostEqual(m.joint_values(m.axes["linear"].offset - 402 * HI_RES_CPR // 2400, 0, 0)["linear_mm"],
                               -10.0, delta=0.004)


class ProcessEncoderTests(unittest.TestCase):
    """process_encoder: คืน V (0 – 3.3) เฉพาะเมื่อ send_v เปิด | ปล่อยแรง (touch = 0) = 0 V"""

    @staticmethod
    def volt(out):
        return float(out)

    def test_returns_none_unless_send_v_but_state_updates(self):
        m = make_model()
        m.send_v = False
        line = make_line(m, slider_counts_for_depth(m, 5 * MM), 1000)
        self.assertIsNone(m.process_telemetry(line))
        self.assertAlmostEqual(m.x_max, 5 * MM, delta=1e-6)
        self.assertGreater(m.last_step["volt"], 0.0)

    def test_process_encoder_matches_process_telemetry(self):
        a, b = make_model(), make_model()
        line = make_line(a, slider_counts_for_depth(a, 5 * MM), 1000)
        ts, e1, e2, e3 = EncoderStreamReader.parse_line(line)
        self.assertEqual(a.process_telemetry(line), b.process_encoder(ts, e1, e2, e3))

    def test_reader_tuple_can_be_unpacked(self):
        m = make_model()
        sample = EncoderStreamReader.parse_line(make_line(m, slider_counts_for_depth(m, 5 * MM), 1000))
        out = m.process_encoder(*sample)
        self.assertEqual(len(out.split(";")), 1)          # ค่าเดียว ไม่มีตัวคั่น
        self.assertTrue(0.0 <= self.volt(out) <= 3.3)

    def test_output_is_voltage_from_force(self):
        m = make_model()
        enc = EncoderStreamReader.parse_line(make_line(m, slider_counts_for_depth(m, 2 * MM), 1000))[1:]
        want = expected_voltage(m, enc, 0.0, 0.0)   # ตัวอย่างแรก v = 0 ที่ลึก 2 mm = แรงสปริงผิวหนังล้วน
        self.assertGreater(want, 0.0)
        self.assertAlmostEqual(self.volt(m.process_encoder(1000, *enc)), want, delta=0.0006)

    def test_velocity_uses_encoder_timestamps(self):
        m = make_model()
        m.process_telemetry(make_line(m, slider_counts_for_depth(m, 2 * MM), 1000))
        line = make_line(m, slider_counts_for_depth(m, 3 * MM), 1010)
        enc = EncoderStreamReader.parse_line(line)[1:]
        want = expected_voltage(m, enc, 0.1, 3 * MM)   # ลึกขึ้น 1 mm ใน 10 ms = 0.1 m/s (ไม่ขึ้นกับเวลาจริงของเครื่อง)
        self.assertAlmostEqual(self.volt(m.process_telemetry(line)), want, delta=0.01)
        self.assertAlmostEqual(m.last_step["v"], 0.1, delta=1e-3)
        slow = make_model()   # เวลาห่างขึ้น 10 เท่า -> ความเร็วน้อยลง -> แรงเสียดทานน้อยลง -> V ต่างกัน
        slow.process_telemetry(make_line(slow, slider_counts_for_depth(slow, 2 * MM), 1000))
        slow_v = self.volt(slow.process_telemetry(make_line(slow, slider_counts_for_depth(slow, 3 * MM), 1100)))
        self.assertNotAlmostEqual(slow_v, want, delta=0.01)

    def test_same_millisecond_keeps_last_velocity(self):
        m = make_model()
        m.process_telemetry(make_line(m, slider_counts_for_depth(m, 2 * MM), 1000))
        m.process_telemetry(make_line(m, slider_counts_for_depth(m, 3 * MM), 1010))
        line = make_line(m, slider_counts_for_depth(m, 3.2 * MM), 1010)
        enc = EncoderStreamReader.parse_line(line)[1:]
        want = expected_voltage(m, enc, 0.1, 3.2 * MM)   # ms เดียวกัน: ใช้ความเร็วล่าสุด (0.1 m/s)
        self.assertAlmostEqual(self.volt(m.process_telemetry(line)), want, delta=0.01)

    def test_clock_reset_restarts_velocity(self):
        m = make_model()
        m.process_telemetry(make_line(m, slider_counts_for_depth(m, 2 * MM), 5000))
        line = make_line(m, slider_counts_for_depth(m, 3 * MM), 20)   # บอร์ดรีเซ็ตนาฬิกา: v = 0
        enc = EncoderStreamReader.parse_line(line)[1:]
        want = expected_voltage(m, enc, 0.0, 3 * MM)
        self.assertAlmostEqual(self.volt(m.process_telemetry(line)), want, delta=0.01)
        self.assertEqual(m.last_step["v"], 0.0)

    def test_touch_zero_releases_to_zero_volts(self):
        m = make_model()
        line = make_line(m, slider_counts_for_depth(m, 5 * MM), 1000)
        ts, e1, e2, e3 = EncoderStreamReader.parse_line(line)
        self.assertGreater(self.volt(m.process_encoder(ts, e1, e2, e3)), 0.0)      # ค่าเริ่มต้น = ต้านแรง
        self.assertEqual(m.process_encoder(ts + 10, e1, e2, e3, touch=0), "0.0")   # ปล่อยแรง
        m.touch = 0
        self.assertEqual(m.process_encoder(ts + 20, e1, e2, e3), "0.0")

    def test_voltage_saturates_at_3v3_deep_in_tissue(self):
        m = make_model()
        m.process_telemetry(make_line(m, slider_counts_for_depth(m, 2 * MM), 1000))
        out = m.process_telemetry(make_line(m, slider_counts_for_depth(m, 3.9 * MM), 1001))   # เร็วมาก (1.9 m/s)
        self.assertEqual(self.volt(out), 3.3)

    def test_lung_zone_via_encoder_depth(self):
        m = make_model()
        with mock.patch.object(m, "_notify_lung") as notify:
            m.process_telemetry(make_line(m, slider_counts_for_depth(m, 30 * MM), 1000))
            self.assertFalse(m.lung_hit)
            m.process_telemetry(make_line(m, slider_counts_for_depth(m, 32 * MM), 1010))   # เกิน x_lung 30.5 mm (ลึกสุดที่ไปถึงได้ ~33 mm)
            self.assertTrue(m.lung_hit)
            notify.assert_called_once_with(True)

    def test_air_depth_gives_zero_volts(self):
        m = make_model()
        out = m.process_telemetry(make_line(m, slider_counts_for_depth(m, -5 * MM), 1000))   # ลอยในอากาศ
        self.assertEqual(self.volt(out), 0.0)
        self.assertLess(m.last_step["x"], 0.0)


if __name__ == "__main__":
    unittest.main()