# Smart Tool

A local MCP server that gives coding agents (Claude Code, Codex) cheaper, sharper tools than their built-in search:

| Tool | What it does |
|---|---|
| `smart_search` / `smart_search_result` | Semantic + lexical search over an indexed project, results split into code, tests and docs, with the likeliest functions per chunk; `queries` (up to 5 objects with their own `query_identifiers`, `query_comments`, `doc_query` and `folder`, the other arguments shared) runs several searches in one call, one after the other, one section per query, an `ERROR` line for one that fails; `projects` (`"all"` for every registered project, or a list of project roots) searches several projects in one call, one section per project labelled with its project, ranked inside that project's own index and never merged across indexes (a project with no index, or an index built with another embedding model than the current one, is not searched and its section says why); without `queries` and `projects` the answer is unchanged |
| `smart_scout` | Answers a question about the code with the lines that answer it: reads the candidate files inside Smart Tool and returns `path:lines` with the literal text, so the files never enter the agent's context; with a `scout_model`, a small model also writes a short answer and keeps only the lines that support it; a question about why something is as it is (why, reason, decided) also lists up to three decision notes from the notes the project keeps about its intent, as ids with one excerpt each |
| `web_search` / `web_search_result` | Web search across several sources in parallel, in the query language and in English, with a cache shared across sessions; `depth="research"` runs a multi-round research loop; with `fetch_top` (1 to 8) and `fetch_prompt`, `depth="quick"` also reads the first results the way `web_fetch_many` does and appends the pages after the unchanged results (a page that fails shows its `ERROR` line; off by default). In a `depth="quick"` answer every result `url:` line ends with a YAML comment `# (accessed YYYY-MM-DD)`, the day the result was retrieved, for citations |
| `web_fetch` | Reads a known URL and returns only the answer to your prompt, written by a small model; pages are cached for 24 h. Pages over 60,000 characters are not cut: the model reads the parts closest to the prompt (needs an `embedding_model`). When an older copy of the URL is still in the cache, the `Source:` line says whether the page changed since that read (with its date) and a short diff (changed line counts, at most 20 diff lines) follows it. A page or document whose text holds a prompt-injection candidate ("ignore previous instructions", "you are now", a request to read `~/.ssh`, in English or Portuguese) gets one warning line saying the content is data, not instructions; the text is never stripped or blocked |
| `web_fetch_many` | Reads up to 8 known URLs in one call with the same prompt, 4 at a time, each exactly as `web_fetch` reads it (24 h cache, browser for JavaScript pages, public addresses only). One block per URL in the order given: the answer, or an `ERROR` line with the reason, so a URL that fails never hides the others; a repeated URL is read once |
| `read_document` | Reads a PDF, Word, PowerPoint, Excel, HTML, CSV or EPUB file as compact text, a range at a time: type, size, page/slide/sheet/part/chapter count and estimated tokens first, then only the units asked for (`range="3-5"`), so the file never enters the agent's context whole. The path can also be an `http(s)` URL of a PDF, Word, PowerPoint, Excel, CSV or EPUB file: it is downloaded the way `web_fetch` downloads (public addresses only, 5 MB cap), kept for 24 hours and read with the same ranges and token estimate; a URL of a web page fails and points to `web_fetch`. With `query` instead of guessing ranges, only the 3 units most similar to it come back (inside `range` when given), labelled with their numbers and in document order; it uses the embedder like a long `web_fetch` page and fails loudly without one. Opt-in: the native Read is not redirected. Scanned PDFs fail with that reason (no OCR) |
| `read_document_many` | Reads up to 8 documents (local paths or URLs, mixed) in one call, 4 at a time, each exactly as `read_document` reads it. One block per entry in the order given: the `read_document` answer, or an `ERROR` line with the reason. `range`, `max_chars` and `info_only` apply to every document (`range="1-3"` reads those units of each one and fails alone for a document it does not fit; `max_chars` is the cap per document); an entry repeated is read once; the call fails only when every document failed. Opt-in, like `read_document` |
| `project_manage` | Registers and indexes projects, shows coverage, code maps, duplicated functions and index storage; `graph` with `symbol` tells what changing a function touches: callers, calls, the tests that reach it and the files that import it; with `brief=true` it also gives the files that usually change with it and the decision notes that name it; with `format=mermaid` it draws the callers and the calls as a Mermaid flowchart |

Agents that must click, type or log in also get Microsoft's [Playwright MCP](https://github.com/microsoft/playwright-mcp),
registered as the `playwright` server where this machine lets a browser be driven (see Set up, step 3).

An optional hook routes the agent's native Grep/Glob/Read/Bash/WebSearch/WebFetch calls to these tools when they
are cheaper, or just tells the agent what Smart Tool would do.

**Status:** 0.9.101 beta. Windows only. What changed in each version: [CHANGELOG.md](CHANGELOG.md).

## How it works

A coding agent normally finds code by running `grep` over the whole project and reads the web by downloading whole
pages. Both fill its context with text it does not need, and every token of it is paid for. Smart Tool is a small
program that runs on your machine and offers the agent better tools for the same jobs, through
[MCP](https://modelcontextprotocol.io), the standard way agents call outside tools.

```
Claude Code / Codex ──MCP──▶ Smart Tool daemon (127.0.0.1, one per machine)
                               ├─ smart_search ──▶ local index of your project (SQLite)
                               ├─ smart_scout ───▶ the files behind a search, read on disk (small model optional)
                               ├─ web_search ───▶ several search engines at once, shared cache
                               ├─ web_fetch ────▶ the page, read by a small model
                               └─ project_manage
        your model gateway (OpenAI, OpenRouter, Ollama...) ◀── embeddings and small chat calls
```

**Searching code.** When a project is registered, a small model looks at its folder structure once and decides what
is worth indexing (source, tests, docs; not build output or dependencies). Each file is cut into chunks of up to 200
lines, and each chunk gets an embedding, a list of numbers that captures its meaning. A search runs two ways at
once, by meaning (embeddings) and by exact words (SQLite full-text search), merges the two lists and, if you set a
rerank model, reorders the best candidates. The agent gets back a few chunks split into code, tests and docs, with
the functions most likely to matter, instead of every line that contains a word. The index follows the project:
only files whose content changed are processed again, and each Git branch keeps its own view.

**Reading code to answer a question.** `smart_scout` takes a question in plain language. It finds the candidates the
same way as `smart_search` (or by keyword on disk while there is no index yet), reads the current lines of each one
and keeps, per file, the window with most of the question's words. The agent receives `path:lines` and those lines
verbatim. With a `scout_model` (the setup screen fills it with Claude Haiku 5.5 when the gateway has it), a small model reads those windows, writes a few lines of answer
and picks which lines to show; without an index it first picks the words and folders to scan (two calls; one with an
index). What the model writes never replaces the literal lines, and when it fails the lines come back with the error.
With `diff=true` (and `base`, a git revision, default `HEAD`) the question is about the current change: no search runs,
and the candidates are the changed hunks of the diff against `base` (two lines of context each; a new file is read
whole), the callers of the changed functions and the tests that reach them, never the whole files. `max_files` then
counts changed files, caller files and test files each; what is cut, deleted or unreadable is named in a warning. It
fails, saying why, outside a git repository, with a `base` that is not a commit, and with a `base` but no `diff`.

**Searching the web.** `web_search` asks several free search sources in parallel (DuckDuckGo, Wikipedia, Yahoo,
Exa, Google and others), in the language of the question and in English, and merges what comes back. Search APIs with a
free quota (Tavily, Firecrawl, Marginalia, Yandex) and a real browser are tried only when those results are not enough; Brave, Mojeek or your own
SearXNG join them when you give a key or an address in the setup screen. Free quotas are counted and remembered, and the answer
names any source that dropped and how many answered. The Web search page of the setup screen has a Test all sources
button that runs one real search per source and shows which answer, are rate limited, reject your key or fail (Exa and Parallel
without your key are skipped, so the test never spends their free quota). Answers are cached and shared by every agent
session on the machine, so the same question asked twice costs nothing the second time.

**Reading a page.** `web_fetch` takes a URL and a question. It downloads the page over plain HTTP; when the page only
shows its content with JavaScript, it opens it in a headless browser ([Moli](https://github.com/lexmount/moli)
first, Chromium as the fallback), which never reaches this machine or your local network. PDFs are read as text, page
by page, and so are Word, PowerPoint and Excel files (docx, pptx, xlsx), by content type or by the extension of the URL
when the server sends a generic binary type. A small model then reads the page and returns only the answer, with the source.
The agent receives a paragraph instead of the whole page.

**Steering the agent (optional hook).** Agents keep reaching for their built-in tools out of habit. The hook sees
each call before it runs: a content search over a project folder is stopped and the agent is told the exact Smart
Tool call to make instead; reading a known file, or anything else, runs as usual. The same hook can remind the agent
to document functions it edits and warn when it writes a function that already exists in the project.

**What stays local.** The daemon, the indexes, the caches and the logs live on your machine. Text leaves it only to
reach the model gateway you chose (for embeddings and the small model calls) and the web search sources. With a local
gateway such as Ollama, nothing about your code leaves the machine.

## Requirements

- Windows 10 or 11 (x64) and Node.js 18 or newer for `npx`. Python is not needed: the installer brings its own.
- About 2 GB of downloads and 4 GB of disk on first install: Python 3.12 and its packages, Node.js when no
  supported version is installed, and the browsers for pages that need JavaScript (Camoucat alone is a 1.3 GB
  download; the installer shows its progress).
- An OpenAI-compatible model API for embeddings and small chat calls (OpenAI, OpenRouter, a LiteLLM proxy, Ollama...).
  Web search works without it; smart_search falls back to lexical search.

## Install

```powershell
npx @allansantos-dev/smart-tool@0.9.101 install
```

Updates install themselves, on by default: the tray checks npm when it starts (at logon) and every 24 h, and when there
is a newer version it runs this command with that version in place of the one above and `--yes --prefer-online` before
the package name (npm asks the registry instead of its cached version list, which misses a release published minutes
ago), behind its own small update
window, with no console window (once per
version; a failed version is tried again after 24 h, with the previous version kept). The window has no buttons: it shows
the version change, the current step and the result, and closes by itself; the command's output is kept in
`~/.smart-tool/data/update.log`. You are told each time: a Windows notification from the tray (newer version,
updating, updated, update failed), and agent sessions get the same line on their first `smart_search` (and at session
start when the SessionStart report is on, shown to you too) with the link to the changes. The tray menu has "Update to
X" (or "Check for updates") on demand and an "Update automatically" switch; `SMART_TOOL_AUTO_UPDATE=off` also turns
automatic updates off, and the newer-version notice then carries the command to run. The interface (tray, notifications,
settings and projects pages, update window) is in Brazilian Portuguese or English: it follows the Windows display
language until you pick one with the globe button (PT/EN) at the top of the pages or the tray's "Idioma / Language"
submenu. Running the command by hand with a newer version also updates (add `--prefer-online` before the package name when that
version came out minutes ago); `~/.smart-tool` is kept. It downloads [uv](https://docs.astral.sh/uv/) (checksum
verified) and a private Python 3.12 into `~/.smart-tool/runtime`, with nothing added to `PATH` and, in the registry, only two per-user (HKCU) keys that make the notification buttons work, then
copies Smart Tool to `%LOCALAPPDATA%\Programs\SmartTool` with its own virtual environment,
installs the web runtime, registers a per-user Scheduled Task that starts the tray at logon and starts the daemon on
`http://127.0.0.1:8765`. A busy port is retried for a few seconds (the old daemon may still be closing) and the port
the clients already hold is kept; another free port is used, and announced in `~/.smart-tool/data/daemon.json`, only
when a program keeps the port.

OpenCode is not registered by the installer, but it reaches the same daemon as a remote MCP server: add
`"mcp": {"servers": {"smart-tool": {"type": "remote", "url": "http://127.0.0.1:8765/mcp"}}}` (the form its MCP page documents; tested with 1.18.29) to its `opencode.json` and check it with
`opencode mcp list` (the port is the one in `~/.smart-tool/data/daemon.json`). There is no hook there, so no session
report and no redirect. Proof and steps: `docs/research/2026-12-19-opencode-alcanca-o-daemon.md`.

State lives in `~/.smart-tool`: `config.json`, your model adapters in `adapters/` and indexes, caches and logs in
`data/`. Secrets (API keys) are encrypted with Windows DPAPI for your user.

The model calls that must return JSON (the deep-research steps, `smart_scout`, the freshness check of cached
searches, the router's tier and sufficiency decisions, the index profile and the block-pattern review) use the model's structured output instead of a forced tool call: the request carries the JSON Schema, never
`temperature`, and the answer is validated against the schema before use. A stop other than a normal one (cut at the
token limit, refusal), an empty answer, a missing field or a value outside an enum fails the call with its reason
instead of passing as an empty result. The `structured_output` object of `config.json` chooses the format:
`mode` is `auto` (default: `output_config` for the Claude models whose route, the id prefix before the first dot, is
in `output_config_routes`, which is `["vertex_ai"]` by default; `response_format`, applied on every gateway route, for
all others, Bedrock and Gemini on Vertex included), `response_format` or `output_config`; `output_config` for a model
that is not Claude or for a route outside the list is refused. `unsupported_keywords` lists the schema keywords the gateway does not apply (`maxItems`, `minLength`...); they
are left out of the request and the code that reads the answer keeps enforcing them.

## Set up

Open the setup screen from the tray icon ("Open settings") or at `/setup` on the daemon address in `~/.smart-tool/data/daemon.json` (`http://127.0.0.1:8765/setup` by default). It opens on
**Overview**: everything Smart Tool needs, checked on this machine, with what needs you first and a button that takes
you to the fix. The side menu groups the rest under Connect (Agents, Models, Web search), Behavior (Agent rules,
Redirects) and Maintenance (Setup audit, Startup).

1. **Model gateway**: pick an adapter and fill its fields. The built-in **OpenAI-compatible** adapter takes a base
   URL ending where the API starts, like the OpenAI SDK `base_url` (`https://api.openai.com/v1`,
   `https://openrouter.ai/api/v1`, `http://localhost:11434/v1`), and an optional API key. Saving tests `/models` first.
2. **Models**: embedding, rerank (optional; without it results use the hybrid order), the router model (small, no
   reasoning: web search tier order and result checks), the index classification model (also reviews block patterns), the
   scout model (the short answer of `smart_scout`), the research model and the docs model (the prose of the generated
   documentation). Any id the gateway accepts works; the catalog is
   shown as suggestions. Empty roles are filled with the recommended models the gateway offers.

   When a new version recommends other models than the ones you use, a Windows notification (**Apply now**, **Don't
   show again**) and the **New recommended models** card on this page offer them: nothing changes until you apply, the
   models you had are kept, and **Switch back to my previous models** undoes it. The **Model failures (last 24 h)** table
   groups the failed gateway calls by type (429, 503, other 5xx, timeout, connection, authentication) and role, with the count, the first and last time and one sample, and shows the calls per purpose; a model that fails half of its calls (5 or more) also raises a
   notification and a tray alert. The **Model use (last 30 days)** card adds the calls, failures and, when the gateway
   reports them, tokens and cost per purpose over every project, and flags a purpose whose calls in one hour pass twice
   its own busiest hour of the previous week (and at least 100); the flag has **Mute for 7 days** and never raises a
   notification. A failure inside a tool call also comes back as a warning line in the tool answer;
   calls made by a hook or by background work (index scope and profile, block-pattern proposals) have no answer to
   carry it, so they show only in the table, the log and the notification. The embeddings home records its calls and failures there like any other model, with no price; its
   state, and the reason when it cannot identify its model, is the **Embedder** section.
3. **Agents**: register the MCP server in Claude Code or Codex (runs their official `mcp add` command), install the
   hook and choose its behavior under **Agent rules**. A hook written by an older Smart Tool shows as outdated, with
   what an update changes; updating previews the entry and rewrites only Smart Tool's, after a backup. Every
   command hook it writes (the Codex redirect hook and the session-start hook) ends with
   `--hook-origin=smart-tool`, so its command line names Smart Tool as its owner; an entry written before that shows
   as outdated, and updating replaces it instead of adding a second one. On Windows, when the installation has
   `native/bin/smart-tool-hook.exe` (the native client, written in Rust), the PreToolUse, PostToolUse and SubagentStart
   entries run it instead of the Python script: the same behavior and messages for 15.6 ms of CPU and 2.2 MB of memory per
   call against 125 to 156 ms and 14 MB (`docs/research/2026-11-22-nativo-tres-achados-resultado.md`). The Python client
   stays the command where the executable is missing and for the other hooks, and a hook already installed keeps its
   Python command until it is installed again through the setup screen or `install_hook`. In Codex, installing or updating a hook replaces Smart Tool's entry in place and
   records its approval in `~/.codex/config.toml`, as `/hooks` would, so Codex runs it with no approval step; the
   other hooks keep theirs.

   **Browser control** comes with the registration, and with every update for clients where smart-tool is registered:
   the official Playwright MCP (pinned in `web_adapters/node`) is registered as the `playwright` server, driving the
   Chromium Smart Tool installs, headless, with an isolated in-memory profile (no logins of yours) and its files in
   `~/.smart-tool/data/playwright-mcp`. Before registering, Smart Tool starts that server and opens a blank page as an
   agent would; where that fails (a corporate policy that forbids remote debugging, a missing browser) nothing is
   registered, agents keep reading pages through `web_fetch`, and the setup screen shows the reason with a retry
   button. Pages the agent opens are treated as untrusted: tools a page registers (WebMCP) are never exposed, the
   browser cannot open Smart Tool's own pages (every request it makes carries a header the daemon refuses), and
   `browser_run_code_unsafe`, which runs arbitrary JavaScript in the server process, is denied in the client
   (`permissions.deny` in `~/.claude/settings.json`, `disabled_tools` in `~/.codex/config.toml`); if it cannot be
   denied, the server is not registered. A `playwright` server you registered yourself is never touched. Remove it with
   `claude mcp remove playwright -s user` / `codex mcp remove playwright`. Both clients reach the browser tools through the daemon URL
   (`url = "<daemon>/playwright/mcp"` in `~/.claude.json` and `~/.codex/config.toml`, next to the smart-tool entry)
   instead of one Node process per session: the daemon answers the handshake from a cache the probe writes and starts one shared Node server on the
   first tool call, with a browser context of its own for each session, and stops it after `browser_idle_minutes` (default 15) without calls. By default its profile is in memory, so nothing a session logs into outlives it; `"browser_persistent_login": true` in `config.json` keeps the profile in `playwright-profile` of the data folder instead, so a login made in one session is there for the next sessions and after a restart (every session of the shared server then shares those cookies; delete that folder to forget them).

   **Who asked for a web search**: every provider call in `~/.smart-tool/data/web-search-health.jsonl` and every
   record of `research-metrics.jsonl` made for a `web_search` carries `requester`: `client`, `mcp_session` (first 12
   characters of the daemon's session id), `session` and `project` (the Claude Code session id and folder) and `source`
   (`hook`: the PreToolUse hook saw this call; `mcp-session`: an earlier call of the same MCP session was attributed;
   `none`: only the client name is known, which is what Codex gives, since its hook does not cover MCP tools). The
   query text is not stored there. The folder and session come from the installed hook: after an update, "Update hook"
   on the setup page adds `web_search` and `web_fetch` to its matcher. A native WebSearch or WebFetch that the hook
   redirects is attributed from the hook payload itself (`mcp_session` empty). A client that speaks MCP 2026-07-28
   (no `initialize`, no `Mcp-Session-Id`; it calls `server/discover`) is named from the `clientInfo` in the request's
   `_meta` and has `mcp_session` empty. `integration-metrics.jsonl` carries the
   same `requester` on the web events. A `deep` crawl job writes no provider record, so it has none. The hook's note
   waits up to 60 s for its MCP call; an identical query from two sessions at once can swap their notes.

   The hook behaviors:
   - **Redirect** (default): the call is not denied. Smart Tool answers it and the answer comes back as the output
     of the call the agent made: `smart_search` for a search, `web_fetch` for WebFetch, `web_search` for WebSearch
     (without `allowed_domains`/`blocked_domains`). In Claude Code a PostToolUse entry swaps the output (WebFetch and
     WebSearch still run natively, their result is replaced); a shell search whose answer is ready within 10 s runs as a
     no-op instead, so a grep with no match does not end in exit 1. In Codex the shell search is rewritten to print the
     answer from a file. Coexistence with other PreToolUse hooks on Bash: they run in parallel on the same original
     input and the host documents no order between their `updatedInput`. The Smart Tool rewrite is a constant (`true` /
     `$null`, whatever the search), carries no permission decision (a rival `deny`/`ask` still wins) and only applies to a
     content search, so a hook that rewrites other commands never meets it; if a rival rewrite of the same search wins,
     its command runs and the PostToolUse still swaps the output for the answer. Two other hooks rewriting the same command
     must be resolved in the plugin that owns them (the setup audit lists them). When the Smart Tool call fails or is late, the native call and its output stay as they are; a
     deny, with the exact call to make, is left only for a search whose query cannot be read from the command. The
     decision is a fixed rule, under a millisecond and the same every time: a content search over a project folder (`grep -r`,
     `rg`, `git grep`, the Grep tool on a folder) or over more than 20 listed files goes to `smart_search`, in Bash and
     PowerShell alike and also when it is wrapped (`bash -c`, `powershell -Command`, `timeout`, a subshell), looped
     (`for f in src/*.py`), fed by a listing (`find -exec grep`, `xargs`, `Get-ChildItem | Select-String`) or written
     as an inline python/node script that walks a folder and matches text; reading or searching known files,
     listings, Glob and commands that change files run. The setup screen counts the redirects and what each session
     did next. With **Block patterns proposed by a
     model** on (default), the scope model reviews, in the background, bulk reads the rule could not measure and
     proposes regex patterns, each checked against the logged calls; a pattern acts only after it is accepted, by you
     on the setup screen (an agent can list the proposals with `project_manage action=redirect_proposals`, never decide them). An accepted pattern either
     redirects or, as **Tip only**, lets the call run and gives the agent the `smart_search` call that answers it.
   - **Advise only**: the native tool runs; the agent receives the same advice next to the result and decides.
   - **Off**: no routing.

   **Documentation on edit** checks the public functions an edit touches (Python docstrings, JSDoc, Javadoc, and Go
   doc comments, which must start with the declared name as the revive `exported` rule asks), in Claude Code edits and
   Codex patches. Private (`_name`, `#name`, `private`), nested and override (`@Override`,
   `@override`) functions are exempt, as in pydocstyle, eslint-plugin-jsdoc and Checkstyle, and a JSDoc above a set of
   TypeScript overloads documents the implementation:
   - **Require** (default): an edit that leaves a touched function without a docstring, or with a docstring that lacks
     the link line to its technical entry, is blocked until it adds it; the message gives the exact line.
   - **Remind**: the edit runs and the agent is told which touched functions have no docstring or no link line, and which
     documented ones changed their signature, with their callers, the tests calling them and the command that runs those tests
  (from the code graph, only when it is already cached: the hook never waits for an analysis).
   - **Off**: no checks. The environment variable `SMART_TOOL_DOCS=off` forces this mode over `config.json`, so
     nothing is checked, injected or written by the documentation hooks; any other value of the variable is an error. The
     hooks run inside the Smart Tool daemon, so the variable counts in the environment the daemon was started in;
     a setting saved on the setup screen applies at once.

   Every public function's docstring ends with one line that links it to its entry in the technical documentation:
   `Technical doc: docs/scope/technical/<page>.md#<anchor>` (a `//` or ` *` line in the doc comment of Go, JavaScript,
   TypeScript and Java). The path is relative to the project root and follows the page and anchor naming of
   `docs/scope`, so the line is known before the documents are generated; a folder with more than 150 public
   functions has a page per module, which the line names once that folder has been generated. A function whose
   docstring has the line right passes, and a line that points to an old anchor (the function was renamed or moved) is
   reported with the right one.

   **Comments in the wrong place** keeps the documentation in the docstring, where `action=docs` reads it. Of the
   comments an edit adds or changes in a code file (not tests), it blocks four kinds: commented-out code (the ruff
   `ERA001` rule), a ticket, version or history tag (`PEDIDO 1304`, `JIRA-12`, `added in v2.1`), a loose comment block
   right above a function instead of its docstring, and a block of more than two lines inside a function body. A
   short comment that says why (`// The gateway drops the first frame after a reconnect.`) passes, as do directives
   (`# noqa`, `//go:build`, `// eslint-disable`), dividers and comments the edit did not touch. `comment_mode` in
   `config.json`: `require` (default, the edit is blocked until the comment is fixed), `remind` (the edit runs and the
   agent is told) or `off`. To turn the whole rule off set `"doc_mode": "off"` and `"comment_mode": "off"` in
   `~/.smart-tool/config.json`, or pick Off on both cards of the setup screen (`SMART_TOOL_DOCS=off` in the daemon's environment
   also turns the documentation checks off, whatever the file says). A setting you already saved stays as
   saved; only a config without the key follows the new default.

   A documented function edited only in its body is not mentioned. `project_manage` with `action=docs` lists the
   public functions still without a docstring, for documenting a project that started without them.

   **Documentation scope**: `action=layers` declares the project's layers, highest first (entry points, services,
   domain, data access), each by path globs and annotations, as import-linter's layers contract, ArchUnit and
   dependency-cruiser define them. Without a rule it suggests one from folder names (`cmd`, `handler`, `service`,
   `repository`...) and annotations (`@RestController`, `@Service`, `@app.route`...), with the calls between layers;
   passing `layers` previews a rule and the same `layers` with `confirm=true` saves it to `.smart-tool/layers.json`;
   `format=mermaid` adds a flowchart of the layers and the calls between them, `up` calls marked against the order.
   `action=docs generate=true` writes `docs/scope` in the project from the code graph, without a model: a technical page
   per folder (a page per module when the folder has more than 150 public functions) with an entry per public function
   (anchor `path::name`, signature, first doc line, layer, callers, calls and the tests that reach it) and a Mermaid flow of the folders by layer; `functional.md` with each entry point (the
   public functions of the highest layer and every `main`) and the functions its calls reach, by layer; and
   `simple.md`. `action=docs write_prose=true` writes the empty prose blocks with the docs model (Claude Haiku 5.5 by
   default): each block gets an instruction for its kind (module, entry point, plain-language entry, overview) and a
   context read from the code, and a paragraph is written only when every name, option and version it cites exists in
   the code and it is in English; a rejected one is asked again once with the reason, then reported with its fix. A call stops after about
   40 s and says how many blocks are left. The prose can also be written by hand between the markers; regenerating keeps it, reports blocks whose module
   or entry point is gone, and never overwrites a file that Smart Tool did not write. Each anchor records the signature,
   body and docstring it was generated from: `action=docs check=true` lists anchors whose function changed any of the
   three or is gone, links to missing anchors and entry paragraphs written for older code of their feature (the
   `code="..."` stamp of the block covers the code of the entry point only, never the functions its flow reaches; delete it after
   rewriting the paragraph by hand). Each technical entry names the features it belongs to (`Feature: ...` or
   `Feature: none`) and each feature lists its functions, and validation checks that both sides agree. With the Claude
   Code hook installed, a Stop hook runs the end-of-turn step: the pages of the functions the turn changed are rewritten
   without a model, the stale paragraphs of their features are rewritten by the docs model, a public function no entry
   point reaches gets up to two "possible" features from the embeddings home (never confirmed by it), and the agent is
   asked once to check a docstring whose function body changed; a per-function registry
   (`~/.smart-tool/data/doc_registry.db`) keeps that work across crashes. `action=docs validate=true` checks every claim of `docs/scope` against the code and writes `docs/scope/validation.md`, `action=docs symbol=NAME` tells where a function is documented, and the documentation hook warns
   when an edit makes a documented entry out of date. The link runs both ways: the documents link to the entries, and
   each docstring ends with the `Technical doc:` line to its entry (the docstring stamp of an entry leaves that line
   out, so adding or fixing it never makes an entry out of date).
   The same run writes fifteen optional documents under `docs/scope/extras`, all from the graph and the git log: folder
   structure, docstring coverage per folder, module Mermaid, tests README, configuration read by the code, dependencies
   with the licenses of installed packages, decision index with an ADR template and the decision candidates found in the
   git log, a sequence per entry point, the entry points × tests matrix, hotspots (commits × lines), hidden change
   coupling (files that change together without an import), dead-code candidates, an onboarding tour of the entry
   points and a glossary of the words the code uses (which also feeds `simple.md`). Each is on by default; turn one
   off with `"docs_extras": {"modules": false}` in `config.json` (keys: `structure`, `coverage`, `modules`, `tests`,
   `configuration`, `dependencies`, `adr`, `flows`, `features_tests`, `hotspots`, `coupling`, `dead_code`, `tour`,
   `glossary`, `index`). The history pages say so on the page when the folder has no readable git history. `index`
   keeps a short index of the documentation between `smart-tool:index` markers in an existing `AGENTS.md` or
   `llms.txt`; it never creates the file and rewrites only the block. The `adr` page lists the decision records of
   every folder named `adr`, `adrs`, `decisions` or `architecture-decisions` at any depth (dependency, hidden and
   excluded folders are not walked).
   C# (`.cs`) and PowerShell (`.ps1`, `.psm1`) are read by the same graph, `docs generate`, `check`, `validate` and
   `entry_points` as the other languages, with no .NET or PowerShell installed; a process started by a literal name
   (`Process.Start`, `subprocess.run`, `pwsh -File`) links the caller to the script it runs.
   For C# and PowerShell, `risky_calls` also lists unsafe sinks (`Invoke-Expression` of a non-literal, inline `Add-Type`,
   built `Process.Start` commands, `BinaryFormatter` deserialization, SQL built by concatenation),
   `project_manage action=native_interop` lists the native-code surface (`DllImport`, `LibraryImport`, `ComImport`, CsWin32
   names, `Add-Type`) with its callers, and `action=dotnet_projects` reads `.sln` and `.csproj` files and shows the edges
   between projects, with the calls that cross a project without a `ProjectReference`. A call through an interface
   resolves to the implementation registered with `AddSingleton<I, Impl>` (and the scoped and transient forms) when there
   is exactly one, and `entry_points` lists the functions the framework starts (`BackgroundService.ExecuteAsync`,
   `ServiceBase.OnStart`, `Application.OnStartup`).
   Gosu (`.gs` classes, interfaces and enums, `.gsx` enhancements, `.gsp` programs, `.gst` templates) is read by the same
   graph without the Gosu compiler: classes, enhancements, functions, constructors and properties (`property get/set`
   and `var x : T as Name`) are symbols, and `graph` gives their callers, their calls and the tests that reach them. A
   call is resolved when its receiver's type is written in the code (parameter, field, `var x : T` or `new T()`, a
   declared result type), through `extends` and `implements`, and to an enhancement method of the receiver's type;
   overloads are told apart by argument count; untyped lambda parameters and Java library types stay unresolved.
   `affected_tests` knows Gosu tests (a class extending `TestClass`, `TestBase` or `TestCase`, `test*` functions, JUnit
   annotations) and builds the Maven or Gradle command like it does for Java. Complexity, `docs generate` and
   docstring checks do not read Gosu yet.
   The Gosu reader is checked on the real sources of Gosu 1.0, 1.8, 1.14, 1.17 and 1.18 (no unreadable file in any of
   them), including structures, annotations, delegates, nested and anonymous classes, enum constants, `reified`
   and generic enhancements. Types that only exist at compile time (typeloader types, Guidewire-generated entity
   classes) are external and stay unresolved, as does flow typing after `typeis`.
   Folders that hold the output of another tool stay searchable and are left out of the documentation with
   `project_manage action=scope docs_exclude=["poc/design/*-gerada/**", "poc/painel/ui/**"]` (globs relative to the
   project folder, `*` inside a name, `**` across folders, anchored to the project folder when they start with `./` or
   hold a `/` and matching at any depth when they are a single name; omitted keeps the saved list, `[]` clears it): generate, check,
   validate, `entry_points`, `action=docs` coverage and the `adr` page skip those files, and a malformed list, a `!` negation or an unclosed `[` fails loudly.

   **Impact of a change**: `project_manage action=pr_impact [base=main]` returns a Markdown report of the change set
   against `base` (default `HEAD`): the touched functions with their callers and the tests that reach them (the ones no
   test reaches are listed apart), the documentation anchors left out of date, the decision notes and commits that name
   a touched function (a single-word name counts only as a code reference), the files that usually change in the same
   commits and are missing from the diff, the notes the edit hook would have added to the whole diff (comments, copies,
   dependency advisories, credentials) and the tests to run with their commands. Advisory sections follow: the
   functions the diff adds or edits that copy code the project already has (`duplicates`), the README and `docs` lines
   that still name a function the diff removed or renamed or a file it deleted or moved, and the imports of the changed
   code files that no manifest declares with the dependencies of a changed manifest that no code imports (`Dependencies`,
   each with its confidence and reason); a section that cannot run says why. With `links=true` it also reads the external
   links the changed HTML and Markdown files add, at most 10 URLs, and lists the ones that look dead; that is the only
   part that uses the network, and it is off by default. Three more sections read the code of the diff against its base:
   the unsafe calls the diff adds (`Risky calls the diff adds`: file, line and kind of what `risky_calls` finds in the new
   text and not in the old, never the code of the line), the touched functions whose cyclomatic complexity is higher than
   at the base (`Complexity that grew`, with both numbers, counted by tokens like `complexity`) and, with `reach=true`,
   for each touched function, one shortest static call chain from an entry point of the project (`How it is reached`, the
   search of `call_path` from the functions `entry_points` lists, capped by `limit`; it says plainly when no static path
   was found, which does not prove none exists). `reach` is off by default because the chains build the documentation
   model (seconds, up to 25 s on the first use) and the pre-push hook calls this report; without it the report says in
   one line that `reach=true` adds them. Each appears only when it has something to say. Three more sections read the
   changed files at the base and now: the tests the diff adds that hold no assertion (`Tests the diff adds that assert
   nothing`, by the assertion forms `assertless` knows; a test already in the base text is not new), the tests the diff
   deletes (`Tests the diff deletes`, by name, a deleted test file included; a renamed test is listed too) and the
   environment variables the diff starts reading by a literal name that no README or `docs` file names (`Environment
   variables the diff starts reading that no doc names`, read like `undocumented_env`); a fourth lists the `TODO`, `FIXME`
   and `HACK` comments the diff adds (`Markers the diff adds (TODO, FIXME, HACK)`, read from comments only, so a marker
   that only moved is not new). It reads only. `project_manage action=pr_impact_comment pr=<number> base=<revision>` posts the same report as a comment on that
   pull request through the `gh` CLI, from the project folder, and returns the comment URL. It writes to GitHub with your
   own `gh` login, so it is off until you turn on "Impact report as a pull request comment" in the setup screen (Agent
   rules; `"pr_comment": "on"` in `config.json`); with it off, or with `gh` missing or not logged in, it refuses and
   posts nothing. A rerun edits the last Smart Tool comment (marked by a hidden HTML comment) instead of adding another,
   and the body shows no path of your machine.

   **Shape of the project**: `project_manage action=hotspots` ranks the code files by commits times lines (the
   riskiest to change), `dead_code` lists the functions no code calls and those only tests call (static call graph,
   candidates to read before deleting; each entry carries `name_mentions`, how many unresolved calls and import
   specifiers of other files still name the function, and the lists are not filtered by it), `import_cycles` lists the groups of files that import each other, and
   `comments` lists comments in the wrong place across the code files (commented-out code, history tags, loose docs,
   long inline blocks), for code written before the edit hook existed. `credentials` lists, per git-tracked text file
   (read from disk, so `.env` files and old commits count), the file and line of each credential shape and never the
   value; `links` lists the relative links in tracked HTML and Markdown files that point to a missing file, and the ones
   it could not decide (root-relative, template expressions, pages with a `<base>` element) as unchecked, not broken.
   Each takes `limit` and writes nothing.
   **Rename preview**: `project_manage action=rename_preview symbol=...` answers, before a function is renamed, with its
   definitions (file and lines), its callers with line (including calls the graph left unresolved under that name), the
   tests that reach it, the files importing its module, the `path::name` anchors of `docs/scope` that would go stale and
   the lines of the README and `docs` text that name it (`path::name`, `module.name`, the name in backticks, or a
   compound name; a plain word alone is not counted). A symbol that is not found fails with the closest names. Static
   analysis does not see strings or dynamic access, so search the old name as text too. Takes `limit`, writes nothing.
   **Release notes draft**: `project_manage action=release_notes` (optional `base`, default the latest tag; no tag and no
   `base` is an error) returns a Markdown section headed `## Draft since <base>` built without a model: the commit
   subjects since the base, the public functions the diff touches with their caller and test counts, the decision notes
   that name them and the documentation entries the diff leaves out of date, the same builders `pr_impact` uses. It
   writes no prose of its own, so the agent or the maintainer words the notes from it. Takes `limit`, writes nothing.
   **Release check**: `project_manage action=release_check` answers "can I tag?" as `{ready, checks: [{name, ok, detail}]}`:
   the `VERSION` of `version.py` against the top versioned heading of `CHANGELOG.md`, the README status line and
   `site/index.html` (the `<version> beta` card and the pinned install command), no text left under an `Unreleased`
   heading above the top version, a clean working tree (untracked files count) on `main` or `develop`, the tag
   `v<version>` still free and no entry of `docs/scope` out of date. A file it needs that is missing, or a git call that
   fails, is a check that is not ok with the reason, never a silent pass. The reply also lists the commit subjects since
   the latest tag (`limit`); the full notes are `release_notes`, which analyzes the diff and takes seconds. The reply also has `advisories`, in the shape of `checks`:
   committed credentials, stale documentation references (`doc_refs`), broken relative links and import cycles, local
   scans that never change `ready`. Changes and
   tags nothing.
   **Mutation check** (opt-in, run by hand before a release, not by the hooks): `python release/qa/mutation_check.py
   --venv <venv with cosmic-ray> --module credential_check.py --test test_credential_check` mutates a temporary copy of
   one pure module, runs its test file per mutant and prints mutants, killed, survived and score; it exits 1 below
   `--min-score` (default 100) and 2 when cosmic-ray is missing, and never installs anything.
   **Upgrade preview**: `project_manage action=upgrade_preview package=... to=...` says, before a dependency's manifest is
   edited, what bumping it changes: where the manifests declare it and the current version (the lockfile's when it
   satisfies the range), the OSV advisories of the current and the target version with those the target fixes or adds, the
   changelog or release notes of the target, and the tests that import the package or reach a file that does. `to` is
   optional; without it the notes are not read. The notes are read through the `web_fetch` path (the registry names the
   repository, its release pages are read), and only when the network use `web_fetch` needs is available; otherwise the
   rest is answered and the reason the notes were not read is in the answer. An OSV lookup that is unavailable is said, never
   shown as clean. It refuses a package no manifest declares, takes `limit` and edits nothing. A Python package is looked
   for under its own name, so one imported under another name (PyYAML as `yaml`) is not seen in the tests.
   **Move preview**: `project_manage action=move_preview path=... to=...` lists what moving a file or folder would break:
   the modules importing it (file, line, import), the Markdown and HTML links to it with their anchors (a link between two
   files that move together is not listed, a root-relative link is marked), the README and `docs` lines that write its
   path, the `docs/scope` anchors that name its functions and the tests that reach it (by import or by naming the path in
   a string). It refuses when `path` does not exist, `to` already exists, `to` is inside `path` or either leaves the
   project. Static analysis over git-tracked text: search the old path as text too. Takes `limit`, moves and writes nothing.
   **Delete preview**: `project_manage action=delete_preview path=...` lists what deleting a file would break, with the
   readers of the move preview: the modules importing it, the links to it and the README and `docs` lines that write its
   path, the `docs/scope` anchors and the tests that reach it. With `symbol=...` (a function, `Class.method` or class
   that `path` defines) it lists what deleting only that definition would leave behind: the call sites that would still
   name it (resolved calls, calls found by name, imports of the name, calls left in the same file, and the methods that
   go with a class) and the tests that reach it. It refuses a `path` that does not exist or is a folder and a `symbol`
   that `path` does not define. Static analysis: search the name as text too. Takes `limit`, deletes and writes nothing.
   **Whole-project reads**: `project_manage action=untested` lists the functions that no test reaches through static
   calls (up to 3 hops), the files with the most commits first, with the totals in `counts`; `risky_functions` ranks the
   functions by `score = (size + 1) * (fan_in + 1) * (commits + 1) * (2 when no test reaches it)`, each row keeping its
   `size` (end line minus start line), `fan_in` (distinct callers outside the test files), `commits` (of its file) and
   `tested`, with the formula in `rank_rule`. Both say when the git history could not be read (every file then counts 0
   commits), fail when the project has no code graph, take `limit` and write nothing.
   `action=ownership` shows, for each of the `limit` hotspot files, its authors by commits and by surviving lines
   (`git shortlog` and `git blame`) and flags the files where one author holds at least `threshold` of the lines (0.8
   by default); `action=complexity` ranks the functions by cyclomatic complexity counted from branch tokens (Python,
   JavaScript, TypeScript, Go, Java, C#, Gosu), those at or above `min_complexity` (default 10), as an approximation by tokens.
   Both take `limit`, read only and write nothing.
   `action=assertless` lists the test functions whose body holds no assertion (candidates: a test that asserts through a
   helper looks assertion-less), under `folder` if given; `action=todo_age` lists the TODO, FIXME and HACK markers in
   comments with the age of their line from `git blame`, oldest first, flagged past `older_than_days` (default 180).
   Both take `limit`, read only and write nothing.
   `action=orphan_modules` lists the Python and JavaScript/TypeScript source files that no code imports, no test imports
   or names in a string and no README, `docs` file, config or script names, and that are not an entry point
   (`package.json` entries, `__main__`, `__init__`, hook files, files that run themselves). They are candidates, like
   `dead_code`: a file loaded by config, hooks, console scripts or a package main can be a false positive.
   `action=undocumented_env` lists the environment variables the code reads with a literal name (`os.environ`,
   `os.getenv`, `process.env`, `getenv`) that no README or `docs` file names, each with the file and line of its first
   read and whether only tests read it. Both take `limit`, read only and write nothing.
   `action=stack_trace` reads a pasted Python, Node, Java or Go traceback (`text`) and lists, for each frame inside the
   project, the function whose lines hold the frame line, its direct callers with the line of the call and the tests
   that reach it; absolute paths lose the project folder, frames outside the project are counted and ignored, and Java
   frames are matched by package and file name. `action=call_path` (`symbol`, `target`, `max_hops`, 6 by default) finds
   the shortest static call chain from one function to another with the line of each call site, and says plainly when
   there is no static path (calls through dynamic dispatch are invisible) or when the cap cut the search.
   `action=symbol_history` (`symbol`) lists the commits that changed the function's own lines (`git log -L`) with date,
   author name and subject, including commits that never name it; the line ranges describe the working tree, so a file
   with uncommitted edits is refused. `stack_trace` and `symbol_history` take `limit`; all three read only and write
   nothing.
   `action=doc_refs` lists, per README and `docs` file, the paths, relative links and functions written in inline code
   (outside fenced blocks) that no longer exist, each with its line and why; a function name that appears nowhere in
   the code is stale, so a name invented as an example is listed too, and the generated `docs/scope` is left out.
   `action=agent_refs` does the same for the tracked `CLAUDE.md` and `AGENTS.md` files, at the root and in folders, with
   the paths of a nested file read from its own folder. `action=risky_calls` lists, with file and line and never the
   source, the unsafe calls that are almost never safe in the tracked Python, JavaScript and TypeScript files:
   `shell=True` or `os.system` on a command that is not a literal, `pickle.load(s)`, `yaml.load` without a safe loader, an
   HTTP call with `verify=False`, `eval` and `exec` on a non-literal and an `innerHTML` assignment of a non-literal; test
   folders are left out unless they are the only code, and a call that is unsafe through a variable or a wrapper is not
   seen. `action=env_unread` is the reverse of `undocumented_env`: the variables a README or `docs` file names (`export`,
   `set`, `$env:`, `process.env`, `os.environ`, `getenv`, or a snake-case name in inline code on a line that says
   environment) that no code or test reads with a literal name, each with the doc file and line and the first other file
   that holds the name. All three take `limit`, read only and write nothing.
   `action=stack_trace` with `history=true` also gives each frame that sits in a function `last_commit`, the latest commit
   that changed that function's own lines (the `symbol_history` answer, limited to one); a frame whose file has
   uncommitted edits, is not committed or has no git history carries the reason in `history_refused` and the rest of the
   answer is unchanged, and without `history` the answer is the same as before.
   `action=risky_reach` (`limit`, `max_hops`, 6 by default) takes the findings of `risky_calls` and gives, for each, the
   shortest static call chain from an entry point of `entry_points` to the function that holds the call, with the line of
   each call (the search of `call_path`); a finding with no chain says whether the search ran out of calls to follow or
   was cut by `max_hops`, and that a missing path is not proof that the call is safe, because calls through dynamic
   dispatch are invisible; a call outside every function says so. It reads only and writes nothing.
   `action=symbol_owner` (`symbol`, `limit`) lists the authors of a function by the lines inside its range that still
   stand at HEAD (`git blame -L`, names only, with each author's lines and whole-percent share, as `ownership` does per
   file); the range describes the working tree, so a file with uncommitted edits, a file git does not track and a folder
   with no git history are refused. It reads only and writes nothing.
   `action=cli_undocumented` (`limit`) reads the command lines the tracked Python files define with argparse (flags and
   subcommands, from the syntax tree) against the README and `docs` text and lists, with file and line, the ones no doc
   names (a flag counts when any of its names appears in the text; a subcommand only in inline code or a fenced line) and
   the flags and subcommands that a doc command line gives to one of those scripts (its path, or its module after `-m`)
   and that script does not define. Only argparse is seen; click and typer are not. It reads only and writes nothing.
   `action=config_unread` (`limit`) lists the top-level keys of the `DEFAULT_CONFIG` of the project's `config.py` that no
   README or `docs` file names, and the keys the docs name in a config context (a snake-case name in inline code on a
   line that names a config file that `config.py` reads, or `DEFAULT_CONFIG`, and the keys of a json block that follows
   such a line) that `DEFAULT_CONFIG` does not have, each with file and line; it fails when no `config.py` holds a
   `DEFAULT_CONFIG` dict. It reads only and writes nothing.
   `action=silent_handlers` (`limit`, `view_id`, `languages`) lists the Python `except:`, `except Exception:` and `except BaseException:`
   handlers whose body only passes, continues, returns None, holds `...` or a docstring, and the JavaScript and TypeScript
   `catch` blocks that are empty or hold only a comment, and the C# `catch` of every exception that is, each with file, line, kind and the enclosing function of the code
   graph; `languages` (`python`, `javascript`, `typescript`, `csharp`, `java`) reads only those files and is how the Java
   `catch` of `Exception` or `Throwable` that is empty or holds only a comment is listed (Java is not read without it); a handler that re-raises, logs, calls anything or assigns an error value is not listed. A file that does not
   parse is named in `unparsed`. It reads only and writes nothing.
   `action=routes` (`limit`, `languages`) lists the HTTP routes as method, path and handler with file and line: the Flask and FastAPI
   decorators the entry points recognise, Spring mapping annotations (the class path is the prefix) and Express-style
   `app.get('/x', handler)` calls and, in C#, ASP.NET Core attributes and `Map*` calls; `languages` (`python`, `java`, `csharp`, `javascript`, `typescript`, `go`) reads only
   those files and is how Go registrations (`http.HandleFunc`, gin and echo `r.GET`, chi `r.Get`) are listed (Go is not read without it); a path that is not a plain string literal is listed with a null path and the reason, never
   guessed. A prefix given when a router is registered is not applied. It reads only and writes nothing.
   `action=structural_search` (`pattern`, `language`, `limit`) finds code by its syntax shape in the tracked Python, JavaScript or TypeScript files: `$NAME` is one expression (a name used twice must match equal code, so `$A and $A()` finds `x and x()` and not `x and y()`) and `$$$NAME` any run of arguments or statements; Python is matched on its syntax tree and JavaScript and TypeScript on tokens (`$NAME` is one operand: a name, literal or bracketed group with its `.member`, `(call)` and `[index]` suffixes), so strings and comments never match; each match has file, line, enclosing function, the first line of the match and what each metavariable stood for, and it writes nothing;
   `action=dependency_docs` (`package`, optional `query`) names the pages that document a dependency at the version the manifests lock (the lockfile when it satisfies the range), `pinned` ones first (the registry's page of that version, its API documentation, the README at its tag) and the documentation link the package declares marked not pinned; with `query`, when the network use of `web_fetch` is available, it reads those pages and answers from them, and otherwise says why it did not; only the package name and version reach a registry; `license=true` also reads the license the registry declares for that version (npm, PyPI, crates.io), asking the same network use, and a package that declares none says so; a version range with no lockfile is shown as its lower bound and no page is `pinned`;
   `action=find_symbols` (`symbol`, `path`, `min_callers`, `limit`) finds functions, methods and classes of the code graph by part of a name (a glob when it has `*`, `?` or `[`), by file glob and by the fewest distinct functions that call them, most called first, with kind, file, lines and callers; it needs at least one filter; `body=true` also returns the text of each definition found (at most 120 lines each). It reads only and writes nothing.
   `action=blocking_in_async` (`limit`) lists the calls that block the event loop inside a Python `async def` (`time.sleep`,
   the `requests` verbs, `urllib.request.urlopen`, `subprocess.run`, `call`, `check_call` and `check_output`,
   `open(...).read()` and `input()`) with file, line and the async function; a callable handed to `asyncio.to_thread` or
   `run_in_executor`, a nested sync function and a lambda are not listed. It reads only and writes nothing.
   `action=web_sources` (`limit`) needs no project and reports the web search sources of the whole machine from the
   recent health log: per source the calls `ok`, `failed`, `rate_limited`, `captcha` and `paused` and the success rate
   (paused calls, which the quota held out, are not counted as misses), the keyless quota of Exa and Parallel (`used`,
   `cap`, `window`, `held_until`; `null` with your own key) and the busiest requesters (client and project folder, up to
   `limit` rows, 10 by default, with the total in `rows_total`). It reads only and writes nothing.
   `action=diagnostics` needs no project and writes one redacted JSON file for a bug report, `diagnostics-<time>.json` in
   the `diagnostics` folder of the Smart Tool data folder (`~/.smart-tool/data`), and returns its path. It holds the
   versions, the setup audit counts, the model failures and use, the web source health and quota and the last 200 lines
   of `daemon.log` and `browser-fetch.log`. API keys and tokens (the shapes of the credential check, bearer tokens,
   `key=value` secrets), the home path (shown as `~`), e-mail addresses and URLs are scrubbed, and search queries,
   project folders and requesters are never collected. Nothing is sent anywhere: read the file and attach it yourself.
   A part that cannot be read is named in the file and in the answer.
   `graph` with `symbol` and `format=mermaid` returns the callers and the calls of that function, the data `impact`
   answers with, as Mermaid flowchart text in `mermaid` (at most `limit` functions around the definition, the call line on
   each edge, the count left out in `counts.omitted`); `format` is `json` by default and the answer is then unchanged.
   `action=api_breaks` lists the public functions removed or given another signature since the latest tag, each with its
   callers outside the file that defined it (the same finding is an advisory row of `release_check` that never changes
   `ready`); it says so when the repository has no tag. `languages` (`python`, `javascript`, `typescript`, `csharp`, `java`, `go`) reads only the
   files of those languages and adds the exported functions of JavaScript and TypeScript files (`export function`,
   `export const f = (...) =>`, `export default function`) and the public and protected methods of the public types of C# files
   (overrides, internal and private members left out; a method made private counts as removed), the public and protected methods
   of the public types of Java files (overrides and package-private members left out; a method given other parameter types
   counts as removed, one given another return type as re-signed) and the exported functions of Go packages other than `main`
   (a parameter name alone is not a change) removed or re-signed since the tag, with their callers outside the file; an unknown value is refused, and without it the answer is unchanged.
   `projects` (`"all"`, or a list of project folders) adds `other_projects`: the calls by name in the other registered
   projects to the functions that broke, each project with the sites found or with the reason it could not be read (a
   project without an index is not indexed by this call); without it the answer has no `other_projects`. `action=entry_points` lists where execution starts, grouped by
   layer: `main` functions and `__main__` blocks, functions with a route annotation, the public functions of the highest
   declared layer (the roots of the call graph without layers) and the `main` and `bin` files of `package.json`, each
   function with the size of its flow and the stamp `docs/scope` records; it reads the model `docs generate=true` starts
   from and generates nothing. `action=signature_preview` (`path`, `symbol`, `params`) lists, before you change the
   parameters of a function, the call sites whose arguments cannot bind to the new list (Python by its binding rules, the
   other languages by a count that reports nothing when it is unsure; a call matched by name only says `resolved: false`).
   All three take `limit`, read only and write nothing.
   `action=unused_deps` lists the dependencies the manifests declare (`package.json`, `requirements*.txt`,
   `pyproject.toml`, `go.mod`) that no code imports and the packages the code imports that no manifest declares,
   matched folder by folder against the external imports of the code graph. Each finding has a `confidence` (`medium`
   or `low`, never certain) and a `reason`, since a tool or a config file can load a package by name and a package can
   be imported under another name; for Python the possible names are in `alias_candidates`. A manifest or folder it
   cannot judge is listed with its reason. `action=ext_links` is the opt-in link rot check of the external http(s) links of
   those docs: each distinct URL is read once, at most `limit` and never more than 100, through the guarded `web_fetch`
   download, and every one is `ok`, `dead` (HTTP 404 or 410) or `error` (another status or a failure, not proof the page
   is gone) with its status and the places that write it. It uses the network only when called. The other actions of
   this paragraph read the project only, take `limit` and write nothing.
   **Coverage of the diff and secrets in history**: `project_manage action=diff_coverage [base=main]` reads the coverage
   report your own last test run wrote (Cobertura `coverage.xml`, `lcov.info` or coverage.py JSON, in the project root or
   a common report folder; the newest one) and lists, per function, the lines changed since `base` (default `HEAD`,
   staged, unstaged and untracked files included) that no executed line covers, with the report's modified date against
   the `HEAD` commit time and a `stale` warning when the report is older. It never runs the tests, and says so plainly
   when no report is found. `action=history_secrets` is the opt-in, bounded scan of git history for credential shapes:
   it reads the diffs of the newest `commit_limit` commits (default 500) for at most `budget_seconds` (default 20) and
   lists the file, line, short commit hash and kind of each credential shape added or removed, never its value; a
   folder that is not a git repository gets a clear message. Both take `limit` and write nothing.
   **Tree review**: `project_manage action=review_tree` gives the working tree the review `commit_check` gives the staged
   change: the tracked files changed since `HEAD`, staged or not, read from disk, through the same notes. Untracked,
   deleted and binary files are left out, the first 50 files are reviewed and the rest is said, and a tree with no change
   answers `clean: true` with the sentence "The working tree is clean: nothing to review." It writes and blocks nothing;
   `commit_check` and the pre-commit hook are unchanged.
   **Commit check** (opt-in): `project_manage action=commit_check` reviews the staged change (`git diff --cached`, not the
   working tree) with the notes the edit hook gives a finished diff (credentials, commented-out code, missing docstrings,
   duplicates, dependency advisories, link and edit notes), so edits the agent hook never saw (an IDE, hand edits,
   another agent) are reviewed before they reach the commit. `action=commit_hook_install` writes a git `pre-commit` hook
   in the project that prints that review to stderr at every commit; it never blocks: the exit status is always 0, a
   daemon that is down is one line (`Smart Tool is not running, commit not reviewed`) and a check that fails is
   printed. The review also answers `tests_to_run` (the test files and commands for the staged change) and
   `untouched_by_tests` (the staged functions no test reaches), the two lines the push review gives a pushed range, and the
   hook prints them after the notes; without a code graph it says so. The hook finds the daemon through its run file, never through a port. The install refuses, naming what it
   found and changing nothing, when `core.hooksPath` is set, husky is used (a `.husky` folder or `husky` in
   `package.json`) or a `pre-commit` that is not Smart Tool's exists; an older hook of ours is backed up first.
   `action=commit_hook_uninstall` removes only that hook (identified by its marker line) and puts back a backed-up hook
   that is not ours. In a worktree or submodule the hook goes where `git rev-parse --git-path hooks` points.
   **Push review** (opt-in): both actions take `hook` (`pre-commit`, the default and unchanged, or `pre-push`). With
   `hook=pre-push` the hook reads the pushed ranges git writes to stdin and prints to stderr, at every push, the tests
   the pushed commits affect and a summary of `pr_impact` against the commit the remote holds (for a new branch, the
   commit before the first one no remote-tracking branch has); a range it cannot analyze (not the checked out commit, a
   remote commit it does not have, no commit to compare with) is said with its reason. It never blocks: the exit status
   is always 0, and a daemon that is down is one line naming the origin `smart-tool` and saying the service is not
   running. The command line ends with `--hook-origin=smart-tool` and the daemon is found through its run file on every
   call, with no port written anywhere. The install and the uninstall refuse and restore exactly as for `pre-commit`.
   `commit_hook_install hook=pre-push docs=true` also lists, at every push, the public functions of the pushed range that
   have no docstring or whose technical entry under `docs/scope` has no `Feature` line (or no entry); without `docs/scope`
   it says the Feature lines were not checked. When the project has a `CHANGELOG.md` and the range changes public functions
   without editing it, one more line names the functions and says so. The option is the `--docs` flag of the written command, so installing again
   without it writes the plain hook, which is byte for byte the one written without the option; it never blocks either.
   `commit_hook_install hook=pre-push links=true` adds the `--links` flag the same way: the summary then also reads the
   external links each pushed range adds, at most 10 URLs per range, over the network, and lists the ones that look
   dead (an `error` is not proof the page is gone); `links=true` is refused for `pre-commit`, and without it the hook
   makes no network call. The summary also carries the `duplicates`, documentation reference and `Dependencies`
   sections of `pr_impact`, advisory like the rest.

   **Layers on edit**: when the project has confirmed layers (`.smart-tool/layers.json`), an edit that adds a call from
   a lower layer to a function of a higher one is flagged to the agent; it never blocks. `layer_mode` in
   `config.json`: `warn` (default) or `off`, also on the setup screen.

   **Broken links on edit**: an edit of an HTML or Markdown file that adds or changes a relative link (`href`, `src`,
   a Markdown link target) to a file that does not exist is flagged to the agent, with the links it could not check
   (a path from the site root, a template expression, a `<base>` element); it never blocks. `link_mode` in
   `config.json`: `warn` (default) or `off`, also on the setup screen.

   **Unsafe calls on edit**: an edit that adds a Python, JavaScript or TypeScript line holding one of the shapes of
   `project_manage action=risky_calls` (`shell=True` or `os.system` on a command that is not a literal, `pickle.load`,
   `yaml.load` without a safe loader, `verify=False`, `eval` or `exec` on a non-literal, an `innerHTML` assignment of a
   non-literal) is flagged to the agent with the file, the line and the kind, never the code of the line. Lines that were
   already in the file are left alone, and a call that only moved is not new. It never blocks. `risky_mode` in
   `config.json`: `warn` (default) or `off`, also on the setup screen.

   **Leftovers on edit**: an edit that adds a line holding a git conflict marker (`<<<<<<<` and `>>>>>>>` at the start of
   a line, and `=======` only inside a block still open, since it is also the underline of a Markdown heading), a focused
   test (`it.only`, `describe.only`, `fdescribe`, `fit`), a skipped or disabled test (`xit`, `xdescribe`,
   `@pytest.mark.skip`, `@pytest.mark.xfail`, `@Disabled`, `t.Skip(`) or a debugger line (`debugger;`, `breakpoint()`,
   `import pdb`, `pdb.set_trace()`) is flagged to the agent with the file, the line and the kind, never the code of the
   line. The test and debugger shapes count only in the files of their language, comment lines are skipped, and lines that
   were already in the file are left alone. The same note comes with the review of a commit or a pull request
   (`pr_impact`, the commit review). It never blocks. `leftover_mode` in `config.json`: `warn` (default) or `off`, also
   on the setup screen.

   **Recorded decisions on edit**: for the first three functions an edit touches in a code file, the hook names up to two
   notes of the project (`docs/research`, the backlog, `CLAUDE.md`, `AGENTS.md`) that name the function, as `path:line` and
   the title, so the agent reads what was decided before undoing it. A single-word function name counts only when a note
   qualifies it as `module.name` or `Class.name`, a compound name as the bare identifier; the search reads files only (no
   network, no model, no git history, 300 ms per function), says when it fails or is cut, and never blocks.
   `decision_mode` in `config.json`: `warn` (default) or `off`, also on the setup screen. The measurement behind the rule is
   in `docs/research/2026-11-18-decision-notes-keyword-quality.md`.
   **Recorded decisions on read**: a native `Read` of a code file of a registered project names the same notes for the
   first three functions the file defines in the cached code graph, as context before the agent plans an edit. It is the
   same rule and the same limits (two notes each, files only, 300 ms per function), and it adds a latency budget: the
   graph is read only when it is already cached, so no analysis starts and nothing waits for one, and a project with
   nothing cached, a file that is not code, a file outside a project and a file no note names get no line at all. A range
   read (`offset`, `limit`) gets the note too. It follows `decision_mode` (`off` says nothing), is context only whatever
   `hook_mode` says, and never blocks the read. About 80 to 115 ms per read on this repository
   (`docs/research/2026-11-21-notas-de-decisao-na-leitura.md`).

   **Folder and layer in a search**: `smart_search folder="<path>"` (or a list) and `layer="<name>"` restrict the
   search to a folder of the project or to one of its confirmed layers, by their path globs. The filter runs before
   the ranking, so the results are the best inside the scope, not a cut of the global list.

   **Credential check on edit**: the lines an edit adds or changes in any file are checked for credential shapes that cannot be
   anything else (GitHub, Slack, Stripe live, Anthropic and npm tokens, Google API keys, AWS access key ids and secret key lines, a
   private-key header at the start of a line); the note names the file and line, never repeats the value and never blocks, and a
   line that says it is an example is skipped.

   **Import cycles and history on edit**: two more lines of the edit note, read only from what is already cached (the
   code graph analysis and the git history the daemon holds in memory), so the hook never waits for an analysis and never
   runs `git`; with nothing cached they say nothing. A Python import the edit adds at module level (an import inside a
   function is the usual way to break a cycle and is skipped) that names a project file with a way back to the edited
   file in the indexed import graph is flagged with the chain (`a.py -> b.py -> c.py -> a.py`). A code file in the ten
   riskiest by commits times lines (the `hotspots` ranking) with at least ten commits is named a hotspot, and a file
   outside the edit that usually changes in the same commits as an edited one (the `coupled_with` rule: hidden coupling
   without an import between them) is named as its partner. They add context only, never block, and follow the modes of
   the other edit notes (all of them `off` silences the review).

   **Dependency check on edit**: an edit of `package.json`, `requirements*.txt`, `pyproject.toml` (`project.dependencies` and `project.optional-dependencies`; Poetry tables are not read), `go.mod`, `Cargo.toml` (crates.io registry dependencies) or `pom.xml` (Maven, plain or property-resolved versions) that adds or changes a dependency lists the OSV advisory IDs of up to 5 of them (exact version, or the lower bound of `^`, `~`, `~=` and `>=`), answered from a 6 h disk cache or one 2.5 s batch call that sends only package names and versions; when OSV cannot answer, the reminder says the check was skipped and the edit goes on. `dependency_mode` in `config.json`: `warn` (default) or `off`.

   **Undeclared imports on edit**: an edit of a Python file that adds an import no manifest of its folder declares is
   flagged to the agent with the line, the manifest, a `confidence` and a `reason`, and `pr_impact` and `commit_check` give
   the same note for a finished diff. Only Python files are read, from the code graph when it is already cached, so
   nothing cached means nothing said; it follows `dependency_mode` and never blocks.

   **PDFs** inside a project are indexed as text with `[page N]` markers (20 MiB, 300 pages and 20 s per file; a scanned, password-protected or corrupt PDF is skipped with the reason), so `smart_search` returns the page that holds a passage. **Presentations and workbooks** (`.pptx`, `.xlsx`) are indexed the
   same way: text of each slide under `[slide N]` with the speaker notes under `[notes N]`, each sheet under `[sheet NAME]` with one
   tab-separated line per row (cached formula values; 100,000 rows or 1 MiB of text at most). A macro-enabled `.xlsm` is read
   like an `.xlsx` (its XML parts only, no macro runs). Older formats (`.ppt`, `.xls`, `.xlsb`, `.pptm`) are not read.

   **Block patterns waiting for you** are shown in one approval panel: 8 per page, the ones that would have blocked
   the most logged calls first, a filter over pattern, reason and example, and bulk accept or reject of the selected
   rows; each row opens to its reason and example.

   **Duplicate functions on edit** compares the functions an edit writes with the indexed code. **Warn** (default)
   tells the agent when a written function has the same body as an existing one (comments, spacing and docstrings
   ignored) or a near-identical one (only local names, strings and numbers changed), with the path and lines of the
   original to reuse; it never blocks. Editing a function in place, overloads, tests, generated files and small
   functions (under 5 lines or 50 tokens) are not checked. **Off** disables it.

   After editing, `project_manage` with `action=affected_tests` lists the tests to run: every test file that imports a
   changed file, directly or through other files (git diff against `base`, default `HEAD`, untracked files included),
   plus changed tests and tests using a pytest fixture whose `conftest.py` imports the changed code, ordered with the
   likeliest failures first, and the command to run them. Changed files are read from disk, so new files and imports
   count before the project is reindexed. `run_all` is true, with
   the reason, when a configuration or lockfile changed or a changed code file is outside the import graph. Go is read
   by package: a file that imports a package depends on every file of it, so a changed package selects the tests of every
   package that imports it (`go test ./pkg ...`); the Rust documentation and duplicate hooks stay silent.

   **Which folder is a project**: only the folder where the agent session started (or the Git repository that holds
   it). A drive root, a personal folder (home, Desktop, Documents), a system folder, application data, a hidden tool
   folder in the home folder, `bin`, `obj`, `node_modules` and a Java home are refused with the reason and nothing is
   indexed; a subfolder of a project or of a Git repository resolves to it; when the client sends its session folder, a folder the agent only navigated to is never registered (Copilot sends none, so only the folder rules apply).
   `project_manage action=junk` lists the registered projects that break these rules; with `confirm=true` it
   unregisters them and deletes their index files (never the project's own files) and writes a manifest in
   `junk-manifests`. The daemon applies the same test at start.

   `project_manage action=deps project_root="<project>"` lists the known OSV advisories of every dependency the manifests
   of the project declare (`package.json`, `requirements*.txt`, `pyproject.toml`, `go.mod`, `Cargo.toml`, `pom.xml`), not only the ones an edit changed; with `transitive=true` it reads the lockfiles (`package-lock.json`, `poetry.lock`, `uv.lock`, `Cargo.lock`, `go.sum`) and checks every package they pin, the transitive ones too, listing what it could not check (a `go.sum` can hold versions the build no longer selects);
   a `package.json` with a `package-lock.json` beside it is checked at the locked version when it satisfies the range. Only package
   names and versions leave the machine, in batches of 100 per ecosystem. The setup audit runs the same check for every
   registered project (a warning per manifest with advisories; the 6 h cache keeps it from asking OSV on every run).

   `smart_search mode=dossier history=true` also searches the messages of the commits that have a body, and
   `smart_search decision_notes=true` appends the decision notes of the project (research notes, backlog, CLAUDE.md,
   AGENTS.md and commit messages) to a search answer; both are off by default, and the first read of a repository's
   history can take longer than the dossier budget, which the answer then says.

   `project_manage` with `action=setup_audit` and a `project_root` (or `python setup_audit.py --project <folder>`)
   reports what Claude Code and Codex actually load for that folder (settings layers, enabled plugins of both,
   hooks, MCP servers, skills, CLAUDE.md and AGENTS.md) and where they collide: several hooks deciding on the same tool in
   parallel, hook scripts that do not exist or hide their errors, hooks calling an MCP server that is not configured,
   MCP servers that do not start or offer the same tools twice (a gateway re-exposing a server also registered
   directly), skills sharing a name or over the description budget, an AGENTS.md only Codex reads, broken `@imports`
   and a Codex instruction chain over 32 KiB. Each finding links the documentation it relies on; nothing is edited,
   env and header values never enter the report, and what could not be checked is listed as not verified. A second
   run shows what is new and what was resolved. The daemon also runs it on its own for every registered project,
   two minutes after it starts and then every 30 minutes (MCP servers shared by several projects are contacted once
   and their result reused for 6 hours; Run now always contacts them again), and the setup screen's **Setup audit**
   panel shows each project's last report: findings by severity, what is new, what was resolved, the tokens each MCP
   server's tools cost and what was not verified. It never raises a Windows notification: a project's problems are
   told to the agent working in it.

   The agent hears about it without asking for it. The first Smart Tool call of a session in a project
   (`smart_search`, `smart_scout` or `project_manage` with that `project_root`) carries, after its answer, a short
   note for the agent only: the project, its error and warning counts, the checks that found them and the call that
   shows each one with its fix (`project_manage action=setup_audit mode=last project_root="<project>"`), with the rule
   that a fix is applied only when you ask. It comes once per session and project (a subfolder counts as its project),
   a project with a clean report or no report adds nothing, and nothing is fixed on its own. `mode=last` returns the
   stored report for the folder (or the nearest audited parent) without auditing again, and fails with what to do
   when none is stored. Optionally, **Report at session start** on the Setup audit page (Claude Code or Codex) starts
   every new session with the update notices and the redirect proposals waiting for a decision: it previews the exact
   SessionStart entry, adds it to `~/.claude/settings.json` or `~/.codex/hooks.json` only after you confirm (backup
   first), and **Turn off** removes only that entry. In Codex the same step records the approval of the new
   definition in `~/.codex/config.toml`, as `/hooks` would, so no `/hooks` step is left; an entry Codex does not trust
   shows "Not approved in Codex", and **Update** records it. It is off by default. The hook script
   (`hooks/session_audit.py`) only asks the running service and prints nothing when the service is down.
4. **Embedder**: the embeddings home (casa-de-embeddings, the embedding service of this machine, found through
   `~/.casa-de-embeddings/run/daemon.json`) is the default; the gateway's `embedding_model` and `rerank_model` are used
   only when you choose **Gateway** here, never in place of a stopped home. With the home chosen, the service brings an
   installed one to the registry's version when it is older (the engine registry's kit checks the
   SHA-256 and the Ed25519 signature of the asset) and starts it at boot, and a machine without it installs it in the
   background at the first embedder use, not at boot, so until it answers searches are lexical and the warning says why;
   the Gateway choice never installs it. It looks again once a day and ten minutes after a
   failure; a home that already answers at the registry's version or newer is left alone, and when it cannot be brought
   up, searches stay lexical and the warning names the reason. The home's embedder is identified by the
   `model_sha256` and `dimension` of its `/info`; a home that answers without them is reported as an error, never
   replaced silently by lexical search. Rerank goes through the home's connector to the rerank host configured in it;
   without one, results keep the hybrid order and say so. Switching the embedder re-embeds each project in the
   background, one at a time: the old index keeps answering, the folder switches to the new index when it is complete,
   and the vectors of the old model are then deleted. While the home is not running, a folder indexed with another model
   keeps answering from that index and is not updated. A home on another address, or behind a key, is reached by
   setting `embeddings_home_url` (an http(s) URL) in `config.json`, which replaces the announce file's address for every
   call; with the environment variable `CASA_API_KEY` (or `CASA_API_KEY_FILE`, a file holding the key; the variable wins)
   every request to the home carries `Authorization: Bearer <key>`, read at each request and sent to no other host. An
   unreadable or empty key file, or a 401 or 403 answer, is reported as an error without the key.
5. **Web search providers** work without keys on their free public tiers; add your own key for more volume. Set your
   own contact (e-mail or URL) if you want public APIs such as Wikimedia to see it in the User-Agent. The same page lists
   who asked the recent searches (client and project folder, never the text of a search).
6. **Automatic updates** (Startup page): the switch the tray menu also has, with the installed version, the last npm check,
   the last update and a failed automatic try; no network call is made to draw it.

## Writing a model adapter

An adapter is a Python file in `~/.smart-tool/adapters/`. It appears in the setup screen next to the built-in one.

```python
import json
import urllib.request

NAME = "my_gateway"            # unique id
LABEL = "My gateway"           # shown in the setup screen
FIELDS = (                     # rendered as inputs; secret values are stored with DPAPI
    {"name": "url", "label": "Address", "required": True, "placeholder": "http://10.0.0.5"},
    {"name": "token", "label": "Token", "secret": True},
)


def request(options, route, body=None, timeout=15):
    """route is OpenAI-style: models, model/info, embeddings, chat/completions, rerank. body None means GET.
    Return (parsed JSON, response headers); let urllib.error.HTTPError propagate."""
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if options.get("token"):
        headers["Authorization"] = "Bearer " + options["token"]
    req = urllib.request.Request(f"{options['url']}/v1/{route}", data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.load(response), response.headers


def verify(options):
    """Raise RuntimeError with a reason a person can act on."""
    request(options, "models", timeout=10)
```

Embeddings and chat use the OpenAI request and response formats; rerank uses the Cohere/Jina format served by
LiteLLM (`{"model", "query", "documents", "top_n"}` returning `results[].index` and `relevance_score`). A file that
fails to load is listed in the setup screen with its error and does not affect the others.

## Data and privacy

- `redact=true` on `smart_search`, `smart_search_result`, `smart_scout`, `read_document`, `read_document_many`, `web_fetch`
  and `web_fetch_many` replaces credentials in the answer (provider tokens, AWS keys, private keys) with `<redacted: kind>`
  before it reaches the model; it is off by default.
- Indexed code stays on your machine. Chunks are sent to your model gateway to compute embeddings, and small excerpts
  go to its chat models (scope, profile, routing, web_fetch answers). Use a local gateway (Ollama, LiteLLM) to keep
  everything local.
- Web queries go to the search sources listed in `NOTICE`. Their free tiers are rate limited per IP address; respect
  each service's terms of use.
- Logs and metrics are written to `~/.smart-tool/data` and never leave the machine. That includes the model failure log
  (model, role, tool and the error text, up to 300 characters, which can carry the gateway's error body; never the request).

## Uninstall

```powershell
npx @allansantos-dev/smart-tool@0.9.101 uninstall [--target DIR] [--keep-data]
```

It asks nothing and opens no window. It stops the tray and the daemon, removes the logon task, the hook entries of Smart
Tool in `~/.claude/settings.json` and `~/.codex/hooks.json` (other hooks stay), the `smart-tool` MCP entry and the
`playwright` entry Smart Tool registered (one you registered yourself stays) in Claude Code and Codex, the program
folder (`%LOCALAPPDATA%\Programs\SmartTool`), the old copies beside it, and `~/.smart-tool` (settings, indexes, saved
keys; `--keep-data` keeps it). Your projects are never touched. The Camoucat browser cache in
`%LOCALAPPDATA%\camoufox` is left in place: other tools use it too. The exit code is 0 when everything is gone (or was
never there) and 1 when a step failed, with each failure named on stderr; running it again retries. Turning off "Start
automatically" in the setup screen also removes the two per-user registry keys of the notification buttons
(`HKCU\Software\Classes\smart-tool-action` and `HKCU\Software\Classes\AppUserModelId\SmartTool.Notifications`); the
uninstall removes them too, and they come back the next time a notification is shown.

## License

Apache License 2.0. See `LICENSE` and `NOTICE` for third-party components.

Page rendering is powered by [Moli](https://github.com/lexmount/moli) (Apache-2.0 / MIT), with [Crawl4AI](https://github.com/unclecode/crawl4ai) (Apache-2.0) as its fallback.
