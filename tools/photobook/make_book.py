"""写真集を作るスクリプト（画質上げ → 印刷用PDF・眺める用PDF）。

使い方:
    python tools/photobook/make_book.py          # upscaled フォルダを作り（設定が変わった写真だけ作り直す）、
                                                 # 肌補正した写真の前後を並べた check_skin2.png を出して止まる
    python tools/photobook/make_book.py --all    # 上に続けて PDF を2つ作る

画質上げ（1枚ずつ）:
    幅 1536px 以上の写真 … LANCZOS で 1800×2700 にして軽くシャープ
    それより小さい写真  … Real-ESRGAN x4 で拡大してから 1800×2700 に縮める
    （GPU で Real-ESRGAN が動かなければ LANCZOS＋シャープに自動で切りかえ）

肌補正（SKIN_FIX_ORDERS の写真だけ）:
    投稿キットの kit_core.smooth_skin を拡大前に SKIN_STRENGTH、拡大後にその半分かけ、
    体の肌の部分だけ補正後の画素を使う（顔・髪・服・背景は補正前のまま）

ページの組み方:
    LAYOUT_CSV（ページ,種類,章,扉の文字,写真1〜写真4[,余白の色]）があれば、種類ごとに組む
    （全面／余白つき1枚／小さい1枚／2枚／ずらし2枚／大小3枚／4枚／扉）。
    「余白の色」は 黒・白・濃いグレー か #RRGGBB。空なら PAPER_COLOR。
    「英文」「英文の位置（上／下）」があれば、余白に1行入れる（見開きの外側にそろえる）。なければ1ページ1枚で ORDER_CSV の順。

2冊目を作るときは、下の「設定」の CSV・出力先・表紙を替えるだけでよい。
"""

import argparse
import csv
import io
import json
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageFont, ImageOps

# ============================== 設定 ==============================
HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
PICTURES = Path(os.path.expandvars(r"%USERPROFILE%\Pictures"))

SRC_DIR = PICTURES / "Studio" / "lei"              # 材料の写真
ORDER_CSV = HERE / "lei1_80枚の順番.csv"            # 順番（順番,章,ファイル名,ドライブのid）
LAYOUT_CSV = HERE / "lei1_ページ割り_案2.csv"         # ページ割り（ページ,種類,章,扉の文字,写真1〜写真4）。
                                                    # なければ（または「種類」列がなければ）1ページ1枚で ORDER_CSV の順
OUT_DIR = PICTURES / "Studio" / "写真集_lei1"       # 出力先
BOOK_NAME = "lei1"                                  # PDF のファイル名の頭
COVER_TEXT = "lei"                                  # 表紙の文字（COVER_IMAGE がないときだけ使う）
COVER_IMAGE = "tools/photobook/cover_lei1.jpg"      # できあがった表紙の画像（post-queue からの相対パス）。
                                                    # 指定すればそのまま1ページ目にして文字は入れない。None なら1番の写真＋文字

# 判型：6×9インチ（152×229mm、2:3）、全面・余白なし
PAGE_INCH = (6, 9)
PRINT_PX = (1800, 2700)      # 300dpi
PRINT_QUALITY = 95
VIEW_PX = (1200, 1800)
VIEW_QUALITY = 85

# 拡大
SCALE = 4
ESRGAN_MODEL = "realesrgan-x4plus"
ESRGAN_URL = ("https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/"
              "realesrgan-ncnn-vulkan-20220424-windows.zip")
BIN_DIR = HERE / "bin"
LANCZOS_MIN_WIDTH = 1536     # この幅以上の写真は Real-ESRGAN を使わず LANCZOS で PRINT_PX にする

# 肌補正（投稿キットの kit_core.smooth_skin を使う）。SKIN_FIX_ORDERS の写真だけにかける。
# 拡大前に SKIN_STRENGTH、拡大後にその半分をかけ、最後に体の肌だけ補正後を使う（顔・髪・服・背景は補正前のまま）
SKIN_FIX_ORDERS = [4, 15]    # 肌補正をかける写真（CSV の順番）。空なら補正なし
SKIN_STRENGTH = 0.45         # 最初は kit_settings.json の「肌補正の強さ」と同じ
SKIN_MIN_REDNESS = 11        # 体の肌とみなす赤み（YCrCb の Cr−Cb）。服や壁まで補正されるときは上げる
SKIN_CHECK_BOX = {4: (0.55, 0.72, 0.95, 0.98),      # check_skin2.png で体をアップにする枠（幅・高さに対する割合）
                  15: (0.25, 0.75, 0.65, 0.99)}     # 書いていない写真は首から下の肌が多いところを自動で選ぶ

# ページの組み方（1800×2700 のときの位置。ほかの大きさでは比率で）
PAPER_COLOR = "#FAF9F6"      # 余白の色（ふつう）。ページ割りの「余白の色」列で、ページごとに変えられる
PAPER_NAMES = {"黒": "#0E0E0F", "白": "#FFFFFF", "濃いグレー": "#2A2A2C"}   # 「余白の色」列に書ける名前（#RRGGBB も可）
LAYOUT_BOXES = {
    "余白つき1枚": [(270, 330, 1260, 1890)],                                  # (左, 上, 幅, 高さ)
    "2枚": [(150, 844, 675, 1012), (975, 844, 675, 1012)],
    "4枚": [(150, 240, 720, 1080), (930, 240, 720, 1080), (150, 1380, 720, 1080), (930, 1380, 720, 1080)],
    "小さい1枚": [(510, 675, 780, 1170)],                                     # 余白で間をとる
    "ずらし2枚": [(150, 170, 780, 1170), (870, 1360, 780, 1170)],            # 左上と右下に大きめに
    "大小3枚": [(120, 585, 1020, 1530), (1200, 585, 480, 720), (1200, 1395, 480, 720)],  # 写真1が大
}
DOOR_BG = "#0E0E0F"
DOOR_TITLE_COLOR = "#E8D9B5"            # シャンパンゴールド
DOOR_SUB_COLOR = "#B89B5E"
DOOR_TITLE_PX, DOOR_SUB_PX = 300, 40
DOOR_SUB_TRACKING = 16       # 「CHAPTER n」の字間（1800 幅のときの px）
FONT_DIR = r"C:\Windows\Fonts" + "\\"
DOOR_FONTS = [FONT_DIR + "ITCEDSCR.TTF", FONT_DIR + "segoeuil.ttf", FONT_DIR + "arial.ttf"]   # 扉の章名：Edwardian Script（筆記体）
DOOR_SUB_FONTS = [FONT_DIR + "BOD_R.TTF", FONT_DIR + "segoeuil.ttf"]                        # 「CHAPTER n」：Bodoni
# 余白の英文（ページ割りの「英文」「英文の位置」列）。見開きの外側にそろえる（左ページは左寄せ、右ページは右寄せ）
CAPTION_PX = 44
CAPTION_COLOR = "#8E7B55"          # 明るい余白のとき（くすんだゴールド）
CAPTION_COLOR_DARK = "#A08A5E"     # 暗い余白のとき
CAPTION_FONTS = [FONT_DIR + "GARAIT.TTF", FONT_DIR + "segoeuil.ttf"]   # 英文：Garamond Italic
CAPTION_TRACKING = 1
CAPTION_EDGE = 165                 # 紙の端から文字の中心まで（余白がせまいときは余白の真ん中）
OVERVIEW_COLS = 8            # pages_overview.png の1行のページ数

# 表紙の文字（ゴシック系。上から順に探す）
COVER_FONTS = [r"C:\Windows\Fonts\YuGothM.ttc", r"C:\Windows\Fonts\NotoSansJP-VF.ttf",
               r"C:\Windows\Fonts\meiryo.ttc", r"C:\Windows\Fonts\msgothic.ttc"]
COVER_FONT_RATIO = 0.045     # 文字の高さ（ページの高さに対する割合）
COVER_Y_RATIO = 0.90         # 文字の中心の位置（上からの割合）
# ==================================================================

UPSCALED_DIR = OUT_DIR / "upscaled"          # 1800×2700 にそろえた PNG
METHOD_LOG = UPSCALED_DIR / "_method.json"   # どの方法で拡大したかの記録


def load_order():
    with open(ORDER_CSV, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    return [(int(r["順番"]), r["章"], r["ファイル名"]) for r in sorted(rows, key=lambda r: int(r["順番"]))]


def check_sources(order):
    missing = [name for _, _, name in order if not (SRC_DIR / name).exists()]
    if missing:
        print(f"見つからないファイルが {len(missing)} 枚あります（{SRC_DIR}）:")
        for m in missing:
            print("  ", m)
        sys.exit(1)
    print(f"CSV の {len(order)} 枚、すべて見つかりました。")


# ------------------------------ 拡大 ------------------------------
def find_esrgan():
    exes = list(BIN_DIR.rglob("realesrgan-ncnn-vulkan.exe"))
    if exes:
        return exes[0]
    print("Real-ESRGAN をダウンロードします…")
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    zpath = BIN_DIR / "realesrgan.zip"
    try:
        urllib.request.urlretrieve(ESRGAN_URL, zpath)
        with zipfile.ZipFile(zpath) as z:
            z.extractall(BIN_DIR / "realesrgan")
        zpath.unlink()
    except Exception as e:  # ネットにつながらない等
        print("  ダウンロードできませんでした:", e)
        return None
    exes = list(BIN_DIR.rglob("realesrgan-ncnn-vulkan.exe"))
    return exes[0] if exes else None


def to_page_size(im):
    """2:3 の PRINT_PX（1800×2700）にそろえる。"""
    return ImageOps.fit(im.convert("RGB"), PRINT_PX, Image.LANCZOS)


def upscale_esrgan(exe, im, tmp_dir):
    """Real-ESRGAN x4 → PRINT_PX に縮めて返す（4倍の大きな PNG は残さない）。失敗したら None。"""
    src, big = tmp_dir / "_esrgan_in.png", tmp_dir / "_esrgan_out.png"
    im.save(src)
    cmd = [str(exe), "-i", str(src), "-o", str(big), "-n", ESRGAN_MODEL, "-s", str(SCALE), "-f", "png"]
    r = subprocess.run(cmd, cwd=exe.parent, capture_output=True)
    try:
        if r.returncode != 0 or not big.exists():
            return None
        with Image.open(big) as b:
            if b.size != (im.width * SCALE, im.height * SCALE):
                return None
            return to_page_size(b)
    finally:
        src.unlink(missing_ok=True)
        big.unlink(missing_ok=True)


def upscale_lanczos(im):
    """LANCZOS で PRINT_PX にして、軽くシャープ。"""
    return to_page_size(im).filter(ImageFilter.UnsharpMask(radius=1.2, percent=50, threshold=2))


# ------------------------------ 肌補正 ------------------------------
_kit = None


def kit():
    """投稿キットの kit_core（肌補正）を、kit_settings.json の設定で読みこむ。"""
    global _kit
    if _kit is None:
        sys.path.insert(0, str(REPO))
        import kit_core
        kit_core.set_conf(json.loads((REPO / "kit_settings.json").read_text(encoding="utf-8")))
        _kit = kit_core
    return _kit


def smooth(im, strength):
    """PIL の画像に kit_core.smooth_skin をかける（BGR の numpy 配列にして渡す）。"""
    if strength <= 0:
        return im
    import numpy as np
    bgr = np.ascontiguousarray(np.asarray(im.convert("RGB"))[:, :, ::-1])
    out = kit().smooth_skin(bgr, strength)
    return Image.fromarray(np.ascontiguousarray(out[:, :, ::-1]))


def body_mask(im):
    """体の肌だけ 1、それ以外（顔・髪・服・背景）は 0 のマスク（HxW、float32）。"""
    import cv2
    import numpy as np
    bgr = np.ascontiguousarray(np.asarray(im.convert("RGB"))[:, :, ::-1])
    h, w = bgr.shape[:2]
    ycc = cv2.cvtColor(bgr, cv2.COLOR_BGR2YCrCb)
    cr, cb = ycc[:, :, 1], ycc[:, :, 2]
    y = ycc[:, :, 0].astype("int16")
    # 肌は服（白・クリーム）や壁より赤みが強い（Cr−Cb が大きい）。暗い背景は明るさで外す
    m = ((cr > 133) & (cr < 180) & (cb > 77) & (cb < 135)
         & (cr.astype("int16") - cb.astype("int16") >= SKIN_MIN_REDNESS) & (y >= 110)).astype("uint8")
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))   # 服や背景の小さな点を消す
    n, lab, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    keep = np.zeros(n, "uint8")
    keep[1:] = stats[1:, cv2.CC_STAT_AREA] >= h * w * 0.003            # 柄や照明などの小さなかたまりは外す
    m = keep[lab]
    m = cv2.erode(m, np.ones((9, 9), np.uint8))                 # 服や髪との境目から少し離す
    m = cv2.GaussianBlur(m.astype("float32"), (0, 0), 6)
    faces = kit()._faces(bgr)
    if faces:
        guard = np.zeros((h, w), "float32")
        for (x, y, fw, fh) in faces:                             # 顔・生えぎわ・首の上まで守る
            cv2.ellipse(guard, (int(x + fw / 2), int(y + fh * 0.5)), (int(fw * 0.95), int(fh * 1.2)), 0, 0, 360, 1, -1)
        guard = cv2.GaussianBlur(guard, (0, 0), max(max(f[2] for f in faces) * 0.1, 4))
        m = m * (1 - np.clip(guard * 1.5, 0, 1))
        x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])
        m[: int(y + fh * 0.5)] = 0                               # 顔より上（背景の照明など）は体ではない
    else:
        m[: int(h * 0.35)] = 0                                   # 顔が見つからないときは上のほうに触らない
    return np.clip(m, 0, 1)


def blend_body(plain, fixed):
    """体の肌は fixed（補正後）、ほかは plain（補正前）の画素を使う。"""
    import numpy as np
    a = body_mask(plain)[:, :, None]
    p = np.asarray(plain, dtype="float32")
    f = np.asarray(fixed, dtype="float32")
    return Image.fromarray((p * (1 - a) + f * a).clip(0, 255).astype("uint8"))


# ------------------------------ 1枚を仕上げる ------------------------------
class Upscaler:
    """肌補正（拡大前）→ 拡大して PRINT_PX → 肌補正（拡大後・半分の強さ）。"""

    def __init__(self, tmp_dir):
        self.tmp_dir = tmp_dir
        self.exe = None
        self.use_gpu = True

    def make(self, src, skin):
        with Image.open(src) as im:
            im = im.convert("RGB")
        big_enough = im.width >= LANCZOS_MIN_WIDTH
        im = smooth(im, skin)
        page = None
        if not big_enough and self.use_gpu:
            self.exe = self.exe or find_esrgan()
            page = upscale_esrgan(self.exe, im, self.tmp_dir) if self.exe else None
            if page is None:
                print("  Real-ESRGAN（GPU）が使えなかったので、LANCZOS＋シャープに切りかえます。")
                self.use_gpu = False
        if page is not None:
            method = "Real-ESRGAN"
        else:
            page = upscale_lanczos(im)
            method = "LANCZOS（元が大きい）" if big_enough else "LANCZOS（GPU が使えず代わり）"
        return smooth(page, skin / 2), method

    def make_page(self, src, skin):
        """1ページ分。skin > 0 なら、補正なしと補正ありを作って体の肌だけ補正ありにする。"""
        plain, method = self.make(src, 0)
        if skin <= 0:
            return plain, method
        fixed, _ = self.make(src, skin)
        return blend_body(plain, fixed), method


def upscaled_path(no, name):
    return UPSCALED_DIR / f"{no:03d}_{Path(name).stem}.png"


def skin_for(no):
    return SKIN_STRENGTH if no in SKIN_FIX_ORDERS else 0


def upscale_all(items):
    """upscaled フォルダを作る。肌補正の設定が今と違うもの（古いもの）は作り直す。"""
    UPSCALED_DIR.mkdir(parents=True, exist_ok=True)
    log = json.loads(METHOD_LOG.read_text(encoding="utf-8")) if METHOD_LOG.exists() else {}
    up = Upscaler(UPSCALED_DIR)
    for i, (no, _, name) in enumerate(items, 1):
        dst = upscaled_path(no, name)
        entry = log.get(dst.name)
        skin = skin_for(no)
        want = {"skin": skin, "body_only": True} if skin else {"skin": 0}
        if dst.exists() and isinstance(entry, dict) and all(entry.get(k) == v for k, v in want.items()):
            continue
        page, method = up.make_page(SRC_DIR / name, skin)
        page.save(dst)
        log[dst.name] = {"method": method, **want}
        METHOD_LOG.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"  [{i}/{len(items)}] {dst.name}  ({method}" + (f", 体の肌補正 {skin}" if skin else "") + ")")
    return log


# ------------------------------ 肌補正の見比べ ------------------------------
def body_crop_box(im):
    """首から下で、いちばん肌が集まっているあたりの枠。"""
    import numpy as np
    m = body_mask(im.resize((180, 270)))
    m = np.asarray(Image.fromarray((m * 255).astype("uint8")).filter(ImageFilter.BoxBlur(20))).astype(float)
    m[:80] = 0
    y, x = np.unravel_index(m.argmax(), m.shape)
    cw, ch = im.width * 2 // 5, im.height * 2 // 9
    cx = min(max(int((x + 0.5) * im.width / 180), cw // 2), im.width - cw // 2)
    cy = min(max(int((y + 0.5) * im.height / 270), ch // 2), im.height - ch // 2)
    return (cx - cw // 2, cy - ch // 2, cx + cw // 2, cy + ch // 2)


def face_crop_box(im):
    import numpy as np
    faces = kit()._faces(np.ascontiguousarray(np.asarray(im)[:, :, ::-1]))
    if not faces:
        return (im.width // 4, 0, im.width * 3 // 4, im.height // 3)
    x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])
    cx, cy, r = x + fw // 2, y + fh // 2, int(max(fw, fh) * 0.9)
    return (max(cx - r, 0), max(cy - r, 0), min(cx + r, im.width), min(cy + r, im.height))


def make_skin_check(order):
    """SKIN_FIX_ORDERS の写真で、補正前・補正後を顔のアップと体のアップで並べる。"""
    by_no = {no: name for no, _, name in order}
    tile = 600
    rows = []
    up = Upscaler(UPSCALED_DIR)
    for no in SKIN_FIX_ORDERS:
        before, _ = up.make(SRC_DIR / by_no[no], 0)
        after = Image.open(upscaled_path(no, by_no[no])).convert("RGB")
        fb = face_crop_box(before)
        if no in SKIN_CHECK_BOX:
            fx0, fy0, fx1, fy1 = SKIN_CHECK_BOX[no]
            bb = (int(after.width * fx0), int(after.height * fy0), int(after.width * fx1), int(after.height * fy1))
        else:
            bb = body_crop_box(before)
        rows.append((no, [ImageOps.fit(x.crop(box), (tile, tile), Image.LANCZOS)
                          for box in (fb, bb) for x in (before, after)]))
    label_h = 40
    sheet = Image.new("RGB", (tile * 4, (label_h + tile) * len(rows)), "white")
    d = ImageDraw.Draw(sheet)
    font = ImageFont.truetype(COVER_FONTS[0], 22) if Path(COVER_FONTS[0]).exists() else ImageFont.load_default()
    for r, (no, tiles) in enumerate(rows):
        y = r * (label_h + tile)
        for i, t in enumerate(["補正前・顔", "補正後・顔", "補正前・体", "補正後・体"]):
            d.text((i * tile + 10, y + 8), f"{no}番  {t}", fill="black", font=font)
        for i, im in enumerate(tiles):
            sheet.paste(im, (i * tile, y + label_h))
    out = OUT_DIR / "check_skin2.png"
    sheet.save(out)
    return out


# ------------------------------ PDF ------------------------------
def cover_font(size):
    for p in COVER_FONTS:
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


def first_font(paths, size):
    for p in paths:
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


def photo_page(path, size, cover=False):
    with Image.open(path) as im:
        im = ImageOps.fit(im.convert("RGB"), size, Image.LANCZOS)
    if cover:
        font = cover_font(int(size[1] * COVER_FONT_RATIO))
        pos = (size[0] / 2, size[1] * COVER_Y_RATIO)
        # 明るい背景でも読めるよう、白い文字の下にぼかした影を敷く
        shadow = Image.new("L", size, 0)
        ImageDraw.Draw(shadow).text(pos, COVER_TEXT, fill=170, font=font, anchor="mm")
        shadow = shadow.filter(ImageFilter.GaussianBlur(size[0] / 300))
        im = Image.composite(Image.new("RGB", size, "black"), im, shadow)
        ImageDraw.Draw(im).text(pos, COVER_TEXT, fill="white", font=font, anchor="mm")
    return im


def render_page(page, size):
    """page: {"kind": 全面/余白つき1枚/2枚/4枚/扉, "photos": [Path], "title", "chapter", "cover"} を size の画像にする。"""
    kind = page["kind"]
    if kind == "全面":
        return photo_page(page["photos"][0], size, page.get("cover", False))
    k = size[0] / PRINT_PX[0]
    if kind == "扉":
        im = Image.new("RGB", size, DOOR_BG)
        d = ImageDraw.Draw(im)
        cx, cy = size[0] / 2, size[1] / 2
        tfont = first_font(DOOR_FONTS, round(DOOR_TITLE_PX * k))
        d.text((cx, cy - 40 * k), page["title"], fill=DOOR_TITLE_COLOR, font=tfont, anchor="ms")
        descent = tfont.getmetrics()[1]                     # 筆記体の下に伸びる線（y や g）の深さ。どの扉も同じ高さにそろえる
        sub_y = max(cy + 50 * k, cy - 40 * k + descent * 1.0 + 30 * k)
        draw_tracked(d, (cx, sub_y), f"CHAPTER {page['chapter']}", DOOR_SUB_COLOR,
                     first_font(DOOR_SUB_FONTS, round(DOOR_SUB_PX * k)), "mt", DOOR_SUB_TRACKING * k)
        return im
    paper = page.get("paper") or PAPER_COLOR
    im = Image.new("RGB", size, paper)
    for path, (x, y, w, h) in zip(page["photos"], page_boxes(page)):
        box = (round(w * k), round(h * k))
        with Image.open(path) as ph:
            im.paste(ImageOps.fit(ph.convert("RGB"), box, Image.LANCZOS), (round(x * k), round(y * k)))
    if page.get("caption"):
        draw_caption(im, page, paper, k)
    return im


def draw_tracked(d, xy, text, fill, font, anchor, tracking):
    """字間 tracking をあけて1行書く。anchor は Pillow と同じ2文字（横 l/m/r、縦 t/m/s など）。"""
    if not tracking:
        d.text(xy, text, fill=fill, font=font, anchor=anchor)
        return
    widths = [font.getlength(ch) for ch in text]
    total = sum(widths) + tracking * (len(text) - 1)
    x = xy[0] - {"l": 0, "m": total / 2, "r": total}[anchor[0]]
    for ch, w in zip(text, widths):
        d.text((x, xy[1]), ch, fill=fill, font=font, anchor="l" + anchor[1])
        x += w + tracking


def page_boxes(page):
    """写真の枠。ずらし2枚は左ページ（偶数）で左右を反転し、空いた角がいつも外側（綴じ目と反対）に来るようにする。"""
    boxes = LAYOUT_BOXES[page["kind"]]
    if page["kind"] == "ずらし2枚" and page.get("no", 1) % 2 == 0:
        return [(PRINT_PX[0] - x - w, y, w, h) for x, y, w, h in boxes]
    return boxes


def draw_caption(im, page, paper, k):
    """余白に英文を1行。左ページ（偶数）は写真の左端にそろえて左寄せ、右ページ（奇数）は右端にそろえて右寄せ。"""
    boxes = page_boxes(page)
    W, H = PRINT_PX
    even = page.get("no", 0) % 2 == 0
    left = min(b[0] for b in boxes)
    right = max(b[0] + b[2] for b in boxes)
    top = min(b[1] for b in boxes)
    bottom = max(b[1] + b[3] for b in boxes)
    under = page.get("caption_pos") == "下"
    if page["kind"] == "ずらし2枚":                 # 写真のない角に入れる（上は外側の角、下は綴じ目側の角）
        (x1, y1, w1, h1), (x2, y2, w2, h2) = boxes
        if under:
            x, anchor = (right, "rm") if even else (left, "lm")
            y = (y1 + h1 + H) / 2 + 200
        else:
            x, y, anchor = (left, y1 + 90, "lm") if even else (right, y1 + 90, "rm")
    else:
        band = (H - bottom) if under else top
        dy = min(band / 2, CAPTION_EDGE)
        y = H - dy if under else dy
        x, anchor = (left, "lm") if page.get("no", 0) % 2 == 0 else (right, "rm")
    lum = sum(ImageColor.getrgb(paper)) / 3
    color = CAPTION_COLOR_DARK if lum < 100 else CAPTION_COLOR
    draw_tracked(ImageDraw.Draw(im), (x * k, y * k), page["caption"], color,
                 first_font(CAPTION_FONTS, max(round(CAPTION_PX * k), 6)), anchor, CAPTION_TRACKING * k)


def make_pdf(pages, size, quality, out):
    import fitz  # PyMuPDF
    doc = fitz.open()
    w_pt, h_pt = PAGE_INCH[0] * 72, PAGE_INCH[1] * 72
    for p in pages:
        buf = io.BytesIO()
        render_page(p, size).save(buf, "JPEG", quality=quality, dpi=(size[0] / PAGE_INCH[0],) * 2)
        page = doc.new_page(width=w_pt, height=h_pt)
        page.insert_image(page.rect, stream=buf.getvalue())
    doc.save(out, deflate=True)
    n = doc.page_count
    doc.close()
    return n


def make_overview(pages, out):
    """全ページを見開きで並べた一覧（1行に OVERVIEW_COLS ページ。表紙は1ページ目の右側、以降は 偶数=左・奇数=右）。"""
    tw, th, gap, label = 240, 360, 36, 34
    cols = OVERVIEW_COLS
    slots = len(pages) + 1                          # 0番目の枠（表紙の左）は空ける
    rows = (slots + cols - 1) // cols
    W = gap + cols * tw + (cols // 2 - 1) * gap + gap
    sheet = Image.new("RGB", (W, gap + rows * (th + label + gap)), "#DDDCD8")
    d = ImageDraw.Draw(sheet)
    font = first_font(COVER_FONTS, 20)
    for i, p in enumerate(pages):
        slot = i + 1
        col, row = slot % cols, slot // cols
        x = gap + col * tw + (col // 2) * gap       # 見開きの2ページはくっつけ、見開きどうしは離す
        y = gap + row * (th + label + gap)
        sheet.paste(render_page(p, (tw, th)), (x, y))
        name = "表紙" if i == 0 else f"{i + 1}  {p['kind']}"
        d.text((x + 4, y + th + 6), name, fill="#333333", font=font)
    sheet.save(out)
    return out


def load_layout(order, layout_csv=None):
    """LAYOUT_CSV があればそのページ割り、なければ 1ページ1枚。表紙を除いたページのリストを返す。"""
    by_name = {name: upscaled_path(no, name) for no, _, name in order}
    layout_csv = Path(layout_csv or LAYOUT_CSV) if (layout_csv or LAYOUT_CSV) else None
    if layout_csv and layout_csv.exists():
        with open(layout_csv, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        if rows and "種類" in rows[0]:
            pages, chapter, used, errors = [], 0, [], []
            for r in sorted(rows, key=lambda r: int(r["ページ"])):
                kind = r["種類"].strip()
                if kind == "扉":
                    chapter += 1
                    pages.append({"kind": kind, "photos": [], "title": r["扉の文字"].strip(), "chapter": chapter})
                    continue
                names = [r[f"写真{i}"].strip() for i in range(1, 5) if (r.get(f"写真{i}") or "").strip()]
                need = 1 if kind == "全面" else len(LAYOUT_BOXES.get(kind, []))
                if need == 0 or len(names) != need:
                    errors.append(f"{r['ページ']}ページ: 種類「{kind}」なのに写真が {len(names)} 枚")
                missing = [n for n in names if n not in by_name]
                errors += [f"{r['ページ']}ページ: {n} が {ORDER_CSV.name} にありません" for n in missing]
                used += names
                paper = (r.get("余白の色") or "").strip()
                if paper and paper not in PAPER_NAMES and not (paper.startswith("#") and len(paper) == 7):
                    errors.append(f"{r['ページ']}ページ: 余白の色「{paper}」がわかりません（{'・'.join(PAPER_NAMES)} か #RRGGBB）")
                caption = (r.get("英文") or "").strip()
                pos = (r.get("英文の位置") or "下").strip()
                if caption and kind == "全面":
                    errors.append(f"{r['ページ']}ページ: 全面のページには英文を入れられません")
                if caption and pos not in ("上", "下"):
                    errors.append(f"{r['ページ']}ページ: 英文の位置「{pos}」は 上 か 下")
                pages.append({"kind": kind, "photos": [by_name.get(n) for n in names], "no": int(r["ページ"]),
                              "paper": PAPER_NAMES.get(paper, paper) or None, "caption": caption, "caption_pos": pos})
            if errors:
                print("ページ割りに問題があります:")
                for e in errors:
                    print("  ", e)
                sys.exit(1)
            unused = [n for n in by_name if n not in used]
            dup = sorted({n for n in used if used.count(n) > 1})
            print(f"ページ割り: {layout_csv.name}（{len(pages)} ページ、写真 {len(used)} 枚）")
            if unused:
                print(f"  ページ割りに入っていない写真が {len(unused)} 枚あります:", "、".join(unused))
            if dup:
                print("  2回以上使っている写真:", "、".join(dup))
            return pages
    return [{"kind": "全面", "photos": [by_name[name]]} for _, _, name in order]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="PDF まで作る（つけないときは upscaled と check_skin2.png まで）")
    ap.add_argument("--layout", help="LAYOUT_CSV のかわりに使うページ割りの CSV")
    ap.add_argument("--overview-only", action="store_true", help="PDF は作らず、ページの一覧画像だけ作る")
    args = ap.parse_args()

    order = load_order()
    check_sources(order)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    log = upscale_all(order)
    if not (args.all or args.overview_only):
        if SKIN_FIX_ORDERS:
            out = make_skin_check(order)
            print(f"\n見比べ画像: {out}")
        print("確認して、よければ --all をつけてもう一度実行してください（PDF を作ります）。")
        return

    if COVER_IMAGE:
        cover = REPO / COVER_IMAGE
        if not cover.exists():
            print("表紙の画像が見つかりません:", cover)
            sys.exit(1)
        cover_page = {"kind": "全面", "photos": [cover]}
    else:
        cover_page = {"kind": "全面", "photos": [upscaled_path(*order[0][::2])], "cover": True}
    pages = [cover_page] + load_layout(order, args.layout)
    overview_path = OUT_DIR / ("pages_overview.png" if not args.layout else f"pages_overview_{Path(args.layout).stem}.png")
    if args.overview_only:
        print(f"{len(pages)}ページ。ページの一覧: {make_overview(pages, overview_path)}")
        return
    print("\nPDF を作っています…")
    results = []
    for kind, size, q in [("print", PRINT_PX, PRINT_QUALITY), ("view", VIEW_PX, VIEW_QUALITY)]:
        out = OUT_DIR / f"{BOOK_NAME}_{kind}.pdf"
        n = make_pdf(pages, size, q, out)
        results.append((out, n))
    overview = make_overview(pages, overview_path)

    methods = {}
    for no, _, name in order:
        m = log.get(upscaled_path(no, name).name, {}).get("method", "?")
        methods[m] = methods.get(m, 0) + 1
    print("\n=== できあがり ===")
    print("拡大の方法:", "、".join(f"{m} {c}枚" for m, c in methods.items()))
    for out, n in results:
        print(f"{out.name}: {n}ページ, {out.stat().st_size / 1024 / 1024:.1f} MB  ({out})")
    print(f"ページの一覧: {overview}")


if __name__ == "__main__":
    main()
