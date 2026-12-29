# -*- coding: utf-8 -*-
"""
投稿の見張り役（GitHub Actions の post-check で毎晩動く）
- 今日の投稿が出たか：今日の分で、予定の時刻から30分以上たってもまだ queue にあるもの、failed に入ったものがあれば知らせる
- 新作の在庫：明日から何日先まで、新作（再投稿でないもの）の予約が切れ目なくあるか。2日を切ったら知らせる
- 問題があるときだけ GitHub の Issue を作り、直ったら一言書いて閉じる（token_check.py と同じ作法）
- 公開リポジトリなので、キャプションや画像の中身は Issue に書かない（日時と種類だけ）
"""
import os, re, sys, json, datetime, urllib.request, urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent
JST = datetime.timezone(datetime.timedelta(hours=9))
OWNER = "photogeniq11-mia"
BOT = "github-actions[bot]"
LATE_MIN = 30
STOCK_MIN = 2
WD = "月火水木金土日"


def load_posts(sub):
    """(フォルダ名, post.json の中身) の一覧"""
    out, base = [], ROOT / sub
    if not base.exists():
        return out
    for x in base.iterdir():
        try:
            if x.is_dir() and (x / "post.json").exists():
                out.append((x.name, json.loads((x / "post.json").read_text(encoding="utf-8"))))
            elif x.suffix == ".json":
                out.append((x.stem, json.loads(x.read_text(encoding="utf-8"))))
        except Exception as e:
            print(f"読めませんでした：{sub}/{x.name}（{e}）")
    return out


def when_of(d):
    return datetime.datetime.fromisoformat(d["when"]).astimezone(JST)


def is_repost(d):
    w = when_of(d)
    return d.get("repost") is True or (d.get("type") in ("carousel", "image") and f"{w:%H:%M}" == "19:00")


def kind_of(name, d):
    t = {"reel": "リール", "story": "ストーリー"}.get(d.get("type"), "フィード")
    m = re.match(r"\d{8}-\d{4}-([a-z]+)-", name)
    return f"{m[1] if m else '?'} の{t}{'（再投稿）' if is_repost(d) else ''}"


def check_today(now):
    today = now.date()
    late = [(n, d) for n, d in load_posts("queue")
            if when_of(d).date() == today and now - when_of(d) >= datetime.timedelta(minutes=LATE_MIN)]
    bad = [(n, d) for n, d in load_posts("failed") if when_of(d).date() == today]
    if not late and not bad:
        return None
    lines = [f"- {when_of(d):%H:%M} {kind_of(n, d)}：まだ投稿されていません（予約の箱に残っています）" for n, d in late]
    lines += [f"- {when_of(d):%H:%M} {kind_of(n, d)}：" + ("出たかどうか確かめられませんでした。二重にならないよう、出しなおしていません。Instagram を見てください" if "確かめられない" in d.get("error", "") or "見つからない" in d.get("error", "") else "3回失敗して failed に移りました") for n, d in bad]
    return ("🚨 今日の投稿が出ていません",
            f"{today:%m/%d}（{WD[today.weekday()]}）の投稿で、出ていないものがあります。\n\n" + "\n".join(lines) +
            "\n\n**やること**：GitHub の Actions で autopost のいちばん新しい実行を開き、何が起きているかを見てください。"
            "混んでいて遅れているだけなら、autopost を手動で動かすと出ます。わからなければ、この画面を Claude に見せてください。")


def check_stock(now):
    """明日から、新作の予約が切れ目なく続く日数"""
    days = {when_of(d).date() for _, d in load_posts("queue") if not is_repost(d) and d.get("type") != "story"
            and d.get("extra") is not True}  # extra はいつもの新作に足した動画
    n, day = 0, now.date() + datetime.timedelta(days=1)
    while day in days:
        n, day = n + 1, day + datetime.timedelta(days=1)
    print(f"新作の在庫：明日から {n} 日分（最初の空き：{day:%m/%d}）")
    if n >= STOCK_MIN:
        return None
    return ("📦 新作の在庫が少なくなっています",
            f"明日からの新作の予約が {n} 日分しかありません。最初に空く日は {day:%m/%d}（{WD[day.weekday()]}）の20時です。\n\n"
            "**やること**：Studio のホームで空いている日を確かめて、画像を曜日フォルダに送ってください。"
            "わざと空けている日なら、そのままで大丈夫です（在庫が増えると、この Issue は自動で閉じます）。")


# ---------- GitHub の Issue ----------
def gh(method, path, payload=None):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}{path}",
        data=json.dumps(payload).encode() if payload is not None else None, method=method,
        headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json",
                 "User-Agent": "mia-post-check"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())


def sync(results):
    q = urllib.parse.urlencode({"state": "open", "creator": BOT, "per_page": 100})
    opened = gh("GET", f"/issues?{q}")
    for kind, problem in results.items():
        mark = f"<!-- post-check:{kind} -->"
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
    now = datetime.datetime.now(JST)
    results = {"today": check_today(now), "stock": check_stock(now)}
    for k, v in results.items():
        print(f"{k}：{'問題あり' if v else '問題なし'}")
    if os.environ.get("GITHUB_TOKEN") and os.environ.get("GITHUB_REPOSITORY"):
        sync(results)
    return 0


if __name__ == "__main__":
    sys.exit(main())
