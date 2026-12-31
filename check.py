#!/usr/bin/env python3
"""PocketPool quick check — run from the project folder:  python3 check.py

1. Shows the live state of both free pools (/api/pools).
2. Sends one real chat request through the local API using your first API Key.
3. Prints the answer, or the exact error if it failed.

Optional:  python3 check.py "your prompt"   python3 check.py --stream "hi"
"""
import json
import os
import sys
import time
import urllib.request

BASE = os.environ.get("POCKETPOOL_URL", "http://127.0.0.1:8080").rstrip("/")
HERE = os.path.dirname(os.path.abspath(__file__))


def get(url, timeout=120):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def post(url, body, token=None, timeout=120):
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": "Bearer " + token} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def first_token():
    try:
        cfg = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))
        toks = cfg.get("tokens") or []
        if toks:
            return toks[0].get("token")
    except Exception:
        pass
    return None


def main():
    args = sys.argv[1:]
    stream = "--stream" in args
    args = [a for a in args if a != "--stream"]
    prompt = args[0] if args else "Reply with exactly one word: PONG"

    print("=" * 60)
    print("1) Pools")
    try:
        pools = get(BASE + "/api/pools", timeout=90)
        for p in pools.get("pools", []):
            live = p.get("live") or {}
            if live.get("ok"):
                print(f"   {p['name']:<15} OK   {live.get('ms')}ms  model={live.get('resolvedModel')}"
                      f"  reply={live.get('reply', '')[:40]!r}")
            else:
                ra = live.get("retryAfter")
                extra = f"  reset in {max(1, ra // 60)} min" if ra else ""
                print(f"   {p['name']:<15} DOWN status={live.get('status')} {live.get('error', '')[:60]}{extra}")
    except Exception as e:
        print("   pools check failed:", e)

    tok = first_token()
    if not tok:
        print("No API Key yet: open the dashboard and create one under API Keys.")
        return 1

    print("=" * 60)
    print("2) Chat request  (stream=%s)" % stream)
    body = {"model": "big-pickle", "max_tokens": 120, "stream": stream,
            "messages": [{"role": "user", "content": prompt}]}
    t0 = time.time()
    status, raw = post(BASE + "/v1/chat/completions", body, tok)
    print(f"   HTTP {status}  {int((time.time() - t0) * 1000)}ms")
    if status != 200:
        print("   FAILED:", raw[:400])
        return 1
    if stream:
        text = ""
        for line in raw.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                d = json.loads(payload)
            except Exception:
                continue
            for ch in d.get("choices", []) or []:
                delta = ch.get("delta") or {}
                if delta.get("content"):
                    text += delta["content"]
        print("   ANSWER:", (text or "(no content)").strip()[:400])
        return 0 if text.strip() else 1
    try:
        d = json.loads(raw)
        m = (d.get("choices") or [{}])[0].get("message") or {}
        answer = (m.get("content") or "").strip()
        print("   model  :", d.get("model"))
        print("   ANSWER :", (answer or "(no content — model answered in reasoning)")[:400])
        return 0 if d.get("choices") else 1
    except Exception as e:
        print("   bad response:", e, raw[:300])
        return 1


if __name__ == "__main__":
    sys.exit(main())
