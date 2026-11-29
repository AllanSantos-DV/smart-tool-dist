"""The native-interop surface of the tracked code, with the functions that call into it: C# `[DllImport]` extern methods and
`[LibraryImport]` partial methods with the library and entry point they name, `[ComImport]` types, the API names of a CsWin32
`NativeMethods.txt`, and the `[DllImport]` methods written as C# inside a PowerShell `Add-Type` (`-TypeDefinition`,
`-MemberDefinition` or a here-string, also through a variable assigned a string earlier in the file).

C# and PowerShell are read from the token streams of the lexers of the code graph, so an attribute inside a string or a
comment is never listed, and a file whose lexer does not reach the end is named in `unparsed` instead of being read by
pattern. The callers of a declaration come from the code graph: the static calls to the extern method, to the members of a
COM type, to a CsWin32 name the graph could not resolve (the generated class is not in the project), and, for `Add-Type`,
the `[Type]::Method(` calls of the same file. When the project has no code graph the surface is still listed and the result
says that callers could not be read. Nothing is written.
"""
import re

import code_graph
import code_graph_powershell
import code_impact
import project_scan
import risky_calls
import stack_trace

DEFAULT_LIMIT = 30
MAX_CALLERS = 10
UNRESOLVED_CAP = 1000
NOTE = ("Listed: C# methods marked [DllImport] (extern) or [LibraryImport] (partial) with the library and the entry point they "
        "name, [ComImport] types, the API names of a NativeMethods.txt (CsWin32, no library is named there), and the "
        "[DllImport] methods of the C# source that a PowerShell Add-Type compiles inline (-TypeDefinition, "
        "-MemberDefinition, a here-string, or a variable assigned a string earlier in the file). `callers` are the functions "
        "the code graph says call the declaration: the static calls to the extern method, to the members of a COM type, to "
        "a CsWin32 name that the graph left unresolved in a .cs file (matched by its last name segment, so a wildcard name has none; the "
        "graph keeps at most 1000 unresolved calls, and at that cap callers_complete is false because callers may be "
        "missing), and for Add-Type the [Type]::Method calls of the same file; null means the graph holds no declaration to take them "
        "from, and a list is cut at the first calls by file and line (callers_total counts them all). Not seen: native "
        "libraries loaded by name (NativeLibrary.Load, LoadLibrary, dlopen, GetProcAddress), calls through delegates, "
        "interfaces, lambdas or reflection, interop in other languages, Add-Type source read from a file or built at run "
        "time, a CsWin32 NativeMethods.json, and files git does not track. A C# or PowerShell file that does not name these "
        "attributes or Add-Type is not lexed. Test files are listed too; node_modules, vendor, third_party and .min. files "
        "are not.")

_CSHARP_ATTRIBUTES = {"DllImport": "DllImport", "DllImportAttribute": "DllImport", "LibraryImport": "LibraryImport",
                      "LibraryImportAttribute": "LibraryImport", "ComImport": "ComImport", "ComImportAttribute": "ComImport"}
_CSHARP_PRE_FILTER = ("DllImport", "LibraryImport", "ComImport")
_TYPE_KEYWORDS = ("interface", "class", "struct")
_MEMBER_KINDS = ("method", "constructor", "property")
_DLL_IMPORT = re.compile(
    r"\[\s*(?:System\.Runtime\.InteropServices\.)?DllImport(?:Attribute)?\s*\(\s*(?:@?\"([^\"]*)\"|([\w.]+))([^\]]*)\]\s*"
    r"(?:\[[^\]]*\]\s*)*[^;{(]*?\b(\w+)\s*\(")
_ENTRY_POINT = re.compile(r"EntryPoint\s*=\s*\"([^\"]*)\"")
_TYPE_DECLARATION = re.compile(r"\b(?:class|struct)\s+(\w+)")
_NAMESPACE = re.compile(r"\bnamespace\s+([\w.]+)")


def _text_of(tokens, first, last):
    """The text of tokens[first:last] when it is one string literal, else the tokens joined as written."""
    if last - first == 1 and tokens[first].kind == "string":
        return tokens[first].text[tokens[first].text.index('"'):].strip('"')
    return "".join(token.text for token in tokens[first:last])


def _attribute_list(tokens, opens, index):
    """Index of the `[` of the attribute list that holds the attribute name written at index, or None."""
    start = index
    while start >= 2 and tokens[start - 1].text == "." and tokens[start - 2].kind == "ident":
        start -= 2
    before = tokens[start - 1] if start else None
    if before is None or before.kind != "op" or before.text not in ("[", ","):
        return None
    cursor = start - 1
    while cursor >= 0:
        token = tokens[cursor]
        if token.kind == "op" and token.text in (")", "]", "}") and cursor in opens:
            cursor = opens[cursor] - 1
        elif token.kind == "op" and token.text in ("(", "[", "{"):
            return cursor if token.text == "[" else None
        else:
            cursor -= 1
    return None


def _named_argument(tokens, args, name):
    """The (first, last + 1) token range of the value of the named argument `name = value`, or None."""
    for first, last in args:
        if last - first > 2 and tokens[first].text == name and tokens[first + 1].text == "=":
            return first + 2, last
    return None


def _declared_method(tokens, after):
    """The name of the method whose declaration starts at token index after, or None."""
    cursor = after
    while cursor < len(tokens):
        token = tokens[cursor]
        if token.kind == "op" and token.text in (";", "{", "}"):
            return None
        if token.kind == "op" and token.text == "(":
            return tokens[cursor - 1].text if tokens[cursor - 1].kind == "ident" else None
        cursor += 1
    return None


def _declared_type(tokens, after):
    """The name of the type whose declaration starts at token index after, or None."""
    for cursor in range(after, min(after + 12, len(tokens) - 1)):
        if tokens[cursor].text in _TYPE_KEYWORDS and tokens[cursor + 1].kind == "ident":
            return tokens[cursor + 1].text
    return None


def _csharp(rel, text):
    """The interop declarations of one C# file as rows with the lookup that finds their callers.

    Raises: risky_calls.Unterminated when the lexer does not reach the end of the file.
    """
    tokens, pairs = risky_calls.csharp_tokens(text)
    opens = {closer: opener for opener, closer in pairs.items()}
    rows = []
    for index, token in enumerate(tokens):
        kind = _CSHARP_ATTRIBUTES.get(token.text) if token.kind == "ident" else None
        opener = _attribute_list(tokens, opens, index) if kind else None
        if opener is None:
            continue
        after = pairs.get(opener, opener) + 1
        while after < len(tokens) and tokens[after].text == "[" and after in pairs:
            after = pairs[after] + 1
        row = {"kind": kind, "library": None, "name": None, "entry": None, "path": rel, "line": token.line,
               "_declared": tokens[after].line if after < len(tokens) else token.line}
        if kind == "ComImport":
            row["name"], row["_calls"] = _declared_type(tokens, after), ("type",)
        else:
            row["name"], row["_calls"] = _declared_method(tokens, after), ("method",)
            has_args = index + 1 < len(tokens) and tokens[index + 1].text == "("
            args = risky_calls.csharp_arguments(tokens, pairs, index + 1) if has_args else []
            positional = [span for span in args if not (span[1] - span[0] > 1 and tokens[span[0] + 1].text == "=")]
            row["library"] = _text_of(tokens, *positional[0]) if positional else None
            entry = _named_argument(tokens, args, "EntryPoint")
            row["entry"] = _text_of(tokens, *entry) if entry else row["name"]
        if row["name"]:
            rows.append(row)
    return rows


def _native_methods(rel, text):
    """The API names of a CsWin32 NativeMethods.txt, one row per name, comments (`//`) and blank lines left out."""
    rows = []
    for number, raw in enumerate(text.lstrip("\ufeff").split("\n"), 1):
        name = raw.split("//", 1)[0].strip()
        if name:
            rows.append({"kind": "CsWin32", "library": None, "name": name, "entry": name, "path": rel, "line": number,
                         "_calls": ("generated",)})
    return rows


def _type_calls(tokens, names, method):
    """The lines of the `[Type]::Method` references to one of the lower-case type names in names."""
    lines = []
    for index, token in enumerate(tokens):
        if token.kind == "type":
            found, after = token.text[1:-1].lower(), index + 1
        elif token.kind == "op" and token.text == "[" and index + 2 < len(tokens) and tokens[index + 1].kind == "word" \
                and tokens[index + 2].text == "]":
            found, after = tokens[index + 1].text.lower(), index + 3
        else:
            continue
        if found in names and after + 1 < len(tokens) and tokens[after].text == "::" \
                and tokens[after + 1].text.lower() == method:
            lines.append(token.line)
    return lines


def _inline_source(tokens, args, sources):
    """(source string token, whether it is a -MemberDefinition) of an Add-Type, or (None, False) when none is written
    inline."""
    for number, arg in enumerate(args):
        flag = arg.text.lower()
        if arg.bare and flag.startswith("-") and number + 1 < len(args) and len(flag) >= 2 \
                and ("-typedefinition".startswith(flag) or "-memberdefinition".startswith(flag)):
            value = tokens[args[number + 1].index]
            token = sources.get(value.text.lower()) if value.kind == "variable" else value
            if token is not None and token.kind == "string":
                return token, "-memberdefinition".startswith(flag)
    if args and not (args[0].bare and args[0].text.startswith("-")) and tokens[args[0].index].kind == "string":
        return tokens[args[0].index], False
    return None, False


def _flag_value(args, name):
    return next((args[number + 1].text for number, arg in enumerate(args[:-1])
                 if arg.bare and arg.text.lower() == name), None)


def _add_type(rel, tokens, args, sources):
    """The DllImport rows of the inline C# source of one Add-Type, each with the type names and method that find its
    callers."""
    source, member = _inline_source(tokens, args, sources)
    if source is None:
        return []
    declared = _NAMESPACE.search(source.text)
    namespace = _flag_value(args, "-namespace") if member else declared and declared.group(1)
    classes = [(match.start(), match.group(1)) for match in _TYPE_DECLARATION.finditer(source.text)]
    rows = []
    for match in _DLL_IMPORT.finditer(source.text):
        owner = _flag_value(args, "-name") if member else next(
            (name for start, name in reversed(classes) if start < match.start()), None)
        names = ({owner.lower(), f"{namespace}.{owner}".lower()} if namespace else {owner.lower()}) if owner else None
        entry = _ENTRY_POINT.search(match.group(3))
        rows.append({"kind": "Add-Type", "library": match.group(1) if match.group(1) is not None else match.group(2),
                     "name": match.group(4), "entry": entry.group(1) if entry else match.group(4), "path": rel,
                     "line": source.line + source.text.count("\n", 0, match.start()),
                     "_calls": ("sites", names, match.group(4).lower())})
    return rows


def _powershell(rel, text):
    """The interop declarations of one PowerShell file as rows with the lookup that finds their callers.

    Raises: risky_calls.Unterminated when the lexer does not reach the end of the file.
    """
    tokens, pairs, starts = risky_calls.powershell_tokens(text)
    sources, rows, add_types = {}, [], []
    for index, token in enumerate(tokens):
        if token.kind == "variable" and index + 2 < len(tokens) and tokens[index + 1].text == "=" \
                and tokens[index + 2].kind == "string":
            sources[token.text.lower()] = tokens[index + 2]
        if index in starts and token.kind == "word" and token.text.lower() == "add-type":
            args = code_graph_powershell._args(tokens, pairs, index + 1, len(tokens))
            add_types.append(_add_type(rel, tokens, args, dict(sources)))
    for found in add_types:
        for row in found:
            kind, names, method = row["_calls"]
            row["_calls"] = (kind, _type_calls(tokens, names, method) if names else None)
            rows.append(row)
    return rows


def _file_rows(rel, text):
    """The interop declarations of one file; a C# or PowerShell file that does not name them is not lexed."""
    lower = rel.lower()
    if lower.endswith(".cs"):
        return _csharp(rel, text) if any(word in text for word in _CSHARP_PRE_FILTER) else []
    if lower.endswith(risky_calls.POWERSHELL):
        return _powershell(rel, text) if "add-type" in text.lower() else []
    return _native_methods(rel, text)


def _rows(root):
    """(rows of every interop declaration in file and line order, files checked, files skipped, unparsed files)."""
    rows, checked, skipped, unparsed = [], 0, 0, []
    for rel, text in project_scan.tracked_texts(root, (".cs", ".ps1", ".psm1", "nativemethods.txt")):
        read = rel.lower().endswith((".cs", ".ps1", ".psm1")) or rel.rsplit("/", 1)[-1] == "NativeMethods.txt"
        if not read or risky_calls._is_vendored(rel):
            continue
        if text is None:
            skipped += 1
            continue
        try:
            rows += _file_rows(rel, text)
        except risky_calls.Unterminated as error:
            unparsed.append({"path": rel, "why": type(error).__name__})
            continue
        checked += 1
    return rows, checked, skipped, unparsed


class _Callers:
    """The callers of native declarations, read from one code graph."""

    def __init__(self, data):
        self.by_path, self.by_id = {}, {symbol["id"]: symbol for symbol in data["symbols"]}
        for symbol in data["symbols"]:
            self.by_path.setdefault(symbol["path"], []).append(symbol)
        self.callers, _callees = code_impact.call_index(data["calls"])
        self.unresolved = data.get("unresolved") or []
        self.capped = len(self.unresolved) >= UNRESOLVED_CAP

    def complete(self, row):
        """Whether the callers of a row are all in the graph: false for a CsWin32 name once the graph's unresolved list
        reached its cap, since the calls it matches by name may have been dropped."""
        return not (row["_calls"][0] == "generated" and self.capped)

    def declaration(self, row, kinds):
        """The innermost symbol of one of the kinds that holds the line of the row and carries its name."""
        found = [symbol for symbol in self.by_path.get(row["path"], []) if symbol["kind"] in kinds
                 and symbol["start_line"] <= row.get("_declared", row["line"]) <= symbol["end_line"]
                 and symbol["name"].split(".")[-1] == row["name"]]
        return min(found, key=lambda symbol: (symbol["end_line"] - symbol["start_line"], -symbol["start_line"]), default=None)

    def calls_to(self, symbols):
        """One site per calling function of the symbols: its label, file and first call line."""
        sites = {}
        for symbol in symbols:
            for call in self.callers[symbol["id"]]:
                caller = self.by_id.get(call["source"])
                if caller is None:
                    continue
                label = f"{caller['path']}::{caller['name']}"
                site = sites.setdefault(label, {"function": label, "path": caller["path"], "line": call["line"]})
                site["line"] = min(site["line"], call["line"])
        return sites

    def holder_site(self, sites, path, line):
        holder = stack_trace._enclosing(self.by_path, [path], line)
        label = f"{holder['path']}::{holder['name']}" if holder else None
        site = sites.setdefault((label, path), {"function": label, "path": path, "line": line})
        site["line"] = min(site["line"], line)

    def of(self, row):
        """The caller sites of a row, or None when the graph holds no declaration to take them from."""
        lookup = row["_calls"]
        if lookup[0] == "method":
            symbol = self.declaration(row, ("method",))
            return None if symbol is None else self.calls_to([symbol])
        if lookup[0] == "type":
            symbol = self.declaration(row, ("class", "interface"))
            if symbol is None:
                return None
            members = [member for member in self.by_path[row["path"]] if member["kind"] in _MEMBER_KINDS
                       and symbol["start_line"] <= member["start_line"] and member["end_line"] <= symbol["end_line"]]
            return self.calls_to(members)
        sites = {}
        if lookup[0] == "generated":
            for item in self.unresolved:
                if item["path"].lower().endswith(".cs") and item["expression"].rpartition(".")[2] == row["name"]:
                    self.holder_site(sites, item["path"], item["line"])
            return sites
        if lookup[1] is None:
            return None
        for line in lookup[1]:
            self.holder_site(sites, row["path"], line)
        return sites


def report(root, limit=DEFAULT_LIMIT, view_id=None):
    """The native-interop surface of the tracked C# and PowerShell code, with the functions that call into it.

    Parameters: root (str) project folder, a git repository; limit (int) findings returned; view_id (str or None) index view
    the callers are read from.
    Returns: dict {"findings": [{"kind" ("DllImport", "LibraryImport", "ComImport", "CsWin32" or "Add-Type"), "library"
    (str, None for a COM type or a CsWin32 name; a constant is given as written), "name" (the method, type or API name),
    "entry" (the native entry point: EntryPoint when written, else the name; None for a COM type), "path", "line",
    "callers": [{"function": "path::name" (None for module-level code), "path", "line" (first call)}] in file and line
    order, cut at MAX_CALLERS, or None when the graph holds no declaration to take them from, "callers_total": int or
    None, "callers_complete": bool (False for a CsWin32 name when the graph's unresolved list reached its cap of 1000, so
    callers may be missing; None when callers is None)}] in file and line order, "total": int (before limit), "by_kind": {kind: count}, "files_checked": int,
    "files_skipped": int (not readable text), "unparsed": [{"path", "why"}] (files whose lexer did not reach the end),
    "callers_problem": str ("" when the code graph supplied the callers; else why it did not, with every callers None),
    "view": str or None, "note": str, "left_out" (only when the graph was cut)}.
    Raises: ValueError when git cannot list the folder.
    """
    rows, checked, skipped, unparsed = _rows(root)
    shown, problem, data = rows[:limit], "", None
    if shown:
        data = code_graph.build_current(root, view_id, shared=True)
        if not data.get("symbols"):
            problem = (f"the code graph of {root} is empty: index the project first (project_manage action=index); "
                       "callers could not be read.")
            data = None
    callers = _Callers(data) if data else None
    view = (data.get("selected") or {}).get("label") if data else None
    for row in shown:
        sites = callers.of(row) if callers else None
        ordered = sorted(sites.values(), key=lambda site: (site["path"], site["line"])) if sites is not None else None
        row["callers"] = ordered[:MAX_CALLERS] if ordered is not None else None
        row["callers_total"] = len(ordered) if ordered is not None else None
        row["callers_complete"] = callers.complete(row) if ordered is not None else None
        del row["_calls"]
        row.pop("_declared", None)
    by_kind = {}
    for row in rows:
        by_kind[row["kind"]] = by_kind.get(row["kind"], 0) + 1
    note = NOTE + (f" {len(rows) - len(shown)} more declaration(s) beyond limit have no callers listed."
                   if len(rows) > len(shown) else "")
    if any(row["callers_complete"] is False for row in shown):
        note += (f" The code graph keeps at most {UNRESOLVED_CAP} unresolved calls and this one reached it, so the callers "
                 "of the CsWin32 names (callers_complete false) may be incomplete.")
    if data and data.get("truncated"):
        note += f" {code_graph.left_out_sentence(data)} Callers beyond the cut are not listed."
    return {"findings": shown, "total": len(rows), "by_kind": by_kind, "files_checked": checked,
            "files_skipped": skipped, "unparsed": unparsed, "callers_problem": problem, "view": view, "note": note,
            **({"left_out": data["left_out"]} if data and data.get("truncated") else {})}
