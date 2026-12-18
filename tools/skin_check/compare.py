# -*- coding: utf-8 -*-
"""
肌補正の「元・今・新」を並べた比べ画像を作る（GitHub Actions の skin-check で動く）

  python tools/skin_check/compare.py OLD_KIT.py NEW_KIT.py [ドライブのファイルid ...]

  id を渡さないときは、ドライブ「mia投稿／済み」の新しい画像から、キャラが重ならないように4枚選ぶ。
  1枚ごとに tools/skin_check/out/NN_名前.jpg を作る：
    上の段＝全体（元／今の補正／新しい補正）
    下の段＝顔のアップと体の肌のアップ（どちらも 元／今／新）
"""
import sys, json, importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
OUT = Path(__file__).resolve().parent / "out"


def load_kit(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.CONF.update(json.loads((ROOT / "kit_settings.json").read_text(encoding="utf-8")))
    return m


def label(img, text):
    from PIL import Image, ImageDraw, ImageFont
    import numpy as np, cv2
    im = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    d = ImageDraw.Draw(im)
    try:
        f = ImageFont.truetype("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 40)
    except Exception:
        f = ImageFont.load_default()
    d.rectangle([0, 0, 40 * len(text) + 30, 60], fill=(0, 0, 0))
    d.text((15, 6), text, font=f, fill=(255, 255, 255))
    return cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)


def zoom(img, box, size):
    import cv2
    x, y, w, h = box
    H, W = img.shape[:2]
    x, y = max(0, min(x, W - w)), max(0, min(y, H - h))
    return cv2.resize(img[y:y + h, x:x + w], size, interpolation=cv2.INTER_NEAREST if w < size[0] / 2 else cv2.INTER_CUBIC)


def main():
    import cv2, numpy as np
    old = load_kit(sys.argv[1], "old_kit")
    new = load_kit(sys.argv[2], "new_kit")
    import drive_kit as D
    dr = D.Drive(json.loads(D.os.environ["GDRIVE_AUTH"]))
    ids = sys.argv[3:]
    if not ids:
        done = D.layout(dr)["済み"]
        files = sorted([f for f in dr.children(done) if Path(f["name"]).suffix.lower() in D.IMG_EXT],
                       key=lambda f: f["createdTime"], reverse=True)
        seen, pick = {}, []
        for f in files:
            who = next((c for c in ("lei", "hina", "nagi", "karen", "mia") if c in f["name"].lower()), "?")
            if seen.get(who, 0) < (2 if who in ("lei", "mia") else 1):
                seen[who] = seen.get(who, 0) + 1
                pick.append(f)
            if len(pick) >= 4:
                break
        ids = [f["id"] for f in pick]
        names = {f["id"]: f["name"] for f in pick}
    else:
        names = {}
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = Path("/tmp/skin_src")
    tmp.mkdir(exist_ok=True)
    for n, fid in enumerate(ids, 1):
        src = tmp / f"{fid}.png"
        dr.download(fid, src)
        img = new.load(src)
        _, face = new.check(img)
        c = new.crop_to(img, 4 / 5, face)
        a = cv2.resize(c, (1080, 1350), interpolation=cv2.INTER_LANCZOS4)                       # 元（補正なし）
        b = cv2.resize(old.smooth_skin(c, old.CONF.get("肌補正の強さ", 0.45)), (1080, 1350),
                       interpolation=cv2.INTER_LANCZOS4)                                         # 今の補正
        d = new.finish(new.smooth_skin(c, new.CONF.get("肌補正の強さ", 0.45)), (1080, 1350))   # 新しい補正
        # 顔のアップ
        faces = new._faces(a)
        if faces:
            x, y, w, h = max(faces, key=lambda r: r[2] * r[3])
            s = int(max(w, h) * 1.3)
            fb = (int(x + w / 2 - s / 2), int(y + h / 2 - s / 2), s, s)
        else:
            fb = (340, 150, 400, 400)
        # 体の肌のアップ（顔より下で、肌がいちばん多いところ）
        m = new._skin_mask(a)
        top = (fb[1] + fb[3]) if faces else 500
        m[:min(top, 1349)] = 0
        bs = 360
        ii = cv2.integral(m)
        best, bb = -1, (360, 800, bs, bs)
        for yy in range(0, 1350 - bs, 30):
            for xx in range(0, 1080 - bs, 30):
                v = ii[yy + bs, xx + bs] - ii[yy, xx + bs] - ii[yy + bs, xx] + ii[yy, xx]
                if v > best:
                    best, bb = v, (xx, yy, bs, bs)
        Z = (720, 720)
        row1 = np.hstack([label(cv2.resize(i, (720, 900)), t) for i, t in ((a, "元"), (b, "今の補正"), (d, "新しい補正"))])
        row2 = np.hstack([label(zoom(i, fb, Z), "顔 " + t) for i, t in ((a, "元"), (b, "今"), (d, "新"))])
        row3 = np.hstack([label(zoom(i, bb, Z), "肌 " + t) for i, t in ((a, "元"), (b, "今"), (d, "新"))])
        sheet = np.vstack([row1, row2, row3])
        nm = Path(names.get(fid, fid)).stem
        cv2.imencode(".jpg", sheet, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tofile(str(OUT / f"{n:02d}_{nm}.jpg"))
        print("作った：", n, nm)


if __name__ == "__main__":
    main()
