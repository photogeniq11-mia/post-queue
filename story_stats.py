# -*- coding: utf-8 -*-
"""
ストーリーズの数字を、消える前（24時間以内）に取って記録する。
GitHub Actions（story-stats）で1時間ごとに動く。
- stats/stories/<投稿日時>_<id>.json … 1本ごとの最新の数字（毎回上書き。最後の記録がほぼ最終値）
- stats/stories.csv … 全部を1行ずつにまとめた一覧（スプレッドシートで開ける）
"""
import os, json, csv, time, datetime, subprocess, urllib.request, urllib.parse, urllib.error
from pathlib import Path

TOKEN = os.environ.get("IG_TOKEN", "").strip()
UID = os.environ.get("IG_USER_ID", "").strip()
HOST = "https://graph.instagram.com" if TOKEN.startswith("IG") else "https://graph.facebook.com"
ROOT = Path(__file__).resolve().parent
OUT = ROOT / "stats" / "stories"
CSV = ROOT / "stats" / "stories.csv"
JST = datetime.timezone(datetime.timedelta(hours=9))

# 1つずつ聞く（使えない指標があっても他は取れるように）
METRICS = ["reach", "views", "replies", "shares", "total_interactions", "follows", "profile_visits"]
NAV = ["tap_forward", "tap_back", "tap_exit", "swipe_forward"]
LABEL = {"reach": "見た人", "views": "表示回数", "replies": "返信", "shares": "シェア",
         "total_interactions": "反応の合計", "follows": "フォロー", "profile_visits": "プロフィールへ",
         "tap_forward": "次へタップ", "tap_back": "戻るタップ", "tap_exit": "途中で閉じた",
         "swipe_forward": "スワイプで次の人へ"}


def api(path, params):
    params = dict(params, access_token=TOKEN)
    url = f"{HOST}/{path}?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace").replace(TOKEN, "***")  # 記録は公開されるのでトークンを伏せる
        raise RuntimeError(f"{e.code} {body[:300]}") from None


def value_of(item):
    if "total_value" in item:
        return item["total_value"]
    vals = item.get("values") or [{}]
    return vals[0].get("value")


def insights(mid):
    got, errs = {}, {}
    for m in METRICS:
        try:
            d = api(f"{mid}/insights", {"metric": m})
            for it in d.get("data", []):
                v = value_of(it)
                got[m] = v.get("value") if isinstance(v, dict) else v
        except Exception as e:
            errs[m] = str(e)[:200]
    try:
        d = api(f"{mid}/insights", {"metric": "navigation", "breakdown": "story_navigation_action_type"})
        for it in d.get("data", []):
            tv = it.get("total_value") or {}
            for b in tv.get("breakdowns", []):
                for r in b.get("results", []):
                    key = (r.get("dimension_values") or [""])[0].lower()
                    got[key] = r.get("value")
            if "value" in tv:
                got["navigation"] = tv["value"]
    except Exception as e:
        errs["navigation"] = str(e)[:200]
    return got, errs


def jst(ts):
    try:
        t = datetime.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S%z")
        return t.astimezone(JST)
    except Exception:
        return None


def earlier(sid, link):
    """同じストーリーズの前の記録。トークンの種類が変わると id も変わるので、リンクでも見分ける"""
    out = []
    for p in OUT.glob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if d.get("id") == sid or (link and (d.get("permalink") or "").rstrip("/") == link.rstrip("/")):
            out.append((p, d))
    return out


def write_csv():
    rows = []
    for p in sorted(OUT.glob("*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        m = d.get("metrics", {})
        reach = m.get("reach")
        exits = m.get("tap_exit")
        rows.append({
            "投稿日時": d.get("posted_jst", ""), "曜日": d.get("weekday", ""), "種類": d.get("media_type", ""),
            **{LABEL[k]: m.get(k, "") for k in METRICS + NAV},
            "途中で閉じた率": f"{exits / reach:.0%}" if isinstance(reach, int) and reach and isinstance(exits, int) else "",
            "最終記録": d.get("checked_jst", ""), "id": d.get("id", ""), "リンク": d.get("permalink", ""),
        })
    CSV.parent.mkdir(parents=True, exist_ok=True)
    with open(CSV, "w", newline="", encoding="utf-8-sig") as f:
        cols = ["投稿日時", "曜日", "種類"] + [LABEL[k] for k in METRICS + NAV] + ["途中で閉じた率", "最終記録", "id", "リンク"]
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    return rows


def git_push():
    run = lambda *a: subprocess.run(list(a), check=False)
    run("git", "config", "user.name", "story-stats")
    run("git", "config", "user.email", "story-stats@users.noreply.github.com")
    run("git", "add", "stats")
    if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode == 0:
        return
    run("git", "commit", "-m", "ストーリーズの数字を記録")
    for i in range(5):
        run("git", "pull", "--rebase")
        if subprocess.run(["git", "push"]).returncode == 0:
            return
        time.sleep(5 * (i + 1))
    raise RuntimeError("GitHub に保存できませんでした")


def main():
    if not TOKEN or not UID:
        print("IG_TOKEN / IG_USER_ID がないので何もしません")
        return
    now = datetime.datetime.now(JST)
    stories = api(f"{UID}/stories", {"fields": "id,media_type,timestamp,permalink"}).get("data", [])
    OUT.mkdir(parents=True, exist_ok=True)
    summary = [f"## ストーリーズの数字（{now:%m/%d %H:%M} 時点）", ""]
    if not stories:
        summary.append("今、出ているストーリーズはありません。")
    for s in stories:
        t = jst(s.get("timestamp", ""))
        got, errs = insights(s["id"])
        rec = {"id": s["id"], "media_type": s.get("media_type"), "permalink": s.get("permalink"),
               "posted_jst": f"{t:%Y-%m-%d %H:%M}" if t else s.get("timestamp"),
               "weekday": "月火水木金土日"[t.weekday()] if t else "",
               "checked_jst": f"{now:%Y-%m-%d %H:%M}", "metrics": got, "errors": errs}
        for p, old in earlier(s["id"], s.get("permalink")):
            rec["metrics"] = {**old.get("metrics", {}), **rec["metrics"]}  # 今回取れなかった数字は、前の記録を残す
            p.unlink()
        name = f"{t:%Y%m%d_%H%M}_{s['id']}.json" if t else f"{s['id']}.json"
        (OUT / name).write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        line = "、".join(f"{LABEL.get(k, k)} {v}" for k, v in got.items() if k in LABEL)
        summary.append(f"- {rec['posted_jst']}：{line or '（数字なし）'}")
        if errs:
            summary.append(f"  - 取れなかった指標：{', '.join(errs)}")
    rows = write_csv()
    summary += ["", f"記録の合計：{len(rows)} 本（stats/stories.csv）"]
    print("\n".join(summary))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("\n".join(summary) + "\n")
    git_push()


if __name__ == "__main__":
    main()
