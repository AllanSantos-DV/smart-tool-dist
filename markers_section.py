"""The marker section of a change review: the TODO, FIXME and HACK comments the diff adds, so a promise made in a change
reaches the review. It reads the changed files at the base and now with `todo_age.markers`, which looks at comments only
(never strings or docstrings). It is advisory: nothing here blocks, and a file that cannot be read as comments is named in
`problem` instead of coming back empty.
"""
import collections
import io
import tokenize

import doc_check
import todo_age

NOTE = ("a marker counts as new when no changed file had the same marker text at the base, so a marker that only moved is "
        "not listed; resolve it, or record it where the project keeps its backlog.")


def _section(findings=(), problem="", note=""):
    return {"findings": list(findings), "problem": problem, "note": note}


def describe(item):
    """One sentence for a finding of `review`."""
    return f"`{item['marker']}` added at {item['path']}:{item['line']}: {item['text']}"


def _read(rel, text):
    """The markers of one file, raising ValueError naming the file when a Python source does not tokenize or a PowerShell source is given."""
    if rel.lower().endswith(doc_check.POWERSHELL):
        raise ValueError(f"{rel} is PowerShell, whose # comments are not read")
    if rel.lower().endswith(doc_check.PYTHON):
        try:
            list(tokenize.generate_tokens(io.StringIO(text).readline))
        except (tokenize.TokenError, SyntaxError) as exc:
            raise ValueError(f"{rel} does not tokenize ({exc})") from exc
    return todo_age.markers(rel, text)


def review(versions):
    """The markers the diff adds.

    Parameters: versions (iterable) of (project-relative path, absolute path, text before or None for a new file, text after
    or None for a deleted one), as `pr_impact._versions` gives them.
    Returns: dict {"findings": [{"path", "line", "marker", "text"}] in file and line order, "problem": str naming each file
    that could not be read ("" when all were), "note": ""}. A marker whose text a changed file already held at the base is not new.
    """
    known, added, problems = collections.Counter(), [], []
    for rel, _full, before, after in versions:
        if not doc_check.supported(rel):
            continue
        try:
            old = _read(rel, before) if before else []
            new = _read(rel, after) if after else []
        except ValueError as exc:
            problems.append(str(exc))
            continue
        known.update((item["marker"], item["text"]) for item in old)
        added += new
    findings = []
    for item in added:
        key = (item["marker"], item["text"])
        if known[key] > 0:
            known[key] -= 1
        else:
            findings.append(item)
    return _section(findings, "; ".join(problems))
