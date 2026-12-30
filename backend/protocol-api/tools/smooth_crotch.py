#!/usr/bin/env python3
"""แก้โมเดลผิวหนังของหุ่น (static/anatomy): ลบส่วนที่ยื่นออกมาของอวัยวะเพศชายและปรับพื้นผิวบริเวณนั้นให้เป็นเนินโค้งนูนเล็กน้อย
เหมือนหุ่นเสื้อผ้าทั่วไป (เป็นกลางทางเพศ) — ไม่แตะเมชอื่นเลย (ไบต์เดิมทุกชิ้น) เปลี่ยนเฉพาะตำแหน่งจุดยอดของเมช "skin" ในช่วงล่างลำตัว

รัน (จากโฟลเดอร์ protocol-api):
    python tools/smooth_crotch.py                 # แก้ static/anatomy/anatomy.bin + anatomy.json ในที่เดิม
    python tools/smooth_crotch.py --check         # ไม่เขียนไฟล์ แค่รายงานว่ายังมีส่วนยื่นเหลือไหม (คืน exit 1 ถ้ายังมี)
    python tools/smooth_crotch.py --preview DIR   # เขียนภาพตรวจสอบก่อน/หลังลง DIR (ต้องมี matplotlib)

ทำซ้ำได้อย่างปลอดภัย (ใส่เครื่องหมาย "mods" ใน anatomy.json แล้วข้ามถ้าเคยแก้แล้ว ใช้ --force เพื่อแก้ซ้ำ) | ครอบคลุมส่วนที่ยื่นและรอยพับขาหนีบสองข้างด้านบนของเนิน | ถ้าสร้างโมเดลใหม่ด้วย tools/build_anatomy.py ต้องรันสคริปต์นี้ต่อท้ายอีกครั้ง
พิกัด = พิกัดผู้ป่วยของซิม (เมตร): x = หน้า(+), y = ซ้ายของผู้ป่วย, z = บน(+)
"""
import argparse
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from anatomy_io import load_anatomy  # noqa: E402

# กล่องบริเวณที่ยื่นออกมา (เมตร): จุดยอดนอกกล่องนี้คือผิวปกติ ใช้เป็นเงื่อนไขขอบของผิวเป้าหมาย
M_Y = 0.075                    # ครึ่งความกว้าง: ครอบส่วนที่ยื่น (~0.03) และรอยพับขาหนีบสองข้าง (~0.07)
M_Z_LO, M_Z_HI = -0.420, -0.268
# หน้าต่างที่ปรับจุดยอด (กว้างกว่ากล่อง เพื่อให้ขอบต่อเนื่อง) | จุดที่ต่ำกว่าผิวเป้าหมายไม่เกิน SINK_MAX ถูกยกขึ้นมาที่ผิวด้วย (ขอบ/ร่องรอบฐานเดิม)
Y_HALF = 0.095
Z_LO, Z_HI = -0.445, -0.245
SINK_MAX = 0.045                # ยกจุดที่ต่ำกว่าผิวเป้าหมายไม่เกิน 45 มม. ขึ้นมาที่ผิว (รอยพับ/ร่องเดิมที่ลึกเข้าไป) ลึกกว่านั้นคือด้านในลำตัว
GRID = 0.0025                  # ขนาดช่องตารางของผิวเป้าหมาย
BULGE_MM = 4.0                 # ความนูนเพิ่มกลางเนิน (มม.) ให้อูมขึ้นเล็กน้อย
BULGE_Z, BULGE_SZ, BULGE_SY = -0.368, 0.030, 0.022


def _smoothstep(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _in_box(y, z):
    return (np.abs(y) < M_Y) & (z > M_Z_LO) & (z < M_Z_HI)


def build_target(v):
    """สร้างผิวเป้าหมาย h(y, z) จากผิวหน้าปกติรอบกล่อง: ข้อมูล = จุดยอดด้านหน้านอกกล่อง, ภายในกล่องแก้สมการลาปลาซ (ผิวเรียบเนียน ต่อเนื่องกับขอบ)
    แล้วบวกเนินเล็กน้อยกลางกล่อง คืนฟังก์ชัน (y, z) -> x"""
    from scipy.interpolate import RegularGridInterpolator, griddata
    ys = np.arange(-0.075, 0.075 + 1e-9, GRID)
    zs = np.arange(-0.47, -0.23 + 1e-9, GRID)
    YY, ZZ = np.meshgrid(ys, zs)
    front = (v[:, 0] > 0.04) & (np.abs(v[:, 1]) < 0.085) & (v[:, 2] > -0.49) & (v[:, 2] < -0.21) & ~_in_box(v[:, 1], v[:, 2])
    pts, val = v[front][:, [1, 2]], v[front, 0]
    H = griddata(pts, val, (YY, ZZ), method="linear")
    near = griddata(pts, val, (YY, ZZ), method="nearest")
    H = np.where(np.isnan(H), near, H)
    free = _in_box(YY, ZZ)
    H0 = H.copy()
    H[free] = np.mean(H[~free])
    for _ in range(4000):   # Jacobi: ภายในกล่อง = ค่าเฉลี่ยของเพื่อนบ้าน, นอกกล่อง = ค่าคงที่ (เงื่อนไขขอบ)
        N = H.copy()
        N[1:-1, 1:-1] = 0.25 * (H[:-2, 1:-1] + H[2:, 1:-1] + H[1:-1, :-2] + H[1:-1, 2:])
        H = np.where(free, N, H0)
    bump = BULGE_MM / 1000.0 * np.exp(-((ZZ - BULGE_Z) / BULGE_SZ) ** 2 - (YY / BULGE_SY) ** 2)
    H = H + np.where(free, bump * _smoothstep((M_Y - np.abs(YY)) / 0.012) * _smoothstep((ZZ - M_Z_LO) / 0.012), 0.0)
    f = RegularGridInterpolator((zs, ys), H, bounds_error=False, fill_value=None)
    return lambda y, z: f(np.stack([np.asarray(z, float), np.asarray(y, float)], -1))


def window_weight(y, z):
    """น้ำหนักการปรับ 1 ตรงกลางหน้าต่าง ลดลงเป็น 0 ที่ขอบ เพื่อให้ผิวต่อเนื่องกับรอบข้าง"""
    wy = _smoothstep((Y_HALF - np.abs(y)) / 0.030)
    wz = _smoothstep((z - Z_LO) / 0.040) * _smoothstep((Z_HI - z) / 0.030)
    return wy * wz


def smooth_vertices(v):
    """คืนจุดยอดใหม่: จุดที่ยื่นเกินผิวเป้าหมายถูกกดลง และจุดที่อยู่ต่ำกว่าผิวเป้าหมายไม่เกิน SINK_MAX ถูกยกขึ้นมาที่ผิวเป้าหมาย
    (จุดที่ลึกกว่านั้นคือด้านในลำตัว ไม่แตะ)"""
    h_fn = build_target(v)
    out = v.copy()
    inside = (np.abs(v[:, 1]) < Y_HALF) & (v[:, 2] > Z_LO) & (v[:, 2] < Z_HI) & (v[:, 0] > 0.0)
    idx = np.where(inside)[0]
    h = h_fn(v[idx, 1], v[idx, 2])
    w = window_weight(v[idx, 1], v[idx, 2])
    gap = _smoothstep((0.045 - np.abs(v[idx, 1])) / 0.015) * (1.0 - _smoothstep((v[idx, 2] + 0.405) / 0.020))
    sink = SINK_MAX * (1.0 - gap)   # เฉพาะใกล้ง่ามขา (กลาง ด้านล่าง) ไม่ยกจุดขึ้น กันเกิดเศษสามเหลี่ยมแหลมที่ผนังด้านในของต้นขา
    move = v[idx, 0] > h - sink
    new_x = np.where(move, v[idx, 0] + (h - v[idx, 0]) * w, v[idx, 0])
    out[idx, 0] = new_x
    return out


def max_protrusion_mm(v):
    """ส่วนที่ยื่นออกจากผิวเป้าหมายสูงสุดภายในกล่อง (มม.) — ใช้ตรวจว่าแก้แล้วจริง (เกินเนินที่ตั้งใจ BULGE_MM ถือว่ายังยื่นอยู่)"""
    inside = _in_box(v[:, 1], v[:, 2]) & (v[:, 0] > 0.04)
    if not inside.any():
        return 0.0
    h = build_target(v)(v[inside, 1], v[inside, 2])
    return float(np.max(v[inside, 0] - h) * 1000.0)


MARK = "crotch-smooth-v1"


def rewrite(folder, apply=True, force=False):
    man, meshes = load_anatomy(folder)
    entry = next(m for m in man["meshes"] if m["group"] == "skin")
    v, f, _, _ = meshes[entry["id"]]
    before = max_protrusion_mm(v)
    if not apply or (MARK in man.get("mods", []) and not force):
        return before, before, False
    nv = smooth_vertices(v)
    after = max_protrusion_mm(nv)
    path_bin = os.path.join(folder, "anatomy.bin")
    raw = bytearray(open(path_bin, "rb").read())
    lo, hi = np.array(entry["min"]), np.array(entry["max"])
    if (nv.min(0) < lo - 1e-9).any() or (nv.max(0) > hi + 1e-9).any():
        raise SystemExit("จุดยอดใหม่หลุดกรอบเดิมของเมช (ไม่ควรเกิด: การแก้นี้กดผิวเข้าด้านในเท่านั้น)")
    q = np.round((nv - lo) / np.maximum(hi - lo, 1e-9) * 65535.0).astype(np.uint16)
    raw[entry["vOff"]:entry["vOff"] + q.nbytes] = q.tobytes()
    changed = bool(raw != open(path_bin, "rb").read())
    if changed:
        with open(path_bin, "wb") as fh:
            fh.write(raw)
        att = os.path.join(folder, "ATTRIBUTION.txt")
        note = "Genital region of the mannequin skin removed and smoothed (tools/smooth_crotch.py)."
        if os.path.exists(att) and note not in open(att, encoding="utf-8").read():
            with open(att, "a", encoding="utf-8") as fh:
                fh.write("\n" + note + "\n")
        env = man.get("env")   # ซองลำตัวด้านหน้าตามความสูง (anteriorXMm): คำนวณใหม่เฉพาะชั้นที่อยู่ในช่วงที่แก้ ด้วยวิธีเดียวกับ build_anatomy
        if env:
            leg = np.abs(nv[:, 1]) < 0.21
            for i in range(env["n"]):
                z = env["z0"] + i * env["dz"]
                if Z_LO - 0.03 <= z <= Z_HI + 0.03:
                    m = leg & (np.abs(nv[:, 2] - z) < 0.03)
                    if m.any():
                        env["anteriorXMm"][i] = int(round(float(nv[m, 0].max()) * 1000.0))
        man["mods"] = sorted(set(man.get("mods", [])) | {MARK})
        man["attribution"] = man["attribution"].replace("mesh simplification.", "mesh simplification, mannequin crotch smoothing.") \
            if "crotch smoothing" not in man["attribution"] else man["attribution"]
        with open(os.path.join(folder, "anatomy.json"), "w", encoding="utf-8") as fh:
            json.dump(man, fh, ensure_ascii=False, separators=(",", ":"))
    return before, after, changed


def preview(folder, out_dir, tag):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    _, meshes = load_anatomy(folder)
    v = next(m for m in meshes.values() if m[2] == "skin")[0]
    fig, ax = plt.subplots(1, 3, figsize=(15, 6))
    sel = (v[:, 2] > -0.62) & (v[:, 2] < -0.2)
    m = sel & (np.abs(v[:, 1]) < 0.04)
    ax[0].scatter(v[m, 0], v[m, 2], s=1, c=np.abs(v[m, 1]), cmap="viridis")
    ax[0].set_title("side x-z |y|<0.04"); ax[0].set_aspect("equal")
    m = sel & (np.abs(v[:, 1]) < 0.12) & (v[:, 0] > -0.02)
    ax[1].scatter(v[m, 1], v[m, 2], s=2, c=v[m, 0], cmap="coolwarm", vmin=-0.05, vmax=0.11)
    ax[1].set_title("anterior surface (colour = x)"); ax[1].set_aspect("equal")
    yy = np.linspace(-0.07, 0.07, 57); zz = np.linspace(-0.5, -0.24, 66)
    H = np.full((len(zz), len(yy)), np.nan)
    for i, z in enumerate(zz):
        for j, y in enumerate(yy):
            k = (np.abs(v[:, 1] - y) < 0.0035) & (np.abs(v[:, 2] - z) < 0.0035) & (v[:, 0] > -0.02)
            if k.any():
                H[i, j] = v[k, 0].max()
    im = ax[2].imshow(H, origin="lower", extent=[yy[0], yy[-1], zz[0], zz[-1]], cmap="coolwarm", vmin=0.03, vmax=0.11)
    ax[2].set_title("front height max x"); fig.colorbar(im, ax=ax[2])
    plt.tight_layout(); os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"skin_{tag}.png"); plt.savefig(path, dpi=70); return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--folder", default=os.path.join(HERE, "..", "static", "anatomy"))
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--force", action="store_true", help="แก้ซ้ำแม้มีเครื่องหมายว่าเคยแก้แล้ว")
    ap.add_argument("--preview", default=None)
    a = ap.parse_args()
    if a.preview:
        print("before ->", preview(a.folder, a.preview, "before"))
    before, after, changed = rewrite(a.folder, apply=not a.check, force=a.force)
    if a.preview:
        print("after ->", preview(a.folder, a.preview, "after"))
    if a.check and before > 3.0 and MARK not in load_anatomy(a.folder)[0].get("mods", []):
        sys.exit(1)


if __name__ == "__main__":
    main()
