# -*- coding: utf-8 -*-
"""
6秒動画の自動予約（drive_kit.py から15分ごとに呼ばれる）

  ドライブの movie フォルダ（TensorArt の動画の保存先）を見て、6秒の動画だけを投稿にする。
  ・動画のファイルに残っている生成の文と、movie_posts.json に登録した文を見くらべて、どの動画かを決める
  ・9:16 に切る → 露出チェック →（設定で「文字を入れる」が true のときだけ文字）→ 次に空いている朝8時に予約（早くても翌朝）
  ・movie_posts.json の「保留」が true の文は、日にちが決まるまで予約しない。「保留」を消して「日」（2027-01-05 の形）を
    足すと、次の見回りでその日の朝8時に予約する（「日」がなければ、次に空いている朝8時）
  ・登録のない6秒動画、露出チェックで止まった動画は、予約せずにお知らせだけ送る
  ・同じ文で作り直したら、投稿前なら新しいほうに差しかえる（日時はそのまま）
  ・6秒以外（15秒の MV など）は何もしない
  ・movie フォルダのファイルは動かさない。見終わった印は state/movie_state.json に残す

  文の登録：python movie_kit.py --add <動画の文.txt> <id> <キャラ> <画面の文字> <キャプション.txt>
"""
import sys, re, json, random, shutil, hashlib, tempfile, datetime, subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONF = json.loads((ROOT / "kit_settings.json").read_text(encoding="utf-8"))
MC = CONF.get("6秒動画", {})
JST = datetime.timezone(datetime.timedelta(hours=9))
QUEUE, DONE = ROOT / "queue", ROOT / "done"
STATE = ROOT / "state" / "movie_state.json"
POSTS = ROOT / "movie_posts.json"
VER = "1"  # 直したら上げる。エラーで止めた動画は、版が変わると自動でやり直す


def read_json(p):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def write_json(p, d):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------- どの文の動画か ----------
def key_of(text):
    """文の指紋。空白と改行のちがいは無視する（このリポジトリは公開なので、文そのものは置かない）"""
    return hashlib.sha256(re.sub(r"\s+", " ", text).strip().encode()).hexdigest()[:24]


def prompts_in(raw):
    """TensorArt の mp4 に残っている生成の文を全部返す（ComfyUI の組み立て図の prompt）"""
    out = []
    for m in re.finditer(rb'\{"prompt": ?"', raw):
        try:
            top, _ = json.JSONDecoder().raw_decode(raw[m.start():].decode("utf-8", "ignore"))
            for node in json.loads(top["prompt"]).values():
                p = (node.get("inputs") or {}).get("prompt")
                if isinstance(p, str):
                    out.append(p)
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return out


# ---------- 見回り ----------
def find_jobs(dr, now):
    """まだ見ていない動画。保存の途中のものは次の見回りに回す"""
    fid = MC.get("フォルダのid")
    if not fid:
        return []
    seen, posts = read_json(STATE), read_json(POSTS)
    wait = datetime.timedelta(minutes=int(MC.get("入れてから待つ分", 5)))
    jobs = []
    for f in dr.children(fid):
        if not f["name"].lower().endswith(".mp4") or not int(f.get("size", 0)):
            continue
        s = seen.get(f["id"])
        again = s and ((s["結果"] == "エラー" and s.get("版") != VER)
                       or (s["結果"] == "日にち待ち" and not posts.get(s["登録"], {}).get("保留")))
        if s and not again:
            continue
        if now - datetime.datetime.fromisoformat(f["createdTime"].replace("Z", "+00:00")) < wait:
            print(f"movie：{f['name']} は保存したばかりなので、次の見回りで")
            continue
        jobs.append(f)
    return sorted(jobs, key=lambda f: f["createdTime"])


def queued(pid):
    """この文の動画で、まだ投稿されていない予約"""
    for d in sorted(QUEUE.glob("*/post.json")):
        if read_json(d).get("movie") == pid:
            return d.parent
    return None


def next_slot(now, first=None):
    """次に空いている朝8時（早くても翌朝）。first（2027-01-05 の形）があれば、その日から探す"""
    t = MC.get("投稿時間", "08:00")
    used = {read_json(p).get("when", "")[:16] for p in list(QUEUE.glob("*/post.json")) + list(DONE.glob("*.json"))}
    day = now.astimezone(JST).date() + datetime.timedelta(days=1)
    if first:
        day = max(day, datetime.date.fromisoformat(first))
    while f"{day}T{t}" in used:
        day += datetime.timedelta(days=1)
    return day, t


# ---------- 仕上げ ----------
def make(src, dst, telop, sound=None):
    """9:16 に切って文字を入れる。露出チェックで1コマでも引っかかったら False"""
    import cv2, imageio_ffmpeg
    import kit_core as K
    K.set_conf(CONF)
    cap = cv2.VideoCapture(str(src))
    fps, n = cap.get(cv2.CAP_PROP_FPS), int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    faces, chins, i, size = [], [], 0, None
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        size = fr.shape[:2]
        if i % 12 == 0 or i == n - 1:
            bad, face = K.check(fr)
            if bad:
                return False
            if face:
                faces.append(face[0])
                if i >= n - 1.6 * fps:  # 終わりの文字を出すあいだの、あごの位置（画面の高さに対する割合）
                    chins += [(b["box"][1] + b["box"][3]) / fr.shape[0] for b in K._detector.detect(fr) if b["class"].startswith("FACE")]
        i += 1
    h, w = size
    sec = i / fps
    # 横は、顔の位置のまん中に合わせて切る。縦は切らない（頭が切れないように）
    cw, ch = (int(h * 9 / 16) // 2 * 2, h) if w / h > 9 / 16 else (w, int(w * 16 / 9) // 2 * 2)
    cx = sorted(faces)[len(faces) // 2] if faces else w / 2
    x, y = int(min(max(cx - cw / 2, 0), w - cw)), 0

    # 終わりは顔の寄りなので、文字はあごのすぐ下（首から鎖骨）に置く。顔が見つからないときは決めた高さ
    end_pos = min(max(max(chins) + 0.03, 0.4), 0.6) if chins else MC.get("終わりの文字の高さ", 0.765)

    base = f"[0:v]crop={cw}:{ch}:{x}:{y},scale=1080:1920:flags=lanczos,setsar=1"
    enc = ["-map", "[o]", "-map", "0:a:0?", "-c:v", "libx264", "-crf", "17", "-preset", "medium",
           "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", str(dst)]
    if not telop:
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(src),
                        "-filter_complex", base + ",format=yuv420p[o]", *enc], check=True)
        if sound:
            swap_sound(dst, sound, sec)
        return True

    work = Path(tempfile.mkdtemp())
    lines = telop.split("\n")
    size0 = min(int(MC.get("文字の大きさ", 104)), 900 // max(len(s) for s in lines))
    keep = {k: K.CONF.get(k) for k in ("リールの文字の大きさ", "リールの文字の高さ")}
    for name, pos in (("a", MC.get("はじめの文字の高さ", 0.62)), ("b", end_pos)):
        K.CONF.update({"リールの文字の大きさ": size0, "リールの文字の高さ": pos})
        layer = K._hook_layer(telop, 1080, 1920)
        if layer is None:
            raise RuntimeError("文字のフォントが見つかりません")
        cv2.imwrite(str(work / f"{name}.png"), layer)
    K.CONF.update(keep)
    t1, t2 = 2.6, sec - 1.6  # はじめの約3秒と、最後の約1.6秒に文字を出す
    fc = (f"{base}[v];"
          f"[1:v]format=rgba,fade=out:st={t1}:d=0.3:alpha=1[a];[2:v]format=rgba,fade=in:st={t2:.2f}:d=0.25:alpha=1[b];"
          f"[v][a]overlay=enable='lt(t,{t1 + 0.35})'[x];[x][b]overlay=enable='gte(t,{t2:.2f})':shortest=1,format=yuv420p[o]")
    img = lambda p: ["-loop", "1", "-framerate", f"{fps}", "-t", f"{sec + 0.5:.2f}", "-i", str(p)]
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(src), *img(work / "a.png"), *img(work / "b.png"),
                    "-filter_complex", fc, *enc], check=True)
    shutil.rmtree(work, ignore_errors=True)
    if sound:
        swap_sound(dst, sound, sec)
    return True


def swap_sound(mp4, sound, sec):
    """できた動画の音を、sounds/ の音にまるごと入れかえる（終わりの0.6秒で静かに消す）"""
    import imageio_ffmpeg
    tmp = Path(mp4).with_name("sound.mp4")
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(mp4), "-i", str(sound),
                    "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-af", f"apad,afade=out:st={max(sec - 0.6, 0):.2f}:d=0.6",
                    "-c:a", "aac", "-b:a", "192k", "-ac", "2", "-t", f"{sec:.3f}", "-movflags", "+faststart", str(tmp)], check=True)
    tmp.replace(mp4)


def seconds(path):
    import cv2
    c = cv2.VideoCapture(str(path))
    n, fps = c.get(cv2.CAP_PROP_FRAME_COUNT), c.get(cv2.CAP_PROP_FPS)
    if n < 1 or fps < 1:
        raise RuntimeError("動画を開けませんでした（保存の途中か、こわれている可能性があります）")
    return n / fps


def process(f, src, now):
    """1本を見て、(state に残す印, お知らせの題, お知らせの本文, お知らせを閉じるか) を返す"""
    lo, hi = MC.get("秒数", [5, 8])
    sec = seconds(src)
    if not lo <= sec <= hi:
        return {"結果": "対象外", "秒": round(sec, 1)}, None, None, True
    posts = read_json(POSTS)
    keys = {key_of(p) for p in prompts_in(Path(src).read_bytes())}
    pid = next((k for k, v in posts.items() if v["文"] in keys or v.get("前の文") in keys), None)
    if not pid:
        return ({"結果": "登録なし"}, "相談：6秒動画の文が登録されていません",
                f"movie フォルダの `{f['name']}` は、どの文の動画かわからなかったので、予約していません。\n\n"
                "**やること**：投稿したい動画なら、このお知らせを Claude に見せてください。試しの動画なら、そのままで大丈夫です。", False)
    e = posts[pid]
    if e.get("保留"):
        return {"結果": "日にち待ち", "登録": pid}, None, None, True
    old = queued(pid)
    if not old and any(read_json(p).get("movie") == pid for p in DONE.glob("*.json")):
        return ({"結果": "投稿ずみの文", "登録": pid}, f"相談：「{e['名前']}」はもう投稿ずみです",
                f"`{f['name']}` は、もう投稿した動画と同じ文で作られているので、予約していません。\n\n"
                "**やること**：もう一度出したいときだけ、このお知らせを Claude に見せてください。", False)
    out = Path(src).with_name("reel.mp4")
    telop = e.get("画面の文字", "") if MC.get("文字を入れる", False) else ""
    sound = Path(__file__).resolve().parent / "sounds" / e["音"] if e.get("音") else None
    if not make(src, out, telop, sound):
        return ({"結果": "露出チェック", "登録": pid}, "⚠ 6秒動画が露出チェックで止まりました",
                f"`{f['name']}`（{e['名前']}）は、露出チェックに引っかかったコマがあったので、予約していません。"
                + ("\n\n前に予約した動画は、そのまま残っています。" if old else "")
                + "\n\n**やること**：作り直すか、このお知らせを Claude に見せてください。", False)
    if old:
        shutil.copy2(out, old / "reel.mp4")
        when = datetime.datetime.fromisoformat(read_json(old / "post.json")["when"])
        tag, title = old.name, f"差しかえました：{e['名前']}"
    else:
        day, t = next_slot(now, e.get("日"))
        when = datetime.datetime.fromisoformat(f"{day}T{t}:00+09:00")
        tag, title = f"{day:%Y%m%d}-{t.replace(':', '')}-{e['キャラ']}-reel-{random.randint(1000, 9999)}", f"予約しました：{e['名前']}"
        d = QUEUE / tag
        d.mkdir(parents=True)
        shutil.copy2(out, d / "reel.mp4")
        write_json(d / "post.json", {"when": when.isoformat(), "type": "reel", "media": ["reel.mp4"], "caption": e["キャプション"],
                                     "ai_label": CONF.get("AIラベル", True), "story": True, "extra": True, "movie": pid,
                                     "tags": dict(e.get("材料") or {}, **({"テロップ": telop} if telop else {}))})
    return ({"結果": "予約", "登録": pid, "予約": tag}, title,
            f"- {when:%m/%d}（{'月火水木金土日'[when.weekday()]}） {when:%H:%M} 動画リール（{e['キャラ']}、{sec:.1f}秒）\n"
            f"- 画面の文字：{telop or 'なし'}\n\nキャプション：\n> " + e["キャプション"].replace("\n", "\n> "), True)


def run(dr, jobs, now):
    """見つかった動画を順に仕上げる。お知らせは push のあとに送るので、一覧にして返す"""
    st, notes = read_json(STATE), []
    for f in jobs:
        work = Path(tempfile.mkdtemp(prefix="movie_"))
        try:
            dr.download(f["id"], work / "src.mp4")
            mark, title, body, close = process(f, work / "src.mp4", now)
        except Exception as e:
            mark, close = {"結果": "エラー", "版": VER}, False
            title = "⚠ 6秒動画の仕上げでエラー"
            body = f"`{f['name']}`\n\n```\n{str(e)[:1500]}\n```\n\nこのお知らせを Claude に見せてください。動画は movie フォルダに残っています。"
        finally:
            shutil.rmtree(work, ignore_errors=True)
        st[f["id"]] = dict(mark, ファイル=f["name"])
        print(f"movie：{f['name']} → {mark}")
        if title:
            notes.append((title, body, close))
    write_json(STATE, st)
    return notes


if __name__ == "__main__" and "--add" in sys.argv:
    text, pid, who, telop, cap = sys.argv[sys.argv.index("--add") + 1:][:5]
    P = read_json(POSTS)
    P[pid] = dict(P.get(pid) or {"名前": pid}, キャラ=who, 文=key_of(Path(text).read_text(encoding="utf-8")),
                  画面の文字=telop.replace("\\n", "\n"), キャプション=Path(cap).read_text(encoding="utf-8").strip())
    write_json(POSTS, P)
    print(f"登録しました：{pid}")
