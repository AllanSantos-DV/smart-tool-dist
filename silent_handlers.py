"""Error handlers that swallow the error, with file, line and the enclosing function of the code graph: in Python a broad
`except:`, `except Exception:` or `except BaseException:` whose body only passes, continues, returns None, holds `...` or a
docstring, and in JavaScript, TypeScript and C# a `catch` block that is empty or holds only a comment (in C# only a catch of
everything: no type, `Exception` or `System.Exception`, without a `when` filter); in Java, asked for with `languages`, a
`catch` of `Exception` or `Throwable` whose block is empty or holds only a comment.

A comment does not make a swallowed error handled, so a comment-only block is listed although ESLint's `no-empty` accepts
it. A handler that re-raises, logs, calls anything or assigns or returns an error value is not listed. Python is read from
its syntax tree, JavaScript and TypeScript from the token stream of `script_tokens` and C# from the one of the code graph's
lexer (`risky_calls.csharp_tokens`, which Java shares: comments, strings and text blocks), so strings and comments never match; a file
that cannot be read is named in `unparsed` and never read by pattern. The source text is never returned. Nothing is written.
"""
import ast

import code_graph
import code_normalize
import risky_calls
import script_tokens
import stack_trace
import structural_search

DEFAULT_LIMIT = risky_calls.DEFAULT_LIMIT
PYTHON = risky_calls.PYTHON
SCRIPT = code_normalize.SCRIPT
CSHARP = risky_calls.CSHARP
JAVA = (".java",)
LANGUAGES = {**structural_search.LANGUAGES, "csharp": CSHARP, "java": JAVA}
NOTE = ("Listed: a Python `except:`, `except Exception:` or `except BaseException:` (alone or in a tuple) whose body is only "
        "`pass`, `continue`, `return` or `return None`, `...` or a docstring (kind `pass`, `continue`, `return None`, "
        "`ellipsis` or `docstring`, the last statement deciding), and a JavaScript or TypeScript `catch` block with nothing "
        "in it (kind `empty`) or only a comment (kind `comment`; ESLint's no-empty accepts it, a swallowed error is still "
        "swallowed), and a C# `catch`, `catch (Exception)` or `catch (System.Exception)` block with nothing in it or only a "
        "comment (kind `empty` or `comment`). Not listed: a handler that re-raises, logs, calls anything, or assigns or "
        "returns an error value, a Python or C# handler of a narrow exception (`except KeyError:`, `catch (IOException)`), a "
        "C# catch with a `when` filter, a promise `.catch(...)`, a method or property named "
        "`catch` and a `catch` in a string or comment. `function` is the innermost function or class of the code graph that holds the line, None at module level. "
        "Files under tests folders and test-named files are skipped unless they are the only code, and so are node_modules, "
        "vendor, third_party and .min. files.")

JAVA_NOTE = ("A Java `catch` of `Exception` or `Throwable` (also `java.lang.`, `final`, or one alternative of a multi-catch) "
             "with nothing in the block (kind `empty`) or only a comment (kind `comment`) is listed; a narrower type and a "
             "block with any statement are not.")

_BROAD = {"Exception", "BaseException"}


def _broad(handler):
    """Whether an except clause catches everything: no type, Exception, BaseException, or a tuple holding one of them."""
    caught = handler.type
    if caught is None:
        return True
    names = caught.elts if isinstance(caught, ast.Tuple) else [caught]
    return any(isinstance(name, ast.Name) and name.id in _BROAD for name in names)


def _silent_kind(statement):
    """What a statement of a handler body does when it swallows the error, or None when it does anything else."""
    if isinstance(statement, ast.Pass):
        return "pass"
    if isinstance(statement, ast.Continue):
        return "continue"
    if isinstance(statement, ast.Return) and (statement.value is None
                                              or isinstance(statement.value, ast.Constant) and statement.value.value is None):
        return "return None"
    if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant):
        return "ellipsis" if statement.value.value is Ellipsis else "docstring" if isinstance(statement.value.value, str) else None
    return None


def _python(text):
    """The (line, kind) of the silent handlers of a Python file, in line order.

    Raises: SyntaxError, ValueError or RecursionError when the file does not parse.
    """
    tree = risky_calls.parse_python(text)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and _broad(node):
            kinds = [_silent_kind(statement) for statement in node.body]
            if all(kinds):
                found.append((node.lineno, kinds[-1]))
    return sorted(found)


def _script(path, text):
    """The (line, kind) of the empty or comment-only catch blocks of a JavaScript or TypeScript file, in line order.

    Raises: ValueError when the scanner does not reach the end of the text or a catch block never closes.
    """
    found = script_tokens.tokens(path, text)
    closing = script_tokens.pairs(found)
    openers = {stop: start for start, stop in closing.items()}
    rows = []
    for index, token in enumerate(found):
        block = openers.get(index - 1)
        if token.text != "catch" or not block or found[block - 1].text != "try":
            continue
        after = index + 1
        if after < len(found) and found[after].text == "(":
            if after not in closing:
                raise ValueError(f"the parenthesis of the catch at line {token.line} never closes")
            after = closing[after] + 1
        if after >= len(found) or found[after].text != "{":
            continue
        if after not in closing:
            raise ValueError(f"the catch block at line {token.line} never closes")
        if closing[after] == after + 1:
            between = text[found[after].end:found[after + 1].start]
            rows.append((token.line, "comment" if between.strip() else "empty"))
    return rows


_CS_BROAD = {"Exception", "System.Exception"}
_JAVA_BROAD = {"Exception", "Throwable", "java.lang.Exception", "java.lang.Throwable"}


def _csharp_broad(tokens, start, stop):
    """Whether the tokens of a catch's parentheses name `Exception` or `System.Exception`, with an optional variable."""
    name, index = ([tokens[start].text], start + 1) if start < stop and tokens[start].kind == "ident" else ([], start)
    while name and index + 1 < stop and tokens[index].text == "." and tokens[index + 1].kind == "ident":
        name.append(tokens[index + 1].text)
        index += 2
    return ".".join(name) in _CS_BROAD and stop - index <= 1


def _java_broad(tokens, start, stop):
    """Whether the tokens of a catch's parentheses name `Exception` or `Throwable` (or `java.lang.` of them) as the type or
    as one alternative of a multi-catch; annotations, `final` and the variable name are not part of a type."""
    alternatives, name, previous = [], [], None
    for index in range(start, stop):
        token = tokens[index]
        if token.text == "|":
            alternatives.append(".".join(name))
            name = []
        elif token.kind == "ident" and token.text != "final" and not token.text.startswith("@"):
            if previous is not None and previous.kind == "ident" and previous.text != "final" \
                    and not previous.text.startswith("@"):
                continue
            name.append(token.text)
        previous = token
    alternatives.append(".".join(name))
    return any(alternative in _JAVA_BROAD for alternative in alternatives)


def _catches(text, broad_of):
    """The (line, kind) of the empty or comment-only catch blocks `broad_of` accepts, in line order, read from the C#-style
    token stream, which the C#-like block and string syntax of Java shares.

    Raises: ValueError when the lexer does not reach the end of the text or a catch never closes.
    """
    tokens, closing = risky_calls.csharp_tokens(text)
    rows = []
    for index, token in enumerate(tokens):
        if token.kind != "ident" or token.text != "catch":
            continue
        after, broad = index + 1, True
        if after < len(tokens) and tokens[after].text == "(":
            if after not in closing:
                raise ValueError(f"the parenthesis of the catch at line {token.line} never closes")
            broad = broad_of(tokens, after + 1, closing[after])
            after = closing[after] + 1
        if not broad or after >= len(tokens) or tokens[after].text != "{":
            continue
        if after not in closing:
            raise ValueError(f"the catch block at line {token.line} never closes")
        if closing[after] == after + 1:
            between = text[tokens[after].end:tokens[after + 1].start]
            rows.append((token.line, "comment" if between.strip() else "empty"))
    return rows


def _csharp(text):
    """The (line, kind) of the empty or comment-only catch-all blocks of a C# file, in line order.

    Raises: ValueError when the lexer does not reach the end of the text or a catch never closes.
    """
    return _catches(text, _csharp_broad)


def _java(text):
    """The (line, kind) of the empty or comment-only `Exception` or `Throwable` catch blocks of a Java file, in line order.

    Raises: ValueError when the lexer does not reach the end of the text or a catch never closes.
    """
    return _catches(text, _java_broad)


def _scan_file(rel, text):
    """The (line, kind) of the silent handlers of a file, read by the reader of its language."""
    lower = rel.lower()
    if lower.endswith(PYTHON):
        return _python(text)
    if lower.endswith(JAVA):
        return _java(text)
    return _csharp(text) if lower.endswith(CSHARP) else _script(rel, text)


def _extensions(languages):
    """The suffixes to read: those of every language `languages` names, or the ones read when it is None (not Java).

    Raises: ValueError when `languages` is not a non-empty list of names `LANGUAGES` holds.
    """
    if languages is None:
        return PYTHON + SCRIPT + CSHARP
    accepted = ", ".join(LANGUAGES)
    if not isinstance(languages, list) or not languages:
        raise ValueError(f"languages must be a non-empty list of: {accepted}.")
    unknown = [item for item in languages if not isinstance(item, str) or item not in LANGUAGES]
    if unknown:
        raise ValueError(f"languages: unknown value {unknown[0]!r}; use one or more of: {accepted}.")
    return tuple(ext for language in dict.fromkeys(languages) for ext in LANGUAGES[language])


def report(root, view_id=None, limit=DEFAULT_LIMIT, languages=None):
    """The error handlers of the tracked Python, JavaScript, TypeScript and C# files that swallow the error.

    Parameters: root (str) project folder, a git repository; view_id (str or None) index view; limit (int) findings returned;
    languages (list of str or None) `python`, `javascript`, `typescript`, `csharp` and `java`: read only the files of those
    languages, Java among them; None reads Python, JavaScript, TypeScript and C# and keeps the answer as it was.
    Returns: dict {"findings": [{"path", "line", "function": "path::name" of the innermost function or class of the code
    graph that holds the handler, None when none does, "kind"}] in file and line order, "total": int, "by_kind": {kind:
    count}, "files_checked": int, "files_skipped": int (not readable text), "tests_skipped": int (test files left out
    because other code exists), "unparsed": [{"path", "why"}], "note": str}.
    Raises: ValueError when `languages` is not a non-empty list of known names, the code graph is empty or git cannot list
    the folder.
    """
    extensions = _extensions(languages)
    data = code_graph.build_current(root, view_id, shared=True)
    if not data.get("symbols"):
        raise ValueError(f"The code graph of {root} is empty: index the project first (project_manage action=index).")
    by_path = {}
    for symbol in data["symbols"]:
        by_path.setdefault(symbol["path"], []).append(symbol)
    chosen, left_out, skipped = risky_calls.tracked_code(root, extensions)
    findings, unparsed = [], []
    for rel, text in chosen:
        try:
            rows = _scan_file(rel, text)
        except (SyntaxError, ValueError, RecursionError) as error:
            where = f" at line {error.lineno}" if getattr(error, "lineno", None) else f": {error}"
            unparsed.append({"path": rel, "why": type(error).__name__ + where})
            continue
        for line, kind in rows:
            holder = stack_trace._enclosing(by_path, [rel], line)
            findings.append({"path": rel, "line": line, "function": f"{holder['path']}::{holder['name']}" if holder else None,
                             "kind": kind})
    by_kind = {}
    for item in findings:
        by_kind[item["kind"]] = by_kind.get(item["kind"], 0) + 1
    note = NOTE if languages is None or "java" not in languages else f"{NOTE} {JAVA_NOTE}"
    if data.get("truncated"):
        note += f" {code_graph.left_out_sentence(data)} A handler in a file beyond the cut has no function."
    return {"findings": findings[:limit], "total": len(findings), "by_kind": by_kind,
            "files_checked": len(chosen) - len(unparsed), "files_skipped": skipped, "tests_skipped": left_out,
            "unparsed": unparsed, "note": note}
