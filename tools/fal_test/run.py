# -*- coding: utf-8 -*-
"""
fal で lei（など）の LoRA を試す（GitHub Actions の fal-test で動く）

  1. ドライブ「mia投稿／LoRA」から <キャラ>.safetensors を取り出す
  2. fal のストレージに上げて URL にする
  3. fal-ai/z-image/base/lora で、TensorArt に近い設定で何枚か作る
  4. ドライブ「mia投稿／fal試し」に入れる

  入力は環境変数：CHAR, SCALE, COUNT, PROMPT, NEGATIVE, SEED, STEPS, CFG
"""
import os, sys, json, time, datetime, urllib.request, urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import drive_kit as dk  # noqa: E402
import fal_client  # noqa: E402

MODEL = "fal-ai/z-image/turbo/lora"  # base/lora は 2026-12 時点で終了（410 Gone）


def list_models(q):
    """fal で使えるモデルの一覧（名前に q を含むもの）を出す"""
    url = "https://api.fal.ai/v1/models?" + urllib.parse.urlencode({"q": q, "limit": 50})
    req = urllib.request.Request(url, headers={"Authorization": "Key " + os.environ["FAL_KEY"]})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            j = json.loads(r.read().decode())
    except Exception as e:
        print(f"一覧を取れませんでした：{e}")
        return
    for m in j.get("models", []):
        meta = m.get("metadata") or {}
        print(f"  {m.get('endpoint_id')}  [{meta.get('status', '')}]  {meta.get('display_name', '')}")
JST = datetime.timezone(datetime.timedelta(hours=9))


def env(name, default):
    v = (os.environ.get(name) or "").strip()
    return v if v else default


def main():
    if not os.environ.get("FAL_KEY"):
        sys.exit("FAL_KEY が Secrets にありません")
    auth = json.loads(os.environ.get("GDRIVE_AUTH", "{}") or "{}")
    if not auth.get("refresh_token"):
        sys.exit("GDRIVE_AUTH が Secrets にありません")

    global MODEL
    MODEL = env("MODEL", MODEL)
    print("fal の z-image のモデル一覧：")
    list_models("z-image")
    if env("LIST_ONLY", "") == "1":
        return

    char = env("CHAR", "lei")
    scale = float(env("SCALE", "0.75"))
    count = max(1, min(int(env("COUNT", "4")), 8))
    steps = int(env("STEPS", "8"))
    cfg = float(env("CFG", "1"))
    width, height = (int(x) for x in env("SIZE", "1024x1536").lower().split("x"))
    seed = env("SEED", "")
    prompt = env("PROMPT", "")
    negative = env("NEGATIVE", "")
    if not prompt:
        sys.exit("プロンプトが空です")

    dr = dk.Drive(auth)
    root = dk.root_id(dr)
    lora_dir = dr.folder("LoRA", root)
    out_dir = dr.folder("fal試し", root)

    name = f"{char}.safetensors"
    fid = dr.find(name, lora_dir)
    if not fid:
        sys.exit(f"ドライブの「mia投稿／LoRA」に {name} がありません")
    work = Path("/tmp/fal_test")
    work.mkdir(parents=True, exist_ok=True)
    local = work / name
    print(f"ドライブから {name} を取り出します…")
    dr.download(fid, local)
    print(f"  {local.stat().st_size / 1024 / 1024:.0f} MB")

    print("fal に LoRA を上げます…")
    lora_url = fal_client.upload_file(str(local))
    print("  上げました")

    stamp = datetime.datetime.now(JST).strftime("%Y%m%d-%H%M")
    log = [f"{stamp}  {MODEL}", f"キャラ {char} / LoRA {scale} / {steps}ステップ / CFG {cfg} / {width}x{height}",
           f"プロンプト: {prompt}", f"ネガティブ: {negative}", ""]
    made = 0
    for i in range(count):
        args = {
            "prompt": prompt,
            "negative_prompt": negative,
            "image_size": {"width": width, "height": height},
            "num_inference_steps": steps,
            "guidance_scale": cfg,
            "num_images": 1,
            "enable_safety_checker": True,
            "output_format": "png",
            "acceleration": "none",
            "loras": [{"path": lora_url, "scale": scale}],
        }
        if seed:
            args["seed"] = int(seed) + i
        print(f"[{i + 1}/{count}] 作っています…")
        try:
            res = fal_client.subscribe(MODEL, arguments=args)
        except Exception as e:  # 1枚失敗しても残りは続ける
            body = getattr(getattr(e, "response", None), "text", "")
            print(f"  失敗：{e!r} {body[:800]}")
            log.append(f"{i + 1}: 失敗 {e}")
            continue
        img = res["images"][0]
        nsfw = (res.get("has_nsfw_concepts") or [False])[0]
        fname = f"{stamp}_{char}_{i + 1}_seed{res.get('seed')}.png"
        dest = work / fname
        urllib.request.urlretrieve(img["url"], dest)
        dr.upload(dest, out_dir, fname, "image/png")
        made += 1
        note = "（安全チェックで黒くなった可能性あり）" if nsfw else ""
        print(f"  {fname} をドライブに入れました{note}")
        log.append(f"{i + 1}: {fname}{note}")

    old = dr.get_text("記録.txt", out_dir)
    dr.put_text("記録.txt", out_dir, "\n".join(log) + "\n\n" + old)
    print(f"できた枚数：{made}/{count}")
    if made == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
