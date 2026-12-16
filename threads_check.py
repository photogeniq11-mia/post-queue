# -*- coding: utf-8 -*-
"""
Threads の鍵の見張り役（threads-check で毎朝動く。投稿はしない）
- アカウントに届くか、投稿の許可があるかを確かめ、期限を延ばす
- 結果は state/threads.json に書く。公開なので、鍵も返事の文章も書かない
- 困ったときだけ Issue（しくみは token_check.py と同じ）
"""
import json, os, sys, hashlib, datetime, urllib.request, urllib.parse, urllib.error
from pathlib import Path
import token_check as tc

TOKEN = os.environ.get("THREADS_TOKEN", "").strip()
BASE = "https://graph.threads.net"
OUT = Path(__file__).resolve().parent / "state" / "threads.json"
DAYS, WARN = 60, 14


def get(path, **q):
    try:
        with urllib.request.urlopen(f"{BASE}/{path}?" + urllib.parse.urlencode(dict(q, access_token=TOKEN)), timeout=60) as r:
            return json.loads(r.read().decode()), ""
    except urllib.error.HTTPError as e:
        try:
            er = json.loads(e.read().decode(errors="replace"))["error"]
            return None, f"HTTP {e.code}・コード {int(er.get('code', 0))}・{int(er.get('error_subcode') or 0)}"
        except Exception:
            return None, f"HTTP {e.code}"
    except Exception:
        return None, "つながらない"


def main():
    if not TOKEN:
        print("THREADS_TOKEN が空なので、何もしません")
        return 0
    today = datetime.datetime.now(tc.JST).date()
    try:
        old = json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:
        old = {}
    mark = hashlib.sha256(TOKEN.encode()).hexdigest()[:8]  # 鍵を入れかえたことに気づくための印
    if old.get("印") != mark:
        old = {"印": mark, "期限": str(today + datetime.timedelta(days=DAYS))}
    st = {"印": mark, "期限": old["期限"], "確かめた日": str(today)}
    me, e1 = get("v1.0/me", fields="id,username")
    lim, e2 = get("v1.0/me/threads_publishing_limit", fields="quota_usage,config")
    st["アカウント"] = (me or {}).get("username") or f"届かない（{e1}）"
    st["投稿の許可"] = "ある" if lim is not None else f"確かめられない（{e2}）"
    new, e3 = get("refresh_access_token", grant_type="th_refresh_token")
    if new and new.get("access_token") == TOKEN:
        st["期限"] = str(today + datetime.timedelta(seconds=int(new.get("expires_in", 0))))
        st["延長"] = "できた"
    else:  # 別の鍵が返ったときは Secrets を書きかえられないので、今の期限のまま数える
        st["延長"] = "別の鍵が返る（自動では延ばせない）" if new else f"まだ（{e3}）"
    left = (datetime.date.fromisoformat(st["期限"]) - today).days
    print(json.dumps(st, ensure_ascii=False))
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(st, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    todo = "Meta の mia-threads の「ユーザートークン生成ツール」で鍵を作り直し、Secrets の THREADS_TOKEN を入れかえてください。Instagram の投稿には影響しません。"
    tc.sync({
        "threads": None if me and lim is not None else ("⚠ Threads の鍵が使えません", f"アカウント：{st['アカウント']}／投稿の許可：{st['投稿の許可']}\n\n**やること**：{todo}"),
        "threads-expiry": None if left >= WARN else ("⏰ Threads の鍵の期限が近づいています", f"期限は {st['期限']}（あと{left}日）です。\n\n**やること**：{todo}"),
    })
    return 0


if __name__ == "__main__":
    sys.exit(main())
