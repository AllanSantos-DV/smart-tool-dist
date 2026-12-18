"""Two sections of a change review about the tests of a diff: the tests it adds that assert nothing and the tests it deletes.
Both read only the changed test files, at the base and now, with the test and assertion rules of `assertless`. Each is
advisory: nothing here blocks, and a check that cannot run says why instead of coming back empty.
"""
import ast
import re

import assertless
import doc_check

_QUOTED = re.compile(r"""(["'`])((?:\\.|(?!\1)[^\\])*)\1""", re.S)
_SPACE = re.compile(r"\s+")
_BLOCK = re.compile(r"(?<![\w$.])(?:describe|suite|context)\b((?:\.\w+)*)")


def _section(findings=(), problem="", note=""):
    return {"findings": list(findings), "problem": problem, "note": note}


def _first_argument(text):
    """The first argument of a call, from the text just after its opening parenthesis: up to the first comma or closing
    bracket outside strings and nested brackets."""
    depth, quote, index = 0, "", 0
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                index += 1
            elif char == quote:
                quote = ""
        elif char in "'\"`":
            quote = char
        elif char in "([{":
            depth += 1
        elif depth == 0 and char in ",)]}":
            break
        elif char in ")]}":
            depth -= 1
        index += 1
    return text[:index]


def _title_text(argument):
    """A title argument as the name shows it: in single quotes when it is a string or template literal, else its text."""
    literal = _QUOTED.fullmatch(argument)
    return f"'{literal.group(2)}'" if literal else _SPACE.sub(" ", argument)


def _script_title(lines, start, fallback):
    """The title of the `it(...)` or `test(...)` call that receives the callback starting at 1-based line `start`.

    Parameters: lines (list of str) the file's lines; start (int); fallback (str) the name when no title can be read.
    Returns the first argument of the call (see `_title_text`), or `fallback` when no such call receives the callback.
    """
    site = assertless._script_call_site(lines, start)
    if site is None:
        return fallback
    number, call = site
    argument = _first_argument(lines[number][call.end():] + "\n" + "\n".join(lines[number + 1:start])).strip()
    return _title_text(argument) or fallback


def _after_space(text, index):
    """The index of the first character at or after `index` that is not white space."""
    while index < len(text) and text[index].isspace():
        index += 1
    return index


def _block_titles(text):
    """The titles of the `describe`, `suite` and `context` blocks of a script test file's text, whatever their modifiers
    (`.only`, `.skip`, `.each(table)(...)`, `.each` with a tagged template).

    Returns: dict {1-based line where the block's callback starts: title}. A block with no title or no callback is left out.
    """
    found = {}
    for head in _BLOCK.finditer(text):
        index = _after_space(text, head.end())
        if ".each" in head.group(1):
            if text.startswith("`", index):
                table = _QUOTED.match(text, index)
                index = table.end() if table else len(text)
            elif text.startswith("(", index):
                index = index + 1 + len(_first_argument(text[index + 1:])) + 1
            index = _after_space(text, index)
        if not text.startswith("(", index):
            continue
        title = _first_argument(text[index + 1:])
        after = index + 1 + len(title)
        if not title.strip() or not text.startswith(",", after):
            continue
        callback = _after_space(text, after + 1)
        found.setdefault(text.count("\n", 0, callback) + 1, _title_text(title.strip()))
    return found


def _describe_titles(clean, functions):
    """The blocks of a script test file: [(start line, end line, title)] in file order.

    Parameters: clean (list of str) the file's lines without comments; functions (list) the file's analyzer functions.
    """
    titles = _block_titles("\n".join(clean))
    return sorted((function["start"], function["end"], titles[function["start"]])
                  for function in functions if function["name"] == "callback" and function["start"] in titles)


def _tests(path, text):
    """The tests of one test file's text.

    Parameters: path (str) project-relative path, whose suffix picks the language; text (str or None).
    Returns: dict {name: {"name", "line", "asserts": bool}}. A JavaScript or TypeScript test is named by the title of its
    `it(...)` or `test(...)` call, since every callback has the same function name, led by the titles of the `describe`,
    `suite` or `context` blocks around it ("'outer' > 'inner' > 'title'"); the second and later test with the same name
    carry " #2", " #3"... in file order, so that deleting one of them is a deletion.
    Raises: ValueError naming the file when its text does not compile or the analyzer cannot read it: a file that cannot be
    read has no tests to compare, which is not the same as having none.
    """
    exts = assertless._language(path)
    if text is None or exts is None or not doc_check.supported(path):
        return {}
    symbols = None
    if exts == doc_check.PYTHON:
        try:
            ast.parse(text)
        except (SyntaxError, ValueError) as exc:
            raise ValueError(f"{path} has a syntax error at line {getattr(exc, 'lineno', None) or '?'}: "
                             f"{getattr(exc, 'msg', None) or exc}") from exc
    elif exts in (doc_check.SCRIPT, doc_check.JAVA):
        symbols, reason = doc_check.analyze_status(path, text)
        if reason:
            raise ValueError(f"{path} could not be analyzed: {reason}")
    lines = text.split("\n")
    clean = assertless._without_comments(path, text)
    found, occurrences = {}, {}
    every = sorted(doc_check.functions(path, text, symbols), key=lambda function: (function["start"], function["end"]))
    blocks = _describe_titles(clean, every) if exts == doc_check.SCRIPT else []
    for function in every:
        symbol = {"name": function["name"], "start_line": function["start"]}
        if function["end"] > len(lines) or not assertless._is_test(symbol, exts, lines):
            continue
        name = function["name"]
        if exts == doc_check.SCRIPT:
            around = [title for start, end, title in blocks if start <= function["start"] and function["end"] <= end
                      and (start, end) != (function["start"], function["end"])]
            name = " > ".join([*around, _script_title(lines, function["start"], function["signature"])])
        body = "\n".join(clean[function["start"] - 1:function["end"]])
        occurrences[name] = occurrences.get(name, 0) + 1
        if occurrences[name] > 1:
            name = f"{name} #{occurrences[name]}"
        found[name] = {"name": name, "line": function["start"], "asserts": bool(assertless._LANGUAGES[exts].search(body))}
    return found


def _changed(versions, tests, keep):
    """The (path, test) pairs `keep(before_tests, after_tests)` selects in each changed test file, in file and line order.

    Returns: tuple (list of findings; str problem naming each file that could not be read, "" when all were). A file that
    could not be read, at the base or now, yields no finding.
    """
    findings, problems = [], []
    for rel, _full, before, after in versions:
        if rel in tests:
            try:
                kept = keep(_tests(rel, before), _tests(rel, after))
            except ValueError as exc:
                problems.append(str(exc))
                continue
            findings += [{"path": rel, "name": item["name"], "line": item["line"]} for item in kept]
    return findings, "; ".join(problems)


def assertless_tests(versions, tests):
    """The tests the changed test files add whose body holds no assertion.

    Parameters: versions (iterable) of (project-relative path, absolute path, text before or None for a new file, text after
    or None for a deleted one), as `pr_impact._versions` gives them; tests (set of str) the changed test files.
    Returns: dict {"findings": [{"path", "name", "line"}] in file and line order, "problem": str naming each file that could not
    be read, "" when all were, "note": ""}. A test already in the base text is not new, whatever its body holds.
    """
    findings, problem = _changed(versions, tests, lambda old, new: sorted(
        (item for name, item in new.items() if name not in old and not item["asserts"]), key=lambda item: item["line"]))
    return _section(findings, problem)


def deleted(versions, tests):
    """The tests the base text of the changed test files had and the text now lacks, a deleted file's included.

    Parameters: as for `assertless_tests`.
    Returns: dict {"findings": [{"path", "name", "line" (at the base)}] in file and line order, "problem": str naming each file
    that could not be read, "" when all were, "note": ""}. A renamed or moved test is listed too.
    """
    findings, problem = _changed(versions, tests, lambda old, new: sorted(
        (item for name, item in old.items() if name not in new), key=lambda item: item["line"]))
    return _section(findings, problem)


def describe_assertless(item):
    """One sentence for a finding of `assertless_tests`."""
    return f"`{item['path']}::{item['name']}` ({item['path']}:{item['line']}) has no assertion"


def describe_deleted(item):
    """One sentence for a finding of `deleted`."""
    return f"`{item['path']}::{item['name']}` ({item['path']}:{item['line']} at the base) is gone"
