"""Serial bridge: รับสตรีมจาก STM32 (low-level firmware, 2,000,000 baud) ด้วย EncoderStreamReader แบบ non-blocking

แต่ละบรรทัดจากบอร์ด:  DATA;ts;enc1;enc2;enc3;force_mN;voltage_mV;dac_raw;duty_x10;pwm_raw  (schema firmware_data)
รูปแบบเดิม 'timestamp;enc1;enc2;enc3' ยังแกะได้ด้วย parse_telemetry_line()
ค่าเริ่มต้นไม่ส่งแรงดัน Trig3 กลับบอร์ด (firmware คำนวณแรงเอง) เว้นแต่ตั้ง env HAPTIC_SEND_V=1
"""
import os
import time
from typing import Optional

import requests

from encoder_reader import BAUD_RATE, EncoderStreamReader, env_flag
from protocol_sdk.client import ProtocolClient
from tissue_model import TissueResistanceModel

try:
    import serial  # pyserial
except ImportError:  # ยังไม่ได้ติดตั้ง pyserial: ยังใช้ parse_telemetry_line() ได้ แต่ run_bridge() จะแจ้งให้ติดตั้ง
    serial = None

SERIAL_PORT = 'COM3'   # ปรับเปลี่ยนตามพอร์ตที่ต่อกับ STM32
API_URL = os.environ.get("API_URL", "http://127.0.0.1:8000").rstrip("/")  # FastAPI backend (ตั้ง API_URL=https://ชื่อ.onrender.com เพื่อชี้ไปเว็บจริง)
PRINT_EVERY = 10        # สตรีมเร็ว: แสดงผลทุกๆ N ตัวอย่าง กันหน้าจอกวาดช้าจนอ่านไม่ทัน
SEND_V = env_flag("HAPTIC_SEND_V")  # ส่ง Trig3 (แรงดัน V) กลับบอร์ด: ค่าเริ่มต้นปิด
PING_INTERVAL = 0.02    # วินาที (50 Hz) ใช้วัด RTT; ตั้งเป็น None เพื่อปิด
POLL_IDLE_SLEEP = 0.001 # หน่วงสั้นๆ เมื่อรอบนั้นไม่มีข้อมูล (reader เป็น non-blocking)
SYNC_ENCODER_CONFIG = True  # ใช้ config เอนโค้ดเดอร์จากหน้า Settings (ผ่าน API) และซิงก์ต่อเนื่องระหว่างรัน
CONFIG_SYNC_INTERVAL = 1.0  # วินาที
LEGACY_PREFIX = "$TRIG2"  # ถ้าเฟิร์มแวร์ยังใส่คำนำหน้านี้มา จะตัดทิ้งก่อนแกะ (ไม่ใส่ก็ได้)

client = ProtocolClient(base_url=API_URL)


def make_model() -> TissueResistanceModel:
    """สร้างโมเดลที่ใช้ client ตัวเดียวกับบริดจ์ (แชร์ API_URL และ Schema cache)"""
    model = TissueResistanceModel(api_url=API_URL)
    model.client = client
    return model


def parse_telemetry_line(line: str) -> Optional[dict]:
    """แกะ 1 บรรทัด -> {"timestamp","enc1","enc2","enc3"} (+ force_mN ฯลฯ ถ้าเป็น DATA)

    รับ 'DATA;...' 10 ฟิลด์ (firmware_data) และรูปแบบเดิม 'ts;e1;e2;e3' (trig_protocol_2)
    คืน None ถ้าว่าง/ไม่ครบ/ไม่ใช่จำนวนเต็ม (บรรทัดแรกหลังเปิดพอร์ตมักขาดครึ่งๆ กลางๆ)
    """
    line = line.strip()
    if line.startswith(LEGACY_PREFIX):
        line = line[len(LEGACY_PREFIX):].lstrip(", ")
    if not line:
        return None
    pid = "firmware_data" if line.startswith("DATA;") else "trig_protocol_2"
    try:
        return client.parse_message(pid, line)
    except ValueError:
        return None


def run_bridge(max_samples: Optional[int] = None):
    """อ่านสตรีมต่อเนื่องจนกด Ctrl+C (หรือครบ max_samples DATA ถ้าระบุ — ใช้ในเทสต์)"""
    if serial is None:
        print("ไม่พบ pyserial — ติดตั้งด้วย: python -m pip install pyserial")
        return

    # ดึง Schema ล่วงหน้า: ถ้า API ยังไม่รันหรือไม่มี schema จะบอกชัดเจน ไม่ใช่ข้ามทุกบรรทัดเงียบๆ
    try:
        client.get_schema("trig_protocol_2")
    except (ValueError, requests.RequestException) as e:
        print(f"ดึง Schema trig_protocol_2 จาก {API_URL} ไม่ได้ (เปิด FastAPI ก่อนหรือยัง?): {e}")
        return

    model = make_model()
    if SYNC_ENCODER_CONFIG:
        try:
            model.apply_encoder_config_from_api()
            print("[Bridge] ใช้ config เอนโค้ดเดอร์จากหน้า Settings (ซิงก์ต่อเนื่อง)")
        except (requests.RequestException, KeyError, ValueError) as e:
            print(f"[Bridge] ดึง config เอนโค้ดเดอร์ไม่ได้ ใช้ค่าตั้งต้นของโมเดลไปก่อน: {e}")
        model.start_encoder_config_sync(CONFIG_SYNC_INTERVAL)

    reader = EncoderStreamReader(port=SERIAL_PORT, baud_rate=BAUD_RATE)
    received = 0
    skipped = 0
    model_errors = 0
    rtt_ms = None
    next_ping = 0.0
    try:
        if not reader.connect():
            print(f"Serial Error: เปิด {SERIAL_PORT} ไม่ได้")
            return
        print(f"Connected to STM32 on {SERIAL_PORT} at {BAUD_RATE} baud")

        while True:
            if PING_INTERVAL is not None and time.perf_counter() >= next_ping:
                reader.queue_ping()
                next_ping = time.perf_counter() + PING_INTERVAL

            packets = reader.poll()
            if not packets:
                time.sleep(POLL_IDLE_SLEEP)
                continue

            for kind, payload in packets:
                if kind == "PONG":
                    rtt_ms = (time.perf_counter_ns() // 1000 - payload[0]) / 1000.0
                    continue
                if kind == "RAW_OTHER":
                    skipped += 1
                    if skipped <= 5 or skipped % 100 == 0:
                        print(f"[Bridge] ข้ามบรรทัดที่รูปแบบไม่ถูกต้อง (รวม {skipped}): {payload!r}")
                    continue

                ts, e1, e2, e3 = payload[:4]
                received += 1
                command = None
                try:
                    command = model.process_encoder(ts, e1, e2, e3)
                except (ValueError, KeyError, ArithmeticError) as e:
                    model_errors += 1
                    if model_errors <= 5 or model_errors % 100 == 0:
                        print(f"[Bridge] โมเดลประมวลผลตัวอย่างไม่ได้ (รวม {model_errors}): {e!r}")
                if command is not None and SEND_V:
                    reader.queue_command(str(command))  # Trig Protocol 3: V (0-3.3 V) — ปิดเป็นค่าเริ่มต้น

                if received % PRINT_EVERY == 1:
                    print(f"Encoder Telemetry Received: {payload} rtt_ms={rtt_ms} -> {command}")
                if max_samples is not None and received >= max_samples:
                    return

    except serial.SerialException as e:
        print(f"Serial Error: {e}")
    except KeyboardInterrupt:
        print("Bridge stopped by user.")
    finally:
        model.stop_encoder_config_sync()
        try:
            reader.flush_tx()  # ส่งคำสั่งที่ค้างคิวก่อนปิด
        except Exception:
            pass               # พอร์ตหลุดไปแล้ว: ปิดต่อให้จบ
        try:
            reader.close()
        except Exception:
            pass


if __name__ == "__main__":
    run_bridge()
