"""C# files read without a .NET toolchain: namespaces, types (partial and static included), methods, constructors,
properties, local functions, `using` directives, the `///` XML documentation of each declaration, the static calls
between them and the places where a string chooses what runs.

A lexer following the lexical grammar of the C# specification (comments, regular, verbatim, interpolated and raw string
literals, characters, preprocessor lines) feeds a declaration reader built on bracket matching. An interpolation hole of
a string is lexed as code, so a call written inside `$"{Name()}"` is seen.

A type is identified by its namespace and its name, so the parts of a partial class in several files are one type. A call
is resolved only when its target is certain: a method of the enclosing type or of its base types, a local function, a
static `Type.Method(...)`, a method called on a parameter, field, property or local whose type is written in the code
(`Type x`, `var x = new Type()`), an object creation, or an extension method (`this` first parameter) that is the only one
of its name and arity in the project. Calls through interfaces with several implementations, lambdas, chains and
generic receivers stay unresolved.

A DI registration (`AddSingleton`, `AddScoped`, `AddTransient` and their `Try` forms, with an interface and its
implementation or a type that registers itself) is a fact with its lifetime and place. A call on a receiver declared as an
interface resolves, with kind `registration`, to the method of the implementation when the project registers exactly one
for that interface; with two or more it stays unresolved, and a registration the reader cannot parse is a diagnostic.
The functions a host framework invokes (`BackgroundService.ExecuteAsync`, `IHostedService.StartAsync`/`StopAsync`,
`ServiceBase.OnStart`/`OnStop`, `Application.OnStartup`/`OnExit`, `Form.OnLoad`) are entries of kind `host`.

A file depends on the files that declare a type (or an extension method) it names from its own namespace or from a
`using` namespace, so a `using` that nothing uses links nothing."""
import bisect
import posixpath
import re
from collections import defaultdict, namedtuple

import code_graph_go

_Token = namedtuple("_Token", "kind text start end line end_line")
_STRING_START = re.compile(r'(?:\$@|@\$|\$+|@)?"')
_CHAR = re.compile(r"'(?:\\[^']*|[^'\\\n])'")
_IDENT = re.compile(r"@?[^\W\d]\w*")
_NUMBER = re.compile(r"\.?\d[\w]*(?:\.\d\w*)?")
_OPERATOR = re.compile(r"=>|\?\.|::|\+=|-=|\S")
_SPACE = re.compile(r"\s+")
_UNRESOLVED = "External, dynamic or unresolved target in this snapshot."
_MODIFIERS = {"public", "private", "protected", "internal", "static", "abstract", "virtual", "override", "sealed",
              "async", "partial", "extern", "unsafe", "new", "readonly", "volatile", "required", "file", "const",
              "ref", "fixed"}
_TYPE_KEYWORDS = {"class", "struct", "interface", "enum", "record"}
_STATEMENT_WORDS = {"return", "new", "await", "throw", "if", "else", "while", "for", "foreach", "switch", "case",
                    "using", "lock", "try", "catch", "finally", "do", "goto", "break", "continue", "yield", "default",
                    "typeof", "sizeof", "nameof", "is", "as", "in", "out", "ref", "params", "this", "base", "checked",
                    "unchecked", "fixed", "stackalloc", "delegate", "namespace", "class", "struct", "interface", "enum",
                    "operator", "event", "implicit", "explicit", "const", "when", "var_", "get", "set", "init", "add",
                    "remove", "where", "select", "from", "let", "orderby", "group", "join", "into", "ascending",
                    "descending", "on", "equals", "by", "global", "lock", "unsafe", "not", "and", "or", "with"}
_NO_CALL = _STATEMENT_WORDS | {"var", "dynamic", "int", "string", "bool", "object", "long", "double", "float", "char",
                                "byte", "short", "decimal", "uint", "ulong", "ushort", "sbyte", "void"}
_PRIMITIVES = {"int", "string", "bool", "object", "long", "double", "float", "char", "byte", "short", "decimal", "uint",
               "ulong", "ushort", "sbyte", "void", "var", "dynamic", "nint", "nuint"}
_MAX_DEPTH = 6


def _lex_range(text, start, stop, tokens, comments, newlines):
    """Appends the code tokens and the comments of text[start:stop] (absolute offsets) to the two lists."""
    def line_of(pos):
        return bisect.bisect_left(newlines, pos) + 1

    def add(kind, begin, end, target=None):
        (tokens if target is None else target).append(
            _Token(kind, text[begin:end], begin, end, line_of(begin), line_of(max(end - 1, begin))))

    index, at_line_start = start, True
    while index < stop:
        char = text[index]
        if char == "\n":
            at_line_start = True
            index += 1
            continue
        if char.isspace():
            index += 1
            continue
        if text.startswith("//", index):
            end = text.find("\n", index, stop)
            end = stop if end < 0 else end
            add("comment", index, end, comments)
            index = end
            continue
        if text.startswith("/*", index):
            end = text.find("*/", index + 2, stop)
            end = stop if end < 0 else end + 2
            add("comment", index, end, comments)
            index = end
            at_line_start = False
            continue
        if char == "#" and at_line_start:
            end = text.find("\n", index, stop)
            index = stop if end < 0 else end
            continue
        at_line_start = False
        match = _STRING_START.match(text, index)
        if match:
            end, holes = _string_end(text, index, match.end() - 1, stop)
            add("string", index, end)
            for hole_start, hole_end in holes:
                _lex_range(text, hole_start, hole_end, tokens, comments, newlines)
            index = end
            continue
        if char == "'":
            match = _CHAR.match(text, index)
            if match:
                add("char", index, match.end())
                index = match.end()
                continue
        match = _IDENT.match(text, index)
        if match:
            add("ident", index, match.end())
            index = match.end()
            continue
        match = _NUMBER.match(text, index)
        if match:
            add("number", index, match.end())
            index = match.end()
            continue
        match = _OPERATOR.match(text, index)
        add("op", index, match.end())
        index = match.end()


def _string_end(text, begin, quote, stop):
    """(end offset, interpolation holes) of the string literal whose prefix starts at begin and whose opening quote is at
    quote. A hole is (start, end) of the code between its braces."""
    prefix = text[begin:quote]
    verbatim, interpolated = "@" in prefix, "$" in prefix
    holes = []
    if not verbatim and text.startswith('"""', quote):
        quotes = len(text) - len(text[quote:].lstrip('"')) - quote
        end = text.find('"' * quotes, quote + quotes, stop)
        if end < 0:
            return stop, holes
        while end + quotes < stop and text[end + quotes] == '"':
            end += 1
        return end + quotes, holes
    index = quote + 1
    while index < stop:
        char = text[index]
        if char == "\\" and not verbatim:
            index += 2
            continue
        if char == '"':
            if verbatim and text.startswith('""', index):
                index += 2
                continue
            return index + 1, holes
        if char == "\n" and not verbatim and not interpolated:
            return index, holes
        if interpolated and char == "{":
            if text.startswith("{{", index):
                index += 2
                continue
            hole_end = _hole_end(text, index + 1, stop)
            holes.append((index + 1, hole_end))
            index = hole_end + 1
            continue
        index += 1
    return stop, holes


def _hole_end(text, index, stop):
    """Offset of the brace that closes the interpolation hole whose code starts at index."""
    depth = 0
    while index < stop:
        char = text[index]
        if char == '"':
            index += 1
            while index < stop and text[index] != '"':
                index += 2 if text[index] == "\\" else 1
        elif char == "{":
            depth += 1
        elif char == "}":
            if depth == 0:
                return index
            depth -= 1
        index += 1
    return stop


def _lex(text):
    """Code tokens and comments of one C# file, each with its first and last line."""
    newlines = [match.start() for match in re.finditer("\n", text)]
    tokens, comments = [], []
    _lex_range(text, 0, len(text), tokens, comments, newlines)
    tokens.sort(key=lambda token: token.start)
    return tokens, comments


_pairs = code_graph_go._pairs


def _xml_doc(group):
    """Raw text of a `///` or `/** */` comment group, markers removed."""
    lines = []
    for comment in group:
        if comment.text.startswith("///"):
            lines.append(comment.text[3:].strip())
        else:
            body = comment.text[3:-2] if comment.text.startswith("/**") else comment.text[2:-2]
            lines.extend(line.strip().lstrip("*").strip() for line in body.splitlines())
    return "\n".join(lines).strip()


def _summary(raw):
    """The `<summary>` text of an XML documentation block (the whole text without tags when there is none), on one
    line."""
    found = re.search(r"<summary>(.*?)</summary>", raw, re.S)
    text = re.sub(r"<[^>]+>", " ", found.group(1) if found else raw)
    return _SPACE.sub(" ", text).strip()


def _lead_docs(tokens, comments):
    """Raw documentation of each `///` group or `/** */` block standing on its own lines, keyed by the line right after
    it; ordinary comments document nothing."""
    code_lines = {token.line for token in tokens} | {token.end_line for token in tokens}
    docs, group = {}, []
    for comment in comments:
        documenting = comment.text.startswith(("///", "/**")) and comment.line not in code_lines
        if documenting and group and comment.text.startswith("///") and group[-1].text.startswith("///") \
                and comment.line == group[-1].end_line + 1:
            group.append(comment)
            continue
        if group:
            docs[group[-1].end_line + 1] = _xml_doc(group)
        group = [comment] if documenting else []
    if group:
        docs[group[-1].end_line + 1] = _xml_doc(group)
    return docs


class _Reader:
    """Declarations of one file: the token stream with its bracket pairs and the structures `_declare` builds."""

    def __init__(self, text):
        self.text = text
        self.tokens, comments = _lex(text)
        self.pairs = _pairs(self.tokens)
        self.docs = _lead_docs(self.tokens, comments)
        self.usings, self.types, self.members, self.namespaces = [], [], [], []
        self.top = []
        self._declare(0, len(self.tokens), {"ns": "", "chain": (), "type": None, "unit": True})

    def tok(self, index):
        return self.tokens[index] if 0 <= index < len(self.tokens) else _Token("eof", "", 0, 0, 0, 0)

    def is_op(self, index, text):
        return self.tok(index).kind == "op" and self.tok(index).text == text

    def is_word(self, index, text=None):
        token = self.tok(index)
        return token.kind == "ident" and (text is None or token.text == text)

    def skip_angle(self, index):
        """Index after the generic argument or parameter list opening at index, or None when `<` is a comparison."""
        depth = 0
        for k in range(index, min(index + 200, len(self.tokens))):
            token = self.tokens[k]
            if token.kind == "op" and token.text == "<":
                depth += 1
            elif token.kind == "op" and token.text == ">":
                depth -= 1
                if depth == 0:
                    return k + 1
            elif token.kind == "op" and token.text in "([":
                k_end = self.pairs.get(k)
                if k_end is None:
                    return None
            elif token.kind == "op" and token.text not in (",", ".", "?", "::", ")", "]", "(", "[", "*"):
                return None
            elif token.kind not in ("ident", "op"):
                return None
        return None

    def generic_arguments(self, open_index):
        """((start, stop) token range of each type argument, index after the list) of the generic argument list opening
        at open_index, or None when the list is empty, is not closed or holds something other than types."""
        after = self.skip_angle(open_index)
        if after is None:
            return None
        ranges, start, depth = [], open_index + 1, 0
        for k in range(open_index + 1, after - 1):
            token = self.tokens[k]
            if token.kind == "op" and token.text in ("<", "(", "["):
                depth += 1
            elif token.kind == "op" and token.text in (">", ")", "]"):
                depth -= 1
            elif token.kind == "op" and token.text == "," and depth == 0:
                ranges.append((start, k))
                start = k + 1
        ranges.append((start, after - 1))
        if any(first >= last or self.type_end(first, last) != last for first, last in ranges):
            return None
        return ranges, after

    def type_end(self, index, stop=None):
        """Index after the type written at index (name, namespace qualifiers, generic arguments, `?`, array and pointer
        suffixes, tuples), or None when no type starts there."""
        stop = len(self.tokens) if stop is None else stop
        if index >= stop:
            return None
        token = self.tokens[index]
        if token.kind == "op" and token.text == "(":
            close = self.pairs.get(index)
            if close is None:
                return None
            index = close + 1
        elif token.kind == "ident" and token.text not in _STATEMENT_WORDS:
            index += 1
            while True:
                if self.is_op(index, "<"):
                    after = self.skip_angle(index)
                    if after is None:
                        return None
                    index = after
                if (self.is_op(index, ".") or self.is_op(index, "::")) and self.tok(index + 1).kind == "ident" \
                        and self.tok(index + 1).text not in _STATEMENT_WORDS:
                    index += 2
                    continue
                break
        else:
            return None
        while index < stop:
            if self.is_op(index, "?") and not self._ternary(index):
                index += 1
            elif self.is_op(index, "*"):
                index += 1
            elif self.is_op(index, "[") and self.pairs.get(index) is not None and all(
                    self.tok(k).text == "," for k in range(index + 1, self.pairs[index])):
                index = self.pairs[index] + 1
            else:
                break
        return index

    def _ternary(self, index):
        """Whether the `?` at index is a conditional operator: an operand follows on the same line and a `:` closes
        the expression before the statement or the body ends."""
        after = self.tok(index + 1)
        if after.kind not in ("ident", "number", "string") or self.tok(index).line != after.line:
            return False
        k = index + 1
        while k < len(self.tokens):
            token = self.tokens[k]
            if token.kind == "op":
                if token.text in ("(", "[") and k in self.pairs:
                    k = self.pairs[k]
                elif token.text == ":":
                    return True
                elif token.text in (";", "{", "}", "=>"):
                    return False
            k += 1
        return False

    def type_text(self, start, end):
        return self.text[self.tokens[start].start:self.tokens[end - 1].end]

    def statement_end(self, index, stop):
        """Index of the `;` that ends the statement or member at index, or of the closing brace of its block."""
        while index < stop:
            token = self.tokens[index]
            if token.kind == "op" and token.text in ("(", "[", "{") and index in self.pairs:
                if token.text == "{" and self.is_op(index - 1, ")") or token.text == "{" and self._block_member(index):
                    return self.pairs[index]
                index = self.pairs[index]
            elif token.kind == "op" and token.text == ";":
                return index
            index += 1
        return stop - 1

    def _block_member(self, index):
        """Whether the brace at index opens a type, namespace or accessor body that ends its declaration."""
        back = index - 1
        while back >= 0 and not (self.tokens[back].kind == "op" and self.tokens[back].text in (";", "{", "}")):
            if self.tokens[back].kind == "ident" and self.tokens[back].text in _TYPE_KEYWORDS | {"namespace"}:
                return True
            back -= 1
        return False

    def attributes(self, index, stop):
        while index < stop and self.is_op(index, "[") and index in self.pairs:
            index = self.pairs[index] + 1
        return index

    def parameters(self, open_index):
        """[(type text, name, optional, this)] of the parameter list opening at open_index."""
        close = self.pairs.get(open_index)
        if close is None:
            return []
        found, group, depth = [], [], 0
        for k in range(open_index + 1, close + 1):
            token = self.tokens[k]
            if token.kind == "op" and token.text in ("(", "[", "{", "<"):
                depth += 1
            elif token.kind == "op" and token.text in (")", "]", "}", ">"):
                depth -= 1
            if (token.kind == "op" and token.text == "," and depth == 0) or k == close:
                if group:
                    found.append(self._parameter(group))
                group = []
            else:
                group.append(k)
        return found

    def _parameter(self, group):
        index, end = self.attributes(group[0], group[-1] + 1), group[-1] + 1
        is_this = False
        while index < end and self.tokens[index].text in ("this", "ref", "out", "in", "params", "scoped", "readonly"):
            is_this |= self.tokens[index].text == "this"
            index += 1
        after = self.type_end(index, end)
        if after is None or after >= end or self.tokens[after].kind != "ident":
            return ("", self.tokens[group[-1]].text, False, is_this)
        optional = any(self.tokens[k].text == "=" for k in range(after + 1, end)) or \
            self.tokens[group[0]].text == "params"
        return (self.type_text(index, after), self.tokens[after].text, optional, is_this)

    def _declare(self, start, stop, context):
        index = start
        top_start = None
        while index < stop:
            if self.is_op(index, ";"):
                index += 1
                continue
            first = index
            index = self.attributes(index, stop)
            if index >= stop:
                break
            mods = []
            while self.is_word(index) and self.tokens[index].text in _MODIFIERS and not (
                    self.tokens[index].text == "new" and self.tok(index + 1).text in ("(",)) \
                    and not (self.tokens[index].text == "ref" and self.tok(index + 1).text in ("(",)) \
                    and not (context["unit"] and not self._declares_ahead(index, stop)):
                mods.append(self.tokens[index].text)
                index += 1
            word = self.tokens[index].text if self.tokens[index].kind == "ident" else None
            if context["unit"] and word == "using" and not self.is_op(index + 1, "("):
                index = self._using(index, stop)
                continue
            if word == "global" and self.is_word(index + 1, "using"):
                index = self._using(index + 1, stop)
                continue
            if word == "extern" and self.is_word(index + 1, "alias"):
                index = self.statement_end(index, stop) + 1
                continue
            if word == "namespace":
                index = self._namespace(index, stop, context)
                continue
            kind_at = self._type_keyword(index, stop)
            if kind_at is not None and (context["unit"] or context["type"] is not None):
                index = self._type(first, index, stop, mods, context, kind_at)
                continue
            if context["type"] is None:
                end = self.statement_end(index, stop)
                self.top.append((first, end))
                index = end + 1
                continue
            index = self._member(first, index, stop, mods, context)
            top_start = None

    def _declares_ahead(self, index, stop):
        """Whether a type, namespace or method declaration follows the modifiers at index (the modifier then belongs to
        it and not to a top-level statement such as `ref var x`)."""
        while index < stop and self.is_word(index) and self.tokens[index].text in _MODIFIERS:
            index += 1
        return self._type_keyword(index, stop) is not None or self.is_word(index, "namespace") \
            or self._local_function(index, stop) is not None

    def _type_keyword(self, index, stop):
        token = self.tok(index)
        if token.kind != "ident":
            return None
        if token.text in ("class", "struct", "interface", "enum") and self.tok(index + 1).kind == "ident":
            return token.text
        if token.text == "record" and (self.tok(index + 1).kind == "ident" and self.tok(index + 1).text in (
                "class", "struct") or self.tok(index + 1).kind == "ident" and self.is_op(index + 2, "(")
                or self.tok(index + 1).kind == "ident" and self.tok(index + 2).text in ("{", ";", ":", "<")):
            return "record"
        return None

    def _using(self, index, stop):
        end = self.statement_end(index, stop)
        parts = self.tokens[index + 1:end]
        static = bool(parts) and parts[0].text == "static"
        if static:
            parts = parts[1:]
        alias = None
        for k, part in enumerate(parts):
            if part.text == "=":
                alias, parts = parts[0].text, parts[k + 1:]
                break
        spec = "".join(part.text for part in parts)
        if spec:
            self.usings.append({"line": self.tokens[index].line, "alias": alias, "spec": spec, "static": static})
        return end + 1

    def _namespace(self, index, stop, context):
        name_start = index + 1
        cursor = name_start
        while cursor < stop and not (self.tokens[cursor].kind == "op" and self.tokens[cursor].text in ("{", ";")):
            cursor += 1
        name = "".join(token.text for token in self.tokens[name_start:cursor])
        full = f"{context['ns']}.{name}" if context["ns"] else name
        self.namespaces.append({"name": full, "line": self.tokens[index].line,
                                "end": self.tokens[self.pairs[cursor]].end_line if self.is_op(cursor, "{")
                                and cursor in self.pairs else self.tokens[min(stop, len(self.tokens)) - 1].end_line})
        inner = {**context, "ns": full, "chain": ()}
        if self.is_op(cursor, "{") and cursor in self.pairs:
            self._declare(cursor + 1, self.pairs[cursor], inner)
            return self.pairs[cursor] + 1
        self._declare(cursor + 1, stop, inner)
        return stop

    def _type(self, first, index, stop, mods, context, kind):
        name_index = index + (2 if kind == "record" and self.tok(index + 1).text in ("class", "struct") else 1)
        short = self.tokens[name_index].text
        cursor = name_index + 1
        if self.is_op(cursor, "<"):
            cursor = self.skip_angle(cursor) or cursor + 1
        primary = []
        if self.is_op(cursor, "(") and cursor in self.pairs:
            primary = self.parameters(cursor)
            cursor = self.pairs[cursor] + 1
        bases = []
        if self.is_op(cursor, ":"):
            cursor += 1
            while cursor < stop and not self.is_op(cursor, "{") and not self.is_op(cursor, ";") \
                    and not self.is_word(cursor, "where"):
                after = self.type_end(cursor, stop)
                if after is None:
                    cursor += 1
                    continue
                bases.append(self.type_text(cursor, after))
                cursor = after
                if self.is_op(cursor, "("):
                    cursor = self.pairs.get(cursor, cursor) + 1
                if self.is_op(cursor, ","):
                    cursor += 1
        while cursor < stop and not self.is_op(cursor, "{") and not self.is_op(cursor, ";"):
            cursor += 1
        body = (cursor, self.pairs[cursor]) if self.is_op(cursor, "{") and cursor in self.pairs else None
        end_index = body[1] if body else cursor
        chain = context["chain"] + (short,)
        start_line = self.tokens[self._after_attr(first)].line
        entry = {"short": short, "chain": chain, "ns": context["ns"], "kind": kind, "mods": mods,
                 "start": start_line, "end": self.tokens[min(end_index, len(self.tokens) - 1)].end_line,
                 "doc": self.docs.get(self.tokens[first].line), "bases": bases, "primary": primary, "fields": {}, "props": {},
                 "parent": context["type"], "name_line": self.tokens[name_index].line,
                 "name": ".".join(chain)}
        self.types.append(entry)
        if body and kind != "enum":
            for type_text, name, _optional, _this in primary:
                entry["fields"][name] = type_text
            self._declare(body[0] + 1, body[1], {**context, "chain": chain, "type": entry, "unit": False})
        return end_index + 1

    def _local_function(self, index, stop):
        """(name index, parameter open index, body kind, body range, header end) of a local function or method written at
        index, after its modifiers, or None."""
        after = self.type_end(index, stop)
        if after is None or after >= stop or self.tokens[after].kind != "ident" \
                or self.tokens[after].text in _STATEMENT_WORDS:
            return None
        name = after
        cursor = name + 1
        if self.is_op(cursor, "<"):
            cursor = self.skip_angle(cursor)
            if cursor is None:
                return None
        if not self.is_op(cursor, "(") or cursor not in self.pairs:
            return None
        close = self.pairs[cursor]
        cursor = close + 1
        while cursor < stop and self.is_word(cursor, "where"):
            while cursor < stop and not (self.is_op(cursor, "{") or self.is_op(cursor, "=>") or self.is_op(cursor, ";")):
                cursor += 1
        if self.is_op(cursor, "{") and cursor in self.pairs:
            return name, name + 1 if not self.is_op(name + 1, "<") else self.skip_angle(name + 1), "block", \
                (cursor, self.pairs[cursor]), cursor
        if self.is_op(cursor, "=>"):
            end = cursor
            while end < stop and not self.is_op(end, ";"):
                end = self.pairs[end] if self.tokens[end].text in ("(", "[", "{") and end in self.pairs else end
                end += 1
            return name, name + 1 if not self.is_op(name + 1, "<") else self.skip_angle(name + 1), "arrow", \
                (cursor, end), cursor
        if self.is_op(cursor, ";"):
            return name, name + 1 if not self.is_op(name + 1, "<") else self.skip_angle(name + 1), "none", None, cursor
        return None

    def _member(self, first, index, stop, mods, context):
        owner = context["type"]
        token = self.tok(index)
        start_line = self.tokens[self._after_attr(first)].line
        short = owner["short"]

        def finish(kind, name, name_index, params, body, ret, header_end, end_index=None):
            end_index = end_index if end_index is not None else body[1] if body else header_end
            member = {"kind": kind, "name": f"{owner['name']}.{name}", "short": name, "type": owner, "mods": mods,
                      "start": start_line, "end": self.tok(end_index).end_line, "doc": self.docs.get(self.tokens[first].line),
                      "params": params, "ret": ret, "body": body,
                      "signature": _SPACE.sub(" ", self.text[self.tokens[self._after_attr(first)].start:
                                                             self.tokens[header_end].start]).strip(),
                      "name_index": name_index}
            self.members.append(member)
            return end_index + 1

        if token.kind == "op" and token.text == "~" and self.tok(index + 1).kind == "ident":
            found = self._local_function_after(index + 1, stop)
            if found:
                return finish("destructor", "~" + self.tokens[index + 1].text, index + 1,
                              self.parameters(found[1]), found[3], "", found[4])
        if token.kind == "ident" and token.text == short and self.is_op(index + 1, "("):
            found = self._ctor_shape(index, stop)
            if found:
                return finish("constructor", short, index, self.parameters(index + 1), found[0], "", found[1])
        if token.kind == "ident" and token.text in ("implicit", "explicit") and self.is_word(index + 1, "operator"):
            after = self.type_end(index + 2, stop)
            if after is not None and self.is_op(after, "(") and after in self.pairs:
                body = self._body_after(self.pairs[after] + 1, stop)
                return finish("operator", f"operator {self.type_text(index + 2, after)}", after, self.parameters(after),
                              body[0], self.type_text(index + 2, after), body[1])
        if token.kind == "ident" and token.text == "event":
            return self.statement_end(index, stop) + 1
        after = self.type_end(index, stop)
        if after is None or after >= stop:
            return self.statement_end(index, stop) + 1
        ret = self.type_text(index, after)
        if self.is_word(after, "operator"):
            symbol = after + 1
            while symbol < stop and not self.is_op(symbol, "("):
                symbol += 1
            if symbol in self.pairs:
                body = self._body_after(self.pairs[symbol] + 1, stop)
                return finish("operator", "operator " + "".join(t.text for t in self.tokens[after + 1:symbol]),
                              after, self.parameters(symbol), body[0], ret, body[1])
        if self.is_word(after, "this") and self.is_op(after + 1, "[") and after + 1 in self.pairs:
            body = self._property_body(self.pairs[after + 1] + 1, stop)
            return finish("indexer", "this", after, self.parameters(after + 1), body[0], ret,
                          self.pairs[after + 1] + 1, body[1])
        if self.tok(after).kind != "ident":
            return self.statement_end(index, stop) + 1
        name_index = after
        while self.is_op(name_index + 1, ".") and self.tok(name_index + 2).kind == "ident":
            name_index += 2
        name = self.tokens[name_index].text
        cursor = name_index + 1
        if self.is_op(cursor, "<"):
            cursor = self.skip_angle(cursor) or cursor
        if self.is_op(cursor, "(") and cursor in self.pairs:
            body = self._body_after(self.pairs[cursor] + 1, stop)
            return finish("method", name, name_index, self.parameters(cursor), body[0], ret, body[1])
        if self.is_op(cursor, "{") or self.is_op(cursor, "=>"):
            body = self._property_body(cursor, stop)
            owner["props"][name] = ret
            return finish("property", name, name_index, [], body[0], ret, cursor, body[1])
        owner["fields"][name] = ret
        return self.statement_end(cursor, stop) + 1

    def _after_attr(self, first):
        index = first
        while self.is_op(index, "[") and index in self.pairs:
            index = self.pairs[index] + 1
        while self.is_word(index) and self.tokens[index].text in _MODIFIERS and self.tok(index + 1).text != "(":
            index += 1
        return index

    def _local_function_after(self, name_index, stop):
        cursor = name_index + 1
        if not (self.is_op(cursor, "(") and cursor in self.pairs):
            return None
        body = self._body_after(self.pairs[cursor] + 1, stop)
        return name_index, cursor, "block", body[0], body[1]

    def _ctor_shape(self, index, stop):
        close = self.pairs.get(index + 1)
        if close is None:
            return None
        body = self._body_after(close + 1, stop, initializer=True)
        return body

    def _body_after(self, index, stop, initializer=False):
        """((first brace, last brace) or (arrow, `;`) or None, header end index) for the body that starts after the
        parameter list; the header ends right before the brace or the arrow."""
        while index < stop and not (self.is_op(index, "{") or self.is_op(index, "=>") or self.is_op(index, ";")):
            if self.tokens[index].text in ("(", "[") and index in self.pairs:
                index = self.pairs[index]
            index += 1
        if self.is_op(index, "{") and index in self.pairs:
            return (index, self.pairs[index]), index
        if self.is_op(index, "=>"):
            end = index
            while end < stop and not self.is_op(end, ";"):
                if self.tokens[end].text in ("(", "[", "{") and end in self.pairs:
                    end = self.pairs[end]
                end += 1
            return (index, min(end, len(self.tokens) - 1)), index
        return None, min(index, len(self.tokens) - 1)

    def _property_body(self, index, stop):
        """Accessor block or arrow expression of a property or indexer, then its optional initializer."""
        if self.is_op(index, "=>"):
            return self._body_after(index, stop)
        if not (self.is_op(index, "{") and index in self.pairs):
            return None, min(index, len(self.tokens) - 1)
        close = self.pairs[index]
        has_code = any(self.is_op(k, "{") for k in range(index + 1, close))
        end = close
        if self.is_op(close + 1, "="):
            end = self.statement_end(close + 1, stop)
        return ((index, close) if has_code else None), end


_OUTSIDE = frozenset({"public", "protected"})
_ASSEMBLY = _OUTSIDE | {"internal"}


def _accessible(item, reach):
    """Whether the modifiers of one declaration make it visible at the `reach` level; a top-level type without an access
    modifier is internal."""
    mods = set(item["mods"])
    if reach & mods:
        return True
    return "internal" in reach and "parent" in item and item["parent"] is None and not {"private", "protected"} & mods


def _is_public(member_or_type, reach=_OUTSIDE):
    """Whether the declaration is visible at the `reach` level (outside its assembly by default) by its own modifiers
    and those of the types around it."""
    walker = member_or_type.get("type") if "type" in member_or_type else member_or_type.get("parent")
    while walker:
        if walker["kind"] != "interface" and not _accessible(walker, reach):
            return False
        walker = walker["parent"]
    if "type" in member_or_type and member_or_type["type"]["kind"] == "interface":
        return True
    return _accessible(member_or_type, reach)


def declarations(text):
    """Namespaces, types and members declared by one C# file, in source order.

    Parameters: text (str) file content.
    Returns: list of dicts with name, kind (namespace, class, interface, constructor, method, destructor, operator,
    property, indexer, function for a local function and `<top-level>` for top-level statements), start, end, doc (the
    `<summary>` line, None without XML documentation), docstring (the documentation without its `///`), signature,
    required (a public declaration CS1591 expects documented; overrides excluded), assembly_required (the same when
    internal declarations count as visible) and entry (`main`, `top-level` or
    None).
    """
    reader = _Reader(text)
    found = []
    for entry in reader.types:
        raw = entry["doc"] or ""
        found.append({"name": entry["name"], "kind": "interface" if entry["kind"] == "interface" else "class",
                      "start": entry["start"], "end": entry["end"], "doc": _summary(raw), "docstring": raw,
                      "signature": f"{entry['kind']} {entry['name']}", "required": _is_public(entry),
                      "assembly_required": _is_public(entry, _ASSEMBLY), "entry": None})
    for member in reader.members:
        raw = member["doc"] or ""
        overridden = "override" in member["mods"]
        found.append({"name": member["name"], "kind": member["kind"], "start": member["start"], "end": member["end"],
                      "doc": _summary(raw), "docstring": raw, "signature": member["signature"],
                      "required": _is_public(member) and not overridden,
                      "assembly_required": _is_public(member, _ASSEMBLY) and not overridden,
                      "entry": "main" if member["kind"] == "method" and member["short"] == "Main"
                      and "static" in member["mods"] else None})
        for local in _locals(reader, member):
            found.append({"name": f"{member['name']}.{local['short']}", "kind": "function", "start": local["start"],
                          "end": local["end"], "doc": "", "docstring": "", "signature": local["signature"],
                          "required": False, "assembly_required": False, "entry": None})
    top = _top_level(reader)
    if top:
        found.append({"name": "<top-level>", "kind": "top-level", "start": top["start"], "end": top["end"], "doc": "",
                      "docstring": "", "signature": "<top-level>()", "required": False, "assembly_required": False,
                      "entry": "top-level"})
        for local in top["locals"]:
            found.append({"name": f"<top-level>.{local['short']}", "kind": "function", "start": local["start"],
                          "end": local["end"], "doc": "", "docstring": "", "signature": local["signature"],
                          "required": False, "assembly_required": False, "entry": None})
    for space in reader.namespaces:
        found.append({"name": space["name"], "kind": "namespace", "start": space["line"], "end": space["end"],
                      "doc": "", "docstring": "", "signature": f"namespace {space['name']}", "required": False,
                      "assembly_required": False, "entry": None})
    return sorted(found, key=lambda item: (item["start"], item["end"]))


def _locals(reader, member):
    """Local functions declared inside the body of a member: dicts with short, start, end, params, body, header and
    signature; nested ones are listed too, each inside its parent's range."""
    if not member["body"]:
        return []
    return _find_locals(reader, member["body"][0] + 1, member["body"][1])


def _find_locals(reader, start, stop):
    found, index = [], start
    while index < stop:
        previous = reader.tok(index - 1)
        at_statement = index == start or (previous.kind == "op" and previous.text in (";", "{", "}"))
        if at_statement:
            cursor = index
            while reader.is_word(cursor) and reader.tokens[cursor].text in ("static", "async", "unsafe", "extern", "new"):
                cursor += 1
            shape = reader._local_function(cursor, stop)
            if shape and reader.tokens[shape[0]].text not in _STATEMENT_WORDS:
                name, open_index, _kind, body, header_end = shape
                open_index = reader.skip_angle(name + 1) if reader.is_op(name + 1, "<") else name + 1
                end_index = body[1] if body else header_end
                found.append({"short": reader.tokens[name].text, "start": reader.tokens[index].line,
                              "end": reader.tok(end_index).end_line, "body": body, "name_index": name,
                              "first": index, "params": reader.parameters(open_index),
                              "signature": _SPACE.sub(" ", reader.text[reader.tokens[cursor].start:
                                                                       reader.tokens[header_end].start]).strip()})
        index += 1
    return found


def _top_level(reader):
    if not reader.top:
        return None
    first, last = reader.top[0][0], reader.top[-1][1]
    locals_found = []
    for begin, end in reader.top:
        locals_found += _find_locals(reader, begin, end + 1)
    return {"start": reader.tokens[first].line, "end": reader.tok(last).end_line, "ranges": reader.top,
            "locals": locals_found}


def _strip_type(text):
    """The bare type name of a written type: generic arguments, nullable, array and alias qualifiers removed."""
    previous = None
    while previous != text:
        previous = text
        text = re.sub(r"<[^<>]*>", "", text)
    text = re.sub(r"[?*]|\[[,\s]*\]", "", text).replace("global::", "").strip()
    return text


def _written_arguments(text):
    """The generic arguments of a written type with its whitespace removed, "" when it has none."""
    text = re.sub(r"\s+", "", text or "").replace("global::", "")
    start = text.find("<")
    return text[start:text.rfind(">") + 1] if start != -1 else ""


class _Project:
    """Types, methods and extension methods of every C# file of a snapshot, with the lookups a call needs."""

    def __init__(self, readers):
        self.readers = readers
        self.types = {}
        self.by_short = defaultdict(list)
        self.extensions = defaultdict(list)
        self.file_namespaces = defaultdict(set)
        self.type_files = defaultdict(set)
        self.registry = defaultdict(list)

    @staticmethod
    def fqn(entry):
        return f"{entry['ns']}.{entry['name']}" if entry["ns"] else entry["name"]

    def add_type(self, path, entry):
        key = self.fqn(entry)
        record = self.types.get(key)
        if record is None:
            record = self.types[key] = {"fqn": key, "ns": entry["ns"], "short": entry["short"],
                                        "chain": entry["chain"], "methods": defaultdict(list), "fields": {},
                                        "props": {}, "ctors": [], "bases": [], "symbols": [], "kind": entry["kind"],
                                        "static": "static" in entry["mods"]}
            self.by_short[entry["short"]].append(key)
        record["fields"].update(entry["fields"])
        record["props"].update(entry["props"])
        record["static"] |= "static" in entry["mods"]
        self.type_files[key].add(path)
        return record

    def visible(self, context, record):
        if len(record["chain"]) > 1:
            outer = context["chain"][:len(record["chain"]) - 1]
            return record["ns"] == context["ns"] and record["chain"][:-1] == outer or record["ns"] in context["spaces"]
        return record["ns"] in context["spaces"]

    def find(self, context, name):
        """The type a simple name means from context, or None when it is unknown or ambiguous."""
        name = context["aliases"].get(name, name)
        if "." in name:
            return self.find_dotted(context, name.split("."))
        candidates = [self.types[k] for k in self.by_short.get(name, ())]
        seen = [r for r in candidates if self.visible(context, r)]
        if len(seen) > 1:
            same = [r for r in seen if r["ns"] == context["ns"]]
            seen = same if len(same) == 1 else []
        if not seen and len(candidates) == 1 and len(candidates[0]["chain"]) == 1:
            seen = candidates
        return seen[0] if len(seen) == 1 else None

    def find_dotted(self, context, parts):
        found = self.find(context, parts[0]) if len(parts) > 1 or parts[0] not in context["aliases"] else None
        rest = parts[1:]
        if found is None:
            for count in range(len(parts), 0, -1):
                candidate = self.types.get(".".join(parts[:count]))
                if candidate:
                    found, rest = candidate, parts[count:]
                    break
        for part in rest:
            if found is None:
                return None
            found = self.types.get(f"{found['fqn']}.{part}")
        return found

    def resolve(self, context, text):
        text = _strip_type(text or "")
        if not text or text in _PRIMITIVES:
            return None
        return self.find(context, text)

    def bases(self, record, depth=0):
        found = []
        for text, context in record["bases"] if depth < _MAX_DEPTH else ():
            base = self.resolve(context, text)
            if base is not None and base is not record:
                found.append(base)
        return found

    def methods(self, record, name, arity, depth=0, seen=None):
        """Methods named `name` that accept `arity` arguments, from the type or else from its base types."""
        seen = seen if seen is not None else set()
        if record["fqn"] in seen or depth > _MAX_DEPTH:
            return []
        seen.add(record["fqn"])
        found = [m for m in record["methods"].get(name, ()) if _accepts(m, arity)]
        if found:
            return found
        for base in self.bases(record, depth):
            found = self.methods(base, name, arity, depth + 1, seen)
            if found:
                return found
        return []

    def member_type(self, record, name, depth=0, seen=None):
        """The type of a field or property `name` of a project type, looked up through its bases."""
        seen = seen if seen is not None else set()
        if record["fqn"] in seen or depth > _MAX_DEPTH:
            return None
        seen.add(record["fqn"])
        for table in ("props", "fields"):
            if name in record[table]:
                return record[table][name], record["context"]
        for base in self.bases(record, depth):
            found = self.member_type(base, name, depth + 1, seen)
            if found:
                return found
        return None

    def type_key(self, context, text):
        """Identity of a written type for registrations: the fully qualified name of a project type, the written name of
        a type the project does not declare, each followed by its generic arguments as written, so only an identical closed
        generic matches; None when the name is ambiguous among project types or is a primitive."""
        arguments = _written_arguments(text)
        record = self.resolve(context, text)
        if record is not None:
            return record["fqn"] + arguments
        name = _strip_type(text)
        if not name or name in _PRIMITIVES or name.split(".")[-1] in self.by_short:
            return None
        return name + arguments

    def registered_methods(self, context, text, name, arity):
        """Methods named `name` of the only implementation registered for the interface written as `text`, or [] when
        none, several or an implementation the project does not declare is registered."""
        key = self.type_key(context, text)
        found = self.registry.get(key) if key else None
        if not found or len({impl_key for impl_key, _record in found}) != 1:
            return []
        impl_key, record = found[0]
        return self.methods(record, name, arity) if impl_key is not None and record is not None else []

    def framework_bases(self, record, depth=0, seen=None):
        """Names of the base types and interfaces of a project type, through its project bases, that the project does not
        declare (the framework ones), qualifiers removed."""
        seen = seen if seen is not None else set()
        if record["fqn"] in seen or depth > _MAX_DEPTH:
            return set()
        seen.add(record["fqn"])
        names = set()
        for text, context in record["bases"]:
            base = self.resolve(context, text)
            name = _strip_type(text).split(".")[-1]
            if base is not None:
                names |= self.framework_bases(base, depth + 1, seen)
            elif name not in self.by_short:
                names.add(name)
        return names

    def related(self, record, other, depth=0):
        if record is other:
            return True
        return depth < _MAX_DEPTH and any(self.related(b, other, depth + 1) for b in self.bases(record))


def _accepts(member, arity):
    params = member["params"]
    required = sum(not optional for _t, _n, optional, _s in params)
    variadic = bool(params) and params[-1][2] and params[-1][0].endswith("[]")
    return required <= arity and (arity <= len(params) or variadic)


def _arity(reader, open_index):
    close = reader.pairs.get(open_index)
    if close is None or close == open_index + 1:
        return 0
    count, index = 1, open_index + 1
    while index < close:
        if reader.tokens[index].kind == "op" and reader.tokens[index].text in ("(", "[", "{") \
                and index in reader.pairs:
            index = reader.pairs[index]
        elif reader.is_op(index, ","):
            count += 1
        index += 1
    return count


def _context(reader, entry_ns, chain, usings):
    spaces = {""}
    parts = entry_ns.split(".") if entry_ns else []
    spaces.update(".".join(parts[:i]) for i in range(1, len(parts) + 1))
    aliases, statics = {}, []
    for using in usings:
        if using["alias"]:
            aliases[using["alias"]] = using["spec"]
        elif using["static"]:
            statics.append(using["spec"])
        else:
            spaces.add(using["spec"])
    return {"ns": entry_ns, "chain": chain, "spaces": spaces, "aliases": aliases, "statics": statics}


class _Scan:
    """Calls, creations and method references of one body, with the types of the variables seen so far."""

    def __init__(self, project, reader, path, context, owner, symbol_id, typed, local_functions):
        self.project, self.reader, self.path = project, reader, path
        self.context, self.owner, self.symbol_id = context, owner, symbol_id
        self.typed = dict(typed)
        self.names = set(typed)
        self.local_functions = local_functions
        self.found = []

    def receiver(self, chain):
        """(project type or None, whether the receiver is a type name) of the dotted receiver written before a call."""
        first = chain[0]
        if first == "this" and self.owner is not None:
            record, rest = self.owner, chain[1:]
        elif first == "base" and self.owner is not None:
            bases = self.project.bases(self.owner)
            record, rest = (bases[0] if bases else None), chain[1:]
        elif first in self.typed or (self.owner is not None and first not in self.names
                                     and self.project.member_type(self.owner, first)):
            if first in self.typed:
                record, rest = self.project.resolve(self.context, self.typed[first]), chain[1:]
            else:
                text, owner_context = self.project.member_type(self.owner, first)
                record, rest = self.project.resolve(owner_context, text), chain[1:]
        else:
            record = self.project.find_dotted(self.context, chain)
            return record, True
        for part in rest:
            if record is None:
                return None, False
            found = self.project.member_type(record, part)
            record = self.project.resolve(found[1], found[0]) if found else None
        return record, False

    def declared_type(self, chain):
        """(written type, context) of the parameter, local, field or property a dotted receiver ends in, or None."""
        first, rest = chain[0], chain[1:]
        if first == "this" and self.owner is not None and rest:
            first, rest = rest[0], rest[1:]
            found = self.project.member_type(self.owner, first)
        elif first in self.typed:
            found = (self.typed[first], self.context)
        elif self.owner is not None and first not in self.names:
            found = self.project.member_type(self.owner, first)
        else:
            found = None
        for part in rest:
            if found is None:
                return None
            record = self.project.resolve(found[1], found[0])
            found = self.project.member_type(record, part) if record else None
        return found

    def registered(self, chain, name, arity):
        """Methods of the implementation registered for the interface a dotted receiver is declared with."""
        if not self.project.registry:
            return []
        record, is_type = self.receiver(chain)
        if is_type or record is not None and record["kind"] != "interface":
            return []
        declared = self.declared_type(chain)
        return self.project.registered_methods(declared[1], declared[0], name, arity) if declared else []

    def extension(self, name, arity, record):
        candidates = [m for m in self.project.extensions.get(name, ()) if _accepts_extension(m, arity)]
        if record is not None:
            keep = []
            for member in candidates:
                target = self.project.resolve(member["context"], member["params"][0][0])
                if target is None and _strip_type(member["params"][0][0]) not in _PRIMITIVES | {"T", "object"} \
                        and not re.fullmatch(r"T\w*", _strip_type(member["params"][0][0])):
                    continue
                if target is not None and not self.project.related(record, target):
                    continue
                keep.append(member)
            candidates = keep
        return candidates if len(candidates) == 1 else []

    def targets(self, chain, name, arity, unknown_base):
        if unknown_base:
            return self.extension(name, arity, None)
        if not chain:
            if name in self.local_functions:
                return [self.local_functions[name]]
            if self.owner is not None:
                found = self.project.methods(self.owner, name, arity)
                if found:
                    return found
                outer = self.owner["chain"][:-1]
                while outer:
                    record = self.project.types.get(f"{self.owner['ns']}.{'.'.join(outer)}" if self.owner["ns"]
                                                    else ".".join(outer))
                    found = self.project.methods(record, name, arity) if record else []
                    if found:
                        return found
                    outer = outer[:-1]
            for spec in self.context["statics"]:
                record = self.project.find_dotted(self.context, spec.split("."))
                found = self.project.methods(record, name, arity) if record else []
                if found:
                    return found
            return []
        record, is_type = self.receiver(chain)
        found = self.project.methods(record, name, arity) if record else []
        return found or ([] if is_type else self.extension(name, arity, record))

    def run(self, start, stop, skipped, offset=0):
        reader, tokens = self.reader, self.reader.tokens
        function_names = {m["short"] for m in self.project_methods()}
        index = start
        while index < stop:
            if any(a <= index <= b for a, b in skipped):
                index += 1
                continue
            token = tokens[index]
            if token.kind != "ident":
                index += 1
                continue
            self.declaration(index, stop)
            after = index + 1
            if reader.is_op(after, "<"):
                skip = reader.skip_angle(after)
                after = skip if skip is not None and reader.is_op(skip, "(") else after
            if reader.is_op(after, "(") and after in reader.pairs and token.text not in _NO_CALL:
                self.call(index, after)
            elif reader.is_op(after, "{") and reader.is_word(index - 1, "new") and token.text not in _NO_CALL:
                self.create(index, None)
            elif token.text in function_names and token.text not in self.names:
                self.reference(index)
            index += 1
        return self.found

    def project_methods(self):
        if self.owner is None:
            return []
        return [m for ms in self.owner["methods"].values() for m in ms]

    def declaration(self, index, stop):
        reader, tokens = self.reader, self.reader.tokens
        previous = reader.tok(index - 1)
        starts = (previous.kind == "op" and previous.text in (";", "{", "}", "(")) or \
            (previous.kind == "ident" and previous.text in ("using", "await", "out", "const", "readonly", "static"))
        if not starts or tokens[index].text in _STATEMENT_WORDS and tokens[index].text != "var_":
            return
        after = reader.type_end(index, stop)
        if after is None or after >= stop or tokens[after].kind != "ident" or tokens[after].text in _STATEMENT_WORDS:
            return
        follower = reader.tok(after + 1)
        if not (follower.text in ("=", ";", ",", ")", "in") or follower.text == "in"):
            return
        name, written = tokens[after].text, reader.type_text(index, after)
        self.names.add(name)
        self.typed.pop(name, None)
        if written == "var" and follower.text == "=" and reader.is_word(after + 2, "new"):
            end = reader.type_end(after + 3, stop)
            if end is not None and (reader.is_op(end, "(") or reader.is_op(end, "{")):
                self.typed[name] = reader.type_text(after + 3, end)
        elif written != "var":
            self.typed[name] = written

    def add(self, line, target, kind, expression, index, unresolved=True):
        self.found.append({"idx": index, "line": line, "target": target, "kind": kind, "expression": expression,
                           "unresolved": unresolved})

    def create(self, index, open_index):
        reader = self.reader
        first = index
        while reader.is_op(first - 1, ".") and reader.tok(first - 2).kind == "ident":
            first -= 2
        written = reader.type_text(first, index + 1)
        record = self.project.resolve(self.context, written)
        if record is None:
            return
        arity = _arity(reader, open_index) if open_index is not None else 0
        constructors = [c for c in record["ctors"] if _accepts(c, arity)]
        if len(constructors) == 1:
            self.add(reader.tokens[index].line, constructors[0], "construct", f"new {written}", index)
        elif record["symbols"]:
            self.add(reader.tokens[index].line, {"symbol": record["symbols"][0]}, "construct", f"new {written}", index)

    def call(self, index, open_index):
        reader = self.reader
        first, unknown = index, False
        while reader.tok(first - 1).kind == "op" and reader.tok(first - 1).text in (".", "?."):
            before = reader.tok(first - 2)
            if before.kind == "ident" and before.text not in _STATEMENT_WORDS - {"this", "base"}:
                first -= 2
            else:
                unknown = True
                break
        if reader.is_word(first - 1, "new") and not unknown:
            self.create(index, open_index)
            return
        chain = [reader.tokens[i].text for i in range(first, index, 2)] if not unknown else []
        name = reader.tokens[index].text
        if not chain and not unknown and name in {m for m in (self.owner or {}).get("chain", ())}:
            return
        arity = _arity(reader, open_index)
        targets = self.targets(chain, name, arity, unknown)
        registered = self.registered(chain, name, arity) if chain and not unknown else []
        expression = ".".join(chain + [name]) if not unknown else f"….{name}"
        if targets or registered:
            for target in targets:
                self.add(reader.tokens[index].line, target, "call", expression, index)
            for target in registered:
                if all(target is not known for known in targets):
                    self.add(reader.tokens[index].line, target, "registration", expression, index)
        else:
            self.add(reader.tokens[index].line, None, "call", expression, index)

    def reference(self, index):
        reader = self.reader
        previous, following = reader.tok(index - 1), reader.tok(index + 1)
        if not (previous.text in ("+=", "-=", "=", "(", ",", "return", "=>", "?", ":") and following.text in (")", ",", ";", ":")):
            return
        found = self.owner["methods"].get(reader.tokens[index].text, ())
        if len(found) == 1:
            self.add(reader.tokens[index].line, found[0], "reference", reader.tokens[index].text, index)


def _accepts_extension(member, arity):
    params = member["params"][1:]
    required = sum(not optional for _t, _n, optional, _s in params)
    return required <= arity <= len(params)


def _dispatches(reader, start, stop, calls, skipped):
    """String-keyed arms of the `switch` statements and expressions in tokens[start:stop]: [(label, line, call indexes
    start, call indexes stop)]."""
    arms, tokens = [], reader.tokens
    for index in range(start, stop):
        if tokens[index].kind != "ident" or tokens[index].text != "switch" or any(a <= index <= b for a, b in skipped):
            continue
        if reader.is_op(index + 1, "(") and index + 1 in reader.pairs and reader.is_op(reader.pairs[index + 1] + 1, "{"):
            open_index = reader.pairs[index + 1] + 1
            if open_index in reader.pairs:
                arms += _statement_arms(reader, open_index, reader.pairs[open_index])
        elif reader.is_op(index + 1, "{") and index + 1 in reader.pairs:
            arms += _expression_arms(reader, index + 1, reader.pairs[index + 1])
    return arms


def _label(token):
    text = token.text
    if token.kind != "string":
        return None
    match = re.fullmatch(r'(?:@|\$)?"(.*)"', text, re.S)
    return match.group(1) if match else None


def _statement_arms(reader, open_index, close):
    arms, labels, index = [], [], open_index + 1
    while index < close:
        token = reader.tokens[index]
        if token.kind == "ident" and token.text == "case" and _label(reader.tok(index + 1)) is not None \
                and reader.is_op(index + 2, ":"):
            labels.append((_label(reader.tok(index + 1)), token.line))
            index += 3
            continue
        if token.kind == "ident" and token.text in ("case", "default") and not labels:
            index += 1
            continue
        if labels and not (token.kind == "ident" and token.text in ("case", "default")):
            end = index
            while end < close and not (reader.tokens[end].kind == "ident" and reader.tokens[end].text in ("case", "default")
                                       and _arm_boundary(reader, end)):
                end = reader.pairs[end] if reader.tokens[end].text in ("(", "[", "{") and end in reader.pairs else end
                end += 1
            arms += [(label, line, index, end) for label, line in labels]
            labels, index = [], end
            continue
        if token.kind == "ident" and token.text in ("case", "default"):
            labels = []
        index = reader.pairs[index] + 1 if token.text in ("(", "[", "{") and index in reader.pairs else index + 1
    return arms


def _arm_boundary(reader, index):
    previous = reader.tok(index - 1)
    return previous.kind == "op" and previous.text in (";", "}", ":", "{")


def _expression_arms(reader, open_index, close):
    arms, index = [], open_index + 1
    while index < close:
        label = _label(reader.tok(index))
        if label is not None and reader.is_op(index + 1, "=>"):
            end = index + 2
            while end < close and not reader.is_op(end, ","):
                end = reader.pairs[end] if reader.tokens[end].text in ("(", "[", "{") and end in reader.pairs else end
                end += 1
            arms.append((label, reader.tokens[index].line, index + 2, end))
            index = end + 1
            continue
        end = index
        while end < close and not reader.is_op(end, ","):
            end = reader.pairs[end] if reader.tokens[end].text in ("(", "[", "{") and end in reader.pairs else end
            end += 1
        index = end + 1
    return arms


def analyze(sources, limits=None):
    """Symbols, imports, resolved calls, DI registrations and entry points of the C# files in sources (path -> text).

    Parameters: sources (dict) path -> text; limits (dict or None) caps 'symbols' and 'edges' (registration facts count
    as edges).
    Returns: dict with 'parsed' (paths read), 'symbols', 'dependencies', 'calls' (a call resolved through a DI
    registration has kind 'registration'), 'unresolved', 'diagnostics' (a registration the reader cannot parse has a
    'line'), 'registrations' ({'interface', 'implementation' (None when a factory or instance builds it), 'lifetime',
    'path', 'line'}), 'entries' ({'source', 'label', 'line', 'targets', 'kind', 'path'}: kind 'dispatch' for each string
    a switch dispatches on, kind 'host' with no targets for a function the framework invokes) and 'left_out' (what the
    caps cut).
    """
    limits = limits or {}
    max_symbols, max_edges = limits.get("symbols", float("inf")), limits.get("edges", float("inf"))
    files = {path: text for path, text in sources.items() if path.lower().endswith(".cs")}
    if not files:
        return {"parsed": []}
    readers, diagnostics = {}, []
    for path, text in sorted(files.items()):
        try:
            readers[path] = _Reader(text)
        except (IndexError, RecursionError, ValueError) as error:
            diagnostics.append({"path": path, "reason": f"C# syntax this reader does not support: {error}"[:250]})
    project = _Project(readers)
    graph = _build(project, readers, max_symbols, max_edges, diagnostics)
    return {"parsed": list(readers), "diagnostics": diagnostics, **graph}


def _build(project, readers, max_symbols, max_edges, diagnostics):
    symbols, left_out = [], {"symbols": 0, "edges": 0}
    ids = {}

    def symbol(path, name, kind, start, end, **extra):
        item = {"id": f"{path}::{name}@{start}", "path": path, "name": name, "kind": kind, "language": "csharp",
                "start_line": start, "end_line": end, **extra}
        if len(symbols) >= max_symbols:
            left_out["symbols"] += 1
            return None
        symbols.append(item)
        return item

    contexts, type_records, member_records = {}, {}, []
    for path, reader in readers.items():
        for space in reader.namespaces:
            symbol(path, space["name"], "namespace", space["line"], space["end"])
        for entry in reader.types:
            record = project.add_type(path, entry)
            context = _context(reader, entry["ns"], entry["chain"], reader.usings)
            record["context"] = record.get("context") or context
            type_records[(path, id(entry))] = record
            created = symbol(path, entry["name"], "interface" if entry["kind"] == "interface" else "class",
                             entry["start"], entry["end"])
            if created:
                record["symbols"].append(created)
            for base in entry["bases"]:
                record["bases"].append((base, context))
    for path, reader in readers.items():
        for member in reader.members:
            record = type_records[(path, id(member["type"]))]
            context = _context(reader, member["type"]["ns"], member["type"]["chain"], reader.usings)
            kind = {"constructor": "constructor", "property": "property"}.get(member["kind"], "method")
            created = symbol(path, member["name"], kind, member["start"], member["end"],
                             signature=member["signature"])
            item = {"symbol": created, "params": member["params"], "short": member["short"],
                    "kind": member["kind"], "mods": member["mods"], "context": context, "type": record,
                    "path": path, "reader": reader, "member": member}
            if created:
                ids[created["id"]] = created
                if member["kind"] == "constructor":
                    record["ctors"].append(item)
                elif member["kind"] in ("method", "operator", "destructor", "indexer"):
                    record["methods"][member["short"]].append(item)
                    first = member["params"][0] if member["params"] else None
                    if first and first[3] and "static" in member["mods"]:
                        project.extensions[member["short"]].append(item)
            member_records.append(item)
    registrations = _read_registrations(project, readers, member_records, diagnostics, left_out, max_edges)
    calls, unresolved, entries = [], [], []
    for item in member_records:
        member, reader, path = item["member"], item["reader"], item["path"]
        if not member["body"] or not item["symbol"]:
            continue
        found = _find_locals(reader, member["body"][0] + 1, member["body"][1])
        _scan_scope(project, reader, path, item["context"], item["type"], item["symbol"], member, found,
                    [_body_range(reader, member["body"])], [(p[0], p[1]) for p in member["params"]], symbol, calls,
                    unresolved, entries, left_out, max_edges)
    for path, reader in readers.items():
        top = _top_level(reader)
        if not top:
            continue
        created = symbol(path, "<top-level>", "function", top["start"], top["end"])
        if not created:
            continue
        context = _context(reader, "", (), reader.usings)
        _scan_scope(project, reader, path, context, None, created, {"name": "<top-level>"}, top["locals"],
                    top["ranges"], [], symbol, calls, unresolved, entries, left_out, max_edges)
    for item in member_records:
        hook = _host_hook(project, item)
        if hook and item["symbol"]:
            entries.append({"source": item["symbol"]["id"], "label": hook, "line": item["member"]["start"],
                            "targets": [], "kind": "host", "path": item["path"]})
    dependencies = _dependencies(project, readers)
    return {"symbols": symbols, "calls": calls, "unresolved": unresolved, "dependencies": dependencies,
            "registrations": registrations, "entries": entries, "left_out": left_out}


def _body_range(reader, body):
    """Token range (first, stop) holding the statements of a member body: inside the braces, or the arrow expression."""
    return (body[0] + 1, body[1]) if reader.is_op(body[0], "{") else (body[0], body[1])


_REGISTRATION = re.compile(r"(?:Try)?Add(Singleton|Scoped|Transient)")
_HOST_HOOKS = (("BackgroundService", {"ExecuteAsync"}, True), ("IHostedService", {"StartAsync", "StopAsync"}, False),
               ("ServiceBase", {"OnStart", "OnStop"}, True), ("Application", {"OnStartup", "OnExit"}, True),
               ("Form", {"OnLoad"}, True))


def _host_hook(project, item):
    """`Base.Method` when the member is a function the framework invokes (a hook of a class deriving from a framework
    base type the project does not declare), None otherwise."""
    member, record = item["member"], item["type"]
    if member["kind"] != "method" or not member["body"] or record["kind"] == "interface":
        return None
    bases = project.framework_bases(record)
    for base, names, needs_override in _HOST_HOOKS:
        derived = base in bases or base == "IHostedService" and "BackgroundService" in bases
        if derived and member["short"] in names and (not needs_override or "override" in member["mods"]):
            return f"{base}.{member['short']}"
    return None


def _read_registrations(project, readers, member_records, diagnostics, left_out, max_edges):
    """DI registrations written in the member bodies and top-level statements of every file: `.AddSingleton`,
    `.AddScoped` and `.AddTransient` (and the `Try` forms) with one or two type arguments. Fills the registry the calls
    consult and returns the facts, cut at max_edges. A registration written with `typeof` or with type arguments the
    reader cannot parse goes to diagnostics."""
    units = [(item["reader"], item["path"], item["context"], *_body_range(item["reader"], item["member"]["body"]))
             for item in member_records if item["member"]["body"]]
    units += [(reader, path, _context(reader, "", (), reader.usings), first, last + 1)
              for path, reader in readers.items() for first, last in reader.top]
    facts = []
    for reader, path, context, start, stop in units:
        for index in range(start, min(stop, len(reader.tokens))):
            token = reader.tokens[index]
            found = _REGISTRATION.fullmatch(token.text) if token.kind == "ident" else None
            if not found or not reader.is_op(index - 1, "."):
                continue
            if reader.is_op(index + 1, "(") and reader.is_word(index + 2, "typeof"):
                diagnostics.append({"path": path, "line": token.line, "reason": f"DI registration {token.text}"
                                    f"(typeof(...)) is not read: its types are not generic arguments."})
                continue
            if not reader.is_op(index + 1, "<"):
                continue
            parsed = reader.generic_arguments(index + 1)
            if parsed is None or len(parsed[0]) > 2 or not reader.is_op(parsed[1], "(") or parsed[1] not in reader.pairs:
                diagnostics.append({"path": path, "line": token.line, "reason":
                                    f"DI registration {token.text}<...> this reader cannot parse: expected one or two "
                                    f"type arguments and a call."})
                continue
            ranges, after = parsed
            written = [reader.type_text(first, last) for first, last in ranges]
            built_by_caller = reader.pairs[after] != after + 1
            implementation = written[-1] if len(written) == 2 or not built_by_caller else None
            _register(project, context, written[0], implementation)
            fact = {"interface": written[0], "implementation": implementation, "lifetime": found.group(1).lower(),
                    "path": path, "line": token.line}
            if len(facts) < max_edges:
                facts.append(fact)
            else:
                left_out["edges"] += 1
    return facts


def _register(project, context, interface, implementation):
    """Records `implementation` (None when a factory or instance builds it) under the identity of `interface`."""
    key = project.type_key(context, interface)
    if key is None:
        return
    if implementation is None:
        project.registry[key].append((None, None))
        return
    project.registry[key].append((project.type_key(context, implementation), project.resolve(context, implementation)))


def _scan_scope(project, reader, path, context, owner, symbol_item, member, locals_found, ranges, params, make_symbol,
                calls, unresolved, entries, left_out, max_edges):
    """Scans a body and then each local function declared in it, a local function seeing the variables of its parent."""
    typed = {name: text for text, name in params if text}
    typed_owner = dict(typed)
    local_items = {}
    for local in locals_found:
        created = make_symbol(path, f"{member['name']}.{local['short']}", "function", local["start"], local["end"])
        if created:
            local_items[local["short"]] = {"symbol": created, "params": local["params"]}
    skipped = [(local["first"], local["body"][1] if local["body"] else local["first"]) for local in locals_found]
    scans = [(symbol_item, start, stop, skipped, typed_owner) for start, stop in ranges]
    for local in locals_found:
        item = local_items.get(local["short"])
        if item and local["body"]:
            inner = [(s, e) for s, e in skipped if local["first"] < s and e <= local["body"][1]]
            scans.append((item["symbol"], local["body"][0], local["body"][1],
                          inner, {**typed_owner, **{n: t for t, n, _o, _s in local["params"] if t}}))
    local_targets = {name: item for name, item in local_items.items()}
    for source_symbol, start, stop, inner, scope_types in scans:
        scan = _Scan(project, reader, path, context, owner, source_symbol["id"], scope_types, local_targets)
        found = scan.run(start, stop, inner)
        arms = _dispatches(reader, start, stop, found, inner)
        for call in found:
            target = call["target"]
            if target is None:
                if len(unresolved) < 1000:
                    unresolved.append({"path": path, "line": call["line"], "expression": call["expression"],
                                       "reason": _UNRESOLVED})
                continue
            target_symbol = target.get("symbol")
            if target_symbol is None:
                continue
            if len(calls) < max_edges:
                calls.append({"source": source_symbol["id"], "target": target_symbol["id"], "line": call["line"],
                              "kind": call["kind"], "resolution": "static"})
            else:
                left_out["edges"] += 1
        for label, line, first, last in arms:
            reached = []
            for call in found:
                if first <= call["idx"] < last and call["target"] and call["target"].get("symbol") \
                        and call["kind"] in ("call", "registration") \
                        and call["target"]["symbol"]["id"] not in reached:
                    reached.append(call["target"]["symbol"]["id"])
            entries.append({"source": source_symbol["id"], "label": label, "line": line, "targets": reached,
                            "kind": "dispatch", "path": path})


def _dependencies(project, readers):
    """Import edges: a file to each file that declares a type or extension method it names from a visible namespace; a
    `using` of a namespace no project file declares is external."""
    declared = {record["ns"] for record in project.types.values()}
    by_space = defaultdict(set)
    for key, record in project.types.items():
        by_space[record["ns"]].add(key)
    extension_files = defaultdict(set)
    for name, items in project.extensions.items():
        for item in items:
            extension_files[name].add((item["path"], item["type"]["ns"]))
    found, seen = [], set()
    for path, reader in readers.items():
        spaces_of = {}
        for entry in reader.types:
            spaces_of.setdefault(entry["ns"], _context(reader, entry["ns"], entry["chain"], reader.usings))
        if not spaces_of:
            spaces_of[""] = _context(reader, "", (), reader.usings)
        visible = set().union(*(c["spaces"] for c in spaces_of.values()))
        first_line = {}
        for token in reader.tokens:
            if token.kind == "ident":
                first_line.setdefault(token.text.lstrip("@"), token.line)
        for name, line in first_line.items():
            for key in project.by_short.get(name, ()):
                record = project.types[key]
                if record["ns"] in visible:
                    for target in sorted(project.type_files[key]):
                        edge = (path, target, record["ns"])
                        if target != path and edge not in seen:
                            seen.add(edge)
                            found.append({"source": path, "target": target, "specifier": record["ns"] or "<global>",
                                          "line": line, "kind": "import", "resolution": "resolved"})
            for target, space in extension_files.get(name, ()):
                edge = (path, target, space)
                if space in visible and target != path and edge not in seen:
                    seen.add(edge)
                    found.append({"source": path, "target": target, "specifier": space or "<global>", "line": line,
                                  "kind": "import", "resolution": "resolved"})
        for using in reader.usings:
            if not using["static"] and not using["alias"] and using["spec"] not in declared:
                found.append({"source": path, "target": None, "specifier": using["spec"], "line": using["line"],
                              "kind": "import", "resolution": "external"})
    return found
