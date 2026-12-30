# -*- coding: utf-8 -*-
"""
投稿キットの中身の処理（PC 版 make_kit.py と同じ処理を、ドライブ版でも使えるように切り出したもの）
  キャラ・場所の判定／露出チェック／4:5 の写真／肌補正／9:16 のリール／キャプション
"""
import json, random, re, subprocess
from pathlib import Path

CONF = {}
CHARS = ["mia", "lei", "hina", "nagi", "karen"]
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp"}
VID_EXT = {".mp4", ".mov"}


def set_conf(conf):
    CONF.clear()
    CONF.update(conf)


# ---------- 画像の中のプロンプト ----------
def read_prompt(path):
    try:
        from PIL import Image
        info = Image.open(path).info
    except Exception:
        return ""
    for key in ("generation_data", "prompt"):
        raw = info.get(key)
        if not isinstance(raw, str):
            continue
        raw = raw.replace("\x00", "").strip()  # 最後に空の文字（NUL）がつくことがある
        try:
            d, _ = json.JSONDecoder().raw_decode(raw)
        except Exception:
            continue
        if isinstance(d, dict) and isinstance(d.get("prompt"), str) and d["prompt"].strip():
            return d["prompt"]
    return str(info.get("parameters", "")).replace("\x00", "")


def who_from(prompt, name):
    p = (prompt or "").lower()
    if p.startswith("leijp") or "leijp" in p[:40]:
        return "lei"
    if p.startswith("hinajp") or "hinajp" in p[:40]:
        return "hina"
    if p.startswith("nagijp") or "nagijp" in p[:40]:
        return "nagi"
    if p.startswith("karenjp") or "karenjp" in p[:40]:
        return "karen"
    if re.match(r"\s*mia\b", p):
        return "mia"
    n = name.lower()
    for c in CHARS:
        if c in n:
            return c
    return None


def is_swim(prompt):
    return bool(re.search(r"bikini|swimsuit|tankini", (prompt or "").lower()))


# ---------- 場所 ----------
PLACES = Path(__file__).resolve().parent / "places.json"  # Studio の場所の一覧。差しかえるだけで場所が増える
_places = None


def _norm(s):
    return re.sub(r"\s*,\s*", ", ", re.sub(r"\s+", " ", (s or "").lower())).strip(" ,.")


def places():
    """places.json の場所（prompt の長い順）。読めないときは空にして、手書きの判定だけで動く"""
    global _places
    if _places is None:
        try:
            got = json.loads(PLACES.read_text(encoding="utf-8-sig"))["places"]
            _places = sorted([x for x in got if x.get("name") and _norm(x.get("prompt"))],
                             key=lambda x: len(_norm(x["prompt"])), reverse=True)
        except Exception as e:
            print(f"places.json を読めないので、手書きの判定を使います：{e}")
            _places = []
    return _places


def place_of(prompt):
    """プロンプトに prompt の文がそのまま入っている場所（いくつもあれば、いちばん長いもの）"""
    p = _norm(prompt)
    for x in places():
        if re.search(r"(?<!\w)" + re.escape(_norm(x["prompt"])) + r"(?!\w)", p):
            return x
    return None


ITEMS = Path(__file__).resolve().parent / "studio_items.json"  # Studio の服・ポーズ・光・表情・アングルの一覧（材料の記録用）
_items = None


def studio_items():
    """studio_items.json の中身（種類ごとに prompt の長い順）。読めないときは空"""
    global _items
    if _items is None:
        try:
            got = json.loads(ITEMS.read_text(encoding="utf-8-sig"))["items"]
            _items = {k: sorted([x for x in v if x.get("name") and len(_norm(x.get("prompt"))) >= 8],
                                key=lambda x: len(_norm(x["prompt"])), reverse=True) for k, v in got.items()}
        except Exception as e:
            print(f"studio_items.json を読めないので、材料の記録は場所だけにします：{e}")
            _items = {}
    return _items


def _find(kind, p):
    for x in studio_items().get(kind, []):
        if _norm(x["prompt"]) in p:
            return x["name"]
    return ""


def tags_of(prompt):
    """プロンプトから、投稿の材料（場所・服・ポーズ・光・表情・アングル）を読む。わからないものは空"""
    p = _norm(prompt)
    if not p:
        return {}
    out = {"場所": scene_of(prompt) or "", "服": _find("outfit", p), "ポーズ": _find("pose", p),
           "光": _find("light", p), "表情": _find("expr", p), "アングル": _find("cam", p)}
    if not out["服"] and is_swim(prompt):
        out["服"] = "ビキニ（組み立て）"
    return out


def scene_of(prompt):
    """場所の名前。places.json で見つからないときは、手書きの「場所の見分け方」を使う"""
    x = place_of(prompt)
    return x["name"] if x else next(iter(old_scenes(prompt)), None)


def old_scenes(prompt):
    """手書きの「場所の見分け方」に当てはまるもの（書いてある順）"""
    p, out = (prompt or "").lower() + " ", []
    for name, pat in CONF.get("場所の見分け方", {}).items():
        # 単語として一致したときだけ（skin の中の ski、headroom の中の room などを拾わない）
        alts = [x.strip() for x in pat.split("|") if x.strip()]
        if alts and re.search(r"\b(?:" + "|".join(alts) + r")(?:s|es)?\b", p):
            out.append(name)
    return out


# ---------- 露出チェック ----------
_detector = None
NG = {"FEMALE_BREAST_EXPOSED", "FEMALE_GENITALIA_EXPOSED", "BUTTOCKS_EXPOSED", "ANUS_EXPOSED", "MALE_GENITALIA_EXPOSED"}


def check(img):
    """(露出あり?, 顔の中心) を返す"""
    global _detector
    if _detector is None:
        from nudenet import NudeDetector
        _detector = NudeDetector()
    res = _detector.detect(img)
    ng = [r for r in res if r["class"] in NG and r["score"] >= CONF.get("露出チェックのしきい値", 0.45)]
    faces = [r for r in res if r["class"].startswith("FACE")]
    face = None
    if faces:
        x, y, w, h = max(faces, key=lambda r: r["score"])["box"]
        face = (x + w / 2, y + h / 2)
    return bool(ng), face


# ---------- 画像の読み書き ----------
def load(path):
    import cv2, numpy as np
    buf = np.fromfile(str(path), dtype=np.uint8)
    if buf.size == 0:
        return None
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def save_jpg(img, path):
    import cv2
    cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 95])[1].tofile(str(path))


def crop_to(img, ratio, face):
    h, w = img.shape[:2]
    cw, ch = (int(h * ratio), h) if w / h > ratio else (w, int(w / ratio))
    fx, fy = face if face else (w / 2, h * 0.3)
    x = int(min(max(fx - cw / 2, 0), w - cw))
    y = int(min(max(fy - ch * 0.3, 0), h - ch))
    return img[y:y + ch, x:x + cw]


# ---------- 肌補正 ----------
def _skin_mask(img, faces=None):
    """なめらかにしてよい肌の重み (0〜1)。肌色でも、暗い髪・輪郭・目・まつげ・唇の線・服のしわなど
    「線」があるところは外す。顔の中は弱めにする（顔の立体感と目元のくっきりさを残す）"""
    import cv2, numpy as np
    h, w = img.shape[:2]
    ycc = cv2.cvtColor(img, cv2.COLOR_BGR2YCrCb)
    y, cr, cb = ycc[:, :, 0].astype("float32"), ycc[:, :, 1], ycc[:, :, 2]
    m = ((cr > 135) & (cr < 180) & (cb > 80) & (cb < 135)).astype("float32")
    m *= np.clip((y - 55) / 30.0, 0, 1)                    # 暗いところ（髪・影の奥）は肌とみなさない
    m = cv2.GaussianBlur(m, (0, 0), 3)
    m *= 1 - _edges(img)                                    # 線のあるところは触らない
    if faces is None:
        faces = _faces(img)
    if faces:
        fg = np.zeros((h, w), "float32")
        for (x, yy, fw, fh) in faces:
            cv2.ellipse(fg, (int(x + fw / 2), int(yy + fh / 2)), (int(fw * 0.55), int(fh * 0.6)), 0, 0, 360, 1, -1)
        fg = cv2.GaussianBlur(fg, (0, 0), max(max(f[2] for f in faces) * 0.08, 3))
        m *= 1 - CONF.get("顔をまもる強さ", 0.5) * np.clip(fg, 0, 1)
    return np.clip(m, 0, 1)


def _edges(img):
    """輪郭・髪の毛・目・服のしわなど、くっきり残したい線の重み (0〜1)"""
    import cv2, numpy as np
    s = max(img.shape[:2]) / 1152.0
    g = cv2.GaussianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype("float32"), (0, 0), 1.0 * s)
    mag = cv2.magnitude(cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1))
    lo, hi = CONF.get("線とみなす強さ", [14, 40])
    e = np.clip((mag - lo) / float(hi - lo), 0, 1)
    e = cv2.dilate(e, np.ones((3, 3), np.uint8))
    return np.clip(cv2.GaussianBlur(e, (0, 0), 1.5 * s) * 1.6, 0, 1)


def smooth_skin(img, strength):
    import cv2
    if strength <= 0:
        return img
    faces = _faces(img)
    base = _skin_mask(img, faces)
    mask = base[:, :, None] * strength
    sm = cv2.bilateralFilter(cv2.bilateralFilter(img, 9, 40, 9), 9, 30, 9)
    out = (img.astype("float32") * (1 - mask) + sm.astype("float32") * mask).clip(0, 255).astype("uint8")
    out = even_tone(out, base, CONF.get("黒ずみ補正の強さ", 0.7))
    return body_smooth(out, CONF.get("体の肌補正の強さ", 1.0), base, faces)


def finish(img, size):
    """大きさをそろえてから、肌以外（顔の目鼻立ち・髪・服・背景）をくっきりさせる。
    なめらかにした肌は、ぶつぶつが戻らないようにほとんど触らない"""
    import cv2, numpy as np
    if (img.shape[1], img.shape[0]) != tuple(size):
        img = cv2.resize(img, tuple(size), interpolation=cv2.INTER_LANCZOS4)
    k = CONF.get("シャープの強さ", 0.8)
    if k <= 0:
        return img
    f = img.astype("float32")
    s = max(img.shape[:2]) / 1350.0
    fine = f - cv2.GaussianBlur(f, (0, 0), 0.9 * s)        # 細かい線（まつげ・髪の毛）
    mid = f - cv2.GaussianBlur(f, (0, 0), 2.5 * s)         # 少し太い線（目の輪郭・服のしわ）
    w = 1 - 0.85 * _skin_mask(img)                          # 肌はほとんどシャープにしない
    out = f + (fine * 0.9 * k + mid * 0.35 * k) * w[:, :, None]
    return out.clip(0, 255).astype("uint8")


def _faces(img):
    """顔の枠 (x, y, w, h) のリスト。露出チェックと同じ NudeNet を使う"""
    global _detector
    try:
        if _detector is None:
            from nudenet import NudeDetector
            _detector = NudeDetector()
        res = _detector.detect(img)
        return [tuple(int(v) for v in r["box"]) for r in res if r["class"].startswith("FACE") and r["score"] >= 0.3]
    except Exception:
        return []


def body_smooth(img, k, skin=None, faces=None):
    """首から下の肌だけ、細かい凹凸（ぶつぶつ・モザイク状のくずれ）を強めにならす。顔と線（服のしわ・輪郭）は守る"""
    import cv2, numpy as np
    if k <= 0:
        return img
    h, w = img.shape[:2]
    if skin is None:
        skin = _skin_mask(img, faces)
    m = cv2.erode(skin, np.ones((9, 9), np.uint8))       # 輪郭から少し離す
    if faces is None:
        faces = _faces(img)
    if faces:
        guard = np.zeros((h, w), "float32")
        for (x, y, fw, fh) in faces:                      # 顔と首の上あたりまで守る
            cv2.ellipse(guard, (int(x + fw / 2), int(y + fh * 0.55)), (int(fw * 0.85), int(fh * 1.05)), 0, 0, 360, 1, -1)
        guard = cv2.GaussianBlur(guard, (0, 0), max(max(f[2] for f in faces) * 0.15, 4))
        m = m * (1 - np.clip(guard, 0, 1))
    else:
        m[: int(h * 0.35)] *= 0.25                          # 顔が見つからないときは、上のほうを弱める
    f = img.astype("float32")
    low = cv2.GaussianBlur(f, (0, 0), max(h, w) / 300.0)
    keep = 1 - 0.85 * min(k, 1.0)
    out = low + (f - low) * keep
    a = m[:, :, None]
    return (f * (1 - a) + out * a).clip(0, 255).astype("uint8")


def even_tone(img, mask, k):
    """肌の中で、まわりより暗いムラ（黒ずみ・セルライトの影）だけを明るくならす"""
    import cv2, numpy as np
    if k <= 0:
        return img
    ycc = cv2.cvtColor(img, cv2.COLOR_BGR2YCrCb).astype("float32")
    y = ycc[:, :, 0]
    s = max(img.shape[:2]) / 25.0
    base = cv2.GaussianBlur(y, (0, 0), s)
    dark = np.clip(base - y, 0, 40)
    m = np.clip(mask[:, :, 0] if mask.ndim == 3 else mask, 0, 1)
    ycc[:, :, 0] = y + dark * k * m
    for c in (1, 2):
        ch = ycc[:, :, c]
        ycc[:, :, c] = ch * (1 - 0.35 * k * m) + cv2.GaussianBlur(ch, (0, 0), s) * (0.35 * k * m)
    return cv2.cvtColor(ycc.clip(0, 255).astype("uint8"), cv2.COLOR_YCrCb2BGR)


# ---------- 動画 ----------
def video_9x16(src, dst, strength):
    """動画を 9:16 に切りそろえ（顔を中心に）、肌を1コマずつなめらかにする。音があれば残す"""
    import cv2, numpy as np, imageio_ffmpeg
    rd = imageio_ffmpeg.read_frames(str(src))
    meta = rd.__next__()
    W, H = meta["size"]
    fps = meta.get("fps", 24) or 24
    first = None
    frames_iter = iter(rd)
    try:
        raw0 = next(frames_iter)
    except StopIteration:
        raise RuntimeError("動画にコマがありません")
    first = cv2.cvtColor(np.frombuffer(raw0, np.uint8).reshape(H, W, 3), cv2.COLOR_RGB2BGR)
    need_crop = abs(W / H - 9 / 16) > 0.02
    face = None
    if need_crop:
        try:
            _, face = check(first)
        except Exception:
            face = None
    def fix(bgr):
        if need_crop:
            bgr = crop_to(bgr, 9 / 16, face)
        h, w = bgr.shape[:2]
        if w < 1080:  # Instagram のリールは 1080×1920 が基本なので、小さい動画は広げる
            size = (1080, 1920) if abs(w / h - 9 / 16) < 0.03 else (1080, int(round(h * 1080 / w / 2)) * 2)
            bgr = cv2.resize(bgr, size, interpolation=cv2.INTER_LANCZOS4)
            h, w = bgr.shape[:2]
        if w % 2 or h % 2:
            bgr = bgr[:h - h % 2, :w - w % 2]
        return finish(smooth_skin(bgr, strength), (bgr.shape[1], bgr.shape[0]))
    out0 = fix(first)
    oh, ow = out0.shape[:2]
    tmp = Path(dst).with_name(Path(dst).stem + "_tmp.mp4")
    wr = imageio_ffmpeg.write_frames(str(tmp), (ow, oh), fps=fps, codec="libx264", pix_fmt_in="rgb24",
                                     pix_fmt_out="yuv420p", macro_block_size=1, output_params=["-crf", "17"])
    wr.send(None)
    wr.send(cv2.cvtColor(out0, cv2.COLOR_BGR2RGB).tobytes())
    for raw in frames_iter:
        fr = cv2.cvtColor(np.frombuffer(raw, np.uint8).reshape(H, W, 3), cv2.COLOR_RGB2BGR)
        wr.send(cv2.cvtColor(fix(fr), cv2.COLOR_BGR2RGB).tobytes())
    wr.close()
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    r = subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(tmp), "-i", str(src), "-map", "0:v:0",
                        "-map", "1:a:0?", "-c:v", "copy", "-c:a", "aac", "-shortest", str(dst)])
    if r.returncode == 0 and Path(dst).exists():
        tmp.unlink(missing_ok=True)
    else:
        tmp.replace(dst)


# ---------- リールの最初の一言と BGM ----------
_FONTS = ["/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
          "C:/Windows/Fonts/YuGothB.ttc", "C:/Windows/Fonts/meiryob.ttc"]


def hook_text(caption, limit=26):
    """キャプションの1行目の、最初の絵文字や句点までを短い一言にする（2行まで）"""
    line = (caption or "").strip().split("\n")[0]
    first = re.split(r"[\U00010000-\U0010FFFF\u2600-\u27BF\uFE0F\u200D。！？!?]", line)[0].strip()
    line = first or re.sub(r"[\U00010000-\U0010FFFF\u2600-\u27BF\uFE0F\u200D]", "", line).strip()
    if len(line) > limit:
        line = line[:limit - 1] + "…"
    if len(line) > 12:
        n = len(line)
        cands = [i + 1 for i, ch in enumerate(line) if ch in "、，, " and 4 <= i + 1 <= n - 3]
        if not cands:
            cands = [i + 1 for i, ch in enumerate(line) if ch in "のにでをはがともへ" and n * 0.3 <= i + 1 <= n * 0.7]
        cut = min(cands, key=lambda c: abs(c - n / 2)) if cands else n // 2
        line = line[:cut].strip() + "\n" + line[cut:].strip()
    return line


def _hook_layer(text, W, H):
    """文字の板（BGRA）。フォントがなければ None"""
    from PIL import Image, ImageDraw, ImageFont, ImageFilter
    import numpy as np, os
    fp = next((f for f in _FONTS if os.path.exists(f)), None)
    if not fp or not text:
        return None
    size = int(CONF.get("リールの文字の大きさ", 76))
    font = ImageFont.truetype(fp, size)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    box = d.multiline_textbbox((0, 0), text, font=font, spacing=18, align="center")
    tw, th = box[2] - box[0], box[3] - box[1]
    x, y = (W - tw) // 2, int(H * float(CONF.get("リールの文字の高さ", 0.62)))
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(sh).multiline_text((x, y + 4), text, font=font, fill=(0, 0, 0, 170), spacing=18, align="center")
    sh = sh.filter(ImageFilter.GaussianBlur(8))
    img = Image.alpha_composite(sh, img)
    ImageDraw.Draw(img).multiline_text((x, y), text, font=font, fill=(255, 255, 255, 255), spacing=18, align="center",
                                       stroke_width=2, stroke_fill=(0, 0, 0, 90))
    a = np.array(img)
    return a[:, :, [2, 1, 0, 3]]


def add_bgm(path, sec):
    """bgm フォルダの曲を1つ選んで、動画に音を入れる（曲がなければ何もしない）"""
    import imageio_ffmpeg, subprocess, os
    from pathlib import Path as P
    if not CONF.get("リールのBGM", True):
        return None
    d = P(__file__).resolve().parent / "bgm"
    songs = [f for f in d.glob("*") if f.suffix.lower() in {".mp3", ".m4a", ".wav", ".aac", ".ogg"}] if d.exists() else []
    if not songs:
        return None
    song = random.choice(songs)
    vol = float(CONF.get("BGMの音量", 0.8))
    tmp = P(str(path) + ".bgm.mp4")
    st = max(0.0, sec - 1.2)
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(path), "-stream_loop", "-1", "-i", str(song),
           "-map", "0:v:0", "-map", "1:a:0", "-t", f"{sec:.2f}", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
           "-af", f"volume={vol},afade=t=in:d=0.6,afade=t=out:st={st:.2f}:d=1.2", "-movflags", "+faststart", str(tmp)]
    subprocess.run(cmd, check=True)
    os.replace(tmp, path)
    return song.name


def make_reel(frames, path, sec=2.5, fade=0.4, fps=30, hook=None):
    """写真からリール（1080×1920、ゆっくりズーム、0.4秒のクロスフェード）。最初に一言、bgm フォルダの曲を入れる"""
    import cv2, imageio_ffmpeg
    W, H, n, k = 1080, 1920, int(sec * fps), int(fade * fps)
    out = []
    for ci, f in enumerate(frames):
        big = cv2.resize(f, (W, H), interpolation=cv2.INTER_LANCZOS4)
        seq = []
        for i in range(n):
            z = 1 + 0.06 * i / n
            cw, ch = int(W / z), int(H / z)
            x, y = (W - cw) // 2, (H - ch) // 2
            seq.append(cv2.resize(big[y:y + ch, x:x + cw], (W, H), interpolation=cv2.INTER_CUBIC))
        if ci:
            tail = out[-k:]
            del out[-k:]
            for i in range(k):
                a = (i + 1) / (k + 1)
                out.append(cv2.addWeighted(tail[i], 1 - a, seq[i], a, 0))
            seq = seq[k:]
        out.extend(seq)
    if hook and CONF.get("リールの文字", True):
        lay = _hook_layer(hook, W, H)
        if lay is not None:
            import numpy as np
            rgb, al = lay[:, :, :3].astype(np.float32), lay[:, :, 3:4].astype(np.float32) / 255
            show, fo = int(2.4 * fps), int(0.5 * fps)
            for i in range(min(show + fo, len(out))):
                m = 1.0 if i < show else 1 - (i - show) / fo
                if i < 6:
                    m *= (i + 1) / 6
                a_ = al * m
                out[i] = (out[i].astype(np.float32) * (1 - a_) + rgb * a_).astype(np.uint8)
    wr = imageio_ffmpeg.write_frames(str(path), (W, H), fps=fps, codec="libx264", pix_fmt_in="rgb24",
                                     pix_fmt_out="yuv420p", macro_block_size=1, output_params=["-crf", "19"])
    wr.send(None)
    for fr in out:
        wr.send(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB).tobytes())
    wr.close()
    try:
        return add_bgm(path, len(out) / fps)
    except Exception as e:
        print(f"BGM を入れられませんでした（音なしで続けます）：{e}")
        return None


# ---------- キャプション ----------
def scene_keys(x):
    """places.json の場所 x に使うキットの場所の名前を、(その場所そのもの, group に合うもの) で返す"""
    old = old_scenes(x["prompt"])
    own = [x["name"], re.sub(r"（.*?）", "", x["name"]).strip()]
    own += [k for k in old if k in CONF.get("その場所だけのキャプション", [])]
    group = CONF.get("グループのキャプション", {}).get(x.get("group"))
    if not group:  # 知らない group のときは、手書きの判定にまかせる
        return own, old[:1]
    return own, [k for k in group if k in old][:1] or group[-1:]


def scene_pool(who, swim, keys):
    """keys の順に探して、最初に見つかった場所のキャプション。水着のときは「場所_水着」→「場所」の順"""
    place = CONF.get("キャプション_場所", {}).get(who, {})
    for k in keys:
        pool = place.get(k + "_水着", []) if swim else []
        # 場所のキャプションが服の話なら、水着のときは使わない
        if not pool and not (swim and k in CONF.get("水着に合わない場所のキャプション", [])):
            pool = place.get(k, [])
        if pool:
            return pool
    return []


def words_en():
    """captions_en.json（自動の文に付ける英語と、足す質問）。読めなければ空にして、日本語だけで続ける"""
    try:
        return json.loads((Path(__file__).resolve().parent / "captions_en.json").read_text(encoding="utf-8"))
    except Exception as e:
        print(f"英語の文が読めません（日本語だけで続けます）：{str(e)[:100]}")
        return {}


def place_group(x, prompt):
    """英語と質問を選ぶための、場所の大きな分け方。x は places.json の場所（なければ None）"""
    if x:
        return x.get("group") or "その他"
    s = (old_scenes(prompt)[:1] or [""])[0]
    for g, names in {"海・プール": ["海", "プール", "夜の桟橋", "ヤシの庭のテラス", "山の見えるプールサイド"], "大自然": ["大自然"],
                     "街": ["街", "夜の街", "白い壁ぎわのタイルの小道"], "室内": ["カフェ", "部屋", "こたつ", "コンクリート壁のロフト"]}.items():
        if s in names:
            return g
    return "その他"


def dress(line, who, group, own_line=False, avoid=""):
    """日本語の1文 → 日本語（質問がなければ足す）＋空行＋その子の口調の英語。own_line は Studio の一言。
    lei・nagi は言葉が少ない子なので質問は足さない。英語がない文は日本語だけ"""
    W = words_en()
    pick = lambda t: (t.get(who) or {}).get(group) or (t.get(who) or {}).get("その他") or []
    en = W.get("文", {}).get(who, {}).get(line, "")
    if not en and own_line:
        c = pick(W.get("場所の英語", {}))
        en = random.choice([e for e in c if e not in avoid] or c or [""])
    ja = line
    if own_line:  # 一言が絵文字や句点で終わらないときだけ、絵文字を付ける
        ja += "📸" if re.search(r"[\w）」]$", line) else ""
    if line in avoid and who == "mia":  # 再投稿で同じ文しかないとき
        ja = "この日の写真、もう少しだけ。\n" + ja
    if not re.search(r"[？?]|教えて", line):
        c = pick(W.get("質問", {}))
        c = [q for q in c if q[0] not in avoid] or c
        if c:
            q = random.choice(c)
            ja += "\n" + q[0]
            en += "\n" + q[1] if en else ""
    return ja + ("\n\n" + en if en else "")


def caption(who, swim, prompt="", avoid=""):
    caps, tags = CONF["キャプション"], CONF["ハッシュタグ"]
    x, own_line = place_of(prompt), False
    if who != "mia" and CONF.get("lei_hina_はmiaの口調", False):
        pool = caps.get("mia_から_" + who, [])
        tg = tags["mia"][:1] + tags.get(who, [])[:1] + tags["mia"][1:]
    else:
        if x:
            own, group = scene_keys(x)
            pool = scene_pool(who, swim, own)
            if not pool and who == "mia" and (x.get("line") or "").strip():  # 一言は mia の口調なので、ほかのキャラには使わない
                pool, own_line = [x["line"].strip()], True
            pool = pool or scene_pool(who, swim, group)
        else:
            pool = scene_pool(who, swim, old_scenes(prompt)[:1])
        pool = pool or (caps.get(who + "_水着", []) if swim else []) or caps.get(who, [])
        tg = tags.get(who, [])
    cand = [p for p in pool if p not in (avoid or "")] or pool
    line = random.choice(cand) if cand else ""
    limit = int(CONF.get("ハッシュタグの上限", 5))
    own = list(dict.fromkeys(tg))
    common = [t for t in tags["共通"] if t not in own]
    if len(own) + len(common) > limit:
        keep_c = common[:1] if limit > 1 else []
        own = own[:limit - len(keep_c)]
        common = keep_c
    return dress(line, who, place_group(x, prompt), own_line, avoid or "") + "\n\n" + " ".join(own + common)
