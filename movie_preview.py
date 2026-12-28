# -*- coding: utf-8 -*-
"""
大きい動画の「見る用」の写しを作る（.github/workflows/movie-preview.yml から呼ばれる）

  Claude のドライブのつなぎは10MBまでしか取り出せないので、movie フォルダの10MBに近い動画（15秒の MV など）から
  720px の軽い写しを作り、同じ movie フォルダの中の「見る用」に置く。
  ・写しはドライブの中だけに置く。このリポジトリは公開なので、動画も、できたファイルも、ここには残さない
  ・もとの動画は動かさない。写しがもうある動画と、小さい動画（6秒のもの）は何もしない
  ・6秒動画の自動予約（movie_kit.py）とは別に動く。記録は「見る用」の中のファイル名だけで見分ける
"""
import json, os, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FOLDER_NAME = "見る用"
LIMIT = 9_500_000              # これより大きい動画だけ写しを作る。写しもこれ以下にする
SINCE = "2026-12-28T04:00:00"  # これより前に入った動画は、もう見終わっている


def shrink(src, dst, limit=LIMIT):
    """生成の文（どの文の動画かを見分ける印）は写しにも残す"""
    import imageio_ffmpeg
    for rate in (4000, 2800, 1800, 1000):
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(src),
                        "-map", "0:v:0", "-map", "0:a:0?", "-map_metadata", "0", "-vf", "scale=720:-2",
                        "-c:v", "libx264", "-crf", "20", "-maxrate", f"{rate}k", "-bufsize", f"{rate * 2}k",
                        "-preset", "medium", "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", str(dst)], check=True)
        if Path(dst).stat().st_size <= limit:
            return
    raise RuntimeError("10MB以下になりませんでした")


def name_for(name):
    return Path(name).stem + "_見る用.mp4"


def todo(files, have):
    return [f for f in files if f["name"].lower().endswith(".mp4") and int(f.get("size", 0)) > LIMIT
            and f["createdTime"] >= SINCE and name_for(f["name"]) not in have]


def main():
    from drive_kit import Drive
    auth = json.loads(os.environ.get("GDRIVE_AUTH", "{}") or "{}")
    if not auth.get("refresh_token"):
        print("GDRIVE_AUTH が Secrets にないので、何もしません")
        return
    dr = Drive(auth)
    fid = json.loads((ROOT / "kit_settings.json").read_text(encoding="utf-8"))["6秒動画"]["フォルダのid"]
    files = dr.children(fid)
    sub = dr.find(FOLDER_NAME, fid, folder=True)
    jobs = todo(files, {f["name"] for f in dr.children(sub)} if sub else set())
    print(f"写しを作る動画：{len(jobs)}本")
    if "--check" in sys.argv:
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as o:
                o.write(f"work={'1' if jobs else '0'}\n")
        return
    if jobs and not sub:
        sub = dr.folder(FOLDER_NAME, fid)
    for f in jobs:
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "src.mp4", Path(tmp) / "small.mp4"
            dr.download(f["id"], src)
            shrink(src, dst)
            dr.upload(dst, sub, name_for(f["name"]), "video/mp4")
            print(f"置きました（{dst.stat().st_size / 1e6:.1f}MB）")


if __name__ == "__main__":
    main()
