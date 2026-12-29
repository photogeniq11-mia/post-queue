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
