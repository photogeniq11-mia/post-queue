# -*- coding: utf-8 -*-
"""
きっかり役：queue/ の post.json に "きっかり": true がある予約を、その時刻ちょうどに公開する（.github/workflows/exact.yml）

  ・GitHub の定時実行は1〜2時間遅れることがあるので、何時間か前に起きて待つ。出すものがなければ、すぐ終わる
  ・時刻の10分前にメディアを Instagram に送って準備をすませ、時刻になったら公開だけする
  ・出せなかったときは予約が queue に残り、時刻の12分後から、いつもの投稿役（publish.py）が代わりに出す
試すとき： python exact.py --dry <queue のフォルダ> [何分後]   準備と時刻待ちだけをして、公開はしない
"""
import datetime, json, subprocess, sys, time
import publish as P

AHEAD, LEAD, GIVE_UP = datetime.timedelta(hours=4), 600, 300  # 何時間先まで待つか／何秒前に準備するか／何秒遅れたらあきらめるか
utc = lambda: datetime.datetime.now(datetime.timezone.utc)


def sleep_until(t):
    while (s := (t - utc()).total_seconds()) > 0:
        time.sleep(min(s, 60) if s > 2 else s)


def find(now):
    """これから出す、きっかりの予約 → [(時刻, フォルダ)]"""
    out = []
    for pj in P.QUEUE.glob("*/post.json"):
        post = json.loads(pj.read_text(encoding="utf-8"))
        when = datetime.datetime.fromisoformat(post["when"])
        if post.get("きっかり") and now - datetime.timedelta(seconds=60) <= when <= now + AHEAD:
            out.append((when, pj.parent))
    return sorted(out)


class Late(RuntimeError):
    pass


def gate(when):
    def g():
        late = (utc() - when).total_seconds()
        if late > GIVE_UP:  # いつもの投稿役と重ならないように、ここでは出さない
            raise Late(f"準備が{late:.0f}秒遅れたので、いつもの投稿役にまかせます")
        sleep_until(when)
        print(f"  公開します（予定から {(utc() - when).total_seconds():+.1f}秒）")
    return g


def main():
    if not P.TOKEN or not P.UID:
        sys.exit("IG_TOKEN / IG_USER_ID が Secrets にありません")
    if "--dry" in sys.argv:
        a = sys.argv[sys.argv.index("--dry") + 1:]
        d, when = P.QUEUE / a[0], utc() + datetime.timedelta(minutes=float(a[1]) if len(a) > 1 else 3)
        post = json.loads((d / "post.json").read_text(encoding="utf-8"))

        def stop(*x, **k):
            print("試しなので、公開はしていません")
            sys.exit(0)
        P.push_out = stop
        return P.publish(d.name, post, gate(when))
    done = set()
    while todo := [x for x in find(utc()) if x not in done]:
        when, d = todo[0]
        done.add((when, d))
        print(f"待ちます：{d.name}（{when.isoformat()}）", flush=True)
        sleep_until(when - datetime.timedelta(seconds=LEAD))
        subprocess.run(["git", "pull", "--rebase"], check=True)  # 待つあいだの取り消しや手直しを入れる
        P.START = time.time()  # 待った時間は、投稿にかかった時間に数えない
        P.apply_fixes()
        if (when, d) not in find(utc()):
            print("  取り消されたか、時刻が変わりました")
            continue
        P.run_one(d, json.loads((d / "post.json").read_text(encoding="utf-8")), utc(), gate(when))
        P.commit()


if __name__ == "__main__":
    main()
