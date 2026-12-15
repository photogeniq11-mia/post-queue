# -*- coding: utf-8 -*-
"""
Threads の投稿役（publish.py が Instagram に出したあとに呼ぶ）
- Secrets の THREADS_TOKEN が空なら何もしない
- 失敗しても Instagram の投稿には影響させない（やり直しもしない。二重投稿を防ぐため）
- 止めたいとき：kit_settings.json の「Threads」の「出す」を false にする
"""
import os, re, json, time, urllib.request, urllib.parse, urllib.error
from pathlib import Path

TOKEN = os.environ.get("THREADS_TOKEN", "").strip()
HOST = "https://graph.threads.net/v1.0"
WAIT_SEC, STEP_SEC = 180, 5


def conf():
    try:
        c = json.loads((Path(__file__).resolve().parent / "kit_settings.json").read_text(encoding="utf-8"))
        return c.get("Threads") or {}
    except Exception:
        return {}


def api(method, path, params=None):
    q = urllib.parse.urlencode(dict(params or {}, access_token=TOKEN))
    url, data = f"{HOST}/{path}", None
    if method == "GET":
        url += "?" + q
    else:
        data = q.encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, method=method), timeout=60) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        raise RuntimeError(f"{e.code} {body}".replace(TOKEN, "***")) from None  # 記録は公開なのでトークンを伏せる


def text_of(caption):
    """ハッシュタグは #AIモデル だけ残す。500文字まで"""
    body = re.sub(r"[ \t　]*#[^\s#]+", "", caption).strip()
    tag = "\n\n#AIモデル"
    return body[:500 - len(tag)] + tag


def wait_ready(cid):
    t0 = time.time()
    while time.time() - t0 < WAIT_SEC:
        st = api("GET", cid, {"fields": "status,error_message"})
        if st.get("status") == "FINISHED":
            return
        if st.get("status") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"メディアの準備に失敗：{st.get('error_message')}")
        time.sleep(STEP_SEC)
    raise RuntimeError("メディアの準備が時間内に終わりませんでした")


def item(url, **extra):
    video = url.lower().endswith((".mp4", ".mov"))
    p = {"media_type": "VIDEO", "video_url": url} if video else {"media_type": "IMAGE", "image_url": url}
    cid = api("POST", "me/threads", {**p, **extra})["id"]
    wait_ready(cid)
    return cid


def send(post, urls):
    """出したら記録（dict）、出さないときは None"""
    c = conf()
    if not TOKEN or c.get("出す", True) is False:
        return None
    if post.get("repost") is True and c.get("再投稿も出す", True) is False:
        return None
    try:
        last = {"text": text_of(post.get("caption", "")),
                "is_made_with_ai": "true" if post.get("ai_label", True) else "false"}
        if len(urls) == 1:
            cid = item(urls[0], **last)
        else:
            kids = [item(u, is_carousel_item="true") for u in urls[:20]]
            cid = api("POST", "me/threads", {"media_type": "CAROUSEL", "children": ",".join(kids), **last})["id"]
            wait_ready(cid)
        mid = api("POST", "me/threads_publish", {"creation_id": cid}).get("id", "")
        rec = {"ok": True, "media_id": mid}
        try:
            rec["permalink"] = api("GET", mid, {"fields": "permalink"}).get("permalink", "")
        except Exception:
            pass
        print("  Threads にも出しました")
        return rec
    except Exception as e:
        msg = str(e).replace(TOKEN, "***")[:800]
        print(f"  Threads は失敗（Instagram は出ています）：{msg}")
        return {"ok": False, "error": msg}
