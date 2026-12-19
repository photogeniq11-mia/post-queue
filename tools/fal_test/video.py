# -*- coding: utf-8 -*-
"""
fal の Wan で、ドライブの写真1枚から動画を作って試す（GitHub Actions の fal-video で動く）

  入力は環境変数：FILE_ID（ドライブの写真）, MODEL, PROMPT, FRAMES, RESOLUTION
  できた動画はドライブ「mia投稿／fal試し」に入る
"""
import os, sys, json, datetime, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import drive_kit as dk  # noqa: E402
import fal_client  # noqa: E402
from run import list_models, env  # noqa: E402

JST = datetime.timezone(datetime.timedelta(hours=9))


def sheet(mp4, dest):
    """動画のコマを横に並べた1枚の画像を作る（中身の確かめ用）"""
    import subprocess, imageio_ffmpeg
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    _, secs = imageio_ffmpeg.count_frames_and_secs(str(mp4))
    rate = round(6 / max(secs, 0.5), 3)  # 動画の最初から最後まで、6コマを等間隔に
    subprocess.run([ff, "-y", "-i", str(mp4), "-vf",
                    f"fps={rate},scale=256:-1,tile=6x1", "-frames:v", "1",
                    str(dest)], check=True, capture_output=True)


def main():
    if env("SHEET_OF", ""):
        auth = json.loads(os.environ.get("GDRIVE_AUTH", "{}") or "{}")
        dr = dk.Drive(auth)
        out_dir = dr.folder("fal試し", dk.root_id(dr))
        work = Path("/tmp/fal_video"); work.mkdir(parents=True, exist_ok=True)
        mp4 = work / "in.mp4"
        dr.download(env("SHEET_OF", ""), mp4)
        jpg = work / "sheet.jpg"
        sheet(mp4, jpg)
        dr.upload(jpg, out_dir, "コマ_" + env("SHEET_NAME", "video") + ".jpg", "image/jpeg")
        print("コマの画像をドライブに入れました")
        return
    model = env("MODEL", "fal-ai/wan/v2.2-a14b/image-to-video")
    print("fal の wan のモデル一覧：")
    list_models("wan image-to-video")
    auth = json.loads(os.environ.get("GDRIVE_AUTH", "{}") or "{}")
    dr = dk.Drive(auth)
    root = dk.root_id(dr)
    out_dir = dr.folder("fal試し", root)
    fid = env("FILE_ID", "")
    if not fid:
        sys.exit("FILE_ID が空です")
    work = Path("/tmp/fal_video")
    work.mkdir(parents=True, exist_ok=True)
    src = work / "src.png"
    dr.download(fid, src)
    print("写真を fal に上げます…")
    img_url = fal_client.upload_file(str(src))
    res_ = env("RESOLUTION", "720p")
    secs = int(env("SECONDS", "5"))
    prompt = env("PROMPT", "")
    neg = env("NEGATIVE", "blurry, low quality, distorted face, deformed hands, flicker, jitter, morphing")
    if "wan-3.0" in model:
        args = {"start_image_url": img_url, "prompt": prompt, "resolution": res_, "duration": secs,
                "aspect_ratio": "adaptive", "audio": False, "enable_safety_checker": False}
    elif "v2.7" in model or "v2.6" in model or "wan-25" in model:
        args = {"image_url": img_url, "prompt": prompt, "resolution": res_, "duration": secs,
                "negative_prompt": neg, "enable_safety_checker": False}
    else:  # Wan 2.2 A14B
        args = {"image_url": img_url, "prompt": prompt, "resolution": res_, "num_frames": min(16 * secs + 1, 161),  # 2.2 は最大161コマ（約10秒）
                "negative_prompt": neg, "enable_safety_checker": False, "enable_output_safety_checker": False}
        if env("BEST", "") == "1":  # 時間とお金は少し増えるが、いちばんきれいに
            args.update({"num_inference_steps": 40, "acceleration": "none", "video_quality": "maximum",
                         "interpolator_model": "film", "num_interpolated_frames": 1})
    args["seed"] = int(env("SEED", "0")) or None
    if args["seed"] is None:
        del args["seed"]
    print(f"{model} で作っています…（{secs}秒、{res_}）")
    try:
        res = fal_client.subscribe(model, arguments=args)
    except Exception as e:
        body = getattr(getattr(e, "response", None), "text", "")
        sys.exit(f"失敗：{e!r} {body[:800]}")
    print("返事：", json.dumps({k: v for k, v in res.items() if k != "video"}, ensure_ascii=False)[:500])
    url = (res.get("video") or {}).get("url")
    if not url:
        sys.exit("動画が返ってきませんでした")
    stamp = datetime.datetime.now(JST).strftime("%Y%m%d-%H%M")
    tag = model.replace("fal-ai/", "").replace("alibaba/", "").replace("/image-to-video", "").replace("/", "-")
    name = f"{stamp}_{tag}_{res_}_{secs}s{'_best' if env('BEST', '') == '1' else ''}.mp4"
    dest = work / name
    urllib.request.urlretrieve(url, dest)
    print(f"  {dest.stat().st_size // 1024} KB")
    dr.upload(dest, out_dir, name, "video/mp4")
    print(f"{name} をドライブに入れました")
    jpg = work / "sheet.jpg"
    sheet(dest, jpg)
    dr.upload(jpg, out_dir, "コマ_" + name.replace(".mp4", ".jpg"), "image/jpeg")
    print("コマの画像もドライブに入れました")


if __name__ == "__main__":
    main()
