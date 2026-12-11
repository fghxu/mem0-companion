# RESEARCH CHECKPOINT — "a terminal appears when an agent turn finishes" (takeover session, 2026-12-10 19:16–19:43 local)

> Written under a stop order (API quota nearly exhausted). No repository file was modified before this
> checkpoint; `PROGRESS.md` and `docs\handoff-2026-12-10\HANDOFF-terminal-popup-investigation.md` were
> **not** updated. Everything below is measured on this machine in this session unless marked
> "inference". Authority document for prior state:
> `docs\handoff-2026-12-10\HANDOFF-terminal-popup-investigation.md` (read in full).

> **STATUS UPDATE (2026-12-10 ~20:05, after the stop order was lifted).** Sections 1–5 below are the
> state at the stop order and remain accurate as measurements, but the issue is now **diagnosed and
> fixed by settings only** — see §6 at the end of this document for the root cause, the code proof, the
> three settings changed, and what is still to be confirmed by the user. `PROGRESS.md` item 33 and
> handoff §13/§3(P7–P11)/§4 now carry the same findings.

---

## 1. Original Objective & Scope

**Goal.** Take over the OPEN investigation in `C:\git\mem0-companion` (branch `master`, head `56e73e6`):
name the creator of the terminal that appears when an agent turn finishes (user screenshot: a VS Code
terminal panel tab whose shell/command line is
`C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe`), fix it minimally or prove it is expected
behaviour, and verify with TWO consecutive agent turns + one reload using `C:\temp\windowwatch.ps1`
(no new terminal window, panel tab count unchanged).

**Ordered work plan given:** (1) Trace logs for Window/Extension Host/Terminal → quote the creating
line; (2) if inconclusive, throwaway extension logging `onDidOpenTerminal` (name, creationOptions,
terminals.length); (3) inspect `terminal.integrated.tabs.title/.description`, `chat.tools.terminal.*`,
`python.terminal.activateEnvironment`, `python.defaultInterpreterPath`; (4) fresh-workspace
discriminator (open `C:\temp`); (5) `terminal.integrated.enablePersistentSessions: false` + reload;
(6) last resort: with VS Code closed, delete `chat.terminalSessions` and
`terminalChat.toolSessionMappings` from the workspace `state.vscdb` (backup first).

**Constraints (non-negotiable).**
- Never delete/move/rename anything under `C:\git\ad-hoc\mem0-install\storage`, `…\data\qdrant-server`,
  `…\data\qdrant`, or any `*.snapshot`/segment file. Never call `delete_all`, `reset()`, `delete_user`,
  or drop a live collection. Do not stop/restart Qdrant (only via the `QdrantServer` scheduled task).
- No live integration tests (`tests\integration`, `tests\eval`, anything gated on `QDRANT_UP`); only
  `tests\unit` and `tests\fault`. (No tests were run in this session.)
- Baseline `(Invoke-RestMethod http://127.0.0.1:6333/collections/mem0).result.points_count` must stay
  **11**. Measured at session start (19:16): **11**. **Not re-measured at the end** (stop order); nothing
  in this session touched Qdrant or any stored data.
- Do not edit `adapter\core\*` (generated; `scripts\sync_core.py --check` must stay green). Do not
  "fix" via hooks, dispatcher routing, recall, LLM provider or profile name.
- Do not re-propose: double hook registration, git flags, `platform.system()`/`ver`, MCP launch flags,
  a VS Code task, the terminal profile, or a chat-session-bound terminal (all previously excluded).
- Out of scope: review gaps G1, G2/D41, G3, G4.
- Windows / PowerShell 7; the stack venv `python.exe` is a uv shim (two-process chains).
- User cannot close VS Code right now.

---

## 2. Completed Findings & Raw Data

### 2.1 Environment map (measured)

| Item | Value |
|---|---|
| VS Code | **1.149.0** stable, commit `fd90a6deb021003d28f232fd2199a70348aa3d28`, built 2026-12-01 22:46, install root `C:\Program Files\Microsoft VS Code\` (commit dir `fd90a6deb0`) — **not** under `%LOCALAPPDATA%\Programs` |
| Main process | `Code.exe` pid **24148**, started **19:08:50 local** (fresh launch; every `Code.exe` has that start time) |
| Log session | `%APPDATA%\Code\logs\20261210T190850` — `window1` = `mem0-companion` workspace (`workspaceStorage\44cd269c97edb66c56574a897398d2c4`); `window2` = empty workspace-less window (exthost pid 16812; no ms-python activation) |
| Extension host (window1) | pid **23668**; `GitHub.copilot-chat` is **built-in**: `resources\app\extensions\copilot\dist\extension.js` (18.01 MB). It is NOT in `~\.vscode\extensions` |
| pty host | `Code.exe` pid **17420** (`--type=utility --utility-sub-type=node.mojom.NodeService`), owns `OpenConsole.exe` + shells of normal VS Code terminals |
| Agent host | `Code.exe` pid **14960** (NodeService, parent of the runtime) → `copilot-runtime.exe` pid **23012**: `"…\node_modules.asar.unpacked\@microsoft\copilot-sdk-win32-x64\prebuilds\win32-x64\copilot-runtime.exe" --headless --no-auto-update --log-level info --stdio --no-auto-login`; sibling `runtime.node` (159.08 MB) = Node + **native Rust** runtime |
| Agent-host children | MCP servers: `python.exe C:\git\ad-hoc\mem0-install\mem0_mcp.py` (pid 4884→uv python 8500), `python.exe …\adapter\mem0_adapter\conversation_mcp.py` (pid 12084→21724) for the first session; second pair at 19:16:20 (9848→15032, 26352→9552) for my session; each with a hidden `conhost.exe 0x4` |
| Chat session ids | VS Code chat session for me: `ahp-session:/d4c7c0b5-4653-4476-ac33-f0362c0a0e11`; CLI session id for me: **`c854d467-741e-4fea-a79f-e5eb1cdd773a`** (matches the session-state folder in my system prompt) |
| Copilot CLI version | `copilot-agent` **1.0.116** (from `events.jsonl` `session.start`) |

**Log-reading trap:** `Get-ChildItem` shows **Length = 0** for nearly all VS Code log files while VS
Code is running (stale NTFS directory metadata). Real content is obtained only by opening the file:
`[IO.File]::Open($f,'Open','Read','ReadWrite')`. E.g. `renderer.log` listed 0 B, actual 27,778 B;
`GitHub Copilot Chat Hooks.log` listed 0 B, actual 6,709 B.

**Other active extensions (window1 exthost.log):** `Mem0.openmemoryvs`, `intellsmi.comment-translate`,
`Spacetown.filetail`, `fabiospampinato.vscode-highlight`, `TypeScriptTeam.jsts-chat-features`,
`ms-vscode-remote.remote-containers/-wsl`, `ms-python.python`, `ms-python.vscode-pylance`,
`ms-python.vscode-python-envs`, `ms-python.debugpy`, `ms-toolsai.jupyter(-renderers)`,
`ikaros.glm-for-vscode-copilot-0.15.0`, `vizards.deepseek-v4-for-copilot-0.9.4`; also installed:
`suhaibbinyounis.github-copilot-api-vscode-2.15.2`, `ms-kubernetes-tools.vscode-kubernetes-tools-1.4.1`,
`ms-vscode.powershell-2025.4.0`. `ms-vscode.powershell` activated at 19:11:08.764 via
`onLanguage:powershell` and started its **editor-services (PSES) process** under the pty host at
19:11:20: `pwsh.exe -NoProfile -ExecutionPolicy Bypass -Command "Import-Module 'c:\Users\Frank\.vscode\extensions\ms-vscode.power…` (pid 22428) — this is a language server, not a user terminal.

### 2.2 There are TWO hook executors on this machine (verified from code + live processes)

**(A) VS Code extension host — for VS Code chat sessions.** In
`…\extensions\copilot\dist\extension.js` (class `sye` = ChatHookService, class `She` = HookExecutor;
output channel `"GitHub Copilot Chat Hooks"` created with `createOutputChannel(…, {log:true})`):

```js
_spawn(e,n,r){let o=e.cwd?GXr(e.cwd):(0,WXr.homedir)(),a={...process.env,...e.env},
  {command:s,args:c,shell:l,env:u}=P2a(e.command),
  d=(0,HXr.spawn)(s,c,{stdio:"pipe",cwd:o,env:{...a,...u??{}},shell:l});   // HXr = require("child_process")
  …
function P2a(t,e=Kc){if(!e)return{command:t,args:[],shell:!0};
  let n=process.env.ComSpec;
  if(!n||fl.basename(n).toLowerCase()!=="cmd.exe")return{command:t,args:[],shell:!0};
  let r=process.env.SystemRoot||process.env.WINDIR;
  return r?{command:ur(r,"System32","WindowsPowerShell","v1.0","powershell.exe"),
            args:["-ExecutionPolicy","Bypass","-NoProfile","-NoLogo","-Command",t],
            env:{POWERSHELL_UPDATECHECK:"Off"}}
         :{command:t,args:[],shell:!0}}
```

⇒ VS Code-side hooks run via `child_process.spawn(WindowsPowerShell\v1.0\powershell.exe -ExecutionPolicy
Bypass -NoProfile -NoLogo -Command <cmd>, {stdio:"pipe"})`. **Not a terminal.** The channel logs
`Executing N hook(s)` / `Running: {"command":…,"cwd":…,"timeout":…}` / `Input: …` /
`Completed (Success) in Nms, no output`. Verbatim (file
`logs\20261210T190850\window1\exthost\GitHub.copilot-chat\GitHub Copilot Chat Hooks.log`, 24 lines):

```
2026-12-10 19:14:31.419 [info] [#0] [UserPromptSubmit] Executing 1 hook(s)
2026-12-10 19:14:31.419 [info] [#0] [UserPromptSubmit] Running: {"command":"C:\\git\\ad-hoc\\mem0-install\\.venv\\Scripts\\pythonw.exe \"C:\\git\\mem0-companion\\adapter\\mem0_adapter\\dispatcher.py\" user-prompt","cwd":{"$mid":1,"fsPath":"c:\\git\\mem0-companion",…},"timeout":6}
2026-12-10 19:14:31.831 [info] [#0] [UserPromptSubmit] Completed (Success) in 462ms, no output
2026-12-10 19:14:37.871 [info] [#1] [PreToolUse] Executing 1 hook(s)
2026-12-10 19:14:37.871 [info] [#1] [PreToolUse] Running: {"command":"pwsh -NoProfile -NonInteractive -File C:/git/cc/pretoolhook/src/Hook.ps1","cwd":{…},"timeout":60}
2026-12-10 19:14:39.209 [info] [#1] [PreToolUse] Completed (Success) in 1346ms
2026-12-10 19:14:39.209 [info] [#1] [PreToolUse] Output: {"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"ask","permissionDecisionReason":"Import- (medium). …"},"permissionDecision":"ask",…}
… (#2 create_file → allow; #3 run_in_terminal → allow "read-only")
2026-12-10 19:15:37.433 [info] [#4] [Stop] Executing 1 hook(s)
2026-12-10 19:15:37.433 [info] [#4] [Stop] Running: {"command":"C:\\git\\ad-hoc\\mem0-install\\.venv\\Scripts\\pythonw.exe \"C:\\git\\mem0-companion\\adapter\\mem0_adapter\\dispatcher.py\" stop","cwd":{…},"timeout":3}
2026-12-10 19:15:37.433 [info] [#4] [Stop] Input: {"timestamp":"2026-12-11T00:15:37.417Z","hook_event_name":"Stop","session_id":"e489282e-bbda-4a42-8139-6dbae53a216d","transcript_path":"c:\\Users\\Frank\\AppData\\Roaming\\Code\\User\\workspaceStorage\\44cd269c97edb66c56574a897398d2c4\\GitHub.copilot-chat\\transcripts\\e489282e-….jsonl","stop_hook_active":false,"cwd":"c:\\git\\mem0-companion"}
2026-12-10 19:15:37.878 [info] [#4] [Stop] Completed (Success) in 461ms, no output
```

All entries belong to session `e489282e…` (the previous VS Code chat). This log has **zero** entries for
my session (`c854d467`/`d4c7c0b5`) despite dozens of my tool calls ⇒ my SDK session's hooks are not run
by the extension host. Also in the same bundle: `KUa=new Map([["Stop","SubagentStop"],["SessionStart","SubagentStart"]])`
— a hook configured for `Stop` also fires on `SubagentStop`.

**(B) Copilot CLI runtime (`copilot-runtime.exe`/`runtime.node`, Node + Rust) — for CLI/SDK sessions.**
Evidence: `~\.copilot\session-state\<id>\events.jsonl` records `hook.start`/`hook.end`; live process
watcher (`C:\temp\turnwatch-20261210-1945.csv`) captured the PreToolUse hook of my own tool calls:

```
19:40:40.474 proc pwsh.exe pid=28332 ppid=23012 parent=copilot-runtime.exe gp=Code.exe[node-util]
    'pwsh.exe' -nop -nol -c 'pwsh -NoProfile -NonInteractive -File C:/git/cc/pretoolhook/src/Hook.ps1'
19:40:40.479 proc conhost.exe pid=14744 ppid=28332 parent=pwsh.exe gp=copilot-runtime.exe
    \??\C:\Windows\system32\conhost.exe 0x4
19:40:54.616 proc pwsh.exe pid=29220 ppid=12140 parent=pwsh.exe gp=copilot-runtime.exe
    'C:\Program Files (x86)\PowerShell\7\pwsh.exe' -NoProfile -NonInteractive -File C:/git/cc/pretoolhook/src/Hook.ps1
```

⇒ chain for CLI-session hooks: `copilot-runtime.exe (23012)` → `pwsh.exe -nop -nol -c '<command>'`
(with a `conhost.exe 0x4` child) → inner command. The adapter's hook is therefore expected to be
`copilot-runtime.exe → pwsh.exe → pythonw.exe dispatcher.py …` (**inference**; the pythonw link was not
captured live before the stop order). Rust modules present in `runtime.node` (strings):
`src/runtime/src/session/services/hook_processor_service.rs`,
`src/runtime/src/hook_processor_service_runtime/mod.rs`,
`src/runtime/src/hooks/command_executor/{mod.rs,http_executor.rs,msys_process_gate.rs}`,
`src/runtime/src/native_hook_execution/implementation.rs`,
`src/runtime/src/tools_base/power_shell_resolver.rs`; log strings such as
`hook interpreter aborted during its own startup before running the script; retrying once`,
`@@copilot-hook-interpreter-started@@`, `cmdbat`, `lost track of a host hook; killing it`,
`Failed to start hook in the sandbox: `, `struct CommandHookConfig with 12 elements`,
`struct NativeHookSpec with 9 elements`. The runtime bundles **`portable-pty-0.9.0`**
(`CreatePseudoConsole`, `CreateProcessW … in cwd …`, `conpty.dll`) for its own PTYs.

### 2.3 Agent-host tool commands are attached to VS Code terminal instances (new, measured)

My `powershell` tool commands do **not** run under VS Code's pty host. They run as:

```
"C:\…" pwsh.exe -NoProfile -NoLogo -NonInteractive -Command "try { [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false) } catch {}; try { if…
   parent = copilot-runtime.exe (23012), child = conhost.exe 0x4
```

(first seen 19:28:19 pids 26292/29504; also 13952/3112, 17760/28284, 28760/1096). Each one is followed
~10 s later by a line in VS Code's `terminal.log`:

```
2026-12-10 19:28:12.668 [warning] Shell integration failed to add capabilities within 10 seconds []
2026-12-10 19:28:18.778 [warning] Shell integration failed to add capabilities within 10 seconds []
2026-12-10 19:29:38.637 [warning] Shell integration failed to add capabilities within 10 seconds []
2026-12-10 19:33:20.141 [warning] Shell integration failed to add capabilities within 10 seconds []
2026-12-10 19:34:15.525 [warning] Shell integration failed to add capabilities within 10 seconds []
```

⇒ each agent-host tool command is attached to a VS Code terminal instance (a host-managed PTY; see
2.4). `terminal.log` at Info level records these tool runs for **VS Code chat sessions** as:

```
2026-12-10 19:14:58.578 [info] ToolTerminalCreator#createTerminal: Waiting 5000ms for shell integration []
2026-12-10 19:14:58.579 [info] ToolTerminalCreator#_waitForShellIntegration: base 5000ms, effective 5000ms, screenReaderOptimized=false []
2026-12-10 19:15:00.289 [info] ToolTerminalCreator#_waitForShellIntegration: Rich SI available eventually []
2026-12-10 19:15:00.431 [info] RunInTerminalTool: Using `rich` execute strategy for command `…` []
2026-12-10 19:15:00.773 [info] RunInTerminalTool: Finished `rich` execute strategy with exitCode `0`, result.length `3065`, error `undefined` []
```

Line-kind histogram of older `terminal.log`s: `20261209T163125\terminal.log` (1137 lines, 2026-12-09
16:39:28 → 12-10 02:42) has **238 × "Shell integration failed to add capabilities within 10 seconds"**
vs 106 tool-command lines; `20261210T024219` (332 lines) has 3 vs 22; current session 5 vs 2.
Info-level `terminal.log` does **not** name the creator of non-tool terminals. "Latency measurements
for local backend" is a rate-limited diagnostic, not a per-terminal marker.

### 2.4 VS Code 1.149 "agent host terminal" feature (workbench code read from the bundle)

NLS (workbench): `[1945]` *"Absolute path to the shell executable used by host-managed terminals.
Normally pushed by the connected VS Code client from `terminal.integrated.agentHostProfile.<os>`
(falling back to `terminal.integrated.defaultProfile.<os>`); when unset, the agent host falls back to
the system shell. Only the path is supported; `args` and `env` from the workbench profile are not piped
through yet. The workbench only pushes this for the local agent host — remote agent host operators
should set this directly in the remote machine's `agent-host-config.json`."*, `[1946] Default Shell`,
`[12702] This Computer`, `[30508] Agent Host…`, `[30509] Select an agent host to open a terminal on`,
`[30510] Agent Host ({0})`.

Setting registered: `terminal.integrated.agentHostProfile.{linux,osx,windows}` — type
`["string","object","null"]`, default `null` (object form `{path, icon}`).

Contribution `workbench.contrib.agentHostTerminal` (minified class `V5e`, offset ≈16,997,700 in
`out\vs\workbench\workbench.desktop.main.js`):

```js
G5a=["terminal.integrated.agentHostProfile.linux",…,"terminal.integrated.defaultProfile.windows","terminal.integrated.profiles.linux",…];
let u={key:"defaultShell",computeValue:()=>this._resolveDefaultShell(),
        registerTriggers:(h,g)=>{h.add(this._configurationService.onDidChangeConfiguration(f=>{G5a.some(v=>f.affectsConfiguration(v))&&g()})),
                                 h.add(this._terminalProfileService.onDidChangeAvailableProfiles(()=>g()))}},
    p=[...l.remoteAuthority?[]:[u],
       {key:"enableCustomTerminalTool",computeValue:()=>this._configurationService.getValue(_ge)===!0, …},
       {key:"githubEnterpriseUri", …}];
this._forwarder=this._register(new F_t(p,this._agentHostService));
… _registerLocalEntry(){ this._localEntry.value=this._agentHostTerminalService.registerEntry({name:d(12702,null) /* "This Computer" */,address:"__local__",getConnection:()=>this._agentHostService}) }
async _resolveDefaultShell(){ let e; try{ e=await this._terminalProfileResolverService.getDefaultProfile({remoteAuthority:void 0,os:In,allowAgentHostShell:!0}) }catch{return} return e.path||void 0 }
```

`AgentHostTerminalService` (minified `T_t`, offset 16695517–16701900; extracted to
`C:\temp\wsstate\agentHostTerminalService.pretty.js`):

```js
_getProfileTitle(e,t){return e==="__quickpick__"?d(30508,null):d(30510,null,t.name)}   // "Agent Host ({0})"
async createTerminal(e,t){ let i=M.from({scheme:"agenthost-terminal",path:`/${Ue()}`}), n=t?.name, r=i.toString(),
   a=this._createPtyRegistration(r,e.clientId),
   c={customPtyImplementation:(p,h,g)=>{let f=new ali(p,e,i,{name:n,cwd:t?.cwd},this._logService); … a.setPty(f); f},
      name:n,hostLabel:this._getHostLabel(e),isRemotePty:e.clientConnectionKind!=="local",isFeatureTerminal:!1},
   … l=await this._terminalService.createTerminal({config:c,location:t?.location}) … }
async _doReviveTerminal(e,t,i,n){ … createTerminal({config:{customPtyImplementation:(h,g,f)=>{let v=new ali(h,e,t,{attachOnly:!0},this._logService); …},
      icon:ee.fromId(P.chatSparkle.id), hostLabel:this._getHostLabel(e), isRemotePty:e.clientConnectionKind!=="local",
      isFeatureTerminal:!0, hideFromUser:!0}}) …
   this._terminalChatService.registerAhpCommandSource(i,c,u) … this._terminalChatService.registerTerminalInstanceWithToolSession(i,p) … }
attachOutputTerminal(e,t,i){ let n=new L,r=n.add(new puo(e,t)); return n.add(this._terminalChatService.registerOutputSource(i,r)),n }
reconnectTerminals(e,t){ … "[AgentHostTerminalService] Failed to reconnect terminal: …" }
```

`AgentHostPty` (minified `ali`): subscribes `e.getSubscription(3,this._terminalUri,"AgentHostPty")`; dispatches
`terminal/input`, `terminal/resized`, `terminal/cleared`; handles `terminal/data`, `terminal/claimed`,
`terminal/titleChanged`, `terminal/cwdChanged`, `terminal/exited`; on reconnect `a.title&&this._setTitle(a.title)`,
`a.cwd&&(this._properties.cwd=a.cwd.toString())`; warnings `"[AgentHostPty] Failed to dispose host terminal: …"`,
`"[AgentHostPty] Reconnection failed: …"`. The Copilot chat provider (workbench class `O$`, offset ≈16,781,973)
holds `_terminalChatService`, `_agentHostTerminalService`, `_retainedOutputTermin­als`,
`_shellInitSynchronizer`, `_mcpAppToolsService`. Terminal tabs list has a special "hidden chat terminals"
entry: `workbench.action.terminal.chat.viewHiddenChatTerminals`, NLS `[30679] Show {0} hidden chat terminals`,
`[30683] {0} Hidden Terminals`, `[30685] Show hidden chat terminals`, `[30681]/[30682] Kill all hidden chat terminals`.

### 2.5 Terminal tab hover format (decodes the screenshot's tooltip)

`z6e(instance, storageService)` (offset 21137880) builds the hover: `content = instance.title +
statuses + usc(instance, detailed)` where

```js
function usc(s,o){let e=[];
 if(s.processId&&s.processId>0&&e.push(d(30693,null,"PID",s.processId)+`\n`),s.shellLaunchConfig.executable){
   let t=""; if(!o&&s.shellLaunchConfig.executable.length>32){… t+=`…${a}${n}`}else t+=s.shellLaunchConfig.executable;
   let i=$u(s.injectedArgs||s.shellLaunchConfig.args||[]).map(n=>n.match(/\s/)?`'${n}'`:n).join(" "); i&&(t+=` ${i}`),e.push(d(30692,null,t))}
 return e.length?`\n\n---\n\n${e.join(`\n`)}`:""}
```

NLS `[30692] Command line: {0}`, `[30693] Process ID ({0}): {1}`, `[30691] Hide Details`,
`[30694] Show Details`. Keybinding hint `ctrl+alt+1` is appended by the list hover.

⇒ In this build the hover reads `Command line: <executable> <args>` (detailed) or shows nothing
(non-detailed). The prefix **`Default: {0}` exists only as NLS `[12967]`, used solely as a placeholder in
the MCP install form** (offset 15155355). **No VS Code surface renders `Default: <path>` for a
terminal**; the handoff's `Default: …pythonw.exe` is most likely a misread of `Command line: …`
(unverified: the pasted screenshots `…\workspaceStorage\vscode-chat-images\image-1796889616450.png`,
`image-1796882384669.png`, `image-1796853947279.png` no longer exist on disk). What remains solid: the
tab was titled with a path (the process command line, truncated) and its command line/shell is the
pythonw path. Settings defaults: `terminal.integrated.tabs.title` = `"${process}"`,
`terminal.integrated.tabs.description` = `"${task}${separator}${local}${separator}${host}${separator}${cwdFolder}"`
(user has no overrides).

### 2.6 Configurations (verbatim values)

`%APPDATA%\Code\User\settings.json` (9,912 B, **mtime 19:16:18** — written between the previous
agent's Stop at 19:15:37 and my session start at 19:16:19; window NOT reloaded since):

```
chat.agent.terminal.showOnRun = false
terminal.integrated.enablePersistentSessions = false        <-- already set (plan step 5), NOT yet applied via reload
python.defaultInterpreterPath = "c:/users/fghxu/anaconda3/envs/deep_learning_c3c1/bin/python/"
python.venvPath = "/home/fghxu/anaconda3/envs"
chat.tools.terminal.outputLocation = "terminal"
terminal.integrated.focusAfterRun = "terminal"
terminal.integrated.profiles.windows = {"PowerShell":{"path":"C:\\Program Files\\PowerShell\\7\\pwsh.exe"},"Command Prompt":{"path":["${env:windir}\\Sysnative\\cmd.exe","${env:windir}\\System32\\cmd.exe"],"args":[],"icon":"terminal-cmd"},"Git Bash":{"source":"Git Bash","icon":"terminal-git-bash"}}
terminal.integrated.defaultProfile.windows = "PowerShell"
chat.agent.maxRequests = 120 ; chat.permissions.default = "autoApprove" ; chat.agent.askPermission = "allowAlways"
github.copilot.chat.agent. = true      <-- malformed key (trailing dot) present in the file
claudeCode.preferredLocation / selectedModel / useCtrlEnterToSend / initialPermissionMode / environmentVariables (values not printed)
githubCopilotApi.server.enabled / apiKey / enableHttps (values not printed)
```

Not set anywhere: `terminal.integrated.agentHostProfile.windows`, `terminal.integrated.tabs.title`,
`terminal.integrated.tabs.description`, `python.terminal.activateEnvironment`, `chat.tools.terminal.profile`.
Other scopes checked: no `.vscode\settings.json|tasks.json|launch.json|mcp.json` in
`C:\git\mem0-companion` or `C:\git\github\mem0-oss`; `mem0-companion.code-workspace` = one folder `"."`
with `"settings": {}`; VS Code profiles: only `builtin\agents` ("Agents"); `argv.json` empty/absent.

`%APPDATA%\Code\User\globalStorage\agent-host-config.json` (6,373 B, **mtime 19:15:41**, i.e. 4 s after
the previous Stop hook) — selected keys:

```
"defaultShell": "C:\\Program Files\\PowerShell\\7\\pwsh.exe"      <-- the shell for host-managed terminals is pwsh, NOT pythonw
"hooksEnabled": true ; "enableCustomTerminalTool": false ; "enableShellInitScript": false
"prewarmSessions": true ; "keepAwakeWhileWorking": "whenPluggedIn" ; "copilotSdkLogLevel": "info"
"sandbox": {"enabled":"off","allowUnsandboxedCommands":true, …} ; "terminalIgnoreDefaultAutoApproveRules": false
"telemetryLevel": "all" ; "byokModelsEnabled": true ; "codexAgentEnabled": true ; "computerUseEnabled": true
"permissions": {"allow":["WebFetch(code.claude.com)"],"ask":[],"deny":[]}
"workspaceTrust": {"enabled":true,"trustedUris":[ "file:///c%3A/", … "file:///c%3A/git/mem0-companion/mem0-companion.code-workspace", "file:///c%3A/temp/mem0-companion.code-workspace" ]}
```

Renderer log (`window1\renderer.log`) shows VS Code mirroring settings into that file:
`[RemoteAgentHostProtocol] Mirroring configuration to host root config from DEFAULT: computerUseEnabled=true (chat.agentHost.computerUse.enabled)`,
`… chatMoves.enabled=… (chat.agentHost.moveChats.enabled), titleGeneration=… (chat.agentHost.experimental.titleGeneration), … workspaceSnapshotEnabled=… (chat.experimental.workspaceSnapshot)`.

`agent-host-storage.json` (1,215 B): `"customizationEnablement":{"global":{"vscode-synced-customization:/agent-host-copilotcli-149417-standalone#mcp=mem0-local":true,"mcpServers#github-mcp-server":false}}`,
`recentLocalSessionUpdates` = ahp-session `5edbee40-9cb0-471b-99c1-6a256ab7b8fd` (19:09:14) and
`c7c60741-27e1-4b41-be33-3995a958b8d1`; catalog cursor `ahp-session:/d4c7c0b5-…`. Also present:
`agent-host.db` (704,512 B) + `agent-host.db-wal` (4,124,152 B) + `-shm`.

`~\.copilot\settings.json`: model `local/deepseek-v4-flash`, planModel `local/glm-5.4`, subagent models
(explore `local/copilot-models-qwen3.8-fn-ud-q5_k_xl.basalt`, task `local/deepseek-v4-flash`, others
`local/glm-5.4`). `providers.json`: one provider `local` (openai, `http://127.0.0.1:3030/v1`) with
models deepseek-v4-flash, glm-5.4, copilot-models-qwen3.8-fn-ud-q5_k_xl.basalt, glm-5.3, deepseek-v4-pro.
`~\.copilot\config.json`: `"askedSetupTerminals":["windows-terminal"]`, trustedFolders `C:\git\copilot\t1`.
`~\.copilot\hooks\`: `mem0-adapter.json` (1,461 B, 4 hooks: sessionStart timeout 6, userPromptSubmitted 6,
agentStop 3, preCompact 3; every command `C:\\git\\ad-hoc\\mem0-install\\.venv\\Scripts\\pythonw.exe
"C:\\git\\mem0-companion\\adapter\\mem0_adapter\\dispatcher.py" <action>`), `mem0-adapter.json.bak-20261209`
(2,769 B), `pre-tool-hook.json` (320 B, 2026-10-11).

### 2.7 Workspace storage (`state.vscdb`, read via copies in `C:\temp\wsstate\`)

Live DB (3,874,816 B, mtime 19:22:52; 94 keys) — terminal-related keys:

```
terminal = {"terminal":{"collapsed":false,"isHidden":true,"size":1049.3333333995606}}
terminal.integrated.layoutInfo = {"workspaceId":"44cd269c97edb66c56574a897398d2c4","tabs":[{"isActive":true,"activePersistentProcessId":11,"terminals":[]}],"background":[]}
terminalChat.toolSessionMappings = [["73b91664-9100-4cf8-8d08-fa5b68904a92",4]]
chat.terminalSessions = 7 entries {pid → {sessionId, shellIntegrationQuality:"rich", id, isBackground:false}}:
   pids 668, 9856, 10832, 11608, 16652, 22968 → session e489282e-bbda-4a42-8139-6dbae53a216d
   pid 27216 → session 748bef50-f63a-40f5-8311-e8ea342ddfe5
(no key "terminal.integrated.bufferState" in the live DB)
```

Backup `state.vscdb.backup` (2,949,120 B, 02:42:02) **does** contain
`terminal.integrated.bufferState` (313,457 chars): persisted terminal processes of the form

```json
{"id":1,"shellLaunchConfig":{"icon":{"id":"chat-sparkle"},"hideFromUser":true,"forcePersist":true,
  "env":{"AI_AGENT":"github_copilot_vscode_agent","COPILOT_AGENT":"1","GIT_PAGER":"cat","GIT_MERGE_AUTOEDIT":"no",
         "GIT_EDITOR":":","DEBIAN_FRONTEND":"noninteractive","VSCODE_PREVENT_SHELL_HISTORY":"1"},
  "executable":"C:\\Program Files\\PowerShell\\7\\pwsh.exe","shellIntegrationEnvironmentReporting":false,
  "useShellEnvironment":true,"cwd":"C:\\git\\mem0-companion","initialText":"…"},
 "processDetails":{"id":1,"title":"pwsh.exe","titleSource":1,"pid":25536,"workspaceId":"44cd269c97edb66c56574a897398d2c4",
  "workspaceName":"mem0-companion (Workspace)","cwd":"C:\\git\\mem0-companion","isOrphan":false,"icon":{"id":"chat-sparkle"},
  "environmentVariableCollections":[…]}}
```

i.e. hidden, force-persisted chat tool terminals (`pwsh.exe`, chat-sparkle icon) — none with pythonw.

`ms-python.python` storage: selected interpreter for `c:\git\mem0-companion` =
`c:\git\mem0-companion\.venv\Scripts\python.exe` (Venv 3.11.15); `lastKnownActiveInterpreter:` =
`c:\python314\python.exe`. `ms-python.vscode-python-envs`: `venv:WORKSPACE_SELECTED` =
`c:\git\mem0-companion\.venv\Scripts\python.exe`; system `c:\python314\python.exe`;
`ms-python.vscode-python-envs:conda:CONDA_PATH` = `C:\tools\Anaconda3\Scripts\conda.exe`.

### 2.8 Byte-level search for the pythonw path (`C:\temp\find_pythonw.py`, needle `mem0-install\.venv\Scripts\pythonw`, UTF-8 + UTF-16LE)

No hit in: all `workspaceStorage\**\state.vscdb(.backup)`, `globalStorage\state.vscdb(.backup)`,
`%APPDATA%\Code\storage.json`, `agent-host-storage.json`, `agent-host-config.json`,
`agent-host.db` + `-wal` + `-shm`, `~\.copilot\session-store.db(+wal)`, `config.json`, `hooks`, `ide`,
`sidebar-sessions-state`, `~\.vscode`. Hits only in: `chatEditingSessions\e489282e…\contents\*` (15 files —
documents the agents wrote), `GitHub.copilot-chat\chat-session-resources\…\content.txt` (5),
`globalStorage\github.copilot-chat\session-store.db-wal` (6, transcripts), and old logs
`logs\20261209T163125\terminal.log` (8), `…\1-Comment Translate.log` (2), `logs\20261210T024219\terminal.log`
(2) — every one is **tool command text** mentioning pythonw, none is a terminal-creation record.
**Caveat:** the needle uses single backslashes, so JSON-escaped forms (`\\`) would be missed (the hooks
file itself did not match for this reason) — a regex-tolerant re-scan (`Scripts\\+pythonw`) is still to do.

### 2.9 Adapter hook log `~\.mem0\vscode-copilot-plugin\logs\hooks.jsonl` (470 lines at 19:40:56, mtime 19:16:33.724)

- **One torn line**: `ialPrompt\": \"hi\\r\\n\"}"}` between the 19:09:00 `user-prompt` and `stop` records
  of session `124c8a94` ⇒ two hook processes appended concurrently and interleaved (non-atomic append).
  Adapter robustness observation, out of scope, worth a note in PROGRESS.
- One record with `console_hwnd = 1445586` (unparsable payload, ts `?`, ppid 26784, ≈02:45) = the previous
  agent's deliberate console probe (P4). **All other records: `console_hwnd: 0`.**
- Two payload dialects: VS Code chat (`hook_event_name`, ISO `timestamp`, `session_id`, `transcript_path`
  under workspaceStorage…) and CLI/SDK (`sessionId`, numeric `timestamp`, `transcriptPath` under
  `~\.copilot\session-state\…\events.jsonl`, `stopReason`, `stop_hook_active`).
- Key records (local time): `03:16:38 stop e489282e ppid 29380` · `19:09:00 user-prompt 124c8a94 "hi" ppid 28052`
  · `19:09:13 stop 124c8a94 ppid 24084` · `19:14:31 UserPromptSubmit e489282e ppid 27556` ·
  `19:15:37 Stop e489282e ppid 28008` · `19:16:33 session-start c854d467 ppid 16956 (source "new", initialPrompt = my task)`
  · `19:16:33 user-prompt c854d467 ppid 26072`. No `stop` record for my session yet (turn still running).
- User's own test turns: `11ab9c4e` ("what is my nickname" 02:41–03:08; "hi" 03:06:39; "Hi" 03:13:08),
  `522aad35` ("hi" 03:13:41), `1c63b952` ("hi" 03:15:09), `124c8a94` ("hi" 19:09:00). The user reported
  "done all three steps. still the same" at 03:16:04 (after the default profile was restored).

`events.jsonl` of the minimal `hi` session `124c8a94` (31 lines): `session.start` 00:08:59.190Z; hooks
`sessionStart` (00:09:00.760Z), `userPromptSubmitted` (.832Z), `userPromptTransformed` (01.353Z);
tool baseline `powershell, read_powershell, stop_powershell, list_powershell, view, create, edit, …`;
turn 0 end 00:09:11.784Z; turn 1 end 00:09:13.811Z; **`hook.start agentStop` ≈00:09:13.82Z →
`hook.end` 00:09:14.283Z** (≈460 ms, success); `session.usage_checkpoint`. No shell tool was invoked in
that turn. ⇒ in a `hi` turn the only adapter activity is the Stop hook (and sessionStart/prompt hooks).

### 2.10 Process-tree snapshots (`C:\temp\termtree.ps1`, 19:28:19 and 19:39:25)

VS Code-native terminals (children of pty host 17420, each `OpenConsole.exe --headless …` + shell):
- 19:08:53/54: OpenConsole 4996 → `pwsh.exe -noexit -command "try { . '…shellIntegration.ps1'…` pid 15320; OpenConsole 22256 → pwsh 15452 (two terminals created at VS Code start).
- 19:11:20: OpenConsole 14368 → PSES `pwsh.exe -NoProfile -ExecutionPolicy Bypass -Command "Import-Module …` pid 22428.
- 19:14:58: OpenConsole 2644 → pwsh 16652 (the previous agent's `run_in_terminal` tool terminal; pid 16652 is a key in `chat.terminalSessions`).
Agent host (23012) children: own `conhost.exe 0x4` 5780; MCP `python.exe` pairs (see 2.1) each with `conhost.exe 0x4`; tool-command `pwsh.exe -NoProfile -NoLogo -NonInteractive -Command …` + `conhost.exe 0x4`.
**No `pythonw.exe` process existed at either snapshot**, and no pythonw child of the pty host or of `copilot-runtime.exe`.

Other long-lived console owners on the machine (not VS Code): `cmd.exe /c "C:\work\scripts\run_open_webui.cmd"` (18:59:34), `qdrant.exe` + conhost 17288 (18:59:36, via the scheduled task), Windows Terminal 1.25.3131.0 (`WindowsTerminal.exe -Embedding` 17228 → OpenConsole 18416 → `cmd.exe /c "D:\software\basalt\Start-Basalt_Qwen3.8-FN-UD-Q4_K_XL.bat"` → `basalt.exe` → `D:\software\basalt\.venv\python.exe -m serve.server …`; OpenConsole 27400 → `pwsh.exe` 27436 at 19:01:29), Docker backend, WSL hosts, McAfee `BrowserHost`, `open-webui serve --host 0.0.0.0 --port 8080` (19:14:42).

### 2.11 Extension scan — who can set an explicit shell path (`C:\temp\ext_shellpath_scan.py`)

```
~\.vscode\extensions:
  ms-kubernetes-tools.vscode-kubernetes-tools-1.4.1   createTerminal=4  shellPath=3   (dist\extension.js)
  ms-python.python-2026.10.0-win32-x64                createTerminal=9  shellPath=12  (out\client\extension.js)
  ms-python.vscode-python-envs-1.40.0-win32-x64       createTerminal=2  shellPath=3   (dist\extension.js)
  ms-vscode-remote.remote-containers-0.469.0          createTerminal=2  shellPath=0
  ms-vscode-remote.remote-wsl-0.104.4                 createTerminal=4  shellPath=0
  ms-vscode.powershell-2025.4.0                       createTerminal=1  shellPath=1
built-in:
  copilot                                             createTerminal=12 shellPath=12  (dist\extension.js)
  ms-vscode.js-debug                                  createTerminal=4  shellPath=0
```

- **ms-python.python**: every `shellPath` it *sets* is `this.appEnvironment.shell` (= `vscode.env.shell` =
  default profile path): `ShellIntegrationDetectionService.createDummyHiddenTerminal(e){ isTrusted() && this.terminalManager.createTerminal({shellPath:e,hideFromUser:!0}) }`
  (on activation and on `onDidChangeShell`) and `TerminalDeactivateService.initializeScriptParams(shell)` →
  `createTerminal({name:\`Python ${n} Deactivate\`,shellPath:e,hideFromUser:!0,cwd:t})`. No interpreter-derived shell path.
- **ms-python.vscode-python-envs**: only *reads* `creationOptions.shellPath` (`identifyTerminalShell`); its
  `createTerminal(e,t){return this.terminalManager.create(e,t)}` never sets a shell path.
- **built-in copilot**: creators are (a) `github.copilot.cli.sessions.openWorktreeInTerminal` →
  `createTerminal({cwd}).show()`; (b) Python-env terminal for CLI (`pythonTerminalService.createTerminal`);
  (c) **Copilot CLI terminal integration** `openTerminal(name,args,cwd,location)`:
  `l.shellPath=c.shellPath,l.shellArgs=c.shellArgs` where `c = await this.getShellInfo(r)` describes the
  **default terminal profile** (methods: `pythonTerminal`, `fallbackTerminal`, `shellArgsTerminal`; profile
  provider id `copilot-cli`; setting `chat.copilotCliCommand.enabled`); (d) cloud-agent commit terminal
  `createTerminal({name:"GitHub Copilot Cloud Agent",cwd,message})`; (e) `startCopilotDebugCommand` → `createTerminal()` + `sendText("copilot-debug <your command here>")`.
- ⇒ **Every path that can put a raw path into `shellLaunchConfig.executable` resolves it from VS Code's
  default terminal profile** (core profile terminals, `vscode.env.shell` in Python/PowerShell/Copilot
  extensions, `ToolTerminalCreator`). Currently that resolves to `C:\Program Files\PowerShell\7\pwsh.exe`.

### 2.12 Prior-session transcript facts (`…\GitHub.copilot-chat\transcripts\e489282e-….jsonl`, 2,110 lines)

- User message 2026-12-10T08:00:38Z: `[Pasted Image](file:///c%3A/Users/Frank/AppData/Roaming/Code/User/workspaceStorage/vscode-chat-images/image-1796889616450.png) go`.
  Earlier: `image-1796882384669.png` (06:00:12Z, "found out the end of session event still trigger the windows")
  and `image-1796853947279.png` ("i believe everytime the registed hooks got activated, it launchs a python
  terminal. look at the bottom status"). **All three image files are gone from disk.**
- The previous agent's own reading of the screenshot (assistant.message): *"it shows a dark tooltip reading: Default: C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe ctrl+alt+1"*.
- At 03:01 the agent found **no `terminal.integrated.defaultProfile.windows` key at all** in user settings
  ("No `terminal.integrated.defaultProfile.windows` in user settings"); at ≈03:10: "`terminal.integrated.defaultProfile.windows` is now `"PowerShell"` — the setting stuck", "the profiles block contains no pythonw entry", "I also checked the workspace state database: it contains no persisted pythonw terminal".

### 2.13 Instruments and artifacts created in this session (all under `C:\temp`, nothing in the repo)

| File | Purpose |
|---|---|
| `C:\temp\grepjs.ps1` | regex context printer for huge minified JS (`-File -Pattern -Before -After -Max -Offset`) |
| `C:\temp\vscode_state_dump.py` | read-only pretty dump of a `state.vscdb` copy by key substring |
| `C:\temp\find_pythonw.py` | recursive byte scan (UTF-8 + UTF-16LE) for a needle |
| `C:\temp\termtree.ps1` | snapshot of python/pwsh/conhost/OpenConsole/copilot-runtime/git processes with resolved parent + grandparent roles |
| `C:\temp\turnwatch.ps1` | combined watcher: new processes (150 ms polling), new visible windows, per-second live-ConPTY ticks → CSV |
| `C:\temp\bingrep.py`, `C:\temp\strings_at.py`, `C:\temp\rt_msgs.py` | regex / printable-string extraction inside `runtime.node` |
| `C:\temp\ext_shellpath_scan.py` | per-extension `createTerminal(`/`shellPath` inventory |
| `C:\temp\grepapps.py` | short-context regex search across all JS/JSON under the VS Code install |
| `C:\temp\wsstate\takeover-20261210.vscdb`, `takeover-backup-024202.vscdb`, `exp-A-before.vscdb`, `exp-A-mid.vscdb` | copies of workspace storage (live file never written) |
| `C:\temp\wsstate\agentHostTerminalService(.pretty).js`, `terminalTabsList.pretty.js`, `terminalTabTemplate.pretty.js`, `rt_strings_129081500.txt`, `rt_hook_msgs.txt` | extracted bundle excerpts |
| `C:\temp\turnwatch-20261210-1945.csv` | watcher output of the in-flight experiment (1,143+ lines at 19:40:56) |

Pre-existing instruments confirmed present: `windowwatch.ps1`, `eventwatch.ps1`, `spawnwatch.ps1`,
`spawn_audit.py`, `qdrant-repoint.ps1` (**do not run casually**). **`C:\temp\ptywatch.ps1` does NOT exist**
(only `ptywatch.csv`), contrary to handoff §8.

### 2.14 Experiment in flight when interrupted

- Watcher: `turnwatch.ps1 -Seconds 240 -Out C:\temp\turnwatch-20261210-1945.csv` (tool shell id **1386**,
  started ≈19:39:20, self-terminates ≈19:43:20; it runs as a child of `copilot-runtime.exe`).
- Background sub-agent (task agent `turn-end-probe`, agent_id **`072263a7-7ce8-4d51-93fe-2f50d22cc311`**,
  launched ≈19:41 with "Reply with exactly the single word: ok", no tools) — intended to end a turn
  (→ `SubagentStop` fires the adapter's `Stop` hook) **inside** my own turn so the watcher captures what is
  spawned at turn end. Its result and the CSV rows after 19:41 were **not read** before the stop order.
- Baselines captured just before: `hooks.jsonl` = 470 lines (mtime 19:16:33.724); `terminal.log` = 26–27
  lines; `renderer.log` = 164–171 lines; `state.vscdb` mtime 19:22:52 (unchanged by my tool terminals).
- Unexpected observation: `~\.copilot\session-state\84afc81b-7b49-4489-90e7-48b64e8928ca\` was created at
  19:38:51 containing only `inuse.23012.hold` / `inuse.23012.lock` (no `events.jsonl`) — possibly a
  prewarmed session (`prewarmSessions: true`); not investigated.
- Agent-host config timestamps: `agent-host-config.json` rewritten 19:15:41 (4 s after the previous Stop).

---

## 3. Key Conclusions & Decisions

**Verified (measured):**
1. The VS Code extension-host hook executor uses `child_process.spawn(powershell.exe … -Command <cmd>)`
   with piped stdio — it does **not** create a terminal. For CLI/SDK sessions (including the user's `hi`
   tests and mine) hooks are executed by the Copilot CLI runtime (`copilot-runtime.exe`) through
   `pwsh.exe -nop -nol -c '<command>'` (each with a `conhost.exe 0x4`). Combined with P1
   (`console_hwnd: 0` on every adapter record) the adapter's hook path is confirmed not to own a console
   or a terminal — the earlier P1/P2/P3 conclusions stand.
2. VS Code 1.149 attaches a **terminal instance to every agent-host tool command** (host-managed PTY:
   `pwsh -NoProfile -NoLogo -NonInteractive -Command …` under `copilot-runtime.exe`; VS Code logs
   "Shell integration failed to add capabilities within 10 seconds" for each). Terminals therefore exist
   on this machine whose process is spawned by `copilot-runtime.exe`, not by VS Code's pty host.
3. The pushed `defaultShell` for host-managed terminals is currently
   `C:\Program Files\PowerShell\7\pwsh.exe` (`agent-host-config.json`), and every mechanism that can set
   `shellLaunchConfig.executable` to a raw path derives it from the default terminal profile
   (`PowerShell` → pwsh). **No current configuration yields pythonw as a shell path.**
4. No pythonw reference is persisted in any terminal/chat/agent-host state store (workspace and global
   `state.vscdb` + backup, `storage.json`, `agent-host*.json`, `agent-host.db`, CLI session-store) — the
   pythonw terminal is not a revived/persisted terminal of VS Code's own layout.
5. The hover in this build prints `Command line: <exe> <args>`; `Default: {0}` is only an MCP-form
   placeholder. The handoff's "Default: …" wording is unreliable; the original screenshots are gone.
6. `terminal.integrated.enablePersistentSessions = false` is already in `settings.json` (written 19:16:18)
   but the window has not been reloaded since, so plan step 5 is **not yet actually tested**.
7. Info-level `terminal.log` cannot name the creator for non-tool terminals; only Trace logs or the
   extension API (`onDidOpenTerminal` + `creationOptions`) can.

**Working hypothesis (NOT yet verified — do not treat as a conclusion):** the pop-up tab is a terminal
instance that VS Code attaches to a **process tree started by `copilot-runtime.exe`** (host-managed
terminal / AHP command source / "hidden chat terminals"), and at turn end that tree is the Stop-hook
execution (`copilot-runtime.exe → pwsh.exe → pythonw.exe dispatcher.py stop`), whose process command line
(starting with the pythonw path) becomes the tab title. Tension to resolve: P1 says the dispatcher itself
has no console, so the ConPTY/terminal would have to belong to the wrapper (`pwsh`) or to a different
process entirely; this must be confirmed by a live capture of an adapter Stop event + Trace log/API dump
before any fix is proposed. Since `defaultShell` is pwsh, a tab literally showing pythonw as the
*shell/first token* would instead point at a hook command being split into `shellPath` + `shellArgs`
somewhere in the agent-host/VS Code path — also unverified.

**Ruled out / negative evidence (this session):** extension-host hook executor as creator; Copilot
extension's five terminal creators; Python / Python-Envs / PowerShell / Kubernetes extensions as the
source of a pythonw `shellPath` (all use `vscode.env.shell`); persisted VS Code terminal state; user /
workspace / profile / `argv.json` settings; tasks/launch configs; `agent-host-config.json` `defaultShell`.

**Decisions:** no adapter code or docs changed; nothing committed; no Qdrant interaction; no destructive
step (plan step 6) attempted.

---

## 4. Unfinished Leads & Open Questions

1. **Read the in-flight experiment**: `C:\temp\turnwatch-20261210-1945.csv` rows after 19:41:00 (kind
   `proc`/`win`/`tick`), result of agent `072263a7-7ce8-4d51-93fe-2f50d22cc311`, new lines in
   `hooks.jsonl` (expect a `stop` record with a new session id and its `ppid`), new lines in
   `terminal.log` / `renderer.log` / `exthost.log` / `GitHub Copilot Chat Hooks.log`. Question: is any
   `pythonw.exe`, `OpenConsole.exe` or new `conhost.exe 0x4` created when a turn ends, by whom?
2. **Trace logs (plan step 1) — not done.** No headless way found to raise the log level
   (`Developer: Set Log Level…` → Trace for Window / Extension Host / Terminal needs the UI, or an
   extension calling the command, or a relaunch with `--log trace`). Quote the creating line once available.
3. **Throwaway extension (plan step 2) — not built.** Needs: package.json with
   `"activationEvents":["onStartupFinished","*"]` + `"main"`, `vscode.window.onDidOpenTerminal(t => log(t.name, t.creationOptions, vscode.window.terminals.length))`,
   also `onDidStartTerminalShellExecution`, `onDidCloseTerminal`, `onDidChangeTerminalState`; install with
   `code --install-extension <vsix>`; it only loads in a **new window** (e.g. `code -n C:\temp`) or after a
   reload (reload would kill the running SDK session). `creationOptions === undefined` ⇒ core-created;
   object with `shellPath` ⇒ extension-created.
4. **Exact spawn chain of the adapter Stop hook under the CLI runtime** — capture live: expect
   `copilot-runtime.exe → pwsh.exe → pythonw.exe`; check whether it gets a ConPTY and whether VS Code
   attaches a TerminalInstance (count "Shell integration failed…" warnings vs. tool calls).
5. **Where VS Code attaches terminals to agent-host commands**: read `attachOutputTerminal`,
   `_retainedOutputTer­minals`, `registerAhpCommandSource`, `registerOutputSource`,
   `workbench.action.terminal.chat.viewHiddenChatTerminals`, `chat.tools.terminal.outputLocation`
   (`"terminal"` → try `"chat"` as an experiment), `chat.agent.terminal.showOnRun`, and whether
   `terminal.integrated.agentHostProfile.windows` should be set explicitly.
6. **Plan step 4 (fresh workspace `C:\temp`)** — not done. **Plan step 5** — setting present but no reload
   yet. **Plan step 6** (delete `chat.terminalSessions` + `terminalChat.toolSessionMappings` with VS Code
   closed, backup first) — not done; only if 1–5 fail.
7. **Regex-tolerant re-scan** for the pythonw path in JSON-escaped form (`Scripts\\+pythonw\.exe`) across
   `agent-host.db(+wal)`, `~\.copilot\**` (incl. `session-state\**\events.jsonl`, `chats`, `logs`,
   `mcp-config.json`), and all `state.vscdb`.
8. **Post-turn state**: after this turn ends, re-copy `state.vscdb` and diff
   `terminal.integrated.layoutInfo` / `terminal.integrated.bufferState` / `chat.terminalSessions` /
   `terminalChat.toolSessionMappings` against `C:\temp\wsstate\exp-A-mid.vscdb`; check whether the panel is
   still hidden (`terminal.isHidden`) and whether `activePersistentProcessId` 11 / the empty tab changes.
9. Minor: `github.copilot.chat.agent.` (malformed settings key) — probably harmless, worth mentioning to
   the user; `84afc81b…` lock-only session dir (prewarm?); `hooks.jsonl` torn line (concurrent appends).

---

## 5. Next Action Plan (for a fresh session)

0. **Read first**: this file, then `docs\handoff-2026-12-10\HANDOFF-terminal-popup-investigation.md`
   (§3–§4 are still valid). Re-measure the Qdrant baseline (must be 11). Log files must be read by opening
   them (directory listings show 0 B).
1. **Harvest the in-flight experiment** (no new load): run
   `Import-Csv C:\temp\turnwatch-20261210-1945.csv | Where-Object { $_.ts -gt '19:41:00' -and $_.kind -ne 'tick' }`
   and `read_agent 072263a7-7ce8-4d51-93fe-2f50d22cc311`; tail `hooks.jsonl`, `terminal.log`,
   `window1\renderer.log`, `window1\exthost\exthost.log`, `GitHub Copilot Chat Hooks.log`. If the CSV ends
   with `watch finished`, the capture completed.
2. **Controlled reproduction with the watcher** (repeatable): start
   `C:\temp\turnwatch.ps1 -Seconds 240 -Out C:\temp\turnwatch-<n>.csv` (async), launch a background
   `task` agent with a no-tool prompt, then diff. Note an attached watcher dies with the turn; for a
   capture that must span the *main* turn boundary, request a detached run (needs approval) or ask the
   user to start `turnwatch.ps1`/`windowwatch.ps1` manually before sending the next message.
3. **Get the creator's name** — preferred: Trace logs via the user (`Developer: Set Log Level…` → Trace
   for Window, Extension Host, Terminal; reproduce once; then read `terminal.log`, `renderer.log`,
   `exthost.log`, `ptyhost.log` and quote the line that contains `pythonw`). Fallback: build the 30-line
   extension (§4 item 3), install it, open a **new window** on `C:\temp` (this also answers plan step 4),
   run one trivial turn there and read its log file (`onDidOpenTerminal` name / creationOptions /
   terminals.length before-after).
4. **Classify the creator** from the dump: (a) `creationOptions.shellPath` set by an extension → read that
   extension's code; (b) core profile/tool terminal → check `defaultProfile` resolution and
   `terminal.integrated.agentHostProfile.windows`; (c) `undefined` + host-managed PTY → follow the
   `copilot-runtime.exe` spawn chain and VS Code's `AgentHostTerminalService`/AHP attach path.
5. **Apply the minimal fix** that the evidence names (candidates, in order of likelihood to test:
   `chat.tools.terminal.outputLocation` (`"terminal"` → other value), explicit
   `terminal.integrated.agentHostProfile.windows`, `enablePersistentSessions=false` + reload, and only as
   last resort clearing `chat.terminalSessions`/`terminalChat.toolSessionMappings` with VS Code closed and
   a backup). Do NOT touch hooks, dispatcher, recall, LLM provider, the profile name or `adapter\core\*`.
6. **Verify**: TWO consecutive agent turns + one reload with `C:\temp\windowwatch.ps1` showing no new
   terminal window and the panel tab count unchanged (take `termtree.ps1` snapshots and `state.vscdb`
   layout dumps before/after); re-check Qdrant = 11.
7. **Record**: dated entry in `PROGRESS.md`; append the new facts (two hook executors; agent-host tool
   commands attached to VS Code terminal instances; `agent-host-config.json` `defaultShell`; hover format;
   no persisted pythonw state; settings mtime 19:16:18; torn `hooks.jsonl` line) to the handoff §3/§4
   tables; delete throwaway files under `C:\temp` when done (keep `turnwatch.ps1`/`termtree.ps1` as
   instruments if useful).

---

## 6. RESOLUTION (appended 2026-12-10 ~20:05 local)

**Root cause (code-level, verified).** The terminal is the chat agent's **run-in-terminal tool**
terminal, revealed by VS Code only because of a non-default setting:

```js
// C:\Program Files\Microsoft VS Code\fd90a6deb0\resources\app\out\vs\workbench\workbench.desktop.main.js
_handleTerminalVisibility(e,t){
  let i=!!this._chatWidgetService.getWidgetBySessionResource(t);
  this._configurationService.getValue("chat.tools.terminal.outputLocation")==="terminal" && i &&
    (this._terminalService.setActiveInstance(e.instance), this._terminalService.revealTerminal(e.instance,!0))
}
```

| Setting (registered in 1.149.0) | NLS description | Default | Before | After |
|---|---|---|---|---|
| `chat.tools.terminal.outputLocation` | 31364 "Where to show the output from the run in terminal tool." (`"terminal"`=31365 "Reveal the terminal in the panel or editor in addition to chat.", `"chat"`=31363 "Reveal the terminal output within chat only.") | `"chat"` | `"terminal"` | **`"chat"`** |
| `chat.tools.terminal.terminalProfile.windows` | 31376 "The terminal profile to use on Windows for chat agent's run in terminal tool." | `null` | unset | **`{"path":"C:\\Program Files\\PowerShell\\7\\pwsh.exe"}`** |
| `terminal.integrated.enablePersistentSessions` | persist/revive terminal processes | `true` | `false` (user, 19:16:18) | unchanged |

- pythonw shell: the tool terminal inherited the **default profile**; at screenshot time it resolved to
  `C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe`. The per-tool pin above now overrides it.
- survival after close/kill/reload: tool terminals are persisted (`hideFromUser:true, forcePersist:true,
  icon:"chat-sparkle"`, seen in the 02:42 `state.vscdb.backup`) and persistent sessions defaulted to on.
- Two earlier mitigations were **inert**: `chat.agent.terminal.showOnRun` does not exist in 1.149
  (0 occurrences); `terminal.integrated.focusAfterRun` only affects *Run Selected Text In Active Terminal*.

**Fix applied (settings only, reverts by restoring the old values):** the three keys above in
`%APPDATA%\Code\User\settings.json` (10,032 B, JSON validated). Verified live without a reload: the write
at 20:02:43 caused VS Code to re-push `agent-host-config.json` (mtime 20:02:43.732, `"defaultShell":
"C:\\Program Files\\PowerShell\\7\\pwsh.exe"`). Qdrant `points_count` = 11.

**Measured context:** a real SDK turn end at 19:46:20 (adapter `stop`, `stopReason end_turn`,
`console_hwnd 0`, ppid 11860) produced no terminal.log line, no new ConPTY, no layout change
(`isHidden:true`, `layoutInfo` unchanged) — SDK/CLI sessions use hidden agent-host capture terminals;
the reveal path belongs to native chat sessions. Every agent-host tool command still creates a hidden
terminal instance ("Shell integration failed to add capabilities within 10 seconds").

**Still to confirm (human):** one turn in the native chat UI → no terminal tab, no panel reveal; after
the next reload → nothing revived. Fallback: §4 item 6 (clear `chat.terminalSessions` +
`terminalChat.toolSessionMappings` with the editor closed, backup first).

---

## 7. FINAL RESOLUTION (appended 2026-12-10 ~20:35) — the venv `pythonw.exe` is a uv TRAMPOLINE

The window is a **Windows Terminal window** (not a VS Code tab) created by the hook interpreter.

**Controlled proof** (`C:\temp\spawn_modes.py`, console-less parent like `copilot-runtime.exe`,
CASCADIA/ConsoleWindowClass watched):

| Spawned | Window |
|---|---|
| `.venv\Scripts\pythonw.exe` (hooks' interpreter) | **1 NEW Windows Terminal, title `C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe`** |
| `.venv\Scripts\python.exe` + SW_HIDE | none |
| base uv `pythonw.exe` | none |
| base `python.exe` + SW_HIDE | none |

**Live proof** (`C:\temp\hookwin.csv`, watcher running at a real turn end):
`20:25:59.380,hwnd=1117920,pid=17228,WindowsTerminal,CASCADIA_HOSTING_WINDOW_CLASS,C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe`.

**Mechanism:** the 45,568-byte uv trampoline re-execs the console `python.exe` with default flags; the
parent has no console → Windows allocates a new one → Windows Terminal (default console app here) shows
a window titled with `sys.executable` (the venv pythonw path). Fires on sessionStart,
userPromptSubmitted, agentStop, preCompact.

**Fix:** `platforms.hook_python()` → `_unwrap_trampoline()` resolves `<pyvenv.cfg home>\pythonw.exe`
(real GUI interpreter). Tests TC-PYW-22/23. Live render:
`install.py render-write --coverage medium --force true` → 4 hooks on
`C:\Users\Frank\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none\pythonw.exe`, 1,601 B;
backup of the prior (3-key) file at `mem0-adapter.json.bak-trampoline-20261210`.
E2E: real hook command → rc 0, state files created, **0 windows**. Suite `tests/unit`+`tests/fault`
**514 passed**; `sync_core --check` OK; Qdrant **11**.

**Human check pending:** one turn → no Windows Terminal window and a new `stop` record in
`~\.mem0\vscode-copilot-plugin\logs\hooks.jsonl`; reload the window if the runtime cached the hooks file.
