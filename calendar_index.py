# -*- coding: utf-8 -*-
"""
Muse Calendar（投稿カレンダーのページ）用に、予約ずみ・投稿ずみ・失敗の一覧と小さい写真を作る（.github/workflows/calendar.yml から呼ばれる）

  ・queue/・done/・failed/ を読むだけ。投稿のしくみには何も書かない
  ・ドライブの Studio の中の「カレンダー用」に置く。ページはこれを読む
      calendar.json        … 一覧（日・時刻・キャラ・場面・キャプション・状態）
      calendar_thumbs.json … 小さい写真（投稿のフォルダ名ごと）
  ・中身が前と同じなら何もしない。投稿が終わって queue から消えた写真は、前に作ったものか git の履歴から作る
使い方： python calendar_index.py [--check]    試すとき： python calendar_index.py --out <フォルダ>
"""
import base64, hashlib, json, os, re, subprocess, sys, tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FOLDER_NAME, VER = "カレンダー用", "2"
JST = timezone(timedelta(hours=9))
ROW_DAYS, THUMB_DAYS, WIDTH = 120, 42, 280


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
    slot = "19" if rep else "08" if dt.hour < 11 else "20"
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
            out.append({"k": m[1], "s": "20", "ch": m[2], "ti": "", "sc": "", "o": "", "cap": x.get("新作") or "", "rcap": x.get("再投稿") or ""})
    mv = ROOT / "movie_posts.json"
    for x in (json.loads(mv.read_text(encoding="utf-8")) if mv.exists() else {}).values():
        if isinstance(x, dict) and str(x.get("日") or "") >= first:
            ch, z = x.get("キャラ") or "", x.get("材料") or {}
            out.append({"k": x["日"], "s": "08", "ch": ch, "ti": re.sub(rf"^{re.escape(ch)}\s+", "", x.get("名前") or ""),
                        "sc": z.get("場所") or "", "o": z.get("服") or "", "cap": x.get("キャプション") or "", "rcap": ""})
    return sorted(out, key=lambda r: (r["k"], r["s"], r["ch"]))


def git(*a):
    return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True)


def media(name, d, tmp):
    """もとの写真か動画 → 手元のファイル。なければ None"""
    for m in d.get("media") or []:
        p = ROOT / "queue" / name / m
        if p.exists():
            return p
    names = git("log", "--all", "--name-only", "--format=", "--", f"queue/{name}/").stdout.decode("utf-8", "replace").split("\n")
    hit = sorted({n for n in names if re.search(r"/(reel\.mp4|01\.(jpg|jpeg|png))$", n)})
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
    o = Path(tmp) / "t.jpg"
    o.unlink(missing_ok=True)
    seek = ["-ss", "0.3"] if src.suffix == ".mp4" else []
    r = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", *seek, "-i", str(src), "-frames:v", "1",
                        "-vf", f"scale={WIDTH}:-2", "-q:v", "5", str(o)], capture_output=True)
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


def main():
    check = "--check" in sys.argv
    store = Local(sys.argv[sys.argv.index("--out") + 1]) if "--out" in sys.argv else Drive_(check)
    if not store.ok:
        print("GDRIVE_AUTH が Secrets にないので、何もしません")
        return
    now = datetime.now(JST)
    first = (now - timedelta(days=ROW_DAYS)).strftime("%Y-%m-%d")
    pairs = [(row(*e), e[1], e[2]) for e in entries()]
    pairs = sorted((p for p in pairs if p[0] and p[0]["k"] >= first), key=lambda p: (p[0]["k"], p[0]["t"], p[0]["f"]))
    rows = [p[0] for p in pairs]
    try:
        reg = registered(first)
    except Exception as e:  # 登録の書き方が変わっても、予約ずみ・投稿ずみは出す
        print("登録ずみの文を読めませんでした：", type(e).__name__)
        reg = []
    sig = hashlib.sha256((VER + json.dumps([rows, reg], ensure_ascii=False, sort_keys=True)).encode()).hexdigest()[:16]
    same = store.read("calendar.json").get("sig") == sig
    print(f"一覧 {len(rows)}件・" + ("前と同じ" if same else "変わりました"))
    if check:
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as o:
                o.write(f"work={'0' if same else '1'}\n")
        return
    if same:
        return
    since = (now - timedelta(days=THUMB_DAYS)).strftime("%Y-%m-%d")
    old, th, miss = store.read("calendar_thumbs.json").get("t", {}), {}, 0
    with tempfile.TemporaryDirectory() as tmp:
        for r, name, d in pairs:
            if r["k"] < since:
                continue
            if r["st"] != "予約" and old.get(r["f"]):  # 予約中は、写真が入れかわることがあるので作り直す
                th[r["f"]] = old[r["f"]]
                continue
            try:
                src = media(name, d, tmp)
                t = shot(src, tmp) if src else None
            except Exception as e:  # 写真が作れなくても、一覧は出す
                print("小さい写真を作れない投稿が1件：", type(e).__name__)
                t = None
            t = t or old.get(r["f"])
            if t:
                th[r["f"]] = t
            else:
                miss += 1
    store.write("calendar_thumbs.json", {"sig": sig, "t": th})
    store.write("calendar.json", {"v": 1, "sig": sig, "at": now.isoformat(timespec="seconds"), "rows": rows, "reg": reg})
    print(f"書きました：一覧 {len(rows)}件・写真 {len(th)}枚・写真なし {miss}件")


if __name__ == "__main__":
    main()
