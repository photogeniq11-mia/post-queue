# -*- coding: utf-8 -*-
"""
当番：決まった時間帯だけ、5分ごとに drive-kit（ドライブの見回り）と autopost（投稿）を呼び出す。
GitHub の定時実行は混むと1〜2時間遅れるので、投稿時刻の前から起きて待つ。
"""
import os, sys, time, json, datetime, urllib.request

REPO = os.environ["GITHUB_REPOSITORY"]
TOKEN = os.environ["GH_TOKEN"]
JST = datetime.timezone(datetime.timedelta(hours=9))
EVERY = int(os.environ.get("SHIFT_EVERY_SEC", "300"))
# 当番の終わり（JST）：朝の当番は 13:30 まで、夕方の当番は 21:30 まで
ENDS = [(13, 30), (21, 30)]


def end_time(now):
    for h, m in ENDS:
        e = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if now < e:
            return e
    return now  # 終わりの時刻を過ぎて起きたら、すぐ終わる


def dispatch(wf):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/actions/workflows/{wf}/dispatches",
        data=json.dumps({"ref": "main"}).encode(), method="POST",
        headers={"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json",
                 "User-Agent": "mia-shift"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status
    except Exception as e:
        print(f"  {wf} を呼べませんでした：{e}")
        return None


def main():
    now = datetime.datetime.now(JST)
    end = end_time(now)
    print(f"当番：{now:%H:%M} から {end:%H:%M} まで")
    while datetime.datetime.now(JST) < end:
        t = datetime.datetime.now(JST)
        print(f"{t:%H:%M} 見回り：drive {dispatch('drive.yml')} / post {dispatch('post.yml')}")
        print(f"  カレンダー {dispatch('calendar.yml')}")  # 当番が呼んだ見回りの完了では calendar が動かないので、ここで呼ぶ
        time.sleep(EVERY)
    print("当番おわり")


if __name__ == "__main__":
    main()
