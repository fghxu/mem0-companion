"""One-off probe: can we construct Memory and do add(infer=False)+search against the
live Qdrant WITHOUT the LLM? Scratch user_id, deleted after. Read-only re: real data.
"""
import os
import sys
import time

sys.path.insert(0, r"C:\git\ad-hoc\mem0-install")
os.environ["MEM0_TELEMETRY"] = "False"
import mem0_local  # noqa: E402

uid = f"smoke-probe-{int(time.time())}"
try:
    m = mem0_local.get_memory()
    print("Memory constructed OK")
    r = m.add([{"role": "user", "content": "The Qdrant port is 6333 on this machine."}],
              user_id=uid, infer=False)
    print("add(infer=False) OK:", r.get("results") and len(r["results"]), "ids")
    s = m.search("what port is Qdrant", filters={"user_id": uid}, limit=3)
    print("search OK:", len(s.get("results", [])), "results")
    if s.get("results"):
        print("  top:", s["results"][0].get("memory", "")[:80])
finally:
    # mem0ai 2.2.1 has NO Memory.delete_user, and Memory.get_all now REQUIRES a
    # user_id/agent_id/run_id filter — so enumerate the scratch scope via the Qdrant
    # REST scroll and delete by point id. (A silently failing cleanup here is how a
    # probe leftover once landed in the real collection - see PROGRESS session note 3.)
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
    except Exception as e:  # noqa: BLE001
        print("cleanup failed:", e)
