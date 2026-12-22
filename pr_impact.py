"""Impact report of a change set, in Markdown, for the description or a comment of a pull request.

It joins what Smart Tool already computes: the functions the diff touches and the tests to run (affected_tests), the
callers of each touched function and the tests that reach it (code_impact), the documentation anchors the change leaves
out of date (doc_scope), the files that usually change with the diff's files and are missing from it, the import cycles
through the changed files and the changed files that are hotspots (code_health), the new functions no caller or test reaches (code_health), the callers that still name a function
the diff removed or renamed and the callers of those whose signature changed (removed_callers), the decision notes that name a touched function (dossier) and the notes the
edit hook would have added to the whole diff (hook_decision), the unsafe calls the diff adds, the touched functions whose complexity grew and
the call chain that reaches each touched function from an entry point (diff_sections), which only a caller that asks for
it gets because it builds the whole documentation model, and the tests the diff adds that assert nothing, the tests it deletes and
the environment variables it starts reading that no doc names (tests_section, env_section) and the TODO, FIXME and HACK
markers it adds (markers_section).
Nothing is published: the agent pastes the report where it belongs.
"""
import os
import time

import affected_tests
import assertless
import code_health
import code_impact
import complexity
import config
import dependencies_section
import diff_sections
import doc_check
import doc_refs_section
import doc_scope
import dossier
import duplicates_section
import env_section
import hook_decision
import markers_section
import new_links_section
import removed_callers
import tests_section

MAX_FUNCTIONS = 15
MAX_CALLERS = 8
TEST_DEPTH = 3
MAX_CHECKED_FILES = 50
MAX_COUPLED = 10
MAX_HOTSPOTS = 10
ALL_ROWS = 100000
BUDGET_SECONDS = 45
_NOT_READ = object()


class _Budget:
    """The time the optional steps of one report may use together.

    Parameters: seconds (int or float) the budget, counted from the creation. `cut` holds the name of each step that was
    skipped because the deadline had passed, once each, in the order they were skipped; `unread` the changed files `_versions`
    left unread for the same reason; `problem` is the sentence a skipped step answers in the place of its result.
    """

    def __init__(self, seconds):
        self.seconds = seconds
        self.deadline = time.monotonic() + seconds
        self.cut = []
        self.unread = []
        self.problem = f"the time limit of {seconds:g} s was used up before this check"

    def expired(self):
        """Whether the deadline has passed."""
        return time.monotonic() >= self.deadline

    def ran(self, name, step, otherwise):
        """The result of `step()`, or `otherwise` (and `name` recorded in `cut`) when the deadline has passed."""
        if not self.expired():
            return step()
        if name not in self.cut:
            self.cut.append(name)
        return otherwise


def _callers(root, label, view_id):
    """Callers and reaching tests of one touched function, or None when the function is new and nothing calls it yet."""
    try:
        found = code_impact.impact(root, label, view_id, depth=TEST_DEPTH, limit=MAX_CALLERS)
    except ValueError:
        return None
    return found["callers"], found["counts"]["callers"], found["counts"]["tests"]


def _versions(root, base, changes, budget=None):
    """The text of each changed file at the base and now.

    Parameters: root (str) project folder; base (str) git revision; changes (dict) the `affected_tests.affected` answer;
    budget (`_Budget` or None) with one, every changed file is read, the test files first, until the budget's deadline passes
    and the files not yet read are appended to `budget.unread`; without one only the first `MAX_CHECKED_FILES` files are read.
    Returns: list of (project-relative path, absolute path, text at the base or None when the file is new, text now or None
    when the file is gone), sorted by path; files that cannot be read as text are left out.
    """
    paths = sorted({*changes["changed"]["code"], *changes["changed"]["tests"], *changes["changed"]["other"]})
    if budget is None:
        paths = paths[:MAX_CHECKED_FILES]
    else:
        tests = set(changes["changed"]["tests"])
        paths = [*(rel for rel in paths if rel in tests), *(rel for rel in paths if rel not in tests)]
    found = []
    for position, rel in enumerate(paths):
        if budget is not None and budget.expired():
            budget.unread.extend(sorted(paths[position:]))
            break
        full = os.path.join(root, *rel.split("/"))
        after = None
        if os.path.isfile(full):
            try:
                with open(full, encoding="utf-8") as stream:
                    after = stream.read()
            except (OSError, UnicodeDecodeError):
                continue
        try:
            before = affected_tests._git(root, "show", f"{base}:./{rel}")
        except ValueError:
            before = None
        found.append((rel, full, before, after))
    return sorted(found, key=lambda item: item[0])


def _hook_notes(versions):
    """The edit hook's notes over the changed files of the diff, which commits made without the hook never got.

    Parameters: versions (list) `_versions` of the diff.
    Returns: tuple (str notes, "" when nothing is worth saying; str problem, "" when the checks ran). The unsafe calls are left
    out: the report has a section of their own.
    """
    triples = [(full, before, after) for _rel, full, before, after in versions if after is not None]
    cfg = {**config.load_config(), "risky_mode": "off"}
    try:
        return hook_decision.review_diff(triples, cfg), ""
    except (OSError, ValueError, RuntimeError) as exc:
        return "", f"the edit checks could not run: {exc}"


def _reviewed(root, versions, changed_code, review, key, what):
    """The answers of `review` over the changed code files that have something under `key`, or the reason it could not run.

    Returns: tuple (list of answers; str problem, "" when the check ran).
    """
    answers = []
    try:
        for rel, _full, before, after in versions:
            if rel in changed_code:
                answer = review(root, rel, before, after or "")
                if answer[key]:
                    answers.append(answer)
    except (OSError, ValueError, RuntimeError) as exc:
        return answers, f"the callers of {what} could not be read: {exc}"
    return answers, ""


def _removed_callers(root, versions, changed_code):
    """The callers that still name a function the diff removed or renamed, in the changed code files.

    Returns: tuple (list of answers of `removed_callers.review`, one per file that lost a function; str problem, "" when the
    check ran).
    """
    return _reviewed(root, versions, changed_code, removed_callers.review, "removed", "removed functions")


def _signature_callers(root, versions, changed_code):
    """The callers outside the file of the functions whose signature the diff changed, in the changed code files.

    Returns: tuple (list of answers of `removed_callers.signature_review`, one per file with a changed signature; str problem,
    "" when the check ran).
    """
    return _reviewed(root, versions, changed_code, removed_callers.signature_review, "changed", "functions with a changed signature")


def _also_defined(item):
    return f" A function named {item['name'].rpartition('.')[2]} also exists in {', '.join(item['also_defined_in'])}." \
        if item["also_defined_in"] else ""


def _callers_section(answers, problem, title, key, finding, quiet_text):
    """The Markdown lines of one caller section, none when there is nothing to say.

    Parameters: answers (list) of `removed_callers` answers; problem (str) why the check could not run, "" when it ran;
    title (str) the `###` heading; key (str) the answer key holding the names of the functions concerned; finding (str)
    format of a caller line over `item` and `sites`; quiet_text (str) format of the line for names with no caller.
    """
    if not answers and not problem:
        return []
    lines = [f"### {title}", ""]
    for answer in answers:
        for item in answer["findings"]:
            lines.append(finding.format(item=item, sites=removed_callers.sites_text(item), also=_also_defined(item)))
        quiet = [name for name in answer[key] if name not in {item["name"] for item in answer["findings"]}]
        if quiet:
            lines.append(quiet_text.format(names=", ".join(f"`{name}`" for name in quiet)))
    lines += list(dict.fromkeys(answer["note"] for answer in answers if answer["note"]))
    return lines + ([problem] if problem else []) + [""]


def _removed_lines(answers, problem):
    """The Markdown lines of the section on removed or renamed functions, none when the diff removes no function."""
    return _callers_section(answers, problem, "Callers of removed or renamed functions", "removed",
                            "- `{item[name]}` ({item[path]}) is gone and is still called from {sites}.{also}",
                            "No caller was found for the removed {names}.")


def _signature_lines(answers, problem):
    """The Markdown lines of the section on functions whose signature changed, none when the diff changes no signature."""
    return _callers_section(answers, problem, "Callers of functions whose signature changed", "changed",
                            "- `{item[name]}` ({item[path]}) has a new signature and is called from {sites} outside the file.{also}",
                            "No caller outside the file was found for {names}, whose signature changed.")


def _coupled(root, view_id, changes):
    """Files that usually change with the diff's files but are not in it, or the reason none could be computed."""
    paths = sorted({*changes["changed"]["code"], *changes["changed"]["tests"], *changes["changed"]["other"]})
    try:
        found = code_health.coupled_with(root, paths, view_id, MAX_COUPLED)
    except ValueError as exc:
        return [], f"The change coupling was not read: {exc}"
    return found["files"], f"The change coupling was not read: {found['note']}" if found["note"] else None


def _cycles(root, view_id, changed_code):
    """Import cycles that contain a changed code file, or the reason none could be computed.

    Returns: tuple (list of `code_health.import_cycles` entries; str note, what the graph cut; str problem, "" when the
    cycles were read).
    """
    try:
        found = code_health.import_cycles(root, view_id, limit=ALL_ROWS)
    except (ValueError, RuntimeError) as exc:
        return [], "", f"The import cycles were not read: {exc}"
    return [c for c in found["cycles"] if changed_code.intersection(c["files"])], found["note"], ""


def _hotspots(root, view_id, changed_code):
    """Changed code files among the hotspots of the project, or the reason none could be computed.

    Returns: tuple (list of `code_health.hotspots` rows, riskiest first; str problem, "" when the history was read).
    """
    try:
        found = code_health.hotspots(root, view_id, limit=ALL_ROWS)
    except (ValueError, RuntimeError) as exc:
        return [], f"The hotspots were not read: {exc}"
    if found["note"]:
        return [], f"The hotspots were not read: {found['note']}"
    return [f for f in found["files"] if f["path"] in changed_code][:MAX_HOTSPOTS], ""


def _added_functions(versions, changed_code):
    """The (path, qualified name) pairs of the functions the diff adds: those a changed code file defines now and did not at
    the base, every function of a new file included."""
    added = set()
    for rel, _full, before, after in versions:
        if rel in changed_code and after is not None and doc_check.supported(rel):
            known = {f["name"] for f in doc_check.functions(rel, before)} if before is not None else set()
            added.update((rel, f["name"]) for f in doc_check.functions(rel, after) if f["name"] not in known)
    return added


def _new_dead(root, view_id, versions, changed_code):
    """The functions the diff adds that no function and no test calls, from `code_health.dead_code`.

    Returns: tuple (list of `dead_code` entries; str note, what the graph cut; str problem, "" when the check ran). Nothing is
    asked of the graph when the diff adds no function.
    """
    added = _added_functions(versions, changed_code)
    if not added:
        return [], "", ""
    try:
        found = code_health.dead_code(root, view_id, limit=ALL_ROWS)
    except (ValueError, RuntimeError) as exc:
        return [], "", f"The new functions without a caller were not read: {exc}"
    return [f for f in found["no_caller"] if (f["path"], f["name"]) in added], found["graph_note"], ""


def _new_dead_lines(dead, note, problem):
    """The Markdown section on new functions nothing calls; left out when the diff adds none or all have a caller, unless
    the graph was cut or the check could not run, which are said."""
    if not (dead or note or problem):
        return []
    lines = ["### New functions nothing calls", ""]
    lines += [f"- `{f['name']}` ({f['path']}:{f['line']})" + ("" if f["public"] else " - private") for f in dead]
    if dead:
        lines.append("Candidates from the static call graph (Python and Go only): a call through a framework, a decorator or a "
                     "name built at run time is not seen.")
    elif not problem:
        lines.append(f"No new function without a caller was found. {note}".rstrip())
        note = ""
    lines += [note] if note else []
    return lines + ([problem] if problem else []) + [""]


def _duplicate_lines(section, limit):
    """The Markdown section on copied functions; left out when the changed files copy nothing, and said when the check could
    not run."""
    if section["checked"] and not section["findings"]:
        return []
    lines = ["### Duplicated functions", ""]
    if not section["checked"]:
        return lines + [f"Not checked: {section['problem']}.", ""]
    shown = section["findings"][:limit]
    lines += [f"- {duplicates_section.describe(item)}" for item in shown]
    if len(section["findings"]) > len(shown):
        lines.append(f"- ... and {len(section['findings']) - len(shown)} more")
    return lines + ["", "Advisory: reuse the existing function unless the copy is intentional (a move, a deliberate fork).", ""]


def _advisory_lines(title, section, describe, limit, advisory, notes=()):
    """The Markdown section of one advisory check; left out when it found nothing, unless it could not run or left something
    unsaid (`notes`)."""
    if not (section["findings"] or section["problem"] or notes):
        return []
    lines = [f"### {title}", ""]
    shown = section["findings"][:limit]
    lines += [f"- {describe(item)}" for item in shown]
    if len(section["findings"]) > len(shown):
        lines.append(f"- ... and {len(section['findings']) - len(shown)} more")
    if section["findings"]:
        lines += ["", advisory]
    lines += list(notes)
    lines += [f"Not checked: {section['problem']}."] if section["problem"] else []
    return lines + [""]


def _shape_lines(cycles, cycles_note, cycles_problem, hotspots, hotspots_problem, changed_code):
    """The Markdown sections on import cycles and hotspots of the changed files; a section with nothing to say is left out
    unless the graph was cut or the check could not run, which are said."""
    lines = []
    if cycles or cycles_note or cycles_problem:
        lines += ["### Import cycles through the changed files", ""]
        lines += [f"- {c['size']} files import each other, directly or through a chain: "
                  + ", ".join(f"`{f}`" for f in c["files"]) + "; changed: "
                  + ", ".join(f"`{f}`" for f in c["files"] if f in changed_code) for c in cycles]
        if not cycles and not cycles_problem:
            lines.append(f"No cycle through the changed files was found. {cycles_note}")
        lines += [cycles_problem] if cycles_problem else []
        lines.append("")
    if hotspots or hotspots_problem:
        lines += ["### Changed files that are hotspots", ""]
        lines += [f"- `{f['path']}`: {f['commits']} commits, {f['lines']} lines, last changed {f['last_change']}" for f in hotspots]
        lines += [hotspots_problem] if hotspots_problem else []
        lines.append("")
    return lines


def _decisions(root, labels):
    """Decision notes and commit messages that name each touched function (`dossier.notes_about`, whose rule keeps a
    single word out of ordinary prose).

    Returns: tuple (dict label -> list of hits, str problem, "" when the search ran whole).
    """
    found, reasons = {}, []
    for label in labels:
        rel, _, qualified = label.partition("::")
        if not qualified:
            continue
        answer = dossier.notes_about(root, rel, qualified)
        reasons += [reason for reason in answer["reasons"] if reason not in reasons]
        if answer["hits"]:
            found[label] = answer["hits"]
    return found, f"The notes search was cut: {'; '.join(reasons)}" if reasons else ""


def _stale(root, view_id, paths):
    """Documentation findings that sit on the changed files, or the reason none could be computed."""
    if not os.path.isdir(os.path.join(root, doc_scope.DOCS_DIR)):
        return [], "docs/scope is not generated in this project; run project_manage action=docs generate=true."
    found = doc_scope.check(root, view_id, limit=200)["findings"]
    return [f for f in found if f["issue"] != "broken_link" and f["id"].rpartition("::")[0] in paths], None


def report(root, base="HEAD", limit=30, view_id=None, links=False, reach=False, budget_seconds=BUDGET_SECONDS):
    """Impact of the changes since base.

    Parameters: root (str) project folder; base (str) git revision; limit (int) rows per list; view_id (str or None);
    links (bool) read the external links the diff adds and list the ones that look dead (network use, off by default);
    reach (bool) add the entry-point chain of each touched function (seconds long, off by default, so the pre-push hook
    and the comment never wait for it); budget_seconds (int or float, above 0) the time the checks that follow the tests to
    run may use together: a check not started by then is left out and named in `cut` and in the last section, and the
    changed files not yet read by then are counted there; every changed file is read otherwise.
    Returns: dict with 'markdown' and the data behind it (touched, tests, stale_anchors, commands, run_all, and the sections
    duplicates, doc_refs, dependencies, new_links, risky_calls, complexity_growth, assertless_tests, deleted_tests, new_env_reads, new_markers and reached, which is empty unless
    `reach`, and cut, the names of the checks the time limit left out).
    Raises: ValueError when `links` or `reach` is not a boolean or `budget_seconds` is not a number above 0.
    """
    if type(links) is not bool:
        raise ValueError("links must be true or false")
    if type(reach) is not bool:
        raise ValueError("reach must be true or false")
    if type(budget_seconds) not in (int, float) or not budget_seconds > 0:
        raise ValueError("budget_seconds must be a number above 0")
    budget = _Budget(budget_seconds)
    changes = affected_tests.affected(root, base, ALL_ROWS, view_id)
    tests_to_run = changes["tests"][:limit]
    changed_code = set(changes["changed"]["code"])
    touched = changes["touched_functions"][:MAX_FUNCTIONS]
    callers = {label: budget.ran("callers of the touched functions", lambda: _callers(root, label, view_id), _NOT_READ)
               for label in touched}
    unread = [label for label in touched if callers[label] is _NOT_READ]
    stale, stale_note = budget.ran("documentation left out of date", lambda: _stale(root, view_id, changed_code),
                                   ([], budget.problem))
    untested = [label for label in touched if callers[label] is None or label not in unread and callers[label][2] == 0]
    versions = _versions(root, base, changes, budget)
    notes, notes_problem = budget.ran("edit checks over the whole diff", lambda: _hook_notes(versions), ("", budget.problem))
    duplicated = budget.ran("duplicated functions", lambda: duplicates_section.review(root, versions),
                            duplicates_section._section(False, problem=budget.problem))
    stale_refs = budget.ran("documentation that still names removed code", lambda: doc_refs_section.review(root, versions),
                            doc_refs_section._section(False, problem=budget.problem))
    dependencies = budget.ran("dependencies", lambda: dependencies_section.review(root, versions, view_id),
                              dependencies_section._section(False, problem=budget.problem))
    new_links = new_links_section.review(versions) if links else new_links_section.disabled()
    removed, removed_problem = budget.ran("callers of removed or renamed functions",
                                          lambda: _removed_callers(root, versions, changed_code), ([], budget.problem))
    resigned, resigned_problem = budget.ran("callers of functions whose signature changed",
                                            lambda: _signature_callers(root, versions, changed_code), ([], budget.problem))
    coupled, coupled_note = budget.ran("files that usually change with these", lambda: _coupled(root, view_id, changes),
                                       ([], budget.problem))
    decisions, decisions_note = budget.ran("decision notes of the touched functions", lambda: _decisions(root, touched),
                                           ({}, budget.problem))
    cycles, cycles_note, cycles_problem = budget.ran(
        "import cycles through the changed files",
        lambda: _cycles(root, view_id, changed_code) if changed_code else ([], "", ""), ([], "", budget.problem))
    hotspots, hotspots_problem = budget.ran(
        "changed files that are hotspots",
        lambda: _hotspots(root, view_id, changed_code) if changed_code else ([], ""), ([], budget.problem))
    new_dead, new_dead_note, new_dead_problem = budget.ran(
        "new functions nothing calls", lambda: _new_dead(root, view_id, versions, changed_code), ([], "", budget.problem))
    risky = budget.ran("risky calls the diff adds", lambda: diff_sections.risky(versions),
                       diff_sections._section(problem=budget.problem))
    complex_growth = budget.ran("complexity that grew", lambda: diff_sections.grown(versions, touched),
                                diff_sections._section(problem=budget.problem))
    changed_tests = set(changes["changed"]["tests"])
    read = {rel for rel, _full, _before, _after in versions}
    late = set(budget.unread)
    late_sentence = f"the time limit of {budget_seconds:g} s ran out first"
    unread_tests = changed_tests - read - late
    unread_note = [f"{len(unread_tests)} changed test file(s) were not read: not UTF-8 text."] if unread_tests else []
    unread_note += [f"{len(late & changed_tests)} changed test file(s) were not read: {late_sentence}."] if late & changed_tests else []
    unread_files = {*changes["changed"]["code"], *changes["changed"]["other"]} - changed_tests - read - late
    hollow = budget.ran("tests the diff adds that assert nothing", lambda: tests_section.assertless_tests(versions, changed_tests),
                        tests_section._section(problem=budget.problem))
    dropped = budget.ran("tests the diff deletes", lambda: tests_section.deleted(versions, changed_tests),
                         tests_section._section(problem=budget.problem))
    env_reads = budget.ran("environment variables the diff starts reading", lambda: env_section.review(root, versions),
                           env_section._section(problem=budget.problem))
    new_markers = budget.ran("markers the diff adds", lambda: markers_section.review(versions),
                             markers_section._section(problem=budget.problem))
    chains = diff_sections.reached(root, view_id, touched if reach else [])
    lines = [f"## Impact of the change against `{base}`", "",
             f"{changes['counts']['changed_files']} changed file(s), {len(changes['touched_functions'])} touched "
             f"function(s), {changes['counts']['tests']} test file(s) to run.", ""]
    if changes["touched_functions"]:
        lines += ["### Touched functions and who calls them", "",
                  "| Function | Callers | Tests | Called from |", "|---|---|---|---|"]
        for label in touched:
            reached = callers[label]
            if reached is _NOT_READ:
                lines.append(f"| `{label}` | not read | not read | time limit |")
                continue
            if reached is None:
                lines.append(f"| `{label}` | 0 | none | new: nothing calls it yet |")
                continue
            sites, total, tests = reached
            shown = ", ".join(f"`{s['function']}` ({s['path']}:{s['line']})" for s in sites)
            more = f" (+{total - len(sites)} more)" if total > len(sites) else ""
            lines.append(f"| `{label}` | {total} | {tests or 'none'} | {shown or '-'}{more} |")
        if len(changes["touched_functions"]) > len(touched):
            lines.append(f"\n{len(changes['touched_functions']) - len(touched)} more touched function(s) not listed.")
        lines.append("")
        lines += ["### Touched functions no test reaches", ""]
        lines += [f"- `{label}`" for label in untested]
        if unread:
            lines.append(f"{len(unread)} touched function(s) were not read before the time limit, so their tests are not known.")
        elif not untested:
            lines.append("Every touched function is reached by a test.")
        lines.append("")
    lines += _removed_lines(removed, removed_problem)
    lines += _signature_lines(resigned, resigned_problem)
    lines += ["### Documentation left out of date", ""]
    if stale_note:
        lines += [stale_note, ""]
    elif stale:
        lines += [f"- `{f['id']}`: {f['issue'].replace('_', ' ')} ({f['file']}:{f['line']})" for f in stale]
        lines += ["", "Regenerate with `project_manage action=docs generate=true` and review the prose of these entries.", ""]
    else:
        lines += ["No documented entry in the changed files is out of date.", ""]
    lines += ["### Edit checks over the whole diff", "", notes or notes_problem or "The edit checks find nothing to add."]
    if unread_files:
        lines.append(f"{len(unread_files)} changed file(s) were not read by the checks over the diff: not UTF-8 text.")
    if late:
        lines.append(f"{len(late)} changed file(s) were not read by the checks over the diff: {late_sentence}.")
    lines.append("")
    lines += _duplicate_lines(duplicated, limit)
    lines += _advisory_lines("Documentation that still names removed code", stale_refs, doc_refs_section.describe, limit,
                             "Advisory: update these lines, or keep the old name if the removal was a mistake.")
    lines += _advisory_lines("Dependencies", dependencies, dependencies_section.describe, limit,
                             "Advisory: a package imported under another name than its package name, or loaded by a tool or a "
                             "config file, is not seen; read the confidence and the reason of each line.", dependencies["notes"])
    lines += _advisory_lines("New external links that may be dead", new_links, new_links_section.describe, limit,
                             "Advisory: an error is not proof the page is gone; open the link before changing it.",
                             [new_links_section.cut_sentence(new_links["not_checked"])] if new_links["not_checked"] else ())
    if touched:
        lines += ["### Decision notes of the touched functions", ""]
        lines += [f"- `{label}`: `{hit['id']}` {hit['title']}" for label, hits in decisions.items() for hit in hits]
        if not decisions and not decisions_note:
            lines.append("No decision note or commit message names a touched function.")
        lines += ([decisions_note] if decisions_note else []) + [""]
    lines += ["### Files that usually change with these", ""]
    if coupled_note:
        lines += [coupled_note, ""]
    elif coupled:
        lines += [f"- `{f['path']}` changed in {f['shared']} commits with `{f['with']}` ({f['degree']}%) and is not in this diff"
                  for f in coupled] + [""]
    else:
        lines += ["No file that usually changes with these is missing from the diff.", ""]
    lines += _shape_lines(cycles, cycles_note, cycles_problem, hotspots, hotspots_problem, changed_code)
    lines += _new_dead_lines(new_dead, new_dead_note, new_dead_problem)
    lines += _advisory_lines("Risky calls the diff adds", risky, diff_sections.describe_risky, limit,
                             "Advisory: calls that are almost never safe on input the code does not control; use the safe form "
                             "(a list of arguments, safe_load, a verified connection) or confirm the input is trusted. A call "
                             "that is unsafe through a variable or a wrapper is not seen.")
    lines += _advisory_lines("Complexity that grew", complex_growth, diff_sections.describe_grown, limit,
                             f"Advisory: {complexity.NOTE}")
    lines += _advisory_lines("Tests the diff adds that assert nothing", hollow, tests_section.describe_assertless, limit,
                             f"Advisory: {assertless.NOTE}", unread_note)
    lines += _advisory_lines("Tests the diff deletes", dropped, tests_section.describe_deleted, limit,
                             "Advisory: a test that was renamed or moved to another file is listed too; confirm that what it "
                             "checked is still tested.", unread_note)
    lines += _advisory_lines("Environment variables the diff starts reading that no doc names", env_reads, env_section.describe,
                             limit, f"Advisory: {env_section.NOTE}")
    lines += _advisory_lines("Markers the diff adds (TODO, FIXME, HACK)", new_markers, markers_section.describe, limit,
                             f"Advisory: {markers_section.NOTE}")
    lines += _advisory_lines("How it is reached", chains, diff_sections.describe_reached, limit,
                             "Advisory: one shortest static chain from an entry point; other chains may exist.",
                             [chains["note"]] if chains["note"] and chains["findings"] else ())
    if touched and not reach:
        lines += ["The entry-point chains of the touched functions are not computed by default: `reach=true` adds them.", ""]
    lines += ["### Tests to run", ""]
    if tests_to_run:
        lines += [f"- `{t['path']}`: {t['why']}" for t in tests_to_run]
        if len(changes["tests"]) > len(tests_to_run):
            lines.append(f"- ... and {len(changes['tests']) - len(tests_to_run)} more")
        lines += [""] + [f"`{c['command']}` (in `{c['cwd']}`)" if c.get("command") else f"{c['reason']} ({', '.join(c['files'])})"
                         for c in changes["commands"]]
    else:
        lines.append("No test reaches the changed code through imports or static calls.")
    if changes["run_all"]:
        lines += ["", "Run the whole suite: " + "; ".join(changes["run_all_reasons"]) + "."]
    if changes.get("truncated"):
        lines += ["", changes["note"]]
    if budget.cut or budget.unread:
        used = f"The report used up its time limit of {budget_seconds:g} s (`budget_seconds`)"
        lines += ["", "### Left out by the time limit", "", f"{used}; these checks did not run:" if budget.cut else f"{used}."]
        lines += [f"- {name}" for name in budget.cut]
        if budget.unread:
            lines += ["", f"{len(budget.unread)} changed file(s) were not read by the checks over the diff."]
    return {"base": base, "markdown": "\n".join(lines).rstrip("\n") + "\n", "touched": touched,
            "callers": {label: (reached[1] if reached else 0) for label, reached in callers.items() if reached is not _NOT_READ},
            "untested": untested, "coupled": coupled, "cycles": cycles, "hotspots": hotspots, "new_without_caller": new_dead, "decisions": decisions, "decisions_note": decisions_note,
            "edit_checks": notes or notes_problem, "duplicates": duplicated,
            "doc_refs": stale_refs, "dependencies": dependencies, "new_links": new_links, "risky_calls": risky,
            "complexity_growth": complex_growth, "assertless_tests": hollow, "deleted_tests": dropped,
            "new_env_reads": env_reads, "new_markers": new_markers, "reached": chains,
            "removed_callers": [item for answer in removed for item in answer["findings"]],
            "signature_callers": [item for answer in resigned for item in answer["findings"]],
            "stale_anchors": stale, "stale_note": stale_note, "tests": tests_to_run,
            "commands": changes["commands"], "run_all": changes["run_all"], "counts": changes["counts"],
            "cut": budget.cut}
