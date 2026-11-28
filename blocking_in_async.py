"""Blocking calls made on the event loop: inside the body of a Python `async def`, a call to `time.sleep`, an HTTP verb of
`requests`, `urllib.request.urlopen`, `subprocess.run`, `call`, `check_call` or `check_output`, `open(...).read()` and
`input()`, with file, line and the async function that holds it.

Python is read from its syntax tree with the name resolution of `risky_calls`, so strings and comments never match and a
file that does not parse is named in `unparsed`. A nested sync function, a lambda and a class body are not the async body,
and a callable handed to `asyncio.to_thread` or `run_in_executor` (`await asyncio.to_thread(time.sleep, 1)`) is not a call, so
none of them is listed. The source text is never returned. Nothing is written.
"""
import ast

import risky_calls

DEFAULT_LIMIT = risky_calls.DEFAULT_LIMIT
PYTHON = risky_calls.PYTHON
NOTE = ("Listed, inside an `async def` body: time.sleep, requests.get, post, put, patch, delete, head, options and request, "
        "urllib.request.urlopen, subprocess.run, call, check_call and check_output, `open(...).read()`, `readline()` and "
        "`readlines()` written as one expression, and input(). Not listed: the same calls in a sync function, a function "
        "nested in the async one, a lambda or a class body; a callable passed to asyncio.to_thread or run_in_executor "
        "(only the call itself blocks, so `asyncio.to_thread(time.sleep(1))` is listed); a name the project defines or the async function binds itself "
        "(a parameter, assignment, loop, `with` or `except` target named `input` or `time`); a file "
        "read through a variable (`f = open(p)` then `f.read()`); and a library with an awaitable API. A call through a "
        "wrapper function is not seen. Python files only; files under tests folders and test-named files are skipped unless "
        "they are the only code, and so are vendor, third_party and .min. files.")

_BLOCKING = {"time.sleep", "urllib.request.urlopen", "subprocess.run", "subprocess.call", "subprocess.check_call",
             "subprocess.check_output", "input", *(f"requests.{verb}" for verb in
                                                    ("get", "post", "put", "patch", "delete", "head", "options", "request"))}
_FILE_READS = {"read", "readline", "readlines"}
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def _imported(node, names):
    """Whether the name an expression of attributes starts with is one the module imports, so a parameter or a local that
    happens to be called `requests` is not the library."""
    while isinstance(node, ast.Attribute):
        node = node.value
    return isinstance(node, ast.Name) and node.id in names.origin


def _root(node):
    """The name an expression of attributes starts with, or None when it starts with anything else."""
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _kind(call, names, shadowed):
    """The blocking call a node is, or None; a call whose root name the function binds itself (`shadowed`) is not it."""
    name = names.dotted(call.func)
    if name in _BLOCKING and _root(call.func) not in shadowed and (name == "input" or _imported(call.func, names)):
        return name
    func = call.func
    if isinstance(func, ast.Attribute) and func.attr in _FILE_READS and isinstance(func.value, ast.Call) \
            and names.dotted(func.value.func) == "open" and _root(func.value.func) not in shadowed:
        return f"open().{func.attr}"
    return None


def _body_nodes(function):
    """The nodes of a function body, not those of the functions, lambdas and classes defined inside it."""
    pending, nodes = [node for node in function.body if not isinstance(node, _SCOPES)], []
    while pending:
        node = pending.pop()
        nodes.append(node)
        pending.extend(child for child in ast.iter_child_nodes(node) if not isinstance(child, _SCOPES))
    return nodes


def _shadowing(function, nodes):
    """The names a function binds other than by an import: its parameters and every assignment, loop, `with`, `except`
    and walrus target in its body. An import is left out because `risky_calls._Names` already resolves it."""
    arguments = function.args
    bound = {arg.arg for arg in arguments.posonlyargs + arguments.args + arguments.kwonlyargs}
    bound.update(arg.arg for arg in (arguments.vararg, arguments.kwarg) if arg)
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            bound.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
    return bound


def _async_functions(node, prefix=""):
    """Every async function under node with its dotted path through the classes and functions around it."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            path = f"{prefix}{child.name}"
            if isinstance(child, ast.AsyncFunctionDef):
                yield child, path
            yield from _async_functions(child, f"{path}.")
        else:
            yield from _async_functions(child, prefix)


def _python(text):
    """The (line, kind, function) of the blocking calls of a Python file, in line order.

    Raises: SyntaxError, ValueError or RecursionError when the file does not parse.
    """
    tree = risky_calls.parse_python(text)
    names = risky_calls._Names(tree)
    found = []
    for function, path in _async_functions(tree):
        nodes = _body_nodes(function)
        shadowed = _shadowing(function, nodes)
        found += [(node.lineno, kind, path) for node in nodes if isinstance(node, ast.Call)
                  for kind in [_kind(node, names, shadowed)] if kind]
    return sorted(found)


def scan(root, limit=DEFAULT_LIMIT):
    """The blocking calls inside the async functions of the tracked Python files.

    Parameters: root (str) project folder, a git repository; limit (int) findings returned.
    Returns: dict {"findings": [{"path", "line", "kind" (the call, as `time.sleep` or `open().read`), "function":
    "path::Class.name" of the async function that holds it}] in file and line order, "total": int, "by_kind": {kind:
    count}, "files_checked": int, "files_skipped": int (not readable text), "tests_skipped": int (test files left out
    because other code exists), "unparsed": [{"path", "why"}], "note": str}.
    Raises: ValueError when git cannot list the folder.
    """
    chosen, left_out, skipped = risky_calls.tracked_code(root, PYTHON)
    findings, unparsed = [], []
    for rel, text in chosen:
        try:
            findings += [{"path": rel, "line": line, "kind": kind, "function": f"{rel}::{function}"}
                         for line, kind, function in _python(text)]
        except (SyntaxError, ValueError, RecursionError) as error:
            where = f" at line {error.lineno}" if getattr(error, "lineno", None) else ""
            unparsed.append({"path": rel, "why": type(error).__name__ + where})
    by_kind = {}
    for item in findings:
        by_kind[item["kind"]] = by_kind.get(item["kind"], 0) + 1
    return {"findings": findings[:limit], "total": len(findings), "by_kind": by_kind,
            "files_checked": len(chosen) - len(unparsed), "files_skipped": skipped, "tests_skipped": left_out,
            "unparsed": unparsed, "note": NOTE}
