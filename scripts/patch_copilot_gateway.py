#!/usr/bin/env python3
"""Portable patcher for the Copilot API Gateway VS Code extension bundle.

Authority: recall-fidelity spec §6.1/§6.2 and TDD §0 item 8. The extension
(``suhaibbinyounis.github-copilot-api-vscode``) fronts GitHub Copilot's language
models with OpenAI ``/v1/responses`` and Anthropic ``/v1/messages`` routes. Its
gateway methods drop ``role: "developer"`` turns, mishandle ``function_call`` /
``function_call_output`` items, ignore the OpenAI ``t.function`` tool shape, and
never surface tool calls back to the caller — so mem0's Anthropic/Bedrock
extraction fails or silently loses tool traffic. This script rewrites the four
gateway methods in place, using aliases extracted from the *installed* bundle so
it survives point-release minification drift.

Safety contract (TDD §0 item 8):
  * ``--check``  : report not-installed | patched | unpatched (exit 0).
  * ``--apply``  : back up once to ``<file>.mem0-orig.bak`` (never overwritten),
                   write the patched bundle, idempotent (exit 0).
  * ``--revert`` : restore byte-for-byte and consume the backup (exit 0).
  * ``--extension-js <path>`` overrides discovery.
  * A missing or unpatchable bundle exits non-zero with a clear JSON error and
    leaves the original bytes and any backup untouched.

The real installed extension is only ever read by ``--check``; tests point
``--extension-js`` at synthetic fixtures.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

MARKER = "/* mem0-companion-gateway-patch:v1 */"
BACKUP_SUFFIX = ".mem0-orig.bak"
EXT_GLOB = "suhaibbinyounis.github-copilot-api-vscode-*"
DIST = "dist"
BUNDLE = "extension.js"

RESPONSES_SIG = "async processResponsesApi("
STREAM_RESPONSES_SIG = "async processStreamingResponsesApi("
ANTHROPIC_SIG = "async processAnthropicMessages("
STREAM_ANTHROPIC_SIG = "async processStreamingAnthropicMessages("


class GatewayPatchError(RuntimeError):
    """Raised when an anchor, alias, or method signature cannot be located."""


# --------------------------------------------------------------------- discovery

def _version_key(name: str) -> tuple[int, ...]:
    m = re.search(r"-(\d+(?:\.\d+)*)$", name)
    if not m:
        return (0,)
    return tuple(int(p) for p in m.group(1).split("."))


def _pad(key: tuple[int, ...], width: int = 4) -> tuple[int, ...]:
    key = tuple(key) + (0,) * width
    return key[:width]


def discover_extension_js(home: Path | None = None) -> Path | None:
    """Find the highest-version installed gateway bundle across both VS Code roots.

    Searches ``~/.vscode/extensions`` and ``~/.vscode-insiders/extensions`` for
    ``suhaibbinyounis.github-copilot-api-vscode-*/dist/extension.js``. Sorts by
    true semver descending; on an equal version the stable ``.vscode`` copy wins,
    then a lexical path tie-break for determinism. Returns ``None`` when absent.
    """
    home = Path(home) if home is not None else Path.home()
    roots = [
        (home / ".vscode" / "extensions", 0),
        (home / ".vscode-insiders" / "extensions", 1),
    ]
    candidates: list[tuple[tuple[int, ...], int, str, Path]] = []
    for root, priority in roots:
        if not root.is_dir():
            continue
        for ext_dir in root.glob(EXT_GLOB):
            bundle = ext_dir / DIST / BUNDLE
            if bundle.is_file():
                candidates.append(
                    (_pad(_version_key(ext_dir.name)), priority, str(bundle), bundle)
                )
    if not candidates:
        return None
    candidates.sort(key=lambda c: (tuple(-x for x in c[0]), c[1], c[2]))
    return candidates[0][3]


# --------------------------------------------------------------------- aliases

def extract_aliases(bundle: str) -> dict[str, str]:
    """Pull the minified identifiers the generated code must reuse.

    Aliases drift across point releases, so they are read from the bundle rather
    than hard-coded. Each missing anchor raises ``GatewayPatchError`` naming the
    alias, so a partial/wrong alias set is never returned.
    """
    patterns = {
        "vscode_ns": r"([A-Za-z0-9_$]+)\.LanguageModelChatMessage\.User",
        "uuid_call": r"\(\s*0\s*,\s*([A-Za-z0-9_$]+)\.randomUUID\s*\)\(\)",
        "http_err": r"throw new ([A-Za-z0-9_$]+)\(503,",
        "tool_id_fn": r"([A-Za-z0-9_$]+)\([A-Za-z0-9_$]+\.callId,\s*\(?\(\)\s*=>",
    }
    aliases: dict[str, str] = {}
    for label, pat in patterns.items():
        m = re.search(pat, bundle)
        if not m:
            raise GatewayPatchError(
                f"could not locate the {label!r} alias anchor {pat!r} in the bundle"
            )
        aliases[label] = m.group(1)
    return aliases


# --------------------------------------------------------------------- scanner

def _scan_balanced(text: str, open_index: int) -> int:
    """Return the index just past the ``}`` matching the ``{`` at ``open_index``.

    Braces inside ``'...'``, ``"..."``, and ```...` `` (including nested
    ``${ {…} }`` template expressions) and inside ``//`` / ``/* */`` comments are
    ignored, so a method body full of brace-bearing strings still scans cleanly.
    """
    if text[open_index] != "{":
        raise GatewayPatchError("scan start is not a '{'")
    depth = 0
    i = open_index
    n = len(text)
    in_single = in_double = in_template = False
    tmpl_stack: list[int] = []
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_single:
            if ch == "\\":
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if in_template:
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                in_template = False
                i += 1
                continue
            if ch == "$" and nxt == "{":
                tmpl_stack.append(depth)
                depth += 1
                in_template = False
                i += 2
                continue
            i += 1
            continue
        # code state
        if ch == "/" and nxt == "/":
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if ch == "/" and nxt == "*":
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        if ch == "`":
            in_template = True
            i += 1
            continue
        if ch == "{":
            depth += 1
            i += 1
            continue
        if ch == "}":
            depth -= 1
            if tmpl_stack and depth == tmpl_stack[-1]:
                tmpl_stack.pop()
                in_template = True
                i += 1
                continue
            if depth == 0:
                return i + 1
            i += 1
            continue
        i += 1
    raise GatewayPatchError("unbalanced braces while scanning a method body")


def _matching_paren(text: str, open_index: int) -> int:
    """Return the index of the ``)`` matching the ``(`` at ``open_index``."""
    depth = 0
    i = open_index
    n = len(text)
    in_single = in_double = in_template = False
    tmpl_stack: list[int] = []
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_single:
            if ch == "\\":
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if in_template:
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                in_template = False
                i += 1
                continue
            if ch == "$" and nxt == "{":
                tmpl_stack.append(depth)
                depth += 1
                in_template = False
                i += 2
                continue
            i += 1
            continue
        if ch == "/" and nxt == "/":
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if ch == "/" and nxt == "*":
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        if ch == "`":
            in_template = True
            i += 1
            continue
        if ch == "(":
            depth += 1
            i += 1
            continue
        if ch == ")":
            depth -= 1
            if tmpl_stack and depth == tmpl_stack[-1]:
                tmpl_stack.pop()
                in_template = True
                i += 1
                continue
            if depth == 0:
                return i
            i += 1
            continue
        i += 1
    raise GatewayPatchError("unbalanced parentheses while scanning a signature")


def replace_js_method(bundle: str, signature_prefix: str, new_method_src: str) -> str:
    """Replace the whole method whose signature starts with ``signature_prefix``.

    The method spans from the signature through its balanced body ``}``. Raises
    ``GatewayPatchError`` naming the signature when it is not present.
    """
    start = bundle.find(signature_prefix)
    if start < 0:
        raise GatewayPatchError(f"method signature {signature_prefix!r} not found")
    paren_open = bundle.find("(", start)
    if paren_open < 0:
        raise GatewayPatchError(f"no parameter list for {signature_prefix!r}")
    paren_close = _matching_paren(bundle, paren_open)
    body_open = bundle.find("{", paren_close)
    if body_open < 0:
        raise GatewayPatchError(f"no method body for {signature_prefix!r}")
    end = _scan_balanced(bundle, body_open)
    return bundle[:start] + new_method_src + bundle[end:]


# --------------------------------------------------------------------- methods

# The four replacement methods. ``__VSC__``/``__UUID__``/``__HTTP__``/``__TOOL__``
# are substituted with the aliases extracted from the installed bundle. They are
# grounded in the real 2.15.2 method bodies (same helper calls, same SSE event
# names, same response envelope) with the §6.2 fixes layered on.

_RESPONSES = r"""async processResponsesApi(e){let r=e?.input,i=[];if(e.instructions){i.push(__VSC__.LanguageModelChatMessage.User(`[System]: ${this.redactPromptString(String(e.instructions))}`))}else{let pre=this.injectSystemPrompt([]);for(let m of pre||[]){let c=typeof m.content=="string"?m.content:this.flattenMessageContent(m.content);i.push(__VSC__.LanguageModelChatMessage.User(this.redactPromptString(String(c))))}}if(typeof r=="string"){i.push(__VSC__.LanguageModelChatMessage.User(this.redactPromptString(r)))}else if(Array.isArray(r)){for(let idx=0;idx<r.length;idx++){let item=r[idx];if(typeof item=="string"){i.push(__VSC__.LanguageModelChatMessage.User(this.redactPromptString(item)));continue}let t=item.type;if(t==="function_call"){let calls=[];let j=idx;while(j<r.length&&r[j]&&r[j].type==="function_call"){let it=r[j];let args=it.arguments??"";let cid=it.call_id||it.id||"";let parsed=typeof args=="string"?(()=>{try{return JSON.parse(args||"{}")}catch{return{}}})():args;let raw=typeof args=="string"?args:JSON.stringify(args??{});calls.push({cid,name:it.name||"",parsed,raw});j++}let outs=[];let k=j;while(k<r.length&&r[k]&&r[k].type==="function_call_output"){let it=r[k];let out=it.output??"";let outStr=typeof out=="string"?out:this.flattenMessageContent(out);outs.push({cid:it.call_id||"",text:outStr});k++}let callIds=new Set(calls.map(x=>x.cid).filter(Boolean));let outIds=new Set(outs.map(x=>x.cid).filter(Boolean));let allPaired=calls.length>0&&calls.every(x=>x.cid&&outIds.has(x.cid))&&outs.every(x=>x.cid&&callIds.has(x.cid));if(allPaired){i.push(__VSC__.LanguageModelChatMessage.Assistant(calls.map(x=>new __VSC__.LanguageModelToolCallPart(x.cid,x.name,x.parsed))));i.push(__VSC__.LanguageModelChatMessage.User(outs.map(x=>new __VSC__.LanguageModelToolResultPart(x.cid,[new __VSC__.LanguageModelTextPart(this.redactPromptString(String(x.text)))]))));idx=k-1}else{for(let c of calls){i.push(__VSC__.LanguageModelChatMessage.Assistant(this.redactPromptString(`[Tool Call ${c.name}(${c.cid||"unknown"})]: ${c.raw}`)))}idx=j-1}continue}else if(t==="function_call_output"){let out=item.output??"";let outStr=typeof out=="string"?out:this.flattenMessageContent(out);let cid=item.call_id||"";i.push(__VSC__.LanguageModelChatMessage.User(this.redactPromptString(`[Tool Output (${cid||"unknown"})]: ${outStr}`)))}else if(t==="message"||!t){let role=item.role||"user";let content=this.flattenMessageContent(item.content);if(role==="system"){i.push(__VSC__.LanguageModelChatMessage.User(`[System]: ${this.redactPromptString(String(content))}`))}else if(role==="developer"){i.push(__VSC__.LanguageModelChatMessage.User(`[Developer]: ${this.redactPromptString(String(content))}`))}else if(role==="assistant"){i.push(__VSC__.LanguageModelChatMessage.Assistant(this.redactPromptString(String(content))))}else{i.push(__VSC__.LanguageModelChatMessage.User(this.redactPromptString(String(content))))}}}}let o=this.resolveModel(e?.model),s=await __VSC__.lm.selectChatModels();if(!s||s.length===0)throw new __HTTP__(503,"No language model available. Ensure a language model provider (e.g. GitHub Copilot) is installed and signed in.","service_unavailable","no_models_available");let c=this.findModel(o,s);if(!c)throw new __HTTP__(404,`Model "${o}" not found. Available models: ${s.map($=>$.id).join(", ")}`,"invalid_request_error","model_not_found");let opts={justification:"Processing Responses API request via Copilot API Gateway"};if(e.tools&&e.tools.length>0&&e.tool_choice!=="none"){opts.tools=e.tools.map(t=>({name:t.name||t.function?.name||"",description:t.description||t.function?.description||"",inputSchema:t.parameters||t.input_schema||t.function?.parameters||t.function?.input_schema||{type:"object",properties:{}}}));let tc=e.tool_choice;opts.toolMode=(tc==="required"||tc?.type==="required"||tc==="any"||tc==="tool")?__VSC__.LanguageModelChatToolMode.Required:__VSC__.LanguageModelChatToolMode.Auto}let f=await this.runWithConcurrency(async()=>{let $=new __VSC__.CancellationTokenSource;let text="";let calls=[];try{let z=await c.sendRequest(i,opts,$.token);for await(let j of z.stream){if(j instanceof __VSC__.LanguageModelTextPart)text+=j.value;else if(j instanceof __VSC__.LanguageModelToolCallPart){let inp=j.input;calls.push({call_id:j.callId||`call_${(0,__UUID__.randomUUID)().replace(/-/g,"").slice(0,24)}`,name:j.name,arguments:typeof inp=="string"?inp:JSON.stringify(inp??{})})}else{let K=this.extractTextFromPart(j);K&&(text+=K)}}return{text,calls}}finally{$.dispose()}});let b=0,w=0;try{let $=i.map(m=>typeof m.content=="string"?m.content:(m.content||[]).map(p=>p.value||p.text||"").join("")).join("\n");b=await c.countTokens($);w=await c.countTokens(f.text||"")}catch{b=Math.ceil(JSON.stringify(i).length/4);w=Math.ceil((f.text||"").length/4)}let k=Math.floor(Date.now()/1e3);let output=[{type:"message",id:`msg-${(0,__UUID__.randomUUID)()}`,status:"completed",role:"assistant",content:[{type:"output_text",text:f.text||"",annotations:[]}]}];for(let call of f.calls){output.push({type:"function_call",id:"fc_"+(0,__UUID__.randomUUID)().replace(/-/g,""),call_id:call.call_id,name:call.name,arguments:call.arguments,status:"completed"})}return{id:`resp-${(0,__UUID__.randomUUID)()}`,object:"response",created_at:k,completed_at:k,model:o,status:"completed",error:null,incomplete_details:null,instructions:e.instructions??null,max_output_tokens:e.max_output_tokens??null,output,parallel_tool_calls:!0,previous_response_id:e.previous_response_id??null,reasoning:{effort:e.reasoning?.effort??null,summary:null},store:e.store??!0,temperature:e.temperature??1,text:{format:e.text?.format??{type:"text"}},tool_choice:e.tool_choice??"auto",tools:e.tools??[],top_p:e.top_p??1,truncation:"disabled",usage:{input_tokens:b,input_tokens_details:{cached_tokens:0},output_tokens:w,output_tokens_details:{reasoning_tokens:0},total_tokens:b+w},user:null,metadata:e.metadata??{}}}"""

_STREAM_RESPONSES = r"""async processStreamingResponsesApi(e,r,n,i,o){let s=e?.input,f=[];if(e.instructions){f.push(__VSC__.LanguageModelChatMessage.User(`[System]: ${this.redactPromptString(String(e.instructions))}`))}else{let pre=this.injectSystemPrompt([]);for(let m of pre||[]){let c=typeof m.content=="string"?m.content:this.flattenMessageContent(m.content);f.push(__VSC__.LanguageModelChatMessage.User(this.redactPromptString(String(c))))}}if(typeof s=="string"){f.push(__VSC__.LanguageModelChatMessage.User(this.redactPromptString(s)))}else if(Array.isArray(s)){for(let idx=0;idx<s.length;idx++){let item=s[idx];if(typeof item=="string"){f.push(__VSC__.LanguageModelChatMessage.User(this.redactPromptString(item)));continue}let t=item.type;if(t==="function_call"){let calls=[];let j=idx;while(j<s.length&&s[j]&&s[j].type==="function_call"){let it=s[j];let args=it.arguments??"";let cid=it.call_id||it.id||"";let parsed=typeof args=="string"?(()=>{try{return JSON.parse(args||"{}")}catch{return{}}})():args;let raw=typeof args=="string"?args:JSON.stringify(args??{});calls.push({cid,name:it.name||"",parsed,raw});j++}let outs=[];let k=j;while(k<s.length&&s[k]&&s[k].type==="function_call_output"){let it=s[k];let out=it.output??"";let outStr=typeof out=="string"?out:this.flattenMessageContent(out);outs.push({cid:it.call_id||"",text:outStr});k++}let callIds=new Set(calls.map(x=>x.cid).filter(Boolean));let outIds=new Set(outs.map(x=>x.cid).filter(Boolean));let allPaired=calls.length>0&&calls.every(x=>x.cid&&outIds.has(x.cid))&&outs.every(x=>x.cid&&callIds.has(x.cid));if(allPaired){f.push(__VSC__.LanguageModelChatMessage.Assistant(calls.map(x=>new __VSC__.LanguageModelToolCallPart(x.cid,x.name,x.parsed))));f.push(__VSC__.LanguageModelChatMessage.User(outs.map(x=>new __VSC__.LanguageModelToolResultPart(x.cid,[new __VSC__.LanguageModelTextPart(this.redactPromptString(String(x.text)))]))));idx=k-1}else{for(let c of calls){f.push(__VSC__.LanguageModelChatMessage.Assistant(this.redactPromptString(`[Tool Call ${c.name}(${c.cid||"unknown"})]: ${c.raw}`)))}idx=j-1}continue}else if(t==="function_call_output"){let out=item.output??"";let outStr=typeof out=="string"?out:this.flattenMessageContent(out);let cid=item.call_id||"";f.push(__VSC__.LanguageModelChatMessage.User(this.redactPromptString(`[Tool Output (${cid||"unknown"})]: ${outStr}`)))}else if(t==="message"||!t){let role=item.role||"user";let content=this.flattenMessageContent(item.content);if(role==="system"){f.push(__VSC__.LanguageModelChatMessage.User(`[System]: ${this.redactPromptString(String(content))}`))}else if(role==="developer"){f.push(__VSC__.LanguageModelChatMessage.User(`[Developer]: ${this.redactPromptString(String(content))}`))}else if(role==="assistant"){f.push(__VSC__.LanguageModelChatMessage.Assistant(this.redactPromptString(String(content))))}else{f.push(__VSC__.LanguageModelChatMessage.User(this.redactPromptString(String(content))))}}}}let h=this.resolveModel(e?.model),b=`resp-${(0,__UUID__.randomUUID)()}`,w=`msg-${(0,__UUID__.randomUUID)()}`;n.writeHead(200,{"Content-Type":"text/event-stream","Cache-Control":"no-cache",Connection:"keep-alive","Access-Control-Allow-Origin":"*"});let k=new __VSC__.CancellationTokenSource;r.on("close",()=>{k.cancel()});let $=setInterval(()=>{n.writableEnded||n.write(`: ping

`)},15e3),z="";try{let N=await __VSC__.lm.selectChatModels();if(!N||N.length===0)throw new __HTTP__(503,"No language model available. Ensure a language model provider (e.g. GitHub Copilot) is installed and signed in.","service_unavailable","no_models_available");let j=this.findModel(h,N);if(!j)throw new __HTTP__(404,`Model "${h}" not found.`,"invalid_request_error","model_not_found");let opts={};if(e.tools&&e.tools.length>0&&e.tool_choice!=="none"){opts.tools=e.tools.map(t=>({name:t.name||t.function?.name||"",description:t.description||t.function?.description||"",inputSchema:t.parameters||t.input_schema||t.function?.parameters||t.function?.input_schema||{type:"object",properties:{}}}));let tc=e.tool_choice;opts.toolMode=(tc==="required"||tc?.type==="required"||tc==="any"||tc==="tool")?__VSC__.LanguageModelChatToolMode.Required:__VSC__.LanguageModelChatToolMode.Auto}let K=await j.sendRequest(f,opts,k.token),me=Math.floor(Date.now()/1e3);n.write(`event: response.created
data: ${JSON.stringify({type:"response.created",response:{id:b,object:"response",created_at:me,completed_at:null,model:h,status:"in_progress",error:null,output:[],usage:null}})}

`);n.write(`event: response.output_item.added
data: ${JSON.stringify({type:"response.output_item.added",output_index:0,item:{type:"message",id:w,status:"in_progress",role:"assistant",content:[]}})}

`);n.write(`event: response.content_part.added
data: ${JSON.stringify({type:"response.content_part.added",item_id:w,output_index:0,content_index:0,part:{type:"output_text",text:"",annotations:[]}})}

`);let fcIndex=0,fcItems=[];for await(let ne of K.stream){if(k.token.isCancellationRequested)break;if(ne instanceof __VSC__.LanguageModelTextPart){z+=ne.value;n.write(`event: response.output_text.delta
data: ${JSON.stringify({type:"response.output_text.delta",item_id:w,content_index:0,delta:ne.value})}

`)}else if(ne instanceof __VSC__.LanguageModelToolCallPart){fcIndex++;let cid=ne.callId||`call_${(0,__UUID__.randomUUID)().replace(/-/g,"").slice(0,24)}`;let inp=ne.input;let argStr=typeof inp=="string"?inp:JSON.stringify(inp??{});let itemId="fc_"+(0,__UUID__.randomUUID)().replace(/-/g,"");n.write(`event: response.output_item.added
data: ${JSON.stringify({type:"response.output_item.added",output_index:fcIndex,item:{type:"function_call",id:itemId,call_id:cid,name:ne.name,arguments:""}})}

`);n.write(`event: response.function_call_arguments.delta
data: ${JSON.stringify({type:"response.function_call_arguments.delta",item_id:itemId,output_index:fcIndex,delta:argStr})}

`);n.write(`event: response.function_call_arguments.done
data: ${JSON.stringify({type:"response.function_call_arguments.done",item_id:itemId,output_index:fcIndex,name:ne.name,arguments:argStr})}

`);n.write(`event: response.output_item.done
data: ${JSON.stringify({type:"response.output_item.done",output_index:fcIndex,item:{type:"function_call",id:itemId,call_id:cid,name:ne.name,arguments:argStr,status:"completed"}})}

`);fcItems.push({type:"function_call",id:itemId,call_id:cid,name:ne.name,arguments:argStr,status:"completed"})}else{let ke=this.extractTextFromPart(ne);ke&&(z+=ke,n.write(`event: response.output_text.delta
data: ${JSON.stringify({type:"response.output_text.delta",item_id:w,content_index:0,delta:ke})}

`))}}if(!k.token.isCancellationRequested){n.write(`event: response.content_part.done
data: ${JSON.stringify({type:"response.content_part.done",item_id:w,output_index:0,content_index:0,part:{type:"output_text",text:z,annotations:[]}})}

`);n.write(`event: response.output_item.done
data: ${JSON.stringify({type:"response.output_item.done",output_index:0,item:{type:"message",id:w,status:"completed",role:"assistant",content:[{type:"output_text",text:z,annotations:[]}]}})}

`);let ne=0,ke=0;try{let wt=f.map(ot=>typeof ot.content=="string"?ot.content:(ot.content||[]).map(p=>p.value||p.text||"").join("")).join("\n");ne=await j.countTokens(wt),ke=await j.countTokens(z)}catch{ne=Math.ceil(JSON.stringify(f).length/4),ke=Math.ceil(z.length/4)}let ve=Math.floor(Date.now()/1e3);n.write(`event: response.completed
data: ${JSON.stringify({type:"response.completed",response:{id:b,object:"response",created_at:me,completed_at:ve,model:h,status:"completed",error:null,output:[{type:"message",id:w,status:"completed",role:"assistant",content:[{type:"output_text",text:z,annotations:[]}]}].concat(fcItems),usage:{input_tokens:ne,input_tokens_details:{cached_tokens:0},output_tokens:ke,output_tokens_details:{reasoning_tokens:0},total_tokens:ne+ke}}})}

`);n.end(),i&&this.logRequest(i,"POST","/v1/responses",200,Date.now()-(o||0),{requestPayload:e,responsePayload:{id:b,content:z},tokensIn:ne,tokensOut:ke,model:h})}}catch(N){if(k.token.isCancellationRequested)return;let j=N instanceof __HTTP__?N:new __HTTP__(500,N.message||"Internal Server Error","api_error");!n.writableEnded&&!n.destroyed&&(n.write(`event: error
data: ${JSON.stringify({type:"error",error:{type:j.type,message:j.message,code:j.code}})}

`),n.end())}finally{clearInterval($),k.dispose()}}"""

_ANTHROPIC = r"""async processAnthropicMessages(e){let normalizedMessages=(e.messages||[]).map(m=>{if(m.role==="developer"){let t=typeof m.content=="string"?m.content:Array.isArray(m.content)?m.content.map(x=>x.text||"").join(""):"";return{role:"user",content:`[Developer]: ${t}`}}return m});let r=[];let n=typeof e.system=="string"?e.system:Array.isArray(e.system)?e.system.map(h=>h.text||"").join("\n"):"";n&&r.push(__VSC__.LanguageModelChatMessage.User(`[System]: ${this.redactPromptString(n)}`));r=r.concat(this.anthropicMessagesToLmMessages(normalizedMessages));let i=this.resolveModel(e.model),o=await this.runWithConcurrency(async()=>{let h=await __VSC__.lm.selectChatModels();if(!h||h.length===0)throw new __HTTP__(503,"No language model available. Ensure a language model provider (e.g. GitHub Copilot) is installed and signed in.","service_unavailable","no_models_available");let b=this.findModel(i,h);if(!b)throw new __HTTP__(404,`Model "${i}" not found. Available models: ${h.map($=>$.id).join(", ")}`,"invalid_request_error","model_not_found");let w={};let tc0=typeof e.tool_choice=="string"?e.tool_choice:e.tool_choice?.type;if(e.tools&&e.tools.length>0&&tc0!=="none"){w.tools=e.tools.map(N=>({name:N.name||N.function?.name||"",description:N.description||N.function?.description||"",inputSchema:N.input_schema||N.parameters||N.function?.input_schema||N.function?.parameters||{type:"object",properties:{}}}));let $=e.tool_choice,z=typeof $=="string"?$:$?.type;w.toolMode=z==="any"||z==="tool"||z==="required"?__VSC__.LanguageModelChatToolMode.Required:__VSC__.LanguageModelChatToolMode.Auto}let k=new __VSC__.CancellationTokenSource;try{let $=await b.sendRequest(r,w,k.token),z=[],N="";for await(let j of $.stream){if(j instanceof __VSC__.LanguageModelTextPart)N+=j.value;else if(j instanceof __VSC__.LanguageModelToolCallPart){N&&(z.push({type:"text",text:N}),N="");let K=__TOOL__(j.callId,()=>`toolu_${(0,__UUID__.randomUUID)().replace(/-/g,"").slice(0,24)}`),me;if(typeof j.input=="string")try{me=JSON.parse(j.input||"{}")}catch{me={}}else me=j.input||{};z.push({type:"tool_use",id:K,name:j.name,input:me})}else{let K=this.extractTextFromPart(j);K&&(N+=K)}}return N&&z.push({type:"text",text:N}),{contentBlocks:z,lmModel:b}}finally{k.dispose()}});let s=0,c=0;try{let h=r.map(w=>typeof w.content=="string"?w.content:(w.content||[]).map(p=>p.value||p.text||"").join("")).join(" ");let b=o.contentBlocks.filter(w=>w.type==="text").map(w=>w.text).join("");s=await o.lmModel.countTokens(h),c=await o.lmModel.countTokens(b)}catch{s=Math.ceil(JSON.stringify(r).length/4),c=Math.ceil(o.contentBlocks.map(w=>w.text||"").join("").length/4)}let f=o.contentBlocks.some(h=>h.type==="tool_use");return{id:"ant-"+(0,__UUID__.randomUUID)(),type:"message",role:"assistant",content:o.contentBlocks.length>0?o.contentBlocks:[{type:"text",text:""}],model:i,stop_reason:f?"tool_use":"end_turn",stop_sequence:null,usage:{input_tokens:s,output_tokens:c}}}"""

_STREAM_ANTHROPIC = r"""async processStreamingAnthropicMessages(e,r,n,i,o,s){let normalizedMessages=(e.messages||[]).map(m=>{if(m.role==="developer"){let t=typeof m.content=="string"?m.content:Array.isArray(m.content)?m.content.map(x=>x.text||"").join(""):"";return{role:"user",content:`[Developer]: ${t}`}}return m});let c=[];let f=typeof e.system=="string"?e.system:Array.isArray(e.system)?e.system.map(N=>N.text||"").join("\n"):"";f&&c.push(__VSC__.LanguageModelChatMessage.User(`[System]: ${this.redactPromptString(f)}`));c=c.concat(this.anthropicMessagesToLmMessages(normalizedMessages));let h=this.resolveModel(e.model),b=c.map(N=>typeof N.content=="string"?N.content:(N.content||[]).map(j=>j.value||j.text||"").join(" ")).join("\n");n.writeHead(200,{"Content-Type":"text/event-stream","Cache-Control":"no-cache",Connection:"keep-alive","Access-Control-Allow-Origin":"*"});let w="ant-"+(0,__UUID__.randomUUID)(),k="",$=new __VSC__.CancellationTokenSource;r.on("close",()=>{$.cancel()});let z=setInterval(()=>{n.writableEnded||n.write(`: ping

`)},15e3);try{let N=await __VSC__.lm.selectChatModels();if(!N||N.length===0)throw new __HTTP__(503,"No language model available. Ensure a language model provider (e.g. GitHub Copilot) is installed and signed in.","service_unavailable","no_models_available");let j=this.findModel(h,N);if(!j)throw new __HTTP__(404,`Model "${h}" not found. Available models: ${N.map(ot=>ot.id).join(", ")}`,"invalid_request_error","model_not_found");let K={};let tc0=typeof e.tool_choice=="string"?e.tool_choice:e.tool_choice?.type;if(e.tools&&e.tools.length>0&&tc0!=="none"){K.tools=e.tools.map(tt=>({name:tt.name||tt.function?.name||"",description:tt.description||tt.function?.description||"",inputSchema:tt.input_schema||tt.parameters||tt.function?.input_schema||tt.function?.parameters||{type:"object",properties:{}}}));let ot=e.tool_choice,Gr=typeof ot=="string"?ot:ot?.type;K.toolMode=Gr==="any"||Gr==="tool"||Gr==="required"?__VSC__.LanguageModelChatToolMode.Required:__VSC__.LanguageModelChatToolMode.Auto}let me=await j.sendRequest(c,K,$.token),inTok=0,outTok=0;try{inTok=await j.countTokens(b,$.token)}catch{inTok=Math.ceil(b.length/4)}n.write(`event: message_start
data: ${JSON.stringify({type:"message_start",message:{id:w,type:"message",role:"assistant",content:[],model:h,stop_reason:null,stop_sequence:null,usage:{input_tokens:inTok,output_tokens:0}}})}

`);let nextIdx=0,openTextIdx=-1,sawToolUse=!1;for await(let ot of me.stream){if($.token.isCancellationRequested)break;if(ot instanceof __VSC__.LanguageModelTextPart){if(openTextIdx<0){openTextIdx=nextIdx++;n.write(`event: content_block_start
data: ${JSON.stringify({type:"content_block_start",index:openTextIdx,content_block:{type:"text",text:""}})}

`)}k+=ot.value,n.write(`event: content_block_delta
data: ${JSON.stringify({type:"content_block_delta",index:openTextIdx,delta:{type:"text_delta",text:ot.value}})}

`)}else if(ot instanceof __VSC__.LanguageModelToolCallPart){openTextIdx>=0&&(n.write(`event: content_block_stop
data: ${JSON.stringify({type:"content_block_stop",index:openTextIdx})}

`),openTextIdx=-1);sawToolUse=!0;let idx=nextIdx++,Gr=__TOOL__(ot.callId,()=>`toolu_${(0,__UUID__.randomUUID)().replace(/-/g,"").slice(0,24)}`),tt=typeof ot.input=="string"?ot.input:JSON.stringify(ot.input??{});n.write(`event: content_block_start
data: ${JSON.stringify({type:"content_block_start",index:idx,content_block:{type:"tool_use",id:Gr,name:ot.name,input:{}}})}

`),n.write(`event: content_block_delta
data: ${JSON.stringify({type:"content_block_delta",index:idx,delta:{type:"input_json_delta",partial_json:tt}})}

`),n.write(`event: content_block_stop
data: ${JSON.stringify({type:"content_block_stop",index:idx})}

`)}else{let Gr=this.extractTextFromPart(ot);Gr&&(openTextIdx<0&&(openTextIdx=nextIdx++,n.write(`event: content_block_start
data: ${JSON.stringify({type:"content_block_start",index:openTextIdx,content_block:{type:"text",text:""}})}

`)),k+=Gr,n.write(`event: content_block_delta
data: ${JSON.stringify({type:"content_block_delta",index:openTextIdx,delta:{type:"text_delta",text:Gr}})}

`))}}if(!$.token.isCancellationRequested){openTextIdx>=0?n.write(`event: content_block_stop
data: ${JSON.stringify({type:"content_block_stop",index:openTextIdx})}

`):nextIdx===0&&(n.write(`event: content_block_start
data: ${JSON.stringify({type:"content_block_start",index:0,content_block:{type:"text",text:""}})}

`),n.write(`event: content_block_stop
data: ${JSON.stringify({type:"content_block_stop",index:0})}

`));try{outTok=await j.countTokens(k,$.token)}catch{outTok=Math.ceil(k.length/4)}n.write(`event: message_delta
data: ${JSON.stringify({type:"message_delta",delta:{stop_reason:sawToolUse?"tool_use":"end_turn",stop_sequence:null},usage:{output_tokens:outTok}})}

`),n.write(`event: message_stop
data: ${JSON.stringify({type:"message_stop"})}

`),n.end();i&&this.logRequest(i,"POST","/v1/messages",200,Date.now()-(o||0),{requestPayload:e,responsePayload:{id:w,type:"message",content:[{type:"text",text:k}]},debugPayload:s,tokensIn:inTok,tokensOut:outTok,model:h})}}catch(N){if($.token.isCancellationRequested)return;let j=N instanceof __HTTP__?N:new __HTTP__(500,N.message||"Internal Server Error","server_error");i&&this.logRequest(i,"POST","/v1/messages",j.status,Date.now()-(o||0),{requestPayload:e,responsePayload:{type:"error",error:{type:j.code||"api_error",message:j.message}},debugPayload:s,error:j.message,model:e?.model}),!n.writableEnded&&!n.destroyed&&(n.write(`event: error
data: ${JSON.stringify({type:"error",error:{type:j.code||"api_error",message:j.message}})}

`),n.end())}finally{clearInterval(z),$.dispose()}}"""


def _render(tmpl: str, a: dict[str, str]) -> str:
    return (
        tmpl.replace("__VSC__", a["vscode_ns"])
        .replace("__UUID__", a["uuid_call"])
        .replace("__HTTP__", a["http_err"])
        .replace("__TOOL__", a["tool_id_fn"])
    )


def is_patched(bundle: str) -> bool:
    return MARKER in bundle


def patch_bundle(bundle: str) -> str:
    """Rewrite the four gateway methods and stamp the marker once (idempotent)."""
    if is_patched(bundle):
        return bundle
    a = extract_aliases(bundle)
    out = bundle
    out = replace_js_method(out, RESPONSES_SIG, _render(_RESPONSES, a))
    out = replace_js_method(out, STREAM_RESPONSES_SIG, _render(_STREAM_RESPONSES, a))
    out = replace_js_method(out, ANTHROPIC_SIG, _render(_ANTHROPIC, a))
    out = replace_js_method(out, STREAM_ANTHROPIC_SIG, _render(_STREAM_ANTHROPIC, a))
    return f"{MARKER}\n{out}"


# --------------------------------------------------------------------- CLI

def _emit(payload: dict) -> None:
    print(json.dumps(payload))


def _resolve_target(args) -> tuple[Path | None, dict | None]:
    """Return (target_path, error_payload). Exactly one is meaningful."""
    if args.extension_js:
        p = Path(args.extension_js)
        if not p.is_file():
            return None, {"status": "error",
                          "message": f"extension.js not found at {p}"}
        return p, None
    found = discover_extension_js()
    return found, None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="report patch state")
    mode.add_argument("--apply", action="store_true", help="patch the bundle")
    mode.add_argument("--revert", action="store_true", help="restore the backup")
    parser.add_argument("--extension-js", dest="extension_js", default=None,
                        help="explicit path to the gateway extension.js")
    args = parser.parse_args(argv)

    target, err = _resolve_target(args)
    if err is not None:
        _emit(err)
        return 2
    if target is None:
        # Discovery found nothing; only --check/--apply/--revert on a missing
        # install are benign (exit 0). --apply/--revert report not-installed too.
        _emit({"status": "not-installed"})
        return 0

    if args.check:
        bundle = target.read_text(encoding="utf-8")
        _emit({"status": "patched" if is_patched(bundle) else "unpatched",
               "path": str(target)})
        return 0

    if args.apply:
        bundle = target.read_text(encoding="utf-8")
        if is_patched(bundle):
            _emit({"status": "already-patched", "path": str(target)})
            return 0
        try:
            patched = patch_bundle(bundle)
        except GatewayPatchError as exc:
            _emit({"status": "error", "message": str(exc), "path": str(target)})
            return 1
        backup = target.with_name(target.name + BACKUP_SUFFIX)
        if not backup.exists():
            backup.write_bytes(target.read_bytes())
        target.write_text(patched, encoding="utf-8")
        _emit({"status": "patched", "path": str(target), "backup": str(backup)})
        return 0

    # --revert
    backup = target.with_name(target.name + BACKUP_SUFFIX)
    if not backup.is_file():
        _emit({"status": "no-backup", "path": str(target)})
        return 0
    target.write_bytes(backup.read_bytes())
    backup.unlink()
    _emit({"status": "reverted", "path": str(target)})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
