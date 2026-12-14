# -*- coding: utf-8 -*-
"""
投稿（リール・フィード）の数字とフォロワー数を stats/insights.json に記録する。
GitHub Actions（insights）で3時間ごとに動く。
- 投稿ごとに「24時間後」と「7日後」の2回。過ぎてしまった分は、今の数字で埋めて late の印をつける
- フォロワー数は1日1回（日本時間の日付ごと）
- スプレッドシートへの反映は drive_kit.py の役目（この JSON を読む）

指標の名前は公式ドキュメント（Instagram Media Insights）による。
impressions は 2024-07-02 以降の投稿では廃止なので、フィードも views を使う。
"""
import os, sys, json, time, datetime, subprocess, urllib.request, urllib.parse, urllib.error
from pathlib import Path

TOKEN = os.environ.get("IG_TOKEN", "").strip()
UID = os.environ.get("IG_USER_ID", "").strip()
IG_LOGIN = TOKEN.startswith("IG")  # IG… は Instagram ログイン、それ以外（EAA… など）は Facebook ログインのトークン
HOST = ("https://graph.instagram.com" if IG_LOGIN else "https://graph.facebook.com") + "/v27.0"
ME = "me" if IG_LOGIN else UID  # Facebook 側の me は Facebook の利用者を指すので、Instagram の ID で聞く
# 指標の名前と返事の形はどちらも同じ。必要な許可の名前だけが違う
NEED_BASIC = "instagram_business_basic" if IG_LOGIN else "instagram_basic と pages_read_engagement"
NEED_INSIGHTS = "instagram_business_manage_insights" if IG_LOGIN else "instagram_manage_insights"
ROOT = Path(__file__).resolve().parent
DONE = ROOT / "done"
SETTINGS = ROOT / "kit_settings.json"
OUT = ROOT / "stats" / "insights.json"
JST = datetime.timezone(datetime.timedelta(hours=9))

FEED = {"views": "views", "reach": "reach", "likes": "likes", "comments": "comments", "saved": "saved", "shares": "shares"}
REEL = {**FEED, "ig_reels_avg_watch_time": "avg_watch_sec"}  # API はミリ秒で返すので、秒に直して記録する
SLOTS = {"24h": 24, "7d": 24 * 7}
LATE_H = 12       # 予定よりこれ以上遅れて取ったら late の印をつける
WARN_DAYS = 14    # トークンの残りがこの日数を切ったら、いちばん上に注意を出す
RETRY_H = 48      # 数字の反映は最大48時間遅れるので、欠けた指標はこの間だけ取り直す


class ApiError(RuntimeError):
    def __init__(self, status, body):
        try:
            e = json.loads(body).get("error", {})
        except Exception:
            e = {}
        self.code, self.message = e.get("code"), str(e.get("message") or body[:200])
        if TOKEN:
            self.message = self.message.replace(TOKEN, "***")
        super().__init__(f"{status} code={self.code} {self.message}")

    @property
    def stops(self):
        """続けても直らないエラー（許可がない・トークンが無効）か"""
        if self.code == 10 and "not enough viewers" in self.message.lower():
            return False
        return self.code in (3, 10, 190) or (isinstance(self.code, int) and 200 <= self.code <= 299)


def api(path, params):
    url = f"{HOST}/{path}?" + urllib.parse.urlencode(dict(params, access_token=TOKEN))
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            err = ApiError(e.code, e.read().decode(errors="replace"))
            if e.code < 500 or err.stops or attempt == 2:
                raise err from None
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise RuntimeError("Instagram につながりませんでした") from None
        time.sleep(3 * (attempt + 1))


def explain(err, need):
    """許可・トークンのエラーを日本語で説明する"""
    if err.code == 190:
        return f"トークン（IG_TOKEN）が無効か、期限切れです。作り直してください。\nInstagram の返事：{err}"
    return (f"トークン（IG_TOKEN）に「{need}」の許可がないため、数字を読めませんでした。\n"
            f"Meta の開発者画面でアプリに {need} を追加し、その許可を入れてトークンを作り直してから、"
            f"Secrets の IG_TOKEN を入れかえてください。\nInstagram の返事：{err}")


# ---------- 取る ----------
def followers():
    d = api(ME, {"fields": "followers_count"})
    if isinstance(d.get("data"), list):  # ドキュメントの例では data の中に入っている
        d = (d["data"] or [{}])[0]
    return d.get("followers_count")


def norm(link):
    """permalink を比べるために投稿の記号だけにする（/p/○○/ と /reel/○○/ を同じに扱う）"""
    return urllib.parse.urlparse(link or "").path.rstrip("/").split("/")[-1]


def media_ids():
    """{permalink の記号: media id}"""
    out, after = {}, None
    while True:
        p = {"fields": "id,permalink", "limit": 100}
        if after:
            p["after"] = after
        j = api(f"{ME}/media", p)
        for m in j.get("data", []):
            if norm(m.get("permalink")):
                out[norm(m["permalink"])] = m["id"]
        pg = j.get("paging", {})
        after = pg.get("cursors", {}).get("after")
        if not after or not pg.get("next"):
            return out


class Ids:
    """投稿の今の id。トークンの種類が変わると id も変わるので、permalink と照らし合わせて見つける（一覧は1回だけ取る）"""
    def __init__(self):
        self.table = None

    def find(self, link):
        if not norm(link):
            return None
        if self.table is None:
            try:
                self.table = media_ids()
            except ApiError as e:
                e.need = NEED_BASIC
                raise
        return self.table.get(norm(link))


def fetch(known, link, ids, names):
    """(使えた id, 数字)。記録の id で取れなければ、permalink で今の id を見つけてもう一度取る"""
    err = None
    if known:
        try:
            return known, insights(known, names)
        except ApiError as e:
            if e.stops:
                raise
            err = e
    mid = ids.find(link)
    if mid and mid != known:
        return mid, insights(mid, names)
    raise err or RuntimeError("Instagram の投稿が見つかりませんでした")


def token_expiry():
    """トークンの期限の日付。debug_token で取れなければ kit_settings.json の「トークンの期限」を読む"""
    if not IG_LOGIN:  # debug_token は Facebook 側にしかない
        try:
            at = api("debug_token", {"input_token": TOKEN}).get("data", {}).get("expires_at")
            if at:
                return datetime.datetime.fromtimestamp(at, JST).date()
        except Exception:
            pass
    try:
        return datetime.date.fromisoformat(json.loads(SETTINGS.read_text(encoding="utf-8"))["トークンの期限"])
    except Exception:
        return None


def expiry_lines(day, today):
    """(いちばん上に出す注意, 最後に出す行)"""
    if not day:
        return "", "トークンの期限：わかりませんでした（kit_settings.json の「トークンの期限」に日付を書いてください）"
    left = (day - today).days
    tail = f"トークンの期限：{day}（" + (f"あと{left}日）" if left >= 0 else "期限切れ）")
    if left >= WARN_DAYS:
        return "", tail
    state = f"あと{left}日で切れます" if left >= 0 else "切れています"
    return (f"# 🚨 トークンの期限が{state}（{day}）\n**切れると、投稿も数字の記録も止まります。**"
            "トークンを作り直して、Secrets の IG_TOKEN と kit_settings.json の「トークンの期限」を入れかえてください。\n"), tail


def insights(mid, names):
    """{記録の名前: 数}。返ってこなかった指標は入れない（0 とは区別する）"""
    got = {}
    for it in api(f"{mid}/insights", {"metric": ",".join(names)}).get("data", []):
        v = it["total_value"] if "total_value" in it else (it.get("values") or [{}])[0]
        v = v.get("value") if isinstance(v, dict) else v
        key = names.get(it.get("name"))
        if key and isinstance(v, (int, float)):
            got[key] = round(v / 1000, 1) if key == "avg_watch_sec" else v
    return got


# ---------- 記録する ----------
def load():
    """壊れているときは、上書きして過去の数字を失わないようにエラーのまま止まる"""
    d = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    d.setdefault("followers", {})
    d.setdefault("posts", {})
    return d


def save(d):
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(d, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def due_slots(rec, age_h, names):
    """今、取るべき回（まだ取っていない回と、指標が欠けていて取り直せる回）"""
    out = []
    for slot, h in SLOTS.items():
        if age_h < h:
            continue
        old = rec.get(slot)
        if old is None or (age_h < h + RETRY_H and any(k not in old for k in names.values())):
            out.append(slot)
    return out


def collect(data, now, say):
    """done の投稿を見て数字を記録する。取れた回数を返す"""
    posts, n, ids = data["posts"], 0, Ids()
    for p in sorted(DONE.glob("*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            at = datetime.datetime.fromisoformat(d.get("posted_at") or d["when"])
        except Exception as e:
            say(f"- {p.stem}：記録を読めませんでした（{type(e).__name__}）")
            continue
        names = REEL if d.get("type") == "reel" else FEED
        age = (now - at).total_seconds() / 3600
        rec = posts.get(p.stem, {})
        slots = due_slots(rec, age, names)
        if not slots:
            continue
        try:
            # 前に見つけた id があれば、そちらを先に使う
            mid, got = fetch(rec.get("media_id") or d.get("media_id"), d.get("permalink"), ids, names)
        except Exception as e:
            if isinstance(e, ApiError) and e.stops:
                raise
            say(f"- {p.stem}：取れませんでした（{e}）")
            continue
        rec["media_id"] = mid  # 見つけた id は、数字がまだなくても残して次から使う
        posts[p.stem] = rec
        if not got:
            say(f"- {p.stem}：まだ数字がありません（次の回でもう一度）")
            continue
        for s in slots:
            if s in rec:  # 欠けていた指標だけ足す
                rec[s] = {**got, **rec[s]}
            else:
                rec[s] = {**got, "at": now.astimezone(JST).isoformat(timespec="minutes"), "age_h": round(age, 1)}
                if age > SLOTS[s] + LATE_H:
                    rec[s]["late"] = True
            n += 1
        say(f"- {p.stem}（{'・'.join(slots)}）：" + "、".join(f"{k} {v}" for k, v in got.items()))
    return n


def git_push():
    run = lambda *a: subprocess.run(list(a), check=False)
    run("git", "config", "user.name", "insights")
    run("git", "config", "user.email", "insights@users.noreply.github.com")
    run("git", "add", "stats/insights.json")
    if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode == 0:
        return
    run("git", "commit", "-m", "投稿の数字を記録")
    for i in range(5):
        run("git", "pull", "--rebase")
        if subprocess.run(["git", "push"]).returncode == 0:
            return
        time.sleep(5 * (i + 1))
    raise RuntimeError("GitHub に保存できませんでした")


def main():
    lines = []
    def say(s):
        print(s, flush=True)
        lines.append(s)
    if not TOKEN or not UID:
        print("IG_TOKEN / IG_USER_ID が Secrets にありません")
        return 1
    now = datetime.datetime.now(datetime.timezone.utc)
    data, bad = load(), False
    today = f"{now.astimezone(JST):%Y-%m-%d}"
    top, tail = expiry_lines(token_expiry(), now.astimezone(JST).date())
    if top:
        say(top)
    say(f"## 投稿の数字（{now.astimezone(JST):%m/%d %H:%M} 時点）\n")
    need = NEED_BASIC
    try:
        if today not in data["followers"]:
            try:
                f = followers()
                if f is not None:
                    data["followers"][today] = f
                say(f"- フォロワー数：{f if f is not None else '返ってきませんでした'}")
            except ApiError as e:
                if e.stops:
                    raise
                say(f"- フォロワー数は取れませんでした（{e}）")
            except RuntimeError as e:
                say(f"- フォロワー数は取れませんでした（{e}）")
        need = NEED_INSIGHTS
        say(f"- 記録した回数：{collect(data, now, say)}")
    except ApiError as e:
        bad = True
        say("\n### ❌ 止まりました\n" + explain(e, getattr(e, "need", need)))
    say("\n" + tail)
    save(data)  # 止まったときも、それまでに取れた分は残す
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    git_push()
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
