# -*- coding: utf-8 -*-
"""
post-queue の投稿役（GitHub Actions で15分ごとに動く）
queue/<フォルダ>/post.json を読み、予定時刻を過ぎたものを Instagram に投稿する。
"""
import os, sys, json, time, shutil, datetime, subprocess, urllib.request, urllib.parse, urllib.error
from pathlib import Path
import threads_post

TOKEN = os.environ.get("IG_TOKEN", "").strip()
UID = os.environ.get("IG_USER_ID", "").strip()
REPO = os.environ.get("GITHUB_REPOSITORY", "")
BRANCH = os.environ.get("GITHUB_REF_NAME", "main") or "main"
ROOT = Path(__file__).resolve().parent
QUEUE, DONE, FAILED = ROOT / "queue", ROOT / "done", ROOT / "failed"
HOST = "https://graph.instagram.com" if TOKEN.startswith("IG") else "https://graph.facebook.com"
MAX_TRY = 3
EXACT_WAIT = 12  # 「きっかり」の予約は exact.py が出す。この分だけ過ぎても残っていたら、いつもの投稿役が代わりに出す
START = time.time()


def api(method, path, params=None):
    params = dict(params or {})
    params["access_token"] = TOKEN
    url = f"{HOST}/{path}"
    data = None
    if method == "GET":
        url += "?" + urllib.parse.urlencode(params)
    else:
        data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(url, data=data, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        raise RuntimeError(f"{e.code} {body}".replace(TOKEN, "***")) from None  # 記録は公開されるのでトークンを伏せる


def wait_ready(cid, limit):
    t0 = time.time()
    while time.time() - t0 < limit:
        st = api("GET", cid, {"fields": "status_code,status"})
        code = st.get("status_code")
        if code == "FINISHED":
            return
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"メディアの準備に失敗：{st}")
        time.sleep(5)
    raise RuntimeError("メディアの準備が時間内に終わりませんでした")


def url_of(folder, name):
    return f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/queue/{urllib.parse.quote(folder)}/{urllib.parse.quote(name)}"


class Unsure(RuntimeError):
    """投稿の命令はエラーになり、出たかどうかも確かめられなかったとき。もう一度出すと二重投稿になりうるので、やり直さない"""


def _key(text):
    return "".join((text or "").split())


def find_live(cap, since, story=False):
    """since（UTC）よりあとに Instagram に出た、同じキャプションの投稿を探す。なければ None"""
    path = f"{UID}/stories" if story else f"{UID}/media"
    res = api("GET", path, {"fields": "id,caption,timestamp,permalink", "limit": 15})
    hits = []
    for m in res.get("data", []):
        t = datetime.datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
        if t >= since and (story or _key(m.get("caption")) == _key(cap)):
            hits.append((t, m))
    return min(hits, key=lambda x: x[0])[1] if hits else None


def push_out(cid, cap, story=False):
    """公開する。エラーが返っても実際には出ていることがある（12/29 に同じ投稿が3つ並んだ）ので、出たかを確かめてから失敗にする"""
    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=1)
    try:
        return api("POST", f"{UID}/media_publish", {"creation_id": cid}).get("id", "")
    except Exception as e:
        err = e
    print(f"  エラーが返りました。出ているか確かめます：{err}")
    checked = False
    for wait in (10, 20, 40):
        time.sleep(wait)
        try:
            live = find_live(cap, since, story)
            code = api("GET", cid, {"fields": "status_code"}).get("status_code")
            checked = True
        except Exception as e:
            print(f"  確かめられませんでした：{e}")
            continue
        if live:
            print("  エラーでしたが、投稿は出ていました")
            return live["id"]
        if code == "PUBLISHED":
            raise Unsure(f"投稿ずみの印はあるが、一覧に見つからない：{err}")
    if not checked:
        raise Unsure(f"出たかどうか確かめられない：{err}")
    raise err


def publish(folder, post, gate=None):
    """gate があれば、メディアの準備が終わってから公開の直前に呼ぶ（exact.py が時刻まで待つため）"""
    ai = "true" if post.get("ai_label", True) else "false"
    cap = post.get("caption", "")
    kind, media = post["type"], post["media"]
    if kind == "story":  # 写真（又は動画）1つをストーリーズだけに出す（キャプションは出ない）
        key = "video_url" if media[0].lower().endswith((".mp4", ".mov")) else "image_url"
        cid = api("POST", f"{UID}/media", {"media_type": "STORIES", key: url_of(folder, media[0])})["id"]
        wait_ready(cid, 600 if key == "video_url" else 120)
        return push_out(cid, "", story=True), "", None
    if kind == "reel":
        cid = api("POST", f"{UID}/media", {"media_type": "REELS", "video_url": url_of(folder, media[0]),
                                            "caption": cap, "share_to_feed": "true", "is_ai_generated": ai})["id"]
        wait_ready(cid, 600)
    elif kind == "image" or len(media) == 1:
        cid = api("POST", f"{UID}/media", {"image_url": url_of(folder, media[0]), "caption": cap,
                                            "is_ai_generated": ai})["id"]
        wait_ready(cid, 120)
    else:
        kids = []
        for m in media[:10]:
            k = api("POST", f"{UID}/media", {"image_url": url_of(folder, m), "is_carousel_item": "true"})["id"]
            wait_ready(k, 120)
            kids.append(k)
        cid = api("POST", f"{UID}/media", {"media_type": "CAROUSEL", "children": ",".join(kids),
                                            "caption": cap, "is_ai_generated": ai})["id"]
        wait_ready(cid, 120)
    if gate:
        gate()
    mid = push_out(cid, cap)
    link = ""
    try:
        link = api("GET", mid, {"fields": "permalink"}).get("permalink", "")
    except Exception:
        pass
    # リールと同じ動画をストーリーズにも出す（失敗してもリールはそのまま）
    story = None
    if kind == "reel" and post.get("story"):
        try:
            sid = api("POST", f"{UID}/media", {"media_type": "STORIES", "video_url": url_of(folder, media[0])})["id"]
            wait_ready(sid, 600)
            story = {"ok": True, "media_id": push_out(sid, "", story=True)}
            print("  ストーリーズにも出しました")
        except Exception as e:
            story = {"ok": False, "error": str(e)[:800]}
            print(f"  ストーリーズは失敗（リールは出ています）：{e}")
    return mid, link, story


def apply_fixes():
    """kit_settings.json の「予約の手直し」を queue/ に当てる（日時・キャプションの書きかえ、取り消し）"""
    try:
        conf = json.loads((ROOT / "kit_settings.json").read_text(encoding="utf-8"))
    except Exception:
        return False
    changed = False
    for fx in conf.get("予約の手直し", []):
        name = fx.get("フォルダ", "")
        d = QUEUE / name
        pj = d / "post.json"
        if not name or "/" in name or not pj.exists():
            continue
        if fx.get("取り消し"):
            shutil.rmtree(d)
            print(f"取り消しました：{name}")
            changed = True
            continue
        post = json.loads(pj.read_text(encoding="utf-8"))
        new = dict(post)
        if fx.get("日時"):
            new["when"] = fx["日時"]
        if fx.get("キャプション"):
            new["caption"] = fx["キャプション"]
        if new != post:
            pj.write_text(json.dumps(new, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"手直ししました：{name}")
            changed = True
    return changed


def run_one(d, post, now, gate=None):
    """1件を投稿して、done/ か failed/ に記録する。失敗したら queue に残して次の回でやり直す"""
    pj = d / "post.json"
    print(f"投稿します：{d.name}")
    rec = {"folder": d.name, "type": post["type"], "when": post["when"], "caption": post.get("caption", "")}
    if post.get("repost") is True:
        rec["repost"] = True  # 投稿一覧で新作と区別するため
    for k in ("extra", "movie"):  # いつもの新作に足した動画（movie_kit.py）
        if post.get(k):
            rec[k] = post[k]
    if post.get("tags"):
        rec["tags"] = post["tags"]  # 投稿の材料（数字と結びつけるため）
    try:
        # やり直しの前に、前の回で本当は出ていなかったかを見る
        live = find_live(post.get("caption", ""), datetime.datetime.fromisoformat(post["first_try"])) \
            if post.get("first_try") and post["type"] != "story" else None
        if live:
            print("  前の回で、もう出ていました")
            mid, link, story = live["id"], live.get("permalink", ""), None
        else:
            mid, link, story = publish(d.name, post, gate)
        if story is not None:
            rec["story"] = story
        if post["type"] != "story" and time.time() - START < 15 * 60:  # 時間切れで記録を残せず二重投稿になるのを防ぐ
            th = threads_post.send(post, [url_of(d.name, m) for m in post["media"]])
            if th is not None:
                rec["threads"] = th
        rec.update(ok=True, media_id=mid, permalink=link,
                   posted_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
        DONE.mkdir(exist_ok=True)
        (DONE / f"{d.name}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        shutil.rmtree(d)
        print(f"  できました：{link}")
    except Exception as e:
        post["tries"] = post.get("tries", 0) + 1
        post["last_error"] = str(e)[:1500]
        post.setdefault("first_try", (now - datetime.timedelta(minutes=1)).isoformat())
        print(f"  失敗（{post['tries']}回目）：{e}")
        if post["tries"] >= MAX_TRY or isinstance(e, Unsure):  # わからないときは、出しなおさずに知らせる
            FAILED.mkdir(exist_ok=True)
            rec.update(ok=False, error=post["last_error"])
            (FAILED / f"{d.name}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
            shutil.rmtree(d)
        else:
            pj.write_text(json.dumps(post, ensure_ascii=False, indent=2), encoding="utf-8")


def commit():
    subprocess.run(["git", "config", "user.name", "post-bot"], check=True)
    subprocess.run(["git", "config", "user.email", "post-bot@users.noreply.github.com"], check=True)
    subprocess.run(["git", "add", "-A"], check=True)
    subprocess.run(["git", "commit", "-m", "投稿の記録"], check=False)
    subprocess.run(["git", "pull", "--rebase"], check=False)
    subprocess.run(["git", "push"], check=True)


def main():
    if not TOKEN or not UID:
        print("IG_TOKEN / IG_USER_ID が Secrets にありません")
        sys.exit(1)
    now = datetime.datetime.now(datetime.timezone.utc)
    changed = apply_fixes()
    for d in sorted(p for p in QUEUE.iterdir() if p.is_dir()) if QUEUE.exists() else []:
        pj = d / "post.json"
        if not pj.exists():
            continue
        post = json.loads(pj.read_text(encoding="utf-8"))
        when = datetime.datetime.fromisoformat(post["when"])
        if when > now:
            print(f"まだ：{d.name}（{post['when']}）")
            continue
        if post.get("きっかり"):
            if now < when + datetime.timedelta(minutes=EXACT_WAIT):
                print(f"exact.py が出します：{d.name}")
                continue
            # exact.py が出したのに記録だけ残せなかったときに、二重に出さない
            post.setdefault("first_try", (when - datetime.timedelta(minutes=2)).isoformat())
        run_one(d, post, now)
        changed = True
    if changed:
        if os.environ.get("GITHUB_OUTPUT"):  # 変わったときだけ、workflow の最後で投稿一覧を書きかえる
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write("changed=1\n")
        commit()


if __name__ == "__main__":
    main()
