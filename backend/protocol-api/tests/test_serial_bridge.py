"""ทดสอบ serial_bridge.py กับสตรีมแบบ Trig Protocol 2 (timestamp;enc1;enc2;enc3) โดยไม่ต้องมีพอร์ตจริง"""
import unittest
from unittest import mock

from tests.helpers import offline_client

import encoder_reader
import serial_bridge


class FakePort:
    """พอร์ตจำลองแบบ non-blocking: คืนไบต์ทีละก้อนต่อ in_waiting; หมดข้อมูลแล้ว -> KeyboardInterrupt"""

    def __init__(self, chunks, sink):
        self.chunks = list(chunks)
        self.cur = b""
        self.is_open = True
        self.reset_called = False
        self.written = sink

    @property
    def in_waiting(self):
        if not self.cur:
            if not self.chunks:
                raise KeyboardInterrupt
            self.cur = self.chunks.pop(0)
        return len(self.cur)

    def read(self, n):
        out, self.cur = self.cur[:n], self.cur[n:]
        return out

    def write(self, data):
        self.written.append(data)

    def flush(self):
        pass

    def reset_input_buffer(self):
        self.reset_called = True

    def reset_output_buffer(self):
        pass

    def close(self):
        self.is_open = False


class FakeSerialModule:
    class SerialException(Exception):
        pass

    def __init__(self, chunks, fail_open=False):
        self._chunks = list(chunks)
        self._fail_open = fail_open
        self.instance = None
        self.written = []

    def Serial(self, port=None, baudrate=None, timeout=None, write_timeout=None):
        if self._fail_open:
            raise self.SerialException("could not open port")
        self.instance = FakePort(self._chunks, self.written)
        self.port, self.baud, self.timeout = port, baudrate, timeout
        return self.instance


def data(ts, e1=0, e2=0, e3=0, force=0):
    return f"DATA;{ts};{e1};{e2};{e3};{force};0;0;0;0\n".encode()


class ParseLineTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(serial_bridge, "client", offline_client())
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_valid_line(self):
        self.assertEqual(
            serial_bridge.parse_telemetry_line("15230;1024;-512;3071\r\n"),
            {"timestamp": 15230, "enc1": 1024, "enc2": -512, "enc3": 3071},
        )

    def test_legacy_prefix_is_stripped(self):
        self.assertEqual(
            serial_bridge.parse_telemetry_line("$TRIG2, 1;2;3;4")["enc3"], 4
        )

    def test_data_line(self):
        self.assertEqual(
            serial_bridge.parse_telemetry_line("DATA;15230;1024;-512;3071;1500;825;1024;250;2125\r\n"),
            {"timestamp": 15230, "enc1": 1024, "enc2": -512, "enc3": 3071, "force_mN": 1500,
             "voltage_mV": 825, "dac_raw": 1024, "duty_x10": 250, "pwm_raw": 2125},
        )

    def test_bad_lines_return_none(self):
        for bad in ("", "   ", "1;2;3", "1;2;3;4;5", "a;b;c;d", "1;2;3;4.5", "0.0;15.0;10.0;1", "DATA;1;2;3", "DATA;1;2;3;4;5;6;7;8;x", "PONG;1;2"):
            with self.subTest(line=bad):
                self.assertIsNone(serial_bridge.parse_telemetry_line(bad))


class RunBridgeTests(unittest.TestCase):
    def setUp(self):
        for p in (
            mock.patch.object(serial_bridge, "client", offline_client()),
            mock.patch.object(serial_bridge.time, "sleep"),
            mock.patch.object(serial_bridge, "SYNC_ENCODER_CONFIG", False),
            mock.patch.object(serial_bridge, "PING_INTERVAL", None),
        ):
            p.start()
            self.addCleanup(p.stop)

    def run_with(self, chunks, fail_open=False, **kw):
        # ก้อนแรกคือ 'ท่อนท้ายของบรรทัดที่ขาด' ซึ่ง reader ทิ้งหลังเปิดพอร์ต
        fake = FakeSerialModule([b"9;9\n"] + list(chunks), fail_open=fail_open)
        with mock.patch.object(serial_bridge, "serial", fake), \
             mock.patch.object(encoder_reader, "serial", fake), mock.patch("builtins.print") as pr:
            serial_bridge.run_bridge(**kw)
        return fake, [str(c.args[0]) for c in pr.call_args_list]

    def test_baud_is_2000000_and_port_settings(self):
        self.assertEqual(serial_bridge.BAUD_RATE, 2000000)
        fake, _ = self.run_with([data(1)], max_samples=1)
        self.assertEqual((fake.port, fake.baud, fake.timeout), (serial_bridge.SERIAL_PORT, 2000000, 0))
        self.assertTrue(fake.instance.reset_called)
        self.assertFalse(fake.instance.is_open)  # ปิดพอร์ตเสมอ

    def test_garbage_does_not_crash_and_valid_lines_are_received(self):
        chunks = [b"\xff\xfe junk\n12;5\n\n", data(100, 1, 2, 3), data(101, 4, 5, 6)]
        _, out = self.run_with(chunks, max_samples=2)
        self.assertEqual(sum("Encoder Telemetry Received" in o for o in out), 1)  # PRINT_EVERY = 10
        self.assertTrue(any("ข้ามบรรทัด" in o for o in out))

    def test_keyboard_interrupt_is_handled(self):
        _, out = self.run_with([data(1)])
        self.assertIn("Bridge stopped by user.", out)

    def test_serial_open_failure_reported(self):
        _, out = self.run_with([], fail_open=True)
        self.assertTrue(any("Serial Error" in o for o in out))

    def test_missing_pyserial_gives_install_hint(self):
        with mock.patch.object(serial_bridge, "serial", None), mock.patch("builtins.print") as pr:
            serial_bridge.run_bridge()
        self.assertIn("pyserial", str(pr.call_args.args[0]))

    def test_api_down_is_reported_not_swallowed(self):
        import requests
        from protocol_sdk.client import ProtocolClient

        down = ProtocolClient()  # cache ว่าง -> ต้องยิง HTTP
        with mock.patch.object(serial_bridge, "client", down), \
             mock.patch("protocol_sdk.client.requests.get", side_effect=requests.ConnectionError("down")), \
             mock.patch.object(serial_bridge, "serial", FakeSerialModule([data(1)])), \
             mock.patch("builtins.print") as pr:
            serial_bridge.run_bridge()
        self.assertTrue(any("ดึง Schema" in str(c.args[0]) for c in pr.call_args_list))

    def test_voltage_not_sent_by_default(self):
        self.assertFalse(serial_bridge.SEND_V)
        fake, _ = self.run_with([data(100), data(110)], max_samples=2)
        self.assertEqual(fake.written, [])

    def test_voltage_sent_when_enabled(self):
        model_cls = serial_bridge.TissueResistanceModel
        with mock.patch.object(serial_bridge, "SEND_V", True), \
             mock.patch.object(model_cls, "process_encoder", return_value="1.65"):
            fake, _ = self.run_with([data(100) + data(110)], max_samples=1)
        # latest-wins: 1 DATA ต่อ poll -> 1 คำสั่ง
        self.assertEqual(fake.written, [b"1.65\n"])

    def test_none_command_is_not_written(self):
        model_cls = serial_bridge.TissueResistanceModel
        with mock.patch.object(serial_bridge, "SEND_V", True), \
             mock.patch.object(model_cls, "process_encoder", return_value=None):
            fake, _ = self.run_with([data(100)], max_samples=1)
        self.assertEqual(fake.written, [])

    def test_model_gets_encoder_values_from_data(self):
        model_cls = serial_bridge.TissueResistanceModel
        with mock.patch.object(model_cls, "process_encoder", return_value="1.5") as pe:
            self.run_with([data(100, 7, -8, 9)], max_samples=1)
        pe.assert_called_once_with(100, 7, -8, 9)

    def test_model_error_does_not_stop_bridge(self):
        model_cls = serial_bridge.TissueResistanceModel
        with mock.patch.object(model_cls, "process_encoder", side_effect=[ValueError("bad"), "1.5"]) as pe, \
             mock.patch.object(serial_bridge, "SEND_V", True):
            fake, out = self.run_with([data(100), data(110)], max_samples=2)
        self.assertEqual(pe.call_count, 2)
        self.assertEqual(fake.written, [b"1.5\n"])
        self.assertTrue(any("โมเดลประมวลผล" in o for o in out))

    def test_ping_is_sent_and_pong_gives_rtt(self):
        with mock.patch.object(serial_bridge, "PING_INTERVAL", 0.0):
            fake, _ = self.run_with([data(1), data(2)], max_samples=2)
        self.assertTrue(fake.written)
        self.assertTrue(all(w.startswith(b"PING;") and w.endswith(b"\n") for w in fake.written))

    def test_config_sync_starts_and_stops_when_enabled(self):
        model_cls = serial_bridge.TissueResistanceModel
        with mock.patch.object(serial_bridge, "SYNC_ENCODER_CONFIG", True), \
             mock.patch.object(model_cls, "apply_encoder_config_from_api") as apply_cfg, \
             mock.patch.object(model_cls, "start_encoder_config_sync") as start, \
             mock.patch.object(model_cls, "stop_encoder_config_sync") as stop:
            self.run_with([data(1)], max_samples=1)
        apply_cfg.assert_called_once()
        start.assert_called_once()
        stop.assert_called_once()

    def test_config_fetch_failure_falls_back_to_defaults(self):
        import requests
        model_cls = serial_bridge.TissueResistanceModel
        with mock.patch.object(serial_bridge, "SYNC_ENCODER_CONFIG", True), \
             mock.patch.object(model_cls, "apply_encoder_config_from_api", side_effect=requests.ConnectionError("down")), \
             mock.patch.object(model_cls, "start_encoder_config_sync"), \
             mock.patch.object(model_cls, "stop_encoder_config_sync"):
            _, out = self.run_with([data(100)], max_samples=1)
        self.assertTrue(any("ค่าตั้งต้น" in o for o in out))


if __name__ == "__main__":
    unittest.main()
