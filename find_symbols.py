"""Functions, methods and classes of the code graph found by name, file and number of callers, for the agent that remembers
only part of a name. A name with `*`, `?` or `[` is a glob over the whole name; any other word matches part of a name; both
ignore case. A path is a glob over the project-relative file path. With body the text of each definition comes with it."""
import fnmatch
import os
import re

import code_graph
import code_impact

DEFAULT_LIMIT = 30
BODY_LINES = 120
NOTE = ("A name with *, ? or [ is a glob over the whole name and any other word matches part of it, in any case; path is a "
        "glob over the file path; callers counts the distinct functions that call the symbol in the static code graph, so a "
        "call through reflection or an interface is not counted. Most called first, then by file and line. With body=true each row "
        f"also carries the text of the definition (at most {BODY_LINES} lines, `body_truncated` says when it was cut).")


def _matcher(name):
    """A predicate over a symbol name for the given name filter, or None when no name filter is given."""
    if not name:
        return None
    wanted = name.lower()
    if any(char in wanted for char in "*?["):
        return lambda candidate: fnmatch.fnmatchcase(candidate.lower(), wanted)
    return lambda candidate: wanted in candidate.lower()


def _with_body(root, row):
    """The row with the text of its definition read from the working tree: `body`, and `body_truncated` when cut."""
    start, end = (int(n) for n in row["lines"].split("-"))
    try:
        with open(os.path.join(root, *row["path"].split("/")), encoding="utf-8", errors="replace") as stream:
            lines = re.split(r"\r\n|\r|\n", stream.read())[start - 1:end]
    except OSError as exc:
        return {**row, "body": None, "body_error": f"{type(exc).__name__}: {exc}"}
    return {**row, "body": "\n".join(lines[:BODY_LINES]), "body_truncated": len(lines) > BODY_LINES}


def report(root, name=None, path=None, min_callers=0, view_id=None, limit=DEFAULT_LIMIT, body=False):
    """The graph symbols that pass every filter given.

    Parameters: root (str) project folder; name (str or None) part of the name or a glob; path (str or None) file glob;
    min_callers (int) fewest distinct calling functions; view_id (str or None) index view; limit (int) rows returned;
    body (bool) also return the text of each returned definition (refused with view_id).
    Returns: dict {"symbols": [{"name", "kind", "path", "lines", "callers"} plus "body" and "body_truncated" with body],
    "total": int, "note": str}.
    Raises: ValueError when no filter is given (the whole graph is not an answer) or the code graph is empty.
    """
    if not name and not path and not min_callers:
        raise ValueError("Pass name, path or min_callers: find_symbols filters the code graph and does not list all of it.")
    if body and view_id:
        raise ValueError("body reads the working tree, so it cannot be combined with view_id: the lines of an older view may not match it.")
    data = code_graph.build_current(root, view_id, shared=True)
    if not data.get("symbols"):
        raise ValueError(f"The code graph of {root} is empty: index the project first (project_manage action=index).")
    callers, _callees = code_impact.call_index(data["calls"])
    matches_name = _matcher(name)
    found = []
    for symbol in data["symbols"]:
        count = len({call["source"] for call in callers.get(symbol["id"], ())} - {symbol["id"]})
        if matches_name and not matches_name(symbol["name"]):
            continue
        if path and not fnmatch.fnmatchcase(symbol["path"], path):
            continue
        if count < min_callers:
            continue
        found.append({"name": symbol["name"], "kind": symbol.get("kind"), "path": symbol["path"],
                      "lines": f"{symbol['start_line']}-{symbol['end_line']}", "callers": count})
    found.sort(key=lambda row: (-row["callers"], row["path"], int(row["lines"].split("-")[0])))
    note = NOTE + (f" {code_graph.left_out_sentence(data)}" if data.get("truncated") else "")
    rows = [_with_body(root, row) for row in found[:limit]] if body else found[:limit]
    return {"symbols": rows, "total": len(found), "note": note}
