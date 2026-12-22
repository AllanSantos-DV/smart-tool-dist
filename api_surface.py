"""The public API of Java and Go files, in the entries `doc_check.functions` gives, for the comparison with a release.

A Java method counts when it is public or protected, or a member of an interface, in a type that is public or protected
at every level, and is not an override; a Go function or method counts when it is exported, in an importable package.
The signature of an entry holds what a caller depends on (the return type, the name and the parameter types for Java; the
receiver type, the name, the type parameters, the parameter types and the results for Go), so a modifier, an annotation
or a parameter name alone does not change it.
"""
import re

import doc_check

_MODIFIERS = {"public", "protected", "private", "static", "final", "abstract", "synchronized", "native", "default",
              "strictfp", "transient", "volatile", "sealed", "non"}
_ANNOTATION = re.compile(r"@\w+(?:\.\w+)*(?:\s*\([^)]*\))?")
_LITERAL = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'', re.S)
_OPENERS, _CLOSERS = "([{<", ")]}>"
_UNNAMED_GO = ("chan", "func", "map", "struct", "interface")


def functions(rel, text):
    """The public API entries of one Java or Go file.

    Parameters: rel (str) project-relative path; text (str) the file.
    Returns: list of {"name": qualified name as `doc_check.functions` gives it, "signature": str (normalized, see the
    module), "required": True, "kind": "function" or "method"}; empty for any other file.
    Technical doc: docs/scope/technical/_root.md#api_surface.py::functions
    """
    lower = rel.lower()
    if lower.endswith(doc_check.JAVA):
        return _java(rel, text)
    if lower.endswith(doc_check.GO):
        return _go(rel, text)
    return []


def _blank(match):
    """The same-length blank for a comment or a literal, newlines kept, so the offsets of the text do not move."""
    return re.sub(r"[^\n]", " ", match.group(0))


def _split(text, angles=True):
    """`text` cut at its commas outside any bracket (and angle bracket when `angles`: Go has none, its `<-` is an operator)."""
    openers, closers = (_OPENERS, _CLOSERS) if angles else ("([{", ")]}")
    parts, depth, start = [], 0, 0
    for index, char in enumerate(text):
        if char in openers:
            depth += 1
        elif char in closers:
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(text[start:index])
            start = index + 1
    parts.append(text[start:])
    return [part.strip() for part in parts if part.strip()]


def _group(text, start):
    """The index of the parenthesis that closes the one at `start`, -1 when it never closes."""
    depth = 0
    for index in range(start, len(text)):
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            depth -= 1
            if depth == 0:
                return index
    return -1


def _java_head(text, start):
    """The declaration text from `start` to the first `{` or `;` outside parentheses."""
    depth = 0
    for index in range(start, len(text)):
        char = text[index]
        depth += char == "("
        depth -= char == ")"
        if depth <= 0 and char in "{;":
            return text[start:index]
    return text[start:]


def _words(text):
    return set(re.findall(r"[A-Za-z_]\w*", _ANNOTATION.sub(" ", text))) & _MODIFIERS


def _java_types(symbols, text):
    """{qualified type name: (public to callers, an interface)} for the types a file declares, nested ones included: a type
    is public when its modifiers say so (an interface member when not private) and every enclosing type is public."""
    found = {}
    for symbol in symbols:
        if symbol["kind"] in ("function", "method"):
            continue
        name, interface = symbol["name"], symbol["kind"] == "interface"
        outer = name.rpartition(".")[0]
        parent = found.get(outer)
        if outer and not (parent and parent[0]):
            found[name] = (False, interface)
            continue
        start = int(symbol["id"].rsplit(":", 1)[1])
        words = _words(text[max(text.rfind(char, 0, start) for char in "{};") + 1:start])
        reachable = bool(words & {"public", "protected"}) or bool(parent and parent[1] and "private" not in words)
        found[name] = (reachable if outer else "public" in words, interface)
    return found


def _java_signature(head, name):
    """`return-type name(parameter types)` of a method declaration head, without modifiers, annotations or `throws`."""
    clean = _ANNOTATION.sub(" ", head)
    open_at = clean.find("(")
    close = _group(clean, open_at)
    prefix = re.sub(r"\s+", " ", clean[:open_at]).strip().split(" ")
    kept = [word for word in prefix if word not in _MODIFIERS]
    returns = re.sub(r"\s*([<>,])\s*", r"\1", " ".join(kept[:-1]))
    types = []
    for parameter in _split(clean[open_at + 1:close]):
        words = [word for word in re.sub(r"\s+", " ", parameter).split(" ") if word != "final"]
        types.append(" ".join(words[:-1]) if len(words) > 1 else parameter)
    return f"{returns} {name}({','.join(types)})".strip()


def _java(rel, text):
    symbols, reason = doc_check.analyze_status(rel, text)
    if reason:
        raise ValueError(f"`{rel}` was not read: {reason}")
    blank = _LITERAL.sub(_blank, re.sub("[\U00010000-\U0010ffff]", "  ", text))
    types = _java_types(symbols, blank)
    found = []
    for symbol in symbols:
        if symbol["kind"] not in ("function", "method") or "lambda@" in symbol["name"]:
            continue
        name = symbol["name"]
        chain = name.split("(")[0].split(".")[:-1]
        parent = types.get(".".join(chain))
        if not parent or not parent[0]:
            continue
        head = _java_head(blank, int(symbol["id"].rsplit(":", 1)[1]))
        if "@Override" in head or "(" not in head:
            continue
        words = _words(_ANNOTATION.sub(" ", head).split("(")[0])
        if not (words & {"public", "protected"} or parent[1] and "private" not in words):
            continue
        found.append({"name": name, "signature": _java_signature(head, name.split("(")[0].rpartition(".")[2]),
                      "required": True, "kind": "method"})
    return found


def _go_func(kind):
    """A Go `func(...) results` type without the names of its parameters and results; any other type unchanged."""
    if not kind.startswith("func("):
        return kind
    end = _group(kind, 4)
    if end < 0:
        return kind
    results = kind[end + 1:].strip()
    if results.startswith("("):
        close = _group(results, 0)
        results = f"({_go_types(results[1:close])})" + results[close + 1:] if close > 0 else results
    elif results:
        results = _go_func(results)
    return f"func({_go_types(kind[5:end])})" + (f" {results}" if results else "")


def _go_types(parameters):
    """The types of a Go parameter or result list, without the names: `a, b int, f func(int) string` gives
    `int,int,func(int) string`."""
    entries = _split(parameters, angles=False)
    named = [re.match(r"(\w+)\s+(\S.*)$", entry, re.S) for entry in entries]
    named = [match if match and match.group(1) not in _UNNAMED_GO else None for match in named]
    if not any(named):
        return ",".join(_go_func(entry) for entry in entries)
    types, carried = [], ""
    for entry, match in reversed(list(zip(entries, named))):
        carried = match.group(2) if match else carried
        types.append(carried)
    return ",".join(_go_func(kind) for kind in reversed(types))


def _bracket(text):
    """The index of the `]` that closes the `[` at the start of `text`, the whole text when it never closes."""
    depth = 0
    for index, char in enumerate(text):
        depth += char == "["
        depth -= char == "]"
        if depth == 0:
            return index
    return len(text) - 1


def _go_signature(signature):
    """`Receiver.Name[type parameters](parameter types) results` of a Go declaration line."""
    rest = signature.removeprefix("func").strip()
    receiver = ""
    if rest.startswith("("):
        end = _group(rest, 0)
        named = re.match(r"\w+\s+(\S.*)$", rest[1:end].strip(), re.S)
        receiver = (named.group(1) if named else rest[1:end]).strip().lstrip("*") + "."
        rest = rest[end + 1:].strip()
    name = re.match(r"\w+", rest).group(0)
    rest = rest[len(name):]
    type_parameters = ""
    if rest.startswith("["):
        end = _bracket(rest)
        type_parameters, rest = rest[:end + 1], rest[end + 1:]
    end = _group(rest, 0)
    results = rest[end + 1:].strip()
    if results.startswith("("):
        results = f"({_go_types(results[1:_group(results, 0)])})"
    return f"{receiver}{name}{type_parameters}({_go_types(rest[1:end])}) {results}".strip()


def _go(rel, text):
    return [{"name": entry["name"], "signature": _go_signature(entry["signature"]), "required": True,
             "kind": entry["kind"]}
            for entry in doc_check.functions(rel, text)
            if entry["required"] and entry["kind"] in ("function", "method")]
