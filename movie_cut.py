# -*- coding: utf-8 -*-
"""
movie フォルダの動画を、もとの画質のまま切ってつなぐ（.github/workflows/movie-cut.yml から手で動かす）

  指示は CUT（JSON）： {"名前": "できるファイル名", "切る": [["もとの動画のid", 始め秒, 終わり秒], ...],
                      "音": "もと"（それぞれの音をそのまま）}
  ・つなぎ目の音は、短く重ねて「プツッ」を防ぐ。絵は、そのまま切りかえる
  ・できた動画は movie の中の「つないだ動画」、軽い写しは「見る用」に置く。もとの動画は動かさない
  ・このリポジトリは公開なので、動画はここに残さない
"""
import json, os, re, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT_NAME = "つないだ動画"
FADE = 0.12   # つなぎ目で音を重ねる秒


def run(args):
    import imageio_ffmpeg
    return subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", *args], check=True)


def join(cuts, dst, crf=15):
    """cuts = [(動画の場所, 始め, 終わり), ...]"""
    ins, f = [], []
    n = len(cuts)
    for i, (p, a, b) in enumerate(cuts):
        ins += ["-i", str(p)]
        f.append(f"[{i}:v]trim={a}:{b},setpts=PTS-STARTPTS,fps=24,format=yuv420p[v{i}]")
        # 音は、次とのつなぎ目の分だけ長めに取って重ねる（絵と音の長さがずれないように）
        tail = FADE if i < n - 1 else 0
        f.append(f"[{i}:a]atrim={a}:{b + tail},asetpts=PTS-STARTPTS,aresample=48000,apad=whole_dur={b - a + tail:.3f}[a{i}]")
    f.append("".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[v]")
    cur = "a0"
    for i in range(1, n):
        f.append(f"[{cur}][a{i}]acrossfade=d={FADE}:c1=tri:c2=tri[x{i}]")
        cur = f"x{i}"
    f.append(f"[{cur}]afade=t=in:d=0.02[a]")
    run([*ins, "-filter_complex", ";".join(f), "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-crf", str(crf),
         "-preset", "medium", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(dst)])


def main():
    from drive_kit import Drive
    from movie_preview import FOLDER_NAME, shrink
    job = json.loads(os.environ["CUT"])
    name = job["名前"]
    if not re.fullmatch(r"[\w\-ぁ-んァ-ヶ一-龠ー]+", name) or not job["切る"]:
        sys.exit("名前か切る場所の書き方が違います")
    dr = Drive(json.loads(os.environ["GDRIVE_AUTH"]))
    fid = json.loads((ROOT / "kit_settings.json").read_text(encoding="utf-8"))["6秒動画"]["フォルダのid"]
    ok = {f["id"] for f in dr.children(fid)}
    with tempfile.TemporaryDirectory() as tmp:
        tmp, got = Path(tmp), {}
        for vid, a, b in job["切る"]:
            if vid not in ok:
                sys.exit("movie フォルダにない動画です")
            if vid not in got:
                got[vid] = tmp / f"s{len(got)}.mp4"
                dr.download(vid, got[vid])
        full, small = tmp / "full.mp4", tmp / "small.mp4"
        join([(got[v], float(a), float(b)) for v, a, b in job["切る"]], full)
        shrink(full, small)
        dr.upload(full, dr.folder(OUT_NAME, fid), f"{name}.mp4", "video/mp4")
        dr.upload(small, dr.folder(FOLDER_NAME, fid), f"{name}_見る用.mp4", "video/mp4")
        print(f"置きました（{full.stat().st_size / 1e6:.1f}MB、写し {small.stat().st_size / 1e6:.1f}MB）")


if __name__ == "__main__":
    main()
