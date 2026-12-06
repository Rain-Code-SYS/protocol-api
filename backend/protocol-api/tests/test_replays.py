"""ทดสอบ /replays: บันทึก/อ่าน/ลบ replay ต่อบัญชี, ตรวจรูปแบบ, จำกัดขนาด/จำนวน, และ /attempts เก็บ case + replay_id"""
import os
import tempfile
import unittest
from unittest import mock

from auth_service import AuthService
from db import Database
from test_auth import ATTEMPT, _api_available


def replay(n=3, **kw):
    d = {"v": 1, "kind": "needle-replay", "gain": 1.5, "startedAt": 1794462335516, "procedure": "Thoracentesis", "difficulty": "Medium",
         "target": {"S": [0, 0, 0], "N": [0, 0, 1], "site": True, "side": "R"},
         "case": {"kind": "effusion", "side": "R", "collapsePct": 40, "recedeMm": 9.6},
         "result": {"score": 80, "result": "success", "angle": 90, "depth_mm": 30.0, "issues": []},
         "frames": [[i * 50, 0.0, 90.0, float(i)] for i in range(n)]}
    d.update(kw)
    return d


@unittest.skipUnless(_api_available(), "ต้องติดตั้ง fastapi, httpx และ pydantic>=2 เพื่อทดสอบ API")
class ReplayApiTests(unittest.TestCase):
    def setUp(self):
        import main
        from fastapi.testclient import TestClient

        self.main = main
        self.tmp = tempfile.TemporaryDirectory()
        self.database = Database("", sqlite_path=os.path.join(self.tmp.name, "app.db"))
        self.patches = [mock.patch.object(main, "database", self.database), mock.patch.object(main, "auth", AuthService(self.database))]
        for p in self.patches:
            p.start()
        self.http = TestClient(main.app)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.database.close()
        self.tmp.cleanup()

    def signup(self, name):
        r = self.http.post("/auth/register", json={"email": f"{name}@example.com", "username": name, "password": "secret1"})
        self.assertEqual(r.status_code, 200)
        return {"Authorization": "Bearer " + r.json()["token"]}

    def test_requires_login(self):
        self.assertEqual(self.http.post("/replays", json={"data": replay()}).status_code, 401)
        self.assertEqual(self.http.get("/replays").status_code, 401)
        self.assertEqual(self.http.get("/replays/1").status_code, 401)

    def test_round_trip_and_list_meta(self):
        h = self.signup("alice")
        r = self.http.post("/replays", json={"data": replay(5)}, headers=h)
        self.assertEqual(r.status_code, 200)
        rid = r.json()["id"]
        got = self.http.get(f"/replays/{rid}", headers=h).json()
        self.assertEqual(got["frames"], replay(5)["frames"])
        self.assertEqual(got["case"]["side"], "R")
        lst = self.http.get("/replays", headers=h).json()
        self.assertEqual(len(lst), 1)
        self.assertEqual((lst[0]["id"], lst[0]["score"], lst[0]["durationMs"]), (rid, 80, 200))
        self.assertNotIn("frames", lst[0])           # รายการไม่แนบเฟรม (เบา)

    def test_each_user_only_sees_own(self):
        a, b = self.signup("alice"), self.signup("bob")
        rid = self.http.post("/replays", json={"data": replay()}, headers=a).json()["id"]
        self.assertEqual(self.http.get(f"/replays/{rid}", headers=b).status_code, 404)
        self.assertEqual(self.http.get("/replays", headers=b).json(), [])
        self.http.delete(f"/replays/{rid}", headers=b)           # ลบของคนอื่นไม่ได้
        self.assertEqual(self.http.get(f"/replays/{rid}", headers=a).status_code, 200)
        self.http.delete(f"/replays/{rid}", headers=a)
        self.assertEqual(self.http.get(f"/replays/{rid}", headers=a).status_code, 404)

    def test_rejects_malformed(self):
        h = self.signup("alice")
        bad = [replay(kind="x"), replay(v=2), replay(frames=[]), replay(frames=[[0, 0, 0]]), replay(frames=[[0, "a", 0, 0]]),
               replay(frames=[[100, 0, 0, 0], [50, 0, 0, 0]]), replay(frames=[[0, float("nan"), 0, 0]]), replay(frames=[[True, 0, 0, 0]])]
        for d in bad:
            try:
                code = self.http.post("/replays", json={"data": d}, headers=h).status_code
            except ValueError:                      # NaN ส่งเป็น JSON ไม่ได้ = ไม่ถึงเซิร์ฟเวอร์
                continue
            self.assertEqual(code, 422, d)
        self.assertEqual(self.http.post("/replays", json={"data": "x"}, headers=h).status_code, 422)

    def test_size_and_frame_limits(self):
        h = self.signup("alice")
        self.assertEqual(self.http.post("/replays", json={"data": replay(self.main.REPLAY_MAX_FRAMES + 1)}, headers=h).status_code, 422)
        with mock.patch.object(self.main, "REPLAY_MAX_BYTES", 200):
            self.assertEqual(self.http.post("/replays", json={"data": replay(50)}, headers=h).status_code, 413)

    def test_keeps_only_latest_per_user(self):
        a, b = self.signup("alice"), self.signup("bob")
        self.http.post("/replays", json={"data": replay()}, headers=b)
        with mock.patch.object(self.main, "REPLAY_KEEP", 3):
            ids = [self.http.post("/replays", json={"data": replay()}, headers=a).json()["id"] for _ in range(5)]
        self.assertEqual([x["id"] for x in self.http.get("/replays", headers=a).json()], ids[-3:])
        self.assertEqual(len(self.http.get("/replays", headers=b).json()), 1)   # ไม่ลบของคนอื่น

    def test_attempt_keeps_case_and_replay_id(self):
        h = self.signup("alice")
        case = {"kind": "pneumothorax", "side": "L", "collapsePct": 55, "recedeMm": 13.2}
        self.http.post("/attempts", json={**ATTEMPT, "case": case, "replay_id": 7}, headers=h)
        self.http.post("/attempts", json=ATTEMPT, headers=h)         # รอบเก่าที่ไม่มีฟิลด์ใหม่ยังบันทึกได้
        rows = self.http.get("/attempts", headers=h).json()
        self.assertEqual((rows[0]["case"], rows[0]["replay_id"]), (case, 7))
        self.assertEqual((rows[1]["case"], rows[1]["replay_id"]), (None, None))
