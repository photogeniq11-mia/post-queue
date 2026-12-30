# -*- coding: utf-8 -*-
"""Instagram に実際に出ている最近の投稿を並べ、同じキャプションが重なっていないか見る（読むだけ）"""
import datetime
import publish

JST = datetime.timezone(datetime.timedelta(hours=9))
seen = {}
for m in publish.api("GET", f"{publish.UID}/media", {"fields": "id,caption,timestamp,permalink,media_type,like_count,comments_count", "limit": 20}).get("data", []):
    t = datetime.datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z").astimezone(JST)
    k = publish._key(m.get("caption"))
    seen.setdefault(k, []).append(m)
    print(f"{t:%m/%d %H:%M:%S} {m['media_type']} いいね{m.get('like_count')} コメント{m.get('comments_count')} {m['id']} {m['permalink']} {(m.get('caption') or '')[:24]!r}")
dup = [v for v in seen.values() if len(v) > 1]
print("同じ文の重なり：", [[x["permalink"] for x in v] for v in dup] or "なし")

# 使った回数：24時間の投稿の上限と、問い合わせの使用率（返事のヘッダー）
import json, urllib.parse, urllib.request
try:
    print("投稿の上限：", json.dumps(publish.api("GET", f"{publish.UID}/content_publishing_limit", {"fields": "config,quota_usage"})))
    q = urllib.parse.urlencode({"fields": "id", "access_token": publish.TOKEN})
    with urllib.request.urlopen(f"{publish.HOST}/{publish.UID}?{q}", timeout=30) as r:
        print("使用率：", {k: v for k, v in r.headers.items() if "usage" in k.lower()} or "ヘッダーなし")
except Exception as e:
    print("回数は確かめられませんでした：", str(e).replace(publish.TOKEN, "***")[:300])
