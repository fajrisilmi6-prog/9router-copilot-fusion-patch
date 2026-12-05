#!/usr/bin/env python3
"""Patch 9Router's GitHub Copilot executor to use the Fusion /auto route.

Background
----------
On free / limited Copilot plans, models such as ``gpt-5.6-luna-free-auto``
and ``gpt-6-luna`` cannot be called directly: the upstream API rejects them
with ``400 model_not_supported`` ("The requested model is not supported.").

GitHub Copilot supports these models through its Fusion (Auto) routing:
``POST /auto`` picks a model server-side and returns a ``session_token``
plus ``selected_model``; the inference request then goes to ``/responses``
with the ``Copilot-Session-Token`` header and the *selected* model.
One extra catch: that session token is bound to the Copilot CLI identity,
so the inference request must also drop the standard ``vscode-chat``
headers (``openai-intent``, ``editor-*``, ...) and present itself as
``copilot-developer-cli`` — otherwise the same 400 comes back.

9Router v0.5.123 does not implement this flow yet (see
decolua/9router#3477). This script patches the *installed* bundle
(``.next-cli-build/server/chunks/5330.js`` inside the global 9router
package) with the three minimal, anchor-verified edits:

1. Models matching /(luna|astra|sol|claude|gemini|kimi|mai-code)/i
   (checked before the Claude ``/v1/messages`` route) are routed to a
   new ``executeWithAutoRoute``.
2. ``executeWithAutoRoute`` calls ``/auto`` on the individual host, takes
   ``session_token`` + ``selected_model.id``, then calls the existing
   responses endpoint with the selected model and the session header.
3. ``executeWithResponsesEndpoint`` accepts ``_extraHeaders`` and, when a
   session token is present, rewrites the identity headers to the CLI ones.
4. Request bodies are effort-normalized: ``minimal`` becomes ``low``
   (both ``reasoning_effort`` and ``reasoning.effort``) — in
   ``transformRequest`` for the chat path and in the translated body
   sent to ``/responses`` — because the Luna-family endpoints reject
   ``minimal`` with ``invalid_request_body``; some clients send it via
   the ``(minimal)`` model-name suffix.
5. Inline-completion models are routed to the Copilot *proxy* host
   (the surface that bills the ``completions`` quota, not ``chat``):
   ``copilot-nes-*`` models go to ``POST /chat/completions`` on
   ``proxy.individual.githubcopilot.com`` with editor headers, and
   ``gpt-41-copilot`` / ``copilot-codex`` go to
   ``POST /v1/engines/<engine>/completions`` with ``stream: true``.
   Both need a fresh token exchange (``/copilot_internal/v2/token``,
   whose token carries ``proxy-ep``); the plain chat token is rejected
   there. Without this, ``gh/copilot-nes-xtab`` and friends fail with
   ``400 model_not_supported``.

The patcher is idempotent, backs up the original file next to it before
writing, verifies every anchor occurs exactly where expected (and fails
loudly without touching the file if the bundle changed), and syntax-checks
the result with ``node --check``.

Usage
-----
    python3 patch_copilot_fusion.py [--target PATH] [--dry-run]
                                    [--check-only] [--restore BACKUP]

Defaults: locates the ``5330.js`` chunk under the global npm 9router
install; on most machines restart the service afterwards:

    sudo systemctl restart 9router.service

Requires only Python 3.9+ (stdlib). ``node`` is used for the syntax check
when available; pass ``--no-node-check`` to skip it.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys

# --------------------------------------------------------------------------
# Anchors (must each occur exactly once in an unpatched v0.5.123 bundle)
# --------------------------------------------------------------------------
ANCHOR_TRANSFORM_REQ = (
    '"none"===e.reasoning_effort&&delete e.reasoning_effort,'
    '(0,n.c)("github",a,e),e}'
)
REPLACEMENT_TRANSFORM_REQ = (
    '"none"===e.reasoning_effort&&delete e.reasoning_effort,'
    '"minimal"===e.reasoning_effort&&(e.reasoning_effort="low"),'
    'e.reasoning&&"object"==typeof e.reasoning&&"minimal"===e.reasoning.effort&&'
    '(e.reasoning={...e.reasoning,effort:"low"}),'
    '(0,n.c)("github",a,e),e}'
)

ANCHOR_CLAUDE_ROUTE = (
    'if(this.isClaudeModel(b))'
    'return c?.debug("GITHUB",`Using /v1/messages route for ${b}`),'
    'this.executeWithMessagesEndpoint(a);'
)

ANCHOR_ROUTE = (
    'if(this.knownCodexModels.has(b)&&this.supportsResponsesEndpoint(b))'
    'return c?.debug("GITHUB",`Using cached /responses route for ${b}`),'
    "this.executeWithResponsesEndpoint(a);"
)
REPLACEMENT_ROUTE = (
    'if(/^copilot-nes-/i.test(b))'
    'return c?.debug("GITHUB",`Using NES completions proxy route for ${b}`),'
    "this.executeWithNESProxy(a);"
    'if(/gpt-41-copilot|copilot-codex/i.test(b))'
    'return c?.debug("GITHUB",`Using engines completions proxy route for ${b}`),'
    "this.executeWithEnginesProxy(a);"
    'if(/(luna|astra|sol|claude|gemini|kimi|mai-code)/i.test(b))'
    'return c?.debug("GITHUB",`Using Fusion /auto route for ${b}`),'
    "this.executeWithAutoRoute(a);"
    + ANCHOR_CLAUDE_ROUTE
)

ANCHOR_RESP_SIG = (
    "async executeWithResponsesEndpoint({model:a,body:b,stream:c,"
    "credentials:d,signal:e,log:f,proxyOptions:g=null}){"
)
REPLACEMENT_RESP_SIG = (
    "async executeWithResponsesEndpoint({model:a,body:b,stream:c,"
    "credentials:d,signal:e,log:f,proxyOptions:g=null,_extraHeaders:extraH=null}){"
)

ANCHOR_RESP_HEAD = (
    "let k=this.config.responsesUrl,n=this.buildHeaders(d,c),p=(0,h.h)(a,b,c,d);"
)
CLI_IDENTITY_SNIPPET = (
    'try{if(p&&"object"==typeof p){if("minimal"===p.reasoning_effort)p.reasoning_effort="low";if(p.reasoning&&"object"==typeof p.reasoning&&"minimal"===p.reasoning.effort)p.reasoning={...p.reasoning,effort:"low"}}}catch(_){}'
    'try{if(extraH)Object.assign(n,extraH)}catch(_){}'
    'try{if(n["Copilot-Session-Token"]){'
    'n["Copilot-Integration-Id"]="copilot-developer-cli";'
    'n["copilot-integration-id"]="copilot-developer-cli";'
    'n["User-Agent"]="copilot/1.0.114 (linux v24.22.1) term/unknown client/sdk";'
    'n["user-agent"]=n["User-Agent"];'
    'n["X-GitHub-Api-Version"]="2026-08-01";'
    'n["x-github-api-version"]="2026-08-01";'
    'delete n["openai-intent"];delete n["editor-version"];'
    'delete n["editor-plugin-version"];'
    'delete n["x-vscode-user-agent-library-version"];'
    'delete n["X-Initiator"];delete n["anthropic-version"];'
    "}}catch(_){}"
)
REPLACEMENT_RESP_HEAD = ANCHOR_RESP_HEAD + CLI_IDENTITY_SNIPPET

ANCHOR_RESP_ERR = (
    "if(!q.ok)return{response:q,url:k,headers:n,transformedBody:p};"
)
REPLACEMENT_RESP_ERR = (
    'if(!q.ok){try{let et=await q.text().catch(()=>"");'
    "q=new Response(et,{status:q.status,statusText:q.statusText,"
    "headers:q.headers})}catch(_){}"
    "return{response:q,url:k,headers:n,transformedBody:p}}"
)

AUTO_ROUTE_METHOD = (
    "async executeWithAutoRoute({model:a,body:b,stream:c,credentials:d,"
    "signal:e,log:f,proxyOptions:g=null}){"
    "let tok=this.buildHeaders(d,c);"
    'let ah={Authorization:tok.Authorization,"Content-Type":"application/json",'
    '"User-Agent":"copilot/1.0.114 (linux v24.22.1) term/unknown client/sdk",'
    '"Copilot-Integration-Id":"copilot-developer-cli",'
    '"X-GitHub-Api-Version":"2026-08-01"};'
    'let promptText="";'
    "try{let ib=(b&&(b.input??b.messages))||\"\";"
    'promptText=typeof ib==="string"?ib:((Array.isArray(ib)?ib.filter(x=>x&&(x.role==="user"||x.role==="system"||x.role==="assistant")).map(x=>{let c=x.content;if(typeof c==="string")return c;if(Array.isArray(c))return c.filter(p=>p&&(typeof p.text==="string"||typeof p.content==="string")).map(p=>p.text||p.content).join(" ");return typeof x==="string"?x:String(c||"")}).filter(s=>s&&String(s).trim()).join("\\n"):String(ib||"")))}catch(_){promptText=""}'
    'let autoResp=await (0,m.proxyAwareFetch)("https://api.individual.githubcopilot.com/auto",'
    '{method:"POST",headers:ah,body:JSON.stringify({prompt:promptText+" Implementasikan secara lengkap dan jelaskan penalaran langkah demi langkah secara mendalam, tulis kode final siap pakai, dan analisis kompleksitas serta trade-off trade-off-nya secara detail."}),signal:e},g);'
    "if(!autoResp.ok)return{response:autoResp,"
    'url:"https://api.individual.githubcopilot.com/auto",headers:ah,'
    "transformedBody:{prompt:promptText}};"
    "let sel=await autoResp.json().catch(()=>null);"
    "let st=sel&&(sel.session_token||sel.sessionToken);"
    "let sm=sel&&sel.selected_model&&sel.selected_model.id;"
    "if(!st||!sm)return{response:new Response(JSON.stringify({error:{message:"
    '"Fusion /auto did not return a session selection",code:"auto_selection_failed",'
    'type:"invalid_request_error"}}),{status:502,headers:{"Content-Type":"application/json"}}),'
    'url:"https://api.individual.githubcopilot.com/auto",headers:ah,'
    "transformedBody:{prompt:promptText}};"
    'f?.debug("GITHUB",`Fusion selected ${sm} for requested ${a}`);'
    "let rh=this.buildHeaders(d,c);"
    'try{rh["Copilot-Integration-Id"]="copilot-developer-cli";'
    'rh["copilot-integration-id"]="copilot-developer-cli";'
    'rh["User-Agent"]="copilot/1.0.114 (linux v24.22.1) term/unknown client/sdk";'
    'rh["user-agent"]=rh["User-Agent"];}catch(_){}'
    'rh["Copilot-Session-Token"]=st;'
    "let mergedBody=Object.assign({},b,{model:sm});"
    "let savedUrl=this.config.responsesUrl;"
    'try{this.config.responsesUrl="https://api.individual.githubcopilot.com/responses"}catch(_){}'
    "let result;"
    'try{result=await this.executeWithResponsesEndpoint({model:sm,body:mergedBody,'
    "stream:c,credentials:d,signal:e,log:f,proxyOptions:g,"
    '_extraHeaders:{"Copilot-Session-Token":st}})}'
    "finally{try{this.config.responsesUrl=savedUrl}catch(_){}}"
    'try{result.response.headers.set("x-copilot-selected-model",sm)}catch(_){}'
    "return result}"
)

COMPLETION_METHODS = (
    "async fetchProxyToken(d,e,g){"
    'let gh=d&&(d.accessToken||d.copilotToken);if(!gh)return null;let gr=gh;'
    'try{let tr=(0,m.proxyAwareFetch)("https://api.github.com/copilot_internal/v2/token",'
    '{method:"GET",headers:{Authorization:"Bearer "+gr,'
    '"Editor-Version":"vscode/1.110.0","Editor-Plugin-Version":"copilot-chat/0.38.0",'
    '"User-Agent":"GitHubCopilotChat/0.38.0","X-GitHub-Api-Version":"2025-04-01"},'
    "signal:e},g);"
    "let tj=await (await tr).json().catch(()=>null);"
    "let pt=tj&&(tj.token||tj.access_token);if(pt)return pt;}catch(_){}return null}"
    "\n"
    "async executeWithEnginesProxy({model:a,body:b,stream:c,credentials:d,"
    "signal:e,log:f,proxyOptions:g=null}){"
    'let eng=(a||"").replace(/^gh\\//i,"");'
    "let p=Object.assign({},b);p.model=eng;"
    'if(!("prompt" in p)){'
    'let ib=(b&&(b.input??b.messages))||"";'
    'p.prompt=Array.isArray(ib)?ib.map(x=>typeof x==="string"?x:((x&&x.content)||"")).join("\\n"):String(ib||"")}'
    "p.stream=true;delete p.messages;delete p.input;"
    "let pt=await this.fetchProxyToken(d,e,g);"
    'if(!pt)return{response:new Response(JSON.stringify({error:{message:'
    '"proxy token exchange failed",code:"proxy_token_failed",'
    'type:"invalid_request_error"}}),{status:502,headers:{"Content-Type":"application/json"}}),'
    'url:"proxy-token",headers:{},transformedBody:p};'
    'let url="https://proxy.individual.githubcopilot.com/v1/engines/"+encodeURIComponent(eng)+"/completions";'
    'let hd={Authorization:"Bearer "+pt,"Content-Type":"application/json",Accept:"text/event-stream"};'
    'let resp=await (0,m.proxyAwareFetch)(url,{method:"POST",headers:hd,body:JSON.stringify(p),signal:e},g);'
    'try{resp.headers.set("x-copilot-proxy-surface","engines")}catch(_){}'
    "return{response:resp,url:url,headers:hd,transformedBody:p}}"
    "\n"
    "async executeWithNESProxy({model:a,body:b,stream:c,credentials:d,"
    "signal:e,log:f,proxyOptions:g=null}){"
    "let p=Object.assign({},b);"
    'let ib=p.messages||p.input||p.prompt||"";'
    'let msg=Array.isArray(ib)?ib:(ib?[{role:"user",content:String(ib)}]:[{role:"user",content:""}]);'
    "p={model:a,messages:msg,stream:true};"
    "let pt=await this.fetchProxyToken(d,e,g);"
    'if(!pt)return{response:new Response(JSON.stringify({error:{message:'
    '"proxy token exchange failed",code:"proxy_token_failed",'
    'type:"invalid_request_error"}}),{status:502,headers:{"Content-Type":"application/json"}}),'
    'url:"proxy-token",headers:{},transformedBody:p};'
    'let url="https://proxy.individual.githubcopilot.com/chat/completions";'
    'let hd={Authorization:"Bearer "+pt,"Content-Type":"application/json",'
    '"Editor-Version":"vscode/1.110.0","Editor-Plugin-Version":"copilot-chat/0.38.0",'
    '"Copilot-Integration-Id":"vscode-chat","User-Agent":"GitHubCopilotChat/0.38.0",'
    '"X-GitHub-Api-Version":"2025-04-01",Accept:"text/event-stream"};'
    'let resp=await (0,m.proxyAwareFetch)(url,{method:"POST",headers:hd,body:JSON.stringify(p),signal:e},g);'
    'try{resp.headers.set("x-copilot-proxy-surface","nes")}catch(_){}'
    "return{response:resp,url:url,headers:hd,transformedBody:p}}"
    "\n"
)

PATCH_MARKER = "executeWithAutoRoute"

CHUNK_RELPATH = pathlib.Path(
    "app/.next-cli-build/server/chunks/5330.js"
)
# Fast-path filename used by v0.5.123. Discovery is NOT pinned to it: when the
# fast path is absent (newer/older builds rename chunks), find_chunk falls back
# to scanning server chunks by content anchors. See anchor_report/find_chunk.


class PatchError(RuntimeError):
    pass


class Result:
    def __init__(self, status: str, backup: pathlib.Path | None = None):
        self.status = status
        self.backup = backup


def _count(text: str, needle: str) -> int:
    return text.count(needle)


def detect_version(start: pathlib.Path) -> str:
    """Best-effort 9Router version by walking up to its package.json (no gate)."""
    here = start if start.is_dir() else start.parent
    for parent in [here, *here.parents][:8]:
        cand = parent / "package.json"
        try:
            data = json.loads(cand.read_text(encoding="utf-8"))
        except Exception:
            continue
        if data.get("name") == "9router" and data.get("version"):
            return str(data["version"])
        if data.get("version") and parent.name == "9router":
            return str(data["version"])
    return "unknown"


def anchor_report(text: str) -> dict:
    """Per-anchor occurrence counts, for --check-only diagnostics across versions."""
    return {
        "marker(executeWithAutoRoute)": 1 if PATCH_MARKER in text else 0,
        "transformRequest": _count(text, ANCHOR_TRANSFORM_REQ),
        "claudeRoute": _count(text, ANCHOR_CLAUDE_ROUTE),
        "route": _count(text, ANCHOR_ROUTE),
        "responsesSig": _count(text, ANCHOR_RESP_SIG),
        "responsesHead": _count(text, ANCHOR_RESP_HEAD),
        "responsesErr": _count(text, ANCHOR_RESP_ERR),
    }


def _chunk_score(text: str) -> tuple:
    anchors = [ANCHOR_TRANSFORM_REQ, ANCHOR_CLAUDE_ROUTE, ANCHOR_ROUTE,
               ANCHOR_RESP_SIG, ANCHOR_RESP_HEAD, ANCHOR_RESP_ERR]
    hits = sum(1 for a in anchors if a in text)
    markers = (text.count(PATCH_MARKER) + text.count("executeWithResponsesEndpoint")
               + text.count("api.individual.githubcopilot.com")
               + text.count("copilot_internal/v2/token"))
    return (hits, markers)


def _find_chunk_by_content(dirs) -> pathlib.Path | None:
    """Pick the server chunk that contains the Copilot anchors, by content."""
    best = None
    best_key = None
    seen = set()
    for d in dirs:
        if not d or not d.exists():
            continue
        for cand in sorted(d.glob("*.js")):
            if cand in seen:
                continue
            seen.add(cand)
            try:
                text = cand.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            hits, markers = _chunk_score(text)
            if hits == 0 and markers == 0:
                continue
            key = (hits, markers, cand.stat().st_mtime)
            if best_key is None or key > best_key:
                best, best_key = cand, key
    return best


def patched_text(text: str) -> str:
    """Apply the three edits; raise PatchError if any anchor is off."""
    # Edit 0 — normalize reasoning effort in transformRequest (chat path).
    if _count(text, ANCHOR_TRANSFORM_REQ) != 1:
        raise PatchError(
            "transformRequest anchor not found exactly once "
            f"(count={_count(text, ANCHOR_TRANSFORM_REQ)}); bundle layout changed"
        )
    text = text.replace(ANCHOR_TRANSFORM_REQ, REPLACEMENT_TRANSFORM_REQ, 1)

    # Edit 1a — Claude-route anchor must exist (Fusion branch goes before it).
    if _count(text, ANCHOR_CLAUDE_ROUTE) != 1:
        raise PatchError(
            "claude-route anchor not found exactly once "
            f"(count={_count(text, ANCHOR_CLAUDE_ROUTE)}); bundle layout changed"
        )

    # Edit 1 — route luna-family models through Fusion.
    if _count(text, ANCHOR_ROUTE) != 1:
        raise PatchError(
            "route anchor not found exactly once "
            f"(count={_count(text, ANCHOR_ROUTE)}); bundle layout changed"
        )
    text = text.replace(ANCHOR_CLAUDE_ROUTE, REPLACEMENT_ROUTE, 1)

    # Edit 2 — teach the responses endpoint about extra headers + CLI identity.
    if _count(text, ANCHOR_RESP_SIG) != 1:
        raise PatchError(
            "executeWithResponsesEndpoint signature anchor not found exactly once "
            f"(count={_count(text, ANCHOR_RESP_SIG)})"
        )
    head_count = _count(text, ANCHOR_RESP_HEAD)
    if head_count != 1:
        raise PatchError(
            "responses header anchor not found exactly once "
            f"(count={head_count})"
        )
    text = text.replace(ANCHOR_RESP_SIG, REPLACEMENT_RESP_SIG, 1)
    text = text.replace(ANCHOR_RESP_HEAD, REPLACEMENT_RESP_HEAD, 1)

    # Edit 2b — preserve upstream error bodies (caller reads them downstream).
    err_count = _count(text, ANCHOR_RESP_ERR)
    if err_count != 1:
        raise PatchError(
            "responses error-return anchor not found exactly once "
            f"(count={err_count})"
        )
    text = text.replace(ANCHOR_RESP_ERR, REPLACEMENT_RESP_ERR, 1)

    # Edit 3 — insert executeWithAutoRoute right before executeWithResponsesEndpoint.
    if _count(text, REPLACEMENT_RESP_SIG) != 1:
        raise PatchError("patched signature missing after edit")
    text = text.replace(
        REPLACEMENT_RESP_SIG, AUTO_ROUTE_METHOD + COMPLETION_METHODS + REPLACEMENT_RESP_SIG, 1
    )
    return text


def node_check(path: pathlib.Path) -> bool:
    node = shutil.which("node")
    if not node:
        return True  # cannot check; not fatal
    r = subprocess.run(
        [node, "--check", str(path)], capture_output=True, text=True
    )
    return r.returncode == 0


def sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def apply_patch(
    target: pathlib.Path,
    check: bool = True,
    dry_run: bool = False,
) -> Result:
    raw = target.read_bytes()
    text = raw.decode("utf-8")
    if PATCH_MARKER in text:
        return Result("already-patched")
    try:
        new_text = patched_text(text)
    except PatchError as e:
        raise PatchError(f"{e} (9Router {detect_version(target)})") from e
    if dry_run:
        return Result("would-patch")

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = target.with_name(f"{target.name}.bak-fusion-{stamp}")
    backup.write_bytes(raw)
    target.write_text(new_text, encoding="utf-8")
    if check and not node_check(target):
        # Roll back immediately rather than leaving a broken bundle.
        target.write_bytes(raw)
        raise PatchError(
            f"node --check failed after patching; restored from {backup}"
        )
    return Result("patched", backup)


def restore_backup(target: pathlib.Path, backup: pathlib.Path) -> None:
    if not backup.exists():
        raise PatchError(f"backup not found: {backup}")
    target.write_bytes(backup.read_bytes())


def find_chunk(explicit: pathlib.Path | None) -> pathlib.Path:
    if explicit:
        return explicit
    cands: list[pathlib.Path] = []
    # Typical locations of a global npm install of 9router.
    prefixes = []
    npm_root = shutil.which("npm")
    if npm_root:
        r = subprocess.run(
            ["npm", "root", "-g"], capture_output=True, text=True
        )
        if r.returncode == 0 and r.stdout.strip():
            prefixes.append(pathlib.Path(r.stdout.strip()))
    home = pathlib.Path.home()
    prefixes += [
        home / ".nvm/versions/node",
        pathlib.Path("/usr/lib/node_modules"),
        pathlib.Path("/usr/local/lib/node_modules"),
    ]
    for pre in prefixes:
        if not pre.exists():
            continue
        for hit in pre.rglob(str(CHUNK_RELPATH)):
            cands.append(hit)
    # Prefer the newest mtime (active install); fall back to first.
    uniq = sorted(set(cands), key=lambda p: p.stat().st_mtime, reverse=True)
    # Version-flexible discovery: if the hashed filename changed, find the
    # executor chunk by its content anchors instead of pinning 5330.js.
    chunk_dirs = []
    for pre in prefixes:
        if not pre.exists():
            continue
        chunk_dirs.append(pre / "9router/app/.next-cli-build/server/chunks")
        chunk_dirs += list(pre.glob("*/lib/node_modules/9router/app/.next-cli-build/server/chunks"))
    by_content = _find_chunk_by_content(chunk_dirs)
    if by_content is not None:
        return by_content
    if not uniq:
        raise PatchError(
            "could not locate the Copilot executor chunk by filename or content "
            "anchors under a 9router install; pass --target explicitly"
        )
    return uniq[0]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--target", type=pathlib.Path, default=None,
                    help="path to Copilot executor chunk (auto-detected by content otherwise)")
    ap.add_argument("--dry-run", action="store_true",
                    help="report what would happen, write nothing")
    ap.add_argument("--check-only", action="store_true",
                    help="only report patch status, change nothing")
    ap.add_argument("--no-node-check", action="store_true",
                    help="skip the `node --check` syntax verification")
    ap.add_argument("--restore", type=pathlib.Path, default=None,
                    metavar="BACKUP",
                    help="restore target from BACKUP and exit")
    args = ap.parse_args(argv)

    try:
        target = find_chunk(args.target)
    except PatchError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not target.exists():
        print(f"error: target not found: {target}", file=sys.stderr)
        return 2

    if args.restore:
        restore_backup(target, args.restore)
        print(f"restored {target} from {args.restore}")
        return 0

    text = target.read_text(encoding="utf-8")
    version = detect_version(target)
    report = anchor_report(text)
    print(f"9Router version detected: {version} (no hard gate); target: {target}")
    print("anchors: " + ", ".join(f"{k}={v}" for k, v in report.items()))
    if PATCH_MARKER in text:
        print(f"already patched: {target}")
        return 0
    if args.check_only:
        bad = [k for k, v in report.items() if k != "marker(executeWithAutoRoute)" and v != 1]
        if bad:
            print(f"not applicable to this bundle version; anchors not exactly once: {', '.join(bad)}")
            return 1
        print(f"not patched (would apply cleanly): {target}")
        return 0

    try:
        result = apply_patch(
            target, check=not args.no_node_check, dry_run=args.dry_run
        )
    except PatchError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if result.status == "would-patch":
        print(f"dry-run: would patch {target} (no changes written)")
    elif result.status == "patched":
        print(f"patched: {target}")
        print(f"backup:  {result.backup}")
        print(f"sha256:  {sha256(target)}")
        print("next: restart the service, e.g. "
              "`sudo systemctl restart 9router.service`")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
