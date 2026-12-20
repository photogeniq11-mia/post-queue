import csv, os, io, sys
import cv2, numpy as np
from PIL import Image
from pptx import Presentation
from pptx.util import Inches, Pt, Emu
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR

PLAN = '/mnt/project-files/photobook/lei1_ページ割り_案3.csv'
COVER = '/mnt/project-files/photobook/cover/cover_lei1.jpg'
OUT = sys.argv[1] if len(sys.argv) > 1 else '/home/user/bookdraft/lei1_draft.pptx'
TMP = '/home/user/bookdraft/img'
os.makedirs(TMP, exist_ok=True)

local = dict(l.rstrip('\n').split('\t') for l in open('/tmp/upl/local.tsv'))
allnames = [l.split('\t')[0] for l in open('/tmp/upl/ids2.tsv') if l[:3].isdigit()]

def find(fn):
    stem = fn.rsplit('.', 1)[0]
    for n in allnames:
        if stem in n:
            return n
    raise SystemExit('not found ' + fn)

TYPES = {
  "全面": [[0, 0, 100, 100]],
  "余白つき1枚": [[15, 12.2, 70, 70]],
  "小さい1枚": [[30, 25, 40, 40]],
  "2枚": [[8.33, 31.25, 37.5, 37.5], [54.17, 31.25, 37.5, 37.5]],
  "ずらし2枚": [[10, 10, 45, 45], [45, 45, 45, 45]],
  "大小3枚": [[8, 15, 55, 55], [67, 15, 25, 25], [67, 45, 25, 25]],
  "4枚": [[8.33, 8.9, 40, 40], [51.67, 8.9, 40, 40], [8.33, 51.1, 40, 40], [51.67, 51.1, 40, 40]],
  "目元の帯": [[8, 33, 84, 18.7]],
  "顔寄り1枚": [[15, 12.2, 70, 70]],
  "見開き": [[0, 0, 100, 100]],
}
W, H = 6.0, 9.0
BLEED = 0.125
casc = cv2.CascadeClassifier(cv2.data.haarcascades + 'haarcascade_frontalface_default.xml')
nofaces = []

def face(im):
    g = cv2.cvtColor(np.array(im.convert('RGB')), cv2.COLOR_RGB2GRAY)
    f = casc.detectMultiScale(g, 1.1, 5, minSize=(80, 80))
    if len(f) == 0:
        return None
    return max(f, key=lambda r: r[2] * r[3])

def crop(im, kind, name):
    fr = face(im)
    iw, ih = im.size
    if fr is None:
        nofaces.append(name)
        return im
    x, y, w, h = fr
    cx = x + w / 2
    if kind == '顔':
        cw = min(iw, w * 3.2); ch = cw * 1.5
        top = y + h / 2 - ch / 3
    else:  # 目元
        cw = min(iw, w * 1.6); ch = cw / 3
        top = y + h * 0.42 - ch / 2
    left = max(0, min(iw - cw, cx - cw / 2)); top = max(0, min(ih - ch, top))
    return im.crop((int(left), int(top), int(left + cw), int(top + ch)))

def prep(n, kind=''):
    key = n[:3] + ('_' + kind if kind else '')
    out = f'{TMP}/{key}.jpg'
    if not os.path.exists(out):
        im = Image.open(local[n]).convert('RGB')
        if kind:
            im = crop(im, kind, n[:3])
        im.save(out, quality=88)
    return out

def fit_crop(path, bw, bh):
    """return (left,top,right,bottom) crop fractions so the image fills box aspect"""
    iw, ih = Image.open(path).size
    ia, ba = iw / ih, bw / bh
    if ia > ba:
        c = (1 - ba / ia) / 2; return (c, 0, c, 0)
    c = (1 - ia / ba) / 2; return (0, c, 0, c)

prs = Presentation()
prs.slide_width, prs.slide_height = Inches(W), Inches(H)
blank = prs.slide_layouts[6]

def bg(s, black):
    f = s.background.fill; f.solid(); f.fore_color.rgb = RGBColor(0x11, 0x11, 0x11) if black else RGBColor(0xFF, 0xFF, 0xFF)

def pic(s, path, x, y, w, h, crop_lrtb=None):
    p = s.shapes.add_picture(path, Inches(x), Inches(y), Inches(w), Inches(h))
    c = crop_lrtb or fit_crop(path, w, h)
    p.crop_left, p.crop_top, p.crop_right, p.crop_bottom = c
    return p

def placeholder(s, num, x, y, w, h):
    r = s.shapes.add_shape(1, Inches(x), Inches(y), Inches(w), Inches(h))
    r.fill.solid(); r.fill.fore_color.rgb = RGBColor(0xCC, 0xCC, 0xCC); r.line.fill.background()
    tf = r.text_frame; tf.text = f'{num} をここに'
    tf.paragraphs[0].runs[0].font.size = Pt(14); tf.paragraphs[0].runs[0].font.color.rgb = RGBColor(0x44, 0x44, 0x44)

def text(s, t, x, y, w, h, size, color, font, italic=False, align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE):
    tb = s.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame; tf.word_wrap = True; tf.vertical_anchor = anchor
    lines = t.split('\n')
    for i, line in enumerate(lines):
        para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        para.alignment = align
        r = para.add_run(); r.text = line
        r.font.size = Pt(size); r.font.name = font; r.font.italic = italic; r.font.color.rgb = color

def box(rect, full):
    x, y, w, h = rect
    if full:
        return -BLEED, -BLEED, W + 2 * BLEED, H + 2 * BLEED
    return W * x / 100, H * y / 100, W * w / 100, H * h / 100

# cover
s = prs.slides.add_slide(blank); bg(s, True)
pic(s, COVER, -BLEED, -BLEED, W + 2 * BLEED, H + 2 * BLEED)

missing_used = []
for r in csv.DictReader(open(PLAN, encoding='utf-8-sig')):
    t = r['種類']; black = r['余白の色'] == '黒'
    crops = dict(c.split('=') for c in r['切り抜き'].split(';') if '=' in c)
    photos = [r[f'写真{i}'] for i in range(1, 5) if r[f'写真{i}']]
    if t == '見開き':
        n = find(photos[0])
        for half in (0, 1):
            s = prs.slides.add_slide(blank); bg(s, False)
            if n not in local:
                placeholder(s, n[:3] + ('（左半分）' if half == 0 else '（右半分）'), 0, 0, W, H); missing_used.append(n[:3]); continue
            path = prep(n)
            # image spans 2 pages; show the half via crop
            iw, ih = Image.open(path).size
            ia, ba = iw / ih, (2 * W) / H
            if ia > ba:
                c = (1 - ba / ia) / 2; vis = 1 - 2 * c
                l = c + (vis / 2 if half else 0); rgt = 1 - l - vis / 2; tb = (0, 0)
            else:
                cc = (1 - ia / ba) / 2; l = 0.5 if half else 0; rgt = 0 if half else 0.5; tb = (cc, cc)
            x = 0 if half else -BLEED
            pic(s, path, x, -BLEED, W + BLEED, H + 2 * BLEED, (l, tb[0], rgt, tb[1]))
        continue
    s = prs.slides.add_slide(blank); bg(s, black or t in ('扉', '黒無地'))
    if t == '扉':
        text(s, r['扉の文字'], 0.5, H / 2 - 0.5, W - 1, 1, 22, RGBColor(0xEE, 0xEE, 0xEE), 'Montserrat')
        continue
    if t == '黒無地':
        continue
    if t == '奥付':
        text(s, 'lei　1st photo book\n2026\nこの本の人物は AI で作ったバーチャルキャラクターです。\ninstagram @mia.tokyo.freelancer',
             0.6, H - 2.2, W - 1.2, 1.4, 8, RGBColor(0x55, 0x55, 0x55), 'Noto Sans JP', align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.BOTTOM)
        continue
    rects = TYPES.get(t, TYPES['全面'])
    for i, (fn, rect) in enumerate(zip(photos, rects)):
        n = find(fn)
        x, y, w, h = box(rect, t == '全面')
        if n not in local:
            placeholder(s, n[:3], x, y, w, h); missing_used.append(n[:3]); continue
        kind = crops.get(str(i + 1), '')
        if t == '顔寄り1枚' and not kind: kind = '顔'
        pic(s, prep(n, kind), x, y, w, h)
    if r['英文']:
        col = RGBColor(0xDD, 0xDD, 0xDD) if (black or t == '全面') else RGBColor(0x44, 0x44, 0x44)
        yy = H - 1.0 if r['英文の位置'] != '上' else 0.4
        text(s, r['英文'], 0.6, yy, W - 1.2, 0.5, 10, col, 'EB Garamond', italic=True)

prs.save(OUT)
print('slides', len(prs.slides), 'size MB', round(os.path.getsize(OUT) / 1e6, 1))
print('placeholders', missing_used)
print('no face found', nofaces)
