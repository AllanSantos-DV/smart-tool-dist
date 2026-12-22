# Changelog

## 0.9.101 - beta

- A model that refuses function tools while the gateway applies its default `reasoning_effort` (HTTP 400, as `gpt-6-luna` does on `/v1/chat/completions`) is asked again with `reasoning_effort` set to `none`, and the model is remembered, so the scope phase of an index no longer stops at a bare `Gateway HTTP 400`.
- A failed gateway call now says why: the error carries the gateway's own message (one line, at most 300 characters, with tokens and user folders removed). A scope request the model refuses for any other reason (HTTP 400, 404, 413 or 422) no longer stops the index silently: the project status, the failed job and every keyword search made meanwhile ask the agent to set the scope through `project_manage action=scope`, with the refusal text, and the daemon log names the model.
- A blocked update host is no longer silent: when the tray's npm check keeps failing for 10 minutes (the grace for a network still coming up after boot) it writes one `tray.log` line each time the error changes, `update check: npm has not answered for 10 min: <error>`, and keeps retrying every 5 minutes; a check that answers clears it. Still no notification.
- `stack_trace` reads Go panic traces (`main.Serve(...)` or `main.(*Server).Serve(...)` followed by `\t/path/main.go:15 +0x1d`); `undocumented_env` reads C# `Environment.GetEnvironmentVariable("NAME")`; the code graph links the scripts a Java `new ProcessBuilder(...)` or `Runtime.getRuntime().exec(...)` and a Go `exec.Command(...)` start. Without such files every answer is the one given before.

## 0.9.100 - beta

- `project_manage action=api_breaks languages=["java"]` and `["go"]` list the public methods of public Java types and the exported Go functions that were removed or re-signed since the last tag, with their callers.
- `silent_handlers languages=["java"]` lists empty or comment-only `catch` blocks of `Exception` or `Throwable`; `routes languages=["go"]` lists the routes of net/http, gin, echo and chi.
- `deps transitive=true` reads `go.sum`. Without these parameters every answer is the one given before.

## 0.9.99 - beta

- The product page now serves `sitemap.xml` and `robots.txt` (both answered 404): the sitemap lists the page's canonical URL and `robots.txt` names it. Search engines read `robots.txt` only at a host root, so the sitemap is what they find when it is submitted (Search Console, Bing Webmaster) or linked. The Pages publish step refuses a site that lacks either file, whose sitemap is not valid XML listing the canonical URL, or whose `robots.txt` has no `Sitemap:` line for it.

## 0.9.98 - beta

- The daemon accepts a burst of connections at once: its listen backlog is 128 instead of 5, so 17 or more hooks launched together (ten background agents) no longer wait about 2 seconds for a retransmitted connection, and 40 simultaneous connections with the daemon busy all connect. Test: `tests/test_daemon_listen_backlog.py`.
- `pr_impact` lists the `TODO`, `FIXME` and `HACK` comments the diff adds under `Markers the diff adds (TODO, FIXME, HACK)` (data key `new_markers`), shown only when there is one and read from comments only; a Python file that does not tokenize, and a PowerShell file, are named under `Not checked`.
- `project_manage action=api_breaks languages=["csharp"]` reads the public and protected methods of the public types of C# files (overrides, internal and private members left out; a method made private counts as removed) and lists the ones removed or re-signed since the latest tag with their callers; without `csharp` in `languages` the answer is the one it was.
- `project_manage action=api_breaks projects="all"` (or a list of folders) adds `other_projects`: the calls by name, in the other registered projects, to the functions that were removed or re-signed; a project that cannot be read is named with the reason and is never indexed by the call; without `projects` the answer is unchanged.
- The pre-push review with `docs=true` also names the public functions a range changes when the project has a `CHANGELOG.md` and the range does not edit it; the hook installed without the option prints what it printed.

## 0.9.97 - beta

- The Smart Tool hook now behaves the same when a session reaches Smart Tool through the mcp-gateway: a call named `mcp__mcp-gateway__smart-tool__<tool>` is routed, logged and answered like `mcp__smart-tool__<tool>`, the subagent and permission checks accept the gateway names, the texts that send the model to a Smart Tool tool name both forms, and the hook entry the installer writes matches the four tools under both names.
- `pr_impact` has three more sections, each shown only when it has something to say and none changing an existing section or key. `Tests the diff adds that assert nothing` lists the tests of the changed test files that are new in the diff and hold no assertion (the assertion forms of `assertless`); `Tests the diff deletes` lists the tests the base text had and the text now lacks, a deleted test file included; `Environment variables the diff starts reading that no doc names` lists the variables the changed files read by a literal name now and not at the base that no README or `docs` file names (the reads of `undocumented_env`). The answer gains the `assertless_tests`, `deleted_tests` and `new_env_reads` keys. Tests: `tests/test_test_changes_sections.py`.
- `project_manage action=api_breaks languages=[...]` (`python`, `javascript`, `typescript`) reads only the files of those languages and adds the exported functions of JavaScript and TypeScript files (`export function`, `export const f = (...) =>`, `export default function`; `.js .jsx .mjs .cjs .ts .tsx .mts .cts`): removed (or no longer exported) and re-signed since the latest tag, with their callers outside the defining file, a destructured parameter counted and a changed body not; methods and functions that are not exported are left out. An unknown value is refused, and a file that cannot be parsed is named in `note`. Without `languages` the answer is unchanged.
- A browser refresh that ends camoucat's fetch with a failing exit the wrapper had not seen (for example the release-tag lookup failing with no network) is now recorded: with a browser build on disk the state is `degraded` with the log line and the persistent notice, with none it is `critical`. Before, the run exited 1 with no state file and no notice.
- `api_breaks languages=[...]` also reads `export { name }`, `export default name`, `module.exports = {...}`, `module.exports.name` and `exports.name`, and a return type holding `{` or `=>` no longer cuts the signature, so `Promise<{ ok: boolean }>` becoming `Promise<{ ok: string }>` is reported as re-signed; the JS analyzer runs once per changed file. It also reads `module.exports = name` and the methods of an exported object literal (`export const api = { g(h) {} }`, `module.exports = { g(h) {} }`), treats a name imported from another module and exported by list as a re-export named in the note instead of a removed function, and ignores an `export { name }` inside a comment. It also reads `export default { ... }`, an anonymous function assigned to `module.exports` or exported by default (named `default`) and the methods of an object exported later by name, and it follows `export { name } from` and `export * from` one level into the target file, naming in the note a target it cannot resolve.
- `pr_impact` test sections read every changed test file, not only the first `limit`; a test file that no longer compiles is named under "Not checked" instead of showing its tests as deleted, and a JavaScript or TypeScript test is identified by the title of its `it(...)` or `test(...)` call, so `async () =>` or a title on its own line no longer reads as a deleted test. The title is led by the `describe`, `suite` and `context` blocks around it (`.each`, `.only` and `.skip` included), so two tests with one title in different blocks are two, and the second test with one title in one block carries an occurrence index, so deleting it is reported. `pr_impact` reads every changed file, the test files first, for as long as `budget_seconds` allows, and says how many it left unread when the time runs out.
- The edit hook's leftover review also warns, in `.cs` files, about skipped tests (`[Fact(Skip = ...)]`, `[Theory(Skip = ...)]`, `[Ignore]`) and `Debugger.Break()`, still never blocking.
- `complexity` counts branches in C# (`.cs`) and Gosu (`.gs`, `.gsx`) from the code graph's own tokens (`if`, `for`, `foreach`, `while`, `case`, `catch`, `&&`, `||`, the `?:` operator, plus `and` and `or` in Gosu), without counting nullable types, `?.`, `??` or the Gosu elvis operator.
- `silent_handlers` reads C# files and lists a `catch`, `catch (Exception)` or `catch (System.Exception)` block that is empty or holds only a comment, with the enclosing function from the code graph.
- `routes` lists ASP.NET Core routes in C# files: `[HttpGet]`, `[HttpPost]`, `[HttpPut]`, `[HttpDelete]` and `[HttpPatch]` attributes under the class `[Route]` with its `[controller]` and `[action]` tokens, and minimal-API `MapGet`, `MapPost`, `MapPut`, `MapDelete` and `MapPatch` calls with a direct `MapGroup` prefix, keeping the literal path and a note when a group prefix cannot be resolved.
- `read_document_many` takes an optional `query`: each document returns only its most relevant pages, slides, sheets, parts or chapters, one block per document, and it fails loudly without an embedder.
- `project_manage action=save_research_note` writes a finished web research answer to `docs/research/YYYY-MM-DD-<slug>.md` in a registered project, each source line ending `(accessed YYYY-MM-DD)`, so `dossier` and decision notes read it, and it never overwrites an existing note.
- `smart_scout` takes an optional `projects` (`"all"` or a list of registered roots): one section per project, each answered by its own index, a project without an index skipped with the reason in its section.
- A second daemon for the same installation refuses to start, whatever its health check says, because the first one holds an operating-system instance lock; the refusal is logged and names the holder.
- On Windows the daemon runs in a kill-on-close job object, so the helpers it started end with it even when it is killed hard, while the update screen still outlives it.
- On Windows, at start the daemon ends the processes of its own installation whose parent no longer exists, matching by command line and install folder and logging each one. On other systems children are not bound to the daemon and are not reaped.
- Review fixes: `api_breaks languages=[...]` counts only the changed files of those languages against the cap on the files read, the instance-lock holder check accepts only a Python interpreter running `smart_tool_daemon.py` instead of any command line containing the name, a daemon that cannot open its instance lock logs the cause before it exits, and a saved research note carries a line under its title saying its text comes from web sources and is untrusted data, not instructions; further fixes: the holder check also recognizes a POSIX daemon whose interpreter or script path contains spaces (the process listing does not quote them), and `api_breaks languages=[...]` keeps only the changed code files before the cap, so changed test files of the asked language no longer crowd out the code files that are reviewed.

## 0.9.96 - beta

- Recommended models come from the Foundry route only. `ensure_recommended_models` fills the router, scope, scout, research and docs roles with the `foundry.gpt-6-luna` chat model (the Foundry route answers Claude models only on the Anthropic messages API, which the client does not speak; not yet measured on these roles) and no longer falls back to the Vertex, Azure, OpenAI or Bedrock route when the catalog has no Foundry model: the role stays empty and the setup screen says so. Embedding and rerank keep their choice, because the Foundry catalog has no embedding or rerank model. The defaults notice moves to version 3, so a user on other models is offered the Foundry one and can decline or revert. The `web_fetch` answer call sends `max_completion_tokens`, which GPT 6 models require, instead of `max_tokens`.

## 0.9.95 - beta

- Browser package renamed upstream. Camoufox is now Camoucat after a cease and desist from Mozilla, and the `camoufox` package became a stub, so the browser download of this version's installer stopped working with the build the project ships now (it carries `camoucat.exe`). The resident browser, the download step and the cache pruning now use `camoucat==0.5.12` and `camoucore==0.8.3`; the cache folder, the download rules (ranged resume, time limit, retries, a copy on disk used first, notices and the degraded or critical state) are unchanged. The launcher's anti-bot telemetry is on by default upstream; the resident browser launches with it off.
- Daemon memory. The code map of a project whose sources reach 1 MiB is built in a child process that exits afterwards, so the syntax trees no longer stay committed in the daemon: final idle commit 417 MB to 152 MB and peak 546 MB to 215 MB on this repository.
- The agent's browser server (Playwright MCP) is stopped when a session leaves it idle. The daemon's bridge, which starts the one shared server on the first tool call, now stops it after `browser_idle_minutes` (default 15, in `config.json`; 0 turns it off) without a request and with none running, and starts it again on the next call. The server's own state, such as open pages, is lost at the stop. A session that had used the browser held about 330 MB of commit (the Node server and the browser it started); the bridge holds none of it. The setting is read each time the server starts.
- Redirect proposals are the owner's alone. No `project_manage` action decides them any more (`redirect_decide` is gone; `redirect_proposals` still lists them, read-only), so an unrelated session cannot decide them even by passing `confirm`; they are decided on the setup screen, whose page token no agent call carries.
- `project_manage action=structural_search` (`pattern`, `language`, `limit`) finds code by its syntax shape: `$NAME` is one expression, a name used twice must match equal code (`$A and $A()`), `$$$NAME` is any run of arguments or statements. Python is matched on its syntax tree, JavaScript and TypeScript on tokens, so strings and comments never match. It reads only.
- `project_manage action=dependency_docs` (`package`, optional `query`) names the pages that document a dependency at the version the manifests lock (the lockfile when it satisfies the range): the registry's page of that version, its API documentation and the README at its tag, marked `pinned`, then the documentation link the package declares, marked not pinned. With `query`, and when the network use of `web_fetch` is available, it reads them and answers from them; otherwise it says why it did not. Only the package name and the version reach a registry.
- Optional persistent login for the shared browser server: `"browser_persistent_login": true` in `config.json` (default false) keeps its profile in `playwright-profile` of the data folder, so a login made in one session is still there for the next sessions and after the server restarts, instead of an in-memory profile. Every session of the shared server then shares those cookies. Read each time the server starts.
- `project_manage action=deps transitive=true` checks every package a lockfile pins (`package-lock.json`, `poetry.lock`, `uv.lock`, `Cargo.lock`) against OSV, the transitive ones the manifests never name; a lockfile or name it cannot read is listed as unverified.
- `project_manage action=find_symbols body=true` returns the text of each definition found (at most 120 lines), so one call replaces the range and a second read.
- `project_manage action=dependency_docs license=true` also reports the license the registry declares for the locked version (npm, PyPI, crates.io); a version range with no lockfile is shown as its lower bound and no page is marked `pinned`.
- `project_manage action=layers format=mermaid` adds a flowchart of the layers and the calls between them, `up` calls marked against the declared order.
- `redact=true` on `smart_search`, `smart_search_result`, `smart_scout`, `read_document`, `read_document_many`, `web_fetch` and `web_fetch_many` replaces credentials in the answer (provider tokens, AWS keys, private keys whole) with `<redacted: kind>`; off by default, and an answer that is not text fails instead of going out unredacted.
- Fixes found in review: `structural_search` takes keyword arguments in a `$$$NAME` run and `?.` chains in an operand; a camoucat fetch that ends with an exit after a failed refresh keeps the browser on disk as degraded; the presentation narration is regenerated with the Vox default voice and the voice gate covers it.
- Small fixes: a non-finite `browser_idle_minutes` is refused, the web runtime check names why its browser probe could not run, and a refused request whose client stops sending is given up on after 5 seconds.

## 0.9.94 - beta

- Gosu in the graph. `.gs`, `.gsx`, `.gst` and `.gsp` files are read without the Gosu compiler: classes, interfaces, enums, enhancements, programs and templates, their functions, constructors and properties (`property get/set` and `var x : T as Name`), `uses` statements (explicit, wildcard, static) and calls resolved through written receiver types, `extends`/`implements`, enhancement methods and argument-count overloads. `project_manage action=graph` gives callers, calls and the tests that reach a symbol; `affected_tests` selects Gosu tests (`TestClass`/`TestBase`/`TestCase` subclasses, `test*` functions, JUnit annotations) and builds the Maven or Gradle command like for Java. Graph cache version 8. The reader is tested on the real sources of Gosu v1.0, v1.8, v1.14.30, v1.17.13 and v1.18.15 (1,746 to 2,908 files each, no diagnostics), and on fixtures for structures, annotations, delegates, nested and anonymous classes, enums, feature literals, blocks, `reified` and generic enhancements. Not read: Gosu typeloader types and Guidewire-generated entity classes (external), flow typing after `typeis`, `$name` interpolation without braces. Projects without Gosu files are unchanged.

- `project_manage action=find_symbols` finds graph symbols by part of a name or glob, by file glob and by the fewest callers, most called first, without a chain of greps; it reads only and writes nothing.

## 0.9.93 - beta

- `pr_impact` time limit. `report` takes `budget_seconds` (default 45, also a `project_manage` argument): a check that has not started when the time runs out is skipped and listed under "Left out by the time limit" and in `cut`; a function whose callers were not read shows "not read" instead of "new: nothing calls it yet".
- Junk projects. A registered row that was never a project, and that the daily cleanup has not removed yet, now refuses the scope, storage and analysis actions by project id and says to remove it with `project_manage action=junk`.
- Contributing: the tests run in a virtual environment with `requirements.txt` installed, since the PDF reader runs `python -I` and ignores user-site packages.

## 0.9.92 - beta

- C# methods with a nullable return type. `internal static string? Normalizar(...)`, `DateTime? Vencimento(...)` and `JsonObject? UltimaLinha(...)` are symbols again, with their callers, dead-code status, tests and docs/scope entries: a `?` before a name is a nullable type unless a `:` closes a conditional expression on the same statement.
- C# declarations with an attribute start at the declaration line, not at the `[Attribute]` line, so `[STAThread]` over `Main` and `[GeneratedRegex]` over `private static partial Regex X();` pass the line-number validation of docs/scope. The `///` documentation above the attribute still belongs to the method.
- Entry prose stamp. The `code="..."` stamp of an entry's paragraph in `functional.md` and `simple.md` covers the code of the entry point only; the functions its flow reaches are left out, so a new analyzer version that resolves more calls no longer reports paragraphs of unchanged code as written for other code. Paragraphs stamped by 0.9.91 and older whose flow reached other functions are reported once; regenerate them (or delete their `code=` stamp after review).
- C# executables in docs/scope. When a project has no public or protected C# declaration, internal ones count as the public surface of the technical pages, so a folder of `internal static` classes gets its entries and its row in the technical README table.
- Uncommitted files outside the index scope. A file changed in the working tree inside a folder the index excludes no longer enters the code graph (and so docs/scope, `docs generate` while the index is being updated, and the other graph answers) through the working-tree overlay.

## 0.9.91 - beta

- Browser download notices. The failure, degraded and completion notices of the Camoufox download stay on screen until dismissed; a download with no usable browser is state `critical` (setup audit finding `browser_fetch_critical`, replacing `browser_fetch_failed`), one that keeps the browser on disk is `degraded`. A download attempt gives up after 60 seconds and at most three retries follow the first try. `SMART_TOOL_BROWSER_OFFLINE=1` skips the network and uses the copy on disk. `0`, `false` and an empty value leave offline mode off; any other value stops with an error.
- Invalid offline value. A `SMART_TOOL_BROWSER_OFFLINE` value other than `1`, `0`, `false` or empty also writes the `critical` state and the log line and shows the persistent notice, naming the variable and the accepted values, before it exits with an error.
- C# and PowerShell in the graph. `.cs` files are read without a .NET toolchain (namespaces, partial and static types, methods, constructors, properties, local functions, `using` as import, `///` XML documentation as docstring, static and extension-method calls); `.ps1` and `.psm1` files give their functions, the script's `param(...)` as signature, calls to functions and to other scripts and the top `<# #>` block as docstring. `graph symbol=`, `smart_search` symbols, `docs generate` technical pages, `check`, `validate` and `entry_points` (`Main`, top-level statements, a script, and a string `switch`/`case` that picks what runs) cover both. Tests: `tests/test_code_graph_csharp.py`, `tests/test_code_graph_powershell.py`, `tests/test_csharp_workflow.py`.
- C# and PowerShell, sister functions. `risky_calls` (and `risky_reach`, `pr_impact`, the edit hook) also list high-confidence unsafe calls of `.cs`, `.ps1` and `.psm1` files: `Invoke-Expression` of a non-literal, inline `Add-Type`, commands built from interpolated strings, `Process.Start` and `ProcessStartInfo` fed by built strings, `BinaryFormatter`-style deserialization, `Assembly.Load` of a non-literal and SQL text built by concatenation; a file whose lexer does not reach the end is listed under `unparsed`. `project_manage action=native_interop` lists `DllImport`, `LibraryImport`, `ComImport`, CsWin32 `NativeMethods.txt` names and `Add-Type` inline C# with their callers. `action=dotnet_projects` reads `.sln`, `.slnx` and `.csproj` files and draws the edges between projects from the code graph, flagging calls across projects without a `ProjectReference` and references nothing uses (`symbol=` adds the projects whose files call it). The C# graph resolves a call through an interface to its implementation when exactly one is registered (`AddSingleton<I, Impl>` and the scoped, transient and `Try` forms; edges of kind `registration`, facts under `registrations`), and `entry_points` lists the functions the framework invokes (`BackgroundService.ExecuteAsync`, `ServiceBase.OnStart`, `Application.OnStartup`, `Form.OnLoad`, hosted-service methods) as kind `host`, also as features in `docs/scope`. Tests: `tests/test_risky_dotnet.py`, `tests/test_native_interop.py`, `tests/test_dotnet_projects.py`, `tests/test_csharp_registrations.py`, `tests/test_csharp_graph_extras.py`, `tests/test_dotnet_actions.py`.
- Cross-language edges. A process started by a literal name (`Process.Start`, `ProcessStartInfo` in C#, `subprocess.*` and `os.system` in Python, `child_process` in JavaScript, `pwsh -File`) links the caller to the script or program it runs; a name built at run time stays unseen.
- Documentation links. Every link that names a section carries the heading text of its target, which removes the generated-page failures of the validation check `Every link that names a section carries the name of its heading`. Test: `tests/test_doc_labels.py`.
- Prose survives comment edits. The stamp that marks a written paragraph as stale ignores comments, docstrings and layout and still changes with the signature or the code, so regenerating after a comment-only edit keeps the prose; stamps of `docs/scope` pages written by earlier versions read as stale once, because the body stamp now ignores comments, docstrings and layout, and regenerating restamps them. Tests: `tests/test_code_normalize.py`, `tests/test_doc_scope.py`.
- Docs-only exclusion. `project_manage action=scope` takes `docs_exclude`, a list of globs (`*` inside a name, `**` across folders; anchored to the project folder when they start with `./` or hold a `/`, any depth for a single name) for files that stay indexed and searchable but are left out of `docs generate`, `check`, `validate`, `entry_points`, the `docs` coverage list and the `adr` page; a malformed list, a `!` negation or an unclosed `[` fails loudly. The `adr` page now finds decision records in any folder named `adr`, `adrs`, `decisions` or `architecture-decisions` (dependency, hidden and excluded folders are skipped), not only under `docs`. Tests: `tests/test_docs_exclude.py`, `tests/test_doc_extras.py`.
- `project_manage action=silent_handlers` (`limit`, `view_id`) lists the Python `except:`, `except Exception:` and `except BaseException:` handlers whose body is only `pass`, `continue`, `return None`, `...` or a docstring, and the JavaScript and TypeScript `catch` blocks that are empty or hold only a comment (a comment does not handle the error, so it is listed although ESLint's `no-empty` accepts it), each with file, line, kind and the enclosing function of the code graph. A handler that re-raises, logs, calls anything or assigns or returns an error value is not listed. Python is read from its syntax tree and JavaScript from the new `script_tokens` (the scanner of `code_normalize` with the position of each token), so strings and comments never match, and a file that cannot be read is named in `unparsed`. Test and vendored files are left out as in `risky_calls`, whose file selection is now `risky_calls.tracked_code`. Tests: `tests/test_silent_handlers.py`, `tests/test_script_tokens.py`.
- `project_manage action=routes` (`limit`) lists the HTTP routes of the project as method, path and handler with file and line: Flask and FastAPI decorators on `app`, `bp`, `blueprint` and `router` (the route annotations `entry_points` already recognises), Spring `*Mapping` annotations with the path of the class as prefix, and Express-style `app.get('/x', handler)` and `router.post(...)` calls in JavaScript and TypeScript. A path or method that is not a plain literal is listed with null and the reason, never guessed; a prefix given when a router is registered is not applied. It writes nothing. Tests: `tests/test_routes.py`.
- `project_manage action=blocking_in_async` (`limit`) lists the calls that block the event loop inside a Python `async def` (`time.sleep`, the `requests` verbs, `urllib.request.urlopen`, `subprocess.run`, `call`, `check_call` and `check_output`, `open(...).read()` and `input()`) with file, line and the async function, read from the syntax tree with the name resolution of `risky_calls`. A callable handed to `asyncio.to_thread` or `run_in_executor`, a nested sync function and a lambda are not listed. It writes nothing. Tests: `tests/test_blocking_in_async.py`.

## 0.9.90 - beta

- Leftovers on edit. The edit hook warns about conflict markers, focused or skipped tests and debugger lines in the lines an edit adds (file, line and kind, never the code); `leftover_mode` is `warn` (default) or `off`, never blocks.
- `smart_search` takes `projects` (`all` or a list of roots): one labelled section per project, each ranked in its own index; a project without an index, with an index of another embedding model or not registered is skipped with the reason, and results of two models are never mixed.
- `project_manage action=diagnostics` writes one scrubbed JSON bundle (versions, audit counts, model and web health, usage, log tails) to the data folder's `diagnostics`; credentials, home paths, URLs, e-mails, queries and project folders are left out.
- `read_document` takes `query`: only the 3 most similar pages, slides or sheets come back, labelled and in order; without an embedder it fails loudly.
- `web_fetch` says what changed since the previous read of a refreshed page (`changed since <date> (+A -R lines)` or `unchanged`, at most 20 changed lines).
- Untrusted content notice. `web_fetch` and `read_document` add one warning line when the text matches a prompt-injection pattern; the text itself is never altered.
- `web_search` result URLs end with `# (accessed YYYY-MM-DD)`, a YAML comment, so the URL value stays intact.
- Documentation chain on by default. The docstring of every public function ends with `Technical doc: <page>#<anchor>`;
  the edit hook asks for the line when it is missing or stale (`require` denies, `remind` warns). `SMART_TOOL_DOCS=off`
  turns the edit hook and the end-of-turn documentation step off, over `config.json`; any other value fails loudly.
- Dependencies without known advisories. `pypdf` 6.20.0 -> 6.21.4 (16 advisories fixed) and `@angular/compiler`
  20.3.0 -> 20.3.35 (7 fixed); the transitive `lodash`, `lodash-es` and `zod` of the Java parser and open-websearch
  are held at fixed versions by `overrides` in `web_adapters/node/package.json`, and `npm audit` reports 0
  vulnerabilities for the Node adapters.
- A web source that keeps failing is skipped for a while. After 5 plain failures in a row (a pause does not count; a
  success, a rate limit or a captcha ends the streak) the source stays out of the next searches for 10 minutes, then it
  is tried again: one more failure starts another window, one success clears it. The skip is read from the same health
  log as everything else, so there is nothing to reset. It is never applied to every source at once (when all of them
  fail, all run), and a source that answered with nothing, such as Wikipedia without an article, counts as healthy. The
  result's warnings and the daemon log name it, for example `duckduckgo (skipped: failed 5 times in a row, tried again
  in 7 min)`.
- The Camoufox browser download shows what it does. Its start, progress, completion and failure are lines in
  `~/.smart-tool/data/browser-fetch.log` (each with the reason and the next step), Windows notifications announce the
  start, the completion and a failure, and the last state is kept in `browser-fetch.json`. A download has a hard time
  limit of 45 minutes on top of its bounded retries. When a refresh fails and a browser build is already on disk, that
  build is kept and the update goes on (state "degraded", reported in the setup audit as `browser_fetch_degraded`); a
  release lookup that fails (the library prints it and goes on) counts as a failed refresh too; with
  no build on disk the step fails (`browser_fetch_failed`, an error finding with the step to take). The resident browser
  no longer starts a 1.3 GB download of its own when the build is missing: it stops with the step to take.
- Web reads and searches survive a block by browser identity. A refusal that keys on the client (HTTP 202 anomaly
  challenge, 403, 429, or a challenge page served with 200) is retried, inside the same call, with up to two other
  identities from a pool of six browsers (`web_adapters/identities.json`: User-Agent plus the headers that browser sends
  with it, such as `sec-ch-ua` for Chromium and none for Firefox); only when all are refused does the call fail, with
  the reason, and the next source takes over. It covers the DuckDuckGo adapter (now the form POST a browser sends, which
  the challenge accepts where the GET was refused), the ddgs library adapter (a fresh client gets another TLS, HTTP/2 and
  header profile), the keyless calls of the API providers on a 403, and `web_fetch` on a 403 or 429. A 403 with your own
  key is still a rejected key and is not rotated. Wikimedia hosts (`wikipedia.org`, `wikimedia.org`, `mediawiki.org`...)
  get the descriptive agent their policy asks for (`SmartTool/x.y.z (local MCP search tool; <your contact or the project
  address>)`) and are never rotated, since they treat a browser agent used by a bot as malicious. Each block and each
  recovery writes one line (`provider`, `identity`, `reason`, `outcome`) to `web-identity.log` in the data folder; nothing
  is sent anywhere, and `project_manage action=web_sources` adds `identity_blocks` (per provider: blocks and recoveries per
  identity, and how often all were refused). Rotation cannot help when the address itself is blocked. Tests:
  `tests/test_web_identity.py`.
- `project_manage action=web_sources` (`limit`) reports the web search sources of the whole machine, without a project:
  per source the calls ok, failed, rate_limited, captcha and paused from the recent health log with the success rate
  (paused calls are not misses), the keyless quota of Exa and Parallel, and the busiest requesters. It writes nothing.
- The web search page of the setup screen shows `Quota: N of M calls used today` (or `this hour`, with `held until HH:MM`
  when the source is held out) on the Exa and Parallel rows while they run keyless.
- `web_search` says when a source drops. When a source fails, is paused or misses the time budget, the `warnings` of the
  answer and the daemon log carry one line, `Degraded web sources: exa (quota used up until 2026-11-27 00:00), ...; 7 of
  9 sources answered.`, and the call is marked degraded; a source that answered in either language is not listed. Before,
  the error was dropped whenever other sources answered. A search where every source fails still fails loud with each
  reason.
- Free quotas are remembered and paced (`web_search_quota.py`, `web-search-quota.json` in the data folder, kept across
  restarts). Exa (150 calls a day without a key, 2 per bilingual search) and Parallel (about 60 an hour) are counted from
  their published caps: the last 20% runs on alternate calls and the cap holds the source out until the local midnight (Exa)
  or the next hour (Parallel). Three provider rate limits in one window also hold it until the window ends, where the
  circuit used to reopen every minute. A key of your own is never counted: its limit is your account's.
- Wikipedia is launched only for a query that reads as a topic name (up to six words, no digits, code characters,
  time-bound or how-to words); it failed 238 of 240 calls before.
- New fallbacks, tried after Tavily and Firecrawl when coverage is still short: Yandex through the ddgs library, and
  Marginalia (shared public key, often rate limited; its results are CC-BY-NC-SA 4.0, non-commercial). Brave, Mojeek and
  your own SearXNG instance are supported when you give their key or address in the setup screen (Brave: US$ 5 of credit
  a month and a card; Mojeek: paid; SearXNG: its settings must allow `format=json`); without it they are not asked.
  Bing scraping stays out. Tests: `tests/test_web_reserve.py`.
- The notice also warns before a source drops: `Free quota running low: exa 130 of 150 calls used today.` when a counted
  source answers inside the last 20% of its free quota. A source that answers with nothing is not listed as dropped. A
  quota store that cannot be read is set aside as `web-search-quota.json.damaged` with a line on stderr and counting
  restarts, instead of taking Exa and Parallel down; a malformed SearXNG address is redacted from errors.
- The web search page of the setup screen has a `Test all sources` button (`POST /setup/web-search/probe`) that runs one
  real search per source, one at a time, and shows `ok` with the result count and time, `rate_limited`, `key_rejected`,
  `needs_key` or `failed` per source. Brave, Mojeek and SearXNG without your key are not called, and Exa and Parallel
  without your key are skipped, so the probe never spends their counted free quota. Before, a key was tested only when saved.
- A Claude Code `settings.json` that still holds the old `http` hook entries of Smart Tool (a literal port in the URL,
  which end in "connection refused" once the daemon runs elsewhere or is down) is migrated when the daemon starts, which
  the installer's restart also triggers: each such entry becomes the command of the same route, signed
  `--hook-origin=smart-tool`, that reads the daemon address from the run file on every call. A backup is kept, matchers
  and other tools' hooks stay as they are, and a profile without old entries is not touched. The setup screen no longer
  assumes a port when the run file is missing (it says the daemon is not running), and the launcher and the tray no
  longer carry a default port.

## 0.9.89 - beta

- The setup audit runs the `headersHelper` command of an HTTP MCP entry (Claude Code's way to deliver a token) with a 10 s timeout and merges the headers it prints over the static ones, so the audit no longer calls a server such as the mcp-gateway without its token. A helper that fails, times out or prints something other than a JSON object of headers is reported as `token helper failed` (time, start, exit code or output shape; never the output) and no request goes out without a token. A refused sign-in (401/403) or a failed helper is kept for 15 minutes in the periodic audit instead of being asked again every round; a changed entry or a manual audit asks at once. The token never appears in a report.

## 0.9.88 - beta

- `project_manage action=cli_undocumented` (`limit`) reads the argparse command lines of the tracked Python files
  (`doc_cli.definitions`; test and vendored folders left out) against the README and `docs` text `undocumented_env`
  reads, and lists with file and line the flags and subcommands no doc names (a flag counts when any of its names appears
  in the text, a subcommand only in inline code or a fenced line) and the flags and subcommands a doc command line gives
  to one of those scripts (its path, or its module after `-m`, up to a pipe, `&&`, `;` or a shell comment) and that
  script does not define; a flag of another program, `-h` and `--help` are left alone. It says that only argparse is
  seen (click and typer are not), totals in `counts` and writes nothing. `undocumented_env` gains `doc_texts` and
  `words_of`, the doc reading it shared only by name before. Tests: `tests/test_cli_undocumented.py`.
- `project_manage action=config_unread` (`limit`, `view_id`) lists the top-level keys of the `DEFAULT_CONFIG` dict of the
  project's `config.py` that no README or `docs` text names as a whole word, and the keys the docs name in a config
  context (a snake-case name in inline code on a line that names a config file the `config.py` reads, found by the scan
  of the Configuration page, now `doc_extras.config_reads`, or `DEFAULT_CONFIG`, and the top-level keys of a json block
  that follows such a line) that `DEFAULT_CONFIG` does not have, each with file and line. A project with no
  `DEFAULT_CONFIG` dict fails naming it. It writes nothing. Tests: `tests/test_config_unread.py`.
- `project_manage action=graph` takes `format` (`json`, the default and the unchanged answer, or `mermaid`): with
  `symbol`, `format=mermaid` returns the callers and the calls `impact` answers with as Mermaid flowchart text, drawn by
  `doc_extras.flowchart` (the writer of the Modules page, now shared), at most `limit` functions around the definition
  with callers and calls taking turns, the call line on each edge and the number left out in `counts.omitted`. It needs
  `symbol` and cannot be combined with `brief`. Tests: `tests/test_graph_mermaid.py`.
- `risky_mode` in `config.json` (`warn`, default, or `off`, on the Agent rules page of the setup screen): the edit hook
  names the unsafe calls an edit adds (the shapes `risky_calls` lists) with file, line and kind, only for lines the edit
  adds (a call that only moved, or one already there, is not new), never the code of the line, as context that never
  blocks. `pr_impact` leaves them out of its edit-checks note because it has a section for them. Tests:
  `tests/test_risky_added.py`.
- `pr_impact` has a `Risky calls the diff adds` section: the unsafe calls the current text has and the text at the base
  did not (file, line and kind, never the code), and `risky_calls`, `complexity_growth` and `reached` keys in the answer.
  The section appears only with findings, or to say a file could not be read. Tests: `tests/test_pr_impact.py`.
- `pr_impact` has a `Complexity that grew` section: the touched functions whose cyclomatic count (`complexity`) is higher
  than at the base, with both numbers; a function new in the diff has nothing to compare and is left out. Appears only
  with findings. Tests: `tests/test_pr_impact.py`, `tests/test_complexity.py`.
- `pr_impact` has a `How it is reached` section, asked for with `reach=true` (off by default: it builds the documentation
  model, 5 to 25 s, and the pre-push hook and `pr_impact_comment` never wait for it; without it the report says in one
  line that `reach=true` adds it): for each touched function, one shortest static call chain from an entry point of
  `entry_points` (the search of `call_path`, 6 hops), the call site of each step, capped by `limit`; when no chain exists
  it says so plainly and that dynamic calls are not seen, and when the search was cut by the hop cap, that. Tests:
  `tests/test_pr_impact.py`, `tests/test_pre_push_hook.py`.
- `project_manage action=stack_trace` reads a pasted Python, Node or Java traceback (`text`) and answers, for each
  frame inside the project, the function whose lines hold the frame line (the innermost indexed symbol), its direct
  callers with the line of the call and the tests that reach it (3 hops), up to `limit` per list. Absolute frame paths
  lose the project folder, frames outside the project are counted in `ignored`, and Java frames, which carry no folder,
  are matched by package and file name. It is static analysis over the code graph and writes nothing. Tests:
  `tests/test_stack_trace.py`.
- `project_manage action=call_path` (`symbol`, `target`, `max_hops`, default 6, up to 10) finds the shortest static
  call chain between two functions, breadth first over the call edges `graph` reads, with the line of each call site.
  When there is no chain it says whether the search ran out of calls to follow or was cut by the cap, and that calls
  through dynamic dispatch are invisible. It writes nothing. Tests: `tests/test_call_path.py`.
- `project_manage action=symbol_history` lists the commits that changed a function's own lines (`git log -L` on the
  range the code graph gives), newest first, with date, author name and subject, including commits whose message never
  names the function, up to `limit`. The ranges describe the working tree, so a function in a file with uncommitted edits
  (or not yet committed) is refused, naming the file. It writes nothing. Tests: `tests/test_symbol_history.py`.
- `project_manage action=agent_refs` is `doc_refs` pointed at the agent instruction files every session reads: for each
  tracked `CLAUDE.md` and `AGENTS.md`, at the root and in folders, it lists the paths, relative links and functions
  written in inline code that no longer exist, each with its line and why, resolving the paths of a nested file from its
  own folder. It takes `limit`, says so when the project tracks no such file and writes nothing. Tests:
  `tests/test_agent_refs.py`.
- `project_manage action=risky_calls` lists, with file and line and never the source text, the unsafe calls that are
  almost never safe in the tracked Python, JavaScript and TypeScript files: `shell=True` or `os.system` on a command that
  is not a literal, `pickle.load` and `pickle.loads`, `yaml.load` with no loader or an unsafe one, an HTTP call with
  `verify=False`, `eval` and `exec` on a non-literal, and an `innerHTML` assignment of a non-literal. Python is read from
  its syntax tree (strings and comments never match; a file that does not parse is named in `unparsed`). Test folders and
  test-named files are skipped unless they are the only code. It takes `limit`, totals the kinds in `by_kind` and writes
  nothing. Tests: `tests/test_risky_calls.py`.
- `project_manage action=stack_trace` takes `history` (boolean, default false; the default answer is unchanged): each
  frame inside a function also gets `last_commit`, the latest commit that changed that function's own lines (the
  `symbol_history` answer limited to one: hash, date, author name, subject). A frame whose file has uncommitted edits, is
  not committed or has no git history carries the reason in `history_refused` instead of failing the call. Tests:
  `tests/test_stack_trace.py`.
- `project_manage action=risky_reach` (`limit`, `max_hops`, default 6, up to 10) takes the findings of `risky_calls` and
  gives, for each, the shortest static call chain from an entry point of `entry_points` to the function that holds the
  call, with the line of each call (the search of `call_path`, started from all the entry points at once). A finding with
  no chain says whether the search ran out of calls to follow or was cut by `max_hops`, and that a missing path is not
  proof that the call is safe; a call outside every function, or a project with no entry point, says so. It writes
  nothing. Tests: `tests/test_risky_reach.py`.
- `project_manage action=symbol_owner` (`symbol`, `limit`) lists the authors of a function by the lines inside its range
  that still stand at HEAD (`git blame -L` on the range the code graph gives, whitespace-only changes ignored, names
  only), each with its lines and whole-percent share, per definition; it shares the blame and share computation of
  `ownership`. A file with uncommitted edits, one git does not track and a folder with no git history are refused, naming
  the cause. It writes nothing. Tests: `tests/test_symbol_owner.py`.
- `project_manage action=env_unread` is the reverse of `undocumented_env`: it lists the environment variables a README or
  `docs` file names (`export`, `set`, `$env:`, an assignment before a command, `process.env`, `os.environ`, `getenv`, or a
  snake-case name in inline code on a line that says env or environment) that no code or test reads with a literal name,
  each with the file and line where it was found and the first other file that holds the name, the names found in no other
  file first. It takes `limit` and writes nothing. Tests: `tests/test_env_unread.py`.
- `project_manage action=api_breaks` lists the public functions removed or given another signature since the latest tag
  (the diff, the removed names and the changed signatures are those `pr_impact` reads, restricted to names with no
  private segment), each with the callers outside the file that defined it and the calls a removed function leaves in its
  own file; a function nothing calls is listed with no caller. `release_check` carries the same finding as a fifth
  advisory, `api_breaks`, that never changes `ready`. A repository with no tag is told so plainly, a folder that is not
  a git repository fails. It takes `limit`, reports whole totals in `counts` and writes nothing. Tests:
  `tests/test_api_breaks.py`.
- `project_manage action=entry_points` lists where execution starts, grouped by layer: the functions a `__main__` block or
  the name `main` starts, the `__main__` blocks that run no function, the functions with a route annotation (the entry
  annotations of `layers`), the public functions of the highest declared layer (the roots of the call graph when no layers
  are declared) and the `main` and `bin` files of `package.json`; each function carries the size of its flow and the stamp
  `docs/scope` records for it. It reads the same model `docs generate=true` starts from, without generating anything,
  takes `limit` and writes nothing. Tests: `tests/test_entry_points.py`.
- `project_manage action=signature_preview` (`path`, `symbol`, `params`) lists, before a signature edit, the call sites of
  the function whose arguments cannot bind to the proposed parameter list: Python through the interpreter's own binding
  rules (defaults, keyword-only, `*args`, `**kwargs`, the receiver of a method), the other languages through a count of
  the call's arguments that reports nothing when it is unsure (a spread argument, generics, a method called through its
  class, a call it cannot find on its line; those are counted in `unsure`). A call the graph matched by name only says
  `resolved: false`. It refuses an overloaded name, a class and a `params` that is not a parameter list, takes `limit`
  and edits nothing. Tests: `tests/test_signature_preview.py`.

## 0.9.87 - beta

- `project_manage action=diff_coverage` reads the coverage report your own last test run wrote (Cobertura
  `coverage.xml`, `lcov.info` or coverage.py JSON, in the project root or a common report folder; the newest one) and
  lists the lines changed since `base` (default `HEAD`, staged, unstaged and untracked included, read the way
  `affected_tests` reads them) that no executed line covers, each range named after its function in the code graph,
  with the report's modified date against the `HEAD` commit time and a stale warning. It never runs tests or installs
  anything, answers "No coverage report found" naming the places it looked, refuses XML that declares entities, and
  writes nothing. Tests: `tests/test_diff_coverage.py`.
- `project_manage action=history_secrets` is an opt-in, bounded scan of git history for the credential shapes of the
  edit hook: `git log -G` picks the commits and the exact shapes of `credential_check` decide on each added and removed
  line, reporting file, line, short commit hash, kind and whether it was added or removed, never the value. It reads the
  newest `commit_limit` commits (default 500, up to 100000) for at most `budget_seconds` (default 20, up to 300) and says
  when either cut the read; a folder that is not a git repository gets a clear message. Tests:
  `tests/test_history_secrets.py`.
- `project_manage action=orphan_modules` lists the Python and JavaScript/TypeScript source files that no code imports (the
  resolved import edges of the code graph), no test imports or names in a string, and no README, `docs` file, config or
  script names by path, file name or module, and that are not an entry point (`package.json` main, bin and exports,
  `__main__.py`, `__init__.py`, hook folders, a shebang or a file that runs itself). It is the file-level companion of
  `dead_code` and states the same caveat: files loaded by config, hooks, console scripts or a package main may be false
  positives. It takes `limit`, reports the totals in `counts` and writes nothing. Tests: `tests/test_orphan_modules.py`.
- `project_manage action=undocumented_env` lists the environment variables the code reads with a literal name
  (`os.environ[...]`, `os.environ.get`, `os.getenv`, `process.env.NAME`, `process.env['NAME']`, a destructuring of
  `process.env`, `getenv`) that no README or `docs` file names, with the file and line of the first read and whether only
  tests read it; lines that only set or delete a variable are not reads. It takes `limit` and writes nothing. Tests:
  `tests/test_undocumented_env.py`.
- `project_manage action=assertless` lists the test functions whose body holds no assertion, so a test that passes
  whatever the code does is visible: Python and Go tests by name, Java by `@Test`, JavaScript and TypeScript by the `it`
  or `test` callback, each searched for the assertion forms of its language (`assert`, `self.assert*`, `pytest.raises`,
  `expect(`, `assert.*`, `t.Error*`, `verify(`, and so on) with comments left out. They are candidates only: a test that
  asserts through a helper looks assertion-less, and the answer says so. It takes `folder` and `limit`, reports the
  totals in `counts` and writes nothing. Tests: `tests/test_assertless.py`.
- `project_manage action=todo_age` lists the TODO, FIXME and HACK markers in the code and test comments, oldest first,
  each with the age of its line from one `git blame --porcelain` per file that has a marker, and flags the ones older
  than `older_than_days` (default 180). Strings and docstrings are not read. A folder that is not a git repository, an
  untracked file or a blame that fails lists the markers without an age and says why (`note`, `skipped`); one failing
  file never fails the call. It takes `limit` and writes nothing. Tests: `tests/test_todo_age.py`.
- `project_manage action=ownership` shows, for each of the `limit` most risky code files (the `hotspots` ranking), its
  authors by commit count (`git shortlog`) and by surviving lines (`git blame`, whitespace-only changes ignored), each
  with a whole-percent share, and flags the files where one author holds at least `threshold` of the lines (0.5 to 1,
  default 0.8). Authors are names as git reports them, never addresses; a file git cannot blame carries its own `error`
  and the rest is still answered, and a folder without git history says why. Tests: `tests/test_ownership.py`.
- `project_manage action=complexity` ranks the functions of the whole project by cyclomatic complexity, from the branch
  tokens (`if`, `elif`, `for`, `while`, `except`, `case`, `and`, `or`, the conditional expression, `catch`, `&&`, `||`,
  `??`, `?:`) inside the line range the code graph gives each function, for Python, JavaScript, TypeScript, Go and Java.
  It lists the functions at or above `min_complexity` (default 10), up to `limit`, and says in `rule` and `note` that the
  count is an approximation by tokens, not a syntax tree. Files it cannot read or count are listed under `skipped`. Tests:
  `tests/test_complexity.py`.
- `release/qa/mutation_check.py` is an opt-in local mutation check for a pure Python module: it copies the module and
  its test to a temporary folder, runs cosmic-ray (found with `--venv` or on PATH, never installed by the script; exit
  code 2 when missing) and prints mutants, killed, survived and score, exiting 1 below `--min-score` (default 100).
  On `credential_check.py` it found 8 survivors of 40 mutants; four added tests in `tests/test_credential_check.py` kill
  them all. The commands that re-run the seven technique-family measurements are in
  `docs/research/data/2026-11-22-familias-comandos.md`. Tests: `tests/test_mutation_check.py`.
- The embeddings home can be reached at a configured address and behind a key: the config `embeddings_home_url` (http or
  https, else an error naming the setting) replaces the announce file's address, and `CASA_API_KEY` (or the file named
  by `CASA_API_KEY_FILE`) is sent as `Authorization: Bearer` on every request to the home and nowhere else. A 401 or 403
  says the key is missing or wrong, an unreadable or empty key file raises, and neither message holds the key; a 3xx
  answer from the home is now an error instead of being parsed. Without them nothing changes. Tests:
  `tests/test_local_embedder_auth.py`.
- The daemon answers `server/discover` (MCP 2026-07-28: supported versions, `tools` as the only capability, server info,
  instructions) instead of a -32601 that cost each Claude Code connection one failed request, and a `tools/call`
  without an `Mcp-Session-Id` is attributed to the `clientInfo` in `params._meta`; `initialize` and its session header
  work as before, and `subscriptions/listen` keeps its -32601 because the daemon has no event to push. Tests:
  `tests/test_mcp_discover.py`.
- `project_manage action=untested` lists the functions of the whole project that no test reaches, the project-wide form
  of the "no test reaches" list of `pr_impact`: a test reaches a function through static calls, up to 3 hops. The most
  changed files (commits of the file, as `hotspots` counts them) come first, then path and line, up to `limit`; the answer
  carries the totals (`counts`), the reason when the git history could not be read (every file then counts 0 commits) and
  what the graph limits cut. Dunder methods and unnamed callbacks are not candidates. It fails when the project has no
  code graph and writes nothing. Tests: `tests/test_untested.py`.
- `project_manage action=doc_refs` lists, per README and `docs` file of the whole project, the paths, relative links and
  functions it writes in inline code (outside fenced blocks) that no longer exist, each with its line and why, the first
  `limit` with the totals in `counts`. Paths and links are read the way `move_preview` and `links` read them; a function
  name that appears nowhere in the code is stale, so a name invented as an example is listed too. The generated
  `docs/scope` is left out and nothing is written. Tests: `tests/test_doc_refs.py`.
- `project_manage action=unused_deps` lists the dependencies the manifests declare (`package.json`, `requirements*.txt`,
  `pyproject.toml`, `go.mod`) that no code imports and the packages the code imports that no manifest declares, matched
  folder by folder against the external imports of the code graph, up to `limit` with the totals in `counts`. Every
  finding carries a `confidence` (`medium` or `low`, never certain) and a `reason`, because a tool or a config file can
  load a package by name and a package can be imported under another name (PyYAML as `yaml`): for Python the possible
  names are listed as `alias_candidates`. A manifest or folder it cannot judge is listed with its reason. It edits
  nothing. Tests: `tests/test_unused_deps.py`.
- `project_manage action=ext_links` is the opt-in link rot check of the external http(s) links of the README and `docs`
  files: it reads each distinct URL once, at most `limit` and never more than 100, through the guarded download of
  `web_fetch` (redirects followed, internal addresses refused) and gives every one `ok`, `dead` (HTTP 404 or 410) or
  `error` (another status or a failure, not proof the page is gone) with its status and the places that write it. The
  network is used only when the action is called and nothing is written. Tests: `tests/test_ext_links.py`.
- `project_manage action=graph` with `brief=true` (and `symbol`) returns, besides the callers and the tests that reach the
  function, the files that usually change with its file (coupling) and the decision notes and commit messages that name
  it, in one call; each part says why it is empty or cut. Without `brief` the answer is unchanged. Tests:
  `tests/test_graph_brief.py`.
- `project_manage action=risky_functions` ranks the functions of the whole project by risk, up to `limit`. Each row keeps
  its four numbers beside the score: `size` (end line minus start line), `fan_in` (distinct callers outside the test
  files), `commits` (of its file) and `tested` (a test reaches it through static calls). `score = (size + 1) * (fan_in + 1)
  * (commits + 1) * (2 when no test reaches the function)`, highest first, and the rule is written in `rank_rule`. It
  fails when the project has no code graph and writes nothing. Tests: `tests/test_risky_functions.py`.
- `pr_impact`, `commit_check` and the pre-push summary get a `duplicates` section: the functions the change adds or edits
  whose body copies code the project already has (the check the edit hook runs, exact or near-identical). It is advisory
  and blocks nothing; when `duplicate_mode` is off, the project has no code graph yet or the check fails, the section says
  why it was not checked. Tests: `tests/test_duplicates_section.py`.
- `project_manage action=release_check` answers with an `advisories` list next to `checks`: committed credentials, stale
  documentation references (`doc_refs`), broken relative links and import cycles, each with its reason. They never change
  `ready`. Tests: `tests/test_release_check.py`.
- `pr_impact` and the pre-push summary get three more sections, all advisory. "Documentation that still names removed
  code" lists the README and `docs` lines that name a function the change removed or renamed, or a file it deleted or
  moved. "Dependencies" lists the imports of the changed code files that no manifest declares and the dependencies of a
  changed manifest that no code imports, each with its confidence and reason (`unused_deps`). "New external links that may
  be dead" is opt-in and reads the links the changed HTML and Markdown files add: `links=true` on `action=pr_impact`,
  `commit_hook_install hook=pre-push links=true` (written into the hook as the `--links` flag, like `--docs`) at most 10
  URLs per range, the rest counted, and the network is used only when it is on; without it the text of the hook and of the
  report is what it was. `links` is refused for any hook other than `pre-push`. Tests: `tests/test_doc_refs_section.py`,
  `tests/test_dependencies_section.py`, `tests/test_new_links_section.py`, `tests/test_pre_push_hook.py`.
- `project_manage action=dead_code` entries carry `name_mentions`: the number of unresolved calls and import specifiers of
  other files that still name the function, a lead that something may call it. The lists themselves are unchanged. Tests:
  `tests/test_code_health.py`.
- The edit hook, `pr_impact` and `commit_check` note an import an edit adds to a Python file that no manifest of its
  folder declares, with the line, the manifest, a `confidence` and a `reason` (`import_notice.py`). Only Python files are
  read, from the cached code graph, so nothing cached means nothing said; it follows the existing `dependency_mode`
  setting in `config.json` (`warn`, the default, or `off`) and never blocks. Tests: `tests/test_import_notice.py`.
- `commit_check` and the pre-commit hook also give `tests_to_run` (the test files and commands for the staged change, with
  `checked` and `problem` when the code graph is missing) and `untouched_by_tests` (the staged functions no test reaches),
  the two lines the pre-push summary prints for a pushed range. The hook prints them after the notes, never blocks, and a
  staged file with unstaged edits is said, since the graph reads disk. Tests: `tests/test_staged_impact.py`,
  `tests/test_commit_check.py`.
- Native hooks client `native/bin/smart-tool-hook.exe` (Rust, 254 KB, source in `native/hook_client`): the same behavior as
  the Python client (run file read per call, retry over the restart window, down marker, quiet mode, per-route timeouts,
  identical messages) for the PreToolUse, PostToolUse and SubagentStart hooks. On Windows `install_hook` writes its command
  when the installation has the executable and the Python command otherwise, which also stays the client of the other
  hooks. Per call, on the three simulated profiles (`weak`, `weak50`, `none`): 15.6 ms of CPU and 2.2 MB against 125 to
  156 ms and 14 MB for the Python client. Hooks already installed keep the Python command until they are installed again
  through `install_hook`. A contract test runs both clients against one stub server and compares requests and printed
  bytes (`docs/research/2026-11-22-nativo-tres-achados-resultado.md`). Tests: `tests/test_native_hook_contract.py`,
  `tests/test_native_hook_entries.py`, `tests/test_packaging.py`.
- The embeddings home is no longer installed at boot when it is missing: a home that is installed still starts (and is
  brought to the registry's version) at boot, and a machine without it installs it in the background at the first embedder
  use, with search lexical and the existing warning until it answers. The `gateway` embedder never installs it. The 2.8 GB
  peak seen while indexing was this installer buffering its download, not the indexer, whose batches are bounded and now
  have a regression test (`docs/research/2026-11-22-nativo-tres-achados-resultado.md`). Tests: `tests/test_engine_home.py`,
  `tests/test_index_streaming.py`.
- `trafilatura` and `yaml` are imported on first use instead of at daemon start: about 12 MB less of idle memory and about
  0.15 s less CPU at boot (`docs/research/2026-11-22-nativo-tres-achados-resultado.md`); the first HTML extraction pays
  about 0.18 s once. Tests: `tests/test_idle_footprint.py`.

## 0.9.86 - beta

- `project_manage action=upgrade_preview` with `package` (and optionally `to`) says what bumping a dependency changes
  before its manifest is edited: where the manifests declare it with the current version (the lockfile's when it
  satisfies the range, read with the manifest parsing of the dependency notice), the OSV advisories of the current and
  the target version with the ones the target fixes or adds (the lookup shared with the edit notice; an unavailable one is
  said in the answer, never shown as clean), the changelog or release notes of the target, and the tests that import the
  package or reach a file that does. The notes are read through the `web_fetch` path only when the network use that tool
  needs is available; without it, or without `to`, the rest is answered and the reason is given. It refuses a package no
  manifest declares and edits nothing. Rules followed from `docs/research/2026-11-21-notas-de-decisao-na-leitura.md`
  (`docs/research/2026-11-22-upgrade-preview-e-docs-no-pre-push.md`). Tests: `tests/test_upgrade_preview.py`.
- `commit_hook_install` takes `docs=true` for `hook=pre-push`: at every push the hook also lists the public functions of
  the pushed range that have no docstring or whose technical entry under `docs/scope` has no `Feature` line. The option is
  written into the hook as the `--docs` flag, installing again without it writes the plain hook, and without the option the
  hook text and the review are byte for byte what they were; the push is still never blocked and no port is written. Tests:
  `tests/test_pre_push_docs.py`.
- `project_manage action=delete_preview` with `path` (and optionally `symbol`) lists what deleting a file, or one function
  or class of it, would break, before the deletion. For a file: the modules importing it, the links with their anchors,
  the README and `docs` lines that write its path, the `docs/scope` anchors and the tests that reach it, read the way
  `move_preview` reads them. For a symbol: the call sites that would still name it (from the code graph, by name, imports
  of the name and calls left in the same file, with the methods that go with a class) and the tests that reach it. It
  refuses a path that does not exist or is a folder and a symbol the path does not define, and deletes nothing. Tests:
  `tests/test_delete_preview.py`.
- `project_manage action=review_tree` reviews the uncommitted working tree the way `commit_check` reviews the staged
  change: the tracked files changed since `HEAD`, read from disk, through the same notes, the same 50-file cap and the
  same text-only rule; it says plainly when the tree is clean. `commit_check` and the pre-commit hook are unchanged.
  Rule followed from `docs/research/2026-11-21-notas-de-decisao-na-leitura.md`
  (`docs/research/2026-11-22-delete-preview-e-review-tree.md`). Tests: `tests/test_review_tree.py`.
- New tool `read_document_many`, the sister of `read_document` as `web_fetch_many` is of `web_fetch`: up to 8 documents
  (local paths or http(s) URLs, mixed) in one call, 4 at a time, each read exactly as `read_document` reads it (size
  limits, URL download and 24 h kept copy, answer). One block per entry in the order given, the `read_document` answer or
  an `ERROR` line with the reason; an entry repeated is read once; the call fails only when every document failed. `range`,
  `max_chars` and `info_only` are the `read_document` arguments applied to every document: a range that does not fit one
  document fails that document alone, `max_chars` caps each document, and a malformed argument fails the call before
  anything is read. Opt-in and not loaded upfront, like `read_document`, which is unchanged; the pool moved from
  `web_fetch_many` into a function both use. Reason: `docs/research/2026-11-21-web-fetch-many-medicao.md` measured many
  reads per turn, mostly in sequential rounds (`docs/research/2026-11-22-read-document-many-e-lote-de-buscas.md`). Tests:
  `tests/test_read_document_many.py`.
- `smart_search` takes an optional `queries`: up to 5 objects, each with its own `query_identifiers`, `query_comments`,
  `doc_query` and `folder`, while `project_root`, `group`, `top_k`, `detail`, `layer`, `single_language_reason` and
  `decision_notes` are set once. Each query runs through the ordinary search one after the other and the answer has one
  section per query, in order; a query that fails shows an `ERROR` line, one still running shows its job id, and the call
  fails only when every query failed. `queries` next to `query_identifiers`, `query_comments` or `doc_query`, more than 5
  queries, or a query with any other field fails before a search runs. Without `queries` the answer is byte for byte what
  it was (`docs/research/2026-11-22-read-document-many-e-lote-de-buscas.md`). Tests: `tests/test_search_queries.py`.

## 0.9.85 - beta

- `web_search` takes two optional parameters, `fetch_top` (0 = off, the default, to 8) and `fetch_prompt`: with
  `depth="quick"` the first `fetch_top` result URLs are also read the way `web_fetch_many` reads them (same prompt, 4 at a
  time, 24 h cache, `ERROR` line for a page that fails) and the pages are appended after the results, which are unchanged.
  Without `fetch_top` the reply is exactly what it was. A missing or blank `fetch_prompt`, a count above 8, a
  `fetch_prompt` without a count and `fetch_top` with `depth="deep"` or `"research"` fail before the search runs; when
  every page fails the results are still returned with the error lines. `web_fetch`, `web_fetch_many` and the redirect of
  the native `WebFetch` are unchanged. Reason: most turns that read pages read several, and a research agent reads many
  (`docs/research/2026-11-21-web-search-fetch-top.md`). Tests: `tests/test_web_search_fetch_top.py`.
- `project_manage action=release_check` answers "can I tag?" without changing anything, as `{ready, checks}`: `version.py`
  against the top versioned heading of `CHANGELOG.md`, the README status line and `site/index.html` (the `<version> beta`
  card and the pinned install command), no text left under an `Unreleased` heading above the top version, a clean working
  tree on `main` or `develop`, the tag `v<version>` still free and no entry of `docs/scope` out of date, each with its
  reason; a missing file or a failed git call is a check that is not ok, never a pass. It lists the commit subjects since
  the latest tag and leaves the full draft to `release_notes`. Tests: `tests/test_release_check.py`.
- `project_manage action=move_preview` with `path` and `to` lists what moving a file or folder would break, before the
  move: the modules importing it, the Markdown and HTML links with their anchors, the README and `docs` lines that write
  its path, the `docs/scope` anchors that name its functions and the tests that reach it. It refuses when `path` does not
  exist or `to` already exists, and moves nothing. Tests: `tests/test_move_preview.py`.
- `project_manage action=commit_hook_install` and `commit_hook_uninstall` take `hook`: `pre-commit` (the default; the hook
  and the answer are byte for byte what they were) or `pre-push`. The pre-push hook reads the pushed ranges from stdin
  and prints to stderr the tests the pushed commits affect and the `pr_impact` summary against the commit the remote
  holds, through the new route `/hooks/pre-push`. It never blocks (exit 0 always; a daemon that is down is one line
  naming the origin `smart-tool`), its command line ends with `--hook-origin=smart-tool`, it finds the daemon through the
  run file on every call and no port is written anywhere. Same refusals as `pre-commit` (`core.hooksPath`, husky, a hook
  that is not ours), same backup and marker; a range it cannot analyze is said with its reason. Rule followed from
  `docs/research/2026-11-14-hooks-http-dono-e-porta.md` and `docs/research/2026-11-18-decision-notes-keyword-quality.md`
  (`docs/research/2026-11-21-pre-push-e-scout-do-diff.md`). Tests: `tests/test_pre_push_hook.py`.
- `smart_scout` takes `diff` (true or false) and `base` (a git revision, default `HEAD` with `diff=true`): the question is
  answered from the changed hunks of the git diff against `base` plus the callers of the changed functions and the tests
  that reach them, not from whole files, and no search runs. Without the new parameters it behaves as before. It fails
  outside a git repository, with a `base` that is not a commit and with a `base` without `diff`. Tests:
  `tests/test_scout_diff.py`.

## 0.9.84 - beta

- The description of `project_manage` now says what `docs` generates since 0.9.82: the Feature line of each technical entry, the
  body and docstring stamps, the `chain` check and the end-of-turn rewrite. Tests: `tests/test_doc_chain.py`.
- A read of the code graph that asks for the shared copy (`shared=True`: health, impact, rename preview, removed callers,
  layers, documentation scope) no longer deep-copies the whole cached graph when the indexed view has no pending changes;
  only the file records, whose status is set per call, are copied. The flag was dropped on that path, so every such query
  paid the copy (0.33 s to 3.93 s at one to four times the limits). Tests: `tests/test_graph_cache.py`.

## 0.9.83 - beta

- Commit check, opt-in: `project_manage action=commit_check` reviews the staged change (`git diff --cached`) with the
  notes the edit hook gives a finished diff, and `action=commit_hook_install` writes a git `pre-commit` hook that prints
  them to stderr at every commit, for edits the agent hook never saw. The hook never blocks (exit 0 always): a daemon
  that is down is one line, `Smart Tool is not running, commit not reviewed`, and a check that fails is printed. It finds
  the daemon through its run file, never through a port. The install refuses and changes nothing when `core.hooksPath`
  is set, husky is used or a `pre-commit` that is not ours exists; `action=commit_hook_uninstall` removes only our own
  hook and puts back a backed-up hook that is not ours. Tests: `tests/test_commit_check.py`.
- New tool `web_fetch_many`: up to 8 URLs with one prompt in one call. Each URL goes through the same path as
  `web_fetch` (24 h cache, failure memory, browser for JavaScript pages, public addresses only, answer of the
  gateway model), 4 at a time, and the reply holds one block per URL in the order given: the answer, or an `ERROR`
  line with the reason, so a URL that fails (an internal address, a 404, a page without text) never hides the others
  and is released to the native `WebFetch` for 10 minutes like a failed `web_fetch`. A URL repeated (same address
  without the fragment) is read once; more than 8 URLs, a malformed list or an empty prompt fail the whole call before
  anything is read; the call fails as a whole only when every URL failed, with the report as its text. `web_fetch` and
  the redirect of the native `WebFetch` are unchanged; the tool is not a redirect target and loads on demand. Measured
  before the build: in 843 turns of local Claude Code transcripts that fetched a page, 621 fetched two or more and 512 spread
  them over several assistant messages (`docs/research/2026-11-21-web-fetch-many-medicao.md`). Tests:
  `tests/test_web_fetch_many.py`.
- A native `Read` of a code file of a registered project now names the recorded decisions that mention its functions, as
  extra context before the agent plans an edit, with the same rule as the note after an edit: the first three functions
  of the file in the cached code graph, up to two notes each from `docs/research`, the backlog, `CLAUDE.md` and
  `AGENTS.md`, 300 ms per function, files only (no network, no model, no git history). It reads the graph only when it
  is already cached (no analysis starts and nothing waits for one) and is silent when nothing is cached, for a file that
  is not code, for a file outside a project and when no note names a function; a search that fails or is cut is said.
  It follows `decision_mode` (`warn`, default, or `off`), never denies and never blocks the read, whatever `hook_mode` is.
  The note after an edit is unchanged. A project that installed the hook before `Read` was in its matcher is reported as
  outdated by the same check as any other missing tool and rewritten by the install. About 80 to 115 ms per read on this
  repository with the graph in memory. Tests: `tests/test_read_decision_notes.py`. Measurement:
  `docs/research/2026-11-21-notas-de-decisao-na-leitura.md`.
- `read_document` also takes an `http://` or `https://` URL as its `path`. The file is downloaded with the `web_fetch`
  download (public addresses only, every redirect hop checked, 5 MB cap), kept for 24 hours in the per-user cache folder
  under a name made of a hash of the URL, and read like a local file: same page, slide and sheet ranges, same token
  estimate. The answer names the URL without its query string and credentials, and the metric keeps only the extension of
  the URL path. A URL of a web page fails with a pointer to `web_fetch`. Any other `path` is read exactly as before.
- `project_scan.tracked_files` is now the one place that lists the files git tracks: the affected-tests selection and the
  working-tree overlay of the code graph no longer run their own `git ls-files`. Their answers do not change.
- `project_manage action=rename_preview` with `symbol` lists what a rename of a function touches, before the rename: its
  definitions with file and lines, its callers with line (and the calls the graph left unresolved under that name), the
  tests that reach it, the files importing its module, the anchors in `docs/scope` and the lines of README and `docs` text
  that name it. Each list is capped by `limit` with the totals in `counts`; a symbol that is not found fails with the
  closest names, and a project without `docs/scope` says so instead of returning an empty anchor list. Nothing is
  written. Tests: `tests/test_rename_preview.py`.
- `project_manage action=release_notes` drafts the notes of the next release in Markdown, without a model, under
  `## Draft since <base>`: the commit subjects since `base` (default the latest tag from `git describe --tags
  --abbrev=0`; no tag and no `base` is an error), the public functions the diff touches with their caller and test counts,
  the decision notes that name them and the documentation entries the diff leaves out of date, all from the builders of
  `pr_impact`. Lists are capped by `limit`; every line is a commit subject, a name or a count read from the project.
  Nothing is written. Tests: `tests/test_release_notes.py`.

## 0.9.82 - beta

- The edit hook adds two lines to its note, both read from what is already cached and silent otherwise (no analysis is
  started, no `git` runs): the import cycle a Python import the edit adds at module level closes in the indexed import
  graph, named with its chain of files, and the hotspot (top ten by commits times lines, ten commits or more) or the file
  that usually changes with an edited one and is not in the edit. Context only, never a denial. `import_cycles`,
  `hotspots` and `coupled_with` keep their answers; `code_graph.cached_graph` and `doc_insights.cached_history` are the new
  cache-only readers.
- The Claude Code hooks (PreToolUse, PostToolUse, SubagentStart, Stop) are command hooks now, like Codex's, instead of
  `http` hooks with the daemon port written into `settings.json`. The hook reads the daemon's run file on every call and
  waits out a restart with backoff (up to 10 s), so a restart or an install prints nothing; a daemon that stays
  unreachable lets the call through with one plain message naming the hook, its owner, the cause and what happened to the
  call, and the next calls stay silent until the daemon answers. Claude Code's own `hook failed: read ECONNRESET` and
  `connect ECONNREFUSED` lines came from the http transport and could not be changed. The cost is one short process per
  hooked call (about 0.2 s on this machine against 11 ms). `settings.json` holds no port, so a port change rewrites no
  hook; an older entry shows as outdated until the hook is installed again (Agent rules). Codex entries pass `--route`
  instead of `--post`.
- Claude Code subagents now start knowing about the Smart Tool: a SubagentStart hook (`/hooks/subagent-start`, installed
  with the other hooks and removed by uninstall) tells each one that, for a question across several files, its first call
  is `smart_scout`, before Grep or Read. It adds context only and never denies; `hook_mode` off says nothing. Measured in
  isolation: 8 of 8 subagents used the Smart Tool with it against 4 of 8 without.
- The PreToolUse hook also covers subagent launches (`Agent`, `Task`): an Explore launch with a short, targeted prompt
  carries a tip with the `smart_scout` call to make, in redirect and advise modes; the launch is never denied, and every
  other launch (coding, whole-product or broad reviews, web research, other agent types) gets nothing. Off mode says
  nothing, and so does a session where `smart_scout` cannot be called without a permission prompt (a mode that allows
  every tool, or an allow rule for the tool, its server or `mcp__smart-tool__*`, and no deny rule).
- A third source file read through the shell (`cat`, `head`, `sed -n`) in ten minutes carries a tip to call `smart_scout`
  (redirect and advise modes, no blocking; off says nothing, and only where `smart_scout` is callable). A single read is
  never touched: the shell is what a known file needs and `smart_search` cannot return its exact lines. The subagent start
  sentence also names `smart_search`.
- **The generated documentation format changes; regenerate `docs/scope` once.** The symbol marker of each entry now
  carries body and docstring stamps next to the signature (`signature="…" body="…" docstring="…"`), so
  `action=docs check=true`, the edit hook, `docs symbol=` and validation also catch a body or docstring changed under
  the same signature (`body_changed`, `docstring_changed`). A page in the older format fails loud and asks to
  regenerate (`action=docs generate=true`, which keeps the written prose); there is no compatibility mode. The
  `code="…"` stamp of a feature's paragraph now covers the entry point and every function its flow reaches, so a
  change deep in the flow marks the paragraph stale: paragraphs written before this version are reported stale once.
- Each technical entry names the features whose flow reaches it (`- Feature: [name](functional.md#…)` or
  `- Feature: none`); feature sections list their functions without the old cut at 12; a new `chain` check of validation
  fails when one side names a link the other does not.
- **A Claude Code hook is added**: installing the hook now also writes a `Stop` entry of type `command`
  (`hooks/turn_end.py … --hook-origin=smart-tool`), which reads the daemon address from its run file on every call and
  fails loud with its origin when the daemon is down. At the end of a turn in a project with a generated `docs/scope`,
  the daemon rewrites without a model only the pages of the functions the turn changed (at most 20 functions and 60
  chain nodes per turn, 2 attempts per function), rewrites with the docs model only the stale paragraphs of the
  features they belong to (a rejected paragraph keeps its old text and is reported), proposes up to two "possible"
  features from the embeddings home for a public function no entry point reaches (status candidate, never confirmed by
  the embedder), and blocks the turn once with the docstrings to check against a new body. A continuation of the
  session (`stop_hook_active`) exits at once. Uninstalling removes the entry.
- **A database is added**: `~/.smart-tool/data/doc_registry.db`, a per-function registry in its own SQLite file (WAL,
  `synchronous=FULL`) with the stamps of the code and of its documentation, the dates, a status and the feature links.
  The stamps in the pages stay the truth, so a lost registry is rebuilt from them; work a crash interrupted resumes at
  daemon start, at the next end of turn and at a session's first call.
- Java: the line checks of validation take the bare method name, so Java methods (with or without parameters,
  overloads included) no longer fail them, and a call through a field typed by an interface the project declares
  becomes an edge to the declared method (methods inherited from a library stay unresolved).
- Tests: `tests/test_doc_chain.py`, `tests/test_code_graph_java.py`, Java cases in `tests/test_doc_validate.py`.
- `project_manage action=credentials` scans every git-tracked text file from disk and lists the file and line of each
  credential shape (never the value), so a token committed earlier or sitting in a `.env` file is reported, which the
  edit hook and the index (it skips `.env`, `.pem`, `.key`) cannot do. `action=links` lists the relative links in the
  tracked HTML and Markdown files that point to a missing file, and the links it could not decide (root-relative,
  template expressions, pages with a `<base>` element) as unchecked, not broken. Both take `limit` and write nothing.
  Tests: `tests/test_project_scan.py`.

## 0.9.81 - beta

- `pr_impact` lists the functions the diff adds that no function and no test calls (the candidates `dead_code` finds, which
  already leave out framework and registered functions), in the section "New functions nothing calls". The section is
  left out when the diff adds no function or every new one has a caller; a graph the analysis limits cut is said, and so is a
  check that cannot run. `project_manage action=dead_code` also reports the graph cut (`graph_note`). Tests:
  `tests/test_pr_impact.py`, `tests/test_code_health.py`.
- When an edit changes only the signature of a function (parameters, order, defaults, return annotation), the edit hook and
  `pr_impact` list the callers outside the edited file, as they do for a removed or renamed function; the callers come from
  the graph's resolved calls and its calls left unresolved by name, a graph the analysis limits cut is said instead of
  claiming no caller, a name defined twice in one file (overloads) is not compared, and a failure is a visible note. Tests:
  `tests/test_removed_callers.py`, `tests/test_pr_impact.py`.
- The edit hook notes a broken local link when an HTML or Markdown file is edited, and so do the review of files a shell
  call wrote and `project_manage action=pr_impact`: a relative `href`, `src` or Markdown link target that the edit adds or
  changes and that points to no file or folder, resolved against the edited file and read with the reader the code graph
  uses. A link that was already broken, http(s), `mailto:`, `tel:`, `data:` and `#anchor` links are left out. What cannot be
  checked is listed with the reason instead of being dropped: a path from the root of a site, a template expression, a page
  with a `<base>` element, a target that cannot be looked up, HTML that did not parse. `link_mode` (`warn` default, or
  `off`) in `config.json` and on the setup screen; it never blocks. Tests: `tests/test_link_check.py`.
- `project_manage action=pr_impact_comment pr=<number> base=<revision>` posts the `pr_impact` report as a comment on a pull
  request through the `gh` CLI, from the project folder, and returns the comment URL. It writes to GitHub, so it is off
  until the user turns on "Impact report as a pull request comment" in the setup screen (Agent rules; `pr_comment` in
  `config.json`, `off` by default, any other value than `off` or `on` fails loudly); with it off, or with `gh` missing or
  not logged in, it refuses before building anything. The comment ends with a hidden HTML marker: a rerun edits the last
  comment that has it instead of stacking another, and the body shows no path of the user's machine. Tests:
  `tests/test_pr_comment.py`, `tests/test_setup_integration.py`, `tests/test_setup_page_browser.py`.
- The edit hook names the decisions recorded about the functions an edit touches: for the first three functions in a code
  file, up to two notes of the project (`docs/research`, the backlog, `CLAUDE.md`, `AGENTS.md`) that name the function, as
  `path:line` and the title, so the agent does not undo what a note documents. A single-word function name counts only
  when a note qualifies it as `module.name` or `Class.name`, a compound name as the bare identifier. Measured on 46
  touched functions of this repository, the notes shown were about the function in 22 of 22 cases (the earlier rule: 11 of
  18; the raw search: 9 of 88) and the hook stayed silent on the 27 functions with no recorded decision. It reads files
  only (no network, no model, no git history, 300 ms per function), says when it fails or is cut, and never blocks.
  `decision_mode` (`warn`, default, or `off`) is on the Agent rules page of the setup screen; `pr_impact` uses the same rule
  and also reads the commit messages. Tests: `tests/test_decision_notes.py`, `tests/test_pr_impact.py`. Measurement:
  `docs/research/2026-11-18-decision-notes-keyword-quality.md`.
- The tray menu has "Open tray log": it opens `tray.log`, and says so when the file does not exist yet. Tests:
  `tests/test_tray_notices.py`.
- A toast Windows refuses is also shown as a tray balloon with the text and the refusal (cut to the balloon limits) and is
  still logged to `tray.log`; a balloon that fails is logged too, and the next notices are still shown. Tests:
  `tests/test_tray_notices.py`.
- The toast that says a newer version is available has an "Update now" button (the `update-now` action): it starts the
  update screen for that version, and refuses any version text that is not an npm version number. Tests:
  `tests/test_update_check.py`.
- The failed-update toast carries the tag `update-failed`, so each tray start replaces it instead of stacking another one.
  Tests: `tests/test_update_check.py`.
- The edit hook's checks also run after a shell call that wrote files (`sed -i`, a redirection, `npm install`, `cargo add`).
  The PostToolUse entry of Claude Code (Bash and PowerShell) and, new, of Codex (Bash, through the same thin command with
  `--post`) reviews the files git shows changed since `HEAD`, tracked or not, whose modification time is not older than the
  start of that call, which the PreToolUse hook records by `tool_use_id`; files already changed before the call are left
  out. The notes are the ones `pr_impact` already adds to a whole diff (`hook_decision.review_diff`), added to the
  call's context, never a block. A git failure, a start that was not recorded or a review that cannot run comes back as a
  `Smart Tool shell review skipped` note; a folder that is not a git repository is left alone. Codex needs the hook update
  (and its approval) once to get the new entry. Tests: `tests/test_transparent_redirect.py`,
  `tests/test_codex_audit_hook.py`, `tests/test_web_fetch.py`.
- The installer prints its messages in Portuguese when the user's language is Portuguese: the language picked in the
  settings, else the Windows display language. Unreadable settings are reported on stderr and the Windows language is
  used. `--language en|pt-BR` forces one; the update screen and the release install check pass `--language en`, because
  they read the installer's English lines. The web runtime installer prints in the same language. Tests:
  `tests/test_install_language.py`, `tests/test_update_splash.py`.
- The refusals a call gets when its folder cannot become a project ("Not indexing ...: it is a personal folder ...") follow
  the language saved in the settings like the rest of the product: Portuguese when it is chosen, with the folders and the
  reason kept in the text, and the same English text as before otherwise. Tests: `tests/test_project_admission.py`,
  `tests/test_i18n.py`.

## 0.9.80 - beta

- The document converter keeps its results in one folder per version, `%LOCALAPPDATA%\SmartTool\cache\<version>\convert`,
  named by a hash of the file content, the engine and the OCR flag: the same file read again is answered from that folder
  without starting the engine, a second run creates no file, two runs at once make one, a failed read leaves nothing, and
  the folders of older versions are deleted the first time it is used. It no longer makes a new temporary folder in the
  system temp for every read. Tests: `tests/test_document_converter.py`.
- The edit hook also notes a credential an edit writes, in any file: only on the lines the edit adds or changes, and only
  for shapes that cannot be anything else (GitHub, Slack, Stripe live, Anthropic and npm tokens, Google API keys, AWS
  access key ids and secret key lines, a private-key header at the start of a line). Lines that say they are an example are
  skipped, the note names the file and line and never repeats the value, and it never blocks. Tests:
  `tests/test_credential_check.py`.
- `project_manage action=pr_impact` adds two sections: the files that usually change in the same commits as the diff's files
  and are missing from it (the history coupling of `doc_insights`, import-linked pairs left out), and the decision notes and
  commit messages that name a touched function. A single-word function name counts only as a code reference (backticks or a
  call), because words such as `load` or `report` are ordinary prose: measured on this repository, the bare-word match
  returned unrelated notes for most single-word names. Tests: `tests/test_pr_impact.py`, `tests/test_code_health.py`.
- The dependency check reads `Cargo.toml` (crates.io: the dependency, dev-dependency and build-dependency tables, `target.*`
  and `workspace.dependencies`; path, git and `workspace = true` entries are not registry packages) and `pom.xml` (Maven:
  `groupId:artifactId`, `${property}` versions resolved from the pom's own properties; a range or a version inherited from a
  parent or BOM is reported as not verified), on an edit and in the audit. The OSV names `crates.io` and `Maven` come from
  the OSV schema. Tests: `tests/test_dependency_manifests.py`.
- Web search page: a table of who asked the recent searches, one row per client and project folder (sessions, calls,
  failures, last call, how the requester was attributed), read from the log the search tiers already write; the text of a
  search is never recorded. Tests: `tests/test_web_search_requesters.py`.
- Startup page: an automatic update card with the switch (the same `auto_update` key as the tray menu), the installed
  version, the last npm check, the last update, a failed automatic try and the manual command, read from the state file with
  no network call; the switch is refused while `SMART_TOOL_AUTO_UPDATE=off` is set, as in the tray. Tests:
  `tests/test_update_card.py`.
- The browsers Smart Tool starts with Chromium (the Playwright MCP server the agent drives, its start-up probe, the
  Tier 4 crawl) no longer scan USB devices: they carry `WebUsbDeviceDetection` in their `--disable-features`. The scan
  ran a few seconds after launch and froze a USB microphone that was recording. Chromium keeps only the last
  `--disable-features` switch and Playwright appends the caller's arguments after its own list, so the switch repeats
  the list of the Playwright bundle in use and adds the feature; a bundle where that list cannot be found fails loudly.
  Existing installs pick it up on the next update. Tests: `tests/test_chromium_flags.py`
  (`docs/research/2026-11-17-webusb-do-navegador-de-automacao.md`).
- `web_fetch` reads Word, PowerPoint and Excel files by URL (docx, pptx, xlsx): by content type, or by the extension
  in the URL when the server sends a generic binary type, through the extractor the index uses and its archive guards.
  A file that cannot be read says why. Tests: `tests/test_web_fetch.py`.
- `project_manage action=deps` lists the OSV advisories of every dependency the project's manifests declare, in
  batches of 100 per ecosystem (the edit notice shares the cache). `smart_search mode=dossier history=true` also
  searches commit messages, and `smart_search decision_notes=true` appends the project's decision notes to a search
  answer; both default to off. Tests: `tests/test_sister_candidates.py`.
- `read_document` also reads HTML (`.html`, `.htm`), CSV and EPUB files with no new dependency: the standard HTML and
  CSV parsers, and the archive guards of the Office formats for the epub package (its chapters are read in spine
  order). A page or book in an encoding the reader cannot use, or over the text budget, fails with the reason. Tests:
  `tests/test_document_formats.py`.
- The dependency check reads `pyproject.toml` (`project.dependencies` and `project.optional-dependencies`; Poetry
  tables are not read), both on an edit and in the audit. `project_manage action=deps` asks OSV about the version a
  `package-lock.json` beside a `package.json` resolved when it satisfies the range (a stale lock, or a dependency missing
  from it, keeps the lower bound of the range). The setup audit runs the same check for every registered project and
  reports a warning per manifest with advisories, or a note when OSV cannot answer; the 6-hour advisory cache keeps the
  30-minute schedule from asking again. `read_document` and the index read `.xlsm` workbooks like `.xlsx` (XML parts
  only; `.xlsb`, `.xls`, `.ppt` and `.pptm` stay unread). Tests: `tests/test_second_lens.py`.
- `project_manage action=pr_impact` lists the tests that reach each touched function, the functions no test reaches and
  the notes the edit hook would have added to the whole diff, so commits made without the hook get the same checks.
  New actions `hotspots`, `dead_code`, `import_cycles` and `comments` answer the questions the generated pages hold
  without writing them. `layer_mode` (default `warn`, on the setup screen) flags an edit that adds a call from a lower
  layer to a higher one of the confirmed layers. `smart_search` takes `folder` and `layer`, applied before ranking. The
  setup screen shows the 30-day model use over every project and an hourly volume alert (twice the busiest hour of the
  purpose's previous week, at least 100, mutable for 7 days, never a notification). Tests: `tests/test_pr_impact.py`,
  `tests/test_code_health.py`, `tests/test_layer_check.py`, `tests/test_search_scope.py`,
  `tests/test_usage_overview.py`.
- `smart_scout` answers with the best excerpt of a PDF, docx, pptx or xlsx: the window is chosen from the lines the
  index stored for the file (`indexer.indexed_lines`) instead of falling back to the search snippet, and the document
  is never extracted again. A file the index holds no lines of keeps the snippet. Tests: `tests/test_scout.py`.

## 0.9.79 - beta

- A graph cut by its limits says what it left out: `left_out` with the files, symbols and call or import relations
  dropped, and a sentence in the note, in the graph answers (`project_manage action=graph`), `layers`, `docs generate`,
  `duplicates`, the affected tests and the PR impact. Files skipped by the 24 MB analysis text limit count with the
  files over the file limit. The graph cache is rebuilt once. The limits stay as they are: doubling them took the
  build of a 6,133-file project from 23 s to 57 s and its memory from 0.7 GB to 1.4 GB
  (`docs/research/2026-11-15-tetos-do-grafo-medidos.md`). The gateway rerank gain over the hybrid order was measured on
  the gold set (first place 35 to 39 of 43, MRR@5 0.868 to 0.919, 1.4 s median per search), so rerank stays optional
  (`docs/research/2026-11-15-ganho-do-rerank-medido.md`). Tests: `tests/test_code_graph_limits.py`,
  `tests/test_affected_tests.py`, `tests/test_pr_impact.py`.

## 0.9.78 - beta

- A registered project whose folder no longer exists is junk: `project_manage action=junk` lists it and the junk
  path (confirm, and the cleanup at daemon start) removes its index files, never any source file. The manifest
  (`junk-manifests/junk-<time>.json`) is written before deleting and records the project, its registration settings,
  counts, scope per view and the bytes freed. A folder is gone only when its volume root exists, so a project on a
  drive or share that is not connected is kept. Tests: `tests/test_project_admission.py`.
- The index scope skips Python virtual environments (a folder holding `pyvenv.cfg` or with `venv` in its name) at any
  depth and honors the `.gitignore` files inside the project; a folder named in the scope is still indexed. A new
  project under the system temporary folder is refused with the reason. Tests: `tests/test_scope_rules.py`.

## 0.9.77 - beta

- The Claude Code hooks Smart Tool writes name their owner and the file that holds their port: the two HTTP hook URLs
  carry `hook-origin=smart-tool` and `port-file=~/.smart-tool/data/daemon.json` (the daemon's own announcement), so the
  hook audit sees the owner and a managed port instead of a literal one, and the daemon's port move rewrites the URLs
  with the parameters kept. An older entry shows as outdated and the update rewrites it. Tests:
  `tests/test_endpoint_sync.py`.

## 0.9.76 - beta

- A project is only the folder where the agent session started. A new project is refused, with the reason and nothing
  indexed, when its folder is a drive root, a personal folder (home, Desktop, Documents, Downloads and the OneDrive
  copies), a system folder, application data, a hidden tool folder in the home folder, a build or dependency folder
  (`bin`, `obj`, `node_modules`, `.git`) or a Java home. A subfolder of a registered project or of a Git repository is never a project of its own: it
  resolves to the project or the repository, and a subfolder of the session's own folder resolves to that folder. Moving
  a project (`relocate`) to a refused folder is refused too, and the setup audit skips the junk projects. The daemon learns the session's folder from the hook
  `cwd` (first one wins) and, when it is known, indexes only that project from the session. A folder the agent merely
  navigated to never becomes a project, and a raw search of such a folder runs natively instead of being redirected.
  Registered projects always pass. Copilot has no hook route, so only the folder rules apply there.
- `project_manage action=junk` lists the registered projects that were never projects (a refused folder, a folder of
  projects, a subfolder of a repository or of another project); with `confirm=true` it unregisters them and deletes their
  index files, never the project's own files, and writes a manifest (`junk-manifests/junk-<time>.json`). The daily
  cleanup applies the same test at daemon start. Research: `docs/research/2026-11-13-projeto-de-origem-da-sessao.md`.
  Tests: `tests/test_project_admission.py`.

## 0.9.75 - beta

- The disk space card of each project marks the stale views itself: a view that is not pinned or active and was not
  updated for 30 days shows "Stale" in its Protection column, and a "Stale views" total gives their size and count. The
  inventory (`project_manage action=storage`) carries `stale` per view plus `stale_bytes` and `stale_after_days`, using the
  same test as the daily cleanup (`project_storage.stale_view_ids`). The card's note now says the daily cleanup removes
  stale views instead of "Cleanup is manual". No notification is sent for it. Tests: `tests/test_storage_auto_cleanup.py`.

## 0.9.74 - beta

- The agent's browser (the Playwright MCP server Smart Tool registers) is marked by its User-Agent, which ends with
  `SmartToolAgentBrowser`, instead of the `X-Smart-Tool-Agent-Browser` header. Any header added to every request made
  each cross-origin `fetch` and every web font from another origin send a CORS preflight, and servers that do not allow
  that header refused it: the product page showed 8 console errors in the agent's browser and lost its fonts. The browser
  sets the User-Agent itself, so it reaches navigations, redirects and subresources without a preflight, and the daemon
  still refuses the agent's browser on every path, `/setup` included. `--blocked-origins` was not used: Playwright MCP
  documents that it does not apply to redirects. Test: `tests/test_browser_control.py` (a redirecting page that fetches
  from another origin answered like a font CDN).

## 0.9.73 - beta

- Once a day (first pass 10 minutes after the daemon starts) the daemon removes, in each registered project without a
  running job, the index views that are not pinned and were not updated for 30 days (`project_storage.auto_cleanup`). It
  goes through the manual cleanup's own preview and commit, so every protection of `cleanup_commit` applies; a refused
  project is kept and logged. A removed view is rebuilt from the cached vectors when its branch is indexed again. Tests:
  `tests/test_storage_auto_cleanup.py`.
- The local embedder and the gateway models listings go through the shared model protections (circuit, in-flight cap,
  `Retry-After`, the model health table), like the gateway calls. Tests: `tests/test_local_embedder.py`,
  `tests/test_model_health.py`.
- The usage meter counts calls per purpose by hour (`usage_hourly`), so the 24 h window of the setup screen covers the
  last 24 hours instead of following the UTC day.
- Product page: larger body text, 44 px touch targets, a labelled tool group, a favicon file, and the product video
  rebuilt with the default voice and a window frame without an address bar. `release/pages.py` no longer publishes hidden
  folders of `site/` (tool state such as `.token-guard`). The release notes section lists the three latest versions it
  claims (it listed twelve), and `release/pages.check_site` refuses to publish otherwise. Tests:
  `tests/test_site_quality.py`, `tests/test_pages.py`.

## 0.9.72 - beta

- A Smart Tool hook entry that is absent from the client's config is no longer reported `missing` when the Skill Manager holds
  an item of Smart Tool back: `client_hooks.inspect` asks `skill-engine query --owner smart-tool --json` (through the `cli.json`
  pointer in `SKILL_ENGINE_HOME` or `~/.skill-engine`) and answers `waiting_approval` for a quarantined or held item and
  `update_held` for an approved copy whose new version waits; the settings page shows "Waiting for approval" and "Update held",
  and the notice to the agent says there is nothing to install. Without the Manager, or with items active or absent, the
  state stays `missing`; a failed query shows as the hook being unreadable. Tests: `tests/test_hook_manager_state.py`.

## 0.9.71 - beta

- `npx @allansantos-dev/smart-tool@0.9.71 uninstall [--target DIR] [--keep-data]` (`python uninstall.py`): silent uninstall that
  removes what the install and the agent-side setup added: tray and daemon, logon task, Smart Tool's hook entries
  (`client_hooks.remove`, `audit_remove`), the `smart-tool` MCP entry (`endpoint_sync.unregister`) and the `playwright`
  entry Smart Tool registered (`browser_control.unregister`), the program folder and `~/.smart-tool`. Projects are never
  touched; the exit code is 1 when a step fails. Tests: `tests/test_uninstall.py`.
- `install.py` and `uninstall.py` refuse to run (`paths.refuse_overridden_folders`) when USERPROFILE or LOCALAPPDATA differ from the
  folders Windows reports, because the logon task, the process table and the registry they act on are shared with the real
  installation. The release gate runs the tests that read `.github` from the repository, not from the installed copy.

- A redirected search (the hook that answers the agent's Grep/Read) no longer waits behind an index update of the same
  project: it answers from the last ready index plus the files read from disk, so a reindex never makes the hook fail.
  Searches and index updates are counted apart (a queue of one never rejects the other; the message names which is
  full), and a search waiting for a folder runs before the index updates queued for it. Tests:
  `tests/test_interactive_priority.py`, `tests/test_warm_search.py`.
- `setup_audit` reads the MCP servers a Claude Code plugin declares in `.claude-plugin/plugin.json` (inline object or a path
  to a JSON file), not only its `.mcp.json`: 23 `hook_unknown_server` errors reported for a plugin whose hooks call its own
  server were false findings. Tests: `tests/test_setup_audit.py`.

## 0.9.70 - beta

- `project_manage list` no longer fails as a whole when a registered folder was deleted inside a Git repository (a removed
  worktree): that project shows as `unavailable` with "The project folder no longer exists", and `status` on it says so.
- A search of a folder that holds other registered projects names each one (files indexed, `project_root` to search it),
  because each keeps its own index and its files are not in the outer results. `project_manage status` with a path inside a
  registered project answers for the deepest project that holds it and returns `resolved_from`.
  Tests: `tests/test_nested_projects.py`, `tests/test_agent_efficiency.py`.

## 0.9.69 - beta

- `smart_search` answers leaner by default: `detail=compact` cuts each excerpt to whole lines within 240 characters (was 500)
  and leaves out the usual values of `ranking` (`rerank`), `location_kind` (`source_line`) and an empty `symbols`; path:lines,
  score and name:line symbols stay, and the ranked places are the same. `detail=full` returns the previous answer. Measured on
  8 fixed queries with `tests/search_size_probe.py`: see `docs/research/data/search-size-before.json` and `-after.json`.
  Test: `tests/test_search_detail.py`.

## 0.9.68 - beta

- A routed search is answered, not denied, when the host sends no `tool_use_id` or the query cannot be read from the
  command: the Smart Tool answer goes into the call's context (Codex shell: the command prints it) and, without an
  answer in time or without a query, the context names the exact `smart_search` call. `deny` stays only for edits the
  docs and comment rules require redone.
- Another tool's marked block in Codex's `config.toml` survives Smart Tool's writes byte for byte. The in-place edit shipped in
  0.9.67 is now covered for the hook approval record too (`tests/test_codex_audit_hook.py`), the `set_codex_disabled`
  docstring describes the one-line insert, and `docs/research/2026-11-08-codex-config-marker-who-rewrites.md` lists every
  writer of that file and the isolated proof that none of Smart Tool's current paths drops the marker. No behavior change.

## 0.9.67 - beta

- The idle daemon no longer rewrites its own registry in a loop. The folder where Smart Tool keeps its state was a
  watched project: every registry commit raised file events whose handling wrote the registry again (about 1,300
  events and 570-700 writes of 60 KB per 120 s). That folder is never watched, reconciled or noted
  (`project_monitor.holds_own_state`), SQLite `-journal`, `-wal` and `-shm` files, Office lock files (`~$*`) and unfinished downloads (`*.crdownload`, `*.part`) are transient (`index_scope.py`), the
  event batches of one debounce window are recorded in a single registry write, and a quiet tick dispatches ready jobs
  without listing every project (`project_monitor.py`, `tests/test_monitor_io.py`). Measured with
  `tests/daemon_idle_io_probe.py` on the same registry copy, 75 watched projects, idle: 1.068 to 0.263 MB/s read and
  0.393 to 0.071 MB/s written; `note_changes` calls 346 to 54. Note: `docs/research/2026-11-08-daemon-idle-disk-load.md`.
- The project registry no longer runs with `secure_delete=ON`: it holds folder paths and change notes, no content or
  secrets (the indexes keep it), and SQLite documents that option as zero-filling every freed page, extra I/O it leaves
  off by default. `project_store.all_projects` is read from disk again only after a write by the process or a change of
  the file: the monitor listed the whole registry (about 565 KB) every 5 s, which was nearly all of the idle read. A
  project whose index was last updated more than 7 days ago gets no folder watcher and is reconciled every 15 minutes;
  its first update gives it a watcher again. A project whose folder no longer exists is marked `unavailable` once instead
  of on every 5 s pass, and a start no longer rewrites `watch_backend` that already holds the right value
  (`project_store.py`, `project_monitor.py`, `tests/test_monitor_io.py`).

## 0.9.66 - beta

- A daemon that starts while its port is busy retries that port for a few seconds, re-checking `/health`, before it
  moves to the next candidate. A restart that overlapped the shutdown of the old daemon, two starts at once or a
  loaded machine used to move the daemon to another port and rewrite the client files, leaving open Claude Code
  sessions calling the old hook address (`smart_tool_daemon.py`, `tests/test_endpoint_sync.py`). The port preferred
  at start also reads the Codex MCP address when Claude Code holds none (`endpoint_sync.py`).
- `daemon.json` is written whole (temporary file and replace) and a daemon removes it at exit only when its `pid` is
  the one recorded, so an old daemon closing late no longer erases the announcement of the new one.
- The launcher and the installer take a daemon as up only when `/health` answers `status: ok`, not on any HTTP 200
  from another program that now holds a stale port (`daemon_launcher.py`, `install.py`). The launcher waits up to
  20 s for a start, enough for the port retry.
- README: the setup address and the port rule describe `daemon.json`.

## 0.9.65 - beta

- An entry paragraph of `functional.md` and `simple.md` records the code it was written for (`code="..."` in its
  marker): when the body of the function changes under the same signature, `action=docs check=true` reports
  `prose_stale` and the validation fails the markers check. Before, a paragraph describing old behaviour passed both
  with score 100. Empty the block and run `write_prose=true` again, or rewrite it by hand and delete the stamp
  (`doc_scope.py`, `doc_validate.py`, `doc_prose.py`, `tests/test_doc_scope.py`, `tests/test_doc_prose.py`).
- The code graph records a function handed over as a value (callback, thread target, signal handler, dispatch table,
  `http.HandleFunc` handler) as a `reference` edge, in Python and Go. Dead-code candidates drop the functions used this
  way or by module-level code, and unnamed `callback`/`anonymous` functions: on three real projects the list went from
  13 to 5 and from 18 to 4, every removed one a real use (`code_graph.py`, `code_graph_go.py`, `doc_insights.py`,
  `tests/test_code_graph_limits.py`, `tests/test_code_graph_go.py`, `tests/test_doc_insights.py`).
- `write_prose=true` rejects a paragraph that is not in English and asks again with the reason; the instruction also
  tells the model to describe only what the context shows, not a behaviour guessed from the names of the functions it
  calls, and not to open with "This feature". In the measured run 8 of 242 written paragraphs were in Portuguese
  (`doc_prose.py`, `tests/test_doc_prose.py`).
- The calls of `write_prose=true` are counted in the usage meter under the `docs` purpose of the project
  (`usage_meter.py`).
- A model failure is blamed on the role that made the call: when the docs model and the router model are the same model,
  a timed-out `write_prose` call warned "router_model failed" and the setup screen counted it under the router
  (`model_health.py`, `tests/test_model_health.py`).
- `write_prose=true` accepts a paragraph whose code span holds angle brackets, such as `logs/<name>.log` copied from a
  docstring: it was rejected as HTML on every attempt (`doc_prose.py`, `tests/test_doc_prose.py`).
- Line numbers in `docs/scope` stay right in files with a form feed or other line separators Python's `splitlines`
  splits on (`doc_check.py`, `doc_extras.py`, `tests/test_doc_check.py`, `tests/test_doc_extras.py`).
- The validation notes, instead of failing, a manifest command that runs a file which is not in the repository (a build
  output such as `bin/...`) (`doc_validate.py`, `tests/test_doc_validate.py`).

## 0.9.64 - beta

- `project_manage action=docs write_prose=true` writes the empty prose blocks of `docs/scope` with the new docs model
  role (`docs_model`, "Docs model" in the setup screen, filled with Claude Haiku 5.5 when the gateway has it). Each block
  is a task of its kind (module, entry point, plain-language entry point, overview) with a fixed instruction and a
  context read from the code (docstrings, signatures, source, flow, command line, tests, manifest and README), marked as
  data the model must not obey. A paragraph is written only when every name, option and version it cites exists in the
  code and its form fits the kind; a rejected one is asked again once with the reason, then left empty and reported with
  its fix, without the model's text. A call stops after about 40 s, under the MCP client's tool timeout, and says how
  many blocks are left; the regeneration that follows validates the prose again (`doc_prose.py`,
  `tests/test_doc_prose.py`). The model was chosen by measuring seven candidates on 36 blocks of a real project each,
  judged by Claude Opus 5.5 (`docs/research/2026-11-05-modelo-e-instrucao-da-prosa.md`).
- Structured output sends Anthropic's `output_config` only to Claude models: Gemini on the `vertex_ai` route ignored it
  and answered loose text, so every structured call with a Gemini model failed (`tests/test_structured_output.py`).

## 0.9.63 - beta

- `action=docs generate=true` validates what it wrote, and `action=docs validate=true` runs the same validation alone:
  every claim of `docs/scope` is checked against the code and the report `docs/scope/validation.md` gives pass/fail per
  check with evidence, a score and the verdict (fail, pass with prose pending, or pass). The checks: anchors and
  signatures, every relative link, line numbers, callers/calls/tests against the graph, the declared coverage and the
  undocumented gaps, why each entry point is one and its flow, the scripts the manifests and `__main__` blocks run, the
  command lines, the names, options and versions the written prose cites, the tests per entry point, link labels,
  counts and the project name across pages, the glossary, navigation from the index, and the dependency versions. A
  failing validation leads the guidance of `generate` (`tests/test_doc_validate.py`).
- `functional.md` gains a "Command line" section with the commands, arguments, options, defaults and help the code
  declares with argparse (read from the syntax tree, loops over literal names expanded), and the functions a
  `__main__` block runs are entry points. Links to entry points carry their file when the name repeats, and
  `simple.md` takes the project name from `pyproject.toml`, `package.json`, `Cargo.toml` or `go.mod`.
- Go joins the code graph: functions, methods, types and interfaces with static calls resolved within the package and
  through imports, so `graph`, `affected_tests`, the duplicate check and the documentation check read Go code. The
  documentation check follows the revive `exported` rule: a doc comment must start with the declared name, and one
  that does not is reported as malformed. On a real Go project: 262 symbols and 289 calls in 0.52 s
  (`tests/test_code_graph_go.py`, `tests/test_doc_check.py`).
- `project_manage action=layers` declares the project's layers, highest first, each by path globs and annotations,
  as import-linter's layers contract, ArchUnit and dependency-cruiser define them. Without a rule it suggests one from
  folder names and annotations, with the files, symbols and calls between layers (down or against the order); a rule
  passed in `layers` is a preview until `confirm=true` saves it to `.smart-tool/layers.json` (`tests/test_layers.py`).
- `action=pr_impact` (read-only) returns a Markdown impact report of the change set against `base`: touched functions
  with their callers, documentation anchors left out of date in the changed files, and the tests to run with their
  commands; it joins `code_impact`, `affected_tests` and the documentation check and publishes nothing
  (`tests/test_pr_impact.py`).
- `action=docs generate=true` writes five more optional pages, on by default with opt-outs `hotspots`, `coupling`,
  `dead_code`, `tour` and `glossary`: hotspots (commits × lines, the method code-maat publishes), hidden change coupling
  (shared commits over average commits, bulk commits skipped, pairs that already import each other only counted),
  dead-code candidates (no static caller, or only tests), an onboarding tour of the entry points, and a glossary of the
  words in function names that also feeds `simple.md`. The `adr` page gains decision candidates from the git log (decision
  wording or a dependency-manifest change) with drafts for the latest. Without readable git history the pages say so
  (`tests/test_doc_insights.py`). No code of the GPL code-maat is used.
- `action=docs generate=true` also writes ten optional documents beside the scope, all from the code graph and all on
  by default, each with its own opt-out in `docs_extras` of `config.json` (`structure`, `coverage`, `modules`, `tests`,
  `configuration`, `dependencies`, `adr`, `flows`, `features_tests`, `index`; an unknown key or a non-boolean fails
  naming the config path): the folder structure drawn without `tree`, the docstring coverage per folder, the module
  Mermaid, the tests README linked to the functional anchors, the configuration the code reads (environment variables,
  config files, ports), the external dependencies with the licenses of the installed packages only, the decision
  record index with an ADR template, a Mermaid sequence per entry point, and the entry points × tests matrix. The flows
  and matrix pages carry signature markers, so `action=docs check=true` and the edit hook cover them. The short index
  goes between `smart-tool:index` markers in an existing `AGENTS.md` (or `llms.txt`) and is never created; regeneration
  replaces only the block and unbalanced markers fail. Every page repeats the `truncated` warning of the graph
  (`tests/test_doc_extras.py`). Measured: on Smart Tool itself 105 files, 910 KB (62 KB of them extras) in 8.0 s with
  `check` clean in 2.0 s; on a Go project with three layers 25 files, 104 KB (22 KB extras) in 1.2 s, `check` clean.
- `project_manage action=docs generate=true` writes the documentation scope to `docs/scope` from the code graph,
  without a model: technical pages by folder, or by module when a folder has more than 150 public functions, with an
  entry per public function (anchor `path::name`, signature, first
  doc line, layer, callers, calls, the tests that reach it) and a Mermaid flow of the folders by layer;
  `functional.md` with each entry point and the functions its calls reach, by layer; `simple.md`. The agent writes the
  prose between prose markers and regeneration keeps it, as terraform-docs keeps the text around its block; a file
  Smart Tool did not write is never overwritten. On a real Go project with three declared layers: 95 public
  functions on 11 pages, 16 entry points, 15 files and 71 KB in 1.2 s; on Smart Tool itself, 803 public functions on 90
  pages, the largest 53 KB (`tests/test_doc_scope.py`).
- Each documentation anchor records the signature it was generated from, like Swimm's smart tokens:
  `action=docs check=true` lists anchors whose function changed signature or is gone and links to missing anchors,
  `action=docs symbol=NAME` tells where a function is documented, and the documentation hook warns when an edit makes
  a documented entry out of date. The link lives in the documents and the query, never inside docstrings.
- The edit hook now keeps documentation in the docstring by default: `doc_mode` defaults to `require` (was `remind`)
  and the new `comment_mode` (`require`, `remind`, `off`; default `require`) blocks, among the comments an edit adds or
  changes in a code file, commented-out code, ticket, version and history tags, a loose block above a function instead
  of its docstring and a block of more than two lines inside a body. A short comment that says why, directives and
  dividers pass. Opt out with `"doc_mode": "off"` and `"comment_mode": "off"` (or Off on both cards of the setup
  screen); a setting already saved is kept, so documentation generated afterwards finds every function documented in
  place (`tests/test_comment_check.py`).

## 0.9.62 - beta

- The code graph keeps up to 100,000 symbols and 250,000 edges (calls and dependencies); before, it stopped at 8,000
  and 20,000. A real Node project already had 8,103 symbols, and a 968-file one had 17,651 symbols and 16,695 calls,
  of which the graph kept 8,000 and 6,852. The Python analyzer passes its limits to the JS/TS and Java analyzers, and
  `truncated` is set only when a symbol or an edge was really left out, including symbols of several languages that
  fit one by one but not together; before, `counts.symbols` could report 8,190 for a project with 17,651
  (`tests/test_code_graph_limits.py`).
- The Java analyzer starts in 0.2 s instead of 1.1 s. java-parser reaches chevrotain's sources and lodash one module
  file per function, 744 files read on every run; with Node's `module.registerHooks` the analyzer loads chevrotain's
  own bundle and lodash's single file instead, with byte-identical output on 167 and 199 real files (36 files: 1.76 s
  → 0.84 s; 199 files: 6.91 s → 3.80 s). A Node without `registerHooks` loads java-parser as published.
- Duplicate and documentation checks analyze many TypeScript or Java files in one analyzer run per language instead
  of one run per file (`doc_check.analyze_files`): 36 Java files took 28.7 s before.
- A search in a folder of the system's temporary folder runs natively unless a registered project holds it. The
  session folder used to count as a project there, so the redirected `smart_search` registered and indexed a copy
  made for a measurement or a build (`tests/test_router.py`).

## 0.9.61 - beta

- Old Camoufox builds leave the user's cache. camoufox 0.5.6 installs each build in its own folder and never deletes
  the previous one, so the cache grew by about 2.5 GB per build (8.2 GB on this machine, 2.5 GB of it in use). After
  an update has been verified, the installer runs `web_adapters/browser/prune_camoufox.py`, which deletes the builds
  of the active build's repository older than the active one and logs each removal with its size and the total freed.
  It removes nothing when `pinned` is set in Camoufox's `config.json` or no build is active, and never touches the
  active build, a newer one or another repository's. Each folder is renamed to a hidden name in `browsers/` before it
  is deleted, which Windows refuses while a file inside is open, so a build in use is kept whole and logged; a
  deletion cut short is finished on the next run. A failed pruning is reported and the update stays
  (`tests/test_prune_camoufox.py`, `tests/test_install_legacy.py`). Research:
  `docs/research/2026-11-04-camoufox-cache-pruning.md`.

## 0.9.60 - beta

- A new `package-lock.json` reaches every install. `install_runtime.py` ran `npm ci` only when a parser file was
  missing, so an install that already had them kept the old TypeScript, java-parser, Angular compiler and Playwright
  MCP. After `npm ci` succeeds it now records the lock's SHA-256 in `node_modules/.smart-tool-lock.sha256`; a lock
  that differs runs `npm ci` again, and `install_runtime.py --check` reports `node_packages: missing`, so an update
  runs the dependency step for an install whose packages came from another lock, including one installed before this
  version (`tests/test_install_runtime.py`). npm's own `node_modules/.package-lock.json` is not compared, because npm
  ignores it whenever another tool touched the tree.
- A newer Camoufox browser build for the same library version arrives on every update. Since 0.9.59 an update whose
  dependency files did not change skipped `fetch_camoufox.py`, so a new build reached an install only when one of
  those files changed. When the dependency step is skipped, the installer now runs `fetch_camoufox.py` before stopping
  the service. Camoufox compares the active build with the newest supported release, downloads a newer one into its
  own folder and switches to it only after the SHA-256 check, so the running browser keeps its files and the stop
  window does not grow. A failed download ends the update before anything was stopped or copied
  (`tests/test_install_legacy.py`).

## 0.9.59 - beta

- An update keeps open Claude Code sessions connected. The installer ran pip and `install_runtime.py` while the
  service was stopped, about 48 s on a current machine, and Claude Code stops reconnecting after 5 attempts (about
  15 s), so every open session lost Smart Tool until `/mcp` (33 times in Claude Code's logs from 2026-10-02 to
  2026-11-04). After a completed update the installer records a SHA-256 of the files that decide the dependencies
  (`requirements.txt`, `install_runtime.py`, `node_locator.py`, the Node `package.json` and `package-lock.json`, the
  browser `requirements.txt`, `fetch_camoufox.py` and `ranged_download.py`) in `.dependencies.sha256`; the next update
  whose files match skips that step and says so. A changed file, a missing record or a missing venv runs it as before,
  and an update rolled back after the step leaves the old record (`tests/test_install_legacy.py`).
- A restart keeps the port the clients already know. The service tried the default port first, so a restart after
  it had moved to another port went back to the default and cut every session still on the other one; it now tries
  the port in the clients' configuration first, then the default, then any free port (`tests/test_endpoint_sync.py`).
- A search inside `$(...)` or `` `...` `` is judged in the folder its segment runs in. The redirect hook decided every
  substitution of a command with the folder at its start, so `cd outside; echo $(grep -rn x .)` was redirected as a
  search of the session folder, and a `cd` inside a substitution moved the commands after it; a substitution is now
  decided with the state of its own segment, and its `cd` stays inside it (`tests/test_router.py`).
- The test files can run in one process (`python -m unittest a b ...`, as the `affected_tests` command suggests).
  Classes replaced functions of shared modules in `setUpClass` without restoring them, and the gateway tests left a
  user adapter folder behind, so 21 tests failed and 8 errored together while each file passed alone; the
  replacements now go through `mock.patch.object` with a class cleanup (`tests/_env.py`, `patch_for_class`).
- `server/discover`, which Claude Code 2.1.316 sends before `initialize`, keeps its JSON-RPC -32601 answer: the
  daemon speaks protocol 2025-06-18, and a client that gets any error other than -32022 falls back to `initialize`, as
  the protocol revision that defines the method asks (`tests/test_mcp_transport.py`).

## 0.9.58 - beta

- Claude Code no longer drops the Smart Tool connection while the service is up. `GET /mcp` and `DELETE /mcp` answer
  405 with `Allow: POST`, as the MCP Streamable HTTP transport allows for a server with no server-initiated stream and
  no client-ended sessions; they answered 404, which the MCP SDK client treats as a broken connection: Claude Code's
  logs held two `Failed to open SSE stream: Not Found` per connection, 4,838 between 2026-10-02 and 2026-11-04, and the
  connection was later closed "with errors" and reopened. A DELETE elsewhere answers 404 instead of 501
  (`tests/test_mcp_transport.py`).
- A tool call longer than a minute reaches Claude Code. Claude Code aborts an MCP request whose response has not
  started within 60 s, so a long `web_search`, `web_fetch` or `smart_scout` ended in `The operation timed out.` (202
  times in the same logs). A `tools/call` from a client that accepts `text/event-stream` and still running after 10 s
  is answered as an SSE stream: headers at once, a comment every 15 s, and the result as its only event. A faster call,
  or a client that does not accept SSE, gets the single JSON body as before (`tests/test_mcp_transport.py`; diagnosis
  in `docs/research/2026-11-04-mcp-client-drops.md`).

## 0.9.57 - beta

- Codex runs Smart Tool's hooks with no `/hooks` step. Installing or updating the Codex redirect hook or the
  session-start hook also records the approval of the new definition in Codex's `config.toml`, as `/hooks` does: the
  `trusted_hash` Codex computes for that handler, written after a backup with every other line left as it was, and
  read back before the step reports success. The new entry takes the place of the old one, so the other hooks keep
  their index and their approval; turning the session-start hook off carries the approval of an approved hook that
  moves up to its new index. When the installer points the hooks at a new install folder, each Smart Tool hook that
  was approved keeps its approval. A Codex entry that is current but not approved shows as outdated (session-start
  hook: "Not approved in Codex"), and updating records the approval. A `config.toml` that is not valid TOML stops the
  step before `hooks.json` is written (`tests/test_codex_audit_hook.py`, `tests/test_install_legacy.py`).
- `project_manage action=install_hook_preview` returns the `plan_id` that `action=install_hook` takes, as its
  description says; it returned the identifier under `token`, so an agent could not finish the update.
- Two hook steps in the same second (updating the redirect hook, then the session-start hook) keep separate backups:
  the second gets a numbered name instead of overwriting the first, which holds the file as it was before both.

## 0.9.56 - beta

- Every command hook Smart Tool writes ends with `--hook-origin=smart-tool`: the Codex redirect hook
  (`hooks/pretool_router.py --client codex`) and the session-start hook (`hooks/session_audit.py`) in Claude Code and
  Codex. The command line then names its owner under the hook origin convention the other local projects follow. An
  entry written by an older version shows as outdated on the setup page, and updating it or turning it off takes out
  the unsigned and the signed form alike, so no second entry is left. In Codex the signed entry waits for approval in
  `/hooks` like any changed hook. Claude Code's redirect hooks are HTTP entries and have no command line to sign
  (`tests/test_codex_audit_hook.py`).

## 0.9.55 - beta

- The agent learns about the problems of the project it works on, and the user is not notified about them. The first
  Smart Tool call of a session in a project (`smart_search`, `smart_scout` or `project_manage` with that
  `project_root`) carries, after its answer, a short note: the project, its setup audit error and warning counts, the
  checks that found them and the `project_manage action=setup_audit mode=last` call that shows each one with its fix.
  Once per session and project (a subfolder counts as its project); a clean or missing report adds nothing; a stored
  report that cannot be read is told with its cause; nothing is fixed on its own. The tray no longer raises a Windows
  notification per project for new audit findings, and the session-start hook now carries only the update notices
  and the redirect proposals, so the note is not given twice (`tests/test_session_audit.py`,
  `tests/test_tray_notices.py`).
- A push to `main` no longer holds the only self-hosted runner waiting for npm to list a version the tag's Release
  run has not published yet: the Pages workflow checks npm once on a push and skips publishing when the version is not
  listed (the Release run republishes the page), and waits only when dispatched (`tests/test_pages.py`).

## 0.9.54 - beta

- A folder whose subfolders are projects is not indexed as one project. When it has no `.git` of its own and two or
  more subfolders are registered projects or Git repositories, `smart_search`, `smart_scout` and `project_manage
  action=register` fail naming those subfolders and asking for one of them as `project_root`; such a folder already
  registered is unregistered and its index removed when the daemon starts. A project registered inside another is left
  out of the outer one's scope, so the same files are no longer indexed twice; at its next update the outer index drops
  their chunks from the current Git view and from the other views kept for that folder, compacting each view left
  mostly free (`tests/test_disk_waste.py`).
- A folder of the indexing scope that was deleted no longer fails every indexing attempt of the project: it is left out
  and the rest of the scope is indexed. A folder that cannot be listed fails naming it and the reason
  (`tests/test_disk_waste.py`).
- A file whose date or size does not fit SQLite's 64-bit integer (a date past the year 2262) no longer fails every
  indexing attempt with `OverflowError`: it is skipped by name with a `daemon.log` line saying how to index it, and the
  rest of the folder is indexed. An index left with the journal of a write the daemon did not finish is rolled back on
  the next read, with a log line, instead of failing as read-only on every attempt (`tests/test_disk_waste.py`).
- Disk left behind. A replaced index generation is no longer kept as `.previous.sqlite3` (nothing read it). An index
  that lost at least 8 MB and a quarter of its pages to removed files is compacted (FTS optimize and `VACUUM`) after the
  update. When the daemon starts it removes write temporaries orphaned by a crash, generations under construction
  untouched for 7 days, the old `.previous` copies, the index files of folders that are not registered and saved graphs
  of views that no longer exist; a registered folder it cannot list is logged and the rest of the cleanup goes on. The
  installer removes `SmartTool.bak-*` and `.smart-tool-backup-*` copies next to the installation after the new version
  is installed. `project_manage action=remove` reports the files and bytes it removed
  (`tests/test_disk_waste.py`, `tests/test_graph_cache.py`).

## 0.9.53 - beta

- An update started in the first minutes after a release finds it. The update screen and the manual command in the
  update notices run `npx --yes --prefer-online @allansantos-dev/smart-tool@<version> install`: without
  `--prefer-online`, npm answered from the version list in its cache, fetched before the release, and the update ended
  in `npm error code ETARGET ... No matching version found` although the tray had already seen that version on npm
  (`tests/test_update_splash.py`, `tests/test_update_check.py`, `tests/test_node_locator.py`). The README and the
  wrapper usage text (`npx @allansantos-dev/smart-tool`) say so for an update by hand.
- The product page is published only once npm lists the version it shows: `release/pages.py wait-npm` reads the
  registry until the version in `version.py` is there (up to 60 min, then the Pages job fails) and runs before
  `publish`. The page used to go live from the push to `main` and right after the release pushed the package, minutes
  before npm served it, so its pinned install command ended in "No matching version found" (`tests/test_pages.py`).
- `tray.log` and `notice-actions.log` keep one previous generation (`.1`) past 256 KB and write each entry on one line:
  the link a toast button hands to `notice_action.py` can no longer add lines of its own. A Windows notification the
  update window could not show is also written to `update.log`, not only to the window that closes by itself
  (`tests/test_tray_notices.py`, `tests/test_model_upgrade.py`, `tests/test_update_splash.py`).

## 0.9.52 - beta

- Actionable setup audit. Every finding of `setup_audit.py` carries an `action`: the file and edit, the command to run
  or the sign-in step per harness. `mode=last` prints it as `- Fix: ...`, and a stored report without fixes fails loud
  naming the `mode=run` that replaces it; the daemon also runs a new audit 120 s after it starts. The SessionStart hook
  puts the project's counts, the top three errors and warnings with their fixes and the call that lists them all in the
  agent's `additionalContext`, with the rule that the agent applies a fix only when the user agrees. The user gets no new
  notice (`tests/test_setup_audit.py`, `tests/test_session_audit.py`).
- Redirect proposals decided by an agent: `project_manage action=redirect_proposals` lists the pending proposals ranked
  by how many commands in the history each one would have matched; `action=redirect_decide` accepts, rejects, removes or
  turns them into `instruct`, a new mode where the call runs and the agent gets a tip naming the `smart_search` call
  that answers it (never the model-written reason; a background shell call gets no tip, as a background call is never
  redirected). Decisions are marked as made by an agent in the setup screen, which
  now also offers "Tip only" (`tests/test_block_patterns.py`, `tests/test_transparent_redirect.py`).
- An update now confirms the version it installed. `install.py` checks that the daemon it started reports the version
  being installed (`/health` now carries `version`) and restores the previous version otherwise; `--expect-version`
  refuses a package that is not the requested version before touching anything. The update screen passes the version it
  announced and reads the installed `version.py` afterwards: it reports success only when that is the announced version,
  and a failure names the version really installed. The tray's Update entry asks npm again on each click, so a release
  that came out after the last check is the one installed (`tests/test_update_splash.py`, `tests/test_install_version.py`).
- The README and the site show the install command pinned to the current version, and `release/pages.py` refuses to
  publish when either one does not; the installer's usage text and the README no longer say to update with `@latest`
  (`tests/test_pages.py`).

## 0.9.51 - beta

- The automatic update installs the version the tray announced (`npx --yes @allansantos-dev/smart-tool@<version>
  install`) instead of `@latest`. With `@latest`, npx could reuse an older package left in its cache and install that,
  moving the install back a version. The update notices given to the user and to agent sessions ("To update now,
  run: ...") name the same pinned command, and the update screen refuses to start without the version to install
  instead of falling back to `@latest` (`tests/test_update_splash.py`, `tests/test_update_check.py`).

## 0.9.50 - beta

- Windows refused the setup-audit toast of a project whose path made the toast tag longer than 64 characters
  (`ToastNotification.Tag` limit since the Creators Update); before 0.9.49 that refusal became a second notification
  "Could not show a Smart Tool notice". `toast_notice.show` now fits a longer tag to 64 characters (its start plus a hash
  of the whole, so each project still replaces its own toast), and each notice in `_show_notices` is shown on its own: a
  refused one goes to `tray.log` and the next ones are still shown. The toast script no longer writes PowerShell's
  progress records, so a refusal in the log reads as the error itself (`tests/test_tray_notices.py`).

## 0.9.49 - beta

- No more "Could not show a Smart Tool notice: [WinError 10061]" right after logon. The tray's notice loop asked the
  daemon at once, using the address of the previous run from the registry, before the daemon was listening, and turned the
  refused connection into a notification. Now a daemon that is not accepting connections yet (or no address yet) is asked
  again every 15 s without showing anything; any other failure is written to `tray.log` in the data folder, once per
  message, never shown as another notification. The same boot ordering applied to the update check: with no network yet
  at logon it waited 24 h for the next try; it now retries every 5 min until npm answers (`tests/test_tray_notices.py`).

## 0.9.48 - beta

- Smart Tool spawns far fewer Git processes. A Git view (`index_views.describe`, `pin`) is now resolved once per
  repository and reused while the files that define it (HEAD, index, logs/HEAD, packed-refs, the branch ref) have not
  moved: a stat of five files instead of three `git.exe` per call, also for `fresh` and `pin`. Concurrent callers of the
  same repository share one resolution. A checkout or commit still changes the stamp, so it is detected and
  `assert_current` still discards a result computed on another branch (`tests/test_view_sharing.py`).

## 0.9.47 - beta

- The update window names the browser check ("Checking the browsers…") while the installer verifies Camoufox and
  Chromium, the longest step of an update; before, it kept saying "Preparing Python…" until the end.
- Update notifications carry a button. "Smart Tool updated from X to Y" opens what changed (the product page); a failed
  update, on the update window's toast and on the tray's notice at the next start, opens the update log. Both are
  fixed actions of `notice_action.py` (`open-changes`, `open-update-log`), never a link taken from the toast.

## 0.9.46 - beta

- The interface speaks Portuguese and English. It follows the Windows display language (any Portuguese shows Brazilian
  Portuguese, anything else English) until the user picks one: a globe button (PT/EN) in the header of the settings,
  projects and map pages, and an "Idioma / Language" submenu in the tray, both saved as `language` in the config. The
  settings and projects pages, including the text their scripts write, the tray menu, tooltip and notifications, the
  Windows toasts, the folder picker and the update screen are translated; agent-facing text (tool answers, hook
  messages) stays English. English is the catalog key (`locales/pt-BR.json`, read by `i18n.py`); the pages translate
  their rendered text in the browser, and `tests/test_i18n.py` fails when a visible string has no entry.
- Updating never opens a console window. "Check for updates" now says "Checking for updates…" in a Windows notification,
  and an update shows its own small window with no buttons (`update_splash.py`): the version change, the current step
  (downloading, copying files, installing dependencies…) and the result, in the interface language. The install command
  runs with no console, so npm, the installer, pip, PowerShell and schtasks share one hidden console; its output goes to
  `~/.smart-tool/data/update.log`, and a failed update says so on the screen and in a toast with the log path.
- The tray menu no longer flashes console windows when it opens: its "Start with Windows" check ran `schtasks` from the
  window-less tray without `CREATE_NO_WINDOW`.
- The tray tells "Smart Tool updated from X to Y" also when the daemon started first after the update: both record the
  new running version, and the tray keeps its own marker (`tray_told`) instead of needing to be the one that found it.

## 0.9.45 - beta

- The Playwright MCP server starts on first use. What the clients register is now `lazy_mcp_proxy.py` around
  the real command: it answers `initialize`, `ping` and `tools/list` from the handshake the setup probe saved
  (`playwright-mcp-handshake.json`) and starts the Node server on the first other request, replaying the client's
  handshake to it, then passes everything through and kills the server's process tree when the client closes. Before, each
  Claude session started its own Node server (about 97 MB of commit) whether or not it opened a browser. A missing or
  broken cache fails loudly (exit 2, reason on stderr), never as an empty tool list; the heal at startup also checks the
  real server's executable. Tests in `tests/test_lazy_mcp_proxy.py` and `tests/test_browser_control.py`.
- Web searches record who asked. Each provider call (`web-search-health.jsonl`) and each research record
  (`research-metrics.jsonl`) carries `requester` (`client`, `mcp_session`, `session`, `project`, `source`): the PreToolUse
  hook, which gets the Claude Code session and folder, now also matches `web_search` and `web_fetch`, and the MCP call
  claims that note by tool and arguments. Without the hook (Codex, or a hook not yet updated) only the client and the MCP
  session are known and `source` is `none`. A redirected native WebSearch/WebFetch is attributed from the hook payload,
  and `integration-metrics.jsonl` carries the same field. The query text is stored nowhere new. Tests in
  `tests/test_requester.py`. The startup heal also rebuilds a registration that still starts the Node server directly or
  whose handshake cache is gone, and the proxy gives up on a real server silent for 60 s on its first `initialize`.
- The resident search browser's exit after 300 s without requests is now covered by a test that runs the real service
  loop with a stub browser (`tests/test_browser_idle.py`); the value is unchanged.

## 0.9.44 - beta

- New tool `read_document`: a PDF, Word, PowerPoint or Excel file read as compact text, a range at a time. The answer opens
  with the type, size, page, slide, sheet or part count and the estimated tokens of all the text, then the text of the
  `range` asked for (`3`, `3-5`, `7-`, `-4`, `1,4-6`, a sheet name) up to `max_chars`, with a `next:` line to continue;
  `info_only` returns just the facts. PDF pages are compacted (ligatures, hyphenated line ends, wrapped lines); a docx is
  markdown (headings, lists, GFM tables, notes, headers) in parts of about 6,000 characters, since it has no fixed pages;
  a slide carries its speaker notes; a sheet is one tab-separated line per row with cached formula values. A scanned PDF,
  a password, a corrupt or hostile file and a range outside the document fail with the reason. Opt-in: the native Read is
  not redirected and the tool is not loaded upfront (the server instructions say to load it with ToolSearch). No new
  dependency; the extractors of the index now return their units (`pdf_pages`, `pptx_slides`, `xlsx_sheets`) and the
  indexed text is unchanged. Sources and the measurement in `docs/research/2026-10-30-read-document.md`; tests in
  `tests/test_read_document.py`.

## 0.9.43 - beta

- The session-start audit report (Claude Code and Codex) is also given after a compaction and after a fork, the two
  starts that drop the earlier context; an installed hook shows as outdated until "Update hook" on the setup page, and
  Codex asks for approval again in `/hooks`. The index scope prompt names PPTX, XLSX and PDF next to DOCX.

## 0.9.42 - beta

- Presentations and workbooks of the project are searchable. `.pptx` text comes out per slide under `[slide N]`, with the
  speaker notes under `[notes N]`; `.xlsx` per sheet under `[sheet NAME]`, one tab-separated line per row, cached formula
  values (nothing is calculated), shared and inline strings resolved. They go through the same zip and XML guards as
  `.docx` and `.pdf` (10 MiB, 2000 entries, no encryption, no DOCTYPE or ENTITY, 8 MiB of XML, 1 MiB of text), plus 100,000
  rows and 16,384 columns for a workbook; a corrupt, hostile or oversized file is skipped with the reason and the rest of the
  project is indexed. `document_text.VERSION` is 3: `.docx` and `.pdf` already indexed are read once more. Measurement
  before and after in `docs/research/data/office-probe-*.json`; tests in `tests/test_office_index.py`. A CSV of 1 MiB is
  indexed and searched in 4 ms; one of 20 MiB is refused as `over size limit` in the index stats, without stalling.
- The session-start audit report works in Codex. The Setup audit page turns on the SessionStart hook for Claude Code or
  Codex (preview, confirm, backup, remove only ours); Codex runs a new hook only after you approve it in `/hooks`, so the page
  shows "installed, waiting for your approval in /hooks" until the approval is found in `config.toml`, and the first-search
  audit line keeps showing until then. Research with the primary sources in
  `docs/research/2026-10-27-codex-sessionstart-hook.md`; tests in `tests/test_codex_audit_hook.py`.
- Review fixes: a workbook cell reference past column XFD, a negative shared-string index, a corrupt deflate stream and
  a newline in a sheet name no longer escape as `MemoryError`, `zlib.error`, a wrong text or a forged `[sheet ...]` line;
  the tests of the Codex hook ignore `CODEX_HOME` and `CLAUDE_CONFIG_DIR` so they never write outside their temporary home.

## 0.9.41 - beta

- Far fewer calls to the embedding and rerank models. Measured on a real machine (24 h): 8303 embedding and 1473 rerank
  calls, 0.3% of them failing; the volume came from four places, all cut: (1) an indexing job no longer embeds a fixed
  text to learn the vector size when the index already stores it for the same model (1300 calls a day); (2) embedding
  batches carry up to 128 chunks and 120,000 characters instead of 32,000 characters (3.8 chunks per call before); a
  request the gateway refuses for its size is split in two halves once; (3) one rerank call per search instead of one
  per block (code, test, doc); the blocks keep the order the separate calls gave; (4) a project in `eager` mode whose
  files change all the time waits longer between jobs (60, 120, 240, 480 up to 900 s, back to 60 s after a quiet
  period), and `*.tmp`, `*.bak`, `*.swp` and `*~` files no longer mark a project as changed or enter the index.
  Measurement before and after in `docs/research/data/call-volume-*.json`, findings and sources in
  `docs/research/2026-10-27-excesso-de-chamadas-embed-rerank.md`. Tests in `tests/test_call_volume.py`.
- A model that answers 429 or 503 three times in a row opens a circuit for 30 s: calls to it fail at once and the search
  answers from the lexical index with the usual warning, instead of repeating requests. At most 6 requests are in
  flight per model. Rerank and the model check wait the gateway's `Retry-After` (or a jittered exponential delay) before
  asking again, like embeddings.
- The setup Models page groups the failures by type (429, 503, other 5xx, timeout, connection, authentication, other):
  one row per type and role with the count, first and last time, one sample message, and the latest 20 lines on
  expand. The summary shows the calls per purpose (indexing, query, rerank, model check). `dependency_mode` has its own
  card in the setup rules.
- The dependency notice also reads `requirements*.txt` (PyPI, `==` pins and the lower bound of `>=` and `~=`) and `go.mod`
  (Go, `require` lines with a plain `vX.Y.Z`). `web_fetch` reads PDFs with the same page and character caps as the
  indexer (`document_text`).

## 0.9.40 - beta

- PDFs of the project are searchable. `smart_search` indexes the text layer of a `.pdf` inside the project scope and
  returns the page (`[page N]`) with the passage. The extractor is the one `web_fetch` already used, now in
  `document_text`: `pypdf` in an isolated subprocess killed after 20 s, at most 20 MiB, 300 pages and 1,000,000
  characters per file. A scanned PDF (no text layer), a password-protected one, a corrupt one or one that overruns the
  deadline is skipped with the reason in the index stats and the rest of the project is indexed as usual. The secret,
  minified and long-line guards apply to the extracted text. `document_text.VERSION` is 2: every `.docx` already indexed
  is read once more. Tests in `tests/test_pdf_index.py`; measurement before and after in
  `docs/research/data/pdf-probe-*.json`.
- Editing `package.json` warns about known-vulnerable dependencies. Added or changed entries of `dependencies`,
  `devDependencies`, `peerDependencies` and `optionalDependencies` (at most 5 per edit) are checked against OSV with one
  `querybatch` call (2.5 s timeout, answers cached on disk for 6 h); the edit reminder lists the advisory IDs per
  `package@version`, or says `dependency check skipped: <reason>` when OSV cannot be reached, and the edit goes on.
  Only package names and versions leave the machine. `dependency_mode` in `config.json` (`warn` by default, `off`)
  turns it off. Tests in `tests/test_dependency_notice.py`; measurement in `docs/research/data/dependency-probe-*.json`.
- A scheduled setup audit that finds new errors or warnings raises one Windows toast per project with an "Open the
  audit" button; the first audit, manual runs and info findings stay silent (`tests/test_audit_toast.py`).
- `smart_scout` answers a question about intent (why, reason, decided) with up to three decision notes from the project
  notes next to the code lines (`tests/test_scout.py`).
- The edit reminder gives the command that runs the tests calling the edited function (`tests/test_edit_review_cache.py`).

## 0.9.39 - beta

- Two-letter technical terms (`ui`, `db`, `id`) count again in the shared `focus_terms`, used by `smart_search
  mode=dossier` and `smart_scout`. Two-letter English and Portuguese function words (`is`, `of`, `de`, `em`, ...) are
  dropped like the question words. Tests in `tests/test_dossier.py`.
- The npm registry and OSV checks of `freshness` no longer raise. `npm_registry_evidence` read a local `version` before
  assigning it (UnboundLocalError on every call) and `npm_advisories` shadowed the `version` module with its parameter;
  both return evidence or `None` as documented. Tests in `tests/test_npm_evidence.py`.

## 0.9.38 - beta

- One definition of a search term. `smart_search mode=dossier` now takes its terms from `dossier.focus_terms`, the
  function `smart_scout` already used for its windows (`scout.focus_terms` is the same function): words of 3+ characters,
  question words dropped, camelCase split. A note is no longer ranked by "why" or "the", an identifier like
  `SessionStart` finds the note that writes "session start", and a query made only of question words is refused.
  Words of 2 characters no longer count in dossier queries. Ranking cases in `tests/test_dossier.py`.
- One copy of the hook-entry removal in `client_hooks.py`: the session-start audit entry and the redirect entries share
  `_ours` and `_without_ours`, which take the predicate that says which hooks are ours.

## 0.9.37 - beta

- The site no longer sends a human reader to the repository. The "Release notes" links (hero and footer) go to a
  new release-notes section on the page itself, and "How it works, step by step" jumps to the tools section instead
  of the README on GitHub. Guard tests in `tests/test_pages.py`: no `href`/`src` of the site may contain `/blob/`,
  `README` or the owner's repositories, and the release-notes section must lead with the current version.

## 0.9.36 - beta

- The "Smart Tool was updated" notice links to the public site (`update_check.SITE_URL`, the GitHub Pages page)
  instead of the CHANGELOG blob of the distribution repository. Test `NoticeLinksTest` fails if an update notice links
  to a README, a `/blob/` path or github.com.

## 0.9.35 - beta

- Structured output in the model calls that must return JSON. The deep-research steps (researcher, critic, planner),
  `smart_scout` (scan plan and answer), the freshness check (classify, same topic, validate), the router's search tier
  and sufficiency decisions, the index profile and the block-pattern review no longer force a tool
  call and parse its arguments: the request carries the JSON Schema (`output_config` on the Vertex route,
  `response_format` on any other, Bedrock included), without `temperature`, and the answer is validated against the
  schema (types, required fields, enums, no unknown fields). A cut answer, a refusal, an empty answer or a field outside
  the schema is an error with its reason, not an empty result; the 8 shape checks of the researcher and the critic's are
  gone. Format, routes and ignored keywords are the `structured_output` object of `config.json` (README, state paragraph).
  Tests in `tests/test_structured_output.py`; measured against the gateway in
  `docs/research/2026-10-26-saida-estrita-no-smart-tool.md`.

## 0.9.34 - beta

- The shell rewrite of a redirected search coexists with other PreToolUse hooks on Bash. Hooks of one call run in
  parallel on the same original input and the host documents no order between their `updatedInput`, so the Smart Tool
  rewrite is a constant (`true` / `$null`), carries no permission decision, applies only to a content search and leaves
  an already rewritten call alone; whichever rewrite wins, the PostToolUse still swaps the output for the answer.
  Rule and evidence in the README and `docs/research/2026-10-19-hook-redirect-transparente.md`; test
  `test_the_shell_rewrite_coexists_with_other_hooks_that_rewrite_the_same_call`.

## 0.9.33 - beta

- Recommended models prefer the Vertex route. When the gateway lists a model on several routes, `model_defaults` now
  picks `vertex_ai.*` first, any other route next and `bedrock.*` only when nothing else serves the model (Bedrock was
  chosen before because ids were taken in alphabetical order). `DEFAULTS_VERSION` is 2, so users who already hold the
  Bedrock ids get the "New recommended models" offer again and decide whether to apply it.
- `tests/vertex_route_probe.py` asks the live gateway: every recommended chat id must resolve (Anthropic ones on
  Vertex) and answer a real request. Result of 2026-10-26 in `docs/research/2026-10-26-rota-vertex-nas-recomendacoes.md`.

## 0.9.32 - beta

- Users who updated are told about the new recommended models. `model_upgrade` compares the saved `router_model`,
  `scope_model`, `research_model` and `scout_model` with the recommended ones against the gateway's catalog and the
  Windows tray shows a toast with "Apply now" and "Don't show again". Applying keeps the previous models so they can be
  restored from the setup page (card "New recommended models"); a role you changed after the offer is never overwritten;
  closing the toast reminds again after 24 h; declining silences it for this version. Embedding and rerank models are
  never offered (changing them invalidates every index). Buttons are protocol links run by `notice_action.py`
  (`pythonw`, no window, HKCU only, no admin), each carrying a nonce of the offer.
- Model failures are logged and shown. `model_health` records every model call by hour, model and role (and, on
  failure, tool, route and error text without the request content). A tool answer that hit a failing model now carries
  a line with the model, the role, the error and the link to `/setup#models`; the Models page shows the last 24 h
  (failures/calls) and the 20 latest failures; the tray raises one toast per model per day (5+ calls and 50%+ failures
  in 24 h) with "Switch model" and "Mute 7 days". Endpoint: `GET /setup/models/health`.
- Tests: `tests/test_model_upgrade.py`, `tests/test_model_health.py`; research note
  `docs/research/2026-10-24-aviso-de-modelos-novos-e-falhas-de-modelo.md`.

## 0.9.31 - beta

- `scout_model` is filled by default. The setup screen (and the daemon, when it checks the models) now fills an empty
  `scout_model` with Claude Haiku 5.5 when the configured gateway has it; a choice you made is never replaced, and a
  gateway without that model leaves the field empty to choose (the scout then returns the literal lines, as before).
- The other recommended models were re-measured by the same criterion (correctness first, price second; 3 rounds per
  model; docs/research/2026-10-24-modelos-do-scout-e-dos-outros-papeis.md) and changed for new fills: `router_model`
  Claude Haiku 5.5 (was GPT-4o-mini: it invented an answer to every request whose answer was not on the page),
  `scope_model` GPT-5.4 nano (same accuracy as GPT-5-mini at 29% of the price), `research_model` GPT-5.4 nano (was
  GPT-OSS 20B, which failed tool calls). Models already set are kept.
  - Scout with an index (16 questions x 3 rounds x 15 models): Haiku 5.5 21/36 files found (the index's ceiling, equal
    to no model), 12/12 on the questions with no answer, 0 failures; without an index, 20/36 against 12/36 for the
    keyword scan and at most 17/36 for the other models.
  - 8-question sessions with Sonnet: US$ 0.121 per session with Haiku 5.5 against 0.177 without a model, 73/80 against
    75/80, and the agent never left the tool to read files itself (GPT-4o-mini: 10 times).
- The client repeats a chat call once without `temperature` when the gateway answers 400 about it (Claude on Bedrock,
  the GPT-5 family) and remembers the model; a second refusal still fails.
- Tests: `tests/test_model_client.py`; probes `tests/scout_model_probe.py` and `tests/role_model_probe.py`;
  `tests/scout_probe.py --scout-model`.

## 0.9.30 - beta

- New MCP tool `smart_scout(project_root, question, terms?, max_files?)`: answers a question about a project's code with
  the lines that answer it, read inside Smart Tool so the files never enter the agent's context.
  - Candidates come from the `smart_search` pipeline: the index when it is ready, the index plus a keyword read of the
    files changed after it, or the keyword scan of the disk while the first index is built (answered at once, outside
    the per-folder queue). With no index, no saved scope and no model, the scan covers the whole project (dependency,
    hidden and generated folders excluded) instead of the root files only.
  - For each of up to `max_files` files (default 5, at most 10) it reads the current lines from disk and keeps the
    window with most of the question's words; the agent gets `path:lines`, the functions in it and those lines verbatim.
  - Optional `scout_model` (setup screen, "Code scout"; empty by default): a small model of the configured gateway
    reads the windows, writes up to 5 lines of answer and picks the line ranges to show, which are sliced from what
    was read on disk. Without an index it first chooses the terms and folders to scan (two calls; one with an index).
    A range outside what was read is clipped or dropped; an answer that cites no lines comes with the best keyword
    windows; a model failure returns the lines with the error in a warning. Model calls are metered under the
    purpose `scout` (`project_manage action=usage`).
  - The server instructions point to `smart_scout` for questions that would mean reading several files, and the tool
    loads upfront in Claude Code.
  - Measured in isolated sessions (clean HOME and config, no CLAUDE.md, hooks, skills or plugins; 8 questions per
    session, Sonnet, two repositories; docs/research/2026-10-24-smart-scout-construido-e-medido.md): with an index,
    `smart_scout` with a `scout_model` cost US$ 0.154 per session against US$ 0.250 for `smart_search` alone, 31/32
    right against 29/32, 90 s against 70 s; without a model, US$ 0.203, 29/32, 63 s. On a fresh install (no index)
    it answered in 43 s (no model) and 117 s (model) against 256 s.
- Tests: `tests/test_scout.py`; probe `tests/scout_probe.py`.

## 0.9.29 - beta

- Registering the MCP server in Claude Code or Codex is idempotent. `claude mcp add` refuses a name that exists
  ("MCP server smart-tool already exists in user"), so a second registration used to fail. Now the same URL runs
  nothing and succeeds, another URL (the port changed) is removed with `claude mcp remove smart-tool --scope user`
  (`codex mcp remove smart-tool`) and added again, and no entry only adds. The result is read back from the client's
  configuration, as before.
- The client CLI is resolved before it runs and never left hanging:
  - Only `.exe`, `.cmd` and `.bat` are candidates, never a `.ps1` or the extensionless script npm leaves beside its
    shims.
  - A `.exe` that does not start with `MZ`, or an npm shim whose `claude-code` package holds such a file (Claude Code
    installed by npm 11 with its postinstall blocked: a ~500-byte text `claude.exe`, which makes Windows open a modal
    "not compatible" box and hang the command), fails at once with the reason and, for Claude Code,
    `npm install -g @anthropic-ai/claude-code@latest --include=optional --allow-scripts=@anthropic-ai/claude-code`.
  - The limit is 120 s (it was 60) and `SMART_TOOL_CLI_TIMEOUT_S` sets it.
- The CLI is searched in the PATH as Windows stores it now (machine and user, from the registry), not the one the daemon
  started with, and then in `%USERPROFILE%\.local\bin`, `%LOCALAPPDATA%\Programs\OpenAI\Codex\bin` and `%APPDATA%\npm`.
- Networks that inspect TLS with a corporate root CA:
  - `npx ... install` shows the real error code (`SELF_SIGNED_CERT_IN_CHAIN`, kept by Node in `error.cause`, not
    "fetch failed") and, on Node 22.15+/23.8+/24, runs itself again once with `NODE_USE_SYSTEM_CA=1`; otherwise it says
    to set `NODE_EXTRA_CA_CERTS`. uv gets one retry with `UV_NATIVE_TLS=1` on a certificate error. The installer steps
    (npm, Playwright) run with `NODE_USE_SYSTEM_CA=1`, and the Camoufox download uses the Windows store through
    `truststore`. `NODE_EXTRA_CA_CERTS`, `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`, `UV_NATIVE_TLS` and
    `NODE_USE_SYSTEM_CA` are never overwritten.
  - The bootstrap ends by setting `process.exitCode` instead of calling `process.exit()` while a fetch is closing (Node
    24 on Windows aborts with `Assertion failed: !(handle->flags & UV_HANDLE_CLOSING)`).
- Tests: `tests/test_cli_registration.py`, `tests/test_bootstrap_network.py`, and cases in `test_fetch_camoufox.py` and
  `test_install_runtime.py`.

## 0.9.28 - beta

- Node, npx and npm are looked up when they are needed, never remembered. A process keeps the PATH it was born with:
  the tray started at logon never saw a Node installed, moved or removed afterwards, so the automatic update
  (`npx --yes ... install`, run from the tray) stopped working once Node changed place, and everything the update then
  started (installer, restarted tray) inherited the same stale PATH. New `node_locator.py`: the process PATH, then the
  machine and user PATH stored in the registry, then the usual install folders (Program Files, nvm, Volta, fnm, Scoop,
  Chocolatey); the Node inside Smart Tool (`web_adapters/node/.node-runtime`) is used only when the machine has none.
  - The updater launches the install with that fresh PATH and the folder of the `npx` it found first in it.
  - The web runtime installer takes the machine's Node from the PATH first (it preferred the one inside Smart Tool).
  - Search adapters and the code analyzers resolve Node at each launch, so a Node changed while the daemon runs is
    followed without a restart.
  - The Playwright MCP registration writes the absolute Node path into the client's configuration; the daemon now
    registers it again at start when that executable no longer exists (`browser_control.heal`).
- Tests: `tests/test_node_locator.py` (Node in an unusual folder, only in the registry PATH, only in a known folder,
  nothing found, the updater without npx in the tray PATH, a registration whose Node is gone).

## 0.9.27 - beta

- No folder is read before it is classified, and a tool's hidden folder (`.crowd`, `.tokenguard`, `.vscode`, any name
  starting with a dot) is never indexed, whatever the scope says:
  - An empty or missing `include` used to mean "the whole project" (the saved scopes of `sistema` and a Claude memory
    folder had `include: []`), and a search of a folder with no index and no scope read every file of it from disk (one
    registered folder had 715 427). An empty `include` now indexes only the loose files at the root, and that first
    keyword search reads only those.
  - The `scope` action without a saved scope defaulted to `include: ["."]`; it now requires `include`, and refuses an
    include inside a hidden folder.
  - A model that answered with `docs/**`, `*` or `**/*` (the cause of the `error` status of two registered folders)
    now has the entry reduced to the folder it names; an entry that is absolute, climbs out with `..`, sits in a hidden
    folder or keeps a wildcard in the middle is dropped and kept in `dropped_include` of the saved scope.
  - Hidden files at the root and inside any included folder are no longer listed (they were listed and then skipped
    when read).
  - The mechanical exclusion grows: `site-packages`, `bower_components`, `jspm_packages` everywhere, and `target`
    (Cargo.toml or pom.xml at the root) and `Pods` (Podfile). These are never offered to the scope model.
- Tests for each rule: `tests/test_scope_rules.py`.

## 0.9.26 - beta

- The daemon no longer re-reads and re-hashes every watched folder in a loop. Measured on the owner's machine: one
  daemon process read 181 GB and wrote 29.7 GB in 15 h (3.6 MB/s read, 2.2 MB/s write while idle), which kept the disk
  busy and made Defender scan the files again and again. Causes, all fixed:
  - A file-event buffer overflow, or more than 1 000 changed paths, raised a full check that opened and hashed every
    file of the scope; the flag was cleared only when no event arrived during the job, so under constant events (the
    `~/.claude` session logs, a state folder) every job hashed everything again, and the stuck scope flag also asked the
    scope model to decide the scope again on every job. An overflow now asks for a stat comparison (mtime and size) of
    the scope, and a finished job clears the full-check and scope flags raised before it started.
  - An event under a folder the scope leaves out (`plugins/cache`, `projects/*.jsonl` of `~/.claude`) marked the project
    dirty and queued an index job. Events are now filtered by the saved scope, which is reloaded only when its file
    changes.
  - A folder growing inside an excluded one counted as a structure change and called the scope model again. The
    structure kept in the scope and the one compared against it skip excluded folders.
  - The runtime folders of a `.claude` home (`plugins`, `projects`, `sessions`, `shell-snapshots`, `file-history`,
    `cache`, `debug`, `telemetry`, ...) are excluded mechanically, whatever the scope says.
  - The monitor decrypted up to 50 job payloads per watched folder every second just to learn whether a job was
    pending; it now asks the `status` column once per tick. A Git folder is identified again (four git processes)
    only when `HEAD`, the index or the refs moved, not every 5 s. With a live watcher the stat reconciliation runs
    every 15 min instead of 3; the tick sleeps 5 s instead of 1 s while nothing is pending.
  - A burst of events cost two reads and two writes of the project registry per batch; it is one of each, and the
    registry schema is created once per process instead of per connection.
  - Every save of a job (several per index job) ordered the whole `jobs` table, payloads included, to prune the history:
    1.7 MB read per save. The pruning now takes its threshold from an `updated_at` index (50 saves: 85.7 MB read before,
    5.0 MB after, `tests/save_job_io_probe.py`).
  - The pending-job query of the monitor tick scanned the whole `jobs` table (2.7 MB) every second; it now reads the
    covering index `jobs_status`.
  - A folder that changes all the time (the orchestrator's state folder queued an index job every 8 s) is indexed by the
    monitor at most once a minute; the changes accumulate and one job covers them.
  - Measured with `tests/monitor_io_probe.py` on a copy of the real registry (14 watched folders, 100 event batches
    under excluded folders with a buffer overflow every 10th): 149 MB read and 45.7 MB written before, 28 MB read and
    5.4 MB written after; folders left with a pending full check 14 before, 0 after.
## 0.9.25 - beta

- A redirected search made while the first index of a folder is still being built no longer waits in the folder's queue
  behind the build (22 s measured, past the hook's 15 s, so the agent got the native result with no notice): it is
  answered at once by the keyword search of the disk, with the redirect notice and the index-loading warning.
- The first search of a cold folder also gets the index-loading sentence in the notice (it was read from a job field that
  the answer text does not carry; it is now read from the answer's own warning).

## 0.9.24 - beta

- A redirected search now tells the agent what happened: the answer opens with a line saying the search was redirected to
  `smart_search` (index, related code, dependency map), that the index of the project is still loading when the answer is
  a keyword search of the disk (the next searches will have it ready), and to keep using `smart_search`. Before, the
  answer carried no word of the redirect.
- The deny text of a search that cannot be redirected no longer says that reading or searching inside one known file is
  never blocked: no message the agent receives offers a way around the redirect (file by file, narrower scope).
  `NoWayAroundTheRedirectTest` fails if any of those texts (deny, advice, redirect notice, cold-index and stale-index
  warnings) suggests one.

## 0.9.23 - beta

- The hook no longer blocks. A content search over a project folder (the Grep tool on a folder, `grep -r`, `rg`,
  `git grep`, `findstr /s`, `Select-String` over a listing, an inline python/node script that walks a folder) and
  native WebFetch/WebSearch are answered by Smart Tool, and the answer comes back as the output of the call the agent
  made, with no block message: before, the deny pushed agents to retry the same search through Bash and the Smart Tool
  went unused. The query is the search pattern of the call (regex syntax dropped); the project is the registered one
  holding the folder, else the session folder.
  - Claude Code: a new PostToolUse entry (`/hooks/posttool`, 60 s) puts the answer in the tool's own output, in the
    shape that tool returns. A shell search whose answer is ready within 10 s runs as a no-op (`true`, `$null` in
    PowerShell), so a grep with no match no longer ends in exit 1; a later answer replaces the native output when the
    command succeeds. WebFetch and WebSearch still run natively and their result is replaced (measured on Claude Code
    2.1.300: a PreToolUse cannot skip them, and a WebFetch pointed at the daemon fails because http turns into https).
    WebSearch with `allowed_domains`/`blocked_domains` is left alone.
  - Codex: the shell search is rewritten to `cat` a file holding the answer, approved with `allow` (Codex applies a
    rewrite only with it); the daemon lets `allow` through for that command and nothing else.
  - A Smart Tool call that fails or does not answer in time leaves the native call and its output as they were. A deny,
    with the exact call to make, remains only for a search whose pattern cannot be read from the command, and for a
    client that sends no `tool_use_id`.
  - A redirected shell search waits up to 10 s for its answer in the PreToolUse (a warm `smart_search` takes 4 to
    13 s with the reranker), so the PreToolUse entry's timeout goes back from 6 s to 15 s (Codex's thin command 5 s
    to 14 s); every other decision keeps its 4 s budget in the daemon.
  - The setup screen counts a redirect answered this way as `served`. The hook entry of an older version shows as
    outdated until you accept the update (preview and backup first).
- `smart_search` with `mode=dossier` answers a narrow keyword query over `docs/research`, the backlog, `CLAUDE.md` and
  `AGENTS.md` with ids, short excerpts and a time budget, without an index.

## 0.9.22 - beta

- The review of an Edit or Write (docstring reminder, copied-function check) is about twice as fast on a warm daemon
  (a whole-file Write of the 130 KB `smart_tool_daemon.py`: 1.7 s to 0.8 s), so it stays within the hook's 4 s on large
  files instead of being skipped: the scan of pending changes runs once per review instead of once per use, the
  functions of each changed file are remembered until the file is written again, and the impact lookup reads the cached
  graph instead of copying it. The first review after the daemon starts still waits for the graph to load and may be
  skipped; the work finishes in the background and the next one is fast.

## 0.9.21 - beta

- The PreToolUse hook can no longer hold a tool call for long. Its decision has 4 s; past that it answers without one
  (the tool runs) and the daemon log gets one line, `PreToolUse hook over 4 s for Write <file>: answered without a
  decision`; an answer slower than 1 s is logged too. Before, Write and Edit reviews (docstring reminder, copied
  function check) could take longer than the client's 15 s timeout on large TypeScript or Java files and large
  repositories (75 cancelled hook calls in 9 days, 62 of them Write or Edit) and Bash calls of other sessions waited
  behind them.
- Edit and Write reviews run on their own two workers: a third simultaneous edit goes through unreviewed (logged) instead
  of queueing, and Bash, Read and Grep never wait for them.
- The Node code analyzer called by the edit hook stops after 10 s, and an analysis that failed or timed out is no
  longer remembered as "this file has no functions".
- The timeout written in the client hook entry drops from 15 s to 6 s (Codex's thin command 14 s to 5 s). An entry
  written by an older version shows as outdated on the setup screen until you accept the hook update (preview and
  backup first).

## 0.9.20 - beta

- The first search of a folder that has no index yet no longer waits for the index. It answers at once with the files
  that hold a query term, read from disk and ranked by keyword (up to 8 s of scanning, and it says how many files it
  reached), and builds the index in the background; the answer says "Indexing in progress: this folder has no index
  yet". A folder with no saved scope and no model to decide it still asks the agent for the scope, as before.
- `smart_search_result` hands the agent the result text itself when the job is done, the same text a search that
  finishes within the wait returns. Before, it was a JSON wrapper that escaped the text and repeated the index stats
  and the git view (~1.5 thousand characters of metadata per answer). A job still pending or failed comes without
  those fields too.
- Playwright MCP starts with `--caps=` so a `PLAYWRIGHT_MCP_CAPS=network` in the user's environment cannot turn on
  `browser_route` (measured on 0.0.83: with the variable set, 29 tools including `browser_route`; with `--caps=`, 25
  and no `browser_route`).
- `CODEX_HOME` is followed everywhere the Codex config is read or written: the MCP registration check, the endpoint
  sync after a port change and the Codex hook file (before, only the browser control and the setup audit followed it).
- `affected_tests` links a Python test to the modules it imports inside a string, as in
  `subprocess.run([sys.executable, "-c", "import click"])`, so a change to that module selects the test.

## 0.9.19 - beta

- A search no longer waits for the index to catch up. It answers from the existing index at once, searches the files
  edited since the last index by keyword straight from disk, and says "Indexing in progress: N file(s) changed..." in
  the answer while the update runs in the background. An index that does not exist yet, or was built by another model,
  is still built first.
- A search waits up to 25 s for its own result before answering with a `job_id` (it was 3 s, below the 3.3 s a warm
  search takes at best, so nearly every call needed a second `smart_search_result`).
- The scope and the language profile are no longer asked of the model inside a search that has an index: the saved ones
  are used and refreshed in the background.
- New folders are registered watched and eager: the index follows edits by itself. A PreToolUse Edit/Write of an eager
  folder without a running watcher queues one debounced update with the edited paths. Folders already registered keep
  their policy.
- A `top_k` whose total is above 20 is scaled down in proportion instead of rejecting the call (the rejection cost the
  agent a turn on its first search).
- A search made right after an edit keeps the just-edited chunk in the answer: the reranker can no longer push it out.
- An edit whose path comes in the Windows 8.3 short form (`ALLANS~1`-style folder names) is matched to its registered
  project; before, the project lookup compared it with the long form and found nothing.
- The daemon log prints the seconds spent in each phase of a job (`phases=queued:0.02,auth:0.01,...`).

## 0.9.18 - beta

- Updates are no longer applied only at logon. The tray checks npm at start and every 24 h and installs a newer
  version as soon as it sees it (on by default); a version that failed to install is tried again 24 h later instead of
  never. `SMART_TOOL_AUTO_UPDATE=off` turns automatic updates off, like the tray switch.
- Nothing about updates is hidden. The tray notifies when a newer version is available, when it starts updating, when
  Smart Tool was updated (from which version to which) and when an update failed. Agent sessions get the same line once
  on their first `smart_search`, with the link to the changes, and the SessionStart report (when on) shows it to you
  at session start.

## 0.9.17 - beta

- The agent learns the setup audit result without asking for it. On its first `smart_search` of a session, once per
  folder, it gets one short line when the stored audit has errors or warnings (nothing when clean, nothing is run).
  `project_manage action=setup_audit mode=last` returns the stored report without auditing again.
- Optional **Report at session start (Claude Code)** on the Setup audit page: off by default; it previews the exact
  SessionStart entry, writes it to Claude Code's settings after you confirm (backup first), and **Turn off** removes
  only that entry. While it is on, the search no longer repeats the line.

## 0.9.16 - beta

- New setup screen. It opens on an **Overview** that checks everything Smart Tool needs on this machine (model
  gateway, each agent's connection and hook, block patterns waiting, the service, web search, the setup audit) and
  lists what needs you first, each with a button that takes you to the fix. A side menu replaces the long scroll:
  Connect (Agents, Models, Web search), Behavior (Agent rules, Redirects) and Maintenance (Setup audit, Startup),
  with a count of open items next to each. Every section says what it is for; choices apply as soon as they are
  picked, and typed values keep a save button next to them. Light and dark follow the system; under 860 px the menu
  becomes a row of tabs.
- An outdated hook says so. The setup screen compares each agent's Smart Tool hook entry with the one this version
  writes and lists what the old one misses (tools not covered, an old address or timeout). **Update hook** shows the
  exact entry first and, after you confirm, rewrites only Smart Tool's entry (other hooks stay, the file is backed up).
  The tray notice also names an outdated hook.
- Agent rules (redirect behavior, documentation and duplicate checks on edit, block pattern proposals) moved off the
  Agents section into their own, with the recommended choice marked.

## 0.9.15 - beta

- The hook redirects the folder searches that slipped past it in a shell: wrapped (`bash -c`, `sh -lc`,
  `powershell -Command`, `cmd /c`, `timeout 60`, `env X=1`, `time`, `nice`, a `( ... )` subshell), looped
  (`for f in src/*.py; do grep x "$f"`), fed by a listing (`find -exec grep|cat`, `find | xargs -0 grep`,
  `grep x $(find src -name '*.py')`, `find | while read f`, `Get-ChildItem -Recurse | Select-String` or
  `| % { Get-Content $_ }`), `git --no-pager grep`, `cat` over more than 20 files, and inline python/node scripts
  (`-c`, `-e`, heredoc) that walk a project folder, read the files and match their text. A listing capped by `head`,
  `find -name` of one exact file and scripts that write files still run. Replayed over 3 days of real transcripts
  (14,580 Grep and shell calls), 37 more calls are redirected, all folder searches; none of the previous redirects
  changed.
- Claude Code's PowerShell tool goes through the same rule as Bash; it was not in the hook matcher. Reinstall the
  hook from the setup screen (it shows as outdated): the matcher now has `PowerShell` and `smart_search`.
- Setup screen, Agents: the redirects of the last 7 days by tool and reason, and what the same session did next
  (called `smart_search`, ran an allowed native call, was blocked again, or nothing within 15 minutes). The hook log
  now records the session, and `smart_search` calls pass through the hook only to be counted. Next to it, the
  measured context per call: a native call of the kinds redirected ~510 tokens, a `smart_search` round trip ~2,160
  tokens; a redirect saves context only when one search replaces several native ones, which is not measured yet.

## 0.9.14 - beta

- The setup audit runs on its own: the daemon audits every registered project two minutes after it starts and then
  every 30 minutes, one at a time. MCP servers several projects share are contacted once and a successful result is
  reused for 6 hours (a failure never is, so a server fixed meanwhile shows at once; Run now always contacts them
  again). A project's `.mcp.json` servers are only counted and started when Claude Code approved them
  (`enableAllProjectMcpServers`, `enabledMcpjsonServers`, `disabledMcpjsonServers`): registering a cloned repository
  for search never runs the commands it declares. The summary per project is in
  `~/.smart-tool/data/setup-audit/index.json`; projects no longer registered are dropped from it.
- **Setup audit** panel on the setup screen: pick a registered project (the one with the most errors opens first) and
  see its last report, scheduled or on request: findings by severity with their documentation link, what is new,
  what was resolved, the tokens each MCP server's tools cost and what was not verified; Run now audits it again.
  Everything taken from config files is shown as text.

## 0.9.13 - beta

- Setup audit: `project_manage` with `action=setup_audit` and a `project_root` (or `python setup_audit.py --project
  <folder>`) reports what Claude Code and Codex actually load for that folder (settings layers, enabled plugins with
  their hooks, MCP servers and skills, CLAUDE.md and AGENTS.md, Codex `config.toml` and `hooks.json`) and where they
  collide: several PreToolUse hooks deciding on the same tool in parallel, hook scripts that do not exist or discard
  their errors, hooks calling an MCP server that is not configured, hook endpoints down, MCP servers that do not
  start (each is started or called with `initialize` and `tools/list`, as a session would) or offer the same tools
  twice (a gateway re-exposing a server also registered directly), skills sharing a name or over the description
  budget, an AGENTS.md only Codex reads, broken `@imports` and a Codex instruction chain over 32 KiB. Each finding
  links the documentation it relies on; nothing is edited; env and header values never enter the report; what could
  not be checked is listed as not verified, and a second run shows what is new and what was resolved. On the
  author's machine the first run found four hooks deciding on every Bash call in parallel and a gateway offering six
  tools twice.
- Updating while agents work no longer fails with "Another Smart Tool daemon is still active": a Codex hook running
  during the update started the daemon again from the half-copied folder and held the port. The installer now marks
  the update so hooks and the tray do not start the daemon until it ends, and closes again a daemon a previous
  version's hook brought back meanwhile.

## 0.9.12 - beta

- Security: `web_fetch` rendering with Moli (0.9.9 to 0.9.11) followed redirects and page requests to private
  addresses, so a public page could redirect it to `127.0.0.1` or the local network and the agent received what was
  there. Moli now runs with `--block-private-networks`, the same rule as the HTTP reader and the Chromium fallback.
- Security, browser control: pages the agent opens are untrusted input. Playwright MCP is registered with
  `--no-webmcp` (tools a page registers are never offered to the agent); every request of its browser carries
  `X-Smart-Tool-Agent-Browser`, and the daemon refuses any request with it, so a page cannot steer the agent into the
  setup page and its token, redirects included; `browser_run_code_unsafe` (arbitrary JavaScript in the server
  process, outside any client sandbox) is denied in the client (`permissions.deny` in Claude Code, `disabled_tools` in
  Codex), and the server is not registered when that fails. Existing registrations are refreshed on update.
- Security hardening: block pattern proposals with lookarounds or backreferences, or that take over 5 s on a long
  command, are discarded; an accepted pattern applies only to calls whose reach the rule cannot measure (a single-file
  search stays allowed, as documented) and the block message no longer repeats the model's text; client CLIs that are
  `.cmd` shims never receive arguments cmd.exe would interpret; the Moli archive extraction refuses drive-relative and
  alternate-stream names.
- `web_fetch` reads PDFs (pypdf, page by page, up to 300 pages, in a subprocess stopped at the request's deadline; a
  PDF with only an owner password opens, one that needs a password to open is refused with that reason). The hook sends the native WebFetch here, and a PDF
  was a dead end: 9 times in 10 days of sessions.
- Agents are told to use `smart_search` first to explore code, not only after a block: in 10 days, 89 searches were
  started by the agent against about 5,600 folder searches with the built-in tools. The server instructions and the
  `smart_search` description now say when to use it, as `web_search`/`web_fetch` already did.

## 0.9.11 - beta

- Documentation only, no change to the program. The README opens with "How it works": what each tool does behind the
  scenes, in plain words, for someone who has never used it (the index and the hybrid search, the web search sources,
  how `web_fetch` reads a page, the hook, what stays on the machine). Its status line said 0.9.0; a test now fails
  when the README status or the top of this changelog differs from `version.py`, as one already did for the product
  page. The product page credits Moli as the page renderer (Crawl4AI is its fallback), lists Moli among the browsers
  the installer downloads, links to "How it works" and has a favicon.

## 0.9.10 - beta

- Browser control for agents, on by default: registering smart-tool in Claude Code or Codex (and every update, for
  clients where it is registered) also registers Microsoft's Playwright MCP (`@playwright/mcp` 0.0.83, pinned in
  `web_adapters/node`) as the `playwright` server, driving the Chromium Smart Tool already installs, headless, with an
  isolated in-memory profile. A probe first starts the server and opens a blank page the way an agent would; where
  that fails (a corporate policy against remote debugging, a missing browser, the client CLI refusing) nothing is
  registered, agents keep the read-only browsers of `web_fetch` and `web_search`, and the setup screen shows the
  reason and a retry button instead of an error. A registration Smart Tool made is refreshed on update (Node and
  Chromium paths change) and removed when the probe stops passing; a `playwright` server you registered is kept.
- Block pattern proposals no longer stack one block per proposal (21 pending ones made the setup screen scroll
  forever): one approval panel shows 8 per page, ordered by how many logged calls each would have blocked, with a
  filter, a select-page toggle and bulk accept/reject in a single write (all ids or none); reason and example open on
  demand, and blocking patterns sit in a collapsed list.

## 0.9.9 - beta

- `web_fetch` renders JavaScript pages with [Moli](https://github.com/lexmount/moli) first (a headless browser built
  for agents: layout and paint only when a page needs them; 43 MB download, SHA-256 checked) and starts Chromium
  through Crawl4AI only when Moli fails or comes back thin. On 21 pages HTTP could not read: Moli 1.6 s and 90 MB
  peak (median) against 4.2 s and 581 MB; Moli read 14, Chromium 16, both together 17 (only Chromium read YouTube,
  Google Maps and Airbnb). With several agent sessions reading at once, measured on N simultaneous rendered reads:
  aggregate peak memory 448 → 35 MB (1), 1,788 → 194 MB (3), 2,901 → 634 MB (5), 4.4-4.7 GB → 1.0-1.4 GB (10), and
  the median read time halved (10 at once: 5.0 s → 2.5 s). Pages only Chromium reads now take Moli's 1-4 s more.
  The `web_fetch` metric records which engine read the page and Moli's error when it fell back.

## 0.9.8 - beta

- An update could keep running the previous code: npm dates every file in the package 1985-10-26, the installer kept
  that date when copying, and Python reuses a compiled `.pyc` when the source's date and size match, so a file changed
  without changing size (a version bump, a one-character fix) went on running the old bytecode. Reproduced on a real
  reinstall: `version.py` said 0.9.6 and the daemon served 0.9.8. Copied and restored files now get the current time,
  and the program's `__pycache__` folders are cleared after copying and after a rollback (two copies within the same
  second keep the same date). The update to this version already clears any stale bytecode left by earlier ones.
  Reported by the agent-launcher session, which had the same bug.

## 0.9.7 - beta

The hook decides code searches with a fixed rule instead of the router model.

- Deterministic redirect (`redirect_rule.py`): only the part of a Bash command that searches content is measured, with
  its own paths (`cd` carried, `$VAR` set in the command or the environment, `~` and globs expanded). A content search
  over a project folder (`grep -r`, `rg`, `git grep`, `git -C dir grep`, the Grep tool on a folder) or over more than
  20 listed files goes to `smart_search`; reading or searching known files, listings, Glob, commands that change files
  and paths it cannot resolve run. Replayed on 2,789 real decisions of the router model: the model redirected 315,
  the rule 463 (134 shared); in a sample of 40 redirected by the rule alone, 40 were content searches over a folder or
  many files; in a sample of 40 redirected by the model alone, ~36 were wrong. A decision takes 0.2 ms (median)
  instead of 1.5 s: the router model cost 119 min of agent waiting in 84 h. The same call always gets the same answer.
- Block patterns proposed by a model (`pattern_proposals`, on by default): bulk reads the rule let run (globs, xargs,
  -exec, loops, scripts walking folders) and paths it could not resolve are reviewed in the background by the scope
  model (else the router model); the agent never waits. A proposed regex is checked (it compiles, matches the call,
  does not match calls allowed on purpose, blocks at most 25% of the logged calls of that tool) and waits in the setup
  screen with how many logged calls it would have blocked; it redirects only after you accept it. With gpt-4o-mini, 17
  of 20 reviews proposed a pattern and none was usable; with gpt-5-mini, 2 of 20, one a real gap (grep over
  `$(git ls-files)` held in a variable).
- A new branch or worktree starts from the project's latest view: the scope is inherited while the folder structure
  and root docs still match (no scope or profile model call), and the index starts as a copy that only reprocesses the
  files whose content differs. Measured on a branch at the same commit: the first search took 52 s (scope 11 s,
  profile 20.5 s, rebuilding the index 17 s), seen in real use as the p90 of 64 s over 219 searches.
- `smart_search_result` waits up to 15 s for the job before answering pending: answering at once had an agent poll the
  same job 7 times in 16 s and give up on Smart Tool.
- Code redirects no longer need a router model: `smart_search` answers with the lexical index when no embedding model
  is configured.

## 0.9.6 - beta

Reported by the claude-code-boss session validating 0.9.5.

- `project_manage action=duplicates` reads the files the index does not reflect yet (working tree, files changed on
  disk, commits after the last indexing) and says how many it read: it kept reporting a function removed in a commit
  made after the last indexing, with no sign that the index was behind.
- In `graph` impact results, a test or caller that is an anonymous callback registered with `test('title', fn)`,
  `it()` or `describe()` shows its title (`test "embedder (Q47): ..."`) instead of `callback`.
- `graph` with `symbol` accepts a partial path before `::` (`brain-embedder.js::loadConfig`), matching the files whose
  path ends with it; it needed the full path from the project root.

Automatic updates.

- When the tray starts (at logon, before agent sessions use the daemon) and npm has a newer version, it runs the
  install command in a visible console that closes on success and stays open on failure. Each version is installed
  automatically once: a failed update restores the previous version and restarts the tray, which then only offers it.
- The tray menu has "Update to X" (or "Check for updates", which says when the installed version is the latest) and an
  "Update automatically" switch (`auto_update`, on by default). Later daily checks only notify.

Agents that ignored the hook's redirect: only 44 of 368 blocked calls (12%) were followed by a `smart_search` within
30 s; the rest rewrote the search in Bash, node or python.

- The block message names the exact tool and arguments (`mcp__smart-tool__smart_search` with the project root filled
  in, `web_fetch` with the URL), says it is a routing rule and not a failure, that redoing the search through Bash,
  python, node or PowerShell bypasses it, and, in Claude Code, how to load the tool with ToolSearch.
- The MCP server sends instructions on what to do when a call is blocked, and `smart_search`, `web_fetch`,
  `web_search` and their `_result` tools load upfront (`anthropic/alwaysLoad`): Claude Code defers MCP tools, so a
  blocked agent often did not have the replacement in its tool list. In real `claude -p` sessions, an agent asked to
  read a page went straight to `web_fetch`, and one asked to run a broad `grep -rn` switched to `smart_search` after
  the block.
- `cd dir; grep -n x file.py` was measured as a search over the whole tree (the `;` stuck to the directory name hid
  the file): 45 of the 92 logged Bash redirects with `cd dir;` were reads of one file. A command with a recursive
  search after a file read (`sed -n 1,9p a.py; grep -rn x src`) is still measured by the directory it searches.
- A subagent whose tool list has no Smart Tool tool (claude-code-guide, statusline-setup, or an agent in
  `.claude/agents` with a `tools` list without it) is not redirected: it had nothing to switch to and gave up.
- Bash commands that change files, the repository or dependencies (`git checkout`, `rm`, `sed -i`, `writeFileSync`,
  `npm run`, ...) are never redirected and skip the router model: 12 of 283 Bash redirects were such commands.

## 0.9.5 - beta

Reported by the claude-code-boss session on its first day using 0.9.4.

- `affected_tests` answered "no tests" for a module covered by a 1.4 MB test file (1,427 cases): the file was over the
  index size limit and the working-tree reading skipped files over 1 MB, so it fell out of the import graph silently.
  Files up to 5 MB are now analyzed for the graph, and any tracked test file still outside it is selected ("may cover
  the change") instead of disappearing.
- Tests that run a script by path (`spawnSync('node', [path.join(SCRIPTS, 'hook.js')])`, `subprocess.run(["python",
  "tools/x.py"])`) now depend on that script: a file name in a string literal of a test, resolved against the test's
  folder, the folders above it and the project root, links them.
- A test is left out of the list only when it has no test cases (`conftest.py`, fixtures, helpers). The former rule
  ("imported by another test") dropped real Java tests that share test types: on gson it caught 19 of 28 injected
  faults; now 28 of 28. JUnit 3 suites (`@RunWith(AllTests.class)`, `static Test suite()`) count as tests.
- Test files named in `package.json` scripts (`"test": "node scripts/test-units.js"`) get a `node <file>` command.
- An anonymous callback among the touched functions is named after the function that contains it.
- `project_manage register` and `status` return the project with its last jobs summarized and without the scope's
  folder structure and profile groups (`scope_summary` keeps include/exclude): they returned the full result of every
  past search (108-128 thousand characters on one project, now 3.3 thousand). The projects screen keeps the full
  payload.
- A project is no longer marked `degraded` because the per-chunk function analysis was still being prepared: that note
  is shown with the search results but is not a degradation.

## 0.9.4 - beta

Found by using 0.9.3 on its own repository right after installing it.

- Impact (`graph` with `symbol`), docstring coverage (`docs`), `affected_tests` and the duplicate warning on edit now see
  every file the index does not reflect yet: working-tree changes, indexed files changed on disk and files committed
  after the last indexing. In the default `on_search` mode the index only updates on a search, so a function added
  earlier in the session was "not found" by `graph`, and a copy of it was not flagged by the duplicate warning. Only
  the current view gets these files; a pinned or older view is read as indexed.
- The code graph analysis is saved next to the index (`graph-cache/`, about 0.3 MB per view) and reloaded after a
  daemon restart or when a project left the in-memory cache: 0.03-0.12 s instead of 7-11 s of analysis on remeda
  and gson. An indexing job warms the graph when it ends. The duplicate warning, which never waits for an analysis,
  used to skip the first edit after a restart or a reindex; it now checks it.
- Hook routing decides more Bash commands without the router model: a search verb after a single `|` filters the
  output of the command before it (`python x.py | tail -5`, `npm test | grep FAIL`) and no longer sends the call to
  the model, unless that command reads code or pages (`git grep`, `git ls-files`, `curl`, `gh api`, ...). Replayed on
  2,489 real Bash decisions that went to the model (median 1.5 s, 7.8% redirected): 438 become mechanical, 13 minutes
  of waiting saved in 58 hours, 1 of 155 redirects lost. Search verbs after `do`/`then`/`else` and inside a quoted
  `bash -c "..."` / `powershell -Command "..."` are now recognized.
- `affected_tests` no longer asks for the whole suite when only CI configuration or repository metadata changed
  (`.github/`, `.gitlab-ci.yml`, `Jenkinsfile`, `.gitignore`, `.gitattributes`, `LICENSE`, ...).
- The docstring reminder on edit only applies to code files of registered projects: test files (whose test functions
  normally have no docstring) and files outside any project are left out, as in the `docs` coverage.

## 0.9.3 - beta

- Camoufox download (1.3 GB) on networks that cut long transfers (seen stopping at 500-530 MB on every attempt): it is
  now fetched in 32 MB Range requests, each on a new connection, resuming from the last byte received after a dropped
  or stalled connection, and gives up only after 6 attempts in a row without a new byte. camoufox still verifies the
  sha256 published for the release before extracting. The downloader uses the standard library, which on Windows
  trusts the system certificate store (including a corporate TLS inspection CA) and honors HTTPS_PROXY.
- `project_manage graph` with `symbol` (function, `Class.method`, class, or `path::name` when the name repeats): where
  it is defined, its callers with line, what it calls, the tests that reach it through static calls (`depth` hops,
  default 3) and the files importing its module, so an agent knows what to update before an edit. With `file_path`, the graph caps its lists by `limit` and drops display-only data.
- Documentation on edit (setup, Agents): the hook checks the functions a Claude Code Edit/MultiEdit/Write or a Codex
  apply_patch touches. Remind (default) tells the agent which ones have no docstring and which documented ones changed
  their signature, with callers; Require blocks an edit that leaves a touched function without a
  docstring; Off disables it. Body-only edits of documented functions stay silent. The hook matcher now includes the
  edit tools: reinstall the hook from the setup screen (it shows as outdated).
- Documentation on edit asks only for public functions: private (`_name`, `#name`, `private`), nested, callback and
  override (`@Override`, `@override`) functions are exempt, following pydocstyle, eslint-plugin-jsdoc and Checkstyle
  defaults, and a JSDoc above TypeScript overload signatures documents the implementation. On remeda, gson, express
  and click the former rule asked for docstrings on every overload implementation, callback and `@Override` method.
  TypeScript, JavaScript and Java edits were never checked on Windows (the file was looked up by its absolute path in
  the analyzer output, which normalizes it); they are now.
- Duplicate functions on edit (setup, Agents; Warn by default, Off): when an edit writes a function whose body is
  identical (comments, spacing, docstrings ignored) or near-identical (only local names, strings and numbers changed)
  to an indexed one, the agent is told where the original is so it can reuse it; the edit is never blocked. Measured
  on click, express, remeda and gson: every exact and locally renamed copy found, no warning when each real function
  is written as it is.
- `project_manage action=affected_tests`: tests to run for the uncommitted changes (or against `base`): every test
  file importing a changed file, directly or transitively, plus changed tests, likeliest failures first (tests calling
  a touched function, test files named after the function or module, import distance), with the command per runner
  (pytest, unittest, vitest, jest, mocha, node --test, Maven, Gradle). `run_all` with the reason when configuration,
  lockfiles or code outside the import graph changed. In fault-injection runs (30 faults each), selection by imports
  caught every failing test file in express and all but timing-flaky ones in remeda; static calls alone, as the
  `graph` impact lists them, found 2 to 37%.
  Changed files are read from the working tree, so a new file or a new import counts before the project is reindexed (in on_search mode the index only updates on a search), and a test that takes a pytest fixture from a
  conftest.py depends on what that conftest imports (a change in click's `testing.py` selected 4 of the 20 failing
  test files; now all 20).
- Near-duplicate detection (`action=duplicates` and the edit hook) keeps keywords, called names, attributes and types
  and abstracts only local names, strings and numbers, compares functions of the same language only and skips
  overloads and language idioms: parallel functions such as `get_text_stdin`/`get_text_stdout` or
  `rotateLeft`/`rotateRight` are no longer reported (near pairs fell from 5-14% of functions to 0-1.6%).
- Code graph: `require('../')` resolved to a wrong absolute path, and workspace packages imported by name
  (`import { x } from "my-lib"` in a monorepo) were treated as external; both now resolve to the package source. Vitest
  type tests (`*.test-d.ts`, `*.spec-d.ts`) are classified as tests. The TypeScript and Java analyzers retry with a
  4 GB heap when 1 GB is not enough (larger projects ended with no symbols).
- `web_fetch` on pages over 60,000 characters (14.6% of cached pages, 10.4% of real calls) no longer keeps only the
  start: the whole page is cached (up to 1,000,000 characters) and the model reads the 2,000-character pieces most
  similar to the prompt, up to 15,000 characters, in page order. Measured on 18 real pages and 41 questions: answers
  about text after the old cut 0/28 → 13/28. Pieces are embedded once per page and embedding model (first read of a
  75-256k page adds 2.6-6.8 s, later questions about 1 s); without a working `embedding_model` such a page fails
  with the reason instead of being cut silently. Pages up to 60,000 characters are read whole, as before (selection
  there tied on quality and added latency).
- Hook metrics: concurrent hook calls from Claude Code and Codex could be logged with each other's client name.
- Web search health log tells a provider 429 (`rate_limited`), a captcha and a self-imposed quota pause (`paused`, not
  counted against the provider) apart from an ordinary failure.
- `project_manage action=docs`: docstring coverage of the indexed code (public functions without a docstring per file,
  coverage percent; tests only with `include_tests`), for documenting a project that started without them.
- Impact results (`graph` with `symbol`) carry the first docstring line of the definition, callers, calls and tests.
- `project_manage` for agents: every action takes `project_root` instead of `project_id`; `list` returns one short line
  per project (it returned the full jobs, scope and preview of every project, about 1 MB with 14 projects, more than
  an agent can read; the projects screen still gets the full list); an index job's result is no longer repeated as
  `stats`.

## 0.9.2 - beta

- Installer reported success after a broken Camoufox download: camoufox 0.5.6 prints the error of `fetch` and exits 0.
  The installer now catches that error and fails the step (retried 3 times), every request of the download has a
  60 s read timeout (a stalled download used to wait until the 3-minute idle limit), and the final check requires the
  Camoufox and Chromium executables on disk, so an incomplete browser can never end in "Smart Tool ready".
- Setup screen: text, model and adapter fields were unstyled boxes (inputs without a type), selects and model fields
  now look like comboboxes; the hook change opens inside the client's card in a scrollable block with Confirm and
  Cancel instead of overflowing the page; "Save behavior" works without registering the MCP first; web search keys
  are set one provider at a time from a provider selector instead of a stack of key fields.
- Product page: the display font was a family that Google Fonts does not serve (titles fell back to Arial Narrow);
  it now uses Big Shoulders Display. The page shows the current version (a test keeps it in sync with version.py),
  links to the release notes and says what the installer does on failures and older installations. A failed Pages
  deploy is retried once, the run fails unless the live page shows the version, and every release republishes it.

## 0.9.1 - beta

- Installer on a regular Windows code page (cp1252): the steps' output was garbled or crashed the step; every child
  process now writes UTF-8.
- Camoufox download (1.3 GB) looked stuck: its progress is shown every 50 MB, a stalled connection fails after 60 s and
  is retried (3 attempts), and a step is stopped only after a stretch without any output instead of a fixed 10 minutes.
  Steps run with closed stdin, so an unexpected prompt fails at once instead of waiting unseen.
- An older installation in another folder (found through its running tray or daemon, logon task, Startup script or
  agent hooks; only folders made by the installer) is stopped, its hooks are pointed at the new installation and its
  program folder is removed. Its state folders are left in place.
- Requirements now state about 2 GB of downloads and 4 GB of disk.

## 0.9.0 - beta

First release for beta testers. Windows only.

- `smart_search`: semantic + lexical search (Weaviate-style relative score fusion), results split into code, tests and
  docs, likeliest functions per chunk, per-project language profile; asks the calling agent to define the scope when no
  scope model is configured.
- `web_search`: parallel sources (DuckDuckGo, Yahoo, Wikipedia, Exa, Parallel, Keenable, Google and Startpage through a
  resident browser), bilingual queries, cache shared across sessions with volatility checks, research mode.
- `web_fetch`: reads a known URL and returns only the answer to the prompt, 24 h page cache, browser rendering for
  JavaScript pages.
- Model gateway through adapters: built-in OpenAI-compatible adapter; user adapters as Python files in
  `~/.smart-tool/adapters`.
- Optional local embedder through the mcp-memory sidecar when the gateway has no embedding model.
- PreToolUse hook for Claude Code (HTTP to the daemon) and Codex (thin command), with Redirect, Advise only and Off modes.
- Setup screen: model gateway, models, agents (MCP registration, hook install, hook behavior), web provider keys,
  contact for public APIs, local models, start at logon.
- The daemon owns its port: falls back to a free port and rewrites the smart-tool URLs the clients keep.
- Install and update with `npx @allansantos-dev/smart-tool@latest install`: the package brings uv (checksum verified)
  and a private Python 3.12 in `~/.smart-tool/runtime`, so only Node.js is required. The tray offers the update command
  when npm has a newer version. Product page on GitHub Pages.
