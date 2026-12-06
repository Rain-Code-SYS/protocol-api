"""ค่าฮาร์ดแวร์ของเอนโค้ดเดอร์ถูกล็อกตาม DEFAULT_CONFIG (หน้า Settings ไม่ให้แก้): encoder_id / cpr / home_val / invert"""
import json
import os
import tempfile
import time
import unittest

import encoder_service
from encoder_service import DEFAULT_CONFIG, EncoderService, normalize_config


class LockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "c.json")

    def test_product_defaults(self):
        self.assertTrue(encoder_service.HARDWARE_LOCKED)
        got = {j: (c["encoder_id"], c["cpr"], c["home_val"], c["invert"]) for j, c in DEFAULT_CONFIG.items()}
        self.assertEqual(got, {"Joint_YAW": ("Enc_3", 1600, 0.0, False), "Joint_PITCH": ("Enc_2", 1600, 63.5, True),
                               "Linear_INS": ("Enc_1", 2400, -10.0, False)})

    def test_stored_config_cannot_override_locked_fields_but_keeps_offset(self):
        stored = {j: dict(c) for j, c in DEFAULT_CONFIG.items()}
        stored["Joint_PITCH"].update(cpr=999, home_val=12.0, invert=False, offset=77)
        stored["Joint_YAW"].update(encoder_id="Enc_1")
        cfg, _, _ = normalize_config(stored)
        self.assertEqual((cfg["Joint_PITCH"]["cpr"], cfg["Joint_PITCH"]["home_val"], cfg["Joint_PITCH"]["invert"]), (1600, 63.5, True))
        self.assertEqual(cfg["Joint_PITCH"]["offset"], 77)
        self.assertEqual(cfg["Joint_YAW"]["encoder_id"], "Enc_3")

    def test_set_config_ignores_locked_fields_and_does_not_require_rezero(self):
        svc = EncoderService(self.path)
        svc.needs_rezero = False
        out = svc.set_config({"Joint_PITCH": {"cpr": 1234, "home_val": 5.0, "invert": False, "encoder_id": "Enc_1", "offset": 41}})
        self.assertEqual((out["Joint_PITCH"]["cpr"], out["Joint_PITCH"]["home_val"], out["Joint_PITCH"]["invert"],
                          out["Joint_PITCH"]["encoder_id"]), (1600, 63.5, True, "Enc_2"))
        self.assertEqual(out["Joint_PITCH"]["offset"], 41)           # offset (Set Zero) ยังตั้งได้
        self.assertFalse(svc.needs_rezero)
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["Joint_PITCH"]["cpr"], 1600)

    def test_zero_uses_locked_home_and_does_not_persist_ad_hoc_home(self):
        svc = EncoderService(self.path)
        svc._connected, svc.last_rx = True, time.monotonic()
        svc.raw.update(Enc_1=0, Enc_2=-100, Enc_3=0)
        r = svc.zero("Joint_PITCH")
        self.assertEqual(r["home_val"], 63.5)
        svc.zero("Joint_PITCH", home_val=10.0)                        # ระบุเองได้ครั้งเดียวผ่าน API แต่ไม่เปลี่ยนค่าที่ล็อก
        self.assertEqual(svc.config["Joint_PITCH"]["home_val"], 63.5)


if __name__ == "__main__":
    unittest.main()
