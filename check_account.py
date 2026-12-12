# Instagram のアカウントの種類を API に問い合わせるだけ（何も投稿しない）
import json, os, urllib.error, urllib.parse, urllib.request

tok = os.environ["IG_TOKEN"].strip()
uid = os.environ.get("IG_USER_ID", "").strip()


def get(base, path, params):
    q = dict(params, access_token=tok)
    try:
        with urllib.request.urlopen(f"{base}/{path}?{urllib.parse.urlencode(q)}", timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        return {"error": e.read().decode(errors="replace")[:500].replace(tok, "***")}


base = "https://graph.instagram.com/v24.0" if tok.startswith("IG") else "https://graph.facebook.com/v24.0"
if tok.startswith("IG"):
    me = get(base, "me", {"fields": "user_id,username,account_type,media_count"})
else:
    me = get(base, uid, {"fields": "username,media_count"})
lim = get(base, f"{uid}/content_publishing_limit", {"fields": "config,quota_usage"})

# ストーリーズの「下書き」だけ作ってみる（公開はしない。下書きは24時間で消える）
repo = os.environ.get("GITHUB_REPOSITORY", "photogeniq11-mia/post-queue")
img = f"https://raw.githubusercontent.com/{repo}/main/story_test.jpg"
q = dict(image_url=img, media_type="STORIES", access_token=tok)
try:
    req = urllib.request.Request(f"{base}/{uid}/media", data=urllib.parse.urlencode(q).encode(), method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        story = json.load(r)
except urllib.error.HTTPError as e:
    story = {"error": e.read().decode(errors="replace")[:500].replace(tok, "***")}

kind = str(me.get("account_type", "")).upper()
if kind == "BUSINESS":
    verdict = "ビジネス → API でストーリーズを出せます"
elif kind in ("MEDIA_CREATOR", "CREATOR"):
    verdict = "クリエイター → API ではストーリーズを出せません"
elif "error" in me:
    verdict = "問い合わせに失敗しました（下のエラーを Claude に見せてください）"
else:
    verdict = "種類が返ってきませんでした（下の結果を Claude に見せてください）"

story_ok = "id" in story
lines = [
    f"- 使っている API：{'Instagram ログイン（graph.instagram.com）' if tok.startswith('IG') else 'Facebook ログイン（graph.facebook.com）'}",
    f"- ストーリーズの下書き作成：{'**できた → API でストーリーズを出せます**（公開はしていません）' if story_ok else '**できなかった**'}",
    "## Instagram アカウントの確認",
    f"- ユーザー名：{me.get('username', '?')}",
    f"- 種類（account_type）：{me.get('account_type', '（なし）')}",
    f"- 判定：**{verdict}**",
    f"- 投稿数：{me.get('media_count', '?')}",
    f"- 投稿の上限（24時間）：{json.dumps(lim, ensure_ascii=False)}",
]
if not story_ok:
    lines.append(f"- ストーリーズのエラー：{story.get('error', story)}")
if "error" in me:
    lines.append(f"- エラー：{me['error']}")
text = "\n".join(lines)
print(text)
summary = os.environ.get("GITHUB_STEP_SUMMARY")
if summary:
    with open(summary, "a", encoding="utf-8") as f:
        f.write(text + "\n")
