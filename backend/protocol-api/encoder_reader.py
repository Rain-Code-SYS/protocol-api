"""อ่านสตรีมจากบอร์ด STM32 (low-level firmware) ผ่าน Serial 2,000,000 baud แบบ non-blocking

Board -> Host:  DATA;ts_ms;enc1;enc2;enc3;force_mN;voltage_mV;dac_raw;duty_x10;pwm_raw   (10 ฟิลด์)
                PONG;<sent_us>;<stm_tick_ms>                                             (3 ฟิลด์)
Host -> Board:  PING;<t_us>\\n , RESET_MEM\\n (ลงท้ายด้วย \\n)

poll() คืน list ของ packet:
  ("DATA", (ts, e1, e2, e3, force_N, volt_V, dac_raw, duty_pct, pwm_raw))  -- ตัวล่าสุดตัวเดียวต่อ poll
  ("PONG", (sent_us, stm_tick_ms))
  ("RAW_OTHER", line)

parse_line() ยังรองรับรูปแบบเดิม 'ts;e1;e2;e3' และ DATA 10 ฟิลด์ (คืน (ts,e1,e2,e3) ทั้งคู่)
"""
import os
import threading
import time
from collections import deque
from typing import Optional, Tuple

try:
    import serial  # pyserial
except ImportError:  # ยังไม่ได้ติดตั้ง pyserial: ใช้ parse_*() ได้ แต่ connect() จะแจ้งให้ติดตั้ง
    serial = None

BAUD_RATE = 2000000      # แหล่งเดียวของค่า baud (USART2 ของ firmware)
MAX_RX_BUFFER = 65536    # กัน rx_buffer โตไม่จำกัดถ้าไม่มี \n

def env_flag(name: str, default: bool = False) -> bool:
    """อ่าน env แบบ boolean (1/true/yes/on) — ใช้ร่วมกันทุกโมดูล (HAPTIC_SEND_V, FIRMWARE_ZERO_ENC)"""
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def _is_port_error(exc: BaseException) -> bool:
    """ข้อผิดพลาดของพอร์ต (สายหลุด/พอร์ตถูกปิด) ที่ต้องส่งต่อให้ผู้เรียก; ข้อมูลเพี้ยนไม่ถือ"""
    return isinstance(exc, OSError) or (serial is not None and isinstance(exc, serial.SerialException))


Sample = Tuple[int, int, int, int]
DataTuple = Tuple[int, int, int, int, float, float, int, float, int]


def parse_data_line(line: str) -> Optional[DataTuple]:
    """'DATA;ts;e1;e2;e3;force_mN;volt_mV;dac;duty_x10;pwm' -> 9-tuple (สเกลแล้ว) หรือ None"""
    parts = line.strip().split(';')
    if len(parts) != 10 or parts[0] != "DATA":
        return None
    try:
        v = [int(p) for p in parts[1:]]
    except ValueError:
        return None
    return (v[0], v[1], v[2], v[3], v[4] / 1000.0, v[5] / 1000.0, v[6], v[7] / 10.0, v[8])


def parse_pong_line(line: str) -> Optional[Tuple[int, int]]:
    """'PONG;sent_us;stm_tick_ms' -> (sent_us, stm_tick_ms) หรือ None"""
    parts = line.strip().split(';')
    if len(parts) != 3 or parts[0] != "PONG":
        return None
    try:
        return int(parts[1]), int(parts[2])
    except ValueError:
        return None


def parse_line(line: str) -> Optional[Sample]:
    """แกะ 1 บรรทัด -> (ts, e1, e2, e3)

    รับทั้ง 'ts;e1;e2;e3' (รูปแบบเดิม) และ 'DATA;...' 10 ฟิลด์
    คืน None ถ้าว่าง/ไม่ครบ/แปลงจำนวนเต็มไม่ได้ (บรรทัด PONG ก็คืน None)
    """
    line = line.strip()
    if not line:
        return None
    parts = line.split(';')
    if parts[0] == "DATA":
        d = parse_data_line(line)
        return d[:4] if d else None
    if len(parts) < 4:
        return None
    try:
        timestamp, enc1, enc2, enc3 = (int(p) for p in parts[:4])
    except ValueError:
        return None
    return timestamp, enc1, enc2, enc3


class EncoderStreamReader:
    def __init__(self, port='COM16', baud_rate=BAUD_RATE, timeout=None):
        self.port = port
        self.baud_rate = baud_rate
        self.timeout = timeout  # คงไว้เพื่อความเข้ากันได้ (พอร์ตเปิดแบบ timeout=0 เสมอ)
        self.ser = None
        self.tx_queue = deque()
        self.rx_buffer = bytearray()
        self.lock = threading.Lock()
        self.last_raw = ''      # บรรทัดดิบล่าสุด (ไว้วินิจฉัย)
        self.bad_lines = 0      # จำนวนบรรทัดที่แกะไม่ได้
        self._drop_first = False

    parse_line = staticmethod(parse_line)

    def connect(self):
        if serial is None:
            print("[EncoderReader] ไม่พบ pyserial — ติดตั้งด้วย: python -m pip install pyserial")
            return False
        try:
            self.ser = serial.Serial(port=self.port, baudrate=self.baud_rate,
                                     timeout=0, write_timeout=0.05)
            self.ser.reset_input_buffer()
            self.ser.reset_output_buffer()
            self.rx_buffer = bytearray()
            self._drop_first = True  # บรรทัดแรกหลังเปิดมักขาดครึ่ง
            print(f"[EncoderReader] Connected to {self.port} at {self.baud_rate} baud.")
            return True
        except serial.SerialException as e:
            print(f"[EncoderReader] Connection Error: {e}")
            return False

    def queue_command(self, text: str):
        """ต่อ '\\n' ให้แล้วเข้าคิวส่ง (เช่น 'RESET_MEM')"""
        with self.lock:
            self.tx_queue.append((text.rstrip("\r\n") + "\n").encode('utf-8'))

    def queue_ping(self) -> int:
        now_us = time.perf_counter_ns() // 1000
        self.queue_command(f"PING;{now_us}")
        return now_us

    def flush_tx(self):
        """ส่งคำสั่งที่ค้างในคิวออกพอร์ตแล้ว flush() (poll() เรียกให้เองทุกรอบ)"""
        if not (self.ser and self.ser.is_open):
            return
        sent_any = False
        while True:
            with self.lock:
                cmd = self.tx_queue.popleft() if self.tx_queue else None
            if cmd is None:
                break
            try:
                self.ser.write(cmd)
                sent_any = True
            except Exception as exc:
                if _is_port_error(exc):
                    raise   # สายหลุด/พอร์ตปิด: ให้ผู้เรียก (service/bridge) จัดการ
        if sent_any:
            try:
                self.ser.flush()
            except Exception as exc:
                if _is_port_error(exc):
                    raise

    def poll(self):
        if not (self.ser and self.ser.is_open):
            return []
        self.flush_tx()

        try:
            n = self.ser.in_waiting
            if n > 0:
                self.rx_buffer.extend(self.ser.read(n))
        except Exception as exc:
            if _is_port_error(exc):
                raise   # สายหลุด/พอร์ตปิด: ไม่กลืน (ข้อมูลเพี้ยนอย่างเดียวยังทนได้)
            return []

        packets = []
        latest = None
        while True:
            idx = self.rx_buffer.find(b'\n')
            if idx < 0:
                break
            line_bytes = bytes(self.rx_buffer[:idx])
            del self.rx_buffer[:idx + 1]
            if self._drop_first:
                self._drop_first = False
                continue
            line = line_bytes.decode('utf-8', errors='ignore').strip()
            if not line:
                continue
            self.last_raw = line
            parts0 = line.split(';', 1)[0]
            d = parse_data_line(line) if parts0 == "DATA" else None
            if d is not None:
                latest = d
                continue
            p = parse_pong_line(line) if parts0 == "PONG" else None
            if p is not None:
                packets.append(("PONG", p))
                continue
            self.bad_lines += 1
            packets.append(("RAW_OTHER", line))

        if len(self.rx_buffer) > MAX_RX_BUFFER:
            self.rx_buffer = bytearray(self.rx_buffer[-MAX_RX_BUFFER // 2:])
            self.bad_lines += 1
        if latest is not None:
            packets.append(("DATA", latest))
        return packets

    def read_data(self) -> Optional[Sample]:
        """เข้ากันได้กับของเดิม: poll หนึ่งรอบ แล้วคืน (ts,e1,e2,e3) ของ DATA ล่าสุด (ไม่มี = None, ไม่ block)"""
        for kind, payload in self.poll():
            if kind == "DATA":
                return payload[:4]
        return None

    def close(self):
        if self.ser and self.ser.is_open:
            self.ser.close()
            print("[EncoderReader] Serial port closed.")


if __name__ == "__main__":
    reader = EncoderStreamReader()
    if reader.connect():
        try:
            print("Listening... Ctrl+C to stop.\n")
            while True:
                for kind, payload in reader.poll():
                    print(kind, payload)
                time.sleep(0.002)
        except KeyboardInterrupt:
            print("\nStopped by user.")
        finally:
            reader.close()
