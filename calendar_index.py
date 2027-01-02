# -*- coding: utf-8 -*-
"""
Muse Calendar（投稿カレンダーのページ）用に、予約ずみ・投稿ずみ・失敗の一覧と小さい写真を作る（.github/workflows/calendar.yml から呼ばれる）

  ・queue/・done/・failed/ を読むだけ。投稿のしくみには何も書かない
  ・ドライブの Studio の中の「カレンダー用」に置く。ページはこれを読む
      calendar.json        … 一覧（日・時刻・キャラ・場面・キャプション・状態）
      calendar_thumbs.json … 今週の月曜から先の小さい写真（開いたときに読む分。軽くするため、これだけ）
      calendar_thumbs_2026-12.json … 月ごとの、投稿ずみの小さい写真（その月を見たときだけ読む。id は calendar.json の mt）
  ・中身が前と同じなら何もしない。投稿が終わって queue から消えた写真は、前に作ったものか git の履歴から作る
使い方： python calendar_index.py [--check]    試すとき： python calendar_index.py --out <フォルダ>
"""
import base64, hashlib, json, os, re, subprocess, sys, tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FOLDER_NAME, VER = "カレンダー用", "4"
MONTH_FILE = r"calendar_thumbs_(\d{4}-\d\d)\.json"
JST = timezone(timedelta(hours=9))
ROW_DAYS, REG_DAYS, WIDTH = 1500, 120, 260


def entries():
    """→ [(状態, 投稿のフォルダ名, 中身)]"""
    out = []
    for f in sorted(ROOT.glob("queue/*/post.json")):
        out.append(("予約", f.parent.name, f))
    for f in sorted(ROOT.glob("done/*.json")):
        out.append(("済", f.stem, f))
    for f in sorted(ROOT.glob("failed/*.json")) + sorted(ROOT.glob("failed/*/post.json")):
        out.append(("失敗", f.parent.name if f.name == "post.json" else f.stem, f))
    return [(s, n, json.loads(f.read_text(encoding="utf-8"))) for s, n, f in out]


def row(state, name, d):
    try:
        dt = datetime.fromisoformat(d.get("when") or "").astimezone(JST)
    except ValueError:
        return None
    tags = d.get("tags") if isinstance(d.get("tags"), dict) else {}
    ps = name.split("-")
    typ = d.get("type")
    rep = bool(d.get("repost") or (typ not in ("reel", "story") and dt.hour == 19))
    slot = "ph" if d.get("series") == "スマホ" else "19" if rep else "08" if dt.hour < 11 else "12" if typ == "reel" and dt.hour < 15 else "20"  # 12＝TikTok の動画を翌日の昼にインスタへ出す分、ph＝「mia のスマホ」（夜中 1:41 など）
    err = d.get("error")
    return {"f": d.get("folder") or name, "k": dt.strftime("%Y-%m-%d"), "t": dt.strftime("%H:%M"), "s": slot, "st": state,
            "ch": ps[2] if len(ps) > 2 else "", "ty": {"reel": "リール", "story": "ストーリー"}.get(typ, "フィード"), "rep": rep,
            "cap": (d.get("caption") or "").strip(), "sc": tags.get("場所") or "", "o": tags.get("服") or "",
            "u": d.get("permalink") or "", "er": str(err)[:200] if state == "失敗" and err else ""}


def registered(first):
    """まだ投稿になっていない、登録ずみの文 → 予定に出すもの（kit_settings.json の「日ごとの投稿文」と、movie_posts.json の「日」）"""
    out = []
    conf = json.loads((ROOT / "kit_settings.json").read_text(encoding="utf-8")).get("日ごとの投稿文") or {}
    for key, x in conf.items():
        m = re.fullmatch(r"(\d{4}-\d\d-\d\d) (\w+)", key)
        if m and m[1] >= first and isinstance(x, dict):
            out.append({"k": m[1], "s": "20", "ch": m[2], "ti": "", "sc": x.get("場所") or "", "o": "", "cap": x.get("新作") or "", "rcap": x.get("再投稿") or ""})
    mv = ROOT / "movie_posts.json"
    for x in (json.loads(mv.read_text(encoding="utf-8")) if mv.exists() else {}).values():
        if isinstance(x, dict) and str(x.get("日") or "") >= first:
            ch, z = x.get("キャラ") or "", x.get("材料") or {}
            out.append({"k": x["日"], "s": "08", "ch": ch, "ti": re.sub(rf"^{re.escape(ch)}\s+", "", x.get("名前") or ""),
                        "sc": z.get("場所") or "", "o": z.get("服") or "", "cap": x.get("キャプション") or "", "rcap": ""})
    return sorted(out, key=lambda r: (r["k"], r["s"], r["ch"]))


def tiktok(now):
    """TikTok の予約（読むだけ） → ([(行, 名前, 中身)], [予定])。
    tiktok/posts.json と state.json は Buffer に送る分（tiktok_buffer.py）、hand.json は TikTok の画面で手で予約した分。
    手で予約した分は公開されたかを読めないので、時刻を過ぎたら「過」（未確認）にする。Buffer の分も、丸1日たって公開の記録がなければ「過」"""
    base, rows, reg = ROOT / "tiktok", [], []
    get = lambda n, z: json.loads((base / n).read_text(encoding="utf-8")) if (base / n).exists() else z
    state = get("state.json", {})
    for hand, posts in ((False, get("posts.json", [])), (True, get("hand.json", []))):
        for p in posts:
            st = state.get(p["動画"]) or {}
            if p.get("取り消し") or st.get("取り消しずみ"):
                continue
            t, cap = datetime.fromisoformat(p["日時"]).replace(tzinfo=JST), (p.get("文") or "").strip()
            k, ch = t.strftime("%Y-%m-%d"), p.get("キャラ") or "mia"
            title = p.get("題") or cap.split("\n")[0]
            if not hand and not st:  # まだ Buffer に送っていない
                reg.append({"k": k, "s": "tt", "ch": ch, "ti": title, "sc": "", "o": "", "cap": cap, "rcap": ""})
                continue
            link = p.get("公開") if hand else st.get("公開")
            late = now > t + timedelta(minutes=0 if hand else 1440)
            r = {"f": "tt-" + Path(p["動画"]).stem, "k": k, "t": t.strftime("%H:%M"), "s": "tt", "st": "済" if link else "過" if late else "予約",
                 "ch": ch, "ty": "TikTok", "rep": False, "cap": cap, "sc": title, "o": "", "u": link if isinstance(link, str) else "", "er": ""}
            rows.append((r, r["f"], {"file": "tiktok/" + (p.get("絵") or p["動画"])}))
    return rows, reg


def git(*a):
    return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True)


def media(name, d, tmp):
    """もとの写真か動画 → 手元のファイル。なければ None"""
    for m in d.get("media") or []:
        p = ROOT / "queue" / name / m
        if p.exists():
            return p
    one = d.get("file")  # TikTok の動画
    if one and (ROOT / one).exists():
        return ROOT / one
    names = git("log", "--all", "--name-only", "--format=", "--", one or f"queue/{name}/").stdout.decode("utf-8", "replace").split("\n")
    hit = sorted({n for n in names if n and (n == one or re.search(r"/(reel\.mp4|01\.(jpg|jpeg|png))$", n))})
    if not hit:
        return None
    rev = git("log", "--all", "--diff-filter=AM", "-1", "--format=%H", "--", hit[0]).stdout.decode().strip()
    data = git("show", f"{rev}:{hit[0]}").stdout if rev else b""
    if not data:
        return None
    p = Path(tmp) / ("m" + Path(hit[0]).suffix)
    p.write_bytes(data)
    return p


def shot(src, tmp):
    import imageio_ffmpeg
    o = Path(tmp) / "t.webp"
    o.unlink(missing_ok=True)
    seek = ["-ss", "0.3"] if src.suffix == ".mp4" else []
    r = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", *seek, "-i", str(src), "-frames:v", "1",
                        "-vf", f"scale={WIDTH}:-2", "-c:v", "libwebp", "-quality", "54", "-compression_level", "6", str(o)], capture_output=True)
    return base64.b64encode(o.read_bytes()).decode() if r.returncode == 0 and o.exists() else None


class Drive_:
    def __init__(self, check):
        from drive_kit import Drive
        auth = json.loads(os.environ.get("GDRIVE_AUTH") or "{}")
        self.ok = bool(auth.get("refresh_token"))
        if not self.ok:
            return
        self.dr = Drive(auth)
        studio = json.loads((ROOT / "kit_settings.json").read_text(encoding="utf-8"))["写真タブ"]["Studioのフォルダのid"]
        self.fid = self.dr.find(FOLDER_NAME, studio, folder=True) if check else self.dr.folder(FOLDER_NAME, studio)
        self.ids = {f["name"]: f["id"] for f in self.dr.children(self.fid)} if self.fid else {}

    def read(self, name):
        if name not in self.ids:
            return {}
        return json.loads(self.dr.call("GET", f"{self.dr.API}/files/{self.ids[name]}", {"alt": "media"}, want="bytes").decode("utf-8"))

    def write(self, name, obj):
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if name in self.ids:  # 同じファイルの中身だけを入れかえる（id が変わらないように）
            self.dr.call("PATCH", f"{self.dr.UP}/files/{self.ids[name]}", {"uploadType": "media"}, body=raw,
                         headers={"Content-Type": "application/json"})
            return
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / name
            p.write_bytes(raw)
            self.ids[name] = self.dr.upload(p, self.fid, name, "application/json")

    def months(self):
        return {m[1]: i for n, i in self.ids.items() if (m := re.fullmatch(MONTH_FILE, n))}


class Local:
    ok = True

    def __init__(self, d):
        self.d = Path(d)
        self.d.mkdir(parents=True, exist_ok=True)

    def read(self, name):
        p = self.d / name
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    def write(self, name, obj):
        (self.d / name).write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")

    def months(self):
        return {m[1]: p.name for p in self.d.iterdir() if (m := re.fullmatch(MONTH_FILE, p.name))}


def share(th, pairs):
    """再投稿は、3日前の新作と同じ写真。同じファイルに新作があれば「=新作の名前」だけにして軽くする"""
    new = {(r["k"], r["ch"]): r["f"] for r, _, _ in pairs if r["s"] == "20" and r["ty"] != "ストーリー"}
    out = dict(th)
    for r, _, _ in pairs:
        if r["rep"] and r["f"] in th:
            o = new.get(((datetime.fromisoformat(r["k"]) - timedelta(days=3)).strftime("%Y-%m-%d"), r["ch"]))
            if o in th:
                out[r["f"]] = "=" + o
    return out


def unshare(t):
    return {k: t.get(v[1:]) if v[:1] == "=" else v for k, v in t.items()}


def month_hash(names):
    return hashlib.sha256((VER + "|".join(sorted(names))).encode()).hexdigest()[:12]


def keep_months(store, pairs, get, prev):
    """投稿ずみの写真を、月ごとのファイルに分けて残す。中身が変わった月だけ書く → {月: {id, h}}"""
    out = {}
    for mon in sorted({r["k"][:7] for r, _, _ in pairs if r["st"] != "予約"}):
        mine = [p for p in pairs if p[0]["k"][:7] == mon and p[0]["st"] != "予約"]
        h, name, was = month_hash([p[0]["f"] for p in mine]), f"calendar_thumbs_{mon}.json", prev.get(mon) or {}
        if was.get("h") != h or mon not in store.months():
            old = unshare(store.read(name).get("t", {})) if was.get("v") == VER else {}
            t = {p[0]["f"]: old.get(p[0]["f"]) or get(*p) for p in mine}
            store.write(name, {"t": share({k: v for k, v in t.items() if v}, mine)})
            print(f"{mon} の写真を書きました：{len(t)}件")
        out[mon] = {"id": store.months()[mon], "h": h, "v": VER}
    return out


def main():
    check = "--check" in sys.argv
    store = Local(sys.argv[sys.argv.index("--out") + 1]) if "--out" in sys.argv else Drive_(check)
    if not store.ok:
        print("GDRIVE_AUTH が Secrets にないので、何もしません")
        return
    now = datetime.fromisoformat(os.environ["CAL_NOW"]) if "--out" in sys.argv and os.environ.get("CAL_NOW") else datetime.now(JST)
    first = (now - timedelta(days=ROW_DAYS)).strftime("%Y-%m-%d")
    pairs = [(row(*e), e[1], e[2]) for e in entries()]
    try:
        tt, tt_reg = tiktok(now)
    except Exception as e:  # TikTok の記録の書き方が変わっても、Instagram の分は出す
        print("TikTok の予約を読めませんでした：", type(e).__name__)
        tt, tt_reg = [], []
    pairs = sorted((p for p in pairs + tt if p[0] and p[0]["k"] >= first), key=lambda p: (p[0]["k"], p[0]["t"], p[0]["f"]))
    rows = [p[0] for p in pairs]
    try:
        reg = registered((now - timedelta(days=REG_DAYS)).strftime("%Y-%m-%d"))
    except Exception as e:  # 登録の書き方が変わっても、予約ずみ・投稿ずみは出す
        print("登録ずみの文を読めませんでした：", type(e).__name__)
        reg = []
    reg += tt_reg
    sig = hashlib.sha256((VER + json.dumps([rows, reg], ensure_ascii=False, sort_keys=True)).encode()).hexdigest()[:16]
    prev = store.read("calendar.json")
    same = prev.get("sig") == sig
    print(f"一覧 {len(rows)}件・" + ("前と同じ" if same else "変わりました"))
    if check:
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as o:
                o.write(f"work={'0' if same else '1'}\n")
        return
    if same:
        return
    since = (now - timedelta(days=now.weekday())).strftime("%Y-%m-%d")
    before = store.read("calendar_thumbs.json")
    old, made = unshare(before.get("t", {})) if before.get("v") == VER else {}, {}
    with tempfile.TemporaryDirectory() as tmp:
        def get(r, name, d):
            f = r["f"]
            if f in made:
                return made[f]
            t = old.get(f) if r["st"] != "予約" else None  # 予約中は、写真が入れかわることがあるので作り直す
            try:
                src = None if t else media(name, d, tmp)
                t = t or (shot(src, tmp) if src else None)
            except Exception as e:  # 写真が作れなくても、一覧は出す
                print("小さい写真を作れない投稿が1件：", type(e).__name__)
            made[f] = t or old.get(f)
            return made[f]

        th = {p[0]["f"]: get(*p) for p in pairs if p[0]["k"] >= since}
        miss = sum(not v for v in th.values())
        th = {k: v for k, v in th.items() if v}
        try:
            mt = keep_months(store, pairs, get, prev.get("mt") or {})
        except Exception as e:  # 月の写真を書けなくても、一覧は出す（次に変わったときに、また書く）
            print("月ごとの写真を書けませんでした：", type(e).__name__)
            mt = prev.get("mt") or {}
    store.write("calendar_thumbs.json", {"v": VER, "sig": sig, "t": share(th, pairs)})
    store.write("calendar.json", {"v": 1, "sig": sig, "at": now.isoformat(timespec="seconds"), "rows": rows, "reg": reg, "mt": mt})
    print(f"書きました：一覧 {len(rows)}件・最近の写真 {len(th)}枚・写真なし {miss}件")


if __name__ == "__main__":
    main()
