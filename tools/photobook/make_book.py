"""写真集を作るスクリプト（画質上げ → 印刷用PDF・眺める用PDF）。

使い方:
    python tools/photobook/make_book.py          # 確認 → 最初の3枚だけ作って check_before_after.png を出して止まる
    python tools/photobook/make_book.py --all    # 残りも作って PDF を2つ作る

画質上げ:
    幅 1536px 以上の写真 … LANCZOS で 1800×2700 にして軽くシャープ
    それより小さい写真  … Real-ESRGAN x4 で拡大してから 1800×2700 に縮めて保存
    （GPU で Real-ESRGAN が動かなければ LANCZOS＋シャープに自動で切りかえ）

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
CHECK_COUNT = 3              # 先に作って見比べる枚数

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


def upscale_esrgan(exe, src, dst):
    """Real-ESRGAN x4 → PRINT_PX に縮めて保存（4倍の大きな PNG は残さない）。"""
    tmp = dst.with_suffix(".esrgan_tmp.png")
    cmd = [str(exe), "-i", str(src), "-o", str(tmp), "-n", ESRGAN_MODEL, "-s", str(SCALE), "-f", "png"]
    r = subprocess.run(cmd, cwd=exe.parent, capture_output=True)
    try:
        if r.returncode != 0 or not tmp.exists():
            return False
        with Image.open(src) as a, Image.open(tmp) as b:
            if b.size != (a.width * SCALE, a.height * SCALE):
                return False
            to_page_size(b).save(dst)
        return True
    finally:
        tmp.unlink(missing_ok=True)


def upscale_lanczos(src, dst):
    """LANCZOS で PRINT_PX にして、軽くシャープ。"""
    with Image.open(src) as im:
        page = to_page_size(im)
    page.filter(ImageFilter.UnsharpMask(radius=1.2, percent=50, threshold=2)).save(dst)


def upscaled_path(no, name):
    return UPSCALED_DIR / f"{no:03d}_{Path(name).stem}.png"


def upscale_all(items):
    UPSCALED_DIR.mkdir(parents=True, exist_ok=True)
    log = json.loads(METHOD_LOG.read_text(encoding="utf-8")) if METHOD_LOG.exists() else {}
    exe = None
    use_gpu = True
    for i, (no, _, name) in enumerate(items, 1):
        dst = upscaled_path(no, name)
        if dst.exists() and dst.name in log:
            continue
        src = SRC_DIR / name
        method = None
        with Image.open(src) as im:
            big_enough = im.width >= LANCZOS_MIN_WIDTH
        if not big_enough and use_gpu:
            exe = exe or find_esrgan()
            if exe and upscale_esrgan(exe, src, dst):
                method = "Real-ESRGAN"
            else:
                print("  Real-ESRGAN（GPU）が使えなかったので、LANCZOS＋シャープに切りかえます。")
                use_gpu = False
        if method is None:
            upscale_lanczos(src, dst)
            method = "LANCZOS（元が大きい）" if big_enough else "LANCZOS（GPU が使えず代わり）"
        log[dst.name] = method
        METHOD_LOG.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"  [{i}/{len(items)}] {dst.name}  ({method})")
    return log


# ------------------------------ 見比べ ------------------------------
def make_check(items):
    tile_w = 600
    rows = []
    for no, _, name in items:
        before = Image.open(SRC_DIR / name).convert("RGB")
        after = Image.open(upscaled_path(no, name)).convert("RGB")
        tile_h = tile_w * after.height // after.width
        full_b = before.resize((tile_w, tile_h), Image.LANCZOS)
        full_a = after.resize((tile_w, tile_h), Image.LANCZOS)
        # 顔のあたり（上寄りの中央）を拡大して見る
        cw = after.width // 5
        cx, cy = after.width // 2, int(after.height * 0.16)
        box = (cx - cw // 2, cy - cw * 3 // 4, cx + cw // 2, cy + cw * 3 // 4)
        crop_a = after.crop(box).resize((tile_w, tile_h), Image.LANCZOS)
        k = before.width / after.width
        bbox = tuple(int(v * k) for v in box)
        crop_b = before.crop(bbox).resize((tile_w, tile_h), Image.BICUBIC)
        rows.append([full_b, full_a, crop_b, crop_a])
    label_h = 40
    W = tile_w * 4
    H = label_h + sum(r[0].height for r in rows)
    sheet = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(sheet)
    font = ImageFont.truetype(COVER_FONTS[0], 22) if Path(COVER_FONTS[0]).exists() else ImageFont.load_default()
    for i, t in enumerate(["拡大前", "拡大後", "拡大前（顔のあたり）", "拡大後（顔のあたり）"]):
        d.text((i * tile_w + 10, 8), t, fill="black", font=font)
    y = label_h
    for r in rows:
        for i, im in enumerate(r):
            sheet.paste(im, (i * tile_w, y))
        y += r[0].height
    out = OUT_DIR / "check_before_after.png"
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
        first = order[:CHECK_COUNT]
        upscale_all(first)
        out = make_check(first)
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
        m = log.get(upscaled_path(no, name).name, "?")
        methods[m] = methods.get(m, 0) + 1
    print("\n=== できあがり ===")
    print("拡大の方法:", "、".join(f"{m} {c}枚" for m, c in methods.items()))
    for out, n in results:
        print(f"{out.name}: {n}ページ, {out.stat().st_size / 1024 / 1024:.1f} MB  ({out})")


if __name__ == "__main__":
    main()
