# -*- coding: utf-8 -*-
"""
予約ずみ（queue/）の写真とリールを、今の肌補正で作り直す。日時・キャプション・BGM はそのまま。

  python tools/skin_check/redo_queue.py [queue のフォルダ名 ...]   （省略時はまだ投稿していない全部）

  元の画像はドライブ「mia投稿／済み」の中から、予約の画像といちばん似ているものを自動で探す。
  作り直したものは tools/skin_check/redo/<フォルダ名>/ に置き、照合の一覧 match_<フォルダ名>.jpg も作る。
  queue/ には書かない（中身を確かめてから入れかえる）。
"""
import sys, json, datetime, subprocess, shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import kit_core as K
import drive_kit as D

OUT = Path(__file__).resolve().parent / "redo"
SRC = Path("/tmp/redo_src")
N, KF = 75, 12  # make_reel：1枚 2.5秒×30fps、つなぎ 0.4秒


def thumb(img):
    import cv2, numpy as np
    g = cv2.cvtColor(cv2.resize(img, (48, 64), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY).astype("float32")
    g -= g.mean()
    return g / (np.linalg.norm(g) + 1e-6)


def originals(dr):
    """済み の中の画像（サブフォルダも）を全部ダウンロードして [(名前, フォルダ名, 画像, 顔)]"""
    done = D.layout(dr)["済み"]
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=14)).isoformat()
    out, stack = [], [(done, "")]
    SRC.mkdir(exist_ok=True)
    while stack:
        fid, path = stack.pop()
        for f in dr.children(fid):
            if f["mimeType"] == D.FOLDER:
                stack.append((f["id"], f["name"]))
            elif Path(f["name"]).suffix.lower() in D.IMG_EXT and f["createdTime"] >= since:
                p = SRC / f"{f['id']}{Path(f['name']).suffix.lower()}"
                if not p.exists():
                    dr.download(f["id"], p)
                img = K.load(p)
                if img is None:
                    continue
                _, face = K.check(img)
                out.append({"name": f["name"], "folder": path, "img": img, "face": face, "key": D.order_key(f),
                            "t45": thumb(K.crop_to(img, 4 / 5, face)), "t916": thumb(K.crop_to(img, 9 / 16, face))})
    print(f"済み の元画像：{len(out)} 枚")
    return out


def best(target, cands, key):
    t = thumb(target)
    sc = sorted(((float((t * c[key]).sum()), i) for i, c in enumerate(cands)), reverse=True)
    return sc[0][1], sc[0][0]


def reel_frames(path):
    """リールから、写真ごとに1コマずつ取り出す（ズーム前に近いコマ）"""
    import cv2
    cap = cv2.VideoCapture(str(path))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    m = 1 if abs(total - 2 * N) <= 3 else max(1, round((total - N) / (N - KF)) + 1)
    idx = [10] + [i * (N - KF) + KF + 2 for i in range(1, m)]
    frames = []
    for i in idx:
        cap.set(cv2.CAP_PROP_POS_FRAMES, i)
        ok, fr = cap.read()
        if ok:
            frames.append(fr)
    return frames


def sheet(pairs, path):
    """[(予約の画像, 元画像を新しく補正したもの, 文字)] を並べる"""
    import cv2, numpy as np
    rows = []
    for a, b, txt in pairs:
        h = 480
        A = cv2.resize(a, (int(a.shape[1] * h / a.shape[0]), h))
        B = cv2.resize(b, (int(b.shape[1] * h / b.shape[0]), h))
        r = np.hstack([A, np.full((h, 10, 3), 255, np.uint8), B])
        cv2.putText(r, txt, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2)
        rows.append(r)
    w = max(r.shape[1] for r in rows)
    rows = [np.hstack([r, np.zeros((r.shape[0], w - r.shape[1], 3), np.uint8)]) for r in rows]
    cv2.imwrite(str(path), np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 80])


def main():
    import cv2, imageio_ffmpeg
    dr = D.Drive(json.loads(D.os.environ["GDRIVE_AUTH"]))
    now = datetime.datetime.now(datetime.timezone.utc)
    names = sys.argv[1:] or sorted(p.name for p in (ROOT / "queue").iterdir() if (p / "post.json").exists())
    items = []
    for n in names:
        post = json.loads((ROOT / "queue" / n / "post.json").read_text(encoding="utf-8"))
        if datetime.datetime.fromisoformat(post["when"]) > now + datetime.timedelta(minutes=30):
            items.append((n, post))
    cands = originals(dr)
    strength = K.CONF.get("肌補正の強さ", 0.45)
    OUT.mkdir(exist_ok=True)
    report = []
    for n, post in items:
        q = ROOT / "queue" / n
        o = OUT / n
        if o.exists():
            shutil.rmtree(o)
        o.mkdir()
        pairs, used = [], []
        if post["type"] == "reel":
            olds = reel_frames(q / "reel.mp4")
            frames = []
            for fr in olds:
                i, s = best(fr, cands, "t916")
                c = cands[i]
                used.append((c["folder"], c["name"], round(s, 3)))
                new = K.finish(K.smooth_skin(K.crop_to(c["img"], 9 / 16, c["face"]), strength), (1080, 1920))
                frames.append(new)
                pairs.append((fr, new, f"{s:.3f} {c['name'][:40]}"))
            tags = post.get("tags") if isinstance(post.get("tags"), dict) else {}
            hook = tags.get("テロップ") or K.hook_text(post["caption"])
            K.CONF["リールのBGM"] = False
            tmp = o / "reel_noaudio.mp4"
            K.make_reel(frames, tmp, sec=2.5 if len(frames) > 1 else 5.0, hook=hook)
            # 前のリールの音（BGM）をそのまま使う
            cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(tmp), "-i", str(q / "reel.mp4"),
                   "-map", "0:v:0", "-map", "1:a:0?", "-c:v", "copy", "-c:a", "copy", "-shortest", "-movflags", "+faststart",
                   str(o / "reel.mp4")]
            subprocess.run(cmd, check=True)
            tmp.unlink()
        else:
            for m in post["media"]:
                old = K.load(q / m)
                i, s = best(old, cands, "t45")
                c = cands[i]
                used.append((c["folder"], c["name"], round(s, 3)))
                new = K.finish(K.smooth_skin(K.crop_to(c["img"], 4 / 5, c["face"]), strength), (1080, 1350))
                K.save_jpg(new, o / m)
                pairs.append((old, new, f"{s:.3f} {c['name'][:40]}"))
        sheet(pairs, OUT / f"match_{n}.jpg")
        report.append({"queue": n, "type": post["type"], "used": used})
        print(n, used)
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
