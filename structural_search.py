"""Code found by its syntax shape: a pattern written as code, with metavariables, matched against the tracked files.

`$NAME` stands for one expression (or one name where the grammar wants a name); a name used twice must match the same code
both times, so `$A and $A()` finds `x and x()` and not `x and y()`. `$$$NAME` stands for any run of arguments, elements or
statements. Python is matched on its syntax tree, JavaScript and TypeScript on the token stream of `script_tokens` (strings,
templates and comments never match), where `$NAME` is one operand: a name, literal or bracketed group with the member, call
and index suffixes that follow it. The source of a match is returned as its first line only. Nothing is written.
"""
import ast
import re

import code_graph
import project_scan
import risky_calls
import script_tokens
import stack_trace

DEFAULT_LIMIT = risky_calls.DEFAULT_LIMIT
LANGUAGES = {"python": risky_calls.PYTHON, "javascript": (".js", ".jsx", ".mjs", ".cjs"),
             "typescript": (".ts", ".tsx", ".mts", ".cts")}
LINE_MAX = 200
NOTE = ("`$NAME` matches one expression and a name used twice must match equal code; `$$$NAME` matches any run of "
        "positional and keyword arguments, elements or statements (not the defaults, decorators or annotations of a "
        "definition). Python is read from its syntax tree, so formatting, quotes and comments do not "
        "matter. JavaScript and TypeScript are read from tokens: `$NAME` is one operand (a name, literal or bracketed group "
        "with the `.member`, `(call)` and `[index]` suffixes after it), an operator or a prefix such as `!` is written in the "
        "pattern, and a match that starts right after a `.` is not taken for the pattern's own first name. A `$` inside a "
        "string of a Python pattern is text, not a metavariable. Vendored and minified files are skipped.")

_META = re.compile(r"\$\$\$([A-Z_][A-Z0-9_]*)|\$([A-Z_][A-Z0-9_]*)")
_PY_STRING = re.compile(r"\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'")
_PY_ONE, _PY_RUN = "__sx_", "__sxs_"
_PLACEHOLDER = re.compile(r"__sx(s?)_([A-Z_][A-Z0-9_]*)")
_OPENERS, _CLOSERS = ("(", "[", "{"), (")", "]", "}")
_OPERAND_START = re.compile(r"[A-Za-z_$\d'\"`/]")


def _checked(pattern, language):
    """The pattern as the rest of the module takes it.

    Raises: ValueError when the pattern is not a non-empty string or the language is not one of LANGUAGES.
    """
    if not isinstance(pattern, str) or not pattern.strip():
        raise ValueError("Pass pattern: code with metavariables such as $A, for example `$A and $A()`.")
    if language not in LANGUAGES:
        raise ValueError(f"Pass language: one of {', '.join(LANGUAGES)}.")
    return pattern.strip()


def _placeholders(pattern):
    """The pattern with each metavariable outside a string literal written as a name no code uses, which both readers
    take as one token."""
    def swap(text):
        return _META.sub(lambda m: (_PY_RUN + m.group(1)) if m.group(1) else (_PY_ONE + m.group(2)), text)

    pieces, last = [], 0
    for literal in _PY_STRING.finditer(pattern):
        pieces += [swap(pattern[last:literal.start()]), literal.group()]
        last = literal.end()
    return "".join(pieces) + swap(pattern[last:])


def _py_pattern(pattern):
    """The syntax tree node a Python pattern stands for: its one expression, or its one statement.

    Raises: ValueError when the pattern does not parse or holds several statements.
    """
    try:
        body = ast.parse(_placeholders(pattern)).body
    except SyntaxError as exc:
        raise ValueError(f"The pattern is not valid Python once its metavariables are names: {exc.msg}.") from None
    if len(body) != 1:
        raise ValueError("A Python pattern is one expression or one statement.")
    return body[0].value if isinstance(body[0], ast.Expr) else body[0]


def _run_name(node):
    """The name of a `$$$NAME` pattern node standing alone (an expression, a statement or a parameter), or None."""
    node = node.value if isinstance(node, ast.Expr) else node
    if isinstance(node, ast.Name) and node.id.startswith(_PY_RUN):
        return node.id[len(_PY_RUN):]
    return node.arg[len(_PY_RUN):] if isinstance(node, ast.arg) and node.arg.startswith(_PY_RUN) else None


def _bind(name, key, shown, found):
    """Records what a metavariable stands for, or says whether it agrees with an earlier use of the same name."""
    if name in found:
        return found[name][0] == key
    found[name] = (key, shown)
    return True


def _same_list(patterns, nodes, found):
    """Whether a list of pattern nodes matches a list of tree nodes; a `$$$NAME` takes any run, shortest first."""
    if not patterns:
        return not nodes
    head, name = patterns[0], _run_name(patterns[0])
    if name:
        for take in ((len(nodes),) if len(patterns) == 1 else range(len(nodes) + 1)):
            trial, taken = dict(found), nodes[:take]
            if (_bind(name, tuple(ast.dump(n) for n in taken), ", ".join(ast.unparse(n) for n in taken), trial)
                    and _same_list(patterns[1:], nodes[take:], trial)):
                found.update(trial)
                return True
        return False
    return bool(nodes) and _same(head, nodes[0], found) and _same_list(patterns[1:], nodes[1:], found)


def _same(pattern, node, found):
    """Whether a tree node has the shape of a pattern node, filling `found` with the metavariables it binds."""
    if isinstance(pattern, str):
        if pattern.startswith(_PY_ONE) and isinstance(node, str):
            return _bind(pattern[len(_PY_ONE):], node, node, found)
        return type(node) is str and pattern == node
    if isinstance(pattern, list):
        return isinstance(node, list) and _same_list(pattern, node, found)
    if not isinstance(pattern, ast.AST):
        return type(pattern) is type(node) and pattern == node
    if isinstance(pattern, ast.Name) and pattern.id.startswith(_PY_ONE) and isinstance(node, ast.expr):
        return _bind(pattern.id[len(_PY_ONE):], ast.dump(node), ast.unparse(node), found)
    if type(pattern) is not type(node):
        return False
    if isinstance(pattern, ast.Call):
        return (_same(pattern.func, node.func, found)
                and _same_list(pattern.args + pattern.keywords, node.args + node.keywords, found))
    return all(_same(getattr(pattern, field), getattr(node, field, None), found)
               for field in pattern._fields if field not in ("ctx", "type_comment", "kind"))


def _python(pattern, text):
    """The (line, matched first line, bindings) of every node of a Python file that has the shape of the pattern.

    Raises: SyntaxError, ValueError or RecursionError when the file does not parse.
    """
    wanted, tree, rows = _py_pattern(pattern), risky_calls.parse_python(text), []
    for node in ast.walk(tree):
        if type(node) is not type(wanted) or not hasattr(node, "lineno"):
            continue
        found = {}
        if _same(wanted, node, found):
            segment = ast.get_source_segment(text, node) or ""
            rows.append((node.lineno, segment.splitlines()[0] if segment else "",
                         {name: shown for name, (_key, shown) in found.items()}))
    return rows


def _group_end(closing, index):
    """The index after the bracketed group, or the single token, that starts at `index`."""
    return closing[index] + 1 if index in closing else index + 1


def _operand_ends(found, closing, index):
    """The indexes, longest first, after which the operand that starts at `index` may end: a token or a bracketed group,
    then each of its `.member`, `?.member`, `(call)` and `[index]` suffixes. Empty when no operand starts there."""
    if index >= len(found):
        return []
    head = found[index].text
    opening = head in _OPENERS
    if not (opening or _OPERAND_START.match(head[0])) or (opening and index not in closing):
        return []
    end = _group_end(closing, index)
    ends = [end]
    while end < len(found):
        text = found[end].text
        if text == "." and end + 1 < len(found):
            end += 2
        elif text == "?" and end + 2 < len(found) and found[end + 1].text == ".":
            end += 3
        elif text in ("(", "[") and end in closing:
            end = closing[end] + 1
        else:
            break
        ends.append(end)
    return ends[::-1]


def _source(found, text, first, stop):
    """The source text of the file tokens from `first` up to `stop`, as written."""
    return text[found[first].start:found[stop - 1].end] if stop > first else ""


def _run_ends(found, closing, at):
    """The indexes, shortest first, where a `$$$NAME` that starts at `at` may stop: after zero or more whole items, never
    past a closing bracket of the enclosing group."""
    stop = at
    yield stop
    while stop < len(found) and found[stop].text not in _CLOSERS:
        stop = _group_end(closing, stop)
        yield stop


def _tokens_from(pattern, p, found, closing, at, bound, text):
    """The index after the file tokens that match the pattern tokens from `p`, starting at file token `at` and filling
    `bound`, or None when they do not match; `text` is the file's source, for the code each metavariable shows."""
    if p == len(pattern):
        return at
    meta = _PLACEHOLDER.fullmatch(pattern[p].text)
    if meta and meta.group(1):
        for stop in _run_ends(found, closing, at):
            trial, shown = dict(bound), _source(found, text, at, stop)
            if _bind(meta.group(2), tuple(t.text for t in found[at:stop]), shown, trial):
                done = _tokens_from(pattern, p + 1, found, closing, stop, trial, text)
                if done is not None:
                    bound.update(trial)
                    return done
        return None
    if meta:
        for end in _operand_ends(found, closing, at):
            trial, shown = dict(bound), _source(found, text, at, end)
            if _bind(meta.group(2), tuple(t.text for t in found[at:end]), shown, trial):
                done = _tokens_from(pattern, p + 1, found, closing, end, trial, text)
                if done is not None:
                    bound.update(trial)
                    return done
        return None
    if at >= len(found) or found[at].text != pattern[p].text:
        return None
    return _tokens_from(pattern, p + 1, found, closing, at + 1, bound, text)


def _script_pattern(pattern):
    """The tokens of a JavaScript or TypeScript pattern.

    Raises: ValueError when the pattern has unbalanced brackets."""
    wanted = script_tokens.tokens("pattern.ts", _placeholders(pattern))
    opened = sum(t.text in _OPENERS for t in wanted)
    if not wanted or opened != sum(t.text in _CLOSERS for t in wanted) or opened != len(script_tokens.pairs(wanted)):
        raise ValueError("The pattern must hold balanced brackets.")
    return wanted


def _script(path, pattern, text):
    """The (line, matched first line, bindings) of every place a JavaScript or TypeScript file has the tokens of the
    pattern; a match is taken at the first token that can start it, so matches do not overlap.

    Raises: ValueError when the scanner does not reach the end of the text or the pattern has unbalanced brackets.
    """
    wanted = _script_pattern(pattern)
    found = script_tokens.tokens(path, text)
    closing = script_tokens.pairs(found)
    leading_name = _PLACEHOLDER.fullmatch(wanted[0].text) is None and (wanted[0].text[0].isalpha() or wanted[0].text[0] in "_$")
    rows, index = [], 0
    while index < len(found):
        bound = {}
        after_dot = leading_name and index > 0 and found[index - 1].text == "."
        end = None if after_dot else _tokens_from(wanted, 0, found, closing, index, bound, text)
        if end is None or end == index:
            index += 1
            continue
        rows.append((found[index].line, text[found[index].start:found[end - 1].end].splitlines()[0],
                     {name: shown for name, (_key, shown) in bound.items()}))
        index = end
    return rows


def _scan_file(rel, language, pattern, text):
    """The matches of a file, read by the reader of its language."""
    return _python(pattern, text) if language == "python" else _script(rel, pattern, text)


def report(root, pattern, language, view_id=None, limit=DEFAULT_LIMIT):
    """The places of the tracked files of one language that have the shape of the pattern.

    Parameters: root (str) project folder, a git repository; pattern (str) code with metavariables; language (str) python,
    javascript or typescript; view_id (str or None) index view; limit (int) matches returned.
    Returns: dict {"matches": [{"path", "line", "function": "path::name" of the innermost function or class of the code
    graph that holds the line, None when none does, "code": the first line of the match, "bindings": {name: code}}] in
    file and line order, "total": int, "files_checked": int, "files_skipped": int (not readable text), "unparsed":
    [{"path", "why"}], "note": str}.
    Raises: ValueError when the pattern or language is invalid, the code graph is empty or git cannot list the folder.

    Technical doc: docs/scope/technical/_root.md#structural_search.py::report
    """
    pattern = _checked(pattern, language)
    if language == "python":
        _py_pattern(pattern)
    else:
        _script_pattern(pattern)
    data = code_graph.build_current(root, view_id, shared=True)
    if not data.get("symbols"):
        raise ValueError(f"The code graph of {root} is empty: index the project first (project_manage action=index).")
    by_path = {}
    for symbol in data["symbols"]:
        by_path.setdefault(symbol["path"], []).append(symbol)
    matches, unparsed, checked, skipped = [], [], 0, 0
    for rel, text in project_scan.tracked_texts(root, LANGUAGES[language]):
        if risky_calls._is_vendored(rel):
            continue
        if text is None:
            skipped += 1
            continue
        try:
            rows = _scan_file(rel, language, pattern, text)
        except (SyntaxError, ValueError, RecursionError) as error:
            where = f" at line {error.lineno}" if getattr(error, "lineno", None) else f": {error}"
            unparsed.append({"path": rel, "why": type(error).__name__ + where})
            continue
        checked += 1
        for line, code, bindings in rows:
            holder = stack_trace._enclosing(by_path, [rel], line)
            matches.append({"path": rel, "line": line, "function": f"{holder['path']}::{holder['name']}" if holder else None,
                            "code": code[:LINE_MAX], "bindings": bindings})
    note = NOTE
    if data.get("truncated"):
        note += f" {code_graph.left_out_sentence(data)} A match in a file beyond the cut has no function."
    return {"matches": matches[:limit], "total": len(matches), "files_checked": checked, "files_skipped": skipped,
            "unparsed": unparsed, "note": note}
