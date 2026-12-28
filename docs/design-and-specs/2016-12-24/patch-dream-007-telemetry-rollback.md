# PATCH-DREAM-007: Telemetry Guard and Rollback Cache Cleanup

Applies to: branch feature/dreaming-phase-1a (after 8d64cd2, PATCH-DREAM-006)
Source: operator validation of PATCH-DREAM-006 on a Windows PC, 2026-12-27, on a scratch
copy of a real 5,429 memory collection, with real Bedrock calls
Audience: the coding agent. This document is self-contained.

## 1. Summary

### 1.1 What patch 006 achieved (verified, no action needed)

- Three consecutive LLM plans at DEFAULT caps ended `PLANNED`, rejected nothing as a whole,
  printed 0.9 MB, and used the smart tier every time (9,579 to 11,339 Sonnet tokens).
- Budget refusals are logged as `token-budget`. There are no `StructuredOutputError` entries.
- A full LLM apply at a 250,000 token budget made 52 calls (199,283 input tokens, 69,243 on
  the smart tier), applied 581 changes including 6 new points (4 corrections and 2 procedures
  written by the smart tier), and `dream rollback` restored the original: the payload
  fingerprint of every non-Dream point equalled the original, and the Dream-created points
  were soft-archived with `dream_state` `rolled_back`.
- No-LLM apply, newest-run rollback, `--cascade` and the dry run all behave as specified.

### 1.2 What is still wrong

1. P7-1 (medium, privacy): the Dream process leaves mem0 telemetry ON. A local fix exists and
   is verified. Apply the identical change upstream.
2. P7-2 (low): rollback leaves the cluster cache behind, and a `--no-llm` apply marks
   clusters `CLEAN`, so a later LLM run skips them.

### 1.3 Rules for this patch

- Do not edit `adapter/core/`.
- Write each test first and watch it fail, then fix (TDD), as in patches 002 to 006.
- Plain 7-bit ASCII in code comments and docs.

## 2. P7-1: Dream leaves mem0 telemetry enabled (medium)

### 2.1 Where

`adapter/mem0_adapter/dream/cli.py`, `main`. Related: `local_stack.configure_sdk` (sets
`MEM0_TELEMETRY=false`) and `dream/runtime.py` `_lemmatized` (imports mem0).

### 2.2 Problem

The adapter disables mem0 telemetry in `local_stack.configure_sdk` and in `install.py`. mem0
reads `MEM0_TELEMETRY` once, when `mem0.memory.telemetry` is first imported. The Dream process
imports mem0 earlier than `configure_sdk` runs: `runtime._lemmatized` does
`from mem0.utils.lemmatization import lemmatize_for_bm25`, which imports the mem0 package.
Nothing in `dream/cli.py`, `runctl.py` or `__main__.py` sets the variable first.

Measured in a fresh process with `MEM0_TELEMETRY` unset:

```text
from mem0_adapter.dream import runtime; runtime._lemmatized("x")
import mem0.memory.telemetry as t; print(t.MEM0_TELEMETRY)  -> True
```

Consequences seen on the operator PC when a Dream apply built a `Memory` object:

- a PostHog capture attempt, logged as `[PostHog] 1 event(s) not persisted ... SSLError`;
- mem0 created its own telemetry collection `mem0migrations` (empty, 384 dimensions) in the
  operator's Qdrant. It never existed before, and it did not reappear once the fix below was
  in place.

### 2.3 Fix (verified)

```diff
--- a/adapter/mem0_adapter/dream/cli.py
+++ b/adapter/mem0_adapter/dream/cli.py
 def main(argv: list[str] | None = None) -> int:
+    # The adapter never sends mem0 usage telemetry. mem0 reads this flag when it is first
+    # imported, and the Dream lemmatizer imports mem0 long before configure_sdk would set it.
+    os.environ["MEM0_TELEMETRY"] = "false"
     parser = argparse.ArgumentParser(prog="mem0_adapter dream")
```

### 2.4 Test (fails before the fix, passes after)

```python
def test_dream_cli_disables_mem0_telemetry_before_mem0_is_imported(make_cfg, monkeypatch):
    from mem0_adapter.dream import cli

    cfg = _cfg(make_cfg)
    monkeypatch.delenv("MEM0_TELEMETRY", raising=False)
    monkeypatch.setattr(cli, "_config", lambda _data_dir: cfg)
    cli.main(["status"])
    import os

    assert os.environ.get("MEM0_TELEMETRY") == "false"
```

### 2.5 Also check

Other entry points that import mem0 before `configure_sdk`: the capture worker, the MCP
server and the dispatcher hooks. For each, confirm the flag is `false` in a fresh process.
Prefer one helper (for example `platforms.disable_mem0_telemetry()`) called at the top of every
entry point.

### 2.6 Acceptance

In a fresh process started the way Task Scheduler starts it, with the variable unset, mem0's
`telemetry.MEM0_TELEMETRY` is `False` after the first Dream stage, and a Dream apply that
builds a `Memory` object does not create the `mem0migrations` collection.

## 3. P7-2: rollback leaves cluster cache rows, and --no-llm apply marks clusters CLEAN (low)

### 3.1 Where

`adapter/mem0_adapter/dream/runctl.py` (the `dream_cluster_cache` writes, about line 363) and
`dream/committer.py` `rollback_run`. The table has a `run_id` column.

### 3.2 Problem

After applying, rolling back and re-running on the scratch copy:

```text
cluster cache rows by status: CLEAN 25      (written by three COMPLETED --no-llm apply runs,
                                            all three then rolled back)
the next LLM apply: clusters 25 evaluated, but Stage 4 made no calls (nothing to review)
```

1. `rollback_run` never deletes the rows written by the run it rolls back. The cluster key is
   computed from the member state at the START of the run, so after the rollback the members
   are back in that state and the rows still match. The clusters are skipped until a member
   changes.
2. A `--no-llm` apply evaluates clusters without any LLM review but still records them as
   `CLEAN`. The cache key contains the models and the prompt version, but not whether the
   LLM ran.

This was observed for `CLEAN` rows. It likely also affects `PROCESSED` rows of a rolled-back
LLM run, but that was not tested (the LLM apply in the test ended `PARTIAL`, which writes no
cache rows).

### 3.3 Fix

1. In `rollback_run`, after a successful rollback, `DELETE FROM dream_cluster_cache WHERE
   run_id = ? AND user_id = ?` for the rolled-back run (and for the later runs a cascade
   rolls back).
2. Do not write `CLEAN` or `PROCESSED` rows when `no_llm` is true, or add `no_llm` to the
   cache key.

### 3.4 Tests

1. Apply a run that caches 3 clusters, roll it back, and assert the 3 rows are gone and that
   the next collect returns those clusters again.
2. A `no_llm` apply writes no cache rows, and a later LLM run still evaluates the clusters.

## 4. Order of work and acceptance

1. P7-1 (reference diff and test given). 2. P7-2. 3. Run the whole unit suite and report the
   counts. Add no failures beyond the known environment-only ones.
