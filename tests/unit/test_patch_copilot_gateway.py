"""T-GW-01..13 — the portable Copilot gateway patcher (scripts/patch_copilot_gateway.py).

Authority: recall-fidelity spec §6.1/§6.2 and TDD §0 item 8 + the Phase 4 gateway
table. Every case runs against a SYNTHETIC minified fixture — the real installed
extension bundle is never written by these tests (the CLI tests point
``--extension-js`` at tmp copies or monkeypatch ``Path.home``).

The fixture aliases (``fe``/``Sc``/``Wt``/``oB``) are deliberately different from the
real 2.15.2 bundle's (``de``/``$c``/``Kt``/``oB``) so a test can never pass by
accidentally asserting the real values.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

SCRIPT = ROOT / "scripts" / "patch_copilot_gateway.py"
SPEC = importlib.util.spec_from_file_location("patch_copilot_gateway", SCRIPT)
gw = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gw)

EXT_DIR = Path("suhaibbinyounis.github-copilot-api-vscode-2.15.2") / "dist"
EXT_DIR_9 = Path("suhaibbinyounis.github-copilot-api-vscode-2.9.0") / "dist"
EXT_DIR_14 = Path("suhaibbinyounis.github-copilot-api-vscode-2.14.0") / "dist"

# --------------------------------------------------------------------- fixture

# A synthetic minified gateway class. It carries every anchor extract_aliases
# needs, all four gateway methods, the helper methods the generated code calls,
# and a "tricky" method whose body contains braces in strings, comments and a
# nested `${ {a:1} }` template expression (T-GW-03).
FIXTURE = (
    'class Gateway{"use strict";'
    'redactPromptString(s){return String(s).replace(/secret/g,"[redacted]")}'
    'flattenMessageContent(c){return typeof c=="string"?c:Array.isArray(c)'
    '?c.map(x=>x.text||"").join(""):""}'
    'injectSystemPrompt(m){return m}'
    'convertAnthropicContentToLMParts(c,r){return[]}'
    'extractTextFromPart(p){return""}'
    'resolveModel(m){return m||"gpt"}'
    'findModel(m,l){return l[0]}'
    'runWithConcurrency(f){return f()}'
    'logRequest(){}'
    'anthropicMessagesToLmMessages(e){return e.map(m=>'
    'm.role==="assistant"?fe.LanguageModelChatMessage.Assistant(String(m.content))'
    ':fe.LanguageModelChatMessage.User(String(m.content)))}'
    'async processResponsesApi(e){let n=[];'
    'e.instructions&&n.push({role:"system",content:e.instructions});'
    'let i=[];for(let $ of n){let z=this.redactPromptString(String($.content));'
    '$.role==="assistant"?i.push(fe.LanguageModelChatMessage.Assistant(z))'
    ':i.push(fe.LanguageModelChatMessage.User(z))}'
    'let s=await fe.lm.selectChatModels();'
    'if(!s||s.length===0)throw new Wt(503,"No language model available.",'
    '"service_unavailable","no_models_available");'
    'return{id:`resp-${(0,Sc.randomUUID)()}`,object:"response",output:[],'
    'usage:{input_tokens:0,output_tokens:0}}}'
    'async processStreamingResponsesApi(e,r,n,i,o){n.writeHead(200,'
    '{"Content-Type":"text/event-stream"});'
    'n.write(`event: response.created\\ndata: {"type":"response.created"}\\n\\n`);'
    'n.end()}'
    'async processAnthropicMessages(e){let r=[];'
    'for(let h of e.messages){let b=this.convertAnthropicContentToLMParts(h.content,h.role);'
    'h.role==="user"?r.push(fe.LanguageModelChatMessage.User(b))'
    ':r.push(fe.LanguageModelChatMessage.Assistant(b))}'
    'return{id:"ant-"+(0,Sc.randomUUID)(),content:oB(j.callId,'
    '()=>`toolu_${(0,Sc.randomUUID)().replace(/-/g,"").slice(0,24)}`)}}'
    'async processStreamingAnthropicMessages(e,r,n,i,o,s){n.writeHead(200);n.end()}'
    'async trickyMethod(e){let a="}";let b="{";let d="{{";'
    '// } a line comment with a brace\n'
    '/* } a block comment with a brace */'
    'let c=`x ${ {a:1} } y`;return a+b+c+d}'
    'async trailingMethod(){return 1}'
    '}'
)

# Same anchors, but the tool-id helper is called with a parenthesised fallback.
FIXTURE_PAREN = FIXTURE.replace(
    "content:oB(j.callId,()=>", "content:oB(j.callId,(()=>)"
)

RESPONSES_SIG = "async processResponsesApi("
STREAM_RESPONSES_SIG = "async processStreamingResponsesApi("
ANTHROPIC_SIG = "async processAnthropicMessages("
STREAM_ANTHROPIC_SIG = "async processStreamingAnthropicMessages("
ALL_SIGS = [RESPONSES_SIG, STREAM_RESPONSES_SIG, ANTHROPIC_SIG, STREAM_ANTHROPIC_SIG]


def method_src(bundle: str, signature: str) -> str:
    """Extract one method's full source from a bundle using the patcher's scanner."""
    start = bundle.index(signature)
    end = gw._scan_balanced(bundle, bundle.index("{", start))
    return bundle[start:end]


def write_bundle(tmp_path: Path, text: str = FIXTURE) -> Path:
    bundle = tmp_path / "extension.js"
    bundle.parent.mkdir(parents=True, exist_ok=True)
    bundle.write_text(text, encoding="utf-8")
    return bundle


def run_cli(capsys, *argv) -> tuple[int, dict]:
    code = gw.main(list(argv))
    out = capsys.readouterr().out
    try:
        payload = json.loads(out)
    except json.JSONDecodeError:  # pragma: no cover - surfaces CLI regressions
        pytest.fail(f"CLI did not print JSON: {out!r}")
    return code, payload


# --------------------------------------------------------------------- T-GW-01


def test_extract_aliases_extracts_actual_minified_identifiers():
    """T-GW-01: aliases come from the bundle, and the parenthesised tool-id form works."""
    a = gw.extract_aliases(FIXTURE)
    assert a["vscode_ns"] == "fe"
    assert a["uuid_call"] == "Sc"
    assert a["http_err"] == "Wt"
    assert a["tool_id_fn"] == "oB"
    b = gw.extract_aliases(FIXTURE_PAREN)
    assert b["tool_id_fn"] == "oB"
    assert b["vscode_ns"] == "fe"


# --------------------------------------------------------------------- T-GW-02


@pytest.mark.parametrize(
    "anchor,label",
    [
        ("fe.LanguageModelChatMessage.User", "vscode_ns"),
        ("(0,Sc.randomUUID)()", "uuid_call"),
        ('throw new Wt(503,', "http_err"),
        ("oB(j.callId,()=>", "tool_id_fn"),
    ],
)
def test_extract_aliases_fails_clearly_when_anchor_missing(anchor, label):
    """T-GW-02: a missing anchor raises GatewayPatchError naming it, never partial aliases."""
    broken = FIXTURE.replace(anchor, "/*gone*/")
    with pytest.raises(gw.GatewayPatchError) as exc:
        gw.extract_aliases(broken)
    assert label in str(exc.value)


# --------------------------------------------------------------------- T-GW-03


def test_replace_js_method_handles_braces_strings_comments_and_nested_templates():
    """T-GW-03: the scanner ignores braces in strings, comments and ${ {…} } templates."""
    new = 'async trickyMethod(e){return "replaced"}'
    out = gw.replace_js_method(FIXTURE, "async trickyMethod(", new)
    assert new in out
    assert 'let a="}"' not in out
    assert "a line comment with a brace" not in out
    # Everything around the replaced method is byte-identical.
    start = FIXTURE.index("async trickyMethod(")
    end = gw._scan_balanced(FIXTURE, FIXTURE.index("{", start))
    assert out == FIXTURE[:start] + new + FIXTURE[end:]
    assert "async trailingMethod(){return 1}" in out
    # A naive brace counter over the result balances to zero.
    depth = 0
    for ch in out:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
    assert depth == 0


# --------------------------------------------------------------------- T-GW-04


def test_replace_js_method_errors_when_signature_missing():
    """T-GW-04: an unknown signature raises GatewayPatchError naming it."""
    with pytest.raises(gw.GatewayPatchError) as exc:
        gw.replace_js_method(FIXTURE, "async notThere(", "async notThere(){}")
    assert "async notThere(" in str(exc.value)


# --------------------------------------------------------------------- T-GW-05


def test_patch_bundle_adds_marker_once_and_is_idempotent():
    """T-GW-05: one marker, four methods, the converter survives, second patch is a no-op."""
    once = gw.patch_bundle(FIXTURE)
    assert once.count(gw.MARKER) == 1
    assert gw.is_patched(once) is True
    assert gw.patch_bundle(once) == once
    for sig in ALL_SIGS:
        assert once.count(sig) == 1, sig
    assert "anthropicMessagesToLmMessages" in once
    assert "anthropicMessagesToLmMessages" in once  # spelled with a single l
    assert "anthropicMessagesToLmMessagess" not in once
    # Aliases are still extractable from the patched bundle (regenerated code keeps them).
    a = gw.extract_aliases(once)
    assert (a["vscode_ns"], a["uuid_call"], a["http_err"], a["tool_id_fn"]) == \
        ("fe", "Sc", "Wt", "oB")


# --------------------------------------------------------------------- T-GW-06


def test_responses_patch_handles_developer_tools_and_function_calls():
    """T-GW-06: both Responses methods normalize roles/tools and surface function calls."""
    once = gw.patch_bundle(FIXTURE)
    plain = method_src(once, RESPONSES_SIG)
    stream = method_src(once, STREAM_RESPONSES_SIG)
    for src in (plain, stream):
        assert '"developer"' in src
        assert "[Developer]: " in src
        assert "[System]: " in src
        assert "injectSystemPrompt" in src
        assert "flattenMessageContent" in src
        assert "redactPromptString" in src
        # tools mapping with the OpenAI-style t.function fallback
        assert "inputSchema" in src
        assert ".function" in src
        assert "description" in src
        # tool_choice handling
        assert '"required"' in src
        assert "LanguageModelChatToolMode.Required" in src
        assert '"none"' in src
        assert "LanguageModelChatToolMode.Auto" in src
        # function_call -> ToolCallPart, function_call_output -> ToolResultPart
        assert "function_call" in src
        assert "LanguageModelToolCallPart" in src
        assert "function_call_output" in src
        assert "LanguageModelToolResultPart" in src
        assert "LanguageModelTextPart" in src
        assert "[Tool Output (" in src  # orphan fallback
        assert "countTokens" in src
        assert "Math.ceil(" in src
    # non-streaming output carries function_call items
    assert '"fc_"' in plain or "'fc_'" in plain or '"fc_"' in plain
    assert "fc_" in plain
    assert "call_id" in plain
    assert '"completed"' in plain
    # streaming emits the function-call SSE events and includes items in completed
    for token in ("response.output_item.added",
                  "response.function_call_arguments.delta",
                  "response.function_call_arguments.done",
                  "response.output_item.done",
                  "response.completed"):
        assert token in stream, token


# --------------------------------------------------------------------- T-GW-07


def test_anthropic_messages_patch_normalizes_developer_and_uses_converter():
    """T-GW-07: both Anthropic methods pre-normalize developer and use the real converter."""
    once = gw.patch_bundle(FIXTURE)
    for sig in (ANTHROPIC_SIG, STREAM_ANTHROPIC_SIG):
        src = method_src(once, sig)
        assert '"developer"' in src
        assert "[Developer]: " in src
        assert "e.system" in src
        assert "[System]: " in src
        assert "this.anthropicMessagesToLmMessages(normalizedMessages)" in src
        assert "convertAnthropicContentToLMParts" not in src


# --------------------------------------------------------------------- T-GW-08


def test_anthropic_streaming_state_machine_and_usage_patch():
    """T-GW-08: lazy text blocks, tool blocks close open text, real token usage."""
    src = method_src(gw.patch_bundle(FIXTURE), STREAM_ANTHROPIC_SIG)
    for token in ("nextIdx", "openTextIdx", "sawToolUse", "nextIdx++",
                  "content_block_start", "content_block_delta", "content_block_stop",
                  "input_json_delta", "nextIdx===0", '"tool_use"', '"end_turn"',
                  "countTokens", "Math.ceil(", "message_start", "message_delta"):
        assert token in src, token


# --------------------------------------------------------------------- T-GW-09


def _make_ext(root: Path, rel_dir: Path, text: str = FIXTURE) -> Path:
    p = root / rel_dir / "extension.js"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_discover_extension_js_sorts_semver_descending(tmp_path, monkeypatch):
    """T-GW-09: true semver across both roots, .vscode wins ties, None when absent."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert gw.discover_extension_js() is None

    v9 = _make_ext(tmp_path, Path(".vscode") / "extensions" / EXT_DIR_9)
    v15 = _make_ext(tmp_path, Path(".vscode") / "extensions" / EXT_DIR)
    assert gw.discover_extension_js() == v15

    ins14 = _make_ext(tmp_path, Path(".vscode-insiders") / "extensions" / EXT_DIR_14)
    assert gw.discover_extension_js() == v15  # 2.15.2 > 2.14.0 > 2.9.0
    v9.unlink()
    assert gw.discover_extension_js() == v15

    # Equal version in both roots -> the stable .vscode copy wins.
    ins15 = _make_ext(tmp_path, Path(".vscode-insiders") / "extensions" / EXT_DIR)
    assert gw.discover_extension_js() == v15
    v15.unlink()
    assert gw.discover_extension_js() == ins15
    ins14.unlink()


# --------------------------------------------------------------------- T-GW-10


def test_cli_check_not_installed_exits_zero(tmp_path, monkeypatch, capsys):
    """T-GW-10: --check on a machine without the extension reports not-installed, exit 0."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    code, payload = run_cli(capsys, "--check")
    assert code == 0
    assert payload["status"] == "not-installed"


# --------------------------------------------------------------------- T-GW-11


def test_cli_apply_check_revert_roundtrip(tmp_path, capsys):
    """T-GW-11: check/apply/apply/revert/revert are all exit 0 and leave the bytes intact."""
    bundle = write_bundle(tmp_path)
    original = bundle.read_bytes()

    code, payload = run_cli(capsys, "--check", "--extension-js", str(bundle))
    assert code == 0 and payload["status"] == "unpatched"

    code, payload = run_cli(capsys, "--apply", "--extension-js", str(bundle))
    assert code == 0 and payload["status"] == "patched"
    backup = bundle.with_name(bundle.name + ".mem0-orig.bak")
    assert backup.is_file()
    assert backup.read_bytes() == original
    patched = bundle.read_bytes()
    assert gw.MARKER in patched.decode("utf-8")

    code, payload = run_cli(capsys, "--check", "--extension-js", str(bundle))
    assert code == 0 and payload["status"] == "patched"

    code, payload = run_cli(capsys, "--apply", "--extension-js", str(bundle))
    assert code == 0 and payload["status"] == "already-patched"
    assert bundle.read_bytes() == patched
    assert backup.read_bytes() == original

    code, payload = run_cli(capsys, "--revert", "--extension-js", str(bundle))
    assert code == 0 and payload["status"] == "reverted"
    assert bundle.read_bytes() == original
    assert not backup.exists()

    code, payload = run_cli(capsys, "--revert", "--extension-js", str(bundle))
    assert code == 0 and payload["status"] == "no-backup"
    assert bundle.read_bytes() == original


# --------------------------------------------------------------------- T-GW-12


def test_cli_apply_with_explicit_extension_js_and_missing_file(tmp_path, capsys):
    """T-GW-12: --extension-js patches the given file; a missing path fails cleanly."""
    bundle = write_bundle(tmp_path)
    code, payload = run_cli(capsys, "--apply", "--extension-js", str(bundle))
    assert code == 0 and payload["status"] == "patched"
    assert gw.MARKER in bundle.read_text(encoding="utf-8")

    missing = tmp_path / "nope" / "extension.js"
    code, payload = run_cli(capsys, "--apply", "--extension-js", str(missing))
    assert code != 0
    assert payload["status"] == "error"
    assert "extension.js" in payload["message"] or str(missing) in payload["message"]


# --------------------------------------------------------------------- T-GW-13


def test_cli_apply_on_unpatchable_bundle_fails_without_backup(tmp_path, capsys):
    """T-GW-13: an unrecognizable bundle exits non-zero with no backup and no partial write."""
    broken = FIXTURE.replace('throw new Wt(503,', 'throw new Wt(500,')
    bundle = write_bundle(tmp_path, broken)
    original = bundle.read_bytes()
    code, payload = run_cli(capsys, "--apply", "--extension-js", str(bundle))
    assert code != 0
    assert payload["status"] == "error"
    assert bundle.read_bytes() == original
    assert not bundle.with_name(bundle.name + ".mem0-orig.bak").exists()

    # A bundle missing one of the gateway methods fails the same way.
    no_method = FIXTURE.replace(
        "async processAnthropicMessages(e){", "async renamedAway(e){"
    )
    bundle2 = write_bundle(tmp_path / "b2", no_method)
    before = bundle2.read_bytes()
    code, payload = run_cli(capsys, "--apply", "--extension-js", str(bundle2))
    assert code != 0
    assert payload["status"] == "error"
    assert bundle2.read_bytes() == before
    assert not bundle2.with_name(bundle2.name + ".mem0-orig.bak").exists()
