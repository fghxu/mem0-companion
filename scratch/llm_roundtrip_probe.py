"""Live LLM round-trip probe (LLM now UP on :3030).

Scratch user_id only, deleted in teardown. Verifies: keyring API key resolution,
Memory construction, add(infer=True) extraction, search, and delete_user cleanup.
Never touches the real `frank` scope.
"""
import os
import sys
import time

sys.path.insert(0, r"C:\git\ad-hoc\mem0-install")
os.environ["MEM0_TELEMETRY"] = "False"
import mem0_local  # noqa: E402

uid = f"llm-probe-{int(time.time())}"
ok = False
try:
    m = mem0_local.get_memory()
    print("Memory constructed OK")
    t0 = time.time()
    r = m.add(
        [{"role": "user", "content": "I always use uv to create Python venvs in this repo."}],
        user_id=uid,
        infer=True,
    )
    print(f"add(infer=True) OK in {time.time()-t0:.1f}s:", len(r.get("results", [])), "facts")
    for f in r.get("results", []):
        print("  -", f.get("event"), "|", (f.get("memory") or "")[:90])
    ok = bool(r.get("results"))
    s = m.search("what tool for python venvs", filters={"user_id": uid}, limit=3)
    print("search OK:", len(s.get("results", [])), "results")
    if s.get("results"):
        print("  top:", (s["results"][0].get("memory") or "")[:90])
except Exception as exc:  # noqa: BLE001
    print("FAILED:", type(exc).__name__, exc)
finally:
    # mem0ai 2.2.1 has NO Memory.delete_user; delete by point id via Qdrant REST.
    import json
    import urllib.request

    def qpost(path, body):
        req = urllib.request.Request(
            f"http://127.0.0.1:6333/collections/mem0/{path}",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        return json.load(urllib.request.urlopen(req))["result"]

    try:
        ids, off = [], None
        for _ in range(50):
            res = qpost("points/scroll", {"limit": 200, "with_payload": True, "offset": off})
            ids += [p["id"] for p in res["points"]
                    if (p.get("payload") or {}).get("user_id") == uid]
            off = res.get("next_page")
            if not off:
                break
        if ids:
            qpost("points/delete?wait=true", {"points": ids})
        print(f"cleanup: deleted {len(ids)} scratch point(s) for {uid}")
    except Exception as exc:  # noqa: BLE001
        print("cleanup FAILED:", exc)
print("LLM_ROUNDTRIP", "OK" if ok else "FAIL")
