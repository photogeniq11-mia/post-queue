"""写真集を作るスクリプト（画質上げ → 印刷用PDF・眺める用PDF）。

使い方:
    python tools/photobook/make_book.py          # 確認 → 肌の面積が大きい5枚で、肌補正の前後を並べた check_skin.png を出して止まる
    python tools/photobook/make_book.py --all    # 全部作って PDF を2つ作る（肌補正の強さが変わったものは作り直す）

画質上げ（1枚ずつ）:
    1. 肌補正（投稿キットの kit_core.smooth_skin、強さ SKIN_STRENGTH）
    2. 拡大して 1800×2700 にそろえる
       幅 1536px 以上の写真 … LANCZOS で 1800×2700 にして軽くシャープ
       それより小さい写真  … Real-ESRGAN x4 で拡大してから 1800×2700 に縮める
       （GPU で Real-ESRGAN が動かなければ LANCZOS＋シャープに自動で切りかえ）
    3. 拡大のあと、もう一度肌補正（強さ SKIN_STRENGTH の半分。拡大で出たざらつきをならす）

2冊目を作るときは、下の「設定」の CSV・出力先・表紙の文字を替えるだけでよい。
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

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

# ============================== 設定 ==============================
HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
PICTURES = Path(os.path.expandvars(r"%USERPROFILE%\Pictures"))

SRC_DIR = PICTURES / "Studio" / "lei"              # 材料の写真
ORDER_CSV = HERE / "lei1_80枚の順番.csv"            # 順番（順番,章,ファイル名,ドライブのid）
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

# 肌補正（投稿キットの kit_core.smooth_skin を使う）。拡大前に SKIN_STRENGTH、拡大後にその半分をかける
SKIN_STRENGTH = 0.45         # 最初は kit_settings.json の「肌補正の強さ」と同じ。0 で補正なし
SKIN_CHECK_PHOTOS = {4: (0.55, 0.72, 0.95, 0.98)}   # 見比べに必ず入れる写真 {順番: 拡大して見る枠（幅・高さに対する割合）}
SKIN_CHECK_CHAPTER = "水着"  # 残りはこの章から、肌の面積が大きい写真を選ぶ
SKIN_CHECK_COUNT = 5         # 見比べの枚数（合計）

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


def upscaled_path(no, name):
    return UPSCALED_DIR / f"{no:03d}_{Path(name).stem}.png"


def upscale_all(items):
    """upscaled フォルダを作る。肌補正の強さが今の SKIN_STRENGTH と違うもの（古いもの）は作り直す。"""
    UPSCALED_DIR.mkdir(parents=True, exist_ok=True)
    log = json.loads(METHOD_LOG.read_text(encoding="utf-8")) if METHOD_LOG.exists() else {}
    up = Upscaler(UPSCALED_DIR)
    for i, (no, _, name) in enumerate(items, 1):
        dst = upscaled_path(no, name)
        entry = log.get(dst.name)
        if dst.exists() and isinstance(entry, dict) and entry.get("skin") == SKIN_STRENGTH:
            continue
        page, method = up.make(SRC_DIR / name, SKIN_STRENGTH)
        page.save(dst)
        log[dst.name] = {"method": method, "skin": SKIN_STRENGTH}
        METHOD_LOG.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"  [{i}/{len(items)}] {dst.name}  ({method}, 肌補正 {SKIN_STRENGTH})")
    return log


# ------------------------------ 肌補正の見比べ ------------------------------
def skin_ratio(im):
    """肌の色に入る画素の割合（kit_core と同じ YCrCb の範囲）。"""
    import numpy as np
    ycc = np.asarray(im.convert("RGB").resize((200, 300)).convert("YCbCr")).astype(int)
    cb, cr = ycc[:, :, 1], ycc[:, :, 2]
    return float(((cr > 135) & (cr < 180) & (cb > 80) & (cb < 135)).mean())


def skin_crop_box(im):
    """首から下で、いちばん肌が集まっているあたりの枠（拡大して見る用）。"""
    import numpy as np
    small = im.convert("RGB").resize((90, 135)).convert("YCbCr")
    ycc = np.asarray(small).astype(int)
    m = ((ycc[:, :, 2] > 135) & (ycc[:, :, 2] < 180) & (ycc[:, :, 1] > 80) & (ycc[:, :, 1] < 135)).astype("uint8") * 255
    m = np.asarray(Image.fromarray(m).filter(ImageFilter.BoxBlur(10))).astype(float)
    m[: int(m.shape[0] * 0.30)] = 0                      # 顔のあたりは外す
    y, x = np.unravel_index(m.argmax(), m.shape)
    cw = im.width // 4
    ch = cw * 3 // 2
    cx = min(max(int((x + 0.5) * im.width / 90), cw // 2), im.width - cw // 2)
    cy = min(max(int((y + 0.5) * im.height / 135), ch // 2), im.height - ch // 2)
    return (cx - cw // 2, cy - ch // 2, cx + cw // 2, cy + ch // 2)


def make_skin_check(order):
    fixed = [(0, no, name) for no, _, name in order if no in SKIN_CHECK_PHOTOS]
    cands = [(no, name) for no, chapter, name in order if chapter == SKIN_CHECK_CHAPTER and no not in SKIN_CHECK_PHOTOS]
    with_ratio = []
    for no, name in cands:
        with Image.open(SRC_DIR / name) as im:
            with_ratio.append((skin_ratio(im), no, name))
    chosen = sorted(with_ratio, reverse=True)[:max(SKIN_CHECK_COUNT - len(fixed), 0)]
    picks = sorted(fixed + chosen, key=lambda t: t[1])
    print("見比べる写真: " + "、".join(f"{no}番" for _, no, _ in picks))

    tmp_dir = OUT_DIR / "_check_skin"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    log = json.loads(METHOD_LOG.read_text(encoding="utf-8")) if METHOD_LOG.exists() else {}
    up = Upscaler(tmp_dir)
    tile_w = 450
    tile_h = tile_w * PRINT_PX[1] // PRINT_PX[0]
    rows = []
    for i, (_, no, name) in enumerate(picks, 1):
        old = upscaled_path(no, name)
        entry = log.get(old.name)
        if old.exists() and (isinstance(entry, str) or (isinstance(entry, dict) and not entry.get("skin"))):
            before = Image.open(old).convert("RGB")        # 補正なしで作ってあるものを使い回す
        else:
            before, _ = up.make(SRC_DIR / name, 0)
        after, method = up.make(SRC_DIR / name, SKIN_STRENGTH)
        if no in SKIN_CHECK_PHOTOS:
            fx0, fy0, fx1, fy1 = SKIN_CHECK_PHOTOS[no]
            box = (int(after.width * fx0), int(after.height * fy0), int(after.width * fx1), int(after.height * fy1))
        else:
            box = skin_crop_box(after)
        rows.append([before.resize((tile_w, tile_h), Image.LANCZOS), after.resize((tile_w, tile_h), Image.LANCZOS),
                     ImageOps.fit(before.crop(box), (tile_w, tile_h), Image.LANCZOS),
                     ImageOps.fit(after.crop(box), (tile_w, tile_h), Image.LANCZOS)])
        print(f"  [{i}/{len(picks)}] {no}番 ({method})")
    shutil.rmtree(tmp_dir, ignore_errors=True)

    label_h = 40
    sheet = Image.new("RGB", (tile_w * 4, label_h + tile_h * len(rows)), "white")
    d = ImageDraw.Draw(sheet)
    font = ImageFont.truetype(COVER_FONTS[0], 22) if Path(COVER_FONTS[0]).exists() else ImageFont.load_default()
    for i, t in enumerate(["補正前", f"補正後（強さ {SKIN_STRENGTH}）", "補正前（肌のアップ）", "補正後（肌のアップ）"]):
        d.text((i * tile_w + 10, 8), t, fill="black", font=font)
    for r, row in enumerate(rows):
        for i, im in enumerate(row):
            sheet.paste(im, (i * tile_w, label_h + r * tile_h))
    out = OUT_DIR / "check_skin.png"
    sheet.save(out)
    return out


# ------------------------------ PDF ------------------------------
def cover_font(size):
    for p in COVER_FONTS:
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


def page_image(path, size, cover=False):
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


def make_pdf(pages, size, quality, out):
    import fitz  # PyMuPDF
    doc = fitz.open()
    w_pt, h_pt = PAGE_INCH[0] * 72, PAGE_INCH[1] * 72
    for path, cover in pages:
        buf = io.BytesIO()
        page_image(path, size, cover).save(buf, "JPEG", quality=quality, dpi=(size[0] / PAGE_INCH[0],) * 2)
        page = doc.new_page(width=w_pt, height=h_pt)
        page.insert_image(page.rect, stream=buf.getvalue())
    doc.save(out, deflate=True)
    n = doc.page_count
    doc.close()
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="残りもすべて拡大して PDF を作る")
    args = ap.parse_args()

    order = load_order()
    check_sources(order)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    if not args.all:
        out = make_skin_check(order)
        print(f"\n見比べ画像: {out}")
        print("肌の感じを確認して、よければ --all をつけてもう一度実行してください。")
        return

    log = upscale_all(order)
    if COVER_IMAGE:
        cover = REPO / COVER_IMAGE
        if not cover.exists():
            print("表紙の画像が見つかりません:", cover)
            sys.exit(1)
        cover_page = (cover, False)
    else:
        cover_page = (upscaled_path(*order[0][::2]), True)
    pages = [cover_page] + [(upscaled_path(no, name), False) for no, _, name in order]
    print("\nPDF を作っています…")
    results = []
    for kind, size, q in [("print", PRINT_PX, PRINT_QUALITY), ("view", VIEW_PX, VIEW_QUALITY)]:
        out = OUT_DIR / f"{BOOK_NAME}_{kind}.pdf"
        n = make_pdf(pages, size, q, out)
        results.append((out, n))

    methods = {}
    for no, _, name in order:
        m = log.get(upscaled_path(no, name).name, {}).get("method", "?")
        methods[m] = methods.get(m, 0) + 1
    print("\n=== できあがり ===")
    print("拡大の方法:", "、".join(f"{m} {c}枚" for m, c in methods.items()))
    for out, n in results:
        print(f"{out.name}: {n}ページ, {out.stat().st_size / 1024 / 1024:.1f} MB  ({out})")


if __name__ == "__main__":
    main()
