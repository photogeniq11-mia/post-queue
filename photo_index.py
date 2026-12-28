# -*- coding: utf-8 -*-
"""
Photo Studio の「写真」タブ用に、小さい写しと一覧を作る（.github/workflows/photo-index.yml から呼ばれる）

  もとの PNG は1枚1MB前後あり、画面で何十枚も並べると重い。そこで、ドライブの Studio の中の各キャラのフォルダにある写真から
  小さい写しを作り、40枚ずつ1つのファイルにまとめて、同じ Studio の中の「写真タブ用」に置く。
  画面は選んでいるキャラの分だけを読むので、一覧もキャラごとに分ける。
  ・index_lei.json … そのキャラの写真の一覧（日付・服など。絞りこみに使う）
  ・lei_s003.json … 小さい写しと、写真に入っているプロンプト（40枚ぶん）
  ・もとの写真は動かさない。このリポジトリは公開なので、写真も一覧もここには残さず、ログには枚数だけを出す
  ・一覧にもうある写真は何もしない。ドライブから消した写真は、一覧からも消える
  ・--tidy を付けると、どの一覧からも使われていない古いファイルを「写真タブ用」のごみ箱に入れる
"""
import base64, io, json, os, re, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHARS = ["mia", "lei", "hina", "nagi", "karen", "charlotte", "amara", "tsubasa", "eiko", "iori"]
FOLDER_NAME = "写真タブ用"
PER = 40                # 1つのファイルに入れる枚数
WIDTH, QUALITY = 240, 68
MAX_MIN = 45            # これより長くなったら、できたところまで残して次の回に続ける
GIVE_UP = 3             # 読めない写真は、この回数でやめる
JST = timezone(timedelta(hours=9))
IMG = (".png", ".jpg", ".jpeg", ".webp")
GARMENT = re.compile(r"bikini|swimsuit|dress|gown|kimono|yukata|suit\b|blazer|shirt|blouse|knit|sweater|cardigan|turtleneck|coat\b|"
                     r"jacket|hoodie|jeans|denim|skirt|pants|trousers|shorts|\btop\b|camisole|apron|uniform", re.I)


def day_of(f):
    """名前の日付（lei_20261228_…）。なければドライブに入った日（日本時間）"""
    m = re.search(r"_(20\d\d)([01]\d)([0-3]\d)_", f["name"])
    if m:
        return "-".join(m.groups())
    t = datetime.fromisoformat(f["createdTime"].replace("Z", "+00:00"))
    return t.astimezone(JST).strftime("%Y-%m-%d")


def photos(files):
    out = [f for f in files if f["name"].lower().endswith(IMG)]
    return sorted(out, key=lambda f: (day_of(f), f["createdTime"], f["name"]))


def words(info):
    """写真に入っている プロンプト・ネガティブ・シード"""
    got = {}
    for key in ("generation_data", "prompt"):
        try:
            got[key] = json.JSONDecoder().raw_decode(str(info.get(key, "")).replace("\x00", "").strip())[0]
        except ValueError:
            pass
    g, nodes = got.get("generation_data"), got.get("prompt")
    g = g if isinstance(g, dict) else {}
    seed = str(g.get("seed", ""))
    if not re.fullmatch(r"\d{3,20}", seed):  # TensorArt は -1 と書く。使ったシードは組み立て図のほうに残る
        seed = ""
        for n in nodes.values() if isinstance(nodes, dict) else []:
            if isinstance(n, dict) and "KSampler" in str(n.get("class_type")):
                s = str((n.get("inputs") or {}).get("seed", ""))
                if re.fullmatch(r"\d{3,20}", s):
                    seed = s
                    break
    return str(g.get("prompt") or ""), str(g.get("negativePrompt") or ""), seed


def facts(pos):
    """絞りこみに使うもの：服の名前（わからなければ、服の説明）。場所やポーズは、画面が写真を開いたときに調べる"""
    import kit_core as k
    p = k._norm(pos)
    name = k._find("outfit", p)
    if name:
        return {"o": name}
    cloth = [c.strip() for c in p.split(",") if GARMENT.search(c)]
    return {"w": ", ".join(cloth[:3])[:160]} if cloth else {}


def small(data):
    """もとの写真 → 小さい写し（JPEG を文字にしたもの）と、入っている言葉"""
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    pos, neg, seed = words(im.info)
    w, h = im.size
    im = im.convert("RGB").resize((WIDTH, max(1, round(h * WIDTH / w))), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=QUALITY)
    return {"t": base64.b64encode(buf.getvalue()).decode(), "w": w, "h": h, "pos": pos, "neg": neg, "seed": seed}


def plan(index, files):
    """そのキャラの一覧と、ドライブの今の中身を見くらべる → (足す写真, 消えた写真の id)"""
    have, bad = {x["id"] for x in index["p"]}, index.get("bad", {})
    new = [f for f in files if f["id"] not in have and bad.get(f["id"], 0) < GIVE_UP]
    return new, have - {f["id"] for f in files}


class Store:
    """「写真タブ用」フォルダの読み書き"""

    def __init__(self, dr, parent, make):
        self.dr, self.fid = dr, (dr.folder if make else lambda n, p: dr.find(n, p, folder=True))(FOLDER_NAME, parent)
        self.ids = {f["name"]: f["id"] for f in dr.children(self.fid)} if self.fid else {}

    def read(self, name):
        if name not in self.ids:
            return None
        raw = self.dr.call("GET", f"{self.dr.API}/files/{self.ids[name]}", {"alt": "media"}, want="bytes")
        return json.loads(raw.decode("utf-8"))

    def write(self, name, obj):
        """→ ファイルの id"""
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if name in self.ids:
            self.dr.call("PATCH", f"{self.dr.UP}/files/{self.ids[name]}", {"uploadType": "media"}, body=raw,
                         headers={"Content-Type": "application/json"})
        else:
            with tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp) / name
                p.write_bytes(raw)
                self.ids[name] = self.dr.upload(p, self.fid, name, "application/json")
        return self.ids[name]


def run(dr, studio, check=False, now=time.time):
    start = now()
    store = Store(dr, studio, make=not check)
    subs = {f["name"]: f["id"] for f in dr.children(studio) if f["mimeType"].endswith("folder")}
    jobs = []
    for c in CHARS:
        if c not in subs:  # フォルダが見つからないキャラは触らない（全部消えたことにしない）
            continue
        index = store.read(f"index_{c}.json") or {"v": 2, "packs": {}, "p": [], "bad": {}}
        jobs.append((c, index, *plan(index, photos(dr.children(subs[c])))))
    total, gone = sum(len(j[2]) for j in jobs), sum(len(j[3]) for j in jobs)
    print(f"足す写真 {total}枚／消えた写真 {gone}枚／一覧 {sum(len(j[1]['p']) for j in jobs)}枚")
    if check or not (total or gone):
        return total + gone
    dr.token()

    def one(f):
        try:
            data = dr.call("GET", f"{dr.API}/files/{f['id']}", {"alt": "media"}, want="bytes")
            return f, small(data)
        except Exception as e:  # 1枚読めなくても、ほかは続ける
            print("読めない写真が1枚ありました：", type(e).__name__)
            return f, None

    done = 0
    with ThreadPoolExecutor(8) as ex:
        for c, index, todo, lost in jobs:
            if not (todo or lost):
                continue
            index["p"] = [x for x in index["p"] if x["id"] not in lost]

            def save():
                index["at"] = datetime.now(JST).isoformat(timespec="seconds")
                index["p"].sort(key=lambda x: (x["d"], x["c"]), reverse=True)  # 新しい順
                store.write(f"index_{c}.json", index)

            name = max(index["packs"], default=f"{c}_s000")
            body = (store.read(name + ".json") if index["packs"] else None) or {}
            packs = 0
            while todo:
                if len(body) >= PER:
                    name, body = f"{c}_s{int(name[-3:]) + 1:03d}", {}
                part, todo = todo[:PER - len(body)], todo[PER - len(body):]
                rows = []
                for f, s in ex.map(one, part):
                    if not s:
                        index["bad"][f["id"]] = index["bad"].get(f["id"], 0) + 1
                        continue
                    body[f["id"]] = s
                    rows.append({"id": f["id"], "d": day_of(f), "c": f["createdTime"], "n": f["name"], "k": name, **facts(s["pos"])})
                if rows:
                    index["packs"][name] = store.write(name + ".json", body)
                    index["p"] += rows
                    done, packs = done + len(rows), packs + 1
                late = now() - start > MAX_MIN * 60
                if late or packs % 8 == 7:
                    save()
                if late:
                    print(f"時間になったので、ここまで（{done}枚）。続きは次の回に作ります")
                    return done
            save()
    print(f"写しを作りました：{done}枚")
    return done


def tidy(dr, studio):
    """どの一覧からも使われていないファイルを、ごみ箱に入れる（30日はドライブのごみ箱から戻せる）"""
    store = Store(dr, studio, make=False)
    index = {f"index_{c}.json": store.read(f"index_{c}.json") for c in CHARS}
    if not all(index.values()):  # 一覧がそろっていないときは、何も捨てない
        print("一覧がそろっていないので、片づけません")
        return 0
    keep = set(index) | {k + ".json" for x in index.values() for k in x["packs"]}
    old = [n for n in store.ids if n not in keep and re.fullmatch(r"index\.json|(?:%s)_s?\d{3}\.json" % "|".join(CHARS), n)]
    for n in old:
        dr.call("PATCH", f"{dr.API}/files/{store.ids[n]}", body={"trashed": True})
    print(f"使っていないファイルを片づけました：{len(old)}個")
    return len(old)


def main():
    from drive_kit import Drive
    auth = json.loads(os.environ.get("GDRIVE_AUTH", "{}") or "{}")
    if not auth.get("refresh_token"):
        print("GDRIVE_AUTH が Secrets にないので、何もしません")
        return
    studio = json.loads((ROOT / "kit_settings.json").read_text(encoding="utf-8"))["写真タブ"]["Studioのフォルダのid"]
    if "--tidy" in sys.argv:
        tidy(Drive(auth), studio)
        return
    check = "--check" in sys.argv
    n = run(Drive(auth), studio, check)
    if check and os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as o:
            o.write(f"work={'1' if n else '0'}\n")


if __name__ == "__main__":
    main()
