# mia の TikTok を Buffer に予約する。tiktok/posts.json の「予約」が true の動画だけを送り、
# 送った記録を tiktok/state.json に残す（同じ動画は二度送らない）。鍵は GitHub の Secrets の BUFFER_API_KEY
import base64, datetime as dt, json, os, pathlib, sys, time, urllib.error, urllib.request

KEY = os.environ.get("BUFFER_API_KEY", "").strip()
DIR = pathlib.Path(__file__).parent / "tiktok"
STATE = DIR / "state.json"
JST = dt.timezone(dt.timedelta(hours=9))
UA = "post-queue/1.0"


def send(url, data, headers, timeout=60):
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Authorization": f"Bearer {KEY}", "User-Agent": UA, **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Buffer が断りました（{e.code}）：{e.read().decode(errors='replace')[:500].replace(KEY, '***')}")


def gql(query, **variables):
    r = send("https://api.buffer.com", json.dumps({"query": query, "variables": variables}).encode(),
             {"Content-Type": "application/json"})
    if r.get("errors"):
        raise RuntimeError("Buffer のエラー：" + json.dumps(r["errors"], ensure_ascii=False)[:800])
    return r["data"]


def channel():
    found = []
    for o in gql("query { account { organizations { id } } }")["account"]["organizations"]:
        q = "query($i: ChannelsInput!) { channels(input: $i) { id name service isDisconnected isQueuePaused } }"
        found += [(o["id"], c) for c in gql(q, i={"organizationId": o["id"]})["channels"] if c["service"] == "tiktok"]
    if len(found) != 1:
        raise RuntimeError(f"Buffer につながっている TikTok が {len(found)} 個です（1個のはず）")
    org, c = found[0]
    print(f"TikTok：{c['name']}")
    if c["isDisconnected"]:
        raise RuntimeError("Buffer と TikTok のつながりが切れています。Buffer の画面でつなぎ直してください")
    if c["isQueuePaused"]:
        raise RuntimeError("Buffer の予約が一時停止になっています")
    return org, c["id"]


def posts(org, ch):
    q = """query($i: PostsInput!, $a: String) { posts(first: 50, after: $a, input: $i) {
      edges { node { id text status dueAt schedulingType externalLink error { message }
        metadata { ... on TiktokPostMetadata { isAiGenerated } } } }
      pageInfo { hasNextPage endCursor } } }"""
    out, after = [], None
    while True:
        r = gql(q, i={"organizationId": org, "filter": {"channelIds": [ch]}}, a=after)["posts"]
        out += [e["node"] for e in r["edges"] or []]
        if not r["pageInfo"]["hasNextPage"]:
            return out
        after = r["pageInfo"]["endCursor"]


LIMIT = 10   # 無料の Buffer に入れておける予約の数


def upload(path, org):
    b = lambda s: base64.b64encode(s.encode()).decode()
    data = path.read_bytes()
    a = send("https://uploads.buffer.com/uploads", data, {
        "Tus-Resumable": "1.0.0", "Content-Type": "application/offset+octet-stream", "Upload-Length": str(len(data)),
        "Upload-Metadata": f"filename {b(path.name)},organizationId {b(org)}"}, 300)
    if a.get("status") != "ready":
        raise RuntimeError(f"動画の受け取りが終わりませんでした（{a.get('status')}）")
    return a["id"]


def when(p):
    return dt.datetime.fromisoformat(p["日時"]).replace(tzinfo=JST)


def same(p, n):
    return n["text"].strip() == p["文"].strip()


def main():
    if not KEY:
        sys.exit("BUFFER_API_KEY がまだ入っていません")
    plan = json.loads((DIR / "posts.json").read_text())
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    save = lambda: STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1) + "\n")
    org, ch = channel()
    have, now, bad = posts(org, ch), dt.datetime.now(JST), []
    for p in plan:
        k = p["動画"]
        if not p.get("予約") or p.get("取り消し") or k in state:
            continue
        old = next((n for n in have if same(p, n)), None)   # 送ったあとで記録に失敗したとき、二重にしない
        if old:
            state[k] = {"id": old["id"]}
            save()
            continue
        if when(p) < now + dt.timedelta(minutes=10):
            bad.append(f"{k}：予約の時刻を過ぎています")
            continue
        full = sum(n["status"] == "scheduled" for n in posts(org, ch)) >= LIMIT
        if full:   # 無料の Buffer は10件まで。空いたら、毎晩の見回りが入れる
            print(f"{k}｜枠待ち（Buffer の予約が {LIMIT} 件）")
            if when(p) < now + dt.timedelta(days=2):
                bad.append(f"{k}：公開まで2日を切りましたが、Buffer の枠が空いていません")
            continue
        asset = upload(DIR / k, org)
        r = gql("""mutation($i: CreatePostInput!) { createPost(input: $i) { __typename
            ... on PostActionSuccess { post { id } } ... on MutationError { message } } }""", i={
            "channelId": ch, "text": p["文"], "schedulingType": "automatic", "mode": "customScheduled",
            "dueAt": when(p).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "needsApproval": False, "assets": [{"video": {"id": asset}}],
            "metadata": {"tiktok": {"isAiGenerated": True}}})["createPost"]
        if not r.get("post"):
            bad.append(f"{k}：予約できませんでした（{r.get('message')}）")
            continue
        state[k] = {"id": r["post"]["id"]}
        save()
        time.sleep(3)
    # 「取り消し」が true の動画は、まだ公開前なら Buffer から消す（差しかえは、新しいほうを予約できてから）
    for p in plan:
        k = p["動画"]
        if not p.get("取り消し") or k not in state or state[k].get("取り消しずみ") or bad:
            continue
        n = next((n for n in posts(org, ch) if n["id"] == state[k]["id"]), None)
        if n and n["status"] != "scheduled":
            bad.append(f"{k}：もう取り消せません（{n['status']}）")
            continue
        if n:
            r = gql("""mutation($i: DeletePostInput!) { deletePost(input: $i) { __typename
                ... on DeletePostSuccess { id } ... on MutationError { message } } }""", i={"id": n["id"]})["deletePost"]
            if not r.get("id"):
                bad.append(f"{k}：取り消せませんでした（{r.get('message')}）")
                continue
        state[k]["取り消しずみ"] = True
        save()
        print(f"{k}｜取り消しました")
    # posts.json の文を直したら、同じ予約の文だけを書きかえる（予約は作り直さないので、二重にならない）
    now_have = {n["id"]: n for n in posts(org, ch)}
    for p in plan:
        k = p["動画"]
        n = now_have.get(state.get(k, {}).get("id"))
        if not n or state[k].get("取り消しずみ") or n["status"] != "scheduled" or same(p, n):
            continue
        r = gql("""mutation($i: EditPostInput!) { editPost(input: $i) { __typename
            ... on PostActionSuccess { post { id } } ... on MutationError { message } } }""", i={
            "id": n["id"], "text": p["文"], "metadata": {"tiktok": {"isAiGenerated": True}}})["editPost"]
        if r.get("post"):
            print(f"{k}｜文を直しました")
        else:
            bad.append(f"{k}：文を直せませんでした（{r.get('message')}）")
    # Buffer にある本物を読み直して、日時・AI の表示・自動かどうかを確かめる
    now_have = {n["id"]: n for n in posts(org, ch)}
    print(f"Buffer の予約：{sum(n['status'] == 'scheduled' for n in now_have.values())} 件")
    for p in plan:
        k = p["動画"]
        if k not in state or state[k].get("公開") or state[k].get("取り消しずみ"):
            continue
        n = now_have.get(state[k]["id"])
        if not n:
            bad.append(f"{k}：Buffer に見つかりません（Buffer で消したなら、posts.json からも外す）")
            continue
        due = dt.datetime.fromisoformat(n["dueAt"].replace("Z", "+00:00")).astimezone(JST) if n["dueAt"] else None
        ai = (n["metadata"] or {}).get("isAiGenerated")
        print(f"{k}｜{n['status']}｜{due:%m/%d %H:%M}｜AI表示 {ai}｜{n['schedulingType']}" if due else f"{k}｜{n['status']}")
        if n["status"] == "sent":
            state[k]["公開"] = n["externalLink"] or True
            save()
        elif n["status"] == "error":
            bad.append(f"{k}：公開に失敗（{(n['error'] or {}).get('message')}）")
        elif due and due < now - dt.timedelta(minutes=15):
            bad.append(f"{k}：時刻を過ぎても公開されていません（{n['status']}）")
        if n["status"] == "scheduled" and not same(p, n):
            bad.append(f"{k}：Buffer の文が posts.json とちがいます")
        if n["status"] == "scheduled" and due != when(p):
            bad.append(f"{k}：日時が posts.json とちがいます")
        if not ai:
            bad.append(f"{k}：AI生成の表示がオフです")
        if n["schedulingType"] != "automatic":
            bad.append(f"{k}：自動の公開になっていません")
    if bad:
        (DIR.parent / "tiktok_problem.txt").write_text("\n".join(bad))
        sys.exit("\n".join(bad))


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, urllib.error.URLError) as e:
        (DIR.parent / "tiktok_problem.txt").write_text(str(e))
        sys.exit(str(e))
