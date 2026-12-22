#!/usr/bin/env python3
"""Daemon HTTP único e persistente do Smart Tool — expõe `smart_search` via MCP
Streamable HTTP (JSON-RPC 2.0 sobre POST, respostas síncronas em JSON puro, sem exigir
SSE). Auto-anunciado em `~/.smart-tool/data/daemon.json`, no mesmo contrato de
registry do Brain Server (`{"url": ...}`), pra `daemon_launcher.ensure_daemon_running()`
health-checar e reusar entre sessões/hosts.

Modelos pelo adaptador do gateway configurado: `embeddings` (OpenAI-style, `{"model", "input"}` →
`data[].embedding`) e `rerank` (Cohere-style, `{"model", "query", "documents", "top_n"}` → `results[].index`).
"""
import atexit
import concurrent.futures
import contextlib
import contextvars
import itertools
import datetime
import email.utils
import hashlib
import io
import json
import math
import os
import paths
import re
import random
import signal
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import atomic_io
import browser_bridge
import browser_control
import capabilities
import client_hooks
import install_runtime
import integration_metrics
import node_locator
import doc_turn
import config
import credential_check
import disk_cleanup
import project_storage
import freshness
import model_client
import index_scope
import index_profile
import indexer
import index_views
import index_inventory
import usage_meter
import document_read
import document_text
import document_url
import dependency_notice
import dossier
import scout
import mcp_names
import scout_access
import embedding_cache
import engine_home
import model_defaults
import model_health
import project_admission
import project_identity
import project_store
import project_scheduler
import project_monitor
import requester
import research_metrics
import research_cache
import research_note
import router
import setup_audit
import block_patterns
import setup_ui
import site_memory
import web_identity
import web_search_adapters
import browser_service_client
import local_embedder
import low_priority
import web_search_health
import web_search_quota
import web_fetch
import web_fetch_many
import untrusted_content
import read_document_many
import search_queries
import cross_project_search
import diagnostics_bundle
import version
import update_check
import gateway
import code_graph
import hook_decision
import endpoint_sync
import tool_redirect
import orphans
import process_job
import single_instance

RUN_DIR = paths.DATA_DIR
REGISTRY_PATH = os.path.join(RUN_DIR, "daemon.json")
DEFAULT_PORT = int(os.environ.get("SMART_TOOL_PORT", "8765"))
PROTOCOL_VERSION = "2025-06-18"
STATELESS_PROTOCOL_VERSION = "2026-07-28"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"
MCP_MAX_REQUEST_BYTES = 10 * 1024 * 1024
# Claude Code aborts an MCP POST whose response has not started within 60 s; a tool call still running after
# MCP_STREAM_AFTER_S is answered as an SSE stream instead, with a comment every MCP_KEEPALIVE_S.
MCP_STREAM_AFTER_S = 10
MCP_KEEPALIVE_S = 15
_BOUND_PORT = DEFAULT_PORT
BIND_WAIT_S = 8
BIND_RETRY_S = 0.25
INSTANCE_LOCK_PATH = os.path.join(RUN_DIR, "daemon.instance")
LOCK_WAIT_S = BIND_WAIT_S

DDG_SEARCH_SCRIPT = web_search_adapters.DDG_SEARCH_SCRIPT
CAMOUFOX_VENV_PYTHON = web_search_adapters.CAMOUFOX_VENV_PYTHON
CRAWL4AI_SEARCH_SCRIPT = os.path.join(web_search_adapters.BROWSER_ADAPTER_DIR, "crawl4ai_search.py")
WEB_SEARCH_TIER1_TIMEOUT_S = web_search_adapters.FETCH_TIMEOUT_S
WEB_SEARCH_MAX_QUERY_CHARS = 500
SEARCH_SCRIPT_ERROR_MAX_CHARS = 500
_IS_WINDOWS = sys.platform == "win32"
_URL_RE = re.compile(r"^https?://", re.IGNORECASE)
_SITE_OPERATOR_RE = re.compile(r"(?<!\S)site:([a-z0-9][a-z0-9.-]*[a-z0-9]|[a-z0-9])", re.IGNORECASE)

DEEP_JOB_WORKERS = 2
DEEP_JOB_MAX_PAGES = 5
DEEP_JOB_TIMEOUT_S = 180
DEEP_JOB_SYNTHESIS_MAX_CHARS = 100_000
DEEP_JOB_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=DEEP_JOB_WORKERS, thread_name_prefix="deep-job"
)

# RESEARCH_MAX_ITERATIONS é configurável (config.research_max_iterations, recomendado e
# validado em design/planos/smart-tool-agente-pesquisa-item1-integracao.md) — lido por
# rodada em _run_research_job, não fixo aqui. Teto de wall-clock segue o mesmo papel de
# DEEP_JOB_TIMEOUT_S pro Tier 4.
RESEARCH_JOB_TIMEOUT_S = 180
RESEARCH_CACHE_CHECK_S = 25
RESEARCH_LLM_RESERVE_S = 90
# Duas chamadas reais em 2026-09-29 esgotaram 30s antes de o job usar 40s.
# Cada chamada pode esperar até 60s, sempre limitada pelo prazo total acima.
RESEARCH_LLM_TIMEOUT_S = 60
RESEARCH_JOB_WORKERS = 2
RESEARCH_JOB_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=RESEARCH_JOB_WORKERS, thread_name_prefix="research-job"
)

WEB_CACHE_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=2, thread_name_prefix="web-cache"
)
WEB_CACHE_CLASSIFY_TIMEOUT_S = 30
WEB_CACHE_PENDING_GRACE_S = 120
WEB_LANG_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="web-lang"
)

WEB_SEARCH_DEFAULT_TIER_ORDER = web_search_adapters.DEFAULT_TIER_ORDER
# Sem navegador (ver web_search_adapters.FAN_OUT_TIERS): baratos o bastante pra disparar
# todos em paralelo em toda chamada, garantindo fonte diversa em vez de parar no primeiro
# que responder. 20s cobre as quatro com folga mesmo sob rede lenta (nenhuma passa de
# alguns segundos quando não bloqueada) sem herdar o orçamento dos tiers de navegador.
WEB_SEARCH_FAN_OUT_BUDGET_S = 20
# ~5 concurrent fan-outs (a bilingual quick search runs two) before tiers queue inside the budget.
WEB_SEARCH_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=6 * len(web_search_adapters.FAN_OUT_TIERS), thread_name_prefix="web-search"
)
WEB_PROVIDER_CIRCUIT_DEFAULT_S = 300
WEB_PROVIDER_CIRCUIT_MIN_S = 30
WEB_PROVIDER_CIRCUIT_MAX_S = 3600
_web_provider_circuits = {}
_web_provider_circuit_lock = threading.Lock()


class WebProviderRateLimited(RuntimeError):
    def __init__(self, retry_after):
        self.retry_after = min(WEB_PROVIDER_CIRCUIT_MAX_S, max(1, int(retry_after)))
        super().__init__(f"HTTP 429; retrying in {self.retry_after}s")

# SITE_MEMORY_SIMILARITY_THRESHOLD é configurável (config.site_memory_similarity_threshold,
# recomendado a partir do spike 2: 0.42 de similaridade pra tópico próximo vs. 0.26/0.20 pra
# distante, com `text-embedding-3-small`) — lido em _site_memory_correlate, não fixo
# aqui.
SITE_MEMORY_MAX_TOPICS = 50
# Em pares reais de 2026-09-29, o reranker marcou falsos positivos de cosine
# em até 0,064 e pares úteis a partir de 0,148. 0,12 separa as duas amostras
# sem endurecer o limiar de embedding (0,35), que é só filtro de candidatos.
SITE_MEMORY_RERANK_MIN_SCORE = 0.12
# The cosine scale depends on the embedder: granite (the embeddings home) puts unrelated web queries at 0.48 to 0.73,
# where text-embedding-3-small puts them at 0.09 to 0.54. On the same 20 near and 20 far pairs
# (docs/spikes/web_memory_threshold_spike.py), 0.62 and 0.68 keep every near pair and as many far ones as 0.35 and 0.45
# keep on the gateway model. The configured site memory threshold is the gateway's.
HOME_SITE_MEMORY_SIMILARITY = 0.62
SIMILAR_SEARCH_MIN_COSINE = {"gateway": 0.45, "home": 0.68}


def _strict_flag(arguments, field_name):
    """True or False for an optional boolean argument; anything else that is not absent fails loud.

    Parameters: arguments (dict) the tool arguments; field_name (str). Returns: bool. Raises: ValueError."""
    if not isinstance(arguments, dict):
        raise ValueError("arguments must be an object.")
    value = arguments.get(field_name)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise ValueError(f"{field_name} must be true or false.")
    return value


def _parse_bounded_int(value, default, min_v, max_v, field_name):
    if value is None:
        return default
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"'{field_name}' must be an integer, got: {value!r}")
    if n < min_v or n > max_v:
        raise ValueError(f"'{field_name}' must be between {min_v} and {max_v}, got: {n}")
    return n

_sessions = {}
_capabilities_cache = None

_jobs = {}
_JOBS_LOCK = threading.Lock()
_MAX_JOBS_RETAINED = 200
# A warm search never took less than 3.3 s at its fastest 5% and the median is 8.6 s: waiting less answers pending to
# nearly every call and costs the agent extra smart_search_result round trips. Codex gives an MCP call 60 s by default.
SMART_SEARCH_SYNC_WAIT_S = 25
OVERLAY_MAX_FILES = 40
COLD_SCAN_BUDGET_S = 8
EDIT_INDEX_DELAY_S = 8
# smart_search_result waits for the job this long before answering pending: answering at once had an agent poll the
# same job 7 times in 16 s and then give up on Smart Tool (claude -p session, 2026-10-09; job durations median 6 s,
# p75 10.7 s).
SMART_SEARCH_RESULT_WAIT_S = 15
SMART_SEARCH_MAX_PENDING = 8
BACKGROUND_MAX_PENDING = 8
INTERACTIVE_PRIORITY = 1
# Slowest first-index speed measured on a CPU-only embedder (docs/research/2026-11-16-indexacao-cpu-busca-durante-o-indice.md).
CPU_INDEX_FILES_PER_MINUTE = 180
_INDEX_RUNNING = {}
SMART_SEARCH_EXECUTOR = project_scheduler.ProjectScheduler(workers=3, reserved_lane="search")
_PROJECT_LOCKS = {}
_PROJECT_LOCKS_LOCK = threading.Lock()
_PROJECT_MONITOR = None
_PROJECT_ACTION_LOCK = threading.RLock()
_JOB_FUTURES = {}
_PERSIST_LAST = {}
_PROJECT_KINDS = {"smart_search", "project_index", "project_preview"}
_GATEWAY_STATUS = {}
_GATEWAY_LOCK = threading.Lock()
INDEX_JOB_TIMEOUT_S = 1800


class ProjectJobCancelled(RuntimeError):
    pass


def _persist_project_job(job_id, job):
    if job.get("kind") in _PROJECT_KINDS:
        project_store.save_job(job_id, job)
        usage_meter.record_job(job_id,job)


def _set_job(job_id, **fields):
    # Substituição atômica da entrada inteira (nunca mutação campo a campo, o que
    # deixaria uma leitura concorrente ver ex. status="done" com result ainda
    # None) — a poda de jobs antigos entra no mesmo lock pra nunca iterar o dict
    # enquanto outra thread insere, o que rodaria RuntimeError no CPython.
    with _JOBS_LOCK:
        fields = {**_jobs.get(job_id, {}), **fields, "updated_at": time.time()}
        if fields.get("status") != "pending":
            fields["finished_at"] = time.time()
        _jobs[job_id] = fields
        if len(_jobs) > _MAX_JOBS_RETAINED:
            # Nunca podar jobs "pending": um worker que ainda vai chamar
            # _set_job de novo (sucesso ou erro) recriaria a entrada removida
            # sem checar se já existia — o cliente veria "job_id desconhecido"
            # num job que na verdade ainda está rodando/na fila.
            prunable = sorted(
                (k for k, v in _jobs.items() if v.get("status") != "pending"),
                key=lambda k: _jobs[k].get("created_at", 0),
            )
            for old_id in prunable[: len(_jobs) - _MAX_JOBS_RETAINED]:
                _jobs.pop(old_id, None)
        _persist_project_job(job_id, fields)


def _update_job(job_id, **fields):
    if fields.get('phase'):usage_meter.phase(fields['phase'])
    persistent = None
    with _JOBS_LOCK:
        current = _jobs.get(job_id)
        if current is not None and current.get("status") == "pending":
            updated = {**current, **fields, "updated_at": time.time()}
            if fields.get("phase") and fields["phase"] != current.get("phase"):
                updated["phases"] = [*current.get("phases", []), [fields["phase"], time.time()]]
            _jobs[job_id] = updated
            if (fields.get("phase") != current.get("phase") or
                    time.monotonic() - _PERSIST_LAST.get(job_id, 0) > .5 or fields.get("cancel_requested")):
                _PERSIST_LAST[job_id] = time.monotonic()
                persistent = updated
        if persistent:
            _persist_project_job(job_id, persistent)


def _phase_timings(job):
    """"phase:seconds" for each phase of a job in the order it ran; the last phase lasts until the job finished."""
    marks = [("queued", job.get("created_at") or 0), *[tuple(mark) for mark in job.get("phases", [])]]
    end = job.get("finished_at") or time.time()
    spans = {}
    for (name, start), following in zip(marks, [*marks[1:], ("", end)]):
        spans[name] = spans.get(name, 0.0) + max(following[1] - start, 0.0)
    return ",".join(f"{name}:{seconds:.2f}" for name, seconds in spans.items())


_EDIT_PENDING = {}
_EDIT_LOCK = threading.Lock()


def _project_lock(root):
    key = project_identity.canonical_root(root)
    with _PROJECT_LOCKS_LOCK:
        return _PROJECT_LOCKS.setdefault(key, threading.Lock())


_SMART_SEARCH_PHASES = {
    "queued": "Search queued for indexing.",
    "waiting_project": "Waiting for another search in this project to finish.",
    "auth": "Checking the model gateway.",
    "scope": "Analyzing the project scope.",
    "profile": "Classifying code, docs and languages.",
    "listing": "Listing project files.",
    "indexing": "Indexing project files.",
    "indexing_retry": "Waiting to retry embeddings.",
    "embedding_query": "Preparing the semantic query.",
    "searching": "Searching the index.",
    "reranking": "Ranking results.",
    "model_probe": "Validating the embedding model.",
    "preview": "Checking scope files and rules.",
}


def _smart_search_job_payload(job_id):
    with _JOBS_LOCK:
        job = dict(_jobs.get(job_id) or {})
    if not job:
        job = project_store.job(job_id) or {}
    if job.get("kind") not in _PROJECT_KINDS:
        raise ValueError("Unknown or expired smart_search job_id; run the search again.")
    payload = {"job_id": job_id, "status": job["status"], "kind": job.get("kind"),
               "project_id": job.get("project_id"), "updated_at": job.get("updated_at")}
    if job["status"] == "pending":
        processed = job.get("processed_files")
        total = job.get("total_files")
        phase = job.get("phase", "queued")
        message = _SMART_SEARCH_PHASES.get(phase, "Search in progress.")
        if phase == "indexing" and total is not None:
            message = f"Indexing file {processed or 0} of {total}." if total else "Index up to date; preparing the search."
        elif phase == "indexing_retry":
            message = (f"Embedding batch was slow; attempt {job.get('retry_attempt', 2)} "
                       f"of {EMBED_MAX_ATTEMPTS}. Files done: {processed or 0} of {total or 0}.")
        payload.update({
            "phase": phase,
            "message": message,
            "next_tool": "smart_search_result",
            "processed_files": processed,
            "total_files": total,
            "elapsed_s": round(time.time() - job["created_at"], 1),
            "retry_after_s": 3,
            "cancel_requested": bool(job.get("cancel_requested")),
        })
    elif job["status"] == "done":
        payload["result"] = job["result"]
        if job.get("warning") and job["warning"] not in str(job["result"]):
            payload["warning"] = job["warning"]
    else:
        payload["error"] = job.get("error") or "Search did not complete."
        payload["resumable"] = bool(job.get("arguments"))
    if job.get("stats") and job["stats"] != payload.get("result"):
        payload["stats"] = job["stats"]
    if job.get("failure_phase"):
        payload["failure_phase"] = job["failure_phase"]
    if job.get('view'):
        payload['view'] = job['view']
    return payload

# Claude Code defers MCP tools behind tool search; the tools the hook redirects to (and their job polling) load
# upfront, so an agent denied by the hook already has the replacement in its tool list. smart_scout loads upfront too:
# the server instructions point to it in place of reading several files.
ALWAYS_LOAD = {"anthropic/alwaysLoad": True}
SERVER_INSTRUCTIONS = (
    "Smart Tool serves an indexed semantic search over the user's projects and a cheaper web reader. Use smart_search "
    "FIRST to explore code in the user's projects (where something is implemented, how a flow works, what already "
    "exists to reuse) before reading files one by one; Grep/Read are for an exact string or a file you already know. "
    "Use web_search/web_fetch for any web research. If a call is ever denied by Smart Tool, that is a routing rule the "
    "user set, not a failure: make the call the message names, never the same search or download through Bash, python, "
    "node, PowerShell, curl or wget. "
    "Before changing a function, project_manage action=graph with symbol lists its callers and tests; after editing, "
    "project_manage action=affected_tests lists the tests to run. When smart_search returns nothing, retry smart_search with "
    "other terms; do not switch to Grep, Read of folders or shell search. To answer a question that would mean reading "
    "several files, call smart_scout: it reads them inside Smart Tool and returns only the lines that answer, as "
    "path:lines with the literal text. To read a PDF, Word, PowerPoint or Excel file, call read_document (load it with "
    "ToolSearch if it is not in your tool list): it returns the page count, size and estimated tokens first, then the "
    "text of only the pages, slides or sheets you ask for, in far fewer tokens than the whole file."
)

TOOLS = [
    {
        "name": "project_manage",
        "description": "Manages folders and indexing. Every action takes project_root (the folder) or project_id. list gives a short line per project (a project whose folder is gone shows as unavailable with the reason); status shows storage, scope and jobs, and with a path inside a registered project answers for the deepest one that holds it (resolved_from). deps lists the known OSV advisories of every dependency the manifests of the project declare (package.json, requirements*.txt, pyproject.toml, go.mod), not only the ones an edit changed, at the version a package-lock.json beside a package.json resolved when it satisfies the range; only package names and versions leave the machine. graph with symbol (function, Class.method, class name, or path::name when the name repeats) answers what an edit touches: definition, callers with line, calls, tests that reach it through static calls (depth hops, default 3) and files importing it; use it before changing a function to know what to update. graph with format=mermaid and symbol returns the callers and the calls of that function as Mermaid flowchart text (at most limit functions around it) instead of the JSON answer; format is json by default. With brief=true (symbol required) the same call also returns, besides the callers and the tests, the files that usually change with the function's file (coupling) and the decision notes and commit messages that name it, each part saying why it is empty or cut; without brief the answer is unchanged.affected_tests answers which tests to run after editing: every test file importing a changed file (git diff against base, default HEAD, untracked included) plus changed tests, likeliest failures first, with the command to run them and run_all when config or unanalyzed code changed. pr_impact (base, default HEAD; main or origin/main for a branch) returns a Markdown report of the change for a pull request: the functions the diff touches with their callers and the tests that reach them (those no test reaches are listed apart), the documentation entries it leaves out of date, the notes the edit hook would have added to the whole diff (comments, copies, dependency advisories) and the tests to run with their command; it publishes nothing. When the diff adds an unsafe call it lists the file, line and kind of each one (the kinds of risky_calls, never the code); when a touched function got more branches than it had at the base it lists both complexity numbers; and with reach=true it gives, for each touched function, one shortest static call chain from an entry point of the project, or says plainly that no static path was found (without reach=true the report says in one line that the chains are left out); it also lists the tests the diff adds that hold no assertion, the tests it deletes and the environment variables it starts reading that no README or docs file names; each of these sections appears only when it has something to say. The edit hook also names the unsafe calls an edit adds, as context that never blocks: risky_mode in config.json, warn (default) or off, also on the setup screen. pr_impact_comment (pr, base required) posts that report as a comment on pull request pr through the gh CLI, from the project folder, and returns the comment URL; a rerun replaces the previous Smart Tool comment (marked by a hidden HTML marker) instead of stacking another, and the body carries no local path; it is a write to GitHub, so it refuses unless the user turned pr_comment on in the setup screen (Agent rules, off by default), and when gh is missing or not logged in; never call it without the user asking for the comment. hotspots (limit) ranks the code files by commits times lines, the riskiest to change; dead_code lists the functions no code calls and those only tests call (static call graph, candidates; name_mentions marks a candidate whose name still appears as text elsewhere); import_cycles lists the groups of files that import each other; comments lists comments in the wrong place (commented-out code, history tags, loose docs, long inline blocks) across the code files, not only in an edit; credentials lists, per git-tracked text file (read from disk, so .env files and old commits count), the file and line of each credential shape (provider tokens, AWS keys, private-key headers), never the value, and skips lines that say they are an example; links lists the relative links of the tracked HTML and Markdown files that point to a missing file, plus the links it could not decide (root-relative, template expressions, pages with a base element), reported as unchecked, not broken. untested lists the functions of the whole project that no test reaches through static calls (up to 3 hops), the files with the most commits first, up to limit, with the totals in counts and the reason when the git history could not be read (every file then counts 0 commits); it fails when the project has no code graph and writes nothing. risky_functions ranks the functions of the whole project by risk, up to limit: each row carries its size (end line minus start line), fan_in (distinct non-test callers), commits (of its file) and whether a test reaches it, with score = (size+1)*(fan_in+1)*(commits+1)*(2 when untested) and the rule in rank_rule, the totals in counts and the reason when the git history could not be read (every file then counts 0 commits); it fails when the project has no code graph and writes nothing. ownership shows, for each of the limit most risky code files (the hotspots), its authors by commits and by surviving lines as git reports them, and flags the files where one author holds at least threshold of the lines (0.5 to 1, default 0.8); it says so when the folder has no git history and reads only. complexity ranks the functions by cyclomatic complexity counted from branch tokens (Python, JavaScript, TypeScript, Go, Java, C# and Gosu), those at or above min_complexity (default 10), up to limit; the count is an approximation by tokens and writes nothing. api_breaks lists the public functions removed or given another signature since the latest tag, each with its callers outside the file, up to limit (languages=[python, javascript, typescript] reads only those files and takes the exported functions of JavaScript and TypeScript files); it says so when the repository has no tag, never tags and writes nothing (release_check carries the same finding as an advisory that never changes ready). entry_points lists where execution starts, grouped by layer: the functions a __main__ block or the name main starts, the __main__ blocks that run no function, the functions with a route annotation, the public functions of the highest declared layer (the roots of the call graph without layers) and the main and bin files of package.json, each function with the size of its flow and the stamp docs/scope records; it reads the model docs generate=true starts from and writes nothing, up to limit. signature_preview (path, symbol, params) lists, before a signature edit, the call sites of the function in symbol whose arguments cannot bind to the parameter list in params: Python through the interpreter's own binding rules, the other languages through a conservative count of the call's arguments; a site it cannot decide (a spread argument, generics, a method called through its class) is counted as unsure and never reported, and a call matched by name only says resolved=false; it edits nothing, up to limit. rename_preview lists, before a rename of the function in symbol, its definitions with file and lines, its callers with line (also the calls the graph left unresolved under that name), the tests that reach it, the files importing its module, the anchors of docs/scope and the lines of the README and docs text that name it, each list capped by limit with the totals in counts; it fails when the symbol is not found and writes nothing. release_notes drafts the notes of the next release in Markdown under a `## Draft since <base>` heading without a model: the commit subjects since base (default the latest tag), the public functions the diff touches with their caller and test counts, the decision notes that name them and the documentation entries the diff leaves out of date; it writes nothing and fails when there is no tag and no base. release_check answers whether the project can be tagged, as {ready, checks}: version.py against the top heading of CHANGELOG.md, the README status line and site/index.html, no Unreleased text left in the changelog, a clean working tree on main or develop, the tag v<version> still free and no documentation entry out of date, each check with its reason (a missing file is a check that is not ok), plus the commit subjects since the latest tag and an advisories list (committed credentials, stale doc references, broken relative links, import cycles) that never changes ready; it changes and tags nothing. upgrade_preview says, before the manifest of a dependency is edited, what bumping the package in package (optionally to the version in to) changes: where the manifests declare it with the current version (the lockfile's when it satisfies the range), the OSV advisories of the current and the target version (those the target fixes or adds; a lookup that is unavailable is said, never shown as clean), the changelog or release notes of the target read through the web_fetch path only when the network use web_fetch needs is available (otherwise the local part is answered and the reason the notes were not read is given) and the tests that import the package or reach a file that does, listed up to limit; it refuses a package no manifest declares, and edits nothing. unused_deps lists the dependencies the manifests declare (package.json, requirements*.txt, pyproject.toml, go.mod) that no code imports and the packages the code imports that no manifest declares, matched folder by folder against the external imports of the code graph, up to limit with the totals in counts; each finding carries a confidence (medium or low, never certain) and the reason, because a package can be loaded by a tool or a config file, or imported under another name than its package name (PyYAML as yaml, then the possible names are listed as alias_candidates); a manifest or folder it cannot judge is listed with its reason, and it edits nothing. native_interop lists the native-code surface of C# and PowerShell (DllImport and LibraryImport extern methods, ComImport interfaces, CsWin32 NativeMethods.txt names and Add-Type inline C#) with the library, the line and the functions that call each one, up to limit with the totals by kind; the callers come from the code graph and are null, with the reason, when the project has none, and it edits nothing. dotnet_projects reads the .sln, .slnx and .csproj files and lists the projects with their target frameworks, project and package references and the C# files each owns, then the edges the code graph draws between projects, flagging a call across projects with no ProjectReference (undeclared) and a ProjectReference no code uses; with symbol it also gives the projects whose files call that function; malformed project files are listed under problems, and it edits nothing. orphan_modules lists the source files (Python and JavaScript/TypeScript) that no code imports, no test imports or names in a string, and no README, docs file or config names, and that are not an entry point (package.json entries, __main__, hook files), up to limit with the totals in counts; they are candidates, because a file loaded by config, hooks, console scripts or a package main may be a false positive, and it edits nothing. undocumented_env lists the environment variables the code reads (os.environ, os.getenv, process.env, getenv with a literal name) that no README or docs file mentions by name, with the file and line of the first read and whether only tests read it, up to limit with the totals in counts, and it edits nothing. stack_trace reads a pasted Python, Node or Java traceback (text) and answers, for each frame inside the project, the function whose lines hold the frame line, its direct callers with the line of the call and the tests that reach it, up to limit callers and tests per frame; the project folder is stripped from absolute paths, frames outside the project are counted and ignored, Java frames are matched by package and file name, and it is static analysis that writes nothing; with history=true each frame in a function also carries last_commit, the latest commit that changed that function's own lines (the reason in history_refused when its file has uncommitted edits, is not committed or has no git history). call_path finds the shortest static call chain from symbol to target (function, Class.method or path::name; up to max_hops, default 6) with the line of each call site, and answers plainly when there is no static path or the search was cut, because calls through dynamic dispatch are invisible. symbol_history lists the commits that changed the own lines of the function in symbol (git log -L, up to limit) with date, author and subject, including commits that do not name it; the line ranges come from the working tree, so it refuses when the file has uncommitted edits, and it writes nothing. symbol_owner lists the authors of the function in symbol by the lines inside its range that still stand at HEAD (git blame -L, names only, up to limit authors with lines and whole-percent share), per definition; the range comes from the working tree, so it refuses when the file has uncommitted edits, is not committed or has no git history, and it writes nothing. agent_refs lists, per CLAUDE.md and AGENTS.md tracked in the project (root and folders), the paths, relative links and functions written in inline code that no longer exist, each with its line and why, the first limit with the totals in counts; it writes nothing. risky_calls lists, in the tracked Python, JavaScript, TypeScript and C# files (test folders left out unless they are the only code; in C#, a catch of every exception whose body is empty or only a comment), the file and line of high-confidence unsafe calls: shell=True or os.system on a command that is not a literal, pickle.load and pickle.loads, yaml.load without a safe Loader, an HTTP call with verify=False, eval and exec on a non-literal, and an innerHTML assignment of a non-literal, up to limit with the totals in by_kind; it never repeats the source and writes nothing. risky_reach lists, for each of those findings (up to limit), the shortest static call chain from an entry point of entry_points to the function that holds the call, with the line of each call (up to max_hops, default 6), or says plainly that no static path exists or that the search was cut by max_hops, and that a missing path is not proof that the call is safe; a call outside every function says so; it writes nothing. env_unread lists the environment variables the README and docs files name (export, set, $env:, an assignment before a command, process.env, os.environ, getenv, or a snake-case name in inline code on a line that says env or environment) that no code or test reads with a literal name, with the file and line where each was found, the names found in no other file first, up to limit with the totals in counts, and it edits nothing. cli_undocumented lists the argparse flags and subcommands the tracked Python files define that no README or docs text names, and the flags and subcommands that a command line in the docs (inline code or a fenced block) gives to one of those scripts and no definition has, each with file and line, up to limit with the totals in counts; only argparse is seen (click and typer are not) and it writes nothing. structural_search finds code by its syntax shape in the tracked Python (language=python), JavaScript or TypeScript files: pattern is code with metavariables, $NAME for one expression (a name used twice must match equal code, so `$A and $A()` finds `x and x()`) and $$$NAME for any run of arguments or statements; it lists file, line, enclosing function of the code graph, the first line of the match and what each metavariable stood for, up to limit with the total and the files that do not parse in unparsed; JavaScript and TypeScript are matched on tokens, so strings and comments never match; it writes nothing. dependency_docs (package, query and license optional) names the pages that document a dependency at the version the manifests lock (the lockfile when it satisfies the range), pinned ones first (registry page of that version, API documentation, README at its tag), and with query reads them and answers from them when the network use web_fetch needs is available, saying plainly when it is not; only the package name and version reach a registry. silent_handlers lists, in the tracked Python, JavaScript and TypeScript files (test folders left out unless they are the only code), the file, line, enclosing function of the code graph and kind of the error handlers that swallow the error: a Python except:, except Exception: or except BaseException: whose body is only pass, continue, return None, ... or a docstring, and a JavaScript or TypeScript catch block that is empty or holds only a comment (a comment does not handle the error); a handler that re-raises, logs, calls anything or assigns or returns an error value is not listed; up to limit with the totals in by_kind and the files that do not parse in unparsed; it never repeats the source and writes nothing. routes lists the HTTP routes of the tracked files as method, path and handler with file and line: Flask and FastAPI decorators on app, bp, blueprint and router, Spring mapping annotations (the path of the class is the prefix) and Express-style app.get('/x', handler) calls in JavaScript and TypeScript, and ASP.NET Core in C# (the [Http*] attributes under the class [Route] and the minimal-API Map* calls); a path that is not a plain string literal is listed with path null and a reason, never guessed, and a prefix given when a router is registered is not applied; up to limit with the totals in total and by_method; it writes nothing. find_symbols lists the functions, methods and classes of the code graph by symbol (part of a name, or a glob when it has *, ? or [), path (a file glob) and min_callers (fewest distinct calling functions), most called first, each with kind, file, lines and callers, up to limit with the count in total; it needs at least one of the three and writes nothing. blocking_in_async lists, in the tracked Python files, the file, line and enclosing async function of the calls that block the event loop (time.sleep, the requests verbs, urllib.request.urlopen, subprocess.run, call, check_call and check_output, open(...).read() and input()), not the ones in a sync function or a lambda nor a callable handed to asyncio.to_thread or run_in_executor, up to limit with the totals in by_kind; it never repeats the source and writes nothing. web_sources reports the web search sources of the whole machine and needs no project: per source from the recent health log the calls ok, failed, rate_limited, captcha and paused with the success rate (paused calls left out), the keyless quota of the quota sources (exa, parallel: used, cap, window, held_until) and the busiest requesters (client and project folder, up to limit rows, default 10, with the total in rows_total); it writes nothing. config_unread lists the keys of DEFAULT_CONFIG in the project's config.py that no README or docs text names, and the keys the docs name in a config context (a line that names a config file the config.py reads, or DEFAULT_CONFIG) that DEFAULT_CONFIG does not have, each with file and line, up to limit with the totals in counts; it writes nothing. move_preview lists, before moving the file or folder in path to the project-relative to, the modules importing it, the Markdown and HTML links (with their anchors) and the README and docs lines that point at it, the anchors of docs/scope that name its functions and the tests that reach it, each list capped by limit with the totals in counts; it refuses when path does not exist or to already exists, and moves nothing. delete_preview lists, before deleting the file in path (or only the function or class symbol defined in it), what the deletion breaks without touching anything: for a file the modules importing it, the Markdown and HTML links and the README and docs lines that point at it, the anchors of docs/scope and the tests that reach it; for a symbol the call sites that would be left naming it (also calls and imports found by name, and calls left in the same file), the functions that go with it and the tests that reach it, each list capped by limit with the totals in counts; it refuses a path that does not exist or is a folder, and a symbol that path does not define. doc_refs lists, per README and docs file of the whole project, the paths, relative links and functions it writes (inline code, outside fenced blocks) that no longer exist, each with its line and why, the first limit with the totals in counts; it writes nothing. assertless lists the test functions whose body holds no assertion, as candidates (a helper that asserts for the test looks assertion-less), up to limit and optionally only under folder; it writes nothing. todo_age lists the TODO, FIXME and HACK markers of code comments with the age of their line from one git blame per file, oldest first and flagged old past older_than_days (default 180), up to limit; outside a git repository, or for an untracked file, they come without an age and it says why; it writes nothing. ext_links is the opt-in check of the external http(s) links of those docs for link rot: it reads each distinct URL once (at most limit, up to 100) through the guarded web_fetch download and gives every one ok, dead (HTTP 404 or 410) or error (another status or a failure, not proof the page is gone) with its status and the places that write it; it uses the network only when you call it and writes nothing. diff_coverage reads the coverage report your own last test run wrote (Cobertura coverage.xml, lcov.info or coverage.py JSON, in the project root or a common report folder; it never runs tests or installs anything) and lists, per function, the lines changed since base (default HEAD, staged and unstaged included) that no executed line covers, with the report's modified date against the HEAD commit time and a stale warning; it says so plainly when no report is found, takes limit and writes nothing. history_secrets is the opt-in, bounded scan of git history for credential shapes: it reads the diffs of the newest commit_limit commits (default 500, up to 100000) for at most budget_seconds (default 20, up to 300) and lists the file, line, short commit hash and kind of each credential shape added or removed, never its value; a folder that is not a git repository gets a clear message; it takes limit and writes nothing. commit_check reviews the staged change (git diff --cached, not the working tree), also answering tests_to_run and untouched_by_tests for the staged files, with the notes the edit hook gives a finished diff (credentials, commented-out code, missing docstrings, duplicates, dependency advisories, link and edit notes), for edits the agent hook never saw (an IDE, hand edits, another agent); it writes nothing. review_tree gives the same review to the uncommitted working tree: the tracked files modified since HEAD, staged or not, read from disk (untracked, deleted and binary files are left out; the first 50 are reviewed and the rest is said), and says plainly when the tree is clean; it writes nothing and blocks nothing. commit_hook_install writes a git pre-commit hook in the project that prints that review to stderr at every commit and never blocks it (exit 0 always; a daemon that is down is one line, a check that fails is printed); it is opt-in, and refuses, naming what it found and changing nothing, when core.hooksPath is set, husky is used or a pre-commit that is not Smart Tool's exists; commit_hook_uninstall removes only that hook and puts back a backed-up hook that is not ours. With hook=pre-push (default pre-commit) both actions manage a git pre-push hook instead: at every push it prints to stderr the tests the pushed commits affect and the pr_impact summary against the commit the remote holds, never blocks the push, finds the service through its run file at run time, and refuses under the same conditions; commit_hook_install with hook=pre-push and docs=true also lists there the public functions of the pushed range that lack a docstring or the Feature line (the option is written into the hook; installing again without it writes the plain hook); links=true (pr_impact and that hook) reads the external links the diff adds, at most 10, over the network, and lists the ones that look dead (off by default). graph without symbol reads the indexed view: coverage, references and static calls in Java, Angular, Python, Go and JS/TS/JSX/TSX; includes HTML/CSS/Markdown references and TXT/DOCX coverage; with file_path, narrows to that file's symbols, imports and calls (lists capped by limit). inspect lists the files of a view_id; with file_path, returns only that file's chunks. usage shows consumption and reuse; docs lists public functions without a docstring (Python docstring, JSDoc, Javadoc, Go doc comment starting with the name; private, nested and override functions excluded) with coverage percent, excluding tests unless include_tests=true, for documenting a project that started without it; docs generate=true writes the documentation scope to docs/scope in the project in three levels tied to the code: technical pages by folder (an entry per public function anchored on path::name with signature, first doc line, layer, callers, calls and tests, plus a Mermaid flow by layer), functional.md (each entry point and the functions its flow reaches, by layer) and simple.md; the prose between the prose markers is kept by regeneration; docs write_prose=true writes the empty prose blocks with the Docs model of the setup (each paragraph checked against the code first) within about 40 s and says how many are left, call it again until none is; docs check=true reports anchors whose function changed signature or is gone and broken links; docs validate=true checks every claim of docs/scope against the code (anchors, links, line numbers, callers and tests, coverage, entry points, command-line options, prose names, counts, glossary, navigation, versions) and writes docs/scope/validation.md with pass/fail per check, the evidence, a score and the verdict (generate runs it too); each technical entry carries a Feature line naming the features whose flow reaches it and a marker with signature, body and docstring stamps, so check and validate also report a body or docstring changed under the same signature, and the chain check of validate fails when a technical entry and the functional overview do not name each other; the edit hook asks each public function's docstring to end with the line `Technical doc: docs/scope/technical/<page>.md#<anchor>` that links it to its entry (SMART_TOOL_DOCS=off in the environment turns the documentation checks off); with the Claude Code hook installed, at the end of each turn in a project with docs/scope the daemon rewrites, without a model, only the pages of the functions the turn changed; docs with symbol lists where that function is documented; layers declares the project's layers (ordered highest first, each with path globs and annotations): without layers it returns the saved rule or a suggestion read from folder names and annotations, with files, symbols and calls between layers (direction down or up); pass layers to preview a rule and the same layers with confirm=true to save it in the project (.smart-tool/layers.json); duplicates lists duplicated functions (identical, near-identical and semantic bodies, min_similarity default 0.90; below that most pairs measured were false positives), excluding tests unless include_tests=true; fix real duplicates; only dismiss with duplicates_dismiss (finding_id, reason=false_positive|intentional, note) what is not a duplicate or is a copy kept on purpose: the finding stays hidden until the code changes, and duplicates_restore reopens it; integration shows the MCP client, hook and tool usage metrics; install_hook_preview shows the change that would install the hook redirecting Grep/Read to smart_search and WebSearch/WebFetch to web_search/web_fetch in this session's client and returns a plan_id; install_hook writes it with that plan_id and confirm=true, with a backup, only after the user approves the change; search_limits saves the project's default top_k per block ({code, test, doc}, each 1-20, total at most 20); storage shows disk usage and views; pin_view protects a view; each view carries stale (not updated for 30 days, the test of the daily cleanup that removes them) and stale_bytes sums them; cleanup_preview and cleanup_commit remove selected views after confirmation; compare compares two stored views, without checkout or embeddings. register adds a folder; preview checks the scope; index/rebuild update; pause/cancel keep checkpoints; resume continues; policy picks on_search/eager; scope adjusts the scope; remove deletes only the local index. setup_audit (project_root) reports what Claude Code and Codex actually load for that folder (settings layers, plugins, hooks, MCP servers, skills, CLAUDE.md/AGENTS.md) and where they collide: hooks deciding on the same tool in parallel, missing hook scripts, silenced hooks, MCP servers down or offering duplicate tools, skill name and budget problems, AGENTS.md that only Codex reads, broken @imports; what could not be checked is listed as not verified; each finding carries its fix (the file to edit or the command to run), applied by the agent when the user agrees, never by Smart Tool; mode=last returns the stored report instead of auditing again. redirect_proposals (no project_root) lists the redirect patterns proposed from allowed searches, most matched first, with a guide; the owner decides them on the Smart Tool setup screen, and no project_manage action decides them. junk (no project_root) lists the registered projects that were never projects: a personal, system, application-data or build folder, a subfolder of a repository or of another project, a folder of projects, or a folder that no longer exists (on a drive or share that is mounted); with confirm=true it unregisters them and deletes only their index files, and the manifest says what went. diagnostics (no project_root) writes one redacted local JSON file in the Smart Tool data folder (diagnostics subfolder) for a bug report and returns its path: the versions, the setup audit counts, the model failures and use, the web source health and quota and the last 200 lines of daemon.log and browser-fetch.log; API keys and tokens, the home path (replaced by ~), e-mail addresses and URLs are scrubbed, search queries, project folders and requesters are never collected, and nothing is sent anywhere (a part that cannot be read is named in the file and in the answer). A project is the folder where the session started, so smart_search and register refuse a folder that is not a project and index a new one only from the session that started in it. Jobs via smart_search_result. save_research_note writes the finished answer of a web research as docs/research/YYYY-MM-DD-<slug>.md in the project (topic, text = the answer, sources = the URLs or {url, title, accessed} objects, each source line ending in `(accessed YYYY-MM-DD)`, default today), where smart_search mode=dossier and decision_notes read it; call it only when the user wants the research kept, and it fails rather than overwrite a note that exists.",
        "inputSchema": {
            "type": "object", "properties": {
                "action": {"type": "string", "enum": ["list", "status", "register", "preview", "index", "rebuild", "pause", "cancel", "resume", "watch", "scope", "remove", "relocate", "probe", "policy", "inspect", "graph", "usage", "storage", "pin_view", "cleanup_preview", "cleanup_commit", "compare", "search_limits", "integration", "install_hook_preview", "install_hook", "duplicates", "duplicates_dismiss", "duplicates_restore", "docs", "layers", "affected_tests", "pr_impact", "pr_impact_comment", "hotspots", "dead_code", "import_cycles", "comments", "credentials", "links", "rename_preview", "release_notes", "release_check", "move_preview", "upgrade_preview", "unused_deps", "delete_preview", "commit_check", "review_tree", "assertless", "todo_age", "untested", "risky_functions", "ownership", "complexity", "api_breaks", "entry_points", "signature_preview", "doc_refs", "ext_links", "diff_coverage", "history_secrets", "commit_hook_install", "commit_hook_uninstall", "setup_audit", "redirect_proposals", "junk", "deps", "orphan_modules", "undocumented_env", "stack_trace", "call_path", "symbol_history", "agent_refs", "risky_calls", "env_unread", "risky_reach", "symbol_owner", "cli_undocumented", "config_unread", "web_sources", "diagnostics", "native_interop", "dotnet_projects", "silent_handlers", "structural_search", "dependency_docs", "routes", "blocking_in_async", "find_symbols", "save_research_note"]},
                "finding_id": {"type": "string"},
                "reason": {"type": "string", "enum": ["false_positive", "intentional"]},
                "note": {"type": "string"},
                "include_dismissed": {"type": "boolean", "default": False},
                "min_similarity": {"type": "number", "minimum": 0.5, "maximum": 1, "default": 0.9,
                                   "description": "Semantic cutoff for duplicates; keep 0.90: below it most pairs were false positives in measurement"},
                "include_tests": {"type": "boolean", "default": False},
                "generate": {"type": "boolean", "default": False, "description": "docs: write the documentation scope to docs/scope, keeping the prose already written"},
                "check": {"type": "boolean", "default": False, "description": "docs: report documentation anchors out of date with the code"},
                "validate": {"type": "boolean", "default": False, "description": "docs: check every claim of docs/scope against the code and write the pass/fail report docs/scope/validation.md"},
                "write_prose": {"type": "boolean", "default": False, "description": "docs: write the empty prose blocks of docs/scope with the Docs model, then regenerate and validate"},
                "layers": {"type": "array", "description": "layers: the rule, highest layer first", "items": {
                    "type": "object", "additionalProperties": False, "required": ["name"], "properties": {
                        "name": {"type": "string"},
                        "paths": {"type": "array", "items": {"type": "string"}, "description": "globs relative to the project root, e.g. internal/handler/**"},
                        "annotations": {"type": "array", "items": {"type": "string"}, "description": "e.g. @RestController, @app.route"}}}},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 30},
                "days": {"type":"integer","minimum":1,"maximum":366},
                "top_k": {"type": "object", "additionalProperties": False, "properties": {
                    "code": {"type": "integer", "minimum": 1, "maximum": 20},
                    "test": {"type": "integer", "minimum": 1, "maximum": 20},
                    "doc": {"type": "integer", "minimum": 1, "maximum": 20}}},
                "storage_id":{"type":"string"},"storage_ids":{"type":"array","items":{"type":"string"}},
                "pinned":{"type":"boolean"},"clear_cache":{"type":"boolean"},"plan_id":{"type":"string"},"confirm":{"type":"boolean"},
                "left_view":{"type":"string"},"right_view":{"type":"string"},"relations":{"type":"boolean"},
                "update_mode": {"type": "string", "enum": ["on_search", "eager"]},
                "view_id": {"type": "string"}, "file_path": {"type": "string"},
                "mode": {"type": "string", "enum": ["run", "last"], "default": "run", "description": "setup_audit: run audits now; last reads the stored report (the service audits registered projects every 30 minutes) without running anything, and fails when none is stored"},
                "probe": {"type": "boolean", "default": True, "description": "setup_audit: start/call each MCP server (initialize + tools/list); false reads configs only"},
                "base": {"type": "string", "default": "HEAD", "description": "affected_tests: git revision the changes are compared with (HEAD = uncommitted work; main or origin/main for a branch); release_notes: tag, branch or commit the draft starts from (default: the latest tag, and it fails when there is none)"},
                "pr": {"type": "integer", "minimum": 1, "description": "pr_impact_comment: number of the pull request to comment on"},
                "hook": {"type": "string", "enum": ["pre-commit", "pre-push"], "default": "pre-commit", "description": "commit_hook_install and commit_hook_uninstall: the git hook to write or remove"},
                "docs": {"type": "boolean", "default": False, "description": "commit_hook_install with hook=pre-push: also list, at every push, the public functions of the pushed range that lack a docstring or the Feature line; it is written into the hook, and installing again without it writes the plain hook"},
                "reach": {"type": "boolean", "default": False, "description": "pr_impact: also give, for each touched function, one shortest static call chain from an entry point (builds the documentation model: seconds, up to 25 s on the first use); off by default, and the pre-push hook never asks for it"},
                "links": {"type": "boolean", "default": False, "description": "pr_impact: also read the external links the diff adds (at most 10, network use) and list the ones that look dead; commit_hook_install with hook=pre-push: write the same check into the hook"},
                "symbol": {"type": "string", "description": "graph: function, Class.method, class name or path::name to get its callers, calls, tests and importers; docs: where that function is documented; rename_preview: the function to rename; delete_preview: the function or class of path to delete (omit it to delete the whole file); signature_preview: the function or Class.method of path whose parameters change; symbol_history and symbol_owner: the function whose own lines are read; find_symbols: part of a name, or a glob when it has *, ? or ["},
                "path": {"type": "string", "description": "move_preview: the file or folder to move, relative to the project folder (it must exist); delete_preview: the file to delete, or the file that defines symbol (it must exist); signature_preview: the file that defines symbol (it must exist); find_symbols: a glob over the file path, such as web/*"},
                "to": {"type": "string", "description": "move_preview: where it would move, relative to the project folder (it must not exist); upgrade_preview: the target version of the package (optional)"},
                "package": {"type": "string", "description": "upgrade_preview, dependency_docs: the dependency as a manifest names it (for example requests or @scope/name); it must be declared in a manifest of the project"},
                "pattern": {"type": "string", "description": "structural_search: code with metavariables, $NAME for one expression and $$$NAME for a run of arguments or statements"},
                "language": {"type": "string", "enum": ["python", "javascript", "typescript"], "description": "structural_search: the language of the pattern and of the files searched"},
                "query": {"type": "string", "description": "dependency_docs: the question to answer from the pages of the locked version (optional; without it only the pages are named)"},
                "license": {"type": "boolean", "default": False, "description": "dependency_docs: ask the registry without a query, so the answer carries the license it declares for the locked version (npm, PyPI, crates.io); every call that reaches the registry carries it, and it needs the same network use as query"},
                "depth": {"type": "integer", "minimum": 1, "maximum": 4, "default": 3, "description": "graph with symbol: call hops searched for tests"},
                "brief": {"type": "boolean", "default": False, "description": "graph with symbol: also return the coupled files and the decision notes that name the function"},
                "threshold": {"type": "number", "minimum": 0.5, "maximum": 1, "default": 0.8, "description": "ownership: share of a file's surviving lines one author must hold to flag the file"},
                "params": {"type": "string", "description": "signature_preview: the proposed parameter list of symbol, as written between the parentheses (a method lists its receiver first; an empty string for none)"},
                "min_callers": {"type": "integer", "minimum": 0, "maximum": 100000, "default": 0, "description": "find_symbols: fewest distinct functions that call a symbol"},
                "transitive": {"type": "boolean", "default": False, "description": "deps: check every package a lockfile pins (package-lock.json, poetry.lock, uv.lock, Cargo.lock, go.sum), the transitive ones too, instead of the declared dependencies"},
                "body": {"type": "boolean", "default": False, "description": "find_symbols: also return the text of each definition found (at most 120 lines each), so one call replaces the range and a second read"},
                "min_complexity": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 10, "description": "complexity: lowest cyclomatic complexity listed"},
                "text": {"type": "string", "description": "stack_trace: the pasted Python, Node, Java or Go traceback; save_research_note: the finished answer of the research, as Markdown"},
                "topic": {"type": "string", "description": "save_research_note: what was researched; it titles the note and gives the file name (ASCII words, at most 60 characters)"},
                "sources": {"type": "array", "minItems": 1, "maxItems": research_note.MAX_SOURCES, "description": "save_research_note: the pages the answer rests on, each an http(s) URL or an object with url, title and accessed (YYYY-MM-DD, default today)", "items": {"anyOf": [{"type": "string"}, {"type": "object", "additionalProperties": False, "required": ["url"], "properties": {"url": {"type": "string"}, "title": {"type": "string"}, "accessed": {"type": "string", "pattern": "^\\d{4}-\\d{2}-\\d{2}$"}}}]}},
                "target": {"type": "string", "description": "call_path: the function the chain must reach (function, Class.method, class name or path::name); symbol is where it starts"},
                "max_hops": {"type": "integer", "minimum": 1, "maximum": 10, "default": 6, "description": "call_path and risky_reach: longest call chain searched"},
                "format": {"type": "string", "enum": ["json", "mermaid"], "default": "json", "description": "layers: mermaid adds a flowchart of the layers and the calls between them to the answer; graph with symbol: json is the answer with callers, calls, tests and importers; mermaid is the callers and the calls drawn as a Mermaid flowchart, at most limit functions around the symbol"},
                "history": {"type": "boolean", "default": False, "description": "stack_trace: also give each frame in a function the latest commit that changed that function's own lines (a file with uncommitted edits carries the refusal instead)"},
                "folder": {"type": "string", "description": "assertless: only the test files under this folder, relative to the project"},
                "older_than_days": {"type": "integer", "minimum": 1, "maximum": 36500, "default": 180, "description": "todo_age: a marker whose line is older than this many days is flagged old"},
                "commit_limit": {"type": "integer", "minimum": 1, "maximum": 100000, "default": 500, "description": "history_secrets: newest commits whose diffs are read"}, "budget_seconds": {"type": "integer", "minimum": 1, "maximum": 300, "description": "history_secrets (default 20): seconds the read may take before it is cut. pr_impact (default 45): time limit of the report; a check that has not started when it runs out is skipped and listed under Left out by the time limit"},
                "project_root": {"type": "string"}, "project_id": {"type": "string"},
                "job_id": {"type": "string"}, "watch": {"type": "boolean"},
                "manual": {"type": "boolean"}, "force_scope": {"type": "boolean"},
                "languages": {"type": "array", "items": {"type": "string", "enum": ["python", "javascript", "typescript", "csharp", "java", "go"]}, "description": "api_breaks: read only the files of these languages, JavaScript and TypeScript by their exported functions (export function, export const f = (...) =>, export default function), C# and Java by the public methods of public types and Go by the exported functions; silent_handlers and routes: read only the files of these languages, which is how silent_handlers reads Java and routes reads Go (each refuses a name it cannot read, the other actions ignore it); an unknown value is refused; absent, the answer is the one without a language choice"},
                "projects": {"anyOf": [{"type": "string", "enum": [cross_project_search.ALL]},
                                       {"type": "array", "minItems": 1, "items": {"type": "string"}}],
                             "description": "api_breaks: also list, under other_projects, the calls by name in the other registered projects (\"all\") or in the folders listed to the functions that were removed or re-signed; a project without an index is named with the reason and not indexed; absent, the answer has no other_projects"},
                "include": {"type": "array", "items": {"type": "string"}},
                "exclude": {"type": "array", "items": {"type": "string"}},
                "user_exclude": {"type": "array", "items": {"type": "string"}},
                "docs_exclude": {"type": "array", "items": {"type": "string"}, "description": "scope: glob patterns relative to the project folder (`*` inside a name, `**` across folders, e.g. poc/design/*-gerada/**; a pattern that starts with ./ or holds a / is anchored to the project folder, a single name matches at any depth; no ! negation) for files that stay indexed and searchable but are left out of the generated documentation (docs generate, validate, check, entry_points and the docs coverage list); omitted keeps the saved patterns, [] clears them"}
            }, "required": ["action"], "additionalProperties": False
        }
    },
    {
        "name": "smart_search",
        "_meta": ALWAYS_LOAD,
        "description": (
            "Search over the project's index (lexical, plus semantic with an embedding model and reranked with a rerank model, when configured): the first step to understand code in a "
            "project, finding functions, flows and reusable code by meaning, ranked, with name:line. Use it before "
            "a series of Grep/Read; use Grep only for an exact literal or inside a known file. "
            "Results come in three blocks, code, test and doc, plus the project profile with the natural "
            "languages of identifiers, comments and docs (also in project_manage list/status as search_profile). "
            "Fill query_identifiers with identifier and function-name terms in the identifiers' language and "
            "query_comments with the same request in the comments' language; when the profile shows two "
            "languages both are required, or explain in single_language_reason. Put documentation searches in "
            "doc_query. Code and test results list the likeliest functions as name:line in symbols. Tune top_k per block for the project (project_manage search_limits). Fast searches return results directly. If work takes longer than a few seconds, "
            "a pending job_id is returned; call smart_search_result with that ID until done. A warning that starts "
            "with 'Indexing in progress' means the files named there changed after the last index: they were "
            "searched by keyword from disk and the rest of the answer is current; repeat the search later for their "
            "semantic ranking."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_root": {"type": "string", "description": "Absolute path to the project root"},
                "query_identifiers": {"type": "string", "description": "Code and test search written with identifier and function-name terms, in the identifiers' language; required unless group is doc"},
                "query_comments": {"type": "string", "description": "The same search in the other language detected in the project (comments); required whenever the profile lists more than one language"},
                "doc_query": {"type": "string", "description": "Documentation search, in the docs' language; defaults to query_comments"},
                "single_language_reason": {"type": "string", "description": "Only to skip query_comments: at least 15 characters on why one language is right here (e.g. searching literal UI text)"},
                "group": {"type": "string", "enum": ["code", "test", "doc", "all"], "default": "all",
                          "description": "Which blocks to return"},
                "top_k": {"anyOf": [{"type": "integer", "minimum": 1, "maximum": 20},
                                    {"type": "object", "additionalProperties": False, "properties": {
                                        "code": {"type": "integer", "minimum": 1, "maximum": 20},
                                        "test": {"type": "integer", "minimum": 1, "maximum": 20},
                                        "doc": {"type": "integer", "minimum": 1, "maximum": 20}}}],
                          "description": "Results per block: one number for all blocks or {code, test, doc}; each 1-20, total at most 20. Defaults to the project's search_limits, else 5"},
                "folder": {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}, "maxItems": 10}],
                           "description": "Only files under this folder of the project (a project-relative path, or a list of them); applied before ranking, so the results are the best inside the folder"},
                "layer": {"type": "string",
                          "description": "Only files of this layer, by the path globs of the project's confirmed layers (project_manage action=layers); applied before ranking"},
                "detail": {"type": "string", "enum": ["compact", "full"], "default": "compact",
                           "description": "compact: 240-character excerpts, and ranking (when rerank) and location_kind (when source_line) left out of each result; full: 500-character excerpts with every field"},
                "mode": {"type": "string", "enum": ["search", "dossier"], "default": "search",
                         "description": "dossier answers only with ids and a short excerpt, by keyword from disk and without an index, from docs/research, the backlog, CLAUDE.md and AGENTS.md; it takes query_identifiers or doc_query, timeout_ms and max_hits and ignores the other fields"},
                "timeout_ms": {"type": "integer", "minimum": 1, "maximum": 5000, "default": 800,
                               "description": "mode=dossier only: scan budget; past it the answer is marked degraded"},
                "max_hits": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5,
                             "description": "mode=dossier only: hits returned"},
                "history": {"type": "boolean", "default": False,
                            "description": "mode=dossier only: also search the messages of the project's commits that have a body (hits with source git and id git:<hash>); the first read of a repository can take longer than timeout_ms"},
                "decision_notes": {"type": "boolean", "default": False,
                                   "description": "mode=search only: append the project's decision notes (docs/research, the backlog, CLAUDE.md, AGENTS.md and commit messages) under decision_notes"},
                "projects": {"anyOf": [{"type": "string", "enum": [cross_project_search.ALL]},
                                       {"type": "array", "minItems": 1, "items": {"type": "string"}}],
                             "description": "Search several registered projects in one call: \"all\" for every registered project, or a list of project roots. One section per project, labelled with its project; ranking stays inside each project's own index and sections are concatenated, never merged. A project with no index, or an index built with another embedding model than the current one, is not searched and its section says why (search it alone to build or re-embed it). With queries, every query runs in every project. mode=search only; project_root is then not searched unless it is in the list"},
                "queries": {"type": "array", "minItems": 1, "maxItems": search_queries.MAX_QUERIES,
                            "items": {"type": "object", "additionalProperties": False, "properties": {
                                "query_identifiers": {"type": "string"}, "query_comments": {"type": "string"},
                                "doc_query": {"type": "string"},
                                "folder": {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}, "maxItems": 10}]}}},
                            "description": "Instead of query_identifiers, query_comments and doc_query (not together): up to 5 searches in one call, each with its own query fields and folder; the other arguments are shared. One section per query, run in turn; a failing query shows an ERROR line"},
            },
            "required": ["project_root"],
        },
    },
    {
        "name": "smart_scout",
        "_meta": ALWAYS_LOAD,
        "description": (
            "Answers a question about a project's code with the lines that answer it, read inside Smart Tool so the "
            "files never enter your context: path:lines plus the literal text of each excerpt, read from disk now. "
            "Use it instead of reading several files one by one (how a flow works, where something is decided). "
            "Candidates come from the index when it is ready and from a keyword scan of the disk when it is not. "
            "When a scout_model is configured, a light model also writes a short answer and keeps only the lines that "
            "support it; its text never replaces the literal lines. For a plain lookup of a name, smart_search is enough. "
            "With diff=true it answers about the current change instead: it reads only the changed hunks of the git "
            "diff against base (default HEAD) plus the callers and the tests of the changed functions, not whole "
            "files, and fails when the folder is not a git repository or base is not a commit. With `projects` (\"all\" or a "
            "list of registered project roots) one call answers in every one of them, one section per project, each by its own "
            "index; a project with no index, or an index of another embedding model, is skipped with the reason in its "
            "section, and project_root is scouted only when it is in the list."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_root": {"type": "string", "description": "Absolute path to the project root"},
                "question": {"type": "string", "description": "The question in natural language, as you would ask a colleague"},
                "terms": {"type": "string", "description": "Optional identifier words you already know (function, class, config names)"},
                "max_files": {"type": "integer", "minimum": 1, "maximum": scout.MAX_FILES, "default": scout.DEFAULT_MAX_FILES,
                              "description": "Files read and shown at most (with diff: changed files, caller files and test files, each)"},
                "diff": {"type": "boolean", "default": False, "description": "Read the current git diff (changed hunks, callers and tests of the changed functions) instead of searching the project"},
                "base": {"type": "string", "description": "With diff=true: git revision the diff is taken against (default HEAD = uncommitted work; main or origin/main for a branch); refused without diff"},
                "projects": {"anyOf": [{"type": "string", "enum": [cross_project_search.ALL]},
                                       {"type": "array", "minItems": 1, "items": {"type": "string"}}],
                             "description": "Scout several registered projects in one call: \"all\" for every registered project, or a list of project roots. One section per project, labelled with its project, each answered by its own index; a project with no index, or an index built with another embedding model than the current one, is skipped and its section says why. project_root is then not scouted unless it is in the list"},
            },
            "required": ["project_root", "question"],
            "additionalProperties": False,
        },
    },
    {
        "name": "smart_search_result",
        "_meta": ALWAYS_LOAD,
        "description": (
            "Checks the progress and result of a background smart_search. "
            "Pass the job_id returned by smart_search; while pending, wait retry_after_s and check again."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "job_id returned by smart_search"},
            },
            "required": ["job_id"],
        },
    },
    {
        "name": "web_search",
        "_meta": ALWAYS_LOAD,
        "description": (
            "Web search with curated results (title/url/snippet) - use instead of "
            "the native WebSearch: several sources in parallel, the query in two languages and a cache shared across sessions. Starts with free HTTP "
            "sources; escalates to Tavily, Firecrawl and, if needed, Camoucat/Startpage "
            "only when results are insufficient. Tavily and Firecrawl take "
            "optional API keys in the local setup. Classifies how volatile the findings are "
            "and validates the cache before reusing it; npm versions check the registry and "
            "OSV advisories. With depth='deep', runs an asynchronous "
            "multi-page crawl of ONE site (Tier 4). With depth='research', runs "
            "several search rounds on its own until it decides it has enough on the topic "
            "(both return a job_id immediately - use web_search_result to fetch the "
            "result later). research returns findings, sources, volatility and cache state. "
            "'quick' returns results and, when something degraded (gateway, embedding, rerank, one language), warnings. "
            "With fetch_top (1 to 8, depth='quick' only) and fetch_prompt, the first fetch_top result URLs are also read "
            "as web_fetch_many reads them and the pages are appended after the results, an ERROR line for a page that "
            "failed; without fetch_top nothing is read."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query, or the topic in natural language when depth='research'"},
                "query_en": {"type": "string", "description": (
                    "Required with depth='quick': the same query written in English (repeat query if it is already "
                    "in English). Both run in parallel: English brings the official docs and the "
                    "original language keeps local references.")},
                "num": {"type": "integer", "description": "How many results to return (or per round, with depth='research')", "default": 8},
                "scope": {
                    "type": "string",
                    "description": "Optional hint about the target (e.g. 'site with bot detection', 'recent news') so the router picks the tier",
                },
                "depth": {
                    "type": "string",
                    "enum": ["quick", "deep", "research"],
                    "description": (
                        "'quick' (default): synchronous search on the fast tiers. 'deep': "
                        "asynchronous multi-page crawl (Tier 4) for the full spec of a "
                        "repository/system/site — always asynchronous, always Tier 4. "
                        "'research': given a broad topic, runs several search rounds "
                        "(configurable cap) deciding on its own when it has enough to "
                        "answer — returns "
                        "structured findings (findings/gaps) + sources, not a finished "
                        "answer (the calling agent writes the final answer)."
                    ),
                },
                "fetch_top": {"type": "integer", "minimum": 0, "maximum": web_fetch_many.MAX_URLS, "default": 0,
                              "description": ("depth='quick' only: read the first N result URLs (0 = off, at most 8) and "
                                              "append the pages; requires fetch_prompt")},
                "fetch_prompt": {"type": "string", "description": (
                    "Required when fetch_top is above 0: what to extract or answer from each page")},
            },
            "required": ["query"],
        },
    },
    {
        "name": "web_fetch",
        "_meta": ALWAYS_LOAD,
        "description": (
            "Reads a known URL and returns only the answer to the prompt, written by the gateway's mini model - use instead of "
            "the native WebFetch. The page is cached for 24 h: another prompt on the same URL does not download it again. "
            "JavaScript-built pages are rendered in the browser. Reads PDFs as text, page by page; does not read localhost or internal networks. "
            "For several URLs with the same prompt, use web_fetch_many."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Full http(s) URL of the page"},
                "prompt": {"type": "string", "description": "What to extract or answer from the page"},
            },
            "required": ["url", "prompt"],
        },
    },
    {
        "name": "web_fetch_many",
        "description": (
            "Reads up to 8 known URLs in one call with the same prompt and returns one block per URL, in the order given: the "
            "answer, or an ERROR line with the reason. Each URL is read exactly as web_fetch reads it (24 h cache, browser for "
            "JavaScript-built pages, PDFs as text, no localhost or internal networks), 4 at a time, and a URL that fails never "
            "hides the others; the call fails as a whole only when every URL failed. A URL repeated is read once. Use it "
            "instead of several web_fetch calls when the same question applies to every page; use web_fetch for one URL or "
            "a different prompt per page."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "urls": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": web_fetch_many.MAX_URLS,
                         "description": "Full http(s) URLs of the pages"},
                "prompt": {"type": "string", "description": "What to extract or answer from each page"},
            },
            "required": ["urls", "prompt"],
        },
    },
    {
        "name": "read_document",
        "description": (
            "Reads a PDF, Word (.docx), PowerPoint (.pptx), Excel (.xlsx), HTML (.html, .htm), CSV (.csv) or EPUB "
            "(.epub) file as compact text, a range at a time, inside Smart Tool so the file never enters your context whole. The answer opens with the facts: type, "
            "size, page, slide, sheet or part count and the estimated tokens of all the text; then comes the text of "
            "the range you asked for (default: from the start, up to max_chars) with a `next:` line naming the range "
            "to continue. PDF pages come with the layout noise removed (ligatures, hyphenation, wrapped lines); docx "
            "as markdown (headings, lists, tables) in parts of about 6,000 characters because a docx has no fixed "
            "pages; pptx per slide with the speaker notes; xlsx per sheet, one tab-separated line per row with the "
            "cached formula values; html as markdown in parts like a docx; csv as one sheet, one tab-separated line per row; "
            "epub per chapter in reading order. Use info_only first to size a large file and pick the pages you need. The path "
            "may also be an http(s) URL of a PDF, docx, pptx, xlsx, csv or epub file: it is downloaded the way web_fetch "
            "downloads (public addresses only, 5 MB cap), kept for 24 h and read the same way, with the same ranges; a URL "
            "of a web page fails, read it with web_fetch. With `query`, instead of guessing ranges, only the most "
            "relevant pages, slides, sheets, parts or chapters for it come back (at most "
            f"{document_read.QUERY_TOP_UNITS}, inside `range` when given, labelled with their numbers and in document order); "
            "it needs the embedder and fails with that reason without one. A scanned "
            "PDF (no text layer) fails with that reason; there is no OCR. Not for plain text or code: use Read."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute path of the .pdf, .docx, .pptx, .xlsx, .html, .htm, .csv or .epub file, or the http(s) URL of a PDF, docx, pptx, xlsx, csv or epub file"},
                "range": {"type": "string", "description": "Pages, slides, parts, chapters or sheets to read: `3`, `3-5`, `7-` (to the end), `-4` (the first four) or a comma list like `1,4-6`; a sheet name also works for a workbook. Default: from the first one"},
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": document_read.MAX_CHARS_LIMIT, "default": document_read.DEFAULT_MAX_CHARS, "description": "Cap of the text returned (about four characters per token)"},
                "info_only": {"type": "boolean", "default": False, "description": "Return only the facts (type, size, counts, estimated tokens), no text"},
                "query": {"type": "string", "description": "What you are looking for: returns only the pages, slides, sheets, parts or chapters most relevant to it (within `range` when given) instead of reading from the start; needs the embedder"},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "read_document_many",
        "description": (
            "Reads up to 8 documents in one call, each exactly as read_document reads it (same types, size limits and "
            "http(s) URLs, local paths or URLs mixed), 4 at a time, and returns one block per entry, in the order given: "
            "the read_document answer, or an ERROR line with the reason. The same range, max_chars and info_only apply to "
            "every document: a range such as `1-3` reads those pages, slides, parts or chapters of each one, and a "
            "document it does not fit (a 2-page PDF asked for `5`) fails alone with its reason while the others are read; "
            "max_chars is the cap per document, so the whole answer can reach 8 times that. A document that fails never "
            "hides the others; the call fails as a whole only when every document failed. An entry repeated is read once. "
            "Use it instead of several read_document calls for the same range, or with info_only to size a set of files "
            "before choosing what to read; use read_document for one document or a different range per document. With `query`, "
            "every document answers as read_document answers a query: only its most relevant units (at most "
            f"{document_read.QUERY_TOP_UNITS}, inside `range` when given), so the whole call needs the embedder and a document "
            "fails with that reason without one."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": read_document_many.MAX_DOCUMENTS,
                          "description": "Absolute paths of .pdf, .docx, .pptx, .xlsx, .html, .htm, .csv or .epub files, or http(s) URLs of documents"},
                "range": {"type": "string", "description": "Applied to every document: pages, slides, parts, chapters or sheets to read, `3`, `3-5`, `7-`, `-4` or a comma list like `1,4-6`; a sheet name also works for a workbook. Default: from the first one"},
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": document_read.MAX_CHARS_LIMIT, "default": document_read.DEFAULT_MAX_CHARS, "description": "Cap of the text returned for each document (about four characters per token)"},
                "info_only": {"type": "boolean", "default": False, "description": "Return only the facts of each document (type, size, counts, estimated tokens), no text"},
                "query": {"type": "string", "description": "What you are looking for: every document returns only its pages, slides, sheets, parts or chapters most relevant to it (within `range` when given) instead of reading from the start; needs the embedder"},
            },
            "required": ["paths"],
            "additionalProperties": False,
        },
    },
    {
        "name": "web_search_result",
        "_meta": ALWAYS_LOAD,
        "description": (
            "Checks the status/result of a deep research job "
            "(web_search with depth='deep' or depth='research')."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "job_id returned by web_search with depth='deep' or depth='research'"},
            },
            "required": ["job_id"],
        },
    },
]

REDACTABLE_TOOLS = frozenset({"smart_search", "smart_search_result", "smart_scout", "read_document", "read_document_many",
                              "web_fetch", "web_fetch_many"})
for _tool in TOOLS:
    if _tool["name"] in REDACTABLE_TOOLS:
        _tool["inputSchema"]["properties"]["redact"] = {
            "type": "boolean", "default": False,
            "description": "Replace credentials in the answer (provider tokens, AWS keys, private keys) with `<redacted: kind>` "
                           "before it reaches you; off by default, so the answer stays as it is unless you ask."}


_UNSAFE_UNICODE_CATEGORIES = ("Cc", "Cf")  # controle (ex.: ESC) e formatação (ex.: RTL override, zero-width)
_SAFE_CONTROL_CHARS = {"\t", "\n", "\r"}  # whitespace comum em texto real multi-linha, não o vetor de injeção visado


def _sanitize_text(text):
    # Neutraliza caractere por caractere (não basta envolver em aspas: um
    # caractere de formatação Unicode como RTL override afeta a renderização no
    # terminal mesmo dentro de uma string JSON válida) — texto vindo de scraping
    # de terceiros, síntese de LLM, ou stderr de subprocesso não é input
    # confiável, e o destino final é um terminal/CLI. Tab/newline/CR ficam de
    # fora do conjunto neutralizado: são whitespace comum, não o vetor de
    # injeção (ESC/ANSI, RTL override) que esta função visa.
    return "".join(
        ch if ch in _SAFE_CONTROL_CHARS or unicodedata.category(ch) not in _UNSAFE_UNICODE_CATEGORIES
        else f"\\u{ord(ch):04x}"
        for ch in str(text)
    )


_YAML_LEADING_INDICATORS = set("[]{}!&*#|>'\"%@`,?:-")  # indicadores reservados no início de um plain scalar YAML


def _yaml_scalar(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = _sanitize_text(value)
    needs_quoting = (
        text == "" or text != text.strip() or any(ch in text for ch in ":\n#\"'")
        or text[0] in _YAML_LEADING_INDICATORS
    )
    if needs_quoting:
        return json.dumps(text, ensure_ascii=False)
    return text


def _to_yaml(results):
    if not results:
        return "[]\n"
    lines = []
    for item in results:
        first = True
        for key, value in item.items():
            prefix = "- " if first else "  "
            lines.append(f"{prefix}{key}: {_yaml_scalar(value)}")
            first = False
    return "\n".join(lines) + "\n"


def _sanitize_value_deep(value):
    if isinstance(value, str):
        return _sanitize_text(value)
    if isinstance(value, dict):
        return {k: _sanitize_value_deep(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_value_deep(v) for v in value]
    return value


def _to_json_sanitized(obj):
    # Sanitiza só os valores string ANTES de serializar — nunca o texto JSON já
    # pronto: json.dumps(indent=2) insere seus próprios caracteres de quebra de
    # linha/indentação, que são categoria Cc igual a um caractere de controle
    # malicioso; sanitizar o texto final trocaria essa formatação legítima por
    # um escape visível, quebrando a estrutura do JSON.
    return json.dumps(_sanitize_value_deep(obj), ensure_ascii=False, indent=2)


EMBED_BATCH_MAX_CHARS = indexer.REINDEX_BATCH_MAX_CHARS
EMBED_BATCH_MAX_ITEMS = indexer.REINDEX_BATCH_MAX_ITEMS
EMBED_REQUEST_TIMEOUT_S = 60
EMBED_MAX_ATTEMPTS = 3


def _embed_batches(texts, max_chars=EMBED_BATCH_MAX_CHARS, max_items=EMBED_BATCH_MAX_ITEMS):
    batch, batch_chars = [], 0
    for text in texts:
        if batch and (batch_chars + len(text) > max_chars or len(batch) >= max_items):
            yield batch
            batch, batch_chars = [], 0
        batch.append(text)
        batch_chars += len(text)
    if batch:
        yield batch


def _transient_embed_error(exc):
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 429:
            try:
                detail = exc.read(4096).decode("utf-8", "replace").casefold()
            except Exception:
                detail = ""
            if any(marker in detail for marker in ("insufficient_quota", "budget_exceeded", "budget exceeded", "budget has been exceeded")):
                return False
        return exc.code in (408, 429, 500, 502, 503, 504)
    return isinstance(exc, (TimeoutError, ConnectionError, urllib.error.URLError))


def _embed_retry_delay(exc, attempt):
    value = (getattr(exc, "headers", None) or {}).get("Retry-After")
    if value:
        try:
            seconds = float(value)
        except ValueError:
            try:
                seconds = (email.utils.parsedate_to_datetime(value) - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
            except (ValueError, TypeError):
                seconds = 0
        if seconds > 30:
            raise RuntimeError(f"The gateway asked to back off for {int(seconds)} s. Resume the job after that.")
        return max(0.1, seconds)
    return min(8, 2 ** (attempt - 1)) + random.uniform(0, .25)


def _wait_to_retry(exc, attempt, deadline=None, cancel_check=None):
    """Sleeps the wait the gateway asked for (`Retry-After`, else exponential with jitter) before the next attempt;
    raises TimeoutError when that wait does not fit in `deadline`."""
    delay = _embed_retry_delay(exc, attempt)
    if deadline is not None and delay >= _research_time_left(deadline):
        raise TimeoutError("Not enough time left to honor the gateway backoff.")
    if cancel_check:
        until = time.monotonic() + delay
        while time.monotonic() < until:
            cancel_check()
            time.sleep(min(.2, max(0, until - time.monotonic())))
    else:
        time.sleep(delay)


def _embed_request(model, batch, token, deadline=None, on_retry=None, cancel_check=None):
    """Vectors of one embeddings request in input order, repeating a transient failure up to EMBED_MAX_ATTEMPTS times."""
    for attempt in range(1, EMBED_MAX_ATTEMPTS + 1):
        if cancel_check:
            cancel_check()
        timeout = (min(EMBED_REQUEST_TIMEOUT_S, _research_time_left(deadline))
                   if deadline is not None else EMBED_REQUEST_TIMEOUT_S)
        try:
            response = model_client.fetch(
                "/v1/embeddings", token, method="POST", body={"model": model, "input": batch},
                timeout=timeout,
            )
        except Exception as exc:
            if attempt >= EMBED_MAX_ATTEMPTS or not _transient_embed_error(exc):
                raise
            if on_retry:
                on_retry(attempt + 1, len(batch))
            _wait_to_retry(exc, attempt, deadline, cancel_check)
            continue
        if cancel_check:
            cancel_check()
        rows = response.get("data", []) if isinstance(response, dict) else []
        if not isinstance(rows, list) or len(rows) != len(batch):
            raise RuntimeError("The gateway returned a different number of embeddings than the input.")
        ordered = [None] * len(batch)
        for row in rows:
            if not isinstance(row, dict):
                raise indexer.IndexVectorError("Invalid embedding row.")
            idx = row.get("index", 0 if len(batch) == 1 else None)
            if type(idx) is not int or not 0 <= idx < len(batch) or ordered[idx] is not None:
                raise indexer.IndexVectorError("Embedding indexes missing, duplicated or outside the batch.")
            ordered[idx] = row.get("embedding")
        return ordered


def _embed(model, texts, token, deadline=None, on_retry=None, cancel_check=None):
    """One vector per text. A request the gateway refuses for its size (HTTP 400 or 413) is split in two halves, each
    sent once; a half that is refused again raises."""
    if local_embedder.is_local(model):
        return local_embedder.embed(model, texts, deadline=deadline, cancel_check=cancel_check, on_retry=on_retry)
    vectors = []
    dimensions = None
    for batch in _embed_batches(texts):
        try:
            ordered = _embed_request(model, batch, token, deadline, on_retry, cancel_check)
        except urllib.error.HTTPError as exc:
            if exc.code not in (400, 413) or len(batch) < 2:
                raise
            half = len(batch) // 2
            ordered = (_embed_request(model, batch[:half], token, deadline, on_retry, cancel_check)
                       + _embed_request(model, batch[half:], token, deadline, on_retry, cancel_check))
        for vector in ordered:
            dimensions = indexer.validate_vector(vector, dimensions)
        vectors.extend(ordered)
    return vectors


def _rerank(model, query, documents, top_n, token, deadline=None):
    """Rows `{index, relevance_score}` of the best `top_n` documents from the gateway. Only an HTTP answer that is worth
    repeating (429, 5xx) is asked again, after the wait of `_wait_to_retry`; a timeout fails at once so a search does
    not stall."""
    if not documents:
        return []
    top_n = min(top_n, len(documents))
    for attempt in range(1, EMBED_MAX_ATTEMPTS + 1):
        timeout = min(15, _research_time_left(deadline)) if deadline is not None else 15
        try:
            response = model_client.fetch(
                "/v1/rerank", token, method="POST",
                body={"model": model, "query": query, "documents": documents, "top_n": top_n},
                timeout=timeout,
            )
            break
        except urllib.error.HTTPError as exc:
            if attempt >= EMBED_MAX_ATTEMPTS or not _transient_embed_error(exc):
                raise
            _wait_to_retry(exc, attempt, deadline)
    return _rerank_rows(response, documents, top_n)


def _home_rerank(query, documents, top_n, deadline=None):
    """`_rerank` through the embeddings home, which forwards to the rerank host configured in it."""
    if not documents:
        return []
    top_n = min(top_n, len(documents))
    return _rerank_rows(local_embedder.rerank(query, documents, top_n, deadline=deadline), documents, top_n)


def _rerank_rows(response, documents, top_n):
    """The best `top_n` rows of a rerank answer in the Cohere form, highest score first. Scores are opaque: only their
    order within one answer counts. A repeated or out-of-range index, or a missing score, raises."""
    rows = response.get("results", []) if isinstance(response, dict) else []
    if not isinstance(rows, list) or not rows:
        raise ValueError("The reranker returned no valid results.")
    seen = set()
    for row in rows:
        idx = row.get("index") if isinstance(row, dict) else None
        score = row.get("relevance_score", 0) if isinstance(row, dict) else None
        if (type(idx) is not int or not 0 <= idx < len(documents) or idx in seen or
                not isinstance(score, (int, float)) or not math.isfinite(score)):
            raise ValueError("The reranker returned an invalid index or score.")
        seen.add(idx)
    return sorted(rows, key=lambda row: row["relevance_score"], reverse=True)[:top_n]


def _reranker(cfg, token):
    """The reranker as `rerank(query, documents, top_n, deadline)`, or None when there is none: the gateway's
    rerank_model when the user chose the gateway, else the embeddings home when a rerank host is configured in it."""
    if config.embedder(cfg) == "gateway":
        model = cfg.get("rerank_model")
        return (lambda query, documents, top_n, deadline=None:
                _rerank(model, query, documents, top_n, token, deadline=deadline)) if model else None
    return _home_rerank if local_embedder.rerank_configured() else None


def _web_embedder(cfg):
    """Embedding model of the web memory, the same choice as the project indexes (config `embedder`); None when there
    is none: no gateway embedding_model, or the embeddings home not running or unusable."""
    try:
        model = local_embedder.resolve(cfg)
    except local_embedder.IdentityError as exc:
        _log(f"web memory without vectors: {exc}")
        return None
    return None if model in (None, indexer.LEXICAL_MODEL) else model


def _web_memory_models(cfg, token):
    """`(embedding_model, rerank, problem)` of the web memory (sources that helped before, reuse of similar searches).
    It follows config `embedder` like the project indexes: a stopped home is never replaced by the gateway. `problem`
    says what is missing, empty when both are there."""
    try:
        model = local_embedder.resolve(cfg)
        rerank = _reranker(cfg, token)
    except local_embedder.IdentityError as exc:
        return None, None, str(exc)
    model = None if model in (None, indexer.LEXICAL_MODEL) else model
    if config.embedder(cfg) == "gateway":
        missing = [name for name, value in (("embedding_model", model), ("rerank_model", rerank)) if not value]
        return model, rerank, " and ".join(missing) + " missing" if missing else ""
    if not model:
        return None, rerank, "the embeddings home is not running"
    return model, rerank, "" if rerank else "no rerank host configured in the embeddings home"


LOG_PATH = os.path.join(RUN_DIR, "daemon.log")
LOG_MAX_BYTES = 1024 * 1024
_log_lock = threading.Lock()


def _log(message):
    """Diagnóstico em arquivo, não em stderr: o daemon é sempre iniciado detached, com
    stderr em DEVNULL (`daemon_launcher._spawn_daemon`, `pythonw` do autostart), então um
    `print` só existiria no caso em que ninguém está com problema. Rotação por tamanho
    porque nada limpa este arquivo."""
    # Sanitiza aqui, e não em cada chamador: quase toda mensagem carrega texto de origem
    # remota (corpo de resposta, mensagem de exceção), e o arquivo é lido por humano no
    # terminal e pelo próprio agente — sequência ANSI/override de direção intacta ali é o
    # mesmo vetor que `_sanitize_text` fecha nas respostas.
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {_sanitize_text(str(message))}\n"
    with _log_lock:
        try:
            os.makedirs(RUN_DIR, exist_ok=True)
            if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) >= LOG_MAX_BYTES:
                os.replace(LOG_PATH, LOG_PATH + ".1")
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(line)
        except OSError:
            pass
    if sys.stderr:
        try:
            sys.stderr.write(f"[smart-tool] {message}\n")
            sys.stderr.flush()
        except (OSError, ValueError):
            pass


indexer.NOTICE = _log

_WEB_WARNINGS = contextvars.ContextVar("web_warnings", default=None)
_WEB_TRACE = contextvars.ContextVar("web_trace", default=None)
_WEB_ROWS = contextvars.ContextVar("web_rows", default=None)
_WEB_SOURCES = contextvars.ContextVar("web_sources", default=None)
_web_sources_lock = threading.Lock()


def _web_trace(**fields):
    trace = _WEB_TRACE.get()
    if trace is not None:
        trace.update(fields)


def _start_web_sources():
    """Starts the record of which search sources answered and which dropped in this call; the copies of this
    context (the second language, the pool callbacks) share it."""
    sources = {"answered": set(), "dropped": {}}
    _WEB_SOURCES.set(sources)
    return sources


def _drop_reason(tier_name, exc):
    if isinstance(exc, (TierSkipped, browser_service_client.BrowserSkipped)):
        text, prefix = str(exc), f"{tier_name}: "
        return text[len(prefix):] if text.startswith(prefix) else text
    if isinstance(exc, WebProviderRateLimited):
        return "rate limited"
    if isinstance(exc, browser_service_client.BrowserCaptcha):
        return "captcha"
    return "failed"


def _is_no_hit(tier_name, exc):
    """A source that answered with nothing (Wikipedia with no article, any tier with zero results) is not a source
    that dropped."""
    text = str(exc)
    return text.startswith("zero results") or (tier_name == "wikipedia" and "No Wikipedia (" in text)


def _quota_status(tier_name):
    """The keyless quota state of a tier (see web_search_quota.status), or None when it has none."""
    return web_search_quota.provider_status(tier_name)


def _note_quota_reserve(tier_name):
    sources = _WEB_SOURCES.get()
    if sources is None or tier_name not in web_search_quota.WINDOWS:
        return
    state = _quota_status(tier_name)
    if state and state["used"] >= int(state["cap"] * web_search_quota.RESERVE_FRACTION):
        with _web_sources_lock:
            sources.setdefault("reserve", {})[tier_name] = state


def _quota_notice():
    """One line for the tiers that answered while inside the last 20% of their free quota, or None."""
    sources = _WEB_SOURCES.get()
    if not sources or not sources.get("reserve"):
        return None
    with _web_sources_lock:
        parts = [f"{tier} {state['used']} of {state['cap']} calls used {'today' if state['window'] == 'day' else 'this hour'}"
                 for tier, state in sources["reserve"].items()]
    return "Free quota running low: " + ", ".join(parts) + "."


def _note_source(tier_name, exc=None, reason=None):
    """Records one tier as answered (no `exc` and no `reason`) or dropped, with the reason the user will read."""
    sources = _WEB_SOURCES.get()
    if sources is None or (exc is not None and _is_no_hit(tier_name, exc)):
        return
    with _web_sources_lock:
        if exc is None and reason is None:
            sources["answered"].add(tier_name)
        else:
            sources["dropped"][tier_name] = reason or _drop_reason(tier_name, exc)


def _degradation_notice():
    """One line naming the sources that dropped in this call and how many answered, or None when none dropped.
    A source that answered in either language is not reported as dropped."""
    sources = _WEB_SOURCES.get()
    if not sources:
        return None
    with _web_sources_lock:
        answered = set(sources["answered"])
        dropped = {tier: reason for tier, reason in sources["dropped"].items() if tier not in answered}
    if not dropped:
        return None
    names = ", ".join(f"{tier} ({reason})" for tier, reason in dropped.items())
    return f"Degraded web sources: {names}; {len(answered)} of {len(answered) + len(dropped)} sources answered."


def _web_warn(message):
    warnings = _WEB_WARNINGS.get()
    if warnings is not None and message not in warnings:
        warnings.append(message)


def _web_model_warn(message):
    if not model_client.OFFLINE.get():
        _web_warn(message)


def _gateway_problem():
    try:
        _require_valid_credential()
    except Exception as exc:
        return _project_error(exc)
    return None


def _require_valid_credential():
    current = gateway.status()
    if current["status"] != "ready":
        raise RuntimeError(f"Model gateway is not ready: {current['error']}")
    model_defaults.ensure_recommended_models(True)


def _job_checkpoint(job_id):
    with _JOBS_LOCK:
        job = _jobs.get(job_id) or {}
    if job.get("cancel_requested"):
        raise ProjectJobCancelled("Operation cancelled. Confirmed checkpoints were kept.")
    root = (job.get('arguments') or {}).get('project_root')
    if root:
        index_views.assert_current(index_views.describe(root))
    if job.get("deadline") and time.monotonic() >= job["deadline"]:
        raise TimeoutError("Job timed out. Resume it to reuse the files already confirmed.")


def _job_deadline(job_id):
    with _JOBS_LOCK:
        return (_jobs.get(job_id) or {}).get("deadline")


class ScopeNeedsAgent(RuntimeError):
    pass


class RequestTooLarge(ValueError):
    pass


def _project_error(exc):
    if isinstance(exc, ScopeNeedsAgent):
        return _sanitize_text(str(exc))[:2500]
    if isinstance(exc, urllib.error.HTTPError):
        text = f"Gateway HTTP {exc.code}. " + (
            "Rate limit or quota reached; check the gateway key and resume after the backoff."
            if exc.code == 429 else "The call did not complete; check the phase and try resuming.")
        detail = _refusal_detail(exc)
        return f"{text} Gateway said: {detail}" if detail else text
    return _sanitize_text(f"{type(exc).__name__}: {exc}")[:600]


_REFUSAL_CHARS = 300
_REQUEST_REFUSALS = (400, 404, 413, 422)
_SECRET_IN_TEXT = re.compile(
    r"(?i)\bBearer\s+\S+|eyJ[\w-]+\.[\w-]+\.[\w-]+"
    r"|\b(?:api[_ -]?key|token|secret|password)\b(?:\s+\w+){0,2}\s*[:=]\s*\S{8,}"
    r"|\b(?:api[_ -]?key|token|secret|password)\b\s*(?=\S*\d)\S{8,}"
    r"|\b(?:sk|pk|key|tok|ghp|xox[a-z])[-_][A-Za-z0-9_\-]{8,}")
_USER_PATH_IN_TEXT = re.compile(r"(?i)[A-Z]:[\\/]+Users[\\/]+[^\\/\"']+|/(?:home|Users)/[^/\s\"']+")


def _refusal_detail(exc):
    """The message of an HTTP error body, one line, without tokens or user folders and cut to `_REFUSAL_CHARS`; the
    body stays readable on `exc`. Empty when the body cannot be read."""
    try:
        raw = exc.read()
    except Exception:
        return ""
    exc.read = io.BytesIO(raw).read
    text = raw.decode("utf-8", "replace")
    try:
        parsed = json.loads(text)
        error = parsed.get("error") if isinstance(parsed, dict) else None
        message = error.get("message") if isinstance(error, dict) else error
        text = message if isinstance(message, str) and message else text
    except ValueError:
        pass
    text = _USER_PATH_IN_TEXT.sub("<user folder>", _SECRET_IN_TEXT.sub("<secret>", _sanitize_text(text)))
    return " ".join(text.split())[:_REFUSAL_CHARS]


def _agent_scope_request(root, scope, problem, refused=False):
    """The calling agent decides the scope through project_manage(action='scope') when no scope model is configured,
    the gateway is unavailable (`problem`) or the scope model refused the request (`refused`, `problem` is its answer)."""
    dirs = index_scope._top_level_dirs(root)
    files = index_scope._root_level_files(root, index_scope._exclude_matcher(index_scope._ALWAYS_EXCLUDE_FILES))
    listed = []
    for name in dirs:
        if sum(len(item) + 2 for item in listed) + len(name) > 800:
            break
        listed.append(name)
    shown = ", ".join(listed) + (f" (+{len(dirs) - len(listed)})" if len(listed) < len(dirs) else "")
    reason = (f"the scope model refused the request ({problem})" if refused and problem
              else f"model gateway unavailable ({problem})" if problem else "no scope model configured")
    stale = " The saved scope needs review (structure or version changed)." if scope else ""
    return (f"Project scope not set: {reason}.{stale} Set it yourself and repeat the search: "
            f"project_manage(action='scope', project_id='{project_identity.project_id(root)}', "
            "include=[folders with the project's code, tests and docs], exclude=[generated, dependencies, "
            f"data, builds]). Root folders: {shown or 'none'}. Loose files at the root: {len(files)} "
            "(always included unless listed in exclude).")


def _profile_due(scope, scope_model):
    """Whether the saved scope lacks a current language profile and the model may be asked for one now, that is, a
    scope model is configured and the pause after a failed attempt has passed."""
    failed_at = (scope.get("profile_error") or {}).get("at", 0)
    return bool(scope_model and (scope.get("profile") or {}).get("version") != index_profile.PROFILE_VERSION
                and time.time() - failed_at >= index_profile.RETRY_AFTER_S)


def _index_lag(root, model, cfg, problem, job_id):
    """What a search can serve without waiting for the index. `None` when the existing index cannot be used as it is
    (missing, built by another model, chunker or view, no saved scope, or a scope that needs the model while it is
    unavailable): the caller then updates it before searching. Otherwise `{"changed", "removed", "refresh"}` with the
    in-scope files that differ from the indexed state, the indexed files that left the scope, and whether a
    background update is due (stale files, or a scope or profile the model has to refresh)."""
    project = project_store.get(project_identity.project_id(root)) or {}
    info = indexer.info(root)
    view = index_views.describe(root)
    scope = index_scope.load_scope(root)
    if (not info.get("chunks") or info.get("model_id") != model or not index_scope.valid_scope(scope)
            or info.get("chunker_version") != indexer.CHUNKER_VERSION
            or info.get("schema_version") != indexer.SCHEMA_VERSION
            or info.get("chunk_lines") != indexer.CHUNK_LINES
            or (view.get("git") and info.get("view_id") != view.get("view_id"))
            or project.get("scope_dirty")):
        return None
    scope_model = cfg.get("scope_model") or cfg.get("router_model")
    rescan = index_scope.needs_rescan(root, scope)
    if rescan and (not scope_model or problem):
        return None
    _update_job(job_id, phase="listing")
    changed, removed = indexer.stale_files(root, index_scope.resolve_included_files(root, scope))
    return {"changed": changed, "removed": removed,
            "refresh": bool(changed or removed or rescan or _profile_due(scope, scope_model))}


def _cold_index(root, cfg, problem):
    """Whether this search is the first one of a project with no index, and the index can be built in the background:
    the gateway answers and the scope is saved or a model can decide it. Otherwise the search keeps its old course
    (build first, or ask the agent for the scope)."""
    if indexer.info(root).get("chunks") or problem:
        return False
    return bool(index_scope.valid_scope(index_scope.load_scope(root)) or cfg.get("scope_model") or cfg.get("router_model"))


def _scope_request_pending(root):
    """The request for the agent to set the scope that the last index job of this folder ended with, or an empty string:
    the cold-search answer repeats it, because the keyword results it returns while the job retries would otherwise hide
    why the index never gets built."""
    error = (project_store.get(project_identity.project_id(root)) or {}).get("last_error") or ""
    return error if error.startswith("Project scope not set") else ""


def _cold_overlay(root, queries):
    """`(overlay, warning)` for a project with no index: the in-scope files (the saved scope, else only the loose files
    at the root: no folder is read before it is classified) holding a query term, read from disk and ranked by
    keyword, plus the notice that the index is being built. The scan stops after `COLD_SCAN_BUDGET_S`."""
    scope = index_scope.load_scope(root)
    files = index_scope.resolve_included_files(root, scope if index_scope.valid_scope(scope) else {"include": []})
    chunks, scanned = indexer.keyword_chunks(root, files, queries, COLD_SCAN_BUDGET_S)
    reached = f"{scanned} of {len(files)} files" if scanned < len(files) else f"all {len(files)} files"
    warning = ("Indexing in progress: this folder has no index yet, so the results are keyword matches read straight "
               f"from disk in {reached}, without semantic ranking. The index is being built in the background: repeat "
               "the search in a few minutes for the full ranking.")
    return {"drop": [], "chunks": chunks}, warning


def _duration(seconds):
    return f"{round(seconds)} s" if seconds < 90 else f"{-(-round(seconds) // 60)} min"


def _indexing_notice(root, model, indexed, total):
    """Where the running index build of `root` stands and how long it should take: the speed so far once files were
    indexed, else, on a CPU-only embedder, the slowest measured speed as an upper bound."""
    with _JOBS_LOCK:
        job = dict(_jobs.get(_INDEX_RUNNING.get(project_identity.canonical_root(root))) or {})
    done = max(indexed, job.get("processed_files") or 0)
    total = max(job.get("total_files") or 0, total, done)
    since = next((at for phase, at in reversed(job.get("phases", [])) if phase == "indexing"), None)
    left = total - done
    if done and since and time.time() > since:
        eta = f"about {_duration(left * (time.time() - since) / done)} left at the speed so far"
    elif local_embedder.runs_on_cpu(model):
        eta = f"expected time on this CPU-only embedder: up to about {_duration(left * 60 / CPU_INDEX_FILES_PER_MINUTE)}"
    else:
        eta = "time left not known yet"
    return (f"Indexing in progress: {done} of {total} files indexed ({100 * done // max(total, 1)}%), {eta}. Results "
            "rank the indexed files by meaning and keywords and read the others from disk by keyword; repeat the "
            "search later for the full ranking.")


def _partial_search(root, model, texts, token, job_id):
    """`(vectors, path, overlay, notice)` for a search made while the index of `root` is being built: the query is
    embedded and searched in the part of the new index already committed, and the files not committed yet are read
    from disk by keyword."""
    path, indexed = indexer.partial_index(root, model)
    scope = index_scope.load_scope(root)
    files = index_scope.resolve_included_files(root, scope if index_scope.valid_scope(scope) else {"include": []})
    notice = _indexing_notice(root, model, len(indexed), len(files))
    vectors = {}
    if path:
        try:
            vectors = dict(zip(texts, _embed(model, texts, token, deadline=_job_deadline(job_id),
                                             cancel_check=lambda: _job_checkpoint(job_id))))
        except ProjectJobCancelled:
            raise
        except Exception as exc:
            notice += " Embedding unavailable, so the indexed files were searched by keyword only. " + _project_error(exc)
    chunks, _scanned = indexer.keyword_chunks(root, [rel for rel in files if rel not in indexed], texts,
                                              COLD_SCAN_BUDGET_S)
    return vectors, path, {"drop": [], "chunks": chunks}, notice


def _lag_overlay(root, lag):
    """`(overlay, warning)` for `indexer.search`: the stale files read from disk, searched by keyword in place of their
    outdated chunks, and the notice telling the agent that indexing is in progress. `(None, "")` when the index is
    current."""
    stale = lag["changed"] + lag["removed"]
    if not stale:
        return None, ""
    shown = lag["changed"][:OVERLAY_MAX_FILES]
    skipped = len(lag["changed"]) - len(shown)
    names = ", ".join(stale[:3]) + (f" (+{len(stale) - 3})" if len(stale) > 3 else "")
    warning = (f"Indexing in progress: {len(stale)} file(s) changed after the last index ({names}). Results come from "
               "the existing index; those files were searched by keyword straight from disk, without semantic "
               "ranking" + (f", and {skipped} of them were not searched" if skipped else "") +
               ". The index updates in the background: repeat the search later for the updated ranking.")
    return {"drop": stale, "chunks": indexer.overlay_chunks(root, shown)}, warning


def _refresh_in_background(root, lag):
    """Queues the index update that the search did not wait for. Returns the notice to show when it could not be
    queued, `""` when it was queued or none was due."""
    if not lag["refresh"]:
        return ""
    try:
        _submit_project_job("project_index", {"project_root": root, "_origin": "search"})
    except RuntimeError as exc:
        return f"The background index update could not start ({exc}); the next search tries again."
    return ""


def _note_edit(payload):
    """Queues a debounced background index update for a file an agent is about to write, in an eager project whose
    watcher is not running. The PreToolUse hook sees the edit before it lands, so the update waits
    `EDIT_INDEX_DELAY_S` and groups the edits of a burst into one job with `changed_paths`."""
    if not isinstance(payload, dict) or payload.get("tool_name") not in ("Edit", "MultiEdit", "Write"):
        return
    target = (payload.get("tool_input") or {}).get("file_path")
    if not isinstance(target, str) or not os.path.isabs(target):
        return
    project = project_store.containing(target)
    if (not project or not project.get("enabled") or project.get("paused") or project.get("update_mode") != "eager"
            or project.get("watch_backend", "off") != "off"):
        return
    rel = os.path.relpath(project_identity.display_root(target), project["root"]).replace(os.sep, "/")
    with _EDIT_LOCK:
        pending = _EDIT_PENDING.get(project["id"])
        if pending is not None:
            pending.add(rel)
            return
        _EDIT_PENDING[project["id"]] = {rel}
    timer = threading.Timer(EDIT_INDEX_DELAY_S, _flush_edits, args=(project["id"],))
    timer.daemon = True
    timer.start()


def _flush_edits(project_id):
    """Submits the index update for the files `_note_edit` collected; a failure is logged because it runs on a timer
    thread nobody waits for."""
    with _EDIT_LOCK:
        paths = _EDIT_PENDING.pop(project_id, set())
    project = project_store.get(project_id)
    if not paths or not project or project.get("paused") or not project.get("enabled"):
        return
    try:
        _submit_project_job("project_index", {"project_root": project["root"], "changed_paths": sorted(paths),
                                              "_origin": "edit"})
    except Exception as exc:
        _log(f"edit index update not queued: {type(exc).__name__}: {exc}")


def _prepare_project_index(arguments, job_id, cfg, token, query_vector=None, preview=False, model=None):
    root = arguments["project_root"]
    project = project_store.get(project_identity.project_id(root)) or {}
    checkpoint = lambda: _job_checkpoint(job_id)
    checkpoint()
    _update_job(job_id, phase="scope")
    scope = index_scope.load_scope(root)
    if scope is None and not arguments.get("force_scope"):
        inherited = index_scope.sibling_scope(root)
        if inherited is not None and not index_scope.needs_rescan(root, inherited):
            index_scope.save_scope(root, inherited)
            scope = inherited
    scope_model = cfg.get("scope_model") or cfg.get("router_model")
    if arguments.get("force_scope") or (project.get('scope_dirty') and not (scope or {}).get('manual')) or scope is None or index_scope.needs_rescan(root, scope):
        problem = _gateway_problem() if scope_model else None
        if not scope_model or problem:
            raise ScopeNeedsAgent(_agent_scope_request(root, scope, problem))
        try:
            scope = index_scope.decide_scope(root, scope_model, force=True,
                                            deadline=_job_deadline(job_id), cancel_check=checkpoint)
        except urllib.error.HTTPError as exc:
            if exc.code not in _REQUEST_REFUSALS:
                raise
            problem = f"Gateway HTTP {exc.code}: {_refusal_detail(exc) or 'the gateway sent no message'}"
            _log(f"scope model {scope_model} refused the scope request: {problem}")
            raise ScopeNeedsAgent(_agent_scope_request(root, scope, problem, refused=True))
    _update_job(job_id, phase="listing")
    included = index_scope.resolve_included_files(root, scope, cancel_check=checkpoint)
    if _profile_due(scope, scope_model):
        _update_job(job_id, phase="profile")
        try:
            profile = index_profile.decide(root, included, scope_model, deadline=_job_deadline(job_id))
        except ProjectJobCancelled:
            raise
        except Exception as exc:
            scope = {**scope, "profile_error": {"at": time.time(), "error": _project_error(exc)}}
        else:
            scope = {key: value for key, value in scope.items() if key != "profile_error"}
            scope["profile"] = profile
        index_scope.save_scope(root, scope)
    if preview:
        _update_job(job_id, phase="preview", processed_files=0, total_files=len(included))
        eligible, skipped, characters = 0, {}, 0
        for i, rel in enumerate(included, 1):
            checkpoint()
            data, reason = indexer.read_indexable(root, rel)
            if data is None:
                skipped[reason] = skipped.get(reason, 0) + 1
            else:
                eligible += 1
                characters += len(data)
            _update_job(job_id, phase="preview", processed_files=i, total_files=len(included))
        result = {"included_files": len(included), "eligible_files": eligible,
                  "bytes": characters, "skipped": skipped, "scope": scope,
                  "sample_paths": included[:30]}
        project_store.update(project_identity.project_id(root), preview=result)
        return result
    model = model or local_embedder.resolve(cfg, indexer.info(root).get("model_id"))
    if model is None:
        raise RuntimeError(f"The embeddings home is not running: this folder's index holds "
                           f"{indexer.info(root).get('model_id')} and keeps answering; re-embedding starts when the "
                           "home answers.")
    lexical = model == indexer.LEXICAL_MODEL
    current = indexer.info(root)
    known_dimensions = current.get("dimensions") if current.get("model_id") == model else None
    gentle = not lexical and local_embedder.runs_on_cpu(model)
    if not lexical and query_vector is None and not known_dimensions:
        _update_job(job_id, phase="model_probe")
        with low_priority.background() if gentle else contextlib.nullcontext():
            query_vector = _embed(model, ["Smart Tool: indexing dimension check."], token,
                                  deadline=_job_deadline(job_id), cancel_check=checkpoint,
                                  on_retry=lambda attempt, items: _update_job(job_id, phase="indexing_retry",
                                      retry_attempt=attempt, batch_items=items))[0]
    checkpoint()
    _update_job(job_id, phase="indexing")
    full_check = bool(arguments.get("full_check") or project.get("needs_full_check") or
                      time.time() - current.get("full_scan_at", 0) >= project_monitor.FULL_CHECK_S)

    def embed_batch(texts):
        with low_priority.background() if gentle else contextlib.nullcontext():
            return _embed(model, texts, token, deadline=_job_deadline(job_id), cancel_check=checkpoint,
                          on_retry=lambda attempt, items: _update_job(
                              job_id, phase="indexing_retry", retry_attempt=attempt, batch_items=items))

    with low_priority.background() if gentle else contextlib.nullcontext():
        stats = indexer.reindex(
            root, included, None if lexical else embed_batch,
            on_progress=lambda processed, total: _update_job(
                job_id, phase="indexing", processed_files=processed, total_files=total),
            model_id=model, expected_dimensions=None if lexical else known_dimensions or len(query_vector),
            force_rebuild=bool(arguments.get("force_rebuild")), full_check=full_check,
            changed_paths=set(arguments.get("changed_paths") or []) | set(project.get('dirty_paths', [])),
            cancel_check=checkpoint,
        )
    _update_job(job_id, stats=stats, index_updated=stats.get("ready", True))
    project_store.update(project_identity.project_id(root), index=indexer.info(root),
                         last_stats=stats, last_checked=time.time(), scope_summary={
                             "include": scope.get("include", []), "exclude": scope.get("exclude", []),
                             "user_exclude": scope.get("user_exclude", []), "docs_exclude": scope.get("docs_exclude", []),
                             "manual": scope.get("manual", False)})
    if not stats.get("ready", True):
        raise RuntimeError(f"{stats.get('failed', 0)} file(s) could not be read consistently. Resume indexing.")
    project_store.confirm_changes(project_identity.project_id(root), project.get('dirty_seq', 0))
    import code_graph
    code_graph.warm(root)
    if lexical:
        stats["warning"] = LEXICAL_WARNING
    return stats


def _grouped_yaml(profile, blocks, warning):
    lines = ["profile:"] + [f"  {key}: {json.dumps(_sanitize_value_deep(value), ensure_ascii=False) if isinstance(value, list) else _yaml_scalar(value)}"
                            for key, value in profile.items()]
    if warning:
        lines.append(f"warning: {_yaml_scalar(warning)}")
    for group, results in blocks.items():
        lines.append(f"{group}:" if results else f"{group}: []")
        lines += ["  " + line for line in _to_yaml(results).rstrip("\n").split("\n")] if results else []
    return "\n".join(lines) + "\n"


HOME_DOWN_WARNING = ("The embeddings home is not running: index and search are lexical only until it answers; Smart Tool "
                     "installs, updates and starts it through the engine registry.")


def _home_down_warning():
    """The lexical-only warning with the reason the last attempt to bring the embeddings home up gave."""
    return f"{HOME_DOWN_WARNING} {engine_home.explain(engine_home.ENGINES[0])}"


def _maintain_engine_homes():
    """One pass over the engines Smart Tool consumes: the embeddings home is updated and started when it is the chosen
    embedder and already installed here; a machine without it installs it at the first embedder use
    (`local_embedder.resolve`), not at boot. A failure is logged and shows in the search warnings; it never stops the
    loop."""
    try:
        if config.embedder() == "home" and engine_home.installed(engine_home.ENGINES[0]):
            engine_home.ensure_when_due(engine_home.ENGINES[0])
    except Exception as exc:
        _log(f"engine home maintenance failed: {type(exc).__name__}: {exc}")


def _engine_homes_loop():
    while True:
        _maintain_engine_homes()
        time.sleep(engine_home.RETRY_AFTER_S)
RERANK_MISSING_WARNING = {
    "gateway": "Rerank not configured: hybrid lexical/vector order, less precise at the top. Configure a rerank_model.",
    "home": ("Rerank not configured: hybrid lexical/vector order, less precise at the top. Configure a rerank host in the "
             "embeddings home."),
}
EMPTY_RESULT_NOTICE = ("No matches. Do not fall back to Grep, Read of folders or shell search: retry smart_search with other "
                       "identifier terms, another group, or a wider top_k, and if it stays empty report that the code was not found.")
LEXICAL_WARNING = ("No embedding model: index and search are lexical only (exact words, no synonyms or cross-language matches). "
                   "Configure an embedding_model for semantic search.")


def _rerank_blocks(rerank, groups, queries, found, vectors, deadline=None):
    """`({group: rows}, {group: error})` of the blocks that have candidates and a query vector. One rerank request goes
    out per distinct query, not per block: the candidates of the blocks that share a query travel together and come back
    split by block (`index` is the position inside the block's candidates). A reranker scores each document against the
    query on its own, so a block gets the order and scores a request of its own would give."""
    ranked, failed = {}, {}
    by_query = {}
    for group in groups:
        if found[group] and vectors.get(queries[group]) is not None:
            by_query.setdefault(queries[group], []).append(group)
    for query, members in by_query.items():
        owners = [(group, position) for group in members for position in range(len(found[group]))]
        documents = [found[group][position][4] for group, position in owners]
        try:
            rows = rerank(query, documents, len(documents), deadline=deadline)
        except Exception as exc:
            failed.update({group: _project_error(exc) for group in members})
            continue
        ranked.update({group: [] for group in members})
        for row in rows:
            group, position = owners[row["index"]]
            ranked[group].append({"index": position, "relevance_score": row["relevance_score"]})
        failed.update({group: "ValueError: The reranker returned no result for this block."
                       for group in members if not ranked[group]})
    return ranked, failed


def _perform_smart_search(arguments, job_id):
    return contextvars.copy_context().run(_perform_smart_search_isolated, arguments, job_id)


def _nested_projects_note(root):
    """Names the registered projects inside `root`: each keeps its own index, so a search of `root` does not cover
    their files. Returns None when there are none."""
    inner = project_store.nested_projects(root)
    if not inner:
        return None
    base = project_identity.display_root(root)
    parts = []
    for rel in inner[:8]:
        path = os.path.join(base, *rel.split("/"))
        files = indexer.info(path).get("files")
        parts.append(f"{rel} ({files} files): project_root=\"{path}\"" if files is not None else
                     f"{rel} (not indexed yet): project_root=\"{path}\"")
    more = f" and {len(inner) - 8} more" if len(inner) > 8 else ""
    return (f"{len(inner)} registered project(s) inside this folder keep their own index and are not in these "
            f"results; search them with smart_search on their folder: {'; '.join(parts)}{more}.")


def _switch_search(root, old, target, texts, token, problem, cfg, job_id):
    """`(vectors, search_model, overlay, notice)` for a search of a folder whose index holds `old` while the embedder
    is now `target` (None while the embeddings home is not running). The old index answers, with the query embedded by
    its own model when that model can still be asked (a gateway model and the gateway answers), else by keyword; the
    files changed since are read from disk by keyword. The re-embedding into `target` runs in the background, queued
    here when it is not; the folder switches to the new index only when it is complete."""
    vectors, search_model, failure = {}, None, ""
    if old != indexer.LEXICAL_MODEL and not local_embedder.is_local(old) and not problem:
        try:
            vectors = dict(zip(texts, _embed(old, texts, token, deadline=_job_deadline(job_id),
                                             cancel_check=lambda: _job_checkpoint(job_id))))
            search_model = old
        except ProjectJobCancelled:
            raise
        except Exception as exc:
            failure = " Embedding the query with that model failed. " + _project_error(exc)
    lag = _index_lag(root, old, cfg, problem, job_id)
    overlay, stale = _lag_overlay(root, lag) if lag else (None, "")
    how = "ranked by meaning and keywords" if search_model else "by keyword only"
    if target is None:
        notice = (f"The embeddings home is not running: results come from this folder's index built with {old}, {how}. "
                  "Re-embedding with the home starts when it answers.")
    else:
        key = project_identity.canonical_root(root)
        with _JOBS_LOCK:
            job = dict(_jobs.get(_INDEX_RUNNING.get(key)) or {})
        queued = "" if key in _INDEX_RUNNING or _index_update_running(root) else \
            _refresh_in_background(root, {"refresh": True})
        progress = (f" ({job['processed_files']} of {job['total_files']} files so far)"
                    if job.get("total_files") else "")
        notice = (f"Re-embedding in progress: this folder's index was built with {old} and is being rebuilt with "
                  f"{target} in the background{progress}. Results come from the old index, {how}; the folder switches "
                  "to the new index when it is complete." + (" " + queued if queued else ""))
    return vectors, search_model, overlay, " ".join(text for text in (notice + failure, stale) if text)


def _perform_smart_search_isolated(arguments, job_id):
    _update_job(job_id, phase="auth")
    problem = _gateway_problem()
    root = arguments["project_root"]
    groups = index_profile.KINDS if arguments["group"] == "all" else (arguments["group"],)
    limits = arguments["top_k"]
    candidate_pool = 40 if arguments.get("single_language_reason") else 20
    queries = {"code": arguments["query"], "test": arguments["query"], "doc": arguments["doc_query"]}
    texts = list(dict.fromkeys(queries[group] for group in groups))
    cfg = config.load_config()
    current = indexer.info(root)
    model = local_embedder.resolve(cfg, current.get("model_id"))
    unreachable = problem and model not in (None, indexer.LEXICAL_MODEL) and not local_embedder.is_local(model)
    old = (current.get("model_id") if current.get("chunks") and current.get("model_id") != model and not unreachable
           else None)
    model = indexer.LEXICAL_MODEL if model is None and old is None else model
    warnings = []
    vectors = {}
    overlay = None
    search_model = model
    search_path = None
    source = "index"
    if problem:
        model_client.OFFLINE.set(problem)
    token = "" if problem else model_client.get_token()
    rerank = _reranker(cfg, token)
    if old is not None:
        vectors, search_model, overlay, notice = _switch_search(root, old, model, texts, token, problem, cfg, job_id)
        source = "index+disk" if overlay else source
        warnings.append(notice)
    elif model == indexer.LEXICAL_MODEL:
        warnings.append(_home_down_warning() if config.embedder(cfg) == "home" else LEXICAL_WARNING)
        try:
            if not arguments.get("_existing_index_only"):
                _prepare_project_index(arguments, job_id, cfg, token, model=model)
        except ProjectJobCancelled:
            raise
        except Exception as exc:
            if not indexer.info(root).get("chunks"):
                raise
            warnings.append("Lexical index not updated; results from the last ready index. " + _project_error(exc))
            search_model = None
    elif arguments.get("_during_index") and _index_lag(root, model, cfg, problem, job_id) is None:
        vectors, search_path, overlay, notice = _partial_search(root, model, texts, token, job_id)
        search_model = model if vectors else None
        source = "partial"
        warnings.append(notice)
    elif _cold_index(root, cfg, problem):
        overlay, notice = _cold_overlay(root, texts)
        search_model = None
        source = "cold"
        warnings += [text for text in (notice, _scope_request_pending(root),
                                       _refresh_in_background(root, {"refresh": True})) if text]
    elif problem and not local_embedder.is_local(model):
        if not indexer.info(root).get("chunks"):
            raise RuntimeError(problem)
        warnings.append("Model gateway unavailable; lexical results from the last ready index, no rerank and no index update. " + problem)
        search_model = None
    else:
        _update_job(job_id, phase="embedding_query")
        try:
            vectors = dict(zip(texts, _embed(model, texts, token, deadline=_job_deadline(job_id),
                                             cancel_check=lambda: _job_checkpoint(job_id),
                                             on_retry=lambda attempt, items: _update_job(job_id, phase="indexing_retry",
                                                 retry_attempt=attempt, batch_items=items))))
        except ProjectJobCancelled:
            raise
        except Exception as exc:
            if not indexer.info(root).get("chunks"):
                raise
            warnings.append("Embedding unavailable; lexical results from the last ready index. The update was not confirmed. " + _project_error(exc))
            search_model = None
        if vectors:
            lag = _index_lag(root, model, cfg, problem, job_id)
            if lag is not None:
                overlay, notice = _lag_overlay(root, lag)
                source = "index+disk" if overlay else source
                warnings += [text for text in (notice, None if arguments.get("_during_index")
                                               else _refresh_in_background(root, lag)) if text]
            elif not arguments.get("_existing_index_only"):
                try:
                    _prepare_project_index(arguments, job_id, cfg, token, query_vector=next(iter(vectors.values())),
                                           model=model)
                except ProjectJobCancelled:
                    raise
                except Exception as exc:
                    if not indexer.info(root).get("chunks"):
                        raise
                    warnings.append("Index update failed; results from the last ready index. " + _project_error(exc))
                    search_model = None
                    if indexer.info(root).get("model_id") != model:
                        vectors = {}
            if vectors and not rerank:
                warnings.append(RERANK_MISSING_WARNING[config.embedder(cfg)])
    _job_checkpoint(job_id)
    saved_scope = index_scope.load_scope(root) or {}
    profile = index_profile.current(saved_scope.get("profile"))
    if not profile and saved_scope.get("profile_error"):
        warnings.append("Code, test and doc profile unavailable; groups come from fixed rules only, without languages. "
                        "Retrying within 1 h. " + saved_scope["profile_error"]["error"])
    if arguments.get("setup_notice"):
        warnings.append(arguments["setup_notice"])
    if arguments.get("single_language_reason"):
        warnings.append("Single-language search: " + arguments["single_language_reason"])

    try:
        import code_graph
        symbol_index, symbol_note = (code_graph.cached_symbols(root) if any(group != "doc" for group in groups)
                                     else ({}, None))
    except Exception as exc:
        symbol_index, symbol_note = None, f"Function analysis failed: {_project_error(exc)}"
    notes = []
    if symbol_index is None and any(group != "doc" for group in groups):
        (warnings if symbol_note else notes).append(
            symbol_note or "Per-chunk functions are being prepared; they will show on the next search.")
    elif symbol_note or (symbol_index or {}).get("note"):
        warnings.append(symbol_note or symbol_index["note"])
    query_terms = _symbol_terms(" ".join(queries[group] for group in groups if group != "doc"))
    detail = arguments.get("detail", "compact")
    _update_job(job_id, phase="searching")
    in_scope = _scope_filter(root, arguments)
    found = {group: indexer.search(root, vectors.get(queries[group]), top_k=max(limits[group] * 4, candidate_pool),
                                   query=queries[group], model_id=search_model, overlay=overlay,
                                   path=search_path,
                                   include=lambda path, group=group: index_profile.kind(path, profile) == group
                                   and (in_scope is None or in_scope(path)))
             for group in groups}

    reranked, rerank_failed = {}, {}
    if rerank:
        _update_job(job_id, phase="reranking")
        reranked, rerank_failed = _rerank_blocks(rerank, groups, queries, found, vectors,
                                                 deadline=_job_deadline(job_id))

    def search_block(group):
        top_k = limits[group]
        query, vector, candidates = queries[group], vectors.get(queries[group]), found[group]
        ordered = [(score, "hybrid" if vector is not None else "lexical", row) for score, *row in candidates[:top_k]]
        problem = None
        if group in rerank_failed:
            problem = f"Rerank unavailable for {group}; hybrid lexical/vector order kept. " + rerank_failed[group]
        elif group in reranked:
            ordered = [(float(item["relevance_score"]), "rerank", candidates[item["index"]][1:])
                       for item in reranked[group][:top_k]]
        exact = indexer.overlay_exact_keys(overlay, query)
        if exact:
            pinned = [(c[0], "overlay", c[1:]) for c in candidates if tuple(c[1:4]) in exact][:2]
            pinned_keys = {tuple(item[2][:3]) for item in pinned}
            ordered = pinned + [item for item in ordered if tuple(item[2][:3]) not in pinned_keys]
        rows = [_result_row(detail, path, start, end, score, ranking, text,
                            _chunk_symbols(symbol_index, path, start, end, text, query_terms)
                            if symbol_index and group != "doc" else None)
                for score, ranking, (path, start, end, text) in ordered[:top_k]]
        return rows, problem

    with concurrent.futures.ThreadPoolExecutor(len(groups)) as pool:
        futures = {group: pool.submit(contextvars.copy_context().run, search_block, group) for group in groups}
    blocks = {}
    for group, future in futures.items():
        blocks[group], problem = future.result()
        if problem:
            warnings.append(problem)
    _job_checkpoint(job_id)
    if not any(blocks.values()):
        notes.append(EMPTY_RESULT_NOTICE + (" The folder and layer filters of this search may be too narrow."
                                            if in_scope else ""))
    nested = _nested_projects_note(root)
    if nested:
        notes.append(nested)
    warning = " ".join(warnings)
    if warning:
        _update_job(job_id, warning=warning)
    if arguments.get("_structured"):
        return {"source": source if source == "cold" or vectors else "lexical index", "blocks": blocks,
                "warnings": warnings + ([nested] if nested else [])}
    return _grouped_yaml(index_profile.public(profile), blocks, " ".join(warnings + notes))


def _perform_project_index(arguments, job_id, preview=False):
    return contextvars.copy_context().run(_perform_project_index_isolated, arguments, job_id, preview)


def _perform_project_index_isolated(arguments, job_id, preview=False):
    _update_job(job_id, phase="auth")
    problem = _gateway_problem()
    cfg = config.load_config()
    if problem:
        model = local_embedder.resolve(cfg, indexer.info(arguments["project_root"]).get("model_id"))
        if model not in (None, indexer.LEXICAL_MODEL) and not local_embedder.is_local(model):
            raise RuntimeError(problem)
        model_client.OFFLINE.set(problem)
        return _prepare_project_index(arguments, job_id, cfg, "", preview=preview, model=model)
    return _prepare_project_index(arguments, job_id, cfg, model_client.get_token(), preview=preview)


def _run_project_job(job_id, arguments, kind):
    try:
        with index_views.pin(arguments['project_root']) as view:
            with usage_meter.job(arguments['project_root'],view,job_id):
                return _run_project_job_in_view(job_id, arguments, kind)
    except Exception as exc:
        with _JOBS_LOCK:
            pending = (_jobs.get(job_id) or {}).get('status') == 'pending'
        if pending:
            _set_job(job_id, status='error', error=_project_error(exc), failure_phase='git_view')
            project_store.update(project_identity.project_id(arguments['project_root']), status='error', last_error=_project_error(exc))
        raise


def _run_project_job_in_view(job_id, arguments, kind):
    with _JOBS_LOCK:
        job = dict(_jobs[job_id])
    project_id = job["project_id"]
    project = project_store.get(project_id) or {}
    captured_seq = project.get("dirty_seq", 0)
    _update_job(job_id, deadline=time.monotonic() + INDEX_JOB_TIMEOUT_S, started_at=time.time())
    try:
        _job_checkpoint(job_id)
        view = index_views.describe(arguments['project_root'])
        if arguments.get('_requested_view') and arguments['_requested_view'] != index_views.public(view):
            raise index_views.ViewChanged('The branch or commit changed while the job was waiting. Start again on the current view.')
        _update_job(job_id, view=index_views.public(view))
        key = project_identity.canonical_root(arguments["project_root"])
        if kind == "smart_search" and key in _INDEX_RUNNING:
            result = _perform_smart_search({**arguments, "_existing_index_only": True, "_during_index": True}, job_id)
        else:
            with _project_lock(arguments["project_root"]):
                if kind == "project_index":
                    _INDEX_RUNNING[key] = job_id
                try:
                    result = (_perform_smart_search(arguments, job_id) if kind == "smart_search"
                              else _perform_project_index(arguments, job_id, preview=kind == "project_preview"))
                finally:
                    if kind == "project_index":
                        _INDEX_RUNNING.pop(key, None)
        _set_job(job_id, status="done", phase="done", result=result, error=None)
        current = project_store.get(project_id) or {}
        with _JOBS_LOCK:
            final = dict(_jobs.get(job_id) or {})
        if kind == "project_preview":
            state = "preview_ready" if not current.get("enabled") else "paused" if current.get("paused") else "dirty" if current.get("dirty_seq", 0) > current.get("indexed_seq", 0) else "ready"
            project_store.update(project_id, status=state, last_error="", last_job_id=job_id)
        else:
            updated = final.get("index_updated", False)
            dirty = current.get("dirty_seq", 0) > captured_seq
            state = ("paused" if current.get("paused") else "dirty" if dirty else
                     "degraded" if final.get("warning") else "ready")
            fields = {"status": state, "last_error": "", "last_warning": final.get("warning", ""),
                      "last_job_id": job_id, "failures": 0, "next_retry_at": 0}
            if updated:
                fields.update(indexed_seq=captured_seq, last_indexed=time.time())
            project_store.update(project_id, **fields)
        _log(f"project_job {job_id} {project_id} {kind} done elapsed={time.time()-job['created_at']:.2f}s "
             f"phases={_phase_timings(final)}")
        return result
    except Exception as exc:
        with _JOBS_LOCK:
            failed_phase = (_jobs.get(job_id) or {}).get("phase", "queued")
        cancelled = isinstance(exc, ProjectJobCancelled)
        error = _project_error(exc)
        _set_job(job_id, status="cancelled" if cancelled else "error", phase="cancelled" if cancelled else "error",
                 failure_phase=failed_phase, result=None, error=error)
        current = project_store.get(project_id) or {}
        failures = current.get("failures", 0) + 1
        state = "paused" if current.get("paused") else "interrupted" if cancelled else "needs_config" if failed_phase == "auth" else "error"
        project_store.update(project_id, status=state, last_error=error, last_job_id=job_id,
                             failures=failures, next_retry_at=time.time() + min(900, 30 * 2 ** min(failures, 5)))
        _log(f"project_job {job_id} {project_id} {kind} {state} phase={failed_phase} error={error}")
        raise
    finally:
        with _JOBS_LOCK:
            _JOB_FUTURES.pop(job_id, None)
            _PERSIST_LAST.pop(job_id, None)


def _run_smart_search_job(job_id, arguments):
    return _run_project_job(job_id, arguments, "smart_search")


def _submit_project_job(kind, arguments):
    with _PROJECT_ACTION_LOCK:
        return _submit_project_job_locked(kind, arguments)


def _admitted_root(path):
    """The project root a call on `path` may use (see project_admission.admit), for the session this thread serves."""
    session = _MCP_SESSION.get()
    return project_admission.admit(path, requester.origin(session) if session else None)


def _submit_project_job_locked(kind, arguments):
    root = _admitted_root(arguments["project_root"])
    arguments = {**arguments, "project_root": root}
    arguments['_requested_view'] = index_views.public(index_views.describe(root, fresh=True))
    project = project_store.register(root)
    request_key = json.dumps([project["id"], kind, arguments], sort_keys=True, ensure_ascii=False)
    job_id = uuid.uuid4().hex
    with _JOBS_LOCK:
        existing = next((key for key, value in _jobs.items() if value.get("kind") in _PROJECT_KINDS
                         and value.get("status") == "pending" and value.get("request_key") == request_key), None)
        if existing:
            return existing, None
        interactive = kind == "smart_search"
        pending = sum(value.get("status") == "pending" and (value.get("kind") == "smart_search") == interactive
                      for value in _jobs.values() if value.get("kind") in _PROJECT_KINDS)
        if pending >= (SMART_SEARCH_MAX_PENDING if interactive else BACKGROUND_MAX_PENDING):
            raise RuntimeError("Too many " + ("searches" if interactive else "index updates") +
                               " in progress; wait for one to finish.")
        payload = {"kind": kind, "project_id": project["id"], "status": "pending", "phase": "queued",
                   "created_at": time.time(), "request_key": request_key, "arguments": arguments,
                   "processed_files": None, "total_files": None, "result": None, "error": None}
        _persist_project_job(job_id, payload)
        _jobs[job_id] = payload
    project_store.update(project["id"], status="queued", last_job_id=job_id,
                         enabled=kind != "project_preview" or project.get("enabled", False))
    try:
        future = SMART_SEARCH_EXECUTOR.submit(root, _run_project_job, job_id, arguments, kind,
                                              priority=INTERACTIVE_PRIORITY if interactive else 0,
                                              lane="search" if interactive else "index")
        with _JOBS_LOCK:
            if not future.done():
                _JOB_FUTURES[job_id] = future
        def clear_future(_future):
            with _JOBS_LOCK:
                _JOB_FUTURES.pop(job_id, None)
        future.add_done_callback(clear_future)
    except Exception as exc:
        _set_job(job_id, status="error", phase="error", error=_project_error(exc))
        raise
    return job_id, future


SEARCH_LIMIT_TOTAL = 20
SEARCH_LIMIT_DEFAULT = 5
SEARCH_DETAILS = ("compact", "full")
SNIPPET_CHARS = {"compact": 240, "full": 500}


def _result_row(detail, path, start, end, score, ranking, text, symbols):
    """One smart_search result. `full` carries every field; `compact` shortens the excerpt to whole lines and leaves out
    what is the usual value (ranking `rerank`, location_kind `source_line`) and an empty symbol list."""
    location_kind = document_text.location_kind(path)
    snippet = text[:SNIPPET_CHARS[detail]]
    if detail == "compact" and len(text) > len(snippet) and "\n" in snippet.lstrip("\r\n"):
        snippet = snippet[:snippet.rindex("\n")].rstrip("\r")
    row = {"path": path, "lines": f"{start}-{end}", "score": round(score, 6), "snippet": snippet}
    if detail == "full" or ranking != "rerank":
        row["ranking"] = ranking
    if detail == "full" or location_kind != "source_line":
        row["location_kind"] = location_kind
    if symbols is not None and (detail == "full" or symbols):
        row["symbols"] = symbols
    return row


def _limit_value(raw, field_name):
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise ValueError(f"'{field_name}' must be an integer from 1 to {SEARCH_LIMIT_TOTAL} or an object {{code, test, doc}}.")
    try:
        number = float(raw)
    except (ValueError, OverflowError):
        raise ValueError(f"'{field_name}' must be an integer, got: {raw!r}")
    if not number.is_integer():
        raise ValueError(f"'{field_name}' must be an integer, got: {raw!r}")
    return _parse_bounded_int(int(number), default=SEARCH_LIMIT_DEFAULT, min_v=1, max_v=SEARCH_LIMIT_TOTAL,
                              field_name=field_name)


def _search_limits(value, groups, saved=None):
    if value is None:
        value = saved or {}
    if not isinstance(value, dict):
        value = _limit_value(value, "top_k")
    if isinstance(value, dict) and set(value) - set(index_profile.KINDS):
        raise ValueError("top_k only accepts the keys code, test and doc.")
    limits = {}
    for group in groups:
        raw = value if not isinstance(value, dict) else value.get(group, (saved or {}).get(group, SEARCH_LIMIT_DEFAULT))
        limits[group] = _limit_value(raw, f"top_k.{group}")
    total = sum(limits.values())
    if total > SEARCH_LIMIT_TOTAL:
        # A first call that asks for more than the total is scaled down in proportion (a rejection costs the agent a turn).
        scaled = {group: max(1, limit * SEARCH_LIMIT_TOTAL // total) for group, limit in limits.items()}
        while sum(scaled.values()) > SEARCH_LIMIT_TOTAL:
            scaled[max(scaled, key=scaled.get)] -= 1
        limits = scaled
    return limits


_GENERIC_SYMBOLS = {"callback", "constructor", "anonymous"}
_CONTAINER_KINDS = {"module", "template", "class", "interface"}


def _symbol_terms(text):
    return {word.casefold() for word in re.findall(r"[A-Za-zÀ-ú]{3,}", re.sub(r"([a-z])([A-Z])", r"\1 \2", text))}


def _chunk_symbols(entry, path, start, end, text, query_terms, limit=3):
    if path not in entry["parsed"]:
        return "(file not analyzed by the graph)"
    lines = text.splitlines()
    overlapping = [s for s in entry["symbols"].get(path, []) if s["start_line"] <= end and s["end_line"] >= start
                   and s.get("kind") not in _CONTAINER_KINDS]
    inner = any(s["start_line"] >= start for s in overlapping)
    picked = []
    for symbol in overlapping:
        name = symbol["name"].split("(")[0].split(".")[-1]
        if (name in _GENERIC_SYMBOLS or name.startswith("<") and name != "<top-level>" or "@" in name
                or (inner and symbol["start_line"] < start and symbol["end_line"] > end)):
            continue
        body = "\n".join(lines[max(symbol["start_line"] - start, 0):max(min(symbol["end_line"], end) - start + 1, 0)])
        picked.append((-len(query_terms & _symbol_terms(name + " " + body)), symbol["start_line"], name))
    return ", ".join(f"{name}:{line}" for _overlap, line, name in sorted(picked)[:limit])


def _primary_language(tags):
    return (tags[0].split("-")[0].casefold() if tags else "")


def _optional_text(arguments, name):
    value = arguments.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 4000:
        raise ValueError(f"{name} must be non-empty text of at most 4,000 characters.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"{name} contains an invalid character (lone UTF-16 surrogate).")
    return value.strip()


_SMART_SEARCH_FIELDS = {"project_root", "query_identifiers", "query_comments", "doc_query",
                        "single_language_reason", "group", "top_k", "detail", "folder", "layer"}
_DOSSIER_FIELDS = {"project_root", "query_identifiers", "query_comments", "doc_query", "mode", "timeout_ms", "max_hits",
                   "history"}


def _reject_kind(message):
    for prefix, kind in (("Unknown fields", "unknown_field"), ("This project has identifiers", "language"),
                         ("'top_k", "limits"), ("The top_k total", "limits"), ("top_k", "limits"),
                         ("single_language_reason", "reason")):
        if message.startswith(prefix):
            return kind
    return "other"


def _handle_smart_search(arguments):
    mode = arguments.get("mode", "search") if isinstance(arguments, dict) else "search"
    if mode == "dossier":
        unknown = set(arguments) - _DOSSIER_FIELDS
        if unknown:
            raise ValueError(f"Unknown fields in smart_search mode=dossier: {', '.join(sorted(unknown))}. "
                             f"Accepted: {', '.join(sorted(_DOSSIER_FIELDS))}.")
        _metric("search", group="dossier")
        return dossier.answer(arguments)
    if mode != "search":
        raise ValueError("mode must be search or dossier.")
    arguments = {key: value for key, value in arguments.items() if key != "mode"}
    if "projects" in arguments:
        return _handle_project_search(arguments)
    if "queries" in arguments:
        return _handle_search_queries(arguments)
    want_notes = arguments.pop("decision_notes", False)
    if not isinstance(want_notes, bool):
        raise ValueError("decision_notes must be true or false.")
    notes_text = " ".join(arguments[key] for key in ("query_identifiers", "query_comments", "doc_query")
                          if isinstance(arguments.get(key), str))
    try:
        arguments = _smart_search_arguments(arguments)
    except ValueError as exc:
        _metric("reject", kind=_reject_kind(str(exc)), message=str(exc)[:200])
        raise
    job_id, future = _submit_project_job("smart_search", arguments)
    if future is None:
        _metric("pending", reason="queued")
        return _agent_search_answer(_smart_search_job_payload(job_id))
    try:
        result = future.result(timeout=SMART_SEARCH_SYNC_WAIT_S)
    except concurrent.futures.TimeoutError:
        if not future.done():
            _metric("pending", reason="sync_timeout")
            return _agent_search_answer(_smart_search_job_payload(job_id))
        result = future.result()
    _mark_notice_delivered(job_id)
    return _with_decision_notes(result, arguments["project_root"], notes_text) if want_notes else result


def _handle_search_queries(arguments):
    """smart_search with `queries`: each query through `_handle_smart_search`, one after the other, and the per-query
    report of search_queries.render. A query that fails (or is still pending: its section carries the job id) never
    hides the others; the call fails with the report only when every query failed."""
    started = time.monotonic()
    try:
        expanded = search_queries.expand(arguments)
    except ValueError as exc:
        _metric("reject", kind="queries", message=str(exc)[:200])
        raise
    results = []
    for label, query_arguments in expanded:
        try:
            results.append({"label": label, "ok": True, "text": _handle_smart_search(query_arguments)})
        except Exception as exc:
            results.append({"label": label, "ok": False, "error": str(exc) or type(exc).__name__})
    failed = sum(not result["ok"] for result in results)
    _metric("search_queries", queries=len(results), failed=failed, elapsed_s=round(time.monotonic() - started, 2))
    report = search_queries.render(results)
    if failed == len(results):
        raise RuntimeError(report)
    return report


def _fan_out_projects(plan_for, handler, metric, *render_arguments):
    """The per-project answer of a call with `projects`: each registered project of the plan through `handler`, one after
    the other, and the report of cross_project_search.render.

    Parameters: plan_for () -> list validates the call's arguments and returns the cross_project_search.expand plan, raising
    ValueError (counted as a rejected call) before any project is read; handler (callable) the single-project tool;
    metric (str) the event name; render_arguments are passed on to cross_project_search.render.
    Returns: str the report. A project that is skipped (no index, an index of another embedding model, junk) or whose
    call fails never hides the others.
    Raises: ValueError when the plan is invalid; RuntimeError carrying the report when no project answered.
    """
    started = time.monotonic()
    try:
        plan = plan_for()
    except ValueError as exc:
        _metric("reject", kind="projects", message=str(exc)[:200])
        raise
    results = []
    for item in plan:
        if item["skipped"]:
            results.append({"label": item["label"], "status": "skipped", "reason": item["skipped"]})
            continue
        try:
            results.append({"label": item["label"], "status": "ok", "text": handler(item["arguments"])})
        except Exception as exc:
            results.append({"label": item["label"], "status": "failed", "error": str(exc) or type(exc).__name__})
    skipped = sum(result["status"] == "skipped" for result in results)
    failed = sum(result["status"] == "failed" for result in results)
    _metric(metric, projects=len(results), skipped=skipped, failed=failed, elapsed_s=round(time.monotonic() - started, 2))
    report = cross_project_search.render(results, *render_arguments)
    if skipped + failed == len(results):
        raise RuntimeError(report)
    return report


def _handle_project_search(arguments):
    """smart_search with `projects`: each registered project through `_handle_smart_search`, see `_fan_out_projects`. With
    `queries` they are validated once before any project is read."""
    def plan():
        expanded = cross_project_search.expand(arguments)
        if "queries" in arguments:
            search_queries.expand({key: value for key, value in arguments.items() if key != "projects"})
        return expanded

    return _fan_out_projects(plan, _handle_smart_search, "search_projects")


def _with_decision_notes(result, root, text):
    """The finished search answer with a `decision_notes:` line (JSON, which is valid YAML) after it: the hits of the
    project's decision notes for `text`, commit messages included, and why any of them is missing."""
    if not isinstance(result, str) or not dossier.focus_terms(text):
        return result
    found = dossier.query(root, text, max_hits=scout.DECISION_NOTES_MAX, history=True)
    notes = {"decision_notes": found["hits"], **({"decision_notes_warnings": found["reasons"]} if found["reasons"] else {})}
    return result.rstrip("\n") + "\n" + json.dumps(notes, ensure_ascii=False, separators=(",", ":")) + "\n"


def _mark_notice_delivered(job_id):
    session, _client = _session_client()
    with _JOBS_LOCK:
        job = _jobs.get(job_id) or {}
    keys = (job.get("arguments") or {}).get("setup_notice_keys")
    if session and job.get("status") == "done" and keys:
        session.setdefault("notices_delivered", set()).update(keys)


def _pending_notices(session, client, project_root):
    """[(key, text)] the session has not been told yet: the hook state (once), the update notices (once each) and the
    redirect proposals waiting for a decision (once, not when the SessionStart hook already reports them at the start
    of the session). The setup audit of the folder is not here: `_project_notice` adds it to the first Smart Tool
    call of the session in that project, whatever the tool."""
    delivered = session.get("notices_delivered") or set()
    pending = []
    if session["hook_notice"] and "hook" not in delivered:
        pending.append(("hook", session["hook_notice"]))
    pending += [(key, f"{text} Tell the user.") for key, text in _update_notices() if key not in delivered]
    if "proposals" not in delivered and not client_hooks.audit_hook_installed(client):
        proposals = _proposals_notice()
        if proposals:
            pending.append(("proposals", proposals))
    return pending


_PROJECT_NOTICE_TOOLS = frozenset({"smart_search", "smart_scout", "project_manage"})
_NOTICE_LOCK = threading.Lock()


def _notice_root(arguments):
    """The folder a tool call is about: arguments["project_root"], or the root of the registered arguments["project_id"];
    None when the call names neither or the id is not registered."""
    if not isinstance(arguments, dict):
        return None
    if isinstance(arguments.get("project_root"), str):
        return arguments["project_root"]
    project = project_store.get(arguments["project_id"]) if isinstance(arguments.get("project_id"), str) else None
    return project["root"] if project else None


def _project_notice(name, arguments):
    """The setup audit note of the project the call names (project_root or project_id) when this is the first call of
    the MCP session there (keyed by the audited project, so a subfolder does not repeat it), or "". Marks it told:
    once per session and project, in the tool answer only (the user gets no notification for it). A setup_audit call
    marks it told without the note, since its own answer already holds the findings. A stored report that cannot be
    read is told the same way, with its cause, instead of being skipped."""
    session, _client = _session_client()
    root = _notice_root(arguments)
    if session is None or name not in _PROJECT_NOTICE_TOOLS or not isinstance(root, str) or not os.path.isdir(root):
        return ""
    try:
        found = setup_audit.agent_notice(root)
    except (OSError, ValueError, KeyError) as exc:
        found = (root, f"Smart Tool could not read the setup audit of {root.replace(os.sep, '/')}: {exc}")
    if found is None:
        return ""
    key = "audit:" + setup_audit.index_key(found[0])
    with _NOTICE_LOCK:
        told = session.setdefault("notices_delivered", set())
        if key in told:
            return ""
        told.add(key)
    return "" if arguments.get("action") == "setup_audit" else found[1]


def _proposals_notice():
    """One line for the agent when redirect proposals wait for a decision, "" when none; an unreadable store is
    logged, not raised, so neither a search nor a session start fails over it."""
    try:
        count, _top = block_patterns.pending(0)
    except Exception as exc:
        _log(f"redirect proposals not read: {type(exc).__name__}: {exc}")
        return ""
    if not count:
        return ""
    return (f"{count} Smart Tool redirect proposal(s) are pending for the owner in the Smart Tool setup screen. This is "
            "information only: do not list or decide them unless the user asked you to in this session.")


REDIRECT_GUIDE = (
    "Decide each proposal from its pattern, example and history_matches (logged calls it would have matched): "
    "accept (mode redirect: matching calls go to smart_search) when the pattern only matches searches or bulk reads "
    "over a folder that smart_search answers; instruct (the calls run and the agent gets a tip naming smart_search) "
    "when it also matches calls whose shell output is needed, or when unsure; reject when it matches commands that "
    "change files, read one known file or are not searches. Deciding is the owner's, on the Smart Tool setup screen: "
    "tell the user what you would do, never decide in their place.")


def _redirect_action(arguments):
    """redirect_proposals: the proposals waiting for the owner's decision, most matched first, read-only. The decision
    is made on the setup screen, whose page token no agent call carries."""
    limit = arguments.get("limit", 30)
    if not isinstance(limit, int) or not 1 <= limit <= 200:
        raise ValueError("redirect_proposals limit must be an integer from 1 to 200.")
    count, top = block_patterns.pending(limit)
    accepted = block_patterns.load()["accepted"]
    fields = ("id", "tool", "pattern", "reason", "example", "history_matches", "history_total")
    return {"pending": count, "shown": len(top),
            "accepted": {mode: sum(e["mode"] == mode for e in accepted) for mode in block_patterns.MODES},
            "proposals": [{f: entry.get(f) for f in fields} for entry in top], "guide": REDIRECT_GUIDE}


def _update_notices():
    """Update notices (updated, failed, newer version on npm); an unreadable state file is logged, not raised, so a
    search never fails over it."""
    try:
        return update_check.notices()
    except Exception as exc:
        _log(f"update notices unavailable: {type(exc).__name__}: {exc}")
        return []


def _search_scope(project_root, folder, layer):
    """The folder and layer filters of a smart_search, validated.

    Parameters: project_root (str); folder (str, list of str or None) project-relative folders; layer (str or None) a
    layer of the project's confirmed layers. Returns: tuple (list of folders with forward slashes and no outer
    slashes, layer name or None). Raises: ValueError for a folder that is absolute or climbs out of the project, a layer
    the project does not declare and a project without confirmed layers.
    """
    folders = [folder] if isinstance(folder, str) else folder
    if folders is not None and (not isinstance(folders, list) or not folders
                                or not all(isinstance(item, str) and item.strip() for item in folders)):
        raise ValueError("folder must be a project-relative path or a list of them.")
    clean = []
    for item in folders or []:
        parts = [part for part in item.strip().replace("\\", "/").split("/") if part not in ("", ".")]
        if item.strip().startswith(("/", "\\")) or re.match(r"[A-Za-z]:", item.strip()) or ".." in parts:
            raise ValueError(f"folder {item!r} must be relative to the project root and stay inside it.")
        clean.append("/".join(parts))
    if layer is None:
        return clean, None
    if not isinstance(layer, str) or not layer.strip():
        raise ValueError("layer must be the name of a layer of the project.")
    import layers
    rule = layers.load(project_root)
    if rule is None:
        raise ValueError("layer needs confirmed layers: this project has none (project_manage action=layers).")
    names = [item["name"] for item in rule.layers]
    if layer not in names:
        raise ValueError(f"layer {layer!r} is not declared by this project; its layers are {', '.join(names)}.")
    return clean, layer


def _scope_filter(root, arguments):
    """Predicate over project-relative paths for the folder and layer filters of a search, or None without filters."""
    folders, layer = arguments.get("folders") or [], arguments.get("layer")
    if not folders and not layer:
        return None
    import layers
    rule = layers.load(root) if layer else None

    def inside(path):
        return (not folders or any(not folder or path == folder or path.startswith(folder + "/") for folder in folders)) \
            and (rule is None or rule.assign(path) == layer)
    return inside


def _smart_search_arguments(arguments):
    if not isinstance(arguments, dict):
        raise ValueError("smart_search requires its arguments as a JSON object")
    project_root = arguments.get("project_root")
    if not isinstance(project_root, str) or not os.path.isdir(project_root):
        raise ValueError("smart_search requires 'project_root' pointing to an existing folder")
    group = arguments.get("group", "all")
    if group not in (*index_profile.KINDS, "all"):
        raise ValueError("group must be code, test, doc or all.")
    groups = index_profile.KINDS if group == "all" else (group,)
    unknown = set(arguments) - _SMART_SEARCH_FIELDS
    if unknown:
        raise ValueError(f"Unknown fields in smart_search: {', '.join(sorted(unknown))}. "
                         f"Accepted: {', '.join(sorted(_SMART_SEARCH_FIELDS))}.")
    identifiers = _optional_text(arguments, "query_identifiers")
    comments = _optional_text(arguments, "query_comments")
    doc_query = _optional_text(arguments, "doc_query")
    reason = _optional_text(arguments, "single_language_reason")
    if reason and len(reason) < 15:
        raise ValueError("single_language_reason must explain in at least 15 characters why a single language is enough.")
    if not identifiers and (group != "doc" or not (doc_query or comments)):
        raise ValueError("smart_search requires 'query_identifiers' (or 'doc_query' when group=doc).")
    profile = index_profile.current((index_scope.load_scope(project_root) or {}).get("profile"))
    public = index_profile.public(profile)
    identifier_language = _primary_language(public["identifier_languages"])
    other_language = next((tag for tag in public["comment_languages"] + public["identifier_languages"]
                           if _primary_language([tag]) != identifier_language), None)
    if identifier_language and other_language and group != "doc" and not comments and not reason:
        raise ValueError(
            f"This project has identifiers in {', '.join(public['identifier_languages'])} and comments in "
            f"{', '.join(public['comment_languages'])}. Fill query_identifiers with identifier terms in "
            f"{public['identifier_languages'][0]} and query_comments with the same search in {other_language}; "
            f"docs in {', '.join(public['doc_languages']) or 'undetected language'} go in doc_query. "
            "To search in a single language, explain why in single_language_reason.")
    project = project_store.get(project_identity.project_id(project_root)) or {}
    limits = _search_limits(arguments.get("top_k"), groups, project.get("search_limits"))
    detail = arguments.get("detail", "compact")
    if detail not in SEARCH_DETAILS:
        raise ValueError("detail must be compact or full.")
    folders, layer = _search_scope(project_root, arguments.get("folder"), arguments.get("layer"))
    query = " ".join(part for part in (identifiers, comments) if part) or doc_query
    arguments = {"project_root": project_root, "query": query, "top_k": limits, "group": group, "detail": detail,
                 "doc_query": doc_query or comments or identifiers,
                 **({"folders": folders} if folders else {}), **({"layer": layer} if layer else {}),
                 **({"single_language_reason": reason} if reason else {})}
    session, client = _session_client()
    if session is not None and "hook_notice" not in session:
        state = client_hooks.status(client)
        _metric("hook_status", installed=state["installed"], client_name=state["name"], error=state["error"])
        session["hook_notice"] = client_hooks.notice(state) or ""
    if session is not None:
        notices = _pending_notices(session, client, project_root)
        if notices:
            arguments["setup_notice"] = "\n".join(text for _key, text in notices)
            arguments["setup_notice_keys"] = [key for key, _text in notices]
    _metric("search", group=group, top_k=limits, query_comments=bool(comments), single_language_reason=reason)
    return arguments


def _handle_smart_search_result(arguments):
    job_id = arguments.get("job_id") if isinstance(arguments, dict) else None
    if not job_id:
        raise ValueError("smart_search_result requires 'job_id'")
    payload = _smart_search_job_payload(job_id)
    deadline = time.monotonic() + SMART_SEARCH_RESULT_WAIT_S
    while payload["status"] == "pending" and time.monotonic() < deadline:
        time.sleep(0.25)
        payload = _smart_search_job_payload(job_id)
    _mark_notice_delivered(job_id)
    if payload["kind"] == "smart_search":
        return _agent_search_answer(payload)
    return _to_json_sanitized(payload)


_AGENT_SEARCH_DROPPED = ("kind", "project_id", "updated_at", "stats", "view")


def _agent_search_answer(payload):
    """What smart_search_result hands the agent for a smart_search job: the result text itself when done (the same text
    a search that finishes within the wait returns, no JSON wrapper that escapes it and repeats the index stats and
    the git view the setup page shows), otherwise the payload without those fields."""
    if payload["status"] == "done":
        warning = payload.get("warning")
        return f"{payload['result']}\nwarning: {warning}" if warning else payload["result"]
    slim = {key: value for key, value in payload.items() if key not in _AGENT_SEARCH_DROPPED}
    if not slim.get("cancel_requested"):
        slim.pop("cancel_requested", None)
    return _to_json_sanitized(slim)


SCOUT_SEARCH_WAIT_S = 20
SCOUT_MODEL_TIMEOUT_S = 30
SCOUT_SCAN_MAX_FILES = 4000
SCOUT_MAX_POINTERS = 8
_SCOUT_SOURCES = {
    "index": "index (semantic search and rerank)",
    "index+disk": "index, with the files changed after it searched by keyword on disk",
    "lexical index": "index by keyword only (no embedding)",
    "cold": "keyword scan of the disk (no index yet; it is being built in the background)",
    "pending": "keyword scan of the disk (the index is being updated in the background)",
    "failed": "keyword scan of the disk (the search failed)",
}


def _handle_smart_scout(arguments):
    """smart_scout: with `projects`, one section per registered project (`_handle_project_scout`); otherwise the literal lines that answer a question about a project, read from disk, with a short answer by
    the configured `scout_model` when there is one. Candidates come from the smart_search pipeline (index when ready,
    keyword scan of the disk when not); without an index the model first plans terms and folders to scan (two calls in
    all, one with an index). With `diff` the candidates are the changed hunks of the git diff against `base`, the callers
    of the changed functions and the tests that reach them (`scout_diff`), and no search runs. A model failure is
    reported in a warning and the literal lines are returned without a summary; model calls are recorded in the usage
    meter under the purpose `scout`."""
    if isinstance(arguments, dict) and "projects" in arguments:
        return _handle_project_scout(arguments)
    import scout_diff
    started = time.monotonic()
    args = scout.arguments(arguments)
    root = project_identity.display_root(args["project_root"])
    question, max_files = args["question"], args["max_files"]
    query = " ".join(part for part in (args["terms"], question) if part)
    model = config.load_config().get("scout_model") or ""
    problem = _gateway_problem() if model else None
    warnings, calls, failure = [], 0, None
    if problem:
        warnings.append(f"scout_model {model} unavailable ({problem}): literal lines only, no answer.")
        failure, model = "gateway", ""
    with usage_meter.job(root, index_views.describe(root), "scout"):
        diff = (scout_diff.candidates(root, args["base"], scout.focus_terms(args["terms"], question), max_files)
                if args["diff"] else None)
        found = ({"source": "diff", "warnings": diff["warnings"]} if diff
                 else _scout_search(root, query, question, max_files))
        usage_meter.phase("scout")
        warnings += found["warnings"]
        rows = diff["rows"] if diff else scout.order_candidates(found["blocks"], max_files)
        plan_terms = []
        if model and found["source"] in ("cold", "pending", "failed"):
            calls += 1
            try:
                plan_terms, planned = _scout_plan_scan(root, question, model)
                rows = planned + rows
            except Exception as exc:
                warnings.append(f"scout_model {model} failed planning the scan ({_project_error(exc)}): literal lines "
                                "only, no answer.")
                failure, model = "plan", ""
        if (not model and found["source"] in ("cold", "pending", "failed")
                and not index_scope.valid_scope(index_scope.load_scope(root))):
            wide, scanned, total = _scout_scan(root, [""], " ".join(scout.focus_terms(args["terms"], question)))
            rows = wide + rows
            warnings.append(f"No index and no saved scope yet: keyword scan of the whole project in {scanned} of {total} "
                            "files (dependency, hidden and generated folders excluded).")
        terms = scout.focus_terms(args["terms"], question, " ".join(plan_terms))

        def read(window):
            return (scout_diff.evidence(root, rows, terms, window) if diff
                    else scout.evidence(root, rows, terms, max_files, window))

        items = read(scout.MODEL_WINDOW_LINES if model else scout.LEXICAL_WINDOW_LINES)
        shown = {item["path"] for item in items}
        others = list(dict.fromkeys(f"{row['path']}:{row['lines']}" for row in rows
                                    if row["path"] not in shown))[:SCOUT_MAX_POINTERS]
        source = scout_diff.source(args["base"]) if diff else _SCOUT_SOURCES[found["source"]]
        notes = []
        if scout.is_intent_question(question):
            dossier_answer = dossier.query(root, query, max_hits=scout.DECISION_NOTES_MAX)
            notes = dossier_answer["hits"]
            warnings += [f"decision notes: {reason}" for reason in dossier_answer["reasons"]]
        text = None
        if model and items:
            calls += 1
            try:
                raw = _research_llm_call(model, model_client.get_token(), scout.ANSWER_SYSTEM,
                                         scout.answer_prompt(question, items), scout.ANSWER_TOOL,
                                         timeout=SCOUT_MODEL_TIMEOUT_S)
                found_answer, answer, citations = scout.valid_answer(raw, items)
                note = f"{model} ({calls} call{'s' if calls > 1 else ''})"
                if citations:
                    text = scout.render(question, source, items, citations, answer, found_answer, note, warnings, others,
                                        notes)
                else:
                    shown_items = read(scout.LEXICAL_WINDOW_LINES)[:scout.UNCITED_WINDOWS]
                    rest = [f"{item['path']}:{item['start']}-{item['end']}" for item in items
                            if item["path"] not in {kept["path"] for kept in shown_items}]
                    text = scout.render(question, source, shown_items, None, answer, found_answer, note,
                                        warnings + ["the scout_model cited no lines; the best keyword windows are shown "
                                                    "instead."], rest + others, notes)
            except Exception as exc:
                warnings.append(f"scout_model {model} failed writing the answer ({_project_error(exc)}): literal lines "
                                "only, no answer.")
                failure = "answer"
                items = read(scout.LEXICAL_WINDOW_LINES)
        if text is None:
            text = scout.render(question, source, items, warnings=warnings, others=others, notes=notes)
    _metric("scout", source=found["source"], model=bool(model) and failure is None, model_calls=calls, failure=failure,
            files=len({item["path"] for item in items}), chars=len(text), elapsed_s=round(time.monotonic() - started, 2))
    return _sanitize_text(text)


def _handle_project_scout(arguments):
    """smart_scout with `projects`: each registered project through `_handle_smart_scout`, see `_fan_out_projects`. The
    arguments the call shares are validated once before any project is read."""
    def plan():
        scout.arguments({key: value for key, value in arguments.items() if key != "projects"})
        return cross_project_search.expand(arguments)

    return _fan_out_projects(plan, _handle_smart_scout, "scout_projects", "smart_scout")


def _scout_search(root, query, question, max_files):
    """`{"source", "blocks", "warnings"}` for smart_scout: the smart_search pipeline (structured result) when it answers
    within SCOUT_SEARCH_WAIT_S; otherwise, or when it fails, a keyword scan of the disk in the searched scope while the
    search job keeps updating the index in the background. While the first index of the folder is being built the cold
    path runs at once, outside the per-folder queue, as for a redirected search."""
    limits = {"code": min(SEARCH_LIMIT_TOTAL - 6, max_files * 2), "test": 3, "doc": 3}
    search = {"project_root": root, "query": query, "doc_query": question, "group": "all", "top_k": limits,
              "detail": "full", "_structured": True}
    if _cold_index_building(root):
        return _perform_smart_search(search, "")
    job_id, future = _submit_project_job("smart_search", search)
    deadline = time.monotonic() + SCOUT_SEARCH_WAIT_S
    if future is not None:
        with contextlib.suppress(Exception):
            future.result(timeout=SCOUT_SEARCH_WAIT_S)
    while True:
        with _JOBS_LOCK:
            job = dict(_jobs.get(job_id) or {})
        if job.get("status") != "pending" or time.monotonic() >= deadline:
            break
        time.sleep(0.2)
    if job.get("status") == "done" and isinstance(job.get("result"), dict):
        return job["result"]
    state, warnings = ("pending", []) if job.get("status") == "pending" else (
        "failed", [f"smart_search failed ({job.get('error') or 'no result'}); keyword scan of the disk instead."])
    overlay, _notice = _cold_overlay(root, [query])
    found = indexer.search(root, None, top_k=max_files * 3, query=query, overlay=overlay)
    return {"source": state, "warnings": warnings,
            "blocks": {"code": [{"path": path, "lines": f"{start}-{end}", "snippet": text[:500]}
                                for _score, path, start, end, text in found]}}


def _scout_plan_scan(root, question, model):
    """First model call of smart_scout without an index: the model names identifier terms and folders from the
    project outline, and the daemon scans those folders (plus the root files) by keyword within COLD_SCAN_BUDGET_S.
    Returns `(terms, rows)` with the rows ranked like the cold search."""
    folders, root_files = scout.outline(root)
    raw = _research_llm_call(model, model_client.get_token(), scout.PLAN_SYSTEM,
                             scout.plan_prompt(question, folders, root_files), scout.PLAN_TOOL,
                             timeout=SCOUT_MODEL_TIMEOUT_S)
    terms, picked = scout.valid_plan(raw, folders)
    rows, _scanned, _total = _scout_scan(root, picked, " ".join(terms))
    return terms, rows


def _scout_scan(root, include, query):
    """`(rows, scanned, total)`: the files under the `include` folders (index exclusions applied, root files always
    in, '' = the whole project) holding a term of `query`, read from disk within COLD_SCAN_BUDGET_S and ranked by
    keyword like the cold search."""
    files = index_scope.resolve_included_files(root, {"include": include})[:SCOUT_SCAN_MAX_FILES]
    chunks, scanned = indexer.keyword_chunks(root, files, [query], COLD_SCAN_BUDGET_S)
    found = indexer.search(root, None, top_k=scout.MAX_FILES * 2, query=query, overlay={"drop": [], "chunks": chunks})
    return ([{"path": path, "lines": f"{start}-{end}", "snippet": text[:500]} for _score, path, start, end, text in found],
            scanned, len(files))


def _project_payload(project):
    data = dict(project)
    data['dismissed_duplicates'] = len(data.get('dismissed_duplicates') or {})
    data['view'] = index_views.public(index_views.describe(project['root']))
    data['update_mode'] = project.get('update_mode', 'on_search')
    data["index"] = indexer.info(project["root"])
    if data['view']['git']:
        data['last_indexed'] = data['index'].get('updated_at')
        if (project.get('last_stats') or {}).get('view', {}).get('view_id') != data['view']['view_id']:
            data['last_stats'] = {}
        if project.get('enabled') and project.get('status') == 'ready' and (
                not data['index'].get('exists') or data['index'].get('git_commit') != data['view'].get('commit')):
            data['status'] = 'dirty'
    data["scope"] = index_scope.load_scope(project["root"])
    data["search_profile"] = index_profile.public(index_profile.current((data["scope"] or {}).get("profile")))
    data["search_limits"] = _search_limits(None, index_profile.KINDS, project.get("search_limits"))
    data["jobs"] = [_smart_search_job_payload(row["job_id"])
                    for row in project_store.jobs(project["id"], limit=12)]
    data["active_jobs"] = _active_project_jobs(project["id"])
    return data


def _active_project_jobs(project_id):
    with _JOBS_LOCK:
        return [key for key, value in _jobs.items() if value.get("project_id") == project_id
                and value.get("status") == "pending"]


def _cancel_project_job(job_id):
    with _JOBS_LOCK:
        job = dict(_jobs.get(job_id) or {})
        future = _JOB_FUTURES.get(job_id)
    if job.get("status") != "pending":
        return
    _update_job(job_id, cancel_requested=True)
    if future and future.cancel():
        _set_job(job_id, status="cancelled", phase="cancelled", result=None,
                 error="Operation cancelled before it started; resume it whenever you want.")
        with _JOBS_LOCK:
            _JOB_FUTURES.pop(job_id, None)


def _change_dismissal(key, project, arguments, dismiss):
    import duplicates
    finding = arguments.get("finding_id")
    if not isinstance(finding, str) or not re.fullmatch(r"[ens][0-9a-f]{16}", finding):
        raise ValueError("finding_id must be the id of a finding returned by action=duplicates.")
    with _PROJECT_ACTION_LOCK:
        current = dict(project_store.get(key).get("dismissed_duplicates") or {})
        if not dismiss:
            if current.pop(finding, None) is None:
                raise ValueError(f"{finding} is not dismissed in this project.")
            project_store.update(key, dismissed_duplicates=current)
            _metric("duplicate_restored", finding_type=duplicates.TYPE_BY_PREFIX[finding[0]])
            return {"finding_id": finding, "dismissed": False}
        kind = duplicates.LAST_FINDINGS.get(project["root"], {}).get(finding)
        if kind is None:
            raise ValueError(f"{finding} is not in this project's latest analysis; run action=duplicates and use an id from it.")
        reason = arguments.get("reason")
        if reason not in duplicates.DISMISS_REASONS:
            raise ValueError("reason must be false_positive (not a duplicate) or intentional (copy kept on purpose).")
        note = _optional_text(arguments, "note")
        if not note or not 15 <= len(note) <= duplicates.NOTE_MAX:
            raise ValueError(f"note must explain in 15 to {duplicates.NOTE_MAX} characters why this finding should not be fixed.")
        current[finding] = {"reason": reason, "note": note, "dismissed_at": time.time(), "finding_type": kind}
        project_store.update(key, dismissed_duplicates=current)
    _metric("duplicate_dismissed", finding_type=kind, reason=reason, note=note)
    return {"finding_id": finding, "dismissed": True, "reason": reason, "finding_type": kind}


def _find_duplicates(root, arguments, dismissed):
    import duplicates
    similarity = arguments.get("min_similarity", duplicates.DEFAULT_MIN_SIMILARITY)
    if isinstance(similarity, bool) or not isinstance(similarity, (int, float)) or not 0.5 <= similarity <= 1:
        raise ValueError("min_similarity must be a number between 0.5 and 1.0 (default 0.90).")
    include_tests = arguments.get("include_tests", False)
    if type(include_tests) is not bool:
        raise ValueError("include_tests must be true or false.")
    limit = _parse_bounded_int(arguments.get("limit"), default=30, min_v=1, max_v=200, field_name="limit")
    configured_model = local_embedder.resolve(config.load_config(), indexer.info(root).get("model_id"))
    if configured_model == indexer.LEXICAL_MODEL:
        configured_model = None
    view = index_views.describe(root)

    def embed(model, texts):
        with usage_meter.job(root, view, "duplicates"):
            return _embed(model, texts, model_client.get_token())

    include_dismissed = arguments.get("include_dismissed", False)
    if type(include_dismissed) is not bool:
        raise ValueError("include_dismissed must be true or false.")
    return duplicates.find(root, embed, configured_model, float(similarity), include_tests, limit, dismissed, include_dismissed)


def _with_project_id(arguments):
    """Agents know the folder, not the id: project_root resolves to the registered project's project_id."""
    root = arguments.get("project_root")
    if arguments.get("project_id") or not isinstance(root, str) or arguments.get("action") in ("register", "relocate"):
        return arguments
    wanted = project_identity.canonical_root(root)
    match = next((p for p in project_store.all_projects() if project_identity.canonical_root(p["root"]) == wanted), None)
    if match:
        return {**arguments, "project_id": match["id"]}
    inner = project_store.containing(root) if arguments.get("action") == "status" else None
    if not inner:
        raise ValueError(f"No registered project at {root}; register it first (action=register).")
    return {**arguments, "project_id": inner["id"], "resolved_from": root}


def _project_summary(project):
    """One line of `list`. A project whose payload cannot be read (its folder was deleted, Git refuses it) is listed as
    unavailable with the reason, so one broken entry does not hide the others."""
    try:
        data = _project_payload(project)
    except Exception as exc:
        return {"project_id": project["id"], "name": project.get("name"), "root": project["root"],
                "status": "unavailable", "enabled": project.get("enabled"), "paused": project.get("paused"),
                "last_error": _project_error(exc)[:200]}
    index = data.get("index") or {}
    jobs = data.get("jobs") or []
    return {"project_id": data["id"], "name": data.get("name"), "root": data["root"], "status": data.get("status"),
            "enabled": data.get("enabled"), "paused": data.get("paused"), "update_mode": data.get("update_mode"),
            "files": index.get("files"), "chunks": index.get("chunks"), "last_indexed": data.get("last_indexed"),
            "view": (data.get("view") or {}).get("label"), "active_jobs": len(data.get("active_jobs") or []),
            "last_job": {k: jobs[0].get(k) for k in ("job_id", "status", "kind")} if jobs else None,
            "last_error": (data.get("last_error") or None) and str(data["last_error"])[:200]}


def _audited_roots():
    """The registered project folders the setup audit visits: every one that is not junk."""
    junk = {entry["id"] for entry in disk_cleanup.junk_projects()}
    return [p["root"] for p in project_store.all_projects() if p.get("root") and p["id"] not in junk]


def _junk_action(arguments):
    """`junk` lists the registered projects that were never projects (a personal or system folder, a subfolder of
    a repository or of another project, a folder of projects) or whose folder no longer exists; with confirm=true it
    unregisters them and deletes their index files, never the project's own files, and returns the path of the
    manifest, which records what re-registering each needs. A project with a running job is kept and listed."""
    entries = disk_cleanup.junk_projects()
    if arguments.get("confirm") is not True:
        return {"junk": entries, "detail": "Nothing was removed. Pass confirm=true to unregister these and delete "
                "their index files (the folders themselves are never touched); a manifest lists the result."}
    busy = [entry for entry in entries if _active_project_jobs(entry["id"])]
    report = disk_cleanup.remove_junk([entry for entry in entries if entry not in busy], _log)
    report["kept"] += [{**entry, "error": "A job of this project is still running."} for entry in busy]
    return report


def _refuse_junk(project):
    """Raises ValueError when the registered project was never a project, so an action by `project_id` cannot work on a
    row the daily cleanup has not yet removed."""
    reason = project_admission.junk_reason(project)
    if reason:
        raise ValueError(f"{project['root']} is registered but is not a project ({reason}); remove it with "
                         "project_manage action=junk confirm=true.")


def _web_sources_action(arguments):
    """`web_sources`: the web search sources of the whole machine, read-only: the per-tier outcome counts of the recent
    health log, the keyless quota state of the quota tiers, the requester rows cut to `limit` and the blocks by browser
    identity from `web-identity.log` (per provider: blocked and recovered per identity, times all were refused)."""
    limit = _parse_bounded_int(arguments.get("limit"), default=10, min_v=1, max_v=200, field_name="limit")
    requesters = web_search_health.by_requester()
    rows_total = len(requesters["rows"])
    requesters["rows"] = requesters["rows"][:limit]
    return {"tiers": web_search_health.by_tier(),
            "quota": {tier: _quota_status(tier) for tier in web_search_quota.WINDOWS},
            "requesters": {**requesters, "rows_total": rows_total},
            "identity_blocks": web_identity.summary()}


def _project_action(arguments):
    if not isinstance(arguments, dict):
        raise ValueError("Pass the action in a JSON object.")
    if arguments.get("action") == "redirect_proposals":
        return _redirect_action(arguments)
    if arguments.get("action") == "junk":
        return _junk_action(arguments)
    if arguments.get("action") == "web_sources":
        return _web_sources_action(arguments)
    if arguments.get("action") == "diagnostics":
        return diagnostics_bundle.write()
    if arguments.get("action") == "deps":
        root = arguments.get("project_root")
        if not isinstance(root, str) or not os.path.isdir(root):
            raise ValueError("deps needs project_root: the folder whose dependency manifests to check against OSV.")
        try:
            return dependency_notice.transitive_audit(root) if _strict_flag(arguments, "transitive") else dependency_notice.audit(root)
        except dependency_notice.DependencyCheckError as exc:
            raise ValueError(f"dependency check could not run: {exc}") from None
    if arguments.get("action") == "setup_audit":
        root = arguments.get("project_root")
        if not isinstance(root, str) or not os.path.isdir(root):
            raise ValueError("setup_audit needs project_root: the folder whose Claude Code and Codex setup to audit.")
        mode = arguments.get("mode", "run")
        if mode not in ("run", "last"):
            raise ValueError("setup_audit mode must be run (audit now) or last (read the stored report).")
        if mode == "last":
            report = setup_audit.stored_for(root)
            if report is None:
                raise ValueError(f"No stored setup audit covers {root}: call setup_audit with mode=run once "
                                 "(the service also audits registered projects every 30 minutes).")
            return {"summary": report["summary"], "snapshot_key": report["snapshot_key"],
                    "checked_at": report["checked_at"], "stored": True, "report": setup_audit.markdown(report)}
        report = setup_audit.run(root, probe=arguments.get("probe", True) is not False)
        return {"summary": report["summary"], "snapshot_key": report["snapshot_key"],
                "report": setup_audit.markdown(report)}
    arguments = _with_project_id(arguments)
    action = arguments.get("action", "list")
    if action == "probe":
        return _probe_index_models()
    if action in ('diff_coverage','history_secrets','graph','compare','duplicates','duplicates_dismiss','duplicates_restore','docs','layers','affected_tests','pr_impact','pr_impact_comment','hotspots','dead_code','import_cycles','comments','credentials','links','rename_preview','release_notes','release_check','move_preview','upgrade_preview','unused_deps','delete_preview','commit_check','review_tree','assertless','todo_age','untested','risky_functions','ownership','complexity','api_breaks','entry_points','signature_preview','doc_refs','ext_links','orphan_modules','native_interop','dotnet_projects','undocumented_env','stack_trace','call_path','symbol_history','agent_refs','risky_calls','env_unread','risky_reach','symbol_owner','cli_undocumented','config_unread','silent_handlers','structural_search','dependency_docs','routes','blocking_in_async','find_symbols'):
        # Análise somente leitura pode demorar; não prende o lock global de ações.
        key=arguments.get('project_id')
        if not isinstance(key,str) or not re.fullmatch(r'[a-f0-9]{16}',key):
            raise ValueError('Pass project_root (the folder) or a valid project_id.')
        project=project_store.get(key)
        if not project:
            raise ValueError('Project not registered.')
        _refuse_junk(project)
        if action=='duplicates':
            return _find_duplicates(project['root'], arguments, project.get('dismissed_duplicates') or {})
        if action=='docs':
            import doc_check
            import doc_scope
            include_tests=arguments.get('include_tests',False)
            generate,check,symbol=arguments.get('generate',False),arguments.get('check',False),arguments.get('symbol')
            validate,write_prose=arguments.get('validate',False),arguments.get('write_prose',False)
            for name,value in (('include_tests',include_tests),('generate',generate),('check',check),('validate',validate),('write_prose',write_prose)):
                if type(value) is not bool:
                    raise ValueError(f'{name} must be true or false.')
            if generate+check+validate+write_prose+(symbol is not None)+include_tests>1:
                raise ValueError('docs takes one of generate=true, check=true, validate=true, write_prose=true, symbol or include_tests=true.')
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            if generate:
                return doc_scope.generate(project['root'],arguments.get('view_id'),limit)
            if check:
                return doc_scope.check(project['root'],arguments.get('view_id'),limit)
            if validate:
                import doc_validate
                return doc_validate.validate(project['root'],arguments.get('view_id'),limit)
            if write_prose:
                problem=_gateway_problem()
                if problem:
                    raise RuntimeError(f'{problem} The prose is written by the Docs model through the gateway; no block was written.')
                import doc_prose
                return doc_prose.write(project['root'],arguments.get('view_id'),limit)
            if symbol is not None:
                return doc_scope.anchors(project['root'],symbol,arguments.get('view_id'))
            return doc_check.coverage(project['root'],include_tests,limit,arguments.get('view_id'))
        if action=='layers':
            import layers
            layers_format=arguments.get('format','json')
            if layers_format not in ('json','mermaid'):
                raise ValueError('format must be json or mermaid.')
            answer=layers.report(project['root'],arguments.get('layers'),arguments.get('confirm',False),arguments.get('view_id'))
            return {**answer,'mermaid':layers.mermaid(answer)} if layers_format=='mermaid' else answer
        if action in ('hotspots','dead_code','import_cycles','comments','credentials','links'):
            import code_health
            import project_scan
            limit=_parse_bounded_int(arguments.get('limit'),default=25,min_v=1,max_v=200,field_name='limit')
            if action in ('credentials','links'):
                return getattr(project_scan,action)(project['root'],limit)
            return getattr(code_health,action)(project['root'],arguments.get('view_id'),limit)
        if action=='rename_preview':
            import rename_preview
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return rename_preview.preview(project['root'],arguments.get('symbol'),arguments.get('view_id'),limit)
        if action=='commit_check':
            import commit_check
            return commit_check.review(project['root'])
        if action=='review_tree':
            import review_tree
            return review_tree.review(project['root'])
        if action in ('doc_refs','ext_links'):
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            if action=='doc_refs':
                import doc_refs
                return doc_refs.check(project['root'],limit)
            import ext_links
            return ext_links.check(project['root'],limit)
        if action=='native_interop':
            import native_interop
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return native_interop.report(project['root'],limit,arguments.get('view_id'))
        if action=='dotnet_projects':
            import dotnet_projects
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            symbol=arguments.get('symbol')
            if symbol is not None and not isinstance(symbol,str):
                raise ValueError("'symbol' must be text: a function, Class.method or path::name.")
            return dotnet_projects.report(project['root'],arguments.get('view_id'),limit,symbol or None)
        if action=='orphan_modules':
            import orphan_modules
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return orphan_modules.report(project['root'],arguments.get('view_id'),limit)
        if action=='assertless':
            import assertless
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            folder=arguments.get('folder')
            if folder is not None and not isinstance(folder,str):
                raise ValueError("'folder' must be text: a folder relative to the project.")
            return assertless.candidates(project['root'],arguments.get('view_id'),limit,folder=folder)
        if action=='todo_age':
            import todo_age
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            days=_parse_bounded_int(arguments.get('older_than_days'),default=todo_age.DEFAULT_OLDER_THAN_DAYS,min_v=1,max_v=36500,field_name='older_than_days')
            return todo_age.scan(project['root'],arguments.get('view_id'),limit,days)
        if action=='undocumented_env':
            import undocumented_env
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return undocumented_env.report(project['root'],arguments.get('view_id'),limit)
        if action=='stack_trace':
            import stack_trace
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return stack_trace.report(project['root'],arguments.get('text'),arguments.get('view_id'),limit,history=arguments.get('history',False))
        if action=='call_path':
            import call_path
            max_hops=_parse_bounded_int(arguments.get('max_hops'),default=call_path.DEFAULT_MAX_HOPS,min_v=1,max_v=call_path.MAX_HOPS,field_name='max_hops')
            return call_path.report(project['root'],arguments.get('symbol'),arguments.get('target'),arguments.get('view_id'),max_hops)
        if action=='symbol_history':
            import symbol_history
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return symbol_history.report(project['root'],arguments.get('symbol'),arguments.get('view_id'),limit)
        if action=='symbol_owner':
            import symbol_owner
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return symbol_owner.report(project['root'],arguments.get('symbol'),arguments.get('view_id'),limit)
        if action=='risky_reach':
            import call_path
            import risky_reach
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            max_hops=_parse_bounded_int(arguments.get('max_hops'),default=call_path.DEFAULT_MAX_HOPS,min_v=1,max_v=call_path.MAX_HOPS,field_name='max_hops')
            return risky_reach.report(project['root'],arguments.get('view_id'),limit,max_hops)
        if action=='agent_refs':
            import agent_refs
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return agent_refs.check(project['root'],limit)
        if action=='risky_calls':
            import risky_calls
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return risky_calls.scan(project['root'],limit)
        if action=='silent_handlers':
            import silent_handlers
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return silent_handlers.report(project['root'],arguments.get('view_id'),limit,languages=arguments.get('languages'))
        if action=='structural_search':
            import structural_search
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return structural_search.report(project['root'],arguments.get('pattern'),arguments.get('language'),arguments.get('view_id'),limit)
        if action=='dependency_docs':
            import dependency_docs
            web,problem=_web_readers() if arguments.get('query') is not None or _strict_flag(arguments,'license') else (None,'')
            return dependency_docs.lookup(project['root'],arguments.get('package'),arguments.get('query'),web,problem)
        if action=='find_symbols':
            import find_symbols
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            min_callers=_parse_bounded_int(arguments.get('min_callers'),default=0,min_v=0,max_v=100000,field_name='min_callers')
            return find_symbols.report(project['root'],arguments.get('symbol'),arguments.get('path'),min_callers,arguments.get('view_id'),limit,_strict_flag(arguments,'body'))
        if action=='routes':
            import routes
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return routes.report(project['root'],limit,languages=arguments.get('languages'))
        if action=='blocking_in_async':
            import blocking_in_async
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return blocking_in_async.scan(project['root'],limit)
        if action=='env_unread':
            import env_unread
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return env_unread.report(project['root'],arguments.get('view_id'),limit)
        if action=='cli_undocumented':
            import cli_undocumented
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return cli_undocumented.report(project['root'],limit)
        if action=='config_unread':
            import config_unread
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return config_unread.report(project['root'],arguments.get('view_id'),limit)
        if action=='diff_coverage':
            import diff_coverage
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return diff_coverage.report(project['root'],arguments.get('base','HEAD'),limit,arguments.get('view_id'))
        if action=='history_secrets':
            import history_secrets
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            commit_limit=_parse_bounded_int(arguments.get('commit_limit'),default=500,min_v=1,max_v=100000,field_name='commit_limit')
            budget=_parse_bounded_int(arguments.get('budget_seconds'),default=20,min_v=1,max_v=300,field_name='budget_seconds')
            return history_secrets.scan(project['root'],limit,commit_limit,budget)
        if action=='untested':
            import untested
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return untested.untested(project['root'],arguments.get('view_id'),limit)
        if action=='risky_functions':
            import risky_functions
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return risky_functions.report(project['root'],arguments.get('view_id'),limit)
        if action=='ownership':
            import ownership
            limit=_parse_bounded_int(arguments.get('limit'),default=10,min_v=1,max_v=200,field_name='limit')
            return ownership.report(project['root'],arguments.get('view_id'),limit,arguments.get('threshold'))
        if action=='api_breaks':
            import api_breaks
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            optional={key:arguments[key] for key in ('languages','projects') if arguments.get(key) is not None}
            return api_breaks.report(project['root'],arguments.get('view_id'),limit,**optional)
        if action=='entry_points':
            import entry_points
            limit=_parse_bounded_int(arguments.get('limit'),default=50,min_v=1,max_v=200,field_name='limit')
            return entry_points.report(project['root'],arguments.get('view_id'),limit)
        if action=='signature_preview':
            import signature_preview
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return signature_preview.preview(project['root'],arguments.get('path'),arguments.get('symbol'),arguments.get('params'),arguments.get('view_id'),limit)
        if action=='complexity':
            import complexity
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            minimum=_parse_bounded_int(arguments.get('min_complexity'),default=10,min_v=1,max_v=1000,field_name='min_complexity')
            return complexity.report(project['root'],arguments.get('view_id'),limit,minimum)
        if action=='delete_preview':
            import delete_preview
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return delete_preview.preview(project['root'],arguments.get('path'),arguments.get('symbol'),arguments.get('view_id'),limit)
        if action=='release_notes':
            import release_notes
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return release_notes.draft(project['root'],arguments.get('base'),limit,arguments.get('view_id'))
        if action=='release_check':
            import release_check
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return release_check.check(project['root'],limit)
        if action=='unused_deps':
            import unused_deps
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return unused_deps.report(project['root'],arguments.get('view_id'),limit)
        if action=='upgrade_preview':
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return _upgrade_preview(project['root'],arguments,limit)
        if action=='move_preview':
            import move_preview
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return move_preview.preview(project['root'],arguments.get('path'),arguments.get('to'),arguments.get('view_id'),limit)
        if action=='pr_impact':
            import pr_impact
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            links=arguments.get('links',False)
            if type(links) is not bool:
                raise ValueError('links must be true or false')
            reach=arguments.get('reach',False)
            if type(reach) is not bool:
                raise ValueError('reach must be true or false')
            budget={'budget_seconds':arguments['budget_seconds']} if 'budget_seconds' in arguments else {}
            return pr_impact.report(project['root'],arguments.get('base','HEAD'),limit,arguments.get('view_id'),links=links,reach=reach,**budget)
        if action=='pr_impact_comment':
            import pr_comment
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return pr_comment.publish(project['root'],arguments.get('pr'),arguments.get('base'),limit,arguments.get('view_id'))
        if action=='affected_tests':
            import affected_tests
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            return affected_tests.affected(project['root'],arguments.get('base','HEAD'),limit,arguments.get('view_id'))
        if action in ('duplicates_dismiss','duplicates_restore'):
            return _change_dismissal(key, project, arguments, action == 'duplicates_dismiss')
        if action=='graph':
            import code_graph
            import code_impact
            limit=_parse_bounded_int(arguments.get('limit'),default=30,min_v=1,max_v=200,field_name='limit')
            brief=arguments.get('brief',False)
            if type(brief) is not bool:
                raise ValueError('brief must be true or false.')
            if brief and arguments.get('symbol') is None:
                raise ValueError('graph with brief=true needs symbol: the function whose callers, tests, coupling and decision notes to return.')
            graph_format=arguments.get('format','json')
            if graph_format not in ('json','mermaid'):
                raise ValueError('format must be json or mermaid.')
            if graph_format=='mermaid':
                if arguments.get('symbol') is None:
                    raise ValueError('graph with format=mermaid needs symbol: the function whose callers and calls to draw.')
                if brief:
                    raise ValueError('graph takes either brief=true or format=mermaid, not both.')
                import graph_mermaid
                return graph_mermaid.neighborhood(project['root'],arguments['symbol'],arguments.get('view_id'),
                                                  arguments.get('depth',3),limit)
            if brief:
                import graph_brief
                return graph_brief.brief(project['root'],arguments['symbol'],arguments.get('view_id'),
                                         arguments.get('depth',3),limit)
            if arguments.get('symbol') is not None:
                return code_impact.impact(project['root'],arguments['symbol'],arguments.get('view_id'),
                                          arguments.get('depth',3),limit)
            graph=code_graph.build(project['root'],arguments.get('view_id'),file_path=arguments.get('file_path'))
            return code_impact.for_agent(graph,limit) if arguments.get('file_path') else graph
        import view_compare
        return view_compare.compare(project['root'],arguments.get('left_view'),arguments.get('right_view'),
                                    arguments.get('file_path'),arguments.get('relations',True))
    # O seletor tem seu próprio ciclo de mensagens e não segura a fila de projetos.
    if action == "pick":
        import folder_picker
        root = folder_picker.choose_folder()
        if not root:
            return {"cancelled": True}
        arguments = {"action": "register", "project_root": root}
    with _PROJECT_ACTION_LOCK:
        project = project_store.get(arguments['project_id']) if isinstance(arguments.get('project_id'), str) else None
        root = project['root'] if project else arguments.get('project_root')
        with index_views.pin(root) if isinstance(root, str) and os.path.isdir(root) else contextlib.nullcontext():
            result = _project_action_locked(arguments)
    if _PROJECT_MONITOR and arguments.get("action") not in (None, "list", "status", "inspect", "usage", "storage", "pin_view", "cleanup_preview", "cleanup_commit", "search_limits", "integration", "install_hook_preview", "install_hook", "commit_hook_install", "commit_hook_uninstall"):
        _PROJECT_MONITOR.refresh()
    return result


HOME_RERANK = "embeddings home rerank host"


def _probe_index_models():
    global _GATEWAY_STATUS
    with _GATEWAY_LOCK:
        cfg = config.load_config()
        gateway = config.embedder(cfg) == "gateway"
        embedding = local_embedder.resolve(cfg)
        embedding = None if embedding == indexer.LEXICAL_MODEL else embedding
        home_down = not gateway and not embedding
        rerank_model = cfg.get("rerank_model") if gateway else HOME_RERANK if local_embedder.rerank_configured() else None
        models = [embedding, rerank_model]
        if _GATEWAY_STATUS.get("models") == models and time.time() - _GATEWAY_STATUS.get("checked_at", 0) < 30:
            return {"gateway": dict(_GATEWAY_STATUS), "cached": True}
        result = {"checked_at": time.time(), "models": models}
        try:
            token = ""
            if gateway:
                _require_valid_credential()
                token = model_client.get_token()
        except Exception as exc:
            result.update(status="needs_config", error=_project_error(exc))
        else:
            for kind, model in zip(("embedding", "rerank"), models):
                if not model:
                    result[kind] = {"status": "not_configured"}
                    continue
                if kind == "embedding" and home_down:
                    result[kind] = {"status": "error", "error": _home_down_warning(), "elapsed_s": 0.0}
                    continue
                start = time.monotonic()
                try:
                    if kind == "embedding":
                        vector = _embed(model, ["Smart Tool: indexing diagnostics."], token, deadline=start + 60)[0]
                        result[kind] = {"status": "ok", "dimensions": len(vector)}
                    else:
                        if model == HOME_RERANK:
                            _home_rerank("indexing", ["Indexing files for search."], 1, deadline=start + 30)
                        else:
                            _rerank(model, "indexing", ["Indexing files for search."], 1, token, deadline=start + 30)
                        result[kind] = {"status": "ok"}
                except Exception as exc:
                    result[kind] = {"status": "error", "error": _project_error(exc)}
                result[kind]["elapsed_s"] = round(time.monotonic() - start, 2)
            result["status"] = "ok" if result.get("embedding", {}).get("status") == "ok" and result.get("rerank", {}).get("status") in ("ok", "not_configured") else "error"
        _GATEWAY_STATUS = result
        return {"gateway": result, "cached": False}


def _project_action_locked(arguments):
    action = arguments.get("action", "list")
    if action == "integration":
        _session, client = _session_client()
        return {"current_client": client_hooks.status(client), **integration_metrics.summary(arguments.get("days", 7))}
    if action == "install_hook_preview":
        _session, client = _session_client()
        plan = client_hooks.preview(client)
        if "token" in plan:
            plan["plan_id"] = plan.pop("token")
        return plan
    if action == "install_hook":
        _session, client = _session_client()
        result = client_hooks.install(client, arguments.get("plan_id"), arguments.get("confirm"))
        _metric("install_hook", target=result["client"], changed=result["changed"])
        return result
    if action == "list":
        if not arguments.get("full"):
            return {"projects": [_project_summary(p) for p in project_store.all_projects()],
                    "detail": "Use action=status with project_id or project_root for scope, jobs and index details."}
        return {"projects": [_project_payload(p) for p in project_store.all_projects()],
                "storage_dir": indexer.INDEX_DIR,
                "gateway": dict(_GATEWAY_STATUS),
                "monitor": {"debounce_s": project_monitor.DEBOUNCE_S,
                            "reconcile_s": project_monitor.RECONCILE_S,
                            "reconcile_watched_s": project_monitor.RECONCILE_WATCHED_S}}
    if action == "register":
        root = arguments.get("project_root")
        if not isinstance(root, str) or not os.path.isabs(root):
            raise ValueError("Pass the folder's absolute path.")
        project = project_store.register(_admitted_root(root))
        return {"project": _project_payload(project)}
    key = arguments.get("project_id")
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{16}", key):
        raise ValueError("Pass project_root (the folder) or a valid project_id.")
    project = project_store.get(key)
    if not project:
        raise ValueError("Project not registered.")
    if action in ("scope", "pin_view", "cleanup_preview", "cleanup_commit"):
        _refuse_junk(project)
    if action in ("commit_hook_install", "commit_hook_uninstall"):
        import commit_check
        if action == "commit_hook_install":
            return commit_check.install_hook(project["root"], arguments.get("hook", commit_check.DEFAULT_HOOK),
                                             arguments.get("docs", False), arguments.get("links", False))
        for option in ("docs", "links"):
            if option in arguments:
                raise ValueError(f"{option} is an option of commit_hook_install; commit_hook_uninstall takes only hook.")
        return commit_check.uninstall_hook(project["root"], arguments.get("hook", commit_check.DEFAULT_HOOK))
    if action == "save_research_note":
        return research_note.save(project["root"], arguments)
    if action == "status":
        if arguments.get("resolved_from"):
            return {"project": _project_payload(project), "resolved_from": arguments["resolved_from"],
                    "detail": "project_root is inside this registered project (the deepest one that holds it)."}
        return {"project": _project_payload(project)}
    if action == "search_limits":
        if not isinstance(arguments.get("top_k"), dict):
            raise ValueError("Pass top_k as an object {code, test, doc}; each value 1-20, total at most 20.")
        limits = _search_limits(arguments["top_k"], index_profile.KINDS, project.get("search_limits"))
        project_store.update(key, search_limits=limits)
        return {"project_id": key, "search_limits": limits}
    if action == 'inspect':
        return index_inventory.inspect(project['root'], arguments.get('view_id'), arguments.get('file_path'))
    if action=='usage':
        return usage_meter.summary(key,arguments.get('days',30),arguments.get('view_id'))
    if action=='storage':
        return project_storage.inventory(project)
    active = _active_project_jobs(key)
    if action in ('pin_view','cleanup_preview','cleanup_commit'):
        if active:raise ValueError('Wait for this project\'s jobs to finish before changing storage.')
        if action=='pin_view':return project_storage.pin(project,arguments.get('storage_id'),arguments.get('pinned'))
        if action=='cleanup_preview':return project_storage.preview(project,arguments.get('storage_ids'),arguments.get('clear_cache',True))
        if arguments.get('confirm') is not True:raise ValueError('Confirm the cleanup preview before applying it.')
        if not isinstance(arguments.get('plan_id'),str):raise ValueError('Pass the preview identifier.')
        return project_storage.commit(project,arguments['plan_id'])
    if action == 'policy':
        mode = arguments.get('update_mode')
        if mode not in ('on_search', 'eager'):
            raise ValueError('Choose on_search or eager for updates.')
        project_store.update(key, update_mode=mode)
        if mode == 'on_search':
            for job_id in active:
                with _JOBS_LOCK:
                    origin = ((_jobs.get(job_id) or {}).get('arguments') or {}).get('_origin')
                if origin == 'monitor':
                    _cancel_project_job(job_id)
    elif action in ("pause", "cancel"):
        project_store.update(key, paused=True, status="paused")
        requested = arguments.get("job_id")
        if requested and requested not in active:
            raise ValueError("Job is not active in this project.")
        for job_id in ([requested] if requested else active):
            _cancel_project_job(job_id)
    elif action == "watch":
        value = arguments.get("watch")
        if type(value) is not bool:
            raise ValueError("watch must be true or false.")
        project_store.update(key, watch=value, paused=False, next_retry_at=0)
        if value and project.get("enabled"):
            project_store.mark_dirty(key, "Watching enabled; checking the folder.")
    elif action in ("preview", "index", "rebuild", "resume"):
        if active:
            return {"job": _smart_search_job_payload(active[0])}
        options = {"project_root": project["root"]}
        kind = "project_preview" if action == "preview" else "project_index"
        if action == "resume":
            previous = project_store.job(arguments.get("job_id") or project.get("last_job_id"))
            if previous and previous.get("project_id") == key and previous.get("status") in ("interrupted", "error", "cancelled"):
                kind, options = previous["kind"], dict(previous["arguments"])
        if action == "rebuild":
            options.update(force_rebuild=True, full_check=True)
        if arguments.get("force_scope"):
            options["force_scope"] = True
        project_store.update(key, paused=False, next_retry_at=0)
        job_id, _future = _submit_project_job(kind, options)
        return {"job": _smart_search_job_payload(job_id)}
    elif action == "scope":
        if active:
            raise ValueError("Wait for or cancel the job before changing the scope.")
        manual = arguments.get("manual", True)
        if type(manual) is not bool:
            raise ValueError("manual must be true or false.")
        scope = dict(index_scope.load_scope(project["root"]) or {"include": [], "exclude": []})
        if "include" not in arguments and not scope.get("include"):
            raise ValueError("include is required: list the folders with the project's code, tests and docs. "
                             "Nothing is indexed from a folder that is not listed.")
        for field in ("include", "exclude", "user_exclude", "docs_exclude"):
            values = arguments.get(field, scope.get(field, []))
            if not isinstance(values, list) or len(values) > 200 or any(
                    not isinstance(v, str) or not v.strip() or len(v) > 1000 for v in values):
                raise ValueError(f"{field} must contain at most 200 relative paths or patterns.")
            for value in values:
                if os.path.isabs(value) or ".." in value.replace("\\", "/").split("/"):
                    raise ValueError("The scope must stay inside the project folder.")
                if field == "include" and not project_identity.within_root(project["root"], os.path.join(project["root"], value)):
                    raise ValueError("Include points outside the folder.")
                if field == "include" and index_scope.is_hidden(value):
                    raise ValueError(f"Include '{value}' is inside a hidden folder: hidden folders are never indexed.")
            if field == "include":
                values = index_scope.normalize_include(values)[0]
            if field == "docs_exclude":
                index_scope.docs_exclude({field: values})
            scope[field] = values
        scope.update(manual=manual, scope_version=index_scope.SCOPE_VERSION if manual else 0)
        scope.pop("profile", None)
        scope.pop("profile_error", None)
        index_scope.save_scope(project["root"], scope)
        project_store.mark_dirty(key, "Scope changed; update or check the preview.")
        project_store.update(key, preview=None)
    elif action == "remove":
        if active:
            raise ValueError("Cancel the jobs and wait for them to stop before removing the index.")
        project_store.update(key, watch=False, paused=True, enabled=False)
        removed = disk_cleanup.remove_project_files(project["root"])
        project_store.forget(key)
        return {"removed_index_files": len(removed["files"]), "removed_bytes": removed["bytes"],
                "source_files_preserved": True}
    elif action == "relocate":
        if active:
            raise ValueError("Wait for the jobs to stop before relocating the folder.")
        root = arguments.get("project_root")
        if not isinstance(root, str) or not os.path.isabs(root) or not os.path.isdir(root):
            raise ValueError("Pass the new absolute path of an existing folder.")
        root = project_identity.display_root(root)
        reason = project_admission.refusal(root)
        if reason:
            raise ValueError(f"Not moving the project to {root}: it is {reason}.")
        new_key = project_identity.project_id(root)
        if new_key == key:
            return {"project": _project_payload(project)}
        if project_store.get(new_key) or indexer.existing_db_path(root):
            raise ValueError("The target is already registered or indexed. Remove the target registration before relocating.")
        indexer.copy_project_indexes(project['root'], root)
        import glob
        import atomic_io
        for old_key in dict.fromkeys([key, *project_identity.legacy_ids(project['root'])]):
            for source in glob.glob(os.path.join(index_scope.SCOPE_DIR, old_key + '*.scope.json')):
                suffix = os.path.basename(source)[len(old_key):]
                if re.fullmatch(r'(?:\.v-[a-f0-9]{16})?\.scope\.json', suffix):
                    target = project_identity.state_path(os.path.join(index_scope.SCOPE_DIR, new_key + suffix), index_scope.SCOPE_DIR)
                    if not os.path.exists(target):
                        with open(source, encoding='utf-8') as stream:
                            value = json.load(stream)
                        value['root'] = project_identity.canonical_root(root)
                        atomic_io.write_secret_text(target, json.dumps(value, ensure_ascii=False))
        moved = project_store.relocate(key, root)
        with _JOBS_LOCK:
            for old_job in [j for j, data in _jobs.items() if data.get("project_id") == key]:
                _jobs.pop(old_job, None)
        return {"project": _project_payload(moved), "previous_index_preserved": True}
    else:
        raise ValueError("Unknown project management action.")
    return {"project": _project_payload(project_store.get(key))}


def _for_agent(result):
    """register/status for an agent: the project without the full result of every past job, the folder structure of
    the scope and the profile groups (one project returned 128 thousand characters, more than an MCP client shows);
    scope_summary keeps include/exclude. The projects screen keeps the full payload."""
    project = result.get("project") if isinstance(result, dict) else None
    if isinstance(project, dict) and isinstance(project.get("jobs"), list):
        project["jobs"] = [{key: job.get(key) for key in ("job_id", "status", "kind", "phase", "updated_at", "warning",
                                                          "error") if job.get(key) not in (None, "")}
                           for job in project["jobs"][:5]]
    if isinstance(project, dict):
        if isinstance(project.get("preview"), dict):
            project["preview"] = {key: project["preview"].get(key)
                                  for key in ("included_files", "eligible_files", "bytes", "skipped")}
        project.pop("scope", None)
    return result


def _handle_project_manage(arguments):
    # MCP não abre janelas; o seletor nativo pertence apenas à interface local.
    if isinstance(arguments, dict) and arguments.get("action") == "pick":
        raise ValueError("Use register with project_root or pick the folder from the tray.")
    result = _project_action(arguments)
    if isinstance(arguments, dict) and arguments.get("action") in ("register", "status"):
        result = _for_agent(result)
    return _to_json_sanitized(result)


def _enqueue_monitored_project(project_id, **options):
    with _PROJECT_ACTION_LOCK:
        project = project_store.get(project_id)
        if not project or project.get("paused") or not project.get("enabled") or not project.get("watch") or project.get('update_mode','on_search') != 'eager':
            return
        return _submit_project_job("project_index", {"project_root": project["root"], '_origin': 'monitor', **options})


def _run_search_script(executable, script_path, args, timeout_s):
    # Popen direto (não subprocess.run) porque timeout precisa matar a árvore de
    # processo inteira: Tier 2/3/4 sobem um browser real (Chromium/Firefox) como
    # filho do processo do script, e um kill só do processo direto no timeout
    # deixaria o browser órfão rodando em background. CREATE_NO_WINDOW junto de
    # CREATE_NEW_PROCESS_GROUP: o daemon roda sem console (DETACHED_PROCESS em
    # daemon_launcher), então sem essa flag cada subprocesso de busca abriria sua
    # própria janela de console visível — user-facing a cada tier tentado.
    popen_kwargs = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
        if _IS_WINDOWS else {"start_new_session": True}
    )
    proc = subprocess.Popen(
        [web_search_adapters.executable_path(executable), script_path, *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
        env={**node_locator.environment(), "SMART_TOOL_USER_AGENT": version.user_agent(config.load_config().get("contact"))},
        **popen_kwargs,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        if _IS_WINDOWS:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, text=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        proc.wait(timeout=5)
        raise RuntimeError(f"timed out ({timeout_s}s)")
    web_identity.record(web_identity.lines_in(stderr))
    if proc.returncode != 0:
        if script_path == web_search_adapters.EXTERNAL_SEARCH_SCRIPT and proc.returncode == 75:
            match = re.search(r"retry_after=(\d+)", stderr)
            seconds = int(match.group(1)) if match else WEB_PROVIDER_CIRCUIT_DEFAULT_S
            raise WebProviderRateLimited(seconds)
        # Últimos N chars, não o dump inteiro: bibliotecas como crawl4ai emitem
        # logging interno verboso (init, contexto de código, stack trace) no
        # stderr — a linha de erro relevante fica no final, não no início.
        stderr_text = stderr.strip() or f"{os.path.basename(script_path)} exited with code {proc.returncode}"
        raise RuntimeError(stderr_text[-SEARCH_SCRIPT_ERROR_MAX_CHARS:])
    return json.loads(stdout)


def _web_search_tier_order(query, scope, router_model, candidate_tiers):
    tier_order = list(candidate_tiers)
    if not router_model:
        return tier_order
    try:
        health_summary = web_search_health.summary_for_tiers(WEB_SEARCH_DEFAULT_TIER_ORDER)
        first_tier, _reason = router.decide_web_search_tier(query, scope, health_summary, router_model)
    except Exception:
        return tier_order
    # O router escolhe entre TODOS os tiers (contrato de router.py não muda por chamador),
    # mas aqui só o subconjunto pedido é válido — uma escolha fora de `candidate_tiers`
    # (ex.: um tier do grupo paralelo, quando isto é chamado só pro fallback sequencial)
    # é ignorada e a ordem default do subconjunto prevalece, nunca um erro.
    if first_tier in tier_order:
        tier_order.remove(first_tier)
        tier_order.insert(0, first_tier)
    return tier_order


def _domain_of(url):
    try:
        netloc = urllib.parse.urlparse(url).netloc
    except ValueError:
        return ""
    return netloc.lower().split(":")[0]


def _site_domains_from_query(query):
    return tuple(dict.fromkeys(match.lower().rstrip(".") for match in _SITE_OPERATOR_RE.findall(query or "")))


def _url_in_site_domains(url, domains):
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def _filter_site_results(rows, domains):
    if not domains:
        return rows
    return [row for row in rows if _url_in_site_domains(row.get("url", ""), domains)]


def _with_site_operator(query, domains):
    if len(domains) != 1:
        return query
    base = " ".join(_SITE_OPERATOR_RE.sub("", query).split())
    return f"{base} site:{domains[0]}"


def _site_memory_correlate(query, records=None, deadline=None, include_content=True):
    # Fail-open: qualquer exceção devolve (set(), []).
    try:
        if records is None:
            records = site_memory.snapshot()
        if not records:
            return set(), []
        cfg = config.load_config()
        token = model_client.get_token() if config.embedder(cfg) == "gateway" else ""
        embedding_model, rerank, problem = _web_memory_models(cfg, token)
        if problem:
            _web_model_warn(f"Site memory off (sources that helped before are not prioritized): {problem}.")
            return set(), []
        threshold = (config.clamp_site_memory_similarity_threshold(cfg.get("site_memory_similarity_threshold"))
                     if config.embedder(cfg) == "gateway" else HOME_SITE_MEMORY_SIMILARITY)
        topics = list({r["topic"] for r in records})[:SITE_MEMORY_MAX_TOPICS]
        timed = {"deadline": deadline} if deadline is not None else {}
        vectors = _embed(embedding_model, [query] + topics, token, **timed)
        query_vec, topic_vecs = vectors[0], vectors[1:]
        scored_topics = [
            (topic, indexer.cosine_similarity(query_vec, vec)) for topic, vec in zip(topics, topic_vecs)
        ]
        candidates = [topic for topic, score in scored_topics if score >= threshold]
        if not candidates:
            research_metrics.log_site_memory(query, threshold, scored_topics, recalled=0)
            return set(), []
        reranked = rerank(query, candidates, len(candidates), **timed)
        rerank_scores = {}
        for item in reranked:
            idx = item.get("index")
            if isinstance(idx, int) and 0 <= idx < len(candidates):
                rerank_scores[candidates[idx]] = float(item.get("relevance_score") or 0)
        similar_topics = {
            topic for topic, score in rerank_scores.items()
            if score >= SITE_MEMORY_RERANK_MIN_SCORE
        }
        if not similar_topics:
            research_metrics.log_site_memory(
                query, threshold, scored_topics, recalled=0,
                rerank_scores=rerank_scores, rerank_threshold=SITE_MEMORY_RERANK_MIN_SCORE,
            )
            return set(), []
        matching = [r for r in records if r["topic"] in similar_topics]
        boost_domains = {r["domain"] for r in matching}
        if not include_content:
            research_metrics.log_site_memory(
                query, threshold, scored_topics, recalled=0,
                rerank_scores=rerank_scores, rerank_threshold=SITE_MEMORY_RERANK_MIN_SCORE,
            )
            return boost_domains, []
        seen_urls = set()
        recalled = []
        for r in matching:
            if r["url"] in seen_urls:
                continue
            seen_urls.add(r["url"])
            recalled.append({
                "title": r["title"], "url": r["url"], "snippet": r["snippet"],
                "tier": "memoria", "recalled_from_topic": r["topic"],
            })
        research_metrics.log_site_memory(
            query, threshold, scored_topics, recalled=len(recalled),
            rerank_scores=rerank_scores, rerank_threshold=SITE_MEMORY_RERANK_MIN_SCORE,
        )
        return boost_domains, recalled
    except Exception as exc:
        _web_model_warn(f"Site memory failed on this call: {type(exc).__name__}: {exc}"[:300])
        return set(), []


def _remember_site_results(query, tier_name, raw_results):
    # Fail-open, mesmo contrato de _record_tier_health.
    try:
        for item in raw_results:
            domain = _domain_of(item.get("url", ""))
            if not domain:
                continue
            site_memory.record(
                query, domain, tier_name,
                title=item.get("title", ""), url=item.get("url", ""), snippet=item.get("snippet", ""),
            )
    except Exception:
        pass


def _provider_config_id(tier_name):
    return web_search_quota.config_id(tier_name)


def _provider_circuit_wait(tier_name, config_id):
    with _web_provider_circuit_lock:
        state = _web_provider_circuits.get(tier_name)
        if not state or state[1] != config_id:
            _web_provider_circuits.pop(tier_name, None)
            return 0
        left = state[0] - time.monotonic()
        if left <= 0:
            _web_provider_circuits.pop(tier_name, None)
            return 0
        return left


def _open_provider_circuit(tier_name, config_id, seconds):
    with _web_provider_circuit_lock:
        _web_provider_circuits[tier_name] = (
            time.monotonic() + min(WEB_PROVIDER_CIRCUIT_MAX_S, max(WEB_PROVIDER_CIRCUIT_MIN_S, seconds)),
            config_id,
        )


setup_ui.circuit_wait = lambda tier_name: _provider_circuit_wait(tier_name, _provider_config_id(tier_name))


class TierSkipped(RuntimeError):
    """Self-imposed pause (provider circuit open): not a failure of the provider."""


BROWSER_SERVICE = browser_service_client.BrowserService(web_search_adapters.CAMOUFOX_VENV_PYTHON,
                                                        web_search_adapters.BROWSER_SERVICE_SCRIPT)
BROWSER_CAPTCHA_PAUSE_S = 3600
_BROWSER_CIRCUIT_ID = b"browser-service"


def _run_browser_tier(tier_name, adapter, query, num, timeout):
    wait = _provider_circuit_wait(tier_name, _BROWSER_CIRCUIT_ID)
    if wait:
        raise browser_service_client.BrowserSkipped(f"{tier_name}: paused after a captcha for {int(wait) + 1}s more")
    try:
        raw_results = BROWSER_SERVICE.search(adapter["service_engine"], query, num, timeout)
    except browser_service_client.BrowserCaptcha:
        _open_provider_circuit(tier_name, _BROWSER_CIRCUIT_ID, BROWSER_CAPTCHA_PAUSE_S)
        raise
    if not raw_results:
        raise RuntimeError("zero results")
    return raw_results[:num]


def _run_tier(tier_name, query, num, timeout_s=None):
    adapter = web_search_adapters.SPECS[tier_name]
    if "service_engine" in adapter:
        timeout = adapter["timeout_s"] if timeout_s is None else min(adapter["timeout_s"], timeout_s)
        return _run_browser_tier(tier_name, adapter, query, num, timeout)
    config_id, keyed = None, False
    if tier_name in config.WEB_PROVIDER_NAMES:
        config_id = _provider_config_id(tier_name)
        wait = _provider_circuit_wait(tier_name, config_id)
        if wait:
            raise TierSkipped(f"{tier_name}: quota backoff for {int(wait) + 1}s more")
        keyed = config.provider_key_status(tier_name) == "configured"
        reason = web_search_quota.admit(tier_name, config_id, keyed)
        if reason:
            raise TierSkipped(f"{tier_name}: {reason}")
    args = [query, "--num", str(num), *adapter["extra_args"]]
    timeout = adapter["timeout_s"] if timeout_s is None else min(adapter["timeout_s"], timeout_s)
    try:
        raw_results = _run_search_script(adapter["executable"], adapter["script"], args, timeout)
    except WebProviderRateLimited as exc:
        if config_id is not None:
            _open_provider_circuit(tier_name, config_id, exc.retry_after)
            web_search_quota.note_rate_limit(tier_name, config_id, keyed=keyed)
        raise
    if not raw_results:
        raise RuntimeError("zero results")
    return raw_results[:num]


def _merge_diverse_results(collected, num, boost_domains=None):
    # Round-robin entre as fontes que responderam, não concatenado por ordem de
    # chegada -- senão a fonte mais rápida preenche os `num` resultados sozinha e as
    # outras nunca aparecem na resposta, o oposto do propósito do fan-out. `boost_domains`
    # (memória por site, best-effort) só reordena dentro de cada tier -- a fonte diversa
    # do round-robin em si nunca é comprometida por causa da memória.
    if boost_domains:
        collected = [
            (tier, sorted(raw, key=lambda item: _domain_of(item.get("url", "")) not in boost_domains))
            for tier, raw in collected
        ]
    rank = {tier: i for i, tier in enumerate(web_search_adapters.MERGE_PRIORITY)}
    collected = sorted(collected, key=lambda pair: rank.get(pair[0], len(rank)))
    iterators = [iter(raw) for _, raw in collected]
    tier_names = [tier for tier, _ in collected]
    seen_urls = set()
    merged = []
    active = list(range(len(iterators)))
    while active and len(merged) < num:
        for idx in list(active):
            try:
                item = next(iterators[idx])
            except StopIteration:
                active.remove(idx)
                continue
            url = item.get("url", "")
            if url and url in seen_urls:
                continue
            if url:
                seen_urls.add(url)
            entry = {
                "title": item.get("title", ""), "url": url,
                "snippet": item.get("snippet", ""), "tier": tier_names[idx],
            }
            if "recalled_from_topic" in item:
                entry["recalled_from_topic"] = item["recalled_from_topic"]
            merged.append(entry)
            if len(merged) >= num:
                break
    return merged


def _tiers_to_skip(tiers):
    """The fan-out tiers to leave out of this call because they keep failing (see web_search_health.tripped), as
    {tier: reason the user reads}. Never every tier: when all of them are tripped (the network itself is down) all run,
    which is also how a source that recovered is noticed. A health log that cannot be read skips nothing and says so
    in the daemon log."""
    try:
        tripped = web_search_health.tripped(tiers)
    except Exception as exc:
        _log(f"web source health unreadable, nothing skipped: {type(exc).__name__}: {exc}")
        return {}
    if len(tripped) >= len(tiers):
        return {}
    return {tier: f"skipped: failed {info['streak']} times in a row, tried again in {max(1, round(info['retry_in_s'] / 60))} min"
            for tier, info in tripped.items()}


def _fan_out_web_search(query, num, budget_s=None, site_domains=()):
    # Dispara todo o grupo `fan_out=True` de uma vez em WEB_SEARCH_EXECUTOR (pool
    # compartilhado, nunca fechado) em vez de num ThreadPoolExecutor local: um `with`
    # local bloquearia no `__exit__` até o tier mais lento terminar, mesmo depois do
    # orçamento já ter sido atingido — aqui, o que não responde a tempo continua
    # rodando sozinho em background (só telemetria, via done_callback) e a resposta
    # sai sem esperar por ele.
    futures = {}
    tiers = web_search_adapters.tiers_for_query(query)
    skipped = _tiers_to_skip(tiers)
    for tier_name, reason in skipped.items():
        _note_source(tier_name, reason=reason)
    for tier_name in tiers:
        if tier_name in skipped:
            continue
        fut = WEB_SEARCH_EXECUTOR.submit(_run_tier, tier_name, query, num)
        futures[fut] = tier_name
    who = requester.current()  # the callbacks run in the pool's threads, outside this request's context

    def _record_on_done(tier_name):
        def _cb(fut):
            try:
                fut.result()
                _record_tier_health(tier_name, success=True, who=who)
            except Exception as exc:
                _record_tier_failure(tier_name, exc, who)
        return _cb

    for fut, tier_name in futures.items():
        fut.add_done_callback(_record_on_done(tier_name))

    wait_s = WEB_SEARCH_FAN_OUT_BUDGET_S if budget_s is None else min(WEB_SEARCH_FAN_OUT_BUDGET_S, budget_s)
    done, _pending = concurrent.futures.wait(futures.keys(), timeout=wait_s)
    collected = []
    errors = []
    for fut in done:
        tier_name = futures[fut]
        try:
            raw_results = fut.result()
            _note_source(tier_name)
            try:
                _note_quota_reserve(tier_name)
            except Exception as quota_exc:
                _log(f"quota notice skipped for {tier_name}: {type(quota_exc).__name__}: {quota_exc}")
            raw_results = _filter_site_results(raw_results, site_domains)
            if not raw_results:
                continue
            collected.append((tier_name, raw_results))
            _remember_site_results(query, tier_name, raw_results)
        except Exception as exc:
            _note_source(tier_name, exc)
            errors.append(_sanitize_text(f"{tier_name}: {type(exc).__name__}: {exc}"))
    for fut, tier_name in futures.items():
        if fut not in done:
            _note_source(tier_name, reason="no answer in time")
    return collected, errors


WEB_SEARCH_FAILED_KEY = "tool:web_search"


def _handle_web_search(arguments):
    return contextvars.copy_context().run(_handle_web_search_isolated, arguments)


def _handle_web_search_isolated(arguments):
    try:
        fetch_top, fetch_prompt = _fetch_top_arguments(arguments)
        text = _handle_web_search_body(arguments)
    except Exception as exc:
        web_fetch.mark_failed(WEB_SEARCH_FAILED_KEY)
        trace = _WEB_TRACE.get()
        if trace is not None and "started" in trace:
            started = trace.pop("started")
            _metric("web_search", error=type(exc).__name__, elapsed_s=round(time.monotonic() - started, 2), **trace)
        raise
    if not fetch_top:
        return text
    return text + _fetch_top_pages(_WEB_ROWS.get() or [], fetch_top, fetch_prompt)


def _fetch_top_arguments(arguments):
    """`(fetch_top, fetch_prompt)` of a web_search call, `(0, None)` when it reads no result page. Raises ValueError for
    a count outside 0..web_fetch_many.MAX_URLS, a missing or oversized prompt, a prompt without a count, or a depth other
    than 'quick', so a malformed call fails before the search runs."""
    fetch_top = _parse_bounded_int(arguments.get("fetch_top"), default=0, min_v=0, max_v=web_fetch_many.MAX_URLS,
                                   field_name="fetch_top")
    prompt = arguments.get("fetch_prompt")
    if not fetch_top:
        if prompt is not None:
            raise ValueError("web_search 'fetch_prompt' only applies with 'fetch_top' above 0")
        return 0, None
    if arguments.get("depth") not in (None, "quick"):
        raise ValueError("web_search 'fetch_top' is only supported with depth='quick'; with depth='deep' or 'research' "
                         "read the pages afterwards with web_fetch_many")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > web_fetch_many.MAX_PROMPT_CHARS:
        raise ValueError("web_search with 'fetch_top' requires 'fetch_prompt': what to extract from each page "
                         f"(at most {web_fetch_many.MAX_PROMPT_CHARS} characters)")
    return fetch_top, prompt


def _fetch_top_pages(rows, count, prompt):
    """The text appended to the search results: the web_fetch_many report of the first `count` result URLs. A page that
    fails shows its ERROR line and, even when every page fails, the search results already produced are still returned."""
    urls = [row["url"] for row in rows if isinstance(row, dict) and isinstance(row.get("url"), str)
            and row["url"].startswith(("http://", "https://")) and len(row["url"]) <= web_fetch_many.MAX_URL_CHARS]
    if not urls:
        return "\nfetch_top: the results have no URL to read.\n"
    try:
        report = _handle_web_fetch_many({"urls": urls[:count], "prompt": prompt})
    except RuntimeError as exc:
        report = str(exc)
    return f"\nfetch_top: the first {min(count, len(urls))} result URLs read with fetch_prompt.\n{report}\n"


def _handle_web_search_body(arguments):
    query = arguments.get("query")
    if not query:
        raise ValueError("web_search requires 'query'")
    if len(query) > WEB_SEARCH_MAX_QUERY_CHARS:
        raise ValueError(f"'query' too long ({len(query)} characters) — maximum {WEB_SEARCH_MAX_QUERY_CHARS}")
    scope = arguments.get("scope")
    depth = arguments.get("depth")
    num = _parse_bounded_int(arguments.get("num"), default=8, min_v=1, max_v=20, field_name="num")
    query_en = arguments.get("query_en")
    if depth in (None, "quick"):
        if not isinstance(query_en, str) or not query_en.strip():
            raise ValueError("web_search with depth='quick' requires 'query_en': the query in English "
                             "(repeat query if it is already in English)")
        if len(query_en) > WEB_SEARCH_MAX_QUERY_CHARS:
            raise ValueError(f"'query_en' too long ({len(query_en)} characters) — maximum {WEB_SEARCH_MAX_QUERY_CHARS}")

    if depth in ("deep", "research"):
        _require_valid_credential()
    if depth == "deep":
        # Modo determinístico por código, não decidido por modelo: profundidade
        # "deep" é sempre assíncrona e sempre Tier 4 — ver ADR 0006.
        job_id = uuid.uuid4().hex
        _set_job(job_id, status="pending", result=None, error=None, created_at=time.time())
        try:
            DEEP_JOB_EXECUTOR.submit(contextvars.copy_context().run, _run_deep_job, job_id, query, scope)
        except Exception as exc:
            # Se o submit() em si falhar (pool fechado/saturado), o job já foi
            # registrado como "pending" — sem isto, ficaria assim pra sempre,
            # já que nenhum worker nunca chegaria a chamar _set_job de novo.
            _set_job(job_id, status="error", result=None, error=_sanitize_text(f"{type(exc).__name__}: {exc}"), created_at=time.time())
        return _to_json_sanitized({"job_id": job_id, "status": "pending"})

    if depth == "research":
        job_id = uuid.uuid4().hex
        _set_job(job_id, status="pending", result=None, error=None, created_at=time.time())
        try:
            RESEARCH_JOB_EXECUTOR.submit(contextvars.copy_context().run, _run_research_job, job_id, query, num, scope)
        except Exception as exc:
            _set_job(job_id, status="error", result=None, error=_sanitize_text(f"{type(exc).__name__}: {exc}"), created_at=time.time())
        return _to_json_sanitized({"job_id": job_id, "status": "pending"})

    warnings = []
    _WEB_WARNINGS.set(warnings)
    _start_web_sources()
    _WEB_TRACE.set({"started": time.monotonic(), "cache": "fresh", "probe": False,
                    "bilingual": _normalized(query_en) != _normalized(query)})
    problem = _gateway_problem()
    _web_trace(degraded=bool(problem))
    if problem:
        model_client.OFFLINE.set(problem)
        warnings.append("Model gateway unavailable: web sources only, no coverage assessment, "
                        "no similarity reuse and no volatility judgment. " + problem)
    cfg = config.load_config()
    timeout_s = config.clamp_quick_search_timeout(cfg.get("quick_search_timeout_s"))
    deadline = time.monotonic() + timeout_s
    cache_query = query if _normalized(query_en) == _normalized(query) else f"{query} | {query_en}"
    try:
        cached, topic_vector = _validated_cache_result(
            "quick", cache_query, scope, cfg, "" if problem else model_client.get_token(), deadline, requested_num=num,
        )
    except Exception as exc:
        _log(f"research cache unavailable on this call: {type(exc).__name__}: {exc}")
        _web_warn(f"Research cache unavailable on this call: {type(exc).__name__}: {exc}"[:300])
        cached, topic_vector = None, None
    if cached:
        entry, status = cached
        _web_trace(cache=status, volatility=(entry.get("classification") or {}).get("volatility"))
        return _quick_output(_annotate_quick_results(
            entry["result"]["rows"][:num], entry["classification"], _cache_trace(entry, status),
        ), warnings)
    direct_security = freshness.npm_version_security_only(query)
    if freshness.npm_version_only(query) or direct_security:
        evidence = freshness.npm_registry_evidence(freshness.npm_package(query))
        if evidence:
            results = [evidence]
            if direct_security:
                osv = freshness.npm_osv_evidence(evidence["npm_package"], evidence["npm_version"])
                if osv:
                    results.append(osv)
            if not direct_security or (len(results) == 2 and num >= 2):
                results = results[:num]
                classification = _store_fresh_research(
                    "quick", cache_query, scope, {"rows": results, "requested_num": num},
                    results, cfg, topic_vector,
                )
                return _quick_output(_annotate_quick_results(results, classification), warnings)
    results = _bilingual_search(query, query_en, num, scope, deadline)
    results = _with_npm_evidence(query, results, num)
    classification = _store_fresh_research(
        "quick", cache_query, scope, {"rows": results, "requested_num": num}, results, cfg,
        topic_vector,
    )
    return _quick_output(_annotate_quick_results(results, classification), warnings)


def _to_yaml_dated(rows):
    """`_to_yaml` of the search result rows with the citation date as a YAML comment, `# (accessed YYYY-MM-DD)`, at the
    end of each `url:` line: the day the result was retrieved (`searched_at` for a result served from the research cache,
    today for a fresh one). A comment keeps the parsed data identical."""
    today = datetime.date.today().isoformat()
    lines = []
    for row in rows:
        searched = str(row.get("searched_at") or "")[:10]
        accessed = searched if re.fullmatch(r"\d{4}-\d{2}-\d{2}", searched) else today
        lines += [f"{line}  # (accessed {accessed})" if line[2:].startswith("url:") else line
                  for line in _to_yaml([row]).rstrip("\n").split("\n")]
    return "\n".join(lines) + "\n"


def _quick_output(rows, warnings):
    _WEB_ROWS.set(rows)
    notice = _degradation_notice()
    if notice and notice not in warnings:
        warnings.append(notice)
        _log(notice)
        _web_trace(degraded=True)
    quota_notice = _quota_notice()
    if quota_notice and quota_notice not in warnings:
        warnings.append(quota_notice)
        _log(quota_notice)
    if not rows:
        web_fetch.mark_failed(WEB_SEARCH_FAILED_KEY)
    trace = _WEB_TRACE.get()
    if trace is not None:
        started = trace.pop("started")
        _metric("web_search", warnings=len(warnings), elapsed_s=round(time.monotonic() - started, 2), **trace)
    lines = ["results:" if rows else "results: []"]
    lines += ["  " + line for line in _to_yaml_dated(rows).rstrip("\n").split("\n")] if rows else []
    if warnings:
        lines += ["warnings:"] + [f"  - {_yaml_scalar(warning)}" for warning in warnings]
    return "\n".join(lines) + "\n"


def _research_time_left(deadline):
    if deadline is None:
        return None
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("total research time exhausted")
    return left


def _web_results_need_more(query, results, num, scope, model, assess_semantic, deadline=None):
    """Decide se outra fonte acrescentaria cobertura útil à busca rápida."""
    if not results:
        return True
    domains = {_domain_of(row.get("url", "")) for row in results}
    domains.discard("")
    if sum(bool((row.get("snippet") or "").strip()) for row in results) < max(1, len(results) // 2):
        return True
    if assess_semantic and model:
        try:
            left = _research_time_left(deadline)
            if left is not None and left < 0.5:
                raise TimeoutError("search assessment deadline exhausted")
            need_more, _reason = router.assess_web_search_results(
                query, results, num, scope, model, timeout=min(12, left) if left else 12,
            )
            return need_more
        except Exception as exc:
            _web_model_warn(f"Model coverage assessment unavailable; mechanical criterion used: {type(exc).__name__}: {exc}"[:300])
    # `num` é teto, não uma meta obrigatória. Em research o pesquisador e o
    # crítico julgam cobertura e diversidade depois da busca; exigir dois
    # domínios aqui nunca terminaria uma consulta restrita por `site:`.
    minimum = min(num, 3 if assess_semantic else 2)
    return len(results) < minimum or (assess_semantic and len(domains) < min(num, 2))


def _memory_snapshot():
    try:
        return site_memory.snapshot()
    except Exception:
        return []


def _enabled_http_fallbacks():
    """The HTTP fallback tiers worth trying: those that need the user's own key or instance only when it is set. A key
    that is saved but cannot be read is reported as a dropped source instead of being skipped silently."""
    enabled = []
    for name in web_search_adapters.HTTP_FALLBACK_TIERS:
        status = config.provider_key_status(name) if name in config.WEB_PROVIDER_KEY_REQUIRED else "configured"
        if status == "unreadable":
            _note_source(name, reason="the saved key cannot be read; enter it again in the setup screen")
        elif status == "configured":
            enabled.append(name)
    return enabled


def _search_web_once(query, num, scope, deadline=None, assess_semantic=False,
                     site_domains=None, allow_recall=True, memory_before=None, single_browser=False):
    """Busca uma rodada; amplia fontes só quando o resultado segue insuficiente."""
    # O fan-out grava achados em site_memory. Congelar o estado antes dele impede
    # comparar a query com os próprios resultados recém-gravados (score 1,0).
    if memory_before is None:
        memory_before = _memory_snapshot()
    domains = _site_domains_from_query(query) if site_domains is None else tuple(site_domains)
    fanout_options = {"budget_s": _research_time_left(deadline)}
    if domains:
        fanout_options["site_domains"] = domains
    collected, errors = _fan_out_web_search(query, num, **fanout_options)
    if domains:
        collected = [(tier, filtered) for tier, raw in collected
                     if (filtered := _filter_site_results(raw, domains))]
    try:
        _research_time_left(deadline)
    except TimeoutError:
        if collected:
            return _merge_diverse_results(collected, num)
        raise
    correlation_options = {"deadline": deadline} if deadline is not None else {}
    if not allow_recall:
        correlation_options["include_content"] = False
    boost_domains, recalled = _site_memory_correlate(query, memory_before, **correlation_options)
    recalled = _filter_site_results(recalled, domains)
    if recalled and allow_recall:
        # `recalled` entra como tier "memoria" no round-robin/dedup de _merge_diverse_results.
        collected.append(("memoria", recalled))
    results = _merge_diverse_results(collected, num, boost_domains) if collected else []
    cfg = config.load_config()
    router_model = cfg.get("router_model")
    if not _web_results_need_more(query, results, num, scope, router_model, assess_semantic, deadline):
        return results

    # Chave opcional: os adaptadores escolhem keyless quando nenhuma foi configurada.
    # Provedores com cota por IP não participam do fan-out em toda chamada.
    for tier_name in _enabled_http_fallbacks():
        try:
            left = _research_time_left(deadline)
        except TimeoutError:
            if results:
                return results
            raise
        try:
            raw_results = _filter_site_results(
                _run_tier(tier_name, query, num, timeout_s=left), domains,
            )
            if not raw_results:
                raise RuntimeError("zero results in the requested domain")
        except Exception as exc:
            _record_tier_failure(tier_name, exc)
            _note_source(tier_name, exc)
            errors.append(_sanitize_text(f"{tier_name}: {type(exc).__name__}: {exc}"))
            continue
        _note_source(tier_name)
        _record_tier_health(tier_name, success=True)
        _remember_site_results(query, tier_name, raw_results)
        collected.insert(0, (tier_name, raw_results))
        results = _merge_diverse_results(collected, num, boost_domains)
        if not _web_results_need_more(query, results, num, scope, router_model, assess_semantic, deadline):
            return results

    # Navegadores só entram se as fontes HTTP ainda não cobrem a consulta.
    try:
        left = _research_time_left(deadline)
    except TimeoutError:
        if results:
            return results
        raise
    # Quick mode keeps camoufox first: a startpage chosen first runs until the deadline when it fails.
    browser_model = router_model if not single_browser and (left is None or left > 45) else None
    tier_order = _web_search_tier_order(query, scope, browser_model, web_search_adapters.BROWSER_FALLBACK_TIERS)
    for tier_name in tier_order:
        try:
            left = _research_time_left(deadline)
        except TimeoutError:
            if results:
                return results
            raise
        try:
            raw_results = _filter_site_results(
                _run_tier(tier_name, query, num, timeout_s=left), domains,
            )
            if not raw_results:
                raise RuntimeError("zero results in the requested domain")
        except Exception as exc:
            _record_tier_failure(tier_name, exc)
            _note_source(tier_name, exc)
            errors.append(_sanitize_text(f"{tier_name}: {type(exc).__name__}: {exc}"))
            continue
        _note_source(tier_name)
        _record_tier_health(tier_name, success=True)
        _remember_site_results(query, tier_name, raw_results)
        collected.insert(0, (tier_name, raw_results))
        results = _merge_diverse_results(collected, num, boost_domains)
        # Quick mode: a failing browser runs until the deadline (83-99 s measured), so the next one only covers a failure.
        if single_browser or not _web_results_need_more(query, results, num, scope, router_model, assess_semantic, deadline):
            return results

    if results:
        return results

    raise RuntimeError("All search tiers failed - " + "; ".join(errors))


def _cache_namespace(depth, scope):
    normalized = " ".join(str(scope or "").casefold().split())
    return depth + "|" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def _cache_match(depth, query, scope, cfg, token, deadline):
    """Exato primeiro; aproximação semântica exige confirmação do mesmo fato."""
    entries = research_cache.candidates(_cache_namespace(depth, scope), query)
    if not entries:
        return None, None
    normalized = _normalized(query)
    for entry in entries:
        if _normalized(entry.get("query")) == normalized:
            stored = entry.get("topic_vector") or {}
            model = _web_embedder(cfg)
            return entry, (stored.get("values") if model and stored.get("model") == model else None)
    if freshness.npm_version_only(query) or freshness.npm_version_security_only(query):
        package = freshness.npm_package(query)
        wants_security = freshness.npm_security_intent(query)
        for entry in entries:
            classified = entry.get("classification") or {}
            if (classified.get("npm_package") == package
                    and bool(classified.get("security_intent")) == wants_security):
                return entry, None
    if model_client.OFFLINE.get():
        return None, None
    embed_model, rerank, problem = _web_memory_models(cfg, token)
    match_model = cfg.get("router_model") or cfg.get("research_model")
    if problem or not match_model:
        reasons = [text for text in (problem, "" if match_model else "router_model missing") if text]
        _web_model_warn("Reuse of similar searches off (only the same question is reused): " + "; ".join(reasons) + ".")
        return None, None
    entries = [entry for entry in entries
               if (entry.get("topic_vector") or {}).get("model") == embed_model]
    if not entries:
        return None, None
    try:
        vector = _embed(embed_model, [query], token, deadline=deadline)[0]
        scored = sorted(((indexer.cosine_similarity(vector, entry["topic_vector"]["values"]), i)
                         for i, entry in enumerate(entries)), reverse=True)
        candidates = [i for score, i in scored[:10] if score >= SIMILAR_SEARCH_MIN_COSINE[config.embedder(cfg)]]
        if not candidates:
            return None, vector
        topics = [str(entries[i].get("query") or "") for i in candidates]
        ranked = rerank(query, topics, min(3, len(candidates)), deadline=deadline)
        for row in ranked[:3]:
            index = row.get("index")
            if not isinstance(index, int) or not 0 <= index < len(candidates):
                continue
            if float(row.get("relevance_score") or 0) < 0.12:
                continue
            entry = entries[candidates[index]]
            if freshness.same_fact(query, entry["query"],
                                   entry.get("classification", {}).get("subject", ""), match_model,
                                   timeout=min(12, _research_time_left(deadline))):
                return entry, vector
    except Exception as exc:
        _log(f"semantic cache match failed: {type(exc).__name__}: {exc}")
        _web_model_warn(f"Reuse of similar searches failed on this call: {type(exc).__name__}: {exc}"[:300])
        return None, None
    return None, vector


def _bilingual_search(query, query_en, num, scope, deadline):
    if _normalized(query_en) == _normalized(query):
        return _search_web_once(query, num, scope, deadline=deadline, assess_semantic=True, allow_recall=False,
                                single_browser=True)
    domains = tuple(dict.fromkeys(_site_domains_from_query(query) + _site_domains_from_query(query_en))) or None
    options = {"deadline": deadline, "assess_semantic": True, "allow_recall": False, "single_browser": True,
               "site_domains": domains, "memory_before": _memory_snapshot()}
    if domains:
        query, query_en = _with_site_operator(query, domains), _with_site_operator(query_en, domains)
    context = contextvars.copy_context()
    english = WEB_LANG_EXECUTOR.submit(context.run, _search_web_once, query_en, num, scope, **options)
    original_error = english_error = None
    try:
        original = _search_web_once(query, num, scope, **options)
    except Exception as exc:
        original, original_error = [], exc
    try:
        translated = english.result()
    except Exception as exc:
        translated, english_error = [], exc
    if original_error and english_error:
        raise RuntimeError(f"search failed in both languages — original: {original_error}; English: {english_error}")
    if original_error or english_error:
        failed, error = ("original", original_error) if original_error else ("English", english_error)
        _log(f"{failed} search failed; results from the other language only: {type(error).__name__}: {error}")
        _web_warn(f"{failed} search failed; results from the other language only: {type(error).__name__}: {error}"[:300])
    merged, seen = [], set()
    for pair in itertools.zip_longest(translated, original):
        for row in pair:
            if row and (not row.get("url") or row["url"] not in seen):
                seen.add(row.get("url"))
                merged.append(row)
    return merged[:num]


def _validated_cache_result(depth, query, scope, cfg, token, deadline, requested_num=None):
    """Devolve ((entrada, status) ou None, vetor da consulta) para reaproveitar na gravação."""
    entry, topic_vector = _cache_match(depth, query, scope, cfg, token, deadline)
    if not entry:
        return None, topic_vector
    if (depth == "quick" and requested_num is not None
            and int(entry.get("result", {}).get("requested_num") or 0) < requested_num):
        return None, topic_vector
    pending = (entry.get("classification") or {}).get("volatility") == "pending"
    if (pending and not model_client.OFFLINE.get() and time.time() - entry["saved_at"] > WEB_CACHE_PENDING_GRACE_S
            and _claim_completion(entry["id"], entry["saved_at"])):
        sources = entry["result"].get("rows") if depth == "quick" else entry["result"].get("sources")
        context = contextvars.copy_context()
        WEB_CACHE_EXECUTOR.submit(context.run, _complete_research, _cache_namespace(depth, scope), entry["query"],
                                  entry["saved_at"], sources or [], entry["classification"], cfg, None)
    hit = _revalidated(depth, entry, cfg, deadline)
    if hit and topic_vector is not None and not pending and _normalized(entry["query"]) != _normalized(query):
        research_cache.put(_cache_namespace(depth, scope), query, entry["result"], entry["classification"],
                           _web_embedder(cfg), topic_vector, origin=entry)
    return hit, topic_vector


def _normalized(text):
    return " ".join(str(text or "").casefold().split())


def _mark_checked(entry, status):
    research_cache.mark_validated(entry["id"])
    entry["validated_at"] = time.time()
    return entry, status


def _cache_trace(entry, status):
    stamp = lambda ts: time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
    return {"status": status, "searched_at": stamp(entry["saved_at"]),
            "checked_at": stamp(entry["validated_at"]),
            "cached_query": entry.get("origin_query") or entry["query"]}


def _revalidated(depth, entry, cfg, deadline):
    classification = entry.get("classification") or {}
    level = classification.get("volatility", "high")
    ttl = freshness.TTL_SECONDS.get(level, 0)
    if ttl and time.time() - entry["validated_at"] < ttl:
        return entry, "within_ttl"
    npm_package = classification.get("npm_package")
    npm_version = classification.get("npm_version")
    if npm_package and npm_version:
        current = freshness.npm_registry_evidence(npm_package)
        if current:
            if current["npm_version"] != npm_version:
                research_cache.discard(entry["id"])
                return None
            if not classification.get("security_intent"):
                return _mark_checked(entry, "registry_verified")
            baseline = classification.get("npm_advisories")
            if baseline is not None:
                current_ids = freshness.npm_advisories(npm_package, npm_version)
                if current_ids is not None:
                    if current_ids == baseline:
                        return _mark_checked(entry, "registry_osv_verified")
                    research_cache.discard(entry["id"])
                    return None
    if model_client.OFFLINE.get():
        return None
    probe_query = str(classification.get("validation_query") or "").strip()
    if not probe_query:
        return None
    domains = _site_domains_from_query(entry["query"])
    probe_query = _with_site_operator(probe_query, domains)[:WEB_SEARCH_MAX_QUERY_CHARS]
    try:
        probe_deadline = min(deadline, time.monotonic() + 45)
        _web_trace(probe=True)
        fresh = _search_web_once(
            probe_query, 5, None, deadline=probe_deadline, assess_semantic=False,
            site_domains=domains or None, allow_recall=False,
        )
        cached_content = entry["result"].get("rows", []) if depth == "quick" else entry["result"]
        model = cfg.get("router_model") or cfg.get("research_model")
        verdict, reason = freshness.validate(entry["query"], cached_content,
                                               classification, fresh, model,
                                               timeout=min(12, _research_time_left(deadline)))
    except Exception as exc:
        _log(f"change check failed; searching again: {type(exc).__name__}: {exc}")
        _web_model_warn(f"Check of the cached research failed; search redone: {type(exc).__name__}: {exc}"[:300])
        return None
    _web_trace(verdict=verdict)
    if verdict == "current":
        return _mark_checked(entry, "revalidated")
    _log(f"change check: {verdict}; searching again ({reason})")
    if verdict == "changed":
        research_cache.discard(entry["id"])
    return None


def _store_fresh_research(depth, query, scope, result, sources, cfg, topic_vector=None):
    """Grava já com volatilidade pendente; o julgamento e o vetor completam em segundo plano."""
    if not sources:
        return None
    classification = freshness.pending_classification(query)
    npm_source = next((row for row in sources if row.get("tier") == "npm_registry"), None)
    if npm_source:
        classification["npm_package"] = npm_source["npm_package"]
        classification["npm_version"] = npm_source["npm_version"]
        classification["security_intent"] = freshness.npm_security_intent(query)
        if classification["security_intent"]:
            osv_source = next((row for row in sources if row.get("tier") == "osv_api"), None)
            classification["npm_advisories"] = (osv_source["osv_advisory_ids"]
                                                 if osv_source else None)
    namespace = _cache_namespace(depth, scope)
    embed_model = _web_embedder(cfg)
    saved_at = research_cache.put(namespace, query, result, classification,
                                  embed_model if topic_vector else None, topic_vector)
    if saved_at is not None and not model_client.OFFLINE.get():
        context = contextvars.copy_context()
        WEB_CACHE_EXECUTOR.submit(context.run, _complete_research, namespace, query, saved_at,
                                  sources, classification, cfg, topic_vector)
    return classification


_COMPLETING = set()
_COMPLETING_LOCK = threading.Lock()


def _claim_completion(entry_id, saved_at):
    with _COMPLETING_LOCK:
        if (entry_id, saved_at) in _COMPLETING:
            return False
        _COMPLETING.add((entry_id, saved_at))
        return True


def _complete_research(namespace, query, saved_at, sources, pending, cfg, topic_vector):
    model = cfg.get("router_model") or cfg.get("research_model")
    classification = freshness.classify(query, sources, model, timeout=WEB_CACHE_CLASSIFY_TIMEOUT_S)
    if classification.get("error"):
        _log(f"volatility not judged; reuse requires a check: {classification['error']}")
    classification.update({key: value for key, value in pending.items()
                           if key.startswith("npm_") or key == "security_intent"})
    embed_model = _web_embedder(cfg)
    if topic_vector is None and embed_model:
        try:
            topic_vector = _embed(embed_model, [query], "" if local_embedder.is_local(embed_model)
                                  else model_client.get_token())[0]
        except Exception as exc:
            _log(f"research vector not generated; reuse by exact text only: {type(exc).__name__}: {exc}")
    if not research_cache.complete(namespace, query, saved_at, classification,
                                   embed_model if topic_vector else None, topic_vector):
        _log("research classification not saved to the cache (entry replaced or cache unavailable)")


def _with_npm_evidence(query, results, num):
    package = freshness.npm_package(query)
    if not package:
        return results
    evidence = freshness.npm_registry_evidence(package)
    if not evidence:
        return results
    domains = _site_domains_from_query(query)
    if domains and not _url_in_site_domains(evidence["url"], domains):
        return results
    official = [evidence]
    if freshness.npm_security_intent(query):
        osv = freshness.npm_osv_evidence(package, evidence["npm_version"])
        if osv:
            official.append(osv)
    if domains:
        official = [row for row in official if _url_in_site_domains(row["url"], domains)]
    seen = {row["url"] for row in official}
    return official[:num] + [row for row in results if row.get("url") not in seen][:max(0, num - len(official))]


def _annotate_quick_results(rows, classification, cache=None):
    level = (classification or {}).get("volatility")
    labels = {item.get("url"): item.get("volatility")
              for item in (classification or {}).get("items", [])}
    result = []
    for row in rows:
        item = dict(row)
        if "osv_advisory_ids" in item:
            ids = item.pop("osv_advisory_ids")
            item["osv_advisory_count"] = len(ids) if isinstance(ids, list) else 0
        if level and level != "pending":
            item["volatility"] = labels.get(item.get("url")) or level
        if cache:
            item["source_tier"] = item.get("tier", "")
            item["tier"] = "memoria_validada"
            item["cache_status"] = cache["status"]
            item["searched_at"] = cache["searched_at"]
            item["checked_at"] = cache["checked_at"]
            item["cached_query"] = cache["cached_query"]
        result.append(item)
    return result


def _record_tier_health(tier_name, success, outcome=None, who=None):
    try:
        web_search_health.record(tier_name, success, outcome, who or requester.current())
    except Exception:
        pass  # telemetria é best-effort — nunca pode derrubar uma busca já resolvida


def _record_tier_failure(tier_name, exc, who=None):
    """Health entry for a failed tier call, keeping a 429, a captcha and a quota pause apart from other errors."""
    if _is_no_hit(tier_name, exc):
        _record_tier_health(tier_name, True, None, who)
        return
    if isinstance(exc, (TierSkipped, browser_service_client.BrowserSkipped)):
        outcome = "paused"
    elif isinstance(exc, WebProviderRateLimited):
        outcome = "rate_limited"
    elif isinstance(exc, browser_service_client.BrowserCaptcha):
        outcome = "captcha"
    else:
        outcome = "failed"
    _record_tier_health(tier_name, False, outcome, who)


_is_safe_crawl_target = web_fetch.is_safe_target


def _resolve_seed_url(query):
    query = query.strip()
    if _URL_RE.match(query):
        seed_url = query
    else:
        raw_results = _run_search_script(web_search_adapters.NODE_EXECUTABLE, DDG_SEARCH_SCRIPT,
                                         [query, "--num", "1"], WEB_SEARCH_TIER1_TIMEOUT_S)
        if not raw_results:
            raise RuntimeError("Tier 1 returned no results to resolve the seed URL")
        seed_url = raw_results[0].get("url")
        if not seed_url:
            raise RuntimeError("Tier 1 returned a result without a URL")
    if not _is_safe_crawl_target(seed_url):
        raise ValueError("Seed URL rejected: it points to an internal/reserved network destination")
    return seed_url


_SCOPE_SYNTHESIS_SYSTEM_PROMPT = (
    "You are given raw Markdown scraped from one or more web pages, plus the user's "
    "original search query. Synthesize a concise, accurate answer to the query using "
    "ONLY the provided content — never outside knowledge. If the content doesn't answer "
    "the query, say so explicitly. When there is more than one source page, attribute "
    "claims to the specific URL they came from."
)


def _synthesize_deep_content(query, pages, scope_model):
    combined = ""
    sources = []
    for page in pages:
        remaining = DEEP_JOB_SYNTHESIS_MAX_CHARS - len(combined)
        if remaining <= 0:
            break
        chunk = page.get("markdown", "")[:remaining]
        combined += f"\n\n--- Source: {page.get('url', '')} ---\n{chunk}"
        # chars = quanto do chunk de fato entrou no prompt, não o tamanho bruto
        # da página — sources é o que foi realmente considerado na síntese.
        sources.append({"url": page.get("url", ""), "chars": len(chunk)})
    if not scope_model:
        # Sem scope_model configurado: devolve o próprio conteúdo bruto truncado
        # em vez de falhar o job inteiro — síntese é um refinamento, não um
        # requisito pra o job ter um resultado utilizável.
        return combined[:2000], sources
    token = model_client.get_token()
    response = model_client.fetch(
        "/v1/chat/completions", token, method="POST",
        body={
            "model": scope_model,
            "messages": [
                {"role": "system", "content": _SCOPE_SYNTHESIS_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps({"query": query, "content": combined}, ensure_ascii=False)},
            ],
            "temperature": 0,
        },
        # Default de model_client.fetch (15s) é curto pra até 100k chars de
        # contexto — a etapa de crawl já tem orçamento próprio (DEEP_JOB_TIMEOUT_S),
        # a síntese precisa do seu.
        timeout=90,
    )
    summary = response["choices"][0]["message"]["content"]
    return summary, sources


def _run_deep_job(job_id, query, scope):
    # Roda num worker de background (DEEP_JOB_EXECUTOR) — precisa cobrir QUALQUER
    # exceção e sempre concluir com _set_job: se o worker morrer sem atualizar o
    # job, ele fica "pending" pra sempre do ponto de vista de web_search_result,
    # sem qualquer forma do cliente saber que o worker já não existe mais.
    try:
        cfg = config.load_config()
        scope_model = cfg.get("scope_model") or cfg.get("router_model")
        seed_url = _resolve_seed_url(query)
        raw = _run_search_script(
            CAMOUFOX_VENV_PYTHON, CRAWL4AI_SEARCH_SCRIPT,
            [seed_url, "--max-pages", str(DEEP_JOB_MAX_PAGES)], DEEP_JOB_TIMEOUT_S,
        )
        pages = raw.get("pages") if isinstance(raw, dict) else None
        if not pages:
            raise RuntimeError("Tier 4 returned no pages")
        summary, sources = _synthesize_deep_content(query, pages, scope_model)
        _set_job(
            job_id, status="done", error=None,
            result={"summary": _sanitize_text(summary), "sources": sources, "seed_url": seed_url},
            created_at=_jobs.get(job_id, {}).get("created_at", time.time()),
        )
    except Exception as exc:
        _set_job(
            job_id, status="error", result=None,
            error=_sanitize_text(f"{type(exc).__name__}: {exc}"),
            created_at=_jobs.get(job_id, {}).get("created_at", time.time()),
        )


# Schemas/prompts validados em .vscode/scripts/_spike-stop-decision-real-summary-test.py
# contra achados reais (não sintéticos) — ver design/planos/
# smart-tool-agente-pesquisa-item1-integracao.md.
_RESEARCH_FINDINGS_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_findings",
        "description": "Summarize what the research so far has found, structured for a downstream sufficiency check.",
        "parameters": {
            "type": "object",
            "properties": {
                "findings": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "claim": {"type": "string"},
                            "sources": {"type": "array", "items": {"type": "string"}},
                            "confidence": {"type": "string", "enum": ["alta", "media", "baixa"]},
                            "depth": {"type": "string", "enum": ["snippet", "pagina_completa"]},
                        },
                        "required": ["claim", "sources", "confidence", "depth"],
                    },
                },
                "gaps": {"type": "array", "items": {"type": "string"}, "description": "Aspects of the topic not yet covered."},
                "source_diversity": {
                    "type": "object",
                    "properties": {
                        "independent_domains": {"type": "integer"},
                        "conflicting_claims": {"type": "boolean"},
                    },
                    "required": ["independent_domains", "conflicting_claims"],
                },
            },
            "required": ["findings", "gaps", "source_diversity"],
        },
    },
}

_RESEARCH_DECISION_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_decision",
        "description": "Decide if the research loop should continue or stop.",
        "parameters": {
            "type": "object",
            "properties": {
                "continue_research": {"type": "boolean"},
                "reason": {"type": "string", "description": "One sentence justification."},
            },
            "required": ["continue_research", "reason"],
        },
    },
}

_RESEARCH_PLANNER_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_next_query",
        "description": "Propose the next search query to fill the most relevant known gap.",
        "parameters": {
            "type": "object",
            "properties": {
                "next_query": {"type": "string", "description": "A search-engine query, not a restatement of the original topic."},
                "reason": {"type": "string", "description": "Which gap this targets and why."},
            },
            "required": ["next_query", "reason"],
        },
    },
}

_RESEARCHER_SYSTEM_PROMPT = (
    "You are the research step of a web-research loop. You receive raw search-result "
    "snippets (title/url/snippet) for a topic and must synthesize what they show. Answer "
    "with a structured summary: one entry per distinct claim (not per "
    "source), tagging confidence and whether you only saw a snippet (not the full page). "
    "List real gaps -- aspects of the topic these snippets do not cover at all."
)

_RESEARCH_CRITIC_SYSTEM_PROMPT = (
    "You decide whether a web-research loop should keep searching or stop and synthesize "
    "an answer now. You receive the original topic, the iteration budget used so far, and "
    "a STRUCTURED summary of findings (claims with confidence/depth, known gaps, source "
    "diversity).\n\n"
    "The 'gaps' list is NOT a checklist you must clear before stopping -- the researcher "
    "lists every direction it could still explore, and for any real topic that list is "
    "never empty. Judge each gap by whether it would change the answer to what was "
    "actually asked, not by whether more depth is theoretically available. A gap is worth "
    "another iteration only if: the topic explicitly asked for that aspect, or the "
    "high-confidence findings so far are too thin/contradictory to answer at all. "
    "Exhaustive completeness (primary sources, compliance detail, edge cases nobody asked "
    "about) is never on its own a reason to continue. Answer with the JSON object."
)

_RESEARCH_PLANNER_SYSTEM_PROMPT = (
    "You plan the next search query for a web-research loop that already ran once and "
    "was told to continue. You receive the original topic, the queries already searched, "
    "and the structured findings/gaps so far. Propose ONE search-engine query targeting "
    "the single gap most relevant to the original topic -- never repeat a query already "
    "searched, and never just restate the original topic verbatim (that would return the "
    "same pages again). Answer with the JSON object."
)


def _research_llm_call(model, token, system_prompt, user_content, tool, timeout=30):
    return model_client.structured(model, system_prompt, user_content, tool, timeout=timeout)


def _call_researcher(topic, raw_results, token, model, timeout=30):
    snippets_text = "\n".join(
        f"- {r.get('title', '')} ({r.get('url', '')}): {r.get('snippet', '')}" for r in raw_results
    )
    user_content = f"Topic: {topic}\n\nRaw search snippets:\n{snippets_text}"
    summary = _research_llm_call(model, token, _RESEARCHER_SYSTEM_PROMPT, user_content, _RESEARCH_FINDINGS_TOOL, timeout=timeout)
    # O modelo pode citar uma URL real que conhece de fora dos snippets. O agente
    # chamador recebe só estas fontes, então tal claim pareceria verificável sem ser.
    # Preserva os achados sustentados e transforma os demais em gap para o planner.
    observed_urls = {r.get("url") for r in raw_results if isinstance(r, dict) and r.get("url")}
    backed = []
    rejected = 0
    for item in summary["findings"]:
        cited = item["sources"]
        if cited and all(isinstance(url, str) and url in observed_urls for url in cited):
            backed.append(item)
        else:
            rejected += 1
    summary["findings"] = backed
    if rejected:
        summary["gaps"].append(
            f"{rejected} finding(s) cited sources missing from the results; locate those pages before asserting them."
        )
    return summary


def _call_critic(topic, budget_used, findings, token, model, timeout=30):
    user_content = (
        f"Topic: {topic}\nBudget used: {budget_used}\n"
        f"Structured findings so far (JSON): {json.dumps(findings, ensure_ascii=False)}"
    )
    args = _research_llm_call(model, token, _RESEARCH_CRITIC_SYSTEM_PROMPT, user_content, _RESEARCH_DECISION_TOOL, timeout=timeout)
    return args["continue_research"], args["reason"]


def _call_planner(topic, queries_tried, findings, token, model, timeout=30):
    user_content = (
        f"Original topic: {topic}\n"
        f"Queries already searched: {json.dumps(queries_tried, ensure_ascii=False)}\n"
        f"Structured findings/gaps so far (JSON): {json.dumps(findings, ensure_ascii=False)}"
    )
    args = _research_llm_call(model, token, _RESEARCH_PLANNER_SYSTEM_PROMPT, user_content, _RESEARCH_PLANNER_TOOL, timeout=timeout)
    next_query = " ".join(str(args.get("next_query") or "").split())
    tried = {" ".join(query.split()).casefold() for query in queries_tried}
    if not next_query or next_query.casefold() in tried:
        raise ValueError("planner did not propose a new sub-search")
    if len(next_query) > WEB_SEARCH_MAX_QUERY_CHARS:
        raise ValueError("planner proposed a sub-search that is too long")
    return next_query, args.get("reason", "")


def _run_research_job(job_id, topic, num, scope=None):
    # Roda em RESEARCH_JOB_EXECUTOR (pool próprio, separado de DEEP_JOB_EXECUTOR e
    # WEB_SEARCH_EXECUTOR) — mesmo contrato de _run_deep_job: qualquer exceção sempre
    # termina em _set_job, nunca deixa o job "pending" pra sempre.
    try:
        started = time.monotonic()
        deadline = started + RESEARCH_JOB_TIMEOUT_S
        # Uma busca com fallback lento não pode consumir o prazo do pesquisador
        # e devolver fontes sem findings. O espaço reservado cobre até duas
        # chamadas LLM (pesquisador + crítico); em testes com prazo curto, usa
        # no máximo metade do orçamento para preservar a verificação existente.
        llm_reserve = min(RESEARCH_LLM_RESERVE_S, RESEARCH_JOB_TIMEOUT_S / 2)
        search_deadline = deadline - llm_reserve
        cfg = config.load_config()
        model = cfg.get("research_model") or cfg.get("router_model")
        if not model:
            raise RuntimeError("No research_model/router_model configured")
        max_iterations = config.clamp_research_max_iterations(cfg.get("research_max_iterations"))
        token = model_client.get_token()
        try:
            cached, topic_vector = _validated_cache_result(
                "research", topic, scope, cfg, token, time.monotonic() + RESEARCH_CACHE_CHECK_S)
        except Exception as exc:
            _log(f"research cache unavailable on this call: {type(exc).__name__}: {exc}")
            cached, topic_vector = None, None
        if cached:
            entry, cache_status = cached
            result = dict(entry["result"])
            result["volatility"] = entry["classification"]
            result["cache"] = _cache_trace(entry, cache_status)
            _set_job(job_id, status="done", error=None, result=result,
                     created_at=_jobs.get(job_id, {}).get("created_at", time.time()))
            return
        deadline = time.monotonic() + RESEARCH_JOB_TIMEOUT_S
        search_deadline = deadline - llm_reserve

        queries_tried = [topic]
        current_query = topic
        site_domains = _site_domains_from_query(topic)
        all_raw = []
        findings = {}
        rounds = []
        # Só pra `research_metrics`: quanto cada rodada acrescenta de fato.
        urls_seen = set()
        round_gains = []
        stopped_by = "budget"

        for i in range(max_iterations):
            if time.monotonic() >= search_deadline:
                if all_raw:
                    stopped_by = "time_budget"
                    break
                raise TimeoutError("search time exhausted before getting sources")
            try:
                search_options = {"deadline": search_deadline}
                if site_domains:
                    search_options["site_domains"] = site_domains
                round_results = _search_web_once(
                    current_query, num, scope, allow_recall=False, **search_options,
                )
                round_results = _with_npm_evidence(current_query, round_results, num)
            except Exception as exc:
                # Fontes já reunidas em rodadas anteriores continuam úteis. Na primeira
                # rodada, sem fonte alguma, o job falha em vez de pedir ao LLM que
                # invente achados a partir de uma lista vazia.
                if not all_raw:
                    raise
                rounds.append({
                    "query": current_query, "results_count": 0,
                    "continue": False, "reason": f"stopped by a search error: {type(exc).__name__}: {exc}",
                })
                round_gains.append({"new_urls": 0})
                stopped_by = "timeout" if isinstance(exc, TimeoutError) else "error"
                break
            all_raw.extend(round_results)
            round_urls = {r.get("url") for r in round_results if r.get("url")}
            gain = {"new_urls": len(round_urls - urls_seen)}
            urls_seen |= round_urls
            round_gains.append(gain)

            # Pesquisador/crítico falhando (timeout, resposta sem tool-call, etc.) não pode
            # descartar os resultados de busca já acumulados em `all_raw` -- sai do loop com
            # o que já tem em vez de derrubar o job inteiro (`findings` mantém o valor da
            # última rodada bem-sucedida, `all_raw` já foi estendido acima).
            try:
                findings = _call_researcher(
                    topic, all_raw, token, model,
                    timeout=min(RESEARCH_LLM_TIMEOUT_S, _research_time_left(deadline)),
                )
                if isinstance(findings, dict):
                    gain["findings"] = len(findings.get("findings") or [])
                    gain["gaps"] = len(findings.get("gaps") or [])
                budget_used = f"{i + 1}/{max_iterations} iterations"
                continue_research, reason = _call_critic(
                    topic, budget_used, findings, token, model,
                    timeout=min(RESEARCH_LLM_TIMEOUT_S, _research_time_left(deadline)),
                )
            except Exception as exc:
                rounds.append({
                    "query": current_query, "results_count": len(round_results),
                    "continue": False, "reason": f"stopped by an error in the round: {type(exc).__name__}: {exc}",
                })
                stopped_by = "timeout" if isinstance(exc, TimeoutError) else "error"
                break

            rounds.append({
                "query": current_query, "results_count": len(round_results),
                "continue": continue_research, "reason": reason,
            })

            if not continue_research:
                stopped_by = "critic"
                break
            if i == max_iterations - 1:
                break
            if time.monotonic() >= search_deadline:
                stopped_by = "time_budget"
                break

            try:
                planned_query, _planner_reason = _call_planner(
                    topic, queries_tried, findings, token, model,
                    timeout=min(RESEARCH_LLM_TIMEOUT_S, _research_time_left(deadline)),
                )
                current_query = _with_site_operator(planned_query, site_domains)
                if len(current_query) > WEB_SEARCH_MAX_QUERY_CHARS:
                    raise ValueError("planner proposed a query that is too long after applying the domain")
                if " ".join(current_query.split()).casefold() in {
                    " ".join(old.split()).casefold() for old in queries_tried
                }:
                    raise ValueError("planner repeated a query after applying the requested domain")
            except Exception as exc:
                stopped_by = "timeout" if isinstance(exc, TimeoutError) else "planner_error"
                break  # sem próxima query -- fica com os findings/fontes já reunidos
            queries_tried.append(current_query)

        seen_urls = set()
        sources = []
        for r in all_raw:
            url = r.get("url", "")
            if url and url in seen_urls:
                continue
            if url:
                seen_urls.add(url)
            sources.append(r)

        research_metrics.log_research_job(
            topic, max_iterations,
            [{**r, **g} for r, g in zip(rounds, round_gains)],
            stopped_by, len(sources), time.monotonic() - started,
        )
        result = {
            "findings": findings, "sources": sources, "rounds": rounds,
            "partial": stopped_by in ("error", "timeout", "planner_error", "time_budget"),
            "stop_reason": stopped_by,
        }
        if not result["partial"] and findings.get("findings"):
            _store_fresh_research("research", topic, scope, result, sources, cfg, topic_vector)
        result["cache"] = {"status": "fresh"}
        _set_job(
            job_id, status="done", error=None,
            result=result,
            created_at=_jobs.get(job_id, {}).get("created_at", time.time()),
        )
    except Exception as exc:
        _set_job(
            job_id, status="error", result=None,
            error=_sanitize_text(f"{type(exc).__name__}: {exc}"),
            created_at=_jobs.get(job_id, {}).get("created_at", time.time()),
        )


def _handle_web_search_result(arguments):
    job_id = arguments.get("job_id")
    if not job_id:
        raise ValueError("web_search_result requires 'job_id'")
    job = _jobs.get(job_id)
    if job is None:
        raise ValueError(f"Unknown job_id: {job_id}")
    payload = {"status": job["status"]}
    if job["status"] == "done":
        payload["result"] = job["result"]
    elif job["status"] == "error":
        payload["error"] = job["error"]
    return _to_json_sanitized(payload)


def _tool_result(text, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


WEB_FETCH_TIMEOUT_S = 90
WEB_FETCH_RENDER_TIMEOUT_S = 60
MOLI_RENDER_TIMEOUT_S = 25
# Engine of the last render on this request's thread: web_fetch.read_page calls _render_page on the handler's thread.
_RENDER = threading.local()
WEB_FETCH_VECTOR_ROOT = os.path.join(paths.DATA_DIR, "web-fetch")


def _moli_markdown(url, timeout):
    """Markdown of a JavaScript page rendered by Moli (layout and paint only when the page needs them). Every request
    Moli makes (redirects, scripts, frames, fetch) refuses private, loopback, link-local and CGNAT addresses, as the
    HTTP reader and the Crawl4AI route guard do: a public page cannot read this machine or its network through it."""
    if not install_runtime.MOLI_EXE.is_file():
        raise RuntimeError(f"Moli is not installed ({install_runtime.MOLI_EXE}); reinstall Smart Tool.")
    done = subprocess.run([str(install_runtime.MOLI_EXE), "fetch", "--block-private-networks", "--dump", "markdown",
                           url], capture_output=True,
                          timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode:
        raise RuntimeError(f"moli exited {done.returncode}: {done.stderr.decode('utf-8', 'replace').strip()[-300:]}")
    return done.stdout.decode("utf-8", "replace")


def _render_page(url, deadline):
    """Moli first; Chromium through Crawl4AI only when Moli fails or comes back thin. Measured on 2026-10-10 over 21
    pages HTTP could not read: Moli 1.6 s and 90 MB peak (median), Chromium 4.2 s and 581 MB; Moli read 14, Chromium
    16, both together 17 (only Chromium read YouTube, Google Maps and Airbnb). The engine that answered goes to the
    web_fetch metric through _RENDER."""
    left = deadline - time.monotonic()
    if left < 5:
        return ""
    _RENDER.engine, _RENDER.moli_error = None, None
    try:
        markdown = _moli_markdown(url, min(MOLI_RENDER_TIMEOUT_S, left - 2))
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        markdown, _RENDER.moli_error = "", f"{type(exc).__name__}: {exc}"[:200]
        _log(f"web_fetch Moli render failed, trying Chromium: {_RENDER.moli_error}")
    if not web_fetch.thin(markdown):
        _RENDER.engine = "moli"
        return markdown
    left = deadline - time.monotonic()
    if left < 5:
        return markdown
    raw = _run_search_script(CAMOUFOX_VENV_PYTHON, CRAWL4AI_SEARCH_SCRIPT, [url, "--max-pages", "1"],
                             min(WEB_FETCH_RENDER_TIMEOUT_S, left))
    pages = raw.get("pages") if isinstance(raw, dict) else None
    chromium = (pages[0].get("markdown") or "") if pages else ""
    if len(chromium.strip()) > len(markdown.strip()):
        _RENDER.engine = "chromium"
        return chromium
    _RENDER.engine = "moli"
    return markdown


def _web_fetch_embed(texts, deadline, for_document=False):
    """Vectors for the pieces of a long page (or, with `for_document`, of a document read with a `query`) and the
    prompt, with the pieces cached per embedding model. Fails loudly without an embedding model: a long page is never
    cut back to its start in silence, nor a query answered without ranking."""
    model = local_embedder.resolve(config.load_config(), None)
    if not model or model == indexer.LEXICAL_MODEL:
        raise RuntimeError(("read_document with `query`" if for_document else
                            "This page is longer than 60,000 characters and choosing its relevant parts")
                           + " needs an embedder (the embeddings home running, or the gateway's embedding_model), "
                           "which is not available")
    try:
        token = model_client.get_token()
        probe = _embed(model, texts[-1:], token, deadline=deadline)
        cache = embedding_cache.VectorCache(WEB_FETCH_VECTOR_ROOT, indexer.INDEX_DIR, {
            "purpose": "web_fetch_pieces", "model": model, "dimensions": len(probe[0])})
        try:
            pieces = cache.embed(texts[:-1], lambda batch: _embed(model, batch, token, deadline=deadline),
                                 indexer.validate_vector, split=lambda unique: list(_embed_batches(unique)),
                                 workers=indexer.EMBED_WORKERS)
        finally:
            cache.db.close()
    except Exception as exc:
        picked = ("read_document with `query`: the embedding model ({model}) that picks the relevant pages" if for_document
                  else "This page is longer than 60,000 characters and the embedding model ({model}) that picks its "
                  "relevant parts")
        raise RuntimeError(f"{picked.format(model=model)} failed: {type(exc).__name__}: {exc}"[:400]) from None
    return pieces + probe


def _web_fetch_unavailable():
    cfg = config.load_config()
    if not cfg.get("router_model"):
        return "no router_model configured"
    return _gateway_problem()


def _handle_web_fetch(arguments):
    url, prompt = arguments.get("url"), arguments.get("prompt")
    started = time.monotonic()
    try:
        if not isinstance(url, str) or not url.strip() or len(url) > 2000:
            raise ValueError("web_fetch requires 'url' (at most 2000 characters)")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 4000:
            raise ValueError("web_fetch requires 'prompt' (at most 4000 characters)")
        problem = _web_fetch_unavailable()
        if problem:
            raise RuntimeError(f"Gateway model unavailable ({problem}).")
        deadline = started + WEB_FETCH_TIMEOUT_S
        _RENDER.engine, _RENDER.moli_error = None, None
        page = web_fetch.read_page(url, deadline, _render_page)
        selected, pieces = web_fetch.select(page["text"], prompt, lambda texts: _web_fetch_embed(texts, deadline))
        text = web_fetch.answer(config.load_config()["router_model"], prompt, {**page, "text": selected}, deadline)
    except Exception as exc:
        web_fetch.mark_failed(str(url))
        _metric("web_fetch", error=type(exc).__name__, elapsed_s=round(time.monotonic() - started, 2))
        raise RuntimeError(f"web_fetch failed: {str(exc).rstrip('.')}. The native WebFetch is allowed for this URL for "
                           f"{web_fetch.FAILED_TTL_S // 60} min.") from None
    _metric("web_fetch", cached=page["cached"], rendered=page["rendered"], render_error=page.get("render_error"),
            render_engine=_RENDER.engine if page["rendered"] else None, moli_error=_RENDER.moli_error,
            page_chars=page["chars"], read_chars=len(selected), pieces=pieces,
            answer_chars=len(text), elapsed_s=round(time.monotonic() - started, 2))
    origin = "from cache" if page["cached"] else "rendered in the browser" if page["rendered"] else "downloaded now"
    read_at = datetime.datetime.fromtimestamp(page["fetched_at"]).strftime("%Y-%m-%d %H:%M")
    cut = (f"; page of {page['chars']:,} characters: the {pieces} parts most related to the request were read"
           if pieces else "")
    if page["truncated"]:
        cut += f"; only the first {web_fetch.PAGE_STORE_MAX_CHARS:,} characters were kept"
    clause, diff_lines = web_fetch.change_note(page["since"]) if page.get("since") else ("", [])
    warning = untrusted_content.notice("\n".join([selected, *diff_lines]))
    head = ([f"Source: {page['final_url']} (read at {read_at}, {origin}{cut}{clause})"] + ([warning] if warning else [])
            + diff_lines)
    return _sanitize_text("\n".join(head) + f"\n\n{text}")


def _web_readers():
    """The page and prompt readers of `web_fetch` for the actions that read documentation pages, and the reason they are
    not available (a ready gateway with a router model is what `web_fetch` needs).

    Returns: tuple (upgrade_preview.Web or None, str): the readers and an empty reason, or None and the reason.
    """
    import upgrade_preview
    problem = _web_fetch_unavailable()
    if problem:
        return None, problem
    web = upgrade_preview.Web(
        page=lambda url: web_fetch.read_page(url, time.monotonic() + WEB_FETCH_TIMEOUT_S, lambda *_: "")["text"],
        answer=lambda urls, prompt: web_fetch_many.read_many(
            urls, prompt, lambda url, text: _handle_web_fetch({"url": url, "prompt": text})))
    return web, ""


def _upgrade_preview(root, arguments, limit):
    """`upgrade_preview.preview` with the release-notes readers of `web_fetch` when the network use that tool needs
    (a ready gateway with a router model) is available, and the reason it is not otherwise; asked only when a target
    version is given."""
    import upgrade_preview
    web, problem = _web_readers() if arguments.get("to") is not None else (None, "")
    return upgrade_preview.preview(root, arguments.get("package"), arguments.get("to"), arguments.get("view_id"), limit,
                                   web, problem or "")


def _handle_web_fetch_many(arguments):
    """Several URLs with one prompt, each through `_handle_web_fetch`: the per-URL report of web_fetch_many.render, and an
    error carrying that report when no URL could be read."""
    urls, prompt = arguments.get("urls"), arguments.get("prompt")
    started = time.monotonic()
    try:
        web_fetch_many.check(urls, prompt)
    except ValueError as exc:
        _metric("web_fetch_many", error=type(exc).__name__, elapsed_s=round(time.monotonic() - started, 2))
        raise
    results = web_fetch_many.read_many(urls, prompt, lambda url, text: _handle_web_fetch({"url": url, "prompt": text}))
    failed = sum(not result["ok"] for result in results)
    _metric("web_fetch_many", urls=len(results), distinct=len({web_fetch.normalize(url) for url in urls}), failed=failed,
            elapsed_s=round(time.monotonic() - started, 2))
    report = _sanitize_text(web_fetch_many.render(results))
    if failed == len(results):
        raise RuntimeError(report)
    return report


def _web_route(tool, url):
    """Hook decision for native WebSearch/WebFetch: redirect to the Smart Tool only while it can answer."""
    if tool not in ("WebSearch", "WebFetch"):
        return {"redirect": False, "reason": "tool not redirected"}
    if tool == "WebFetch" and web_fetch.recently_failed(url):
        return {"redirect": False, "reason": "web_fetch failed on this URL recently"}
    if tool == "WebSearch" and web_fetch.recently_failed(WEB_SEARCH_FAILED_KEY):
        return {"redirect": False, "reason": "web_search failed or came back empty recently"}
    problem = _web_fetch_unavailable()
    if problem:
        return {"redirect": False, "reason": f"gateway unavailable: {problem}"}
    if tool == "WebFetch":
        return {"redirect": True, "reason": "the mini model reads the page, the answer comes back short and the page is "
                "cached for 24 h."}
    return {"redirect": True, "reason": "several sources, two languages and a cache shared across sessions."}


HOOK_MAX_BODY_BYTES = 4 * 1024 * 1024
# The client cancels a PreToolUse hook at its own timeout and lets the tool run, but the agent has waited all of it
# (75 cancellations of 15 s in 9 days, 62 of them Write/Edit). The decision gets this much; past it the hook answers
# without one and says so in the log. Edit reviews (docs, copies) are the slow ones, so they have their own small
# pool: at most HOOK_EDIT_SLOTS run at once and a further edit is let through unreviewed instead of queueing.
HOOK_BUDGET_S = 4.0
# A redirected shell search waits up to hook_decision.PRE_WAIT_S for its answer; any other Bash decision takes
# milliseconds, so the larger budget only matters for those.
HOOK_SHELL_BUDGET_S = 11.0
HOOK_ANALYZER_TIMEOUT_S = 10
HOOK_SLOW_LOG_S = 1.0
HOOK_EDIT_SLOTS = 2
# A redirected shell search holds its worker while it waits for the answer (hook_decision.PRE_WAIT_S).
_HOOK_POOL = concurrent.futures.ThreadPoolExecutor(8, thread_name_prefix="hook")
_HOOK_EDIT_POOL = concurrent.futures.ThreadPoolExecutor(HOOK_EDIT_SLOTS, thread_name_prefix="hook-edit")
_HOOK_EDIT_SLOTS = threading.BoundedSemaphore(HOOK_EDIT_SLOTS)


def _hook_work(payload, client, slot):
    """`hook_decision.decide` on a hook worker, with the analyzer timeout lowered and the edit slot released at the end
    (the worker may outlive the request that gave up on it)."""
    code_graph.ANALYZER_TIMEOUT_S.set(HOOK_ANALYZER_TIMEOUT_S)
    try:
        return hook_decision.decide(payload, client, _web_route, _REDIRECTS)
    finally:
        if slot:
            slot.release()


def _decide_within_budget(payload, client):
    """The hook decision of `payload`, or None when it did not come within HOOK_BUDGET_S (HOOK_SHELL_BUDGET_S for a shell
    call) or no edit slot was free (the
    tool then runs as if the hook had nothing to say). Both cases, and any answer slower than HOOK_SLOW_LOG_S, leave one
    line in the daemon log with the tool, the file or command and the time."""
    tool = payload.get("tool_name") if isinstance(payload, dict) else None
    tool_input = payload.get("tool_input") if isinstance(payload, dict) else None
    target = str((tool_input or {}).get("file_path") or (tool_input or {}).get("command") or "")[:80]
    edit = tool in hook_decision.EDIT_TOOLS
    budget = HOOK_SHELL_BUDGET_S if tool in tool_redirect.NO_OP else HOOK_BUDGET_S
    if edit and not _HOOK_EDIT_SLOTS.acquire(blocking=False):
        _log(f"PreToolUse hook skipped the review of {tool} {target}: {HOOK_EDIT_SLOTS} edit reviews already running, "
             "the edit goes through without one")
        return None
    started = time.monotonic()
    try:
        future = (_HOOK_EDIT_POOL if edit else _HOOK_POOL).submit(contextvars.copy_context().run, _hook_work, payload,
                                                                   client, _HOOK_EDIT_SLOTS if edit else None)
    except BaseException:
        if edit:
            _HOOK_EDIT_SLOTS.release()
        raise
    try:
        output = future.result(timeout=budget)
    except concurrent.futures.TimeoutError:
        _log(f"PreToolUse hook over {budget:g} s for {tool} {target}: answered without a decision, the work "
             "finishes in the background")
        return None
    took = time.monotonic() - started
    if took > HOOK_SLOW_LOG_S:
        _log(f"PreToolUse hook slow: {tool} {target} took {took:.1f} s")
    return output


def _cold_index_building(root):
    """Whether the folder has no index yet and the job that builds it is queued or running. A search job of that folder
    would wait behind it in the per-folder queue (21.9 s measured, past the hook's wait), so a redirected search is
    answered at once by `_perform_smart_search`'s cold path: keyword matches read from disk, with the notice."""
    if indexer.info(root).get("chunks") or not _cold_index(root, config.load_config(), _gateway_problem()):
        return False
    project_id = project_identity.project_id(root)
    with _JOBS_LOCK:
        return any(job.get("kind") == "project_index" and job.get("status") == "pending"
                   and job.get("project_id") == project_id for job in _jobs.values())


def _index_update_running(root):
    """Whether an index update of the folder is queued or running. A search job of that folder would wait behind it in the
    per-folder queue, longer than a hook may wait."""
    project_id = project_identity.project_id(root)
    with _JOBS_LOCK:
        return any(job.get("kind") == "project_index" and job.get("status") == "pending"
                   and job.get("project_id") == project_id for job in _jobs.values())


def _redirected_search(arguments):
    """smart_search text for a redirected native search, waiting up to SMART_SEARCH_SYNC_WAIT_S; raises when the search
    is rejected, fails or is still running then. The hook's single_language_reason only passes the language check, it is
    not repeated as a warning. The answer opens with `tool_redirect.search_notice`: the agent is told its search was
    redirected, whether the index is still loading, and to keep using smart_search."""
    checked = _smart_search_arguments(arguments)
    checked.pop("single_language_reason", None)
    if _cold_index_building(checked["project_root"]):
        return f"{tool_redirect.search_notice(True)}\n{_perform_smart_search(checked, '')}"
    if _index_update_running(checked["project_root"]):
        return f"{tool_redirect.search_notice(True)}\n{_perform_smart_search({**checked, '_existing_index_only': True}, '')}"
    job_id, _future = _submit_project_job("smart_search", checked)
    deadline = time.monotonic() + SMART_SEARCH_SYNC_WAIT_S
    payload = _smart_search_job_payload(job_id)
    while payload["status"] == "pending" and time.monotonic() < deadline:
        time.sleep(0.1)
        payload = _smart_search_job_payload(job_id)
    if payload["status"] != "done":
        raise RuntimeError(f"smart_search job {job_id} is {payload['status']}: {payload.get('error') or ''}"[:300])
    answer = _agent_search_answer(payload)
    return f"{tool_redirect.search_notice('Indexing in progress' in answer.partition(chr(10) + 'code:')[0])}\n{answer}"


def _redirected_text(handler):
    """A tool handler whose answer is always text (web_search may answer with a JSON object)."""
    def run(arguments):
        result = handler(arguments)
        return result if isinstance(result, str) else _to_json_sanitized(result)
    return run


_REDIRECTS = tool_redirect.Jobs({"smart_search": _redirected_search, "web_fetch": _redirected_text(_handle_web_fetch),
                                 "web_search": _redirected_text(_handle_web_search)})


def _posttool_hook(handler):
    """PostToolUse output for the Claude Code hook: the Smart Tool answer of a redirected call as the call's output, or
    `{}`. Always 200, like the PreToolUse route."""
    client = (urllib.parse.parse_qs(urllib.parse.urlsplit(handler.path).query).get("client") or [""])[0]
    try:
        payload = json.loads(handler._read_body(HOOK_MAX_BODY_BYTES) or b"{}")
        return hook_decision.after(payload, client or None, _REDIRECTS)
    except Exception as exc:
        _log(f"PostToolUse hook without an answer: {type(exc).__name__}: {exc}")
        return {}


def _pretool_hook(handler):
    """PreToolUse decision for the hook (Claude Code and Codex, through the thin command). Always 200 with `{}`,
    `updatedInput`, `deny`, or `allow` only for the command the hook wrote to print a Smart Tool answer in Codex: a
    non-2xx answer would show as a hook error on every tool call, and any other `allow` would skip the user's
    permission prompt."""
    client = (urllib.parse.parse_qs(urllib.parse.urlsplit(handler.path).query).get("client") or [""])[0]
    try:
        payload = json.loads(handler._read_body(HOOK_MAX_BODY_BYTES) or b"{}")
        try:
            _note_edit(payload)
        except Exception as exc:
            _log(f"edit index update skipped: {type(exc).__name__}: {exc}")
        try:
            doc_turn.note_tool(payload)
        except Exception as exc:
            _log(f"documentation registry note failed: {type(exc).__name__}: {exc}")
        output = _decide_within_budget(payload, client or None)
    except Exception as exc:
        _log(f"PreToolUse hook without a decision: {type(exc).__name__}: {exc}")
        return {}
    if output is None:
        return {}
    specific = output.get("hookSpecificOutput") or {}
    decision = specific.get("permissionDecision", "deny")
    if decision == "allow" and tool_redirect.is_codex_command((specific.get("updatedInput") or {}).get("command")):
        return output
    if decision != "deny":
        return {}
    return output


SUBAGENT_SCOUT_CONTEXT = ("Smart Tool is installed: for a question that spans several files, your first tool call is "
                          f"{mcp_names.display('smart_scout', '(project_root, question)')} (project_root is your working "
                          "directory); it returns the lines that answer, so do not Grep or Read before it. To find where a "
                          f"name is defined or used, call {mcp_names.display('smart_search')}. Read only a file you already know.")


def _subagent_start_hook(handler):
    """SubagentStart output: one sentence of context so every subagent knows smart_scout, in redirect and advise mode, and
    nothing in off mode or where smart_scout needs a permission prompt (the subagent would wait on it). It never denies:
    SubagentStart cannot block a launch."""
    try:
        payload = json.loads(handler._read_body(HOOK_MAX_BODY_BYTES) or b"{}")
        if config.hook_mode() == "off" or not scout_access.callable_in(payload):
            return {}
    except Exception as exc:
        _log(f"SubagentStart hook without context: {type(exc).__name__}: {exc}")
        return {}
    return {"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": SUBAGENT_SCOUT_CONTEXT}}


def _stop_hook(handler):
    """Stop output of the end-of-turn documentation step (doc_turn.on_stop), run in this request thread and never in
    the search executor; a failure reaches the user as a systemMessage naming the hook's origin, never silently."""
    try:
        payload = json.loads(handler._read_body(HOOK_MAX_BODY_BYTES) or b"{}")
        return doc_turn.on_stop(payload if isinstance(payload, dict) else {})
    except Exception as exc:
        _log(f"Stop hook failed: {type(exc).__name__}: {exc}")
        return {"systemMessage": f"[hook-origin=smart-tool] the end-of-turn documentation step failed: "
                                 f"{type(exc).__name__}: {_sanitize_text(str(exc))}"}


def _commit_check_hook(handler):
    """Answer of the git pre-commit hook (hooks/pre_commit.py): `{ok: True, files, notes}` with the review of the staged
    change of the registered project whose folder the hook sent, or `{ok: False, error}` naming why it could not run
    (an unregistered folder included); always 200, the hook prints the failure and lets the commit go."""
    try:
        import commit_check
        _payload, project = _git_hook_request(handler)
        return {"ok": True, **commit_check.review(project["root"])}
    except Exception as exc:
        _log(f"Commit check failed: {type(exc).__name__}: {exc}")
        return {"ok": False, "error": f"{type(exc).__name__}: {_sanitize_text(str(exc))}"}


def _git_hook_request(handler):
    """`(payload, project)` of a git hook's request: the JSON body and the registered project whose folder it sent;
    raises ValueError when the body names no absolute folder, and the store's error for an unregistered one."""
    payload = json.loads(handler._read_body(HOOK_MAX_BODY_BYTES) or b"{}")
    root = payload.get("root") if isinstance(payload, dict) else None
    if not isinstance(root, str) or not os.path.isabs(root):
        raise ValueError("the hook sent no project folder")
    return payload, project_store.get(_with_project_id({"project_root": root})["project_id"])


def _pre_push_hook(handler):
    """Answer of the git pre-push hook (hooks/pre_push.py): `{ok: True, text, ranges}` with the tests and the impact
    summary of the pushed ranges of the registered project whose folder the hook sent, or `{ok: False, error}` naming
    why it could not run; always 200, the hook prints the failure and lets the push go."""
    try:
        import push_check
        payload, project = _git_hook_request(handler)
        return {"ok": True, **push_check.review(project["root"], payload.get("remote"), payload.get("ranges"),
                                                payload.get("docs", False), payload.get("links", False))}
    except Exception as exc:
        _log(f"Pre-push review failed: {type(exc).__name__}: {exc}")
        return {"ok": False, "error": f"{type(exc).__name__}: {_sanitize_text(str(exc))}"}


def _session_audit_hook(handler):
    """SessionStart output of the session-start hook: the update notices both as systemMessage (shown to the user) and
    as additionalContext, plus the redirect proposals waiting for a decision as context; `{}` when there is nothing to
    say. The setup audit of a project reaches the agent on its first Smart Tool call there (`_project_notice`), so it
    is told once per session and project."""
    try:
        started = json.loads(handler._read_body(HOOK_MAX_BODY_BYTES) or b"{}")
        if isinstance(started, dict):
            requester.note_origin(started.get("session_id"), started.get("cwd"))
    except ValueError as exc:
        _log(f"SessionStart hook body refused: {exc}")
    updates = " ".join(notice for _key, notice in _update_notices())
    context = "\n".join(part for part in (updates, _proposals_notice()) if part)
    if not context:
        return {}
    output = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}
    if updates:
        output["systemMessage"] = updates
    return output


def _handle_read_document(arguments):
    """read_document: facts and a page, slide, sheet, part or chapter range of a PDF, docx, pptx, xlsx, html, csv or epub as compact text (see
    document_read). Fails loudly, with the reason, for a path that is not absolute or readable, an unsupported or
    oversized file, a password, a scanned PDF, a corrupt or hostile package and a range outside the document; one metric
    row records the kind, the estimated tokens of the whole text and of the answer. A `path` that starts with http:// or
    https:// is downloaded and read by document_url instead (the kind comes from the URL path: no query or credentials
    reach the metric); every other value takes the file path above. A `query` returns only the units most similar to it
    (see document_read.read) and fails loudly, like a long page of web_fetch, when no embedder works. Text that holds
    prompt-injection candidates (see untrusted_content) gets one warning line above the `---` line; the text is not
    changed."""
    started = time.monotonic()
    unknown = sorted(set(arguments) - {"path", "range", "max_chars", "info_only", "query"})
    if unknown:
        raise ValueError(f"read_document does not take {', '.join(unknown)}")
    path = arguments.get("path")
    from_url = document_url.is_url(path)
    ranked = ({"query": arguments["query"],
               "embed": lambda texts: _web_fetch_embed(texts, started + WEB_FETCH_TIMEOUT_S, for_document=True)}
              if arguments.get("query") not in (None, "") else {})
    try:
        if from_url:
            text = document_url.read(path, arguments.get("range") or None,
                                     arguments.get("max_chars", document_read.DEFAULT_MAX_CHARS),
                                     bool(arguments.get("info_only")), started + WEB_FETCH_TIMEOUT_S, **ranked)
        else:
            text = document_read.read(path, arguments.get("range") or None,
                                      arguments.get("max_chars", document_read.DEFAULT_MAX_CHARS),
                                      bool(arguments.get("info_only")), **ranked)
    except Exception as exc:
        _metric("read_document", error=type(exc).__name__, elapsed_s=round(time.monotonic() - started, 2))
        raise
    _metric("read_document", kind=document_url.extension(path) if from_url else os.path.splitext(str(path))[1].lower(),
            answer_tokens=document_read.estimate_tokens(text), elapsed_s=round(time.monotonic() - started, 2))
    head, separator, body = text.partition("\n---\n")
    warning = untrusted_content.notice(body) if separator else ""
    return _sanitize_text(f"{head}\n{warning}{separator}{body}" if warning else text)


def _handle_read_document_many(arguments):
    """Several documents with the same range and limits, each through `_handle_read_document`: the per-document report of
    read_document_many.render, and an error carrying that report when no document could be read."""
    unknown = sorted(set(arguments) - {"paths", *read_document_many.SHARED_FIELDS})
    if unknown:
        raise ValueError(f"read_document_many does not take {', '.join(unknown)}")
    paths = arguments.get("paths")
    shared = {key: arguments[key] for key in read_document_many.SHARED_FIELDS if key in arguments}
    started = time.monotonic()
    try:
        read_document_many.check(paths, shared)
    except ValueError as exc:
        _metric("read_document_many", error=type(exc).__name__, elapsed_s=round(time.monotonic() - started, 2))
        raise
    results = read_document_many.read_many(paths, lambda path: _handle_read_document({"path": path, **shared}))
    failed = sum(not result["ok"] for result in results)
    _metric("read_document_many", documents=len(results), distinct=read_document_many.distinct(paths), failed=failed,
            elapsed_s=round(time.monotonic() - started, 2))
    report = _sanitize_text(read_document_many.render(results))
    if failed == len(results):
        raise RuntimeError(report)
    return report


_TOOL_HANDLERS = {
    "read_document": _handle_read_document,
    "read_document_many": _handle_read_document_many,
    "web_fetch": _handle_web_fetch,
    "web_fetch_many": _handle_web_fetch_many,
    "project_manage": _handle_project_manage,
    "smart_search": _handle_smart_search,
    "smart_search_result": _handle_smart_search_result,
    "smart_scout": _handle_smart_scout,
    "web_search": _handle_web_search,
    "web_search_result": _handle_web_search_result,
}


_MCP_SESSION = contextvars.ContextVar("mcp_session", default=None)
_MCP_META_CLIENT = contextvars.ContextVar("mcp_meta_client", default=None)


def _meta_client(params):
    """The `clientInfo` a 2026-07-28 request carries in `params._meta`, or {} when absent or malformed."""
    meta = params.get("_meta") if isinstance(params, dict) else None
    client = meta.get(META_CLIENT_INFO) if isinstance(meta, dict) else None
    return client if isinstance(client, dict) and isinstance(client.get("name"), str) else {}


def _session_client():
    """The initialize session of the current call and its client; without a session, the client named in `_meta`."""
    session = _sessions.get(_MCP_SESSION.get() or "")
    return session, (session or {}).get("client") or _MCP_META_CLIENT.get() or {}


def _metric(event, **fields):
    _session, client = _session_client()
    try:
        integration_metrics.record(event, client=client_hooks.identify(client) or client.get("name"),
                                   client_version=client.get("version"),
                                   **({"requester": requester.current()} if requester.current() else {}), **fields)
    except (OSError, ValueError) as exc:
        _log(f"integration metric not saved: {exc}")


def _dispatch_tool_call(params, session_id=None):
    if not isinstance(params, dict):
        return _tool_result("invalid params: expected an object", is_error=True)
    name = params.get("name")
    arguments = params.get("arguments") or {}
    handler = _TOOL_HANDLERS.get(name)
    if handler is None:
        return _tool_result(_sanitize_text(f"Unknown tool: {name}"), is_error=True)
    try:
        redact = name in REDACTABLE_TOOLS and _strict_flag(arguments, "redact")
    except ValueError as exc:
        return _tool_result(str(exc), is_error=True)
    token = _MCP_SESSION.set(session_id)
    meta_token = _MCP_META_CLIENT.set(_meta_client(params))
    who = None
    if name in requester.WEB_TOOLS:
        who = requester.CURRENT.set(requester.claim(session_id, _session_client()[1].get("name"), name, arguments))
    elif name in requester.PROJECT_TOOLS:
        requester.claim(session_id, _session_client()[1].get("name"), name, arguments)
    try:
        with model_health.tool_call(name) as failures:
            try:
                answer = handler(arguments)
                if redact and not isinstance(answer, str):
                    raise TypeError(f"{name} gave no text answer, so redact cannot be applied")
                result = _tool_result(credential_check.redact(answer) if redact else answer)
            except Exception as exc:
                # Boundary central pra qualquer handler atual/futuro: uma exceção pode
                # carregar texto de uma fonte não totalmente confiável (ex.: corpo/reason
                # de erro de um proxy externo) até este ponto sem ter passado por
                # sanitização própria do handler.
                message = _sanitize_text(str(exc))
                result = _tool_result(credential_check.redact(message) if redact else message, is_error=True)
        warning = model_health.warning_text(failures, setup_ui.setup_origin()) if failures else ""
        if warning:
            result["content"][0]["text"] += _sanitize_text(warning)
        notice = _project_notice(name, arguments)
        if notice:
            result["content"][0]["text"] += "\n\n" + _sanitize_text(notice)
        return result
    finally:
        if who is not None:
            requester.CURRENT.reset(who)
        _MCP_META_CLIENT.reset(meta_token)
        _MCP_SESSION.reset(token)


def _dispatch(method, params, session_id):
    if method == "initialize":
        client = (params or {}).get("clientInfo") if isinstance((params or {}).get("clientInfo"), dict) else {}
        _sessions[session_id] = {"initialized": True, "client": client}
        try:
            integration_metrics.record("session", client=client_hooks.identify(client) or client.get("name"),
                                       client_version=client.get("version"), client_name=client.get("name"))
        except (OSError, ValueError) as exc:
            _log(f"integration metric not saved: {exc}")
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "smart-tool", "version": version.VERSION},
            "instructions": SERVER_INSTRUCTIONS,
        }
    if method == "server/discover":
        return {
            "resultType": "complete",
            "supportedVersions": [STATELESS_PROTOCOL_VERSION],
            "capabilities": {"tools": {}},
            "_meta": {META_SERVER_INFO: {"name": "smart-tool", "version": version.VERSION}},
            "instructions": SERVER_INSTRUCTIONS,
            "ttlMs": 0,
            "cacheScope": "private",
        }
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        return _dispatch_tool_call(params or {}, session_id)
    if method == "ping":
        return {}
    raise KeyError(method)


def _rpc_reply(method, params, session_id, req_id):
    """JSON-RPC response to one request: its result, or the error the client should see."""
    try:
        return {"jsonrpc": "2.0", "id": req_id, "result": _dispatch(method, params, session_id)}
    except KeyError:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"method not supported: {method}"}}
    except Exception as exc:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": _sanitize_text(str(exc))}}


_LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})


def _loopback_host(header_value, require_port=False):
    """`Host`/`Origin` apontando de fato para o loopback nesta porta.

    Sem isso o daemon é vulnerável a DNS rebinding: a MESMA origem web (um domínio do
    atacante que resolve para 127.0.0.1 depois do primeiro acesso) passa a falar com
    este servidor pelo navegador da vítima, com a política de mesma origem satisfeita —
    e aqui isso significa rodar `smart_search` sobre qualquer diretório da máquina e ler
    o `SETUP_TOKEN` de `GET /setup`. A validação exigida pela spec do MCP para
    transporte local é justamente esta: o navegador não pode falsificar `Host`/`Origin`,
    então recusar tudo que não seja o nome do loopback fecha o vetor.
    """
    if not header_value:
        return False
    netloc = header_value.strip()
    if "://" in netloc:
        netloc = urllib.parse.urlsplit(netloc).netloc
    if netloc.startswith("["):
        host, sep, rest = netloc[1:].partition("]")
        if not sep:
            return False
        port = rest[1:] if rest.startswith(":") else ""
    else:
        host, sep, port = netloc.rpartition(":")
        if not sep:
            host, port = netloc, ""
    if host.lower() not in _LOOPBACK_HOSTNAMES:
        return False
    if port == str(_BOUND_PORT):
        return True
    # `Host` sem porta é a forma legítima de um cliente que fala na porta padrão; já um
    # `Origin` sem porta é outra origem (porta 80), e qualquer serviço local ali — app
    # corporativo com XSS, servidor de dev — não pode ser tratado como esta página.
    return not port and not require_port


_SETUP_SAVES = {
    "/setup/models": setup_ui.handle_models_save,
    "/setup/models/upgrade": setup_ui.handle_upgrade_action,
    "/setup/providers": setup_ui.handle_providers_save,
    "/setup/web-search/probe": setup_ui.handle_web_sources_probe,
    "/setup/embedder": setup_ui.handle_embedder_save,
    "/setup/integration": setup_ui.handle_integration_save,
    "/setup/gateway": setup_ui.handle_gateway_save,
    "/setup/autostart": setup_ui.handle_autostart_action,
    "/setup/updates": setup_ui.handle_updates_save,
    "/setup/contact": setup_ui.handle_contact_save,
    "/setup/language": setup_ui.handle_language_save,
    "/setup/audit": setup_ui.handle_audit,
    "/setup/usage/mute": setup_ui.handle_usage_mute,
}


BODY_DISCARD_TIMEOUT_S = 5


class MCPHandler(BaseHTTPRequestHandler):
    server_version = "SmartToolDaemon/0.1"

    def log_message(self, fmt, *args):
        pass

    def _origin_allowed(self):
        """`Origin` ausente é permitido de propósito: cliente MCP nativo (Claude Code,
        Cursor, VS Code) não manda o header, e nenhum navegador omite `Origin` em
        requisição cross-origin com efeito colateral."""
        if not _loopback_host(self.headers.get("Host")):
            return False
        origin = self.headers.get("Origin")
        return origin is None or _loopback_host(origin, require_port=True)

    def _discard_body(self):
        """Reads a rejected request's body so the refusal reaches a client still sending (closing on unread data resets
        the connection on Windows). A client that stops sending is given up on after BODY_DISCARD_TIMEOUT_S."""
        try:
            remaining = min(int(self.headers.get("Content-Length") or 0), 1 << 20)
        except ValueError:
            remaining = 0
        deadline = time.monotonic() + BODY_DISCARD_TIMEOUT_S
        try:
            while remaining > 0:
                left = deadline - time.monotonic()
                if left <= 0:
                    return
                self.connection.settimeout(left)
                chunk = self.rfile.read1(min(remaining, 65536))
                if not chunk:
                    return
                remaining -= len(chunk)
        except OSError:
            return

    def _reject_foreign_origin(self):
        """The agent's browser (Playwright MCP marks the User-Agent of every request) never reaches the daemon: a page
        it opens could otherwise steer the agent into /setup, whose token unlocks every setting."""
        if browser_control.is_agent_browser(self.headers):
            self._discard_body()
            self._write_json(403, {"error": "Smart Tool's pages are not available to the agent's browser"})
            return True
        if self._origin_allowed():
            return False
        self._discard_body()
        self._write_json(403, {"error": "origin not allowed"})
        return True

    def do_OPTIONS(self):
        # Nenhum CORS: o único cliente de navegador legítimo é a própria página /setup,
        # que é mesma origem. Responder sem `Access-Control-Allow-*` faz o preflight de
        # qualquer outra origem falhar no navegador.
        self.send_response(405)
        self.send_header("Allow", "GET, POST")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _write_json(self, status, payload, extra_headers=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionError, BrokenPipeError):
            pass  # O cliente pode fechar a página durante uma operação assíncrona.

    def _write_html(self, status, html):
        body = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        # A página carrega o SETUP_TOKEN embutido: não pode ficar em cache de disco nem
        # ser embutida em iframe de outra origem (clickjacking sobre os botões de
        # escrita). A CSP fecha o resto — nenhum recurso externo, e `frame-ancestors`
        # cobre navegadores que já ignoram `X-Frame-Options`; o `unsafe-inline` é
        # necessário porque o <script>/<style> da página são inline por design (sem
        # nenhum arquivo estático servido pelo daemon).
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            "connect-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionError, BrokenPipeError):
            pass

    def _read_body(self, max_bytes):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("Invalid Content-Length")
        if length < 0:
            raise ValueError("Invalid Content-Length")
        if length > max_bytes:
            raise RequestTooLarge(f"Request body over {max_bytes} bytes")
        return self.rfile.read(length) if length else b""

    def _write_empty(self, status, allow=None):
        self.send_response(status)
        if allow:
            self.send_header("Allow", allow)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _mcp_method_not_allowed(self, allow="POST"):
        """405 for GET (and DELETE on /mcp): no server-initiated stream and, on /mcp, no client-ended sessions. The
        spec's answer for both; the MCP SDK client treats any other status, 404 included, as a broken connection."""
        self._write_empty(405, allow)

    def _read_mcp_request(self):
        """The JSON-RPC object a POST to an MCP endpoint carries; None after answering the request itself when it is not
        one (not JSON by Content-Type, too large, not parseable, not an object)."""
        # A cross-origin <form> cannot send JSON and skips preflight, so requiring JSON shuts that path even without Origin.
        if "application/json" not in (self.headers.get("Content-Type") or "").lower():
            self._write_json(415, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Content-Type must be application/json"}})
            return None
        try:
            raw = self._read_body(MCP_MAX_REQUEST_BYTES)
        except ValueError as exc:
            status = 413 if isinstance(exc, RequestTooLarge) else 400
            self._write_json(status, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": str(exc)}})
            return None
        try:
            request = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            self._write_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            return None
        if not isinstance(request, dict):
            self._write_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request: expected a JSON object"}})
            return None
        return request

    def do_DELETE(self):
        """Routes a DELETE: ends a Playwright bridge session, 405 on /mcp, 404 elsewhere."""
        if self._reject_foreign_origin():
            return
        if self.path == browser_bridge.PATH:
            self._write_empty(browser_bridge.BRIDGE.delete(self.headers.get("Mcp-Session-Id")))
            return
        if self.path == "/mcp":
            self._mcp_method_not_allowed()
            return
        self._write_json(404, {"error": "not found"})

    def do_GET(self):
        """Routes a GET: 405 on the MCP endpoints, the health and status probes, the setup and project pages and their
        data; 404 elsewhere."""
        if self._reject_foreign_origin():
            return
        if self.path == browser_bridge.PATH:
            self._mcp_method_not_allowed("POST, DELETE")
            return
        if self.path == "/mcp":
            self._mcp_method_not_allowed()
            return
        if self.path == "/health":
            self._write_json(200, {"status": "ok", "version": version.VERSION})
            return
        if self.path == "/status":
            self._write_json(200, {
                "capabilities": (_capabilities_cache.to_dict() if _capabilities_cache else None),
                "sessions": len(_sessions),
            })
            return
        if self.path == "/setup":
            self._write_html(200, setup_ui.render_setup_page())
            return
        if self.path == "/setup/status":
            self._write_json(200, setup_ui.status_payload())
            return
        if self.path == "/setup/models":
            try:
                self._write_json(200, setup_ui.handle_models_get())
            except Exception as exc:
                self._write_json(500, {"error": _sanitize_text(str(exc))})
            return
        if self.path == "/setup/usage":
            try:
                self._write_json(200, setup_ui.handle_usage_get())
            except Exception as exc:
                self._write_json(500, {"error": _sanitize_text(str(exc))})
            return
        if self.path == "/setup/web-search/requesters":
            try:
                self._write_json(200, setup_ui.handle_web_requesters_get())
            except Exception as exc:
                self._write_json(500, {"error": _sanitize_text(str(exc))})
            return
        if self.path in ("/setup/models/upgrade", "/setup/models/health"):
            try:
                self._write_json(200, setup_ui.handle_upgrade_get() if self.path.endswith("upgrade")
                                 else setup_ui.handle_health_get())
            except Exception as exc:
                self._write_json(500, {"error": _sanitize_text(str(exc))})
            return
        if self.path == "/projects":
            import projects_ui
            self._write_html(200, projects_ui.render_projects_page())
            return
        if self.path == "/maps":
            import projects_ui
            self._write_html(200, projects_ui.render_map_window())
            return
        if self.path == "/setup/projects":
            try:
                setup_ui.require_token(self.headers)
                self._write_json(200, _project_action({"action": "list", "full": True}))
            except setup_ui.SetupError as exc:
                self._write_json(403, {"error": str(exc)})
            except Exception as exc:
                self._write_json(500, {"error": _project_error(exc)})
            return
        if self.path == "/setup/integration":
            try:
                self._write_json(200, setup_ui.handle_integration_get())
            except Exception as exc:
                self._write_json(500, {"error": _sanitize_text(str(exc))})
            return
        if self.path == "/setup/embedder":
            try:
                self._write_json(200, setup_ui.handle_embedder_get())
            except Exception as exc:
                self._write_json(500, {"error": _sanitize_text(str(exc))})
            return
        if self.path == "/setup/providers":
            try:
                self._write_json(200, setup_ui.handle_providers_get())
            except Exception as exc:
                self._write_json(500, {"error": _sanitize_text(str(exc))})
            return
        if self.path == "/setup/autostart":
            try:
                self._write_json(200, setup_ui.handle_autostart_get())
            except Exception as exc:
                self._write_json(500, {"error": _sanitize_text(str(exc))})
            return
        if self.path == "/setup/updates":
            try:
                self._write_json(200, setup_ui.handle_updates_get())
            except Exception as exc:
                self._write_json(500, {"error": _sanitize_text(str(exc))})
            return
        self._write_json(404, {"error": "not found"})

    def _post_setup(self, save):
        try:
            setup_ui.require_token(self.headers)
            result = save(json.loads(self._read_body(MCP_MAX_REQUEST_BYTES) or b"{}"))
        except (setup_ui.SetupError, ValueError, json.JSONDecodeError) as exc:
            self._write_json(400, {"error": _sanitize_text(str(exc))})
            return
        except Exception as exc:
            self._write_json(500, {"error": _sanitize_text(str(exc))})
            return
        self._write_json(200, result)

    def do_POST(self):
        """Routes a POST: the Playwright bridge, setup actions, the hook routes (/hooks/pretool, /hooks/posttool,
        /hooks/session-audit, /hooks/commit-check, /hooks/pre-push) and the MCP endpoint (/mcp); anything else is 404."""
        if self._reject_foreign_origin():
            return
        if self.path == browser_bridge.PATH:
            request = self._read_mcp_request()
            if request is not None:
                status, headers, payload = browser_bridge.BRIDGE.post(self.headers.get("Mcp-Session-Id"), request)
                if payload is None:
                    self._write_empty(status)
                else:
                    self._write_json(status, payload, headers)
            return
        if self.path == "/setup/projects":
            try:
                setup_ui.require_token(self.headers)
                payload = json.loads(self._read_body(128 * 1024) or b"{}")
                result = _project_action(payload)
            except setup_ui.SetupError as exc:
                self._write_json(403, {"error": str(exc)})
            except (ValueError, TypeError) as exc:
                self._write_json(400, {"error": _sanitize_text(str(exc))})
            except Exception as exc:
                self._write_json(500, {"error": _project_error(exc)})
            else:
                self._write_json(200, result)
            return
        if urllib.parse.urlsplit(self.path).path == "/hooks/pretool":
            self._write_json(200, _pretool_hook(self))
            return
        if urllib.parse.urlsplit(self.path).path == "/hooks/posttool":
            self._write_json(200, _posttool_hook(self))
            return
        if urllib.parse.urlsplit(self.path).path == "/hooks/session-audit":
            self._write_json(200, _session_audit_hook(self))
            return
        if urllib.parse.urlsplit(self.path).path == "/hooks/subagent-start":
            self._write_json(200, _subagent_start_hook(self))
            return
        if urllib.parse.urlsplit(self.path).path == "/hooks/stop":
            self._write_json(200, _stop_hook(self))
            return
        if urllib.parse.urlsplit(self.path).path == "/hooks/commit-check":
            self._write_json(200, _commit_check_hook(self))
            return
        if urllib.parse.urlsplit(self.path).path == "/hooks/pre-push":
            self._write_json(200, _pre_push_hook(self))
            return
        if self.path == "/setup/notices":
            try:
                self._write_json(200, setup_ui.handle_notices())
            except Exception as exc:
                self._write_json(500, {"error": _sanitize_text(str(exc))})
            return
        save = _SETUP_SAVES.get(self.path)
        if save:
            self._post_setup(save)
            return
        if self.path != "/mcp":
            self._write_json(404, {"error": "not found"})
            return
        request = self._read_mcp_request()
        if request is None:
            return

        method = request.get("method")
        req_id = request.get("id")
        params = request.get("params")
        session_id = self.headers.get("Mcp-Session-Id") or (uuid.uuid4().hex if method == "initialize" else None)

        if req_id is None:
            self.send_response(202)
            self.end_headers()
            return

        if method == "tools/call" and "text/event-stream" in (self.headers.get("Accept") or ""):
            self._answer_tool_call(params, session_id, req_id)
            return
        reply = _rpc_reply(method, params, session_id, req_id)
        headers = {"Mcp-Session-Id": session_id} if method == "initialize" and "result" in reply else {}
        self._write_json(200, reply, headers)

    def _answer_tool_call(self, params, session_id, req_id):
        """Answers a tools/call from a client that accepts SSE: one JSON body when the call ends within
        MCP_STREAM_AFTER_S, else an SSE stream started at once, a comment every MCP_KEEPALIVE_S and the reply as its
        only event. A client gone before the end leaves the call to finish unanswered, as a closed JSON request does."""
        box = {}
        worker = threading.Thread(target=lambda: box.update(reply=_rpc_reply("tools/call", params, session_id, req_id)),
                                  daemon=True)
        worker.start()
        worker.join(MCP_STREAM_AFTER_S)
        if not worker.is_alive():
            self._write_json(200, box["reply"])
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.flush()
            worker.join(MCP_KEEPALIVE_S)
            while worker.is_alive():
                self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
                worker.join(MCP_KEEPALIVE_S)
            event = json.dumps(box["reply"], ensure_ascii=False)
            self.wfile.write(f"event: message\ndata: {event}\n\n".encode("utf-8"))
            self.wfile.flush()
        except (ConnectionError, BrokenPipeError):
            pass


def _write_registry(port):
    os.makedirs(RUN_DIR, exist_ok=True)
    atomic_io.write_text(REGISTRY_PATH, json.dumps({"url": f"http://127.0.0.1:{port}", "pid": os.getpid(), "port": port}))


def _remove_registry():
    """Removes the announcement only when this process wrote it: an old daemon exiting after its successor announced
    itself must not erase the successor's entry."""
    try:
        with open(REGISTRY_PATH, encoding="utf-8") as f:
            if json.load(f).get("pid") != os.getpid():
                return
        os.remove(REGISTRY_PATH)
    except (OSError, ValueError, AttributeError):
        pass


class _ExclusiveThreadingHTTPServer(ThreadingHTTPServer):
    """The daemon's HTTP server. `request_queue_size` is the listen backlog: the stdlib default of 5 makes Windows drop
    the connections of a burst (17 hooks launched together) and each client retransmits its SYN after 1 s."""
    request_queue_size = 128
    # allow_reuse_address=True (default) deixa um segundo processo dar bind na
    # mesma porta no Windows mesmo com o primeiro ainda em LISTEN — os dois
    # respondem requisições de forma não-determinística, sem erro visível.
    # False força o bind duplicado a falhar alto (OSError) em vez de silencioso.
    allow_reuse_address = False


def _smart_tool_answers(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as response:
            return json.loads(response.read()).get("status") == "ok"
    except (OSError, ValueError):
        return False


def _registered_holder(port):
    """The pid daemon.json announces for `port` when that process runs a Smart Tool daemon and is not this one, else
    None: a pid reused by an unrelated program holds nothing."""
    try:
        with open(REGISTRY_PATH, encoding="utf-8") as f:
            info = json.load(f)
        pid = int(info["pid"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if info.get("port") != port or pid == os.getpid():
        return None
    try:
        return pid if single_instance.runs_daemon(pid) else None
    except (OSError, RuntimeError) as exc:
        _log(f"registered holder of port {port} not verified: {type(exc).__name__}: {exc}")
        return None


def _bind_server():
    """The port clients already know, then the default port, then any free port (announced in daemon.json and synced
    to the clients by endpoint_sync). A connected session keeps the URL it started with, so a restart that moved
    back to the default would cut every session on the known port. A port held by another live Smart Tool, or by the
    live process daemon.json announces for it, stops this start instead of duplicating it. A busy port is retried for
    BIND_WAIT_S before the next candidate: the daemon it belonged to may still be shutting down in a restart, or too
    loaded to answer the health check, and moving on then strands every client that wrote the old port."""
    for port in dict.fromkeys(p for p in (endpoint_sync.known_port(), DEFAULT_PORT, 0) if p is not None):
        deadline = time.monotonic() + (BIND_WAIT_S if port else 0)
        while True:
            try:
                return _ExclusiveThreadingHTTPServer(("127.0.0.1", port), MCPHandler)
            except OSError:
                if port and _smart_tool_answers(port):
                    raise SystemExit(f"Smart Tool is already running on port {port}.")
                if time.monotonic() >= deadline:
                    holder = _registered_holder(port) if port else None
                    if holder:
                        message = f"Smart Tool daemon (pid {holder}) is alive and holds port {port}; this start does not take another port."
                        _log(message)
                        raise SystemExit(message)
                    break
                time.sleep(BIND_RETRY_S)
    raise OSError("No local port available for the daemon.")


def _probe_capabilities():
    global _capabilities_cache
    try:
        _capabilities_cache = capabilities.probe()
    except Exception as exc:
        _log(f"capabilities probe failed: {type(exc).__name__}: {exc}")


def _reap_orphans():
    """Ends the helpers an earlier daemon of this installation left without a parent; a failure is logged and never
    stops the start."""
    try:
        orphans.reap(os.path.dirname(os.path.abspath(__file__)), _log)
    except Exception as exc:
        _log(f"orphans not reaped: {type(exc).__name__}: {exc}")


def _heal_browser_control():
    """Re-registers the Playwright MCP server when its registration no longer works (browser_control.heal)."""
    try:
        browser_control.heal(_log)
    except Exception as exc:
        _log(f"browser control not refreshed: {type(exc).__name__}: {exc}")


STORAGE_CLEANUP_FIRST_S = 600
STORAGE_CLEANUP_EVERY_S = 24 * 3600


def _storage_cleanup_pass():
    """Removes the stale views of every registered project that has no job running; returns how many views went. A
    project whose cleanup is refused (the branch changed, an index is open elsewhere) is kept and logged."""
    removed = 0
    for project in project_store.all_projects():
        if _active_project_jobs(project["id"]):
            continue
        try:
            result = project_storage.auto_cleanup(project)
        except (ValueError, RuntimeError, OSError) as exc:
            _log(f"storage cleanup: project {project['id']} kept: {exc}")
            continue
        if result:
            removed += result["removed_views"]
            _log(f"storage cleanup: {project['root']}: removed {result['removed_views']} view(s), "
                 f"{result['removed_index_bytes']} bytes")
    return removed


def _storage_cleanup_loop():
    time.sleep(STORAGE_CLEANUP_FIRST_S)
    while True:
        try:
            _storage_cleanup_pass()
        except Exception as exc:
            _log(f"storage cleanup failed: {type(exc).__name__}: {exc}")
        time.sleep(STORAGE_CLEANUP_EVERY_S)


def main():
    global _PROJECT_MONITOR
    # O bind vem antes de qualquer I/O de rede: enquanto a porta não abre, o
    # health-check de `daemon_launcher.ensure_daemon_running()` falha, e cada tool call
    # do agente fica esperando esse tempo pra então seguir aberto. `capabilities.probe()`
    # leva segundos (registry + /v1/models) e só alimenta `GET /status`, que já trata
    # cache vazio.
    global _BOUND_PORT
    try:
        single_instance.acquire(INSTANCE_LOCK_PATH, LOCK_WAIT_S)
    except single_instance.AlreadyRunning as exc:
        message = f"daemon not started: {exc}"
        _log(message)
        raise SystemExit(message)
    except OSError as exc:
        message = f"daemon not started: the instance lock could not be taken: {type(exc).__name__}: {exc}"
        _log(message)
        raise SystemExit(message)
    process_job.enter(_log)
    threading.Thread(target=_reap_orphans, daemon=True).start()
    server = _bind_server()
    _BOUND_PORT = server.server_address[1]
    threading.Thread(target=_probe_capabilities, daemon=True).start()
    try:
        update_check.note_running_version()
    except Exception as exc:
        _log(f"running version not recorded: {type(exc).__name__}: {exc}")
    _write_registry(_BOUND_PORT)
    atexit.register(_remove_registry)
    _log(f"daemon started (pid {os.getpid()}, port {_BOUND_PORT})")
    try:
        for path in endpoint_sync.sync(f"http://127.0.0.1:{_BOUND_PORT}"):
            _log(f"port {_BOUND_PORT} written to {path}")
    except (OSError, ValueError) as exc:
        _log(f"clients not pointed to port {_BOUND_PORT}: {type(exc).__name__}: {exc}")
    try:
        moved = client_hooks.migrate_legacy("claude")
        if moved["changed"]:
            _log(f"{moved['migrated']} old http hook entr(ies) in {moved['file']} are commands now (backup {moved['backup']})")
    except (OSError, ValueError, RuntimeError) as exc:
        _log(f"old http hook entries not migrated: {type(exc).__name__}: {exc}")
    atexit.register(BROWSER_SERVICE.close)
    atexit.register(browser_bridge.BRIDGE.stop)
    threading.Thread(target=_heal_browser_control, daemon=True).start()
    threading.Thread(target=_engine_homes_loop, daemon=True).start()
    try:
        recovered = project_store.recover_interrupted()
        _log(f"documentation registry: {doc_turn.resume_all()} interrupted function(s) back to pending")
        disk_cleanup.sweep([WEB_FETCH_VECTOR_ROOT], _log)
        project_store.import_known_legacy(indexer.INDEX_DIR)
        _PROJECT_MONITOR = project_monitor.ProjectMonitor(_enqueue_monitored_project)
        _PROJECT_MONITOR.start()
        threading.Thread(target=_storage_cleanup_loop, daemon=True).start()
        _log(f"project monitor started; {recovered} interrupted job(s) recovered")
    except Exception as exc:
        _log(f"project monitor unavailable: {_project_error(exc)}")
    audit = setup_audit.Scheduler(_audited_roots, _log)
    audit.start()
    reason = "the server loop returned"
    try:
        server.serve_forever()
    except BaseException as exc:
        reason = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        _log(f"daemon stopping (pid {os.getpid()}): {reason}")
        audit.stop()
        browser_bridge.BRIDGE.stop()
        if _PROJECT_MONITOR:
            _PROJECT_MONITOR.stop()
        with _JOBS_LOCK:
            pending = [key for key, value in _jobs.items() if value.get("kind") in _PROJECT_KINDS and value.get("status") == "pending"]
        for job_id in pending:
            _cancel_project_job(job_id)
        SMART_SEARCH_EXECUTOR.shutdown(wait=True)
        server.server_close()
        _remove_registry()


if __name__ == "__main__":
    main()
