# -*- coding: utf-8 -*-
"""
ドライブ版の投稿キット（GitHub Actions で15分ごとに動く）

  ドライブの「mia投稿／月〜日」フォルダを見て、入れてから10分たったものを投稿にする。
  ・その曜日の 20:00 にリール、3日後の 20:00 にフィード（写真のとき）
  ・当日は 19:00 までに入れたら当日、それより後は翌週
  ・ファイル名に「@20270108」の形で日にちを入れると、その日の投稿になる（曜日の合うフォルダに。先の日を早めに予約したいとき）
  ・同じキャラは全部で1本にまとめる。違うキャラが混ざっていたら投稿せずに相談のお知らせ
  ・できあがりはドライブの「できあがり」、元の画像は「済み」、露出で外れたものは「要確認」へ
  ・予約は queue/ に置く（投稿は publish.py の役目）
  ・movie フォルダの6秒動画は、朝8時の追加の1本として予約する（movie_kit.py）

  python drive_kit.py --check   … 仕事があるかだけ調べる（ライブラリ不要）
  python drive_kit.py           … 仕上げて予約する
  python drive_kit.py --sheet   … 投稿一覧だけを最新の queue／done に合わせる（workflow の最後に毎回動かす）
"""
import os, sys, json, time, random, re, hashlib, shutil, tempfile, datetime, subprocess
import urllib.request, urllib.parse, urllib.error
from pathlib import Path
import movie_kit

ROOT = Path(__file__).resolve().parent
CONF = json.loads((ROOT / "kit_settings.json").read_text(encoding="utf-8"))
DC = CONF.get("ドライブ", {})
JST = datetime.timezone(datetime.timedelta(hours=9))
WD = "月火水木金土日"
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp"}
VID_EXT = {".mp4", ".mov"}
FOLDER = "application/vnd.google-apps.folder"
STATE = ROOT / "state" / "drive_state.json"
KIT_VER = "5"  # 直したら上げる。エラーで止めた曜日は、版が変わると自動でやり直す
QUEUE = ROOT / "queue"


# =====================================================================
# Google ドライブ（標準ライブラリだけで REST を呼ぶ）
# =====================================================================
class Drive:
    API = "https://www.googleapis.com/drive/v3"
    UP = "https://www.googleapis.com/upload/drive/v3"

    def __init__(self, auth):
        self.auth = auth
        self._tok, self._exp = None, 0

    def token(self):
        if self._tok and time.time() < self._exp - 60:
            return self._tok
        data = urllib.parse.urlencode({
            "client_id": self.auth["client_id"], "client_secret": self.auth["client_secret"],
            "refresh_token": self.auth["refresh_token"], "grant_type": "refresh_token"}).encode()
        with urllib.request.urlopen("https://oauth2.googleapis.com/token", data, timeout=60) as r:
            j = json.loads(r.read().decode())
        self._tok, self._exp = j["access_token"], time.time() + int(j.get("expires_in", 3600))
        return self._tok

    def call(self, method, url, params=None, body=None, headers=None, want="json"):
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        h = {"Authorization": f"Bearer {self.token()}"}
        h.update(headers or {})
        data = body
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json; charset=UTF-8"
        req = urllib.request.Request(url, data=data, method=method, headers=h)
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=300) as r:
                    if want == "raw":
                        return r
                    if want == "headers":
                        return r.headers
                    txt = r.read().decode() if want == "json" else r.read()
                    return json.loads(txt or "{}") if want == "json" else txt
            except urllib.error.HTTPError as e:
                msg = e.read().decode(errors="replace")[:500]
                if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                    time.sleep(3 * (attempt + 1))
                    continue
                raise RuntimeError(f"Drive {e.code}: {msg}") from None

    def children(self, parent):
        out, page = [], None
        while True:
            p = {"q": f"'{parent}' in parents and trashed=false", "pageSize": 1000,
                 "fields": "nextPageToken,files(id,name,mimeType,createdTime,modifiedTime,size)"}
            if page:
                p["pageToken"] = page
            j = self.call("GET", f"{self.API}/files", p)
            out += j.get("files", [])
            page = j.get("nextPageToken")
            if not page:
                return out

    def find(self, name, parent, folder=None):
        q = f"name='{name.replace(chr(39), chr(92) + chr(39))}' and '{parent}' in parents and trashed=false"
        if folder is True:
            q += f" and mimeType='{FOLDER}'"
        j = self.call("GET", f"{self.API}/files", {"q": q, "fields": "files(id,name,mimeType)"})
        f = j.get("files", [])
        return f[0]["id"] if f else None

    def folder(self, name, parent):
        fid = self.find(name, parent, folder=True)
        if fid:
            return fid
        return self.call("POST", f"{self.API}/files", body={"name": name, "mimeType": FOLDER, "parents": [parent]})["id"]

    def download(self, fid, dest):
        data = self.call("GET", f"{self.API}/files/{fid}", {"alt": "media"}, want="bytes")
        if not data:
            raise RuntimeError(f"ドライブから空のファイルが届きました（{fid}）")
        Path(dest).write_bytes(data)

    def upload(self, path, parent, name=None, mime="application/octet-stream"):
        path = Path(path)
        hd = self.call("POST", f"{self.UP}/files", {"uploadType": "resumable"},
                       body={"name": name or path.name, "parents": [parent]},
                       headers={"X-Upload-Content-Type": mime}, want="headers")
        loc = hd["Location"]
        req = urllib.request.Request(loc, data=path.read_bytes(), method="PUT",
                                     headers={"Content-Type": mime, "Authorization": f"Bearer {self.token()}"})
        with urllib.request.urlopen(req, timeout=600) as r:
            return json.loads(r.read().decode())["id"]

    def move(self, fid, new_parent, old_parent):
        self.call("PATCH", f"{self.API}/files/{fid}", {"addParents": new_parent, "removeParents": old_parent}, body={})

    def put_text(self, name, parent, text):
        raw = text.encode("utf-8")
        fid = self.find(name, parent)
        if fid:
            self.call("PATCH", f"{self.UP}/files/{fid}", {"uploadType": "media"}, body=raw,
                      headers={"Content-Type": "text/plain; charset=UTF-8"})
        else:
            tmp = Path(tempfile.mkdtemp()) / name
            tmp.write_bytes(raw)
            self.upload(tmp, parent, name, "text/plain")

    def get_text(self, name, parent):
        fid = self.find(name, parent)
        if not fid:
            return ""
        return self.call("GET", f"{self.API}/files/{fid}", {"alt": "media"}, want="bytes").decode("utf-8", "replace")


def root_id(dr):
    return os.environ.get("GDRIVE_ROOT_ID") or dr.folder(DC.get("親フォルダ名", "mia投稿"), "root")


def layout(dr):
    """mia投稿／月〜日・できあがり・済み・要確認 をそろえて、その ID を返す"""
    root = root_id(dr)
    ids = {"root": root}
    for n in list(WD) + ["できあがり", "済み", "要確認"]:
        ids[n] = dr.folder(n, root)
    return ids


# =====================================================================
# 時間のルール
# =====================================================================
def ts(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))


def hm(s):
    h, m = s.split(":")
    return datetime.time(int(h), int(m))


def target_day(wd_index, put_at_jst):
    """入れた日時から、その曜日の投稿日を決める（当日は締め切りまでなら当日）"""
    d = put_at_jst.date()
    delta = (wd_index - d.weekday()) % 7
    if delta == 0 and put_at_jst.time() >= hm(DC.get("当日の締め切り", "19:00")):
        delta = 7
    return d + datetime.timedelta(days=delta)


def named_day(files, wd_index, today):
    """ファイル名の「@20270108」で投稿日を決める（全部のファイルが同じ日で、曜日が合い、今日より先のときだけ）。なければ None"""
    days = {(re.search(r"@(\d{8})(?!\d)", f["name"]) or [None, None])[1] for f in files}
    if days == {None}:
        return None
    try:
        d = datetime.datetime.strptime(days.pop() if len(days) == 1 else "", "%Y%m%d").date()
    except ValueError:
        d = None
    if d is None or d.weekday() != wd_index or d <= today:
        raise ValueError("ファイル名の「@日付」が、そろっていないか、曜日と合わないか、今日より先ではありません")
    return d


def order_key(f):
    m = re.match(r"(\d{1,3})[_\-\s]", f["name"])
    return (int(m[1]) if m else 10 ** 6, f["createdTime"], f["name"])


def media_files(items):
    return sorted([f for f in items if f.get("mimeType") != FOLDER and Path(f["name"]).suffix.lower() in IMG_EXT | VID_EXT],
                  key=order_key)


def signature(files):
    return hashlib.sha1(",".join(sorted(f["id"] + f.get("modifiedTime", "") for f in files)).encode()).hexdigest()[:16]


def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(st):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


# =====================================================================
# 投稿一覧（スプレッドシート）：queue／done／failed から毎回作り直す
# =====================================================================
SHEET_NAME = "投稿一覧"
NO_NEW_DAYS = 14  # 何日先まで「新作なし」を調べるか


def days_without_new(new_days, today, ahead=NO_NEW_DAYS):
    """今日から ahead 日先まで（両端を含む）のうち、新作の投稿がない日を返す"""
    days = [today + datetime.timedelta(days=i) for i in range(ahead + 1)]
    return [d for d in days if d not in new_days]


# 投稿一覧の右側に足す数字（stats/insights.json の名前, 見出し）。記録するのは insights.py
NUMS = [("views", "再生"), ("reach", "リーチ"), ("likes", "いいね"), ("saved", "保存"), ("shares", "シェア"), ("avg_watch_sec", "平均視聴秒")]
SLOTS = [("24h", "24時間後"), ("7d", "7日後")]


def load_insights():
    try:
        return json.loads((ROOT / "stats" / "insights.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


TAG_COLS = ("場所", "服", "ポーズ", "光", "表情", "アングル", "テロップ")  # 投稿の材料（あとで数字と結びつける）


def sheet_rows(ins):
    """投稿一覧の行（見出しつき）と、まとめ用の投稿済みのリストを返す"""
    root = Path(__file__).resolve().parent
    rows, posts = [], []
    new_days = set()  # queue／done に新作（再投稿でないもの）がある日
    def add(state, d, name):
        when = datetime.datetime.fromisoformat(d.get("when", "1970-01-01T00:00:00+09:00")).astimezone(JST)
        m = re.match(r"\d{8}-\d{4}-([a-z]+)-(reel|feed|story|carousel)", name)
        who = m[1] if m else ""
        typ = {"reel": "リール", "carousel": "フィード", "image": "フィード", "story": "ストーリー"}.get(d.get("type", ""), d.get("type", ""))
        # 印がなくても、19:00 のフィードは再投稿とみなす
        repost = d.get("repost") is True or (typ == "フィード" and f"{when:%H:%M}" == "19:00")
        extra = d.get("extra") is True  # いつもの新作に足した動画。その日の新作には数えない
        if not repost and not extra and typ != "ストーリー" and not state.startswith("❌"):
            new_days.add(when.date())
        cap = (d.get("caption") or "").split("\n\n#")[0].replace("\n", " ")
        rec = ins.get("posts", {}).get(name, {}) if state.startswith("✅") else {}
        if state.startswith("✅"):
            posts.append({"キャラ": who or "不明", "新作／再投稿": "再投稿" if repost else "追加" if extra else "新作", "種類": typ,
                          "時刻": f"{when:%H}時台", "場所": (d.get("tags") or {}).get("場所") or "不明",
                          "服": (d.get("tags") or {}).get("服") or "不明", "7d": rec.get("7d")})
        rows.append([state, f"{when:%m/%d}({WD[when.weekday()]})", f"{when:%H:%M}", who, typ,
                     "再投稿" if repost else "追加" if extra else "新作",
                     len(d.get("media", [])) or "", cap, d.get("permalink", ""), d.get("error", d.get("last_error", ""))[:120]]
                    + [(d.get("tags") or {}).get(k, "") for k in TAG_COLS]
                    + [rec.get(s, {}).get(k, "") for s, _ in SLOTS for k, _ in NUMS] + [when.isoformat()])
    for sub, state in (("queue", "🟡 予約中"), ("done", "✅ 投稿済み"), ("failed", "❌ 失敗")):
        base = root / sub
        if not base.exists():
            continue
        for x in base.iterdir():
            try:
                if x.is_dir() and (x / "post.json").exists():
                    add(state, json.loads((x / "post.json").read_text(encoding="utf-8")), x.name)
                elif x.suffix == ".json":
                    add(state, json.loads(x.read_text(encoding="utf-8")), x.stem)
            except Exception as e:
                print(f"一覧に入れられませんでした：{x.name}（{e}）")
    for day in days_without_new(new_days, datetime.datetime.now(JST).date()):
        when = datetime.datetime.combine(day, datetime.time(20, 0), JST)
        rows.append(["⬜ 新作なし", f"{when:%m/%d}({WD[when.weekday()]})", f"{when:%H:%M}", "", "", "", "", "", "", ""]
                    + [""] * len(TAG_COLS) + [""] * (len(SLOTS) * len(NUMS)) + [when.isoformat()])
    ahead = ("🟡", "⬜")  # これからの分（予約中と新作なし）は上に、日付と時刻の順で
    up = sorted([r for r in rows if r[0].startswith(ahead)], key=lambda r: r[-1])
    rest = sorted([r for r in rows if not r[0].startswith(ahead)], key=lambda r: r[-1], reverse=True)
    head = ["状態", "日", "時刻", "キャラ", "種類", "新作／再投稿", "枚数", "キャプション", "リンク", "エラー"] + list(TAG_COLS)
    head += [f"{sn} {kn}" for _, sn in SLOTS for _, kn in NUMS]
    return [head] + [r[:-1] for r in up + rest], posts


def summary_rows(ins, posts):
    """まとめ：いちばん上に日ごとのフォロワー数（新しい日が左）、その下に7日後の平均"""
    fol = sorted(ins.get("followers", {}).items())
    diff = [""] + [b[1] - a[1] for a, b in zip(fol, fol[1:])]
    days = [(datetime.date.fromisoformat(k), v, df) for (k, v), df in zip(fol, diff)][::-1]
    rows = [["フォロワー数（日ごと）"],
            ["日"] + [f"{d:%Y/%m/%d}({WD[d.weekday()]})" for d, _, _ in days],
            ["フォロワー数"] + [v for _, v, _ in days],
            ["前の記録との差"] + [df for _, _, df in days]]
    for key, title in (("キャラ", "キャラ別"), ("新作／再投稿", "新作／再投稿別"), ("種類", "リール／フィード別"), ("時刻", "時刻別"), ("場所", "場所別"), ("服", "服別")):
        rows += [[], [f"{title}（7日後の平均）"], [key, "本数"] + [n for _, n in NUMS]]
        for g in sorted({p[key] for p in posts}):
            recs = [p["7d"] for p in posts if p[key] == g and p["7d"]]  # 本数は、7日後の数字がある投稿だけ数える
            row = [g, len(recs)]
            for k, _ in NUMS:
                v = [x[k] for x in recs if x.get(k) is not None]
                row.append(round(sum(v) / len(v), 1) if v else "")
            rows.append(row)
    return rows


def make_xlsx(sheets):
    """[(シート名, 行)] を xlsx にする（標準ライブラリだけ）。見た目は Google スプレッドシートの初期状態に合わせる"""
    import io, zipfile
    from xml.sax.saxutils import escape, quoteattr
    X = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    M = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    P = "http://schemas.openxmlformats.org/package/2006"
    CT = "application/vnd.openxmlformats-officedocument.spreadsheetml"

    def col(i):
        s = ""
        while i >= 0:
            s, i = chr(65 + i % 26) + s, i // 26 - 1
        return s

    def sheet(rows):
        body, links = [], []
        for y, row in enumerate(rows, 1):
            cells = []
            for x, v in enumerate(row):
                ref = f"{col(x)}{y}"
                if v is None or v == "":
                    continue
                if isinstance(v, (int, float)):
                    cells.append(f'<c r="{ref}"><v>{v}</v></c>')
                elif re.fullmatch(r"\d\d:\d\d", v):  # 時刻は、これまでどおり文字ではなく時刻として入れる
                    cells.append(f'<c r="{ref}" s="1"><v>{(int(v[:2]) * 60 + int(v[3:])) / 1440}</v></c>')
                else:
                    link = re.fullmatch(r"https://\S+", v)
                    if link:
                        links.append((ref, v))
                    t = escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", v))
                    cells.append(f'<c r="{ref}"{" s=" + chr(34) + "2" + chr(34) if link else ""} t="inlineStr">'
                                 f'<is><t xml:space="preserve">{t}</t></is></c>')
            body.append(f'<row r="{y}">{"".join(cells)}</row>')
        hl = "".join(f'<hyperlink ref="{ref}" r:id="rId{i}"/>' for i, (ref, _) in enumerate(links, 1))
        xml = (f'{X}<worksheet xmlns="{M}" xmlns:r="{R}"><sheetFormatPr customHeight="1" defaultColWidth="12.63" defaultRowHeight="15.75"/>'
               f'<sheetData>{"".join(body)}</sheetData>{f"<hyperlinks>{hl}</hyperlinks>" if hl else ""}</worksheet>')
        rel = "".join(f'<Relationship Id="rId{i}" Type="{R}/hyperlink" Target={quoteattr(u)} TargetMode="External"/>'
                      for i, (_, u) in enumerate(links, 1))
        return xml, f'{X}<Relationships xmlns="{P}/relationships">{rel}</Relationships>'

    n = range(1, len(sheets) + 1)
    files = {
        "[Content_Types].xml": f'{X}<Types xmlns="{P}/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{CT}.sheet.main+xml"/>'
            f'<Override PartName="/xl/styles.xml" ContentType="{CT}.styles+xml"/>'
            + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="{CT}.worksheet+xml"/>' for i in n) + "</Types>",
        "_rels/.rels": f'{X}<Relationships xmlns="{P}/relationships">'
            f'<Relationship Id="rId1" Type="{R}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'{X}<workbook xmlns="{M}" xmlns:r="{R}"><sheets>'
            + "".join(f'<sheet name={quoteattr(s[0])} sheetId="{i}" r:id="rId{i}"/>' for i, s in zip(n, sheets)) + "</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": f'{X}<Relationships xmlns="{P}/relationships">'
            + "".join(f'<Relationship Id="rId{i}" Type="{R}/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in n)
            + f'<Relationship Id="rId{len(sheets) + 1}" Type="{R}/styles" Target="styles.xml"/></Relationships>',
        # 書式は 0：ふつう、1：時刻、2：リンク
        "xl/styles.xml": f'{X}<styleSheet xmlns="{M}"><numFmts count="1"><numFmt numFmtId="164" formatCode="hh:mm"/></numFmts>'
            '<fonts count="2"><font><sz val="10"/><color rgb="FF000000"/><name val="Arial"/></font>'
            '<font><u/><sz val="10"/><color rgb="FF1155CC"/><name val="Arial"/></font></fonts>'
            '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
            '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="3">'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
            '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>',
    }
    for i, (_, rows) in zip(n, sheets):
        files[f"xl/worksheets/sheet{i}.xml"], files[f"xl/worksheets/_rels/sheet{i}.xml.rels"] = sheet(rows)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


def update_sheet(dr, ids):
    """mia投稿 フォルダに Google スプレッドシート「投稿一覧」を置き、中身が変わったときだけ書きかえる（2枚目は「まとめ」）。できたら True"""
    try:
        ins = load_insights()
        rows, posts = sheet_rows(ins)
        sheets = [(SHEET_NAME, rows), ("まとめ", summary_rows(ins, posts))]
        h = hashlib.sha1(json.dumps(sheets, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
        parent = ids["root"]
        q = f"name='{SHEET_NAME}' and '{parent}' in parents and trashed=false"
        j = dr.call("GET", f"{dr.API}/files", {"q": q, "fields": "files(id,appProperties)"})
        f = (j.get("files") or [None])[0]
        if f and (f.get("appProperties") or {}).get("h") == h:
            print("投稿一覧は最新です")
            return True
        raw = make_xlsx(sheets)
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        old = None
        if f:
            try:
                dr.call("PATCH", f"{dr.UP}/files/{f['id']}", {"uploadType": "media"}, body=raw,
                        headers={"Content-Type": mime})
                dr.call("PATCH", f"{dr.API}/files/{f['id']}", body={"appProperties": {"h": h}})
            except Exception as e:
                print(f"投稿一覧の上書きができなかったので作り直します：{e}")
                old, f = f, None
        if not f:
            bd = "kitsheet" + h
            meta = json.dumps({"name": SHEET_NAME, "parents": [parent], "mimeType": "application/vnd.google-apps.spreadsheet",
                               "appProperties": {"h": h}})
            body = (f"--{bd}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n"
                    f"--{bd}\r\nContent-Type: {mime}\r\n\r\n").encode("utf-8") + raw + f"\r\n--{bd}--".encode()
            dr.call("POST", f"{dr.UP}/files", {"uploadType": "multipart"}, body=body,
                    headers={"Content-Type": f"multipart/related; boundary={bd}"})
            if old:  # 新しいほうができてから、古いほうを消す
                dr.call("DELETE", f"{dr.API}/files/{old['id']}", want="raw")
        print("投稿一覧を書きかえました")
        return True
    except Exception as e:
        print(f"投稿一覧は書きかえられませんでした：{e}")
        return False


def redo(dr, ids):
    """kit_settings.json の「作り直し」：済みフォルダの写真を曜日フォルダに戻して、もう一度仕上げる（済みが空になれば何もしない）"""
    for r in CONF.get("作り直し", []):
        name, w = r.get("済みフォルダ", ""), r.get("曜日", "")
        if not name or w not in ids:
            continue
        fid = dr.find(name, ids["済み"], True)
        if not fid:
            continue
        items = media_files(dr.children(fid))
        for x in items:
            dr.move(x["id"], ids[w], fid)
        if items:
            print(f"作り直し：{name} の {len(items)} 枚を {w} に戻しました")


def find_jobs(dr, ids, now):
    """入れてから待ち時間がたった曜日フォルダを返す（相談中で中身が変わっていないものは除く）"""
    S = load_state()
    st, er = S.get("hold2", {}), S.get("err", {})
    wait = datetime.timedelta(minutes=int(DC.get("入れてから待つ分", 10)))
    jobs = []
    for i, w in enumerate(WD):
        files = media_files(dr.children(ids[w]))
        if not files:
            continue
        latest = max(max(ts(f["createdTime"]), ts(f["modifiedTime"])) for f in files)
        if now - latest < wait:
            print(f"{w}：入れてから{int(DC.get('入れてから待つ分', 10))}分たっていないので、次の見回りで")
            continue
        sig = signature(files)
        if st.get(w) == sig:
            print(f"{w}：相談中（中身が変わったら動きます）")
            continue
        if er.get(w) == sig + ":" + KIT_VER:
            print(f"{w}：エラーで止めています（入れ直すか、キットを直すと動きます）")
            continue
        put_at = max(ts(f["createdTime"]) for f in files).astimezone(JST)
        jobs.append({"wd": w, "wi": i, "files": files, "sig": sig, "put_at": put_at})
    return jobs


# =====================================================================
# 仕上げ
# =====================================================================
def tag_of(day, t, who, kind):
    return f'{day:%Y%m%d}-{t.replace(":", "")}-{who}-{kind}-{random.randint(1000, 9999)}'


def queue_post(day, t, who, kind, files, cap, repost=False, tags=None):
    """queue/<tag>/ に素材と post.json を置く（publish.py が投稿する）"""
    tag = tag_of(day, t, who, "reel" if kind == "reel" else "feed")
    d = QUEUE / tag
    d.mkdir(parents=True)
    media = []
    if kind == "reel":
        shutil.copy2(files[0], d / "reel.mp4")
        media = ["reel.mp4"]
    else:
        for i, f in enumerate(files, 1):
            shutil.copy2(f, d / f"{i:02d}.jpg")
            media.append(f"{i:02d}.jpg")
        kind = "carousel" if len(media) > 1 else "image"
    post = {"when": f"{day:%Y-%m-%d}T{t}:00+09:00", "type": kind, "media": media,
            "caption": cap, "ai_label": CONF.get("AIラベル", True)}
    if kind == "reel" and DC.get("リールをストーリーズにも出す", True):
        post["story"] = True
    if repost:
        post["repost"] = True
    if tags:
        post["tags"] = tags
    (d / "post.json").write_text(json.dumps(post, ensure_ascii=False, indent=2), encoding="utf-8")
    return tag


def log_entry(w, res, lines):
    """一覧.txt に書く1件ぶん。キャプションも全文のせる"""
    ind = lambda t: "\n".join(" " + l for l in t.strip().split("\n"))
    head = f"■ {w}曜フォルダ → {res['who']}（{res['kind']}／場所：{res['scene'] or 'ふつう'}）"
    out = [head, "投稿："] + [" " + l.lstrip() for l in lines if not l.startswith("\n")]
    if res["used"]:
        out += ["使った画像（この順番）："] + [f" {n}" for n in res["used"]]
    out.append("外した画像（露出チェック）：" + ("、".join(res["ng"]) if res["ng"] else "なし"))
    if res["cap_img"]:
        out += ["キャプション：", ind(res["cap_img"])]
    for n, c in res["vcaps"]:
        out += [f"キャプション（動画 {n}）：", ind(c)]
    if res["out"]:
        out.append(f"できあがり：{res['out']}")
    return "\n".join(out)


def label(day, t):
    return f"{day:%m/%d}({WD[day.weekday()]}) {t}"


def planned(day, who):
    """kit_settings.json の「日ごとの投稿文」（例 "2026-12-20 mia"）。なければ空"""
    x = (CONF.get("日ごとの投稿文") or {}).get(f"{day:%Y-%m-%d} {who}")
    return x if isinstance(x, dict) else {}


def process(dr, ids, job, work):
    """1つの曜日フォルダを仕上げる。結果のお知らせ用の dict を返す"""
    import kit_core as K
    K.set_conf(CONF)
    w, files = job["wd"], job["files"]
    t = DC.get("投稿時間", "20:00")
    local = []
    for f in files:
        p = work / f'{len(local):02d}_{f["name"]}'
        dr.download(f["id"], p)
        is_vid = p.suffix.lower() in VID_EXT
        pr = "" if is_vid else K.read_prompt(p)
        local.append({"f": f, "path": p, "video": is_vid, "prompt": pr, "who": K.who_from(pr, f["name"])})

    # 投稿しない印（自分用に作った画像）：1枚でも入っていたら、そのフォルダは投稿せずに知らせる
    marks = [m.lower() for m in K.CONF.get("投稿しない印", [])]
    def is_private(x):
        name = x["f"]["name"].lower()
        if any(m in name for m in marks):
            return True
        if re.search(r"_ok(?![a-z0-9])", name):  # TensorArt で「⬇」を選んで保存したもの（投稿に使ってよい）
            return False
        return any(m in " ".join((x["prompt"] or "").lower().split()) for m in marks)

    private = [x["f"]["name"] for x in local if is_private(x)]
    if private:
        return {"hold": True, "wd": w, "reason": "投稿しない印のある画像が入っているので、投稿を止めました（この画像をフォルダから外すと、残りが投稿されます）",
                "names": private}

    known = {x["who"] for x in local if x["who"]}
    if len(known) > 1:
        return {"hold": True, "wd": w, "reason": f"違うキャラが混ざっています（{'・'.join(sorted(known))}）",
                "names": [f'{x["f"]["name"]}：{x["who"] or "不明"}' for x in local]}
    if not known:
        return {"hold": True, "wd": w, "reason": "誰の画像かわかりませんでした（TensorArt のダウンロードボタンで保存した PNG か、ファイル名に mia／lei／hina／nagi／karen を入れてください）",
                "names": [x["f"]["name"] for x in local]}
    who = known.pop()
    if who in K.CONF.get("まだ出さないキャラ", []):
        return {"hold": True, "wd": w, "reason": f"{who} はまだ登場前なので投稿しません（kit_settings.json の「まだ出さないキャラ」から外すと投稿されます）",
                "names": [x["f"]["name"] for x in local]}
    for x in local:
        x["who"] = who  # キャラ不明の動画などは、同じフォルダのキャラに合わせる

    day = named_day(files, job["wi"], datetime.datetime.now(JST).date()) or target_day(job["wi"], job["put_at"])
    feed_day = day + datetime.timedelta(days=int(DC.get("フィードは何日後", 3)))
    imgs = [x for x in local if not x["video"]]
    vids = [x for x in local if x["video"]]
    strength = CONF.get("肌補正の強さ", 0.45)
    out = work / "out"
    out.mkdir()
    ok, ng = [], []
    import cv2
    for x in imgs:
        img = K.load(x["path"])
        if img is None:
            ng.append(x["f"]["name"] + "（読めない画像）")
            dr.move(x["f"]["id"], ids["要確認"], ids[w])
            continue
        bad, face = K.check(img)
        if bad:
            ng.append(x["f"]["name"])
            dr.move(x["f"]["id"], ids["要確認"], ids[w])
            continue
        ok.append((x, img, face))

    name = f'{day:%m%d}({WD[day.weekday()]})_{t.replace(":", "")}_{who}'
    made, posts, vcaps, oname = [], [], [], None
    prompt0 = ok[0][0]["prompt"] if ok else ""
    swim = any(K.is_swim(x["prompt"]) for x, _, _ in ok)
    plan = planned(day, who)  # 先に決めてある投稿文（リールの文字にも使う）
    cap = plan.get("新作") or K.caption(who, swim, prompt0)
    # 写真に文字は重ねない。文字があると話が伝わる日だけ、投稿文に「"文字": true」を付ける
    hook = K.hook_text(cap) if plan.get("文字") else ""
    if ok:
        jpgs = []
        for i, (x, img, face) in enumerate(ok[:int(DC.get("カルーセルの最大枚数", 10))], 1):
            post = K.finish(K.smooth_skin(K.crop_to(img, 4 / 5, face), strength), (1080, 1350))
            p = out / f"{i:02d}_4x5.jpg"
            K.save_jpg(post, p)
            jpgs.append(p)
        frames = [K.finish(K.smooth_skin(K.crop_to(img, 9 / 16, face), strength), (1080, 1920)) for _, img, face in ok[:int(DC.get("リールに使う枚数", 6))]]
        reel = out / "リール_9x16.mp4"
        bgm = K.make_reel(frames, reel, sec=2.5 if len(frames) > 1 else 5.0, hook=hook)
        if bgm:
            print(f"BGM：{bgm}")
        ft = DC.get("フィードの時間", t)
        fcap = plan.get("再投稿") or K.caption(who, swim, prompt0, avoid=cap)
        tags = K.tags_of(prompt0)
        if plan.get("場所"):   # 登録した場所を先に使う（川沿いの街が「大自然」になるなど、プロンプトからの見分けは大まかなため）
            tags = dict(tags, 場所=plan["場所"])
        queue_post(day, t, who, "reel", [reel], cap, tags=(dict(tags, テロップ=hook) if hook else tags) or None)
        queue_post(feed_day, ft, who, "feed", jpgs, fcap, repost=True, tags=tags or None)
        posts += [f"{label(day, t)} リール（写真{len(frames)}枚から）", f"{label(feed_day, ft)} フィード（写真{len(jpgs)}枚、再投稿）"]
        made += [p.name for p in jpgs] + [reel.name]
    for n, x in enumerate(vids, 1):
        v = out / f"動画{n}_9x16.mp4"
        K.video_9x16(x["path"], v, CONF.get("動画の肌補正の強さ", 0.55))
        vcap = plan.get("新作") or K.caption(who, False, "")
        vcaps.append((x["f"]["name"], vcap))
        queue_post(day, t, who, "reel", [v], vcap)
        posts.append(f"{label(day, t)} リール（動画 {x['f']['name']}）")
        made.append(v.name)
        (out / f"キャプション_動画{n}.txt").write_text(vcap, encoding="utf-8")
    if ok:
        (out / "キャプション.txt").write_text(cap, encoding="utf-8")

    # ドライブへ：できあがり／済み
    if made:
        oname = name if not dr.find(name, ids["できあがり"], True) else f"{name}_{random.randint(10, 99)}"
        od = dr.folder(oname, ids["できあがり"])
        for p in sorted(out.iterdir()):
            if p.suffix.lower() in {".jpg", ".mp4", ".txt"} and not p.stem.endswith("_tmp"):
                mime = {".jpg": "image/jpeg", ".mp4": "video/mp4", ".txt": "text/plain"}[p.suffix.lower()]
                dr.upload(p, od, p.name, mime)
        dd = dr.folder(oname, ids["済み"])
        for x in local:
            if x["video"] or any(x is o[0] for o in ok):
                dr.move(x["f"]["id"], dd, ids[w])
    return {"hold": False, "wd": w, "who": who, "posts": posts, "ng": ng, "caption": cap if ok else (vcap if vids else ""),
            "kind": ("水着" if swim else "服") if ok else "動画", "scene": K.scene_of(prompt0) if ok else None,
            "used": [x["f"]["name"] for x, _, _ in ok], "cap_img": cap if ok else "", "vcaps": vcaps, "out": oname}


# =====================================================================
# お知らせ（GitHub の Issue → 登録アドレスにメール）と記録
# =====================================================================
def notify(title, body, close=True):
    repo, tok = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "")
    if not repo or not tok:
        print("（お知らせは GitHub 上でしか送れません）\n" + title + "\n" + body)
        return
    def gh(method, path, payload):
        req = urllib.request.Request(f"https://api.github.com/repos/{repo}{path}", data=json.dumps(payload).encode(),
                                     method=method, headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json",
                                                             "User-Agent": "mia-drive-kit"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode())
    try:
        iss = gh("POST", "/issues", {"title": title, "body": (f"@{owner}\n\n" if owner else "") + body})
        if close:
            gh("PATCH", f"/issues/{iss['number']}", {"state": "closed"})
    except Exception as e:
        print(f"お知らせを送れませんでした：{e}")


def git_push(msg):
    run = lambda *a, check=True: subprocess.run(list(a), check=check)
    run("git", "config", "user.name", "drive-kit")
    run("git", "config", "user.email", "drive-kit@users.noreply.github.com")
    run("git", "add", "-A")
    if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode == 0:
        return
    run("git", "commit", "-m", msg)
    for i in range(5):
        subprocess.run(["git", "pull", "--rebase"], check=False)
        if subprocess.run(["git", "push"]).returncode == 0:
            return
        time.sleep(5 * (i + 1))
    raise RuntimeError("GitHub に保存できませんでした")


# =====================================================================
def main():
    auth = json.loads(os.environ.get("GDRIVE_AUTH", "{}") or "{}")
    if not auth.get("refresh_token"):
        print("GDRIVE_AUTH が Secrets にないので、何もしません")
        return
    dr = Drive(auth)
    if "--sheet" in sys.argv:
        # 予約や投稿の記録が終わったあとの中身で書く（途中でほかの workflow が push した分も取りこむ）
        subprocess.run(["git", "pull", "--rebase", "--autostash"], check=False)
        if not update_sheet(dr, {"root": root_id(dr)}):
            sys.exit(1)
        return
    ids = layout(dr)
    redo(dr, ids)
    now = datetime.datetime.now(datetime.timezone.utc)
    jobs = find_jobs(dr, ids, now)
    try:  # 6秒動画の都合で、曜日フォルダの写真を止めない
        movies = movie_kit.find_jobs(dr, now)
    except Exception as e:
        print(f"movie フォルダを見られませんでした：{e}")
        movies = []

    if "--check" in sys.argv:
        out = os.environ.get("GITHUB_OUTPUT")
        if out:
            with open(out, "a") as f:
                f.write(f"work={'1' if jobs or movies else '0'}\n")
        print("仕事あり" if jobs or movies else "仕事なし")
        return

    if not jobs and not movies:
        print("仕事なし")
        return
    state = load_state()
    state.pop("hold", None)
    hold = state.setdefault("hold2", {})
    err = state.setdefault("err", {})
    log, done = [], []
    for job in jobs:
        w = job["wd"]
        work = Path(tempfile.mkdtemp(prefix="kit_"))
        try:
            res = process(dr, ids, job, work)
        except Exception as e:
            err[w] = job["sig"] + ":" + KIT_VER
            notify(f"⚠ {w}曜フォルダの仕上げでエラー", f"エラーの内容：\n```\n{str(e)[:1500]}\n```\n\n"
                   "画像はフォルダに残しています。入れ直すか、このお知らせを Claude に見せてください。", close=False)
            log.append(f"■ {w}曜フォルダ：エラー（{str(e)[:200]}）")
            continue
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if res["hold"]:
            hold[w] = job["sig"]
            notify(f"相談：{w}曜フォルダは投稿していません", f"{res['reason']}\n\n" + "\n".join(f"- {n}" for n in res["names"])
                   + "\n\n1人分だけ残すように並べ直すと、次の見回りで動きます。", close=False)
            log.append(f"■ {w}曜フォルダ：相談（{res['reason']}）")
            continue
        hold.pop(w, None)
        err.pop(w, None)
        lines = [f"- {p}" for p in res["posts"]] or ["- （投稿なし）"]
        if res["ng"]:
            lines.append("\n露出チェックで外して「要確認」に移した画像：\n" + "\n".join(f"- {n}" for n in res["ng"]))
        body = f"キャラ：{res['who']}\n\n" + "\n".join(lines) + (f"\n\nキャプション：\n> " + res["caption"].replace("\n", "\n> ") if res["caption"] else "")
        done.append((f"{w}曜 {res['who']}", body))
        log.append(log_entry(w, res, lines))
    save_state(state)
    notes = movie_kit.run(dr, movies, now) if movies else []
    git_push("ドライブから投稿を予約")
    for title, body, close in notes:
        notify(title, body, close)
    for title, body in done:
        notify(f"予約しました：{title}", body)
    if log:
        stamp = datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M")
        old = dr.get_text("一覧.txt", ids["root"])
        dr.put_text("一覧.txt", ids["root"], f"===== {stamp} =====\n" + "\n\n".join(log) + "\n\n" + old)


if __name__ == "__main__":
    main()
