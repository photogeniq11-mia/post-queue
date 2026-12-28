# -*- coding: utf-8 -*-
"""
Photo Studio の「写真」タブ用に、小さい写しと一覧を作る（.github/workflows/photo-index.yml から呼ばれる）

  もとの PNG は1枚1MB前後あり、画面で何十枚も並べると重い。そこで、ドライブの Studio の中の各キャラのフォルダにある写真から
  小さい写しを作り、40枚ずつ1つのファイルにまとめて、同じ Studio の中の「写真タブ用」に置く。
  ・index.json ……… 全部の写真の一覧（日付・キャラ・服など。絞りこみに使う）
  ・lei_003.json …… 小さい写しと、写真に入っているプロンプト（40枚ぶん）
  ・もとの写真は動かさない。このリポジトリは公開なので、写真も一覧もここには残さず、ログには枚数だけを出す
  ・一覧にもうある写真は何もしない。ドライブから消した写真は、一覧からも消える
"""
import base64, hashlib, io, json, os, re, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHARS = ["mia", "lei", "hina", "nagi", "karen", "charlotte", "amara", "tsubasa", "eiko", "iori"]
FOLDER_NAME, INDEX = "写真タブ用", "index.json"
PER = 40                # 1つのファイルに入れる枚数
WIDTH, QUALITY = 288, 74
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
    """絞りこみに使うもの：服の名前（わかれば）と、服の説明"""
    import kit_core as k
    p, out = k._norm(pos), {}
    for key, kind in (("o", "outfit"), ("z", "pose"), ("l", "light")):
        name = k._find(kind, p)
        if name:
            out[key] = name
    place = k.place_of(pos) if p else None
    if place:
        out["p"] = place["name"]
    cloth = [c.strip() for c in p.split(",") if GARMENT.search(c)]
    if cloth:
        out["w"] = ", ".join(cloth[:3])[:220]
    return out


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


def plan(index, folders):
    """一覧と、ドライブの今の中身を見くらべる → (足す写真, 消えた写真の id)"""
    have, bad = {x["id"] for x in index["p"]}, index.get("bad", {})
    new = {c: [f for f in fs if f["id"] not in have and bad.get(f["id"], 0) < GIVE_UP] for c, fs in folders.items()}
    now = {f["id"] for fs in folders.values() for f in fs}
    # 読めたフォルダのキャラだけを見る（フォルダが見つからないときに、全部消えたことにしない）
    gone = {x["id"] for x in index["p"] if x["ch"] in folders and x["id"] not in now}
    return {c: v for c, v in new.items() if v}, gone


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
        """→ (ファイルの id, 中身の印)。印が変わったら、画面は読み直す"""
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if name in self.ids:
            self.dr.call("PATCH", f"{self.dr.UP}/files/{self.ids[name]}", {"uploadType": "media"}, body=raw,
                         headers={"Content-Type": "application/json"})
        else:
            with tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp) / name
                p.write_bytes(raw)
                self.ids[name] = self.dr.upload(p, self.fid, name, "application/json")
        return self.ids[name], hashlib.sha1(raw).hexdigest()[:10]


def run(dr, studio, check=False, now=time.time):
    start = now()
    store = Store(dr, studio, make=not check)
    index = store.read(INDEX) or {"v": 1, "packs": {}, "p": [], "bad": {}}
    subs = {f["name"]: f["id"] for f in dr.children(studio) if f["mimeType"].endswith("folder")}
    folders = {c: photos(dr.children(subs[c])) for c in CHARS if c in subs}
    new, gone = plan(index, folders)
    total = sum(map(len, new.values()))
    print(f"足す写真 {total}枚／消えた写真 {len(gone)}枚／一覧 {len(index['p'])}枚")
    if check or not (new or gone):
        return total + len(gone)
    index["p"] = [x for x in index["p"] if x["id"] not in gone]
    dr.token()

    def save():
        index["at"] = datetime.now(JST).isoformat(timespec="seconds")
        index["p"].sort(key=lambda x: (x["d"], x["c"]))
        store.write(INDEX, index)

    def one(f):
        try:
            data = dr.call("GET", f"{dr.API}/files/{f['id']}", {"alt": "media"}, want="bytes")
            return f, small(data)
        except Exception as e:  # 1枚読めなくても、ほかは続ける
            print("読めない写真が1枚ありました：", type(e).__name__)
            return f, None

    done = packs = 0
    with ThreadPoolExecutor(8) as ex:
        for c, todo in new.items():
            names = sorted(n for n in index["packs"] if n.rsplit("_", 1)[0] == c)
            name = names[-1] if names else f"{c}_000"
            body = (store.read(name + ".json") if names else None) or {}
            while todo:
                if len(body) >= PER:
                    name, body = f"{c}_{int(name[-3:]) + 1:03d}", {}
                part, todo = todo[:PER - len(body)], todo[PER - len(body):]
                rows = []
                for f, s in ex.map(one, part):
                    if not s:
                        index["bad"][f["id"]] = index["bad"].get(f["id"], 0) + 1
                        continue
                    body[f["id"]] = s
                    rows.append({"id": f["id"], "ch": c, "d": day_of(f), "c": f["createdTime"], "n": f["name"], "k": name, **facts(s["pos"])})
                if rows:
                    fid, mark = store.write(name + ".json", body)
                    index["packs"][name] = [fid, mark]
                    index["p"] += rows
                    done, packs = done + len(rows), packs + 1
                if packs % 8 == 0:
                    save()
                if now() - start > MAX_MIN * 60:
                    save()
                    print(f"時間になったので、ここまで（{done}枚）。続きは次の回に作ります")
                    return done
    save()
    print(f"写しを作りました：{done}枚")
    return done


def main():
    from drive_kit import Drive
    auth = json.loads(os.environ.get("GDRIVE_AUTH", "{}") or "{}")
    if not auth.get("refresh_token"):
        print("GDRIVE_AUTH が Secrets にないので、何もしません")
        return
    studio = json.loads((ROOT / "kit_settings.json").read_text(encoding="utf-8"))["写真タブ"]["Studioのフォルダのid"]
    check = "--check" in sys.argv
    n = run(Drive(auth), studio, check)
    if check and os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as o:
            o.write(f"work={'1' if n else '0'}\n")


if __name__ == "__main__":
    main()
