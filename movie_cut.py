# -*- coding: utf-8 -*-
"""
movie フォルダの動画を、もとの画質のまま切ってつなぐ（.github/workflows/movie-cut.yml から手で動かす）

  指示は CUT（JSON）： {"名前": "できるファイル名", "切る": [["もとの動画のid", 始め秒, 終わり秒], ...],
                      "音": "もと"（それぞれの音をそのまま）}
  ・切る場所の4つ目に数字を足すと、その倍の長さにゆっくりする（例 [id, 13.54, 15.09, 2.05]）
  ・"音" に movie_audio/ の中のファイル名を書くと、もとの音の代わりに、その音を全体にのせる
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


def join_with(cuts, audio, dst, crf=15):
    """cuts = [(動画の場所, 始め, 終わり, 何倍ゆっくり), ...]。音は audio を頭から全体にのせる"""
    ins, f = [], []
    for i, (p, a, b, slow) in enumerate(cuts):
        ins += ["-i", str(p)]
        v = f"[{i}:v]trim={a}:{b},setpts=(PTS-STARTPTS)*{slow},"
        v += "minterpolate=fps=24:mi_mode=mci" if slow > 1 else "fps=24"
        f.append(v + f",setsar=1,format=yuv420p[v{i}]")
    n = len(cuts)
    f.append("".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[v]")
    run([*ins, "-i", str(audio), "-filter_complex", ";".join(f), "-map", "[v]", "-map", f"{n}:a", "-c:v", "libx264",
         "-crf", str(crf), "-preset", "medium", "-c:a", "aac", "-b:a", "256k", "-shortest", "-movflags", "+faststart", str(dst)])


def main():
    from drive_kit import Drive
    from movie_preview import FOLDER_NAME, shrink
    job = json.loads(os.environ["CUT"])
    name = job["名前"]
    if not re.fullmatch(r"[\w\-ぁ-んァ-ヶ一-龠ー]+", name) or not job["切る"]:
        sys.exit("名前か切る場所の書き方が違います")
    audio = None
    if job.get("音", "もと") != "もと":
        audio = ROOT / "movie_audio" / job["音"]
        if not re.fullmatch(r"[\w\-]+\.m4a", job["音"]) or not audio.is_file():
            sys.exit("movie_audio にない音です")
    elif any(len(c) > 3 for c in job["切る"]):
        sys.exit("ゆっくりは、音を選んだときだけ使えます")
    dr = Drive(json.loads(os.environ["GDRIVE_AUTH"]))
    fid = json.loads((ROOT / "kit_settings.json").read_text(encoding="utf-8"))["6秒動画"]["フォルダのid"]
    ok = {f["id"] for f in dr.children(fid)}
    with tempfile.TemporaryDirectory() as tmp:
        tmp, got = Path(tmp), {}
        for vid, *_ in job["切る"]:
            if vid not in ok:
                sys.exit("movie フォルダにない動画です")
            if vid not in got:
                got[vid] = tmp / f"s{len(got)}.mp4"
                dr.download(vid, got[vid])
        full, small = tmp / "full.mp4", tmp / "small.mp4"
        cuts = [(got[c[0]], *map(float, c[1:])) for c in job["切る"]]
        if audio:
            join_with([(*c, 1.0) if len(c) == 3 else c for c in cuts], audio, full)
        else:
            join(cuts, full)
        dr.upload(full, dr.folder(OUT_NAME, fid), f"{name}.mp4", "video/mp4")
        if audio:   # 1分ほどの動画は、ふつうの写しの作り方では10MBに収まらない
            run(["-i", str(full), "-vf", "scale=480:-2", "-c:v", "libx264", "-b:v", "850k", "-maxrate", "1000k",
                 "-bufsize", "2000k", "-preset", "fast", "-c:a", "copy", "-movflags", "+faststart", str(small)])
        else:
            shrink(full, small)
        dr.upload(small, dr.folder(FOLDER_NAME, fid), f"{name}_見る用.mp4", "video/mp4")
        print(f"置きました（{full.stat().st_size / 1e6:.1f}MB、写し {small.stat().st_size / 1e6:.1f}MB）")


if __name__ == "__main__":
    main()
