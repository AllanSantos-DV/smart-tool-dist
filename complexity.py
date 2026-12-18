"""Cyclomatic complexity per function, counted from the branch tokens of its lines in the source.

The function line ranges are those of the code graph; the branches are counted on the tokens of the file (Python) or on the
text with comments, strings and regex literals blanked out (JavaScript, TypeScript, Go and Java) or on the token stream of
the code graph (C# and Gosu), never on a syntax tree, so the number is an approximation. Nothing is written. `growth` compares the same functions in two versions of a file.
"""
import bisect
import io
import itertools
import os
import re
import tokenize
from collections import Counter

import code_graph
import code_graph_gosu
import doc_check
import index_profile
import index_scope
import risky_calls

C_SUFFIXES = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".go", ".java")
CSHARP_SUFFIXES = (".cs",)
GOSU_SUFFIXES = (".gs", ".gsx")
FUNCTION_KINDS = ("function", "method")
SKIPPED_NAMES = ("callback", "anonymous")
DEFAULT_MIN = 10
SKIPPED_SHOWN = 20

RULE = ("complexity = 1 + the branch tokens inside the function's lines: if, elif, for, while, except, case, and, or and the "
        "conditional expression in Python; if, for, while, case, catch, &&, || and ?? and the ?: operator in JavaScript, "
        "TypeScript, Go and Java. This is an approximation by tokens, not a syntax tree: optional chaining and TypeScript "
        "optional markers are told apart from ?: by their neighbours, a regex literal is found by the character before it, "
        "and a function nested inside another is counted in both. In C# and Gosu, read from their token streams, the branches are "
        "if, for, foreach, while, case, catch, && and ||, plus and and or in Gosu, and the ?: operator told apart from a nullable "
        "type, ?., ?[ and the null-coalescing ?? and ?: operators, which are not counted. Highest first, then path and line.")
NOTE = ("Complexity here is an approximation by tokens (see rule): use it to find the functions to read, not as a metric "
        "to gate on.")

_PYTHON_BRANCHES = frozenset(("if", "elif", "for", "while", "except", "and", "or"))
_C_BRANCH = re.compile(r"\b(?:if|for|while|case|catch)\b|&&|\|\||\?\??")
_BLANKED = re.compile(
    r'"""(?:.|\n)*?"""'
    r"|//[^\n]*|/\*(?:.|\n)*?\*/"
    r"|'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\"|`(?:\\.|[^`\\])*`"
    r"|(?:(?<=[(,=:\[!&|?{};+\-*%<>~^])|(?<=return)|(?<=typeof))\s*/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/[a-z]*")
_NOT_TERNARY_NEXT = frozenset(":),=;]}>")
_NOT_TERNARY_PREV = frozenset("<,")
_TOKEN_BRANCHES = frozenset(("if", "for", "foreach", "while", "case", "catch"))
_OPERAND_OPENERS = frozenset(("(", "!", "-", "+", "~"))
_CLAUSE_ENDS = frozenset((";", "{", "}", ")", "]", "=>"))
_DECLARATOR_ENDS = frozenset((";", ",", ")", "{", "=>"))


def _blank(match):
    return re.sub(r"[^\n]", " ", match.group(0))


def _python_branches(text):
    """Branch tokens of Python source: {line: count}."""
    found, row = Counter(), []
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type == tokenize.NAME and token.string in _PYTHON_BRANCHES:
                found[token.start[0]] += 1
            if token.type in (tokenize.NEWLINE, tokenize.ENDMARKER):
                if row and row[0][1] == "case" and row[-1][1] == ":":
                    found[row[0][0]] += 1
                row = []
            elif token.type not in (tokenize.NL, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT):
                row.append((token.start[0], token.string))
    except (tokenize.TokenError, SyntaxError) as error:
        raise ValueError(f"cannot tokenize: {error}") from error
    return dict(found)


def _is_ternary(code, at):
    """Whether the single `?` at `at` of blanked C-like text starts a conditional expression."""
    after = code[at + 1:at + 3].lstrip()
    before = code[:at].rstrip()[-1:]
    if after[:1] == "." and not after[1:2].isdigit():
        return False
    return after[:1] not in _NOT_TERNARY_NEXT and before not in _NOT_TERNARY_PREV and not after.startswith(("extends", "super"))


def _c_branches(text):
    """Branch tokens of JavaScript, TypeScript, Go or Java source with comments and literals blanked: {line: count}."""
    code = _BLANKED.sub(_blank, text)
    starts = [0] + [m.end() for m in re.finditer("\n", code)]
    found = Counter()
    for match in _C_BRANCH.finditer(code):
        if match.group() == "?" and not _is_ternary(code, match.start()):
            continue
        found[bisect.bisect_right(starts, match.start())] += 1
    return dict(found)


def _joined(tokens, index, text):
    """Whether the token after `index` is the operator character `text`, written right against it."""
    after = tokens[index + 1] if index + 1 < len(tokens) else None
    return after is not None and after.kind == "op" and after.text == text and after.start == tokens[index].end


def _constraint_follows(tokens, index):
    """Whether the token at `index` is the `where` of a generic constraint, `where T :`, whose colon is not a conditional's."""
    rest = tokens[index + 1:index + 3]
    return len(rest) == 2 and rest[0].kind == "ident" and rest[1].kind == "op" and rest[1].text == ":"


def _token_ternary(tokens, pairs, index):
    """Whether the `?` token at `index` starts a conditional expression rather than a nullable type or `?[`.

    An operand must follow it, it must not be `Type? name` closing a declarator, and a `:` must close it at its own nesting
    level before the clause or the block ends, which also leaves out `int? Find(int id);` and `int? Prop { get; }`.
    """
    after = tokens[index + 1] if index + 1 < len(tokens) else None
    if after is None or not (after.kind in ("ident", "number", "string", "char")
                             or after.kind == "op" and after.text in _OPERAND_OPENERS):
        return False
    if after.kind == "ident" and index + 2 < len(tokens):
        third = tokens[index + 2]
        if third.kind == "op" and (third.text in _DECLARATOR_ENDS or third.text == "=" and not _joined(tokens, index + 2, "=")):
            return False
    cursor = index + 1
    while cursor < len(tokens):
        token = tokens[cursor]
        if token.kind == "op":
            if token.text in ("(", "[") and cursor in pairs:
                cursor = pairs[cursor]
            elif token.text == ":":
                return True
            elif token.text in _CLAUSE_ENDS:
                return False
        elif token.text == "where" and _constraint_follows(tokens, cursor):
            return False
        cursor += 1
    return False


def _token_branches(tokens, pairs, words):
    """Branch tokens of a C# or Gosu token stream: {line: count}. `&&` and `||` are two adjacent operator tokens."""
    found = Counter()
    index = 0
    while index < len(tokens):
        token = tokens[index]
        step = 1
        if token.kind == "ident" and token.text in words:
            found[token.line] += 1
        elif token.kind == "op" and token.text in ("&", "|") and _joined(tokens, index, token.text):
            found[token.line] += 1
            step = 2
        elif token.kind == "op" and token.text == "?":
            if _joined(tokens, index, "?"):
                step = 2
            elif _token_ternary(tokens, pairs, index):
                found[token.line] += 1
        index += step
    return dict(found)


def _csharp_branches(text):
    """Branch tokens of C# source from the lexer of the code graph: {line: count}.

    Raises: ValueError when a block comment or string never closes.
    """
    tokens, pairs = risky_calls.csharp_tokens(text)
    return _token_branches(tokens, pairs, _TOKEN_BRANCHES)


def _gosu_branches(text):
    """Branch tokens of Gosu source from the lexer of the code graph: {line: count}."""
    tokens = code_graph_gosu._lex(text)
    return _token_branches(tokens, code_graph_gosu._pairs(tokens), _TOKEN_BRANCHES | {"and", "or"})


def branches_by_line(path, text):
    """The branch tokens of a source file by line.

    Parameters: path (str) file name, whose suffix picks the language; text (str) its content.
    Returns: dict {line (1-based): number of branch tokens that start on it}.
    Raises: ValueError naming the file when the suffix is not Python, JavaScript, TypeScript, Go, Java, C# or Gosu, or the
    text does not tokenize.
    """
    suffix = os.path.splitext(path)[1].lower()
    try:
        if suffix == ".py":
            return _python_branches(text)
        if suffix in C_SUFFIXES:
            return _c_branches(text)
        if suffix in CSHARP_SUFFIXES:
            return _csharp_branches(text)
        if suffix in GOSU_SUFFIXES:
            return _gosu_branches(text)
    except ValueError as error:
        raise ValueError(f"{path}: {error}") from error
    raise ValueError(f"{path}: no branch counting for the suffix {suffix or '(none)'}")


def _read(root, path):
    with open(os.path.join(root, path), encoding="utf-8") as stream:
        return stream.read()


def _measured(spans, by_line):
    """The complexity of each (start, end) line range, from the branches by line."""
    last = max([end for _start, end in spans] + list(by_line)) + 1
    cumulative = [0] + list(itertools.accumulate(by_line.get(line, 0) for line in range(1, last + 1)))
    return [1 + cumulative[min(end, last)] - cumulative[start - 1] for start, end in spans]


def _of_named(path, text, names):
    """The complexity of each of the named functions that `text` defines: {name: complexity}; the first definition of a name
    counts."""
    by_line = branches_by_line(path, text)
    found = {}
    for function in doc_check.functions(path, text):
        if function["name"] in names:
            found.setdefault(function["name"], function)
    ordered = list(found)
    if not ordered:
        return {}
    return dict(zip(ordered, _measured([(found[name]["start"], found[name]["end"]) for name in ordered], by_line)))


def growth(path, before, after, names):
    """The named functions of a file whose complexity is higher in the new text than in the old one.

    Parameters: path (str) file name, whose suffix picks the language; before, after (str) the two texts; names (iterable of
    str) function names as `doc_check.functions` gives them (`Class.method`); a name missing from either text is left out.
    Returns: list of {"name", "before", "after"} in the order of `names`.
    Raises: ValueError naming the file when the suffix has no counting or a text does not tokenize.
    """
    wanted = set(names)
    old, new = _of_named(path, before, wanted), _of_named(path, after, wanted)
    return [{"name": name, "before": old[name], "after": new[name]} for name in dict.fromkeys(names)
            if name in old and name in new and new[name] > old[name]]


def report(root, view_id=None, limit=30, min_complexity=DEFAULT_MIN):
    """The functions of the indexed project ranked by cyclomatic complexity.

    Parameters: root (str) project folder; view_id (str or None) index view; limit (int) functions returned;
    min_complexity (int) lowest complexity listed.
    Returns: dict {"functions": [{"name", "path", "line", "size", "complexity"}] highest first, "counts": {"functions"
    (measured), "matching" (at or above the minimum), "skipped" (files)}, "skipped": [{"path", "reason"}] (files unread,
    untokenizable or in a language without counting, first 20), "min_complexity": int, "rule": str, "graph_note": str
    (what the analysis limits cut, "" when nothing), "note": str}. Functions of test files, unnamed callbacks and
    kinds other than function and method are not measured.
    Raises: ValueError when the code graph is empty.
    """
    data = code_graph.build_current(root, view_id, shared=True)
    if not data.get("symbols"):
        raise ValueError(f"The code graph of {root} is empty: index the project first (project_manage action=index).")
    profile = index_profile.current((index_scope.load_scope(root) or {}).get("profile"))
    by_path = {}
    for symbol in data["symbols"]:
        if (symbol.get("kind") in FUNCTION_KINDS and symbol["name"].split(".")[-1] not in SKIPPED_NAMES
                and index_profile.kind(symbol["path"], profile) == "code"):
            by_path.setdefault(symbol["path"], []).append(symbol)
    rows, skipped = [], []
    for path, symbols in sorted(by_path.items()):
        try:
            by_line = branches_by_line(path, _read(root, path))
        except (OSError, UnicodeDecodeError, ValueError) as error:
            skipped.append({"path": path, "reason": str(error)})
            continue
        scores = _measured([(s["start_line"], s["end_line"]) for s in symbols], by_line)
        rows += [{"name": s["name"], "path": path, "line": s["start_line"], "size": s["end_line"] - s["start_line"],
                  "complexity": score} for s, score in zip(symbols, scores)]
    matching = sorted((row for row in rows if row["complexity"] >= min_complexity),
                      key=lambda row: (-row["complexity"], row["path"], row["line"]))
    return {"functions": matching[:limit],
            "counts": {"functions": len(rows), "matching": len(matching), "skipped": len(skipped)},
            "skipped": skipped[:SKIPPED_SHOWN],
            "min_complexity": min_complexity,
            "rule": RULE,
            "graph_note": code_graph.left_out_sentence(data) or "",
            "note": NOTE}
