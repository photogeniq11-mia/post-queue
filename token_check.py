# -*- coding: utf-8 -*-
"""
トークンの見張り役（GitHub Actions の token-check で毎朝8時に動く）
- IG_TOKEN で IG_USER_ID のアカウントに届くか、投稿の許可があるか、期限まで何日あるかを確かめる
- 問題があるときだけ GitHub の Issue を作り、直ったら一言書いて閉じる。問題がなければ何もしない
- リポジトリは公開なので、Instagram の返事の文章は出さず、エラーの番号だけを出す（トークンが混ざらないように）
"""
import os, sys, json, time, datetime, urllib.request, urllib.parse, urllib.error
from pathlib import Path
from publish import HOST, TOKEN, UID  # 窓口の判定は投稿役と同じものを使う

SETTINGS = Path(__file__).resolve().parent / "kit_settings.json"
JST = datetime.timezone(datetime.timedelta(hours=9))
OWNER = "photogeniq11-mia"
BOT = "github-actions[bot]"
NEED = ("instagram_basic", "instagram_content_publish")
WARN_DAYS = 14
RETRY_SEC = 20
FACEBOOK = "graph.facebook.com" in HOST

REMAKE = ("トークンを作り直して、Secrets の IG_TOKEN と、kit_settings.json の「トークンの期限」を"
          "新しいものに入れかえてください。")


class ApiError(Exception):
    def __init__(self, label, code=None, temporary=False):
        super().__init__(label)
        self.code, self.temporary = code, temporary


def ig(path, params=None):
    url = f"{HOST}/{path}?" + urllib.parse.urlencode(dict(params or {}, access_token=TOKEN))
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            try:
                code = json.loads(e.read().decode(errors="replace"))["error"]["code"]
                code = code if isinstance(code, int) else None
            except Exception:
                code = None
            # 1・2 は Instagram 側の不調、4・17・32 は呼びすぎ。どれも待てば直る
            err = ApiError(f"HTTP {e.code}・コード {code}", code, e.code >= 500 or code in (1, 2, 4, 17, 32))
        except (OSError, ValueError):
            err = ApiError("つながらない、または返事が読めない", temporary=True)
        if not err.temporary or attempt == 2:
            raise err from None
        time.sleep(RETRY_SEC)


# ---------- 確かめる（問題があれば (題名, 本文)、なければ None を返す） ----------
def check_reach():
    title = "🚨 Instagram のアカウントに届きません"
    if not TOKEN or not UID:
        return title, "Secrets の IG_TOKEN か IG_USER_ID が空です。\n\n**やること**：GitHub の Settings → Secrets and variables → Actions で、両方を入れてください。"
    try:
        me = ig(UID, {"fields": "username,followers_count"})
        if me.get("username") and me.get("followers_count") is not None:
            return None
        what, todo = "返事にユーザー名かフォロワー数がありません", "IG_USER_ID が正しいか、トークンの許可が足りているかを確かめてください。"
    except ApiError as e:
        what = str(e)
        if e.code == 190:
            todo = "トークンが無効か、期限切れです。" + REMAKE
        elif e.temporary:
            todo = "Instagram 側の一時的な不調かもしれません。翌朝また確かめて、直っていればこの Issue は自動で閉じます。急ぐときは token-check を手動で動かしてください。"
        else:
            todo = "IG_USER_ID が正しいか、トークンを作ったアカウントがこの Instagram につながっているかを確かめてください。それでも直らなければ、" + REMAKE
    return title, f"今のトークンで、Instagram のアカウントの情報を取れませんでした（{what}）。このままだと投稿が止まるおそれがあります。\n\n**やること**：{todo}"


def granted():
    """許可されている権限の集まり"""
    try:
        return {p.get("permission") for p in ig("me/permissions").get("data", []) if p.get("status") == "granted"}
    except ApiError as e:
        if e.code != 100:
            raise
    # ページのトークンには /me/permissions がないので、トークンの情報から読む
    return set(ig("debug_token", {"input_token": TOKEN}).get("data", {}).get("scopes", []))


def check_permission():
    ok = granted()
    lack = [p for p in NEED if p not in ok]
    if not lack:
        return None
    names = "、".join(f"`{p}`" for p in lack)
    return ("🚨 トークンに投稿の許可がありません",
            f"今のトークンに {names} の許可がありません。このままだと投稿できません。\n\n"
            f"**やること**：Meta の開発者画面で {names} の許可を入れて、{REMAKE}")


def check_expiry(today):
    day = datetime.date.fromisoformat(json.loads(SETTINGS.read_text(encoding="utf-8"))["トークンの期限"])
    left = (day - today).days
    print(f"トークンの期限：{day}（あと{left}日）")
    if left >= WARN_DAYS:
        return None
    state = f"あと{left}日で切れます" if left >= 0 else "切れています"
    return ("⏰ トークンの期限が近いか、切れています",
            f"トークンの期限（{day}）が{state}。切れると投稿が止まります。\n\n**やること**：{REMAKE}")


# ---------- GitHub の Issue ----------
def gh(method, path, payload=None):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}{path}",
        data=json.dumps(payload).encode() if payload is not None else None, method=method,
        headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json",
                 "User-Agent": "mia-token-check"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())


def sync(results):
    """results は {問題の種類: None（問題なし）か (題名, 本文)}。確かめられなかった種類は入れない"""
    q = urllib.parse.urlencode({"state": "open", "creator": BOT, "per_page": 100})
    opened = gh("GET", f"/issues?{q}")
    for kind, problem in results.items():
        mark = f"<!-- token-check:{kind} -->"  # 同じ問題の Issue を見分ける印（画面には出ない）
        # 公開リポジトリなので、ほかの人が書いた Issue は数えない
        mine = [i for i in opened if i["user"]["login"] == BOT and mark in (i.get("body") or "")]
        if problem and mine:
            print(f"{kind}：問題あり（Issue #{mine[0]['number']} がもう開いています）")
        elif problem:
            title, body = problem
            n = gh("POST", "/issues", {"title": title, "body": f"@{OWNER}\n\n{body}\n\n{mark}"})["number"]
            print(f"{kind}：問題あり（Issue #{n} を作りました）")
        else:
            print(f"{kind}：問題なし")
            for i in mine:
                gh("POST", f"/issues/{i['number']}/comments", {"body": "✅ 直ったことを確かめたので、閉じます。"})
                gh("PATCH", f"/issues/{i['number']}", {"state": "closed"})
                print(f"  Issue #{i['number']} を閉じました")


def main():
    results, broken = {"reach": check_reach()}, False
    if FACEBOOK and TOKEN:
        try:
            results["permission"] = check_permission()
        except ApiError as e:
            print(f"許可を確かめられませんでした（{e}）")
            broken = results["reach"] is None  # 届かないときは reach の Issue で知らせるので十分
    if results["reach"] and results.get("permission"):
        del results["reach"]  # 届かない原因は許可なので、Issue は1つにまとめる
    try:
        results["expiry"] = check_expiry(datetime.datetime.now(JST).date())
    except (OSError, ValueError, KeyError, TypeError):
        print("kit_settings.json の「トークンの期限」を読めませんでした（例：2027-02-12）")
        broken = True
    sync(results)
    return 1 if broken else 0  # 確かめること自体ができなかったときは、実行を失敗にして気づけるようにする


if __name__ == "__main__":
    sys.exit(main())
