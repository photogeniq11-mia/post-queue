# -*- coding: utf-8 -*-
"""
TensorArt の API（TAMS）で、Z-Image＋キャラの LoRA を試す（GitHub Actions の tams-test で動く）

  1. モデルと LoRA の情報を聞く（使えるかの確かめ。クレジットはかからない）
  2. かかるクレジットを見積もる（かからない）
  3. RUN=1 のときだけ、実際に作ってドライブ「mia投稿／fal試し」に入れる
"""
import os, sys, json, time, hashlib, datetime, urllib.request, urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import drive_kit as dk  # noqa: E402

JST = datetime.timezone(datetime.timedelta(hours=9))


def env(n, d=""):
    v = (os.environ.get(n) or "").strip()
    return v if v else d


BASE = env("TAMS_ENDPOINT", "https://ap-east-1.tensorart.cloud").rstrip("/")
TOKEN = env("TAMS_TOKEN")


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={
        "Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json", "Accept": "application/json",
        "User-Agent": "tams-client/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")[:1500]


def main():
    if not TOKEN:
        sys.exit("TAMS_TOKEN が Secrets にありません")
    model, lora = env("MODEL_ID"), env("LORA_ID")
    for name, mid in (("ベースモデル", model), ("LoRA", lora)):
        if not mid:
            continue
        st, j = call("GET", f"/v1/models/{mid}")
        print(f"■ {name} {mid}：{st}")
        print(json.dumps(j, ensure_ascii=False)[:1500] if isinstance(j, dict) else j)

    w, h = (int(x) for x in env("SIZE", "768x1152").split("x"))
    diffusion = {
        "width": w, "height": h,
        "prompts": [{"text": env("PROMPT")}],
        "negativePrompts": [{"text": env("NEGATIVE")}],
        "sdModel": model, "sdVae": "Automatic",
        "steps": int(env("STEPS", "28")), "cfgScale": float(env("CFG", "5")), "clipSkip": 1,
    }
    if env("SAMPLER"):
        diffusion["sampler"] = env("SAMPLER")
    if lora:
        item = {"loraModel": lora, "weight": float(env("SCALE", "0.75"))}
        if env("TAMS_LORA_KEY"):
            item["loraAccessKey"] = env("TAMS_LORA_KEY")
        diffusion["lora"] = {"items": [item]}
    body = {
        "requestId": hashlib.md5(str(time.time()).encode()).hexdigest(),
        "stages": [{"type": "INPUT_INITIALIZE", "inputInitialize": {"seed": -1, "count": 1}},
                   {"type": "DIFFUSION", "diffusion": diffusion}],
    }
    st, j = call("POST", "/v1/jobs/credits", body)
    print(f"■ 見積もり：{st}", json.dumps(j, ensure_ascii=False)[:800] if isinstance(j, dict) else j)
    if env("RUN") != "1":
        print("RUN が 1 ではないので、作らずに終わります")
        return

    st, j = call("POST", "/v1/jobs", body)
    print(f"■ 作る：{st}", json.dumps(j, ensure_ascii=False)[:800] if isinstance(j, dict) else j)
    if st != 200 or not isinstance(j, dict):
        sys.exit(1)
    jid = (j.get("job") or {}).get("id")
    for _ in range(60):
        time.sleep(5)
        st, r = call("GET", f"/v1/jobs/{jid}")
        job = (r or {}).get("job", {}) if isinstance(r, dict) else {}
        status = job.get("status")
        print("  状態：", status)
        if status in ("SUCCESS", "FAILED", "CANCELED", "WAITING_FAILED"):
            break
    print(json.dumps(job, ensure_ascii=False)[:1500])
    imgs = (job.get("successInfo") or {}).get("images") or []
    if not imgs:
        sys.exit("画像が返ってきませんでした")
    auth = json.loads(env("GDRIVE_AUTH", "{}"))
    dr = dk.Drive(auth)
    out = dr.folder("fal試し", dk.root_id(dr))
    stamp = datetime.datetime.now(JST).strftime("%Y%m%d-%H%M")
    for i, im in enumerate(imgs, 1):
        dest = Path(f"/tmp/tams_{i}.png")
        urllib.request.urlretrieve(im["url"], dest)
        name = f"{stamp}_tams_{env('CHAR', 'lei')}_{i}.png"
        dr.upload(dest, out, name, "image/png")
        print(f"{name} をドライブに入れました")


if __name__ == "__main__":
    main()
