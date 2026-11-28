"""The HTTP routes a project declares, with method, path and handler: Flask and FastAPI decorators in Python, Spring mapping
annotations in Java and Express-style `app.get('/x', handler)` calls in JavaScript and TypeScript.

The shapes recognised are the route annotations of `layers.CONVENTIONS` that `entry_points` treats as entries (`ROUTE`):
the receivers `app`, `bp`, `blueprint` and `router` and the verbs `get`, `post`, `put`, `delete`, `patch` and `route`, and
the Spring `*Mapping` annotations. Python is read from its syntax tree, and Java and JavaScript from the token stream of
`script_tokens`, so strings and comments never match. A path the reader cannot read as a plain string is never guessed: the
route is listed with a null path and the reason, and so is a method it cannot read. A file that cannot be read is named in
`unparsed`. Nothing is written.
"""
import ast
import warnings

import code_normalize
import entry_points
import layers
import risky_calls
import script_tokens

DEFAULT_LIMIT = risky_calls.DEFAULT_LIMIT
PYTHON = risky_calls.PYTHON
SCRIPT = code_normalize.SCRIPT
JAVA = (".java",)
TYPED_SCRIPT = (".ts", ".tsx", ".mts", ".cts")
NOTE = ("Listed: Flask and FastAPI decorators on the receivers app, bp, blueprint and router (get, post, put, delete, patch, "
        "and route with its methods, GET when it has none), Spring GetMapping, PostMapping, PutMapping, DeleteMapping, "
        "PatchMapping and RequestMapping (ANY without a method; the path of the enclosing class is the prefix), and Express "
        "calls app.get, router.post and the like with a path and at least one handler. `line` is the handler's definition "
        "for Python and Java and the call for Express. A path that is not a plain string literal (a constant, a "
        "concatenation, an f-string, a template with a hole, a regular expression, an array) has path null and a `reason`. "
        "Spring mappings on a @FeignClient interface are outbound calls and are not listed; Express calls with type arguments "
        "(`app.get<Req>(...)`) are read in TypeScript files. "
        "Not seen: a prefix given when a blueprint or router is registered (`url_prefix`, `include_router`, `app.use`), "
        "receivers with other names, chained `router.route('/x').get(...)` and routes built at run time. Files under tests "
        "folders and test-named files are skipped unless they are the only code, and so are node_modules, vendor, "
        "third_party and .min. files.")

_ANNOTATIONS = [name for kind, _words, names in layers.CONVENTIONS if kind == "entry" for name in names]
_RECEIVERS = {name[1:].split(".")[0] for name in _ANNOTATIONS if "." in name}
_VERBS = {name.rpartition(".")[2] for name in _ANNOTATIONS if "." in name} - {"route"}
_SPRING = {"GetMapping": "GET", "PostMapping": "POST", "PutMapping": "PUT", "DeleteMapping": "DELETE",
           "PatchMapping": "PATCH", "RequestMapping": None}
_PY_VERBS = _VERBS | {"route"}
_PATH_KEYWORDS = ("path", "rule")


def _row(kind, file, line, method, path, handler, reason):
    """One route of the answer."""
    return {"method": method, "path": path, "handler": handler, "file": file, "line": line, "kind": kind, "reason": reason}


def _route_literal(node):
    """The string a Python expression is, or None when it is anything else, an f-string included."""
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _methods(call, verb):
    """The (HTTP methods, reason) of a Python route decorator; methods is None when they cannot be read."""
    if verb != "route":
        return [verb.upper()], None
    given = next((item.value for item in call.keywords if item.arg == "methods"), None)
    if given is None:
        return ["GET"], None
    literal = [_route_literal(item) for item in given.elts] if isinstance(given, (ast.List, ast.Tuple, ast.Set)) else None
    if not literal or None in literal:
        return None, "methods is not a literal list of strings"
    return [method.upper() for method in literal], None


def _decorator_rows(file, function, decorator):
    """The routes one decorator of a Python function declares: none when it is not a route decorator."""
    call = decorator if isinstance(decorator, ast.Call) else None
    target = call.func if call else decorator
    if not isinstance(target, ast.Attribute) or not entry_points.ROUTE.match(f"@{ast.unparse(target)}") \
            or target.attr not in _PY_VERBS:
        return []
    methods, reason = _methods(call, target.attr) if call else ([target.attr.upper()], None)
    given = None
    if call:
        given = call.args[0] if call.args else next((i.value for i in call.keywords if i.arg in _PATH_KEYWORDS), None)
    path = _route_literal(given) if given is not None else None
    if path is None:
        reason = reason or ("no path argument" if given is None else "path is not a string literal")
    return [_row("decorator", file, function.lineno, method, path, function.name, reason) for method in methods or [None]]


def _python(file, text):
    """The routes of a Python file.

    Raises: SyntaxError, ValueError or RecursionError when the file does not parse.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tree = ast.parse(text)
    return [row for function in ast.walk(tree) if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
            for decorator in function.decorator_list for row in _decorator_rows(file, function, decorator)]


def _plain_string(found, first, stop):
    """The text of the argument found[first:stop] when it is one string or template without holes, else None."""
    token = found[first].text
    if stop - first == 1 and len(token) >= 2 and token[0] == token[-1] and token[0] in "'\"`" and "\\" not in token \
            and "${" not in token:
        return token[1:-1]
    return None


def _type_arguments_end(found, at):
    """The index after the `<...>` type arguments that start at `at`, or `at` when the `<` does not open a balanced list
    that reads as types (an operator doubled as in `a < b && c > (d)`, or a `;`, means a comparison)."""
    if at >= len(found) or found[at].text != "<":
        return at
    depth = 0
    for index in range(at, len(found)):
        text = found[index].text
        if text == ";" or (text in ("&", "|", "=") and found[index - 1].text == text):
            return at
        if text == "<":
            depth += 1
        elif text == ">" and found[index - 1].text != "=":
            depth -= 1
            if depth == 0:
                return index + 1
    return at


def _express(file, text):
    """The routes of a JavaScript or TypeScript file: `receiver.verb(path, handler...)` calls.

    Raises: ValueError when the scanner does not reach the end of the text.
    """
    found = script_tokens.tokens(file, text)
    closing = script_tokens.pairs(found)
    typed = file.lower().endswith(TYPED_SCRIPT)
    rows = []
    for index, token in enumerate(found):
        if token.text not in _VERBS or index < 2 or found[index - 1].text != "." or found[index - 2].text not in _RECEIVERS:
            continue
        opener = _type_arguments_end(found, index + 1) if typed else index + 1
        if opener >= len(found) or found[opener].text != "(":
            continue
        spans = script_tokens.arguments(found, closing, opener)
        if len(spans) < 2:
            continue
        path = _plain_string(found, *spans[0])
        first, stop = spans[-1]
        words = [t.text for t in found[first:stop]]
        dotted = len(words) % 2 == 1 and all(word.isidentifier() if at % 2 == 0 else word == "."
                                             for at, word in enumerate(words))
        function = words[0] in ("(", "function", "async") or any(a == "=" and b == ">" for a, b in zip(words, words[1:]))
        handler = "".join(words) if dotted else "<anonymous>" if function else "<expression>"
        rows.append(_row("call", file, token.line, token.text.upper(), path, handler,
                         None if path is not None else "path is not a plain string literal"))
    return rows


def _join(prefix, path):
    """The path of a method under the path of its class; an empty path under no prefix is the root."""
    if not prefix:
        return path or "/"
    return prefix if not path else prefix.rstrip("/") + "/" + path.lstrip("/")


def _paths(found, closing, first, stop):
    """The paths an annotation argument holds: a string or a `{ ... }` array of strings; None when it is anything else."""
    if stop - first == 1:
        one = _plain_string(found, first, stop)
        return None if one is None else [one]
    if found[first].text == "{" and closing.get(first) == stop - 1:
        inner = script_tokens.arguments(found, closing, first)
        strings = [_plain_string(found, a, b) for a, b in inner]
        return None if not strings or None in strings else strings
    return None


def _spring_annotation(found, closing, at):
    """(name, paths, methods, reason, index after) of the mapping annotation whose `@` is at `at`, or None when it is not a
    mapping. paths and methods are None when unreadable and [] when not given."""
    name = found[at + 1].text if at + 1 < len(found) else ""
    if name not in _SPRING or not entry_points.ROUTE.match(f"@{name}"):
        return None
    paths, methods, reason, end = [], [_SPRING[name]] if _SPRING[name] else [], None, at + 2
    if end < len(found) and found[end].text == "(":
        for first, stop in script_tokens.arguments(found, closing, end):
            key = found[first].text if first + 1 < stop and found[first + 1].text == "=" else None
            start = first + 2 if key else first
            if key in (None, "value", "path"):
                paths = _paths(found, closing, start, stop)
                reason = reason or (None if paths is not None else "path is not a string literal")
            elif key == "method" and name == "RequestMapping":
                methods = [found[k].text for k in range(start, stop)
                           if k >= 2 and found[k - 1].text == "." and found[k - 2].text == "RequestMethod"]
                if not methods:
                    methods, reason = None, reason or "method is not a RequestMethod constant"
        end = closing.get(end, end) + 1
    return name, paths, methods, reason, end


def _annotation_name(found, at):
    """The simple name of the annotation whose `@` is at `at`, a qualified one cut to its last part."""
    at += 1
    while at + 2 < len(found) and found[at + 1].text == ".":
        at += 2
    return found[at].text if at < len(found) else ""


def _declaration(found, closing, at):
    """What the declaration after an annotation ending at `at` is: ("class", index of its keyword), ("method", index of its
    name) or None. Other annotations in between are skipped."""
    while at < len(found):
        text = found[at].text
        if text == "@":
            at += 1
            while at + 1 < len(found) and found[at + 1].text == ".":
                at += 2
            at += 1
            if at < len(found) and found[at].text == "(":
                at = closing.get(at, at) + 1
        elif text in ("class", "interface", "enum", "record"):
            return "class", at
        elif text == "(":
            return "method", at - 1
        elif text in ("{", "}", ";", "="):
            return None
        else:
            at += 1
    return None


def _java(file, text):
    """The routes of a Java file: its Spring mapping annotations, with the path of the enclosing class as the prefix.

    Raises: ValueError when the scanner does not reach the end of the text.
    """
    found = script_tokens.tokens(file, text)
    closing = script_tokens.pairs(found)
    mapped, classes, clients = [], [], []
    for at, token in enumerate(found):
        if token.text == "@" and _annotation_name(found, at) == "FeignClient":
            declaration = _declaration(found, closing, at)
            opener = next((k for k in range(declaration[1], len(found)) if found[k].text == "{"), None) \
                if declaration and declaration[0] == "class" else None
            if opener in closing:
                clients.append((opener, closing[opener]))
            continue
        annotation = _spring_annotation(found, closing, at) if token.text == "@" else None
        declaration = _declaration(found, closing, annotation[4]) if annotation else None
        if declaration is None:
            continue
        kind, where = declaration
        if kind == "class":
            opener = next((k for k in range(where, len(found)) if found[k].text == "{"), None)
            if opener in closing and annotation[0] == "RequestMapping":
                classes.append((opener, closing[opener], None if annotation[1] is None else annotation[1] or [""]))
        else:
            mapped.append((at, annotation, found[where]))
    rows = []
    for at, (_name, paths, methods, reason, _end), method_token in mapped:
        if any(start < at < stop for start, stop in clients):
            continue
        prefixes = [""]
        inside = [c for c in classes if c[0] < at < c[1]]
        if inside:
            prefixes = max(inside, key=lambda c: c[0])[2]
        for method in methods or ([None] if methods is None else ["ANY"]):
            if prefixes is None or paths is None:
                why = "the path of its class is not a string literal" if prefixes is None else reason
                rows.append(_row("annotation", file, method_token.line, method, None, method_token.text, why))
                continue
            for prefix in prefixes:
                for path in paths or [""]:
                    rows.append(_row("annotation", file, method_token.line, method, _join(prefix, path), method_token.text,
                                     reason))
    return rows


def _scan_file(rel, text):
    """The routes of a file, read by the reader of its language."""
    lower = rel.lower()
    if lower.endswith(PYTHON):
        return _python(rel, text)
    if lower.endswith(JAVA):
        return _java(rel, text)
    return _express(rel, text)


def report(root, limit=DEFAULT_LIMIT):
    """The HTTP routes of the tracked Python, Java, JavaScript and TypeScript files.

    Parameters: root (str) project folder, a git repository; limit (int) routes returned.
    Returns: dict {"routes": [{"method": str (GET, POST, ..., ANY), or None when unreadable, "path": str or None when it
    cannot be read, "handler": str ("<anonymous>" for an inline function, "<expression>" for any other expression),
    "file", "line", "kind": "decorator", "annotation" or "call", "reason": str or None (why the path or method is null)}]
    in file and line order, "total": int, "by_method": {method: count}, "unreadable": int (routes with a null path or
    method), "files_checked": int, "files_skipped": int (not readable text), "tests_skipped": int (test files left out
    because other code exists), "unparsed": [{"path", "why"}], "note": str}.
    Raises: ValueError when git cannot list the folder.
    """
    chosen, left_out, skipped = risky_calls.tracked_code(root, PYTHON + JAVA + SCRIPT)
    found, unparsed = [], []
    for rel, text in chosen:
        try:
            found += _scan_file(rel, text)
        except (SyntaxError, ValueError, RecursionError) as error:
            where = f" at line {error.lineno}" if getattr(error, "lineno", None) else f": {error}"
            unparsed.append({"path": rel, "why": type(error).__name__ + where})
    by_method = {}
    for row in found:
        by_method[row["method"] or "unknown"] = by_method.get(row["method"] or "unknown", 0) + 1
    return {"routes": found[:limit], "total": len(found), "by_method": by_method,
            "unreadable": sum(row["path"] is None or row["method"] is None for row in found),
            "files_checked": len(chosen) - len(unparsed), "files_skipped": skipped, "tests_skipped": left_out,
            "unparsed": unparsed, "note": NOTE}
