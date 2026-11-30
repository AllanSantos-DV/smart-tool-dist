"""Gosu files read without the Gosu compiler: classes, interfaces, enums, enhancements, programs and templates, their
functions, constructors and properties, `uses` statements and the static calls between them.

A lexer following the lexical structure of Gosu (line and block comments, double- and single-quoted strings with
`${...}` interpolation holes lexed as code) feeds a declaration reader built on bracket matching, following the grammar
published at https://gosu-lang.github.io/grammar.html: a header (`package`, `uses`), modifiers and annotations, then
`class`, `interface`, `structure`, `enum` or `enhancement` with `function`, `construct`, `property get|set` and `var`
members (`var _x : T as Name` also declares the property `Name`). A `.gsp` program is one symbol holding its top-level
statements beside its functions; a `.gst` template is one symbol over its `<% %>`, `<%= %>` and `${ }` code, typed by
its `<%@ params(...) %>` directive.

A type is identified by its package and name, as Gosu resolves a simple name: nested types of the enclosing types, then
an explicit `uses`, the same package, a `uses pkg.*` wildcard, and last the name read as fully qualified. A call is
resolved only when its target is certain: a function of the enclosing type, its supertypes or outer types, a static
`Type.fn(...)`, a method or property reached through a receiver whose type is written in the code (`x : T`,
`var x = new T()`, a declared result type, a field, a lambda parameter with a type), a constructor, or an enhancement
method of the receiver type. Overloads are told apart by argument count and stay unresolved when that does not decide.
Calls through untyped lambda parameters, generic receivers and Java library types stay unresolved.

A file depends on the files that declare a type it names, through `uses`, its package or a qualified name, so a `uses`
that nothing names links nothing. An enhancement applies without a `uses`, so a call resolved to an enhancement method
links the file that calls it to the enhancement file."""
import bisect
import posixpath
import re
from collections import defaultdict, namedtuple

import code_graph_go

EXTENSIONS = (".gs", ".gsx", ".gst", ".gsp")
_Token = namedtuple("_Token", "kind text start end line end_line")
_IDENT = re.compile(r"[^\W\d]\w*")
_NUMBER = re.compile(r"\d+(?:\.\d+)?[A-Za-z_]*")
_OPERATOR = re.compile(r"->|\?\.|\?:|==|!=|<=|>=|\+=|-=|\*=|/=|\S")
_TEMPLATE_OPENER = re.compile(r"<%|\$\{")
_MODIFIERS = {"public", "private", "protected", "internal", "static", "final", "abstract", "override", "transient",
              "reified"}
_TYPE_WORDS = {"class": "class", "interface": "interface", "structure": "interface", "annotation": "interface",
               "enum": "enum", "enhancement": "enhancement"}
_MEMBER_WORDS = _MODIFIERS | set(_TYPE_WORDS) | {"function", "var", "construct", "property", "delegate", "uses", "@"}
_KEYWORDS = {"and", "or", "not", "if", "else", "while", "do", "for", "in", "index", "iterator", "return", "throw",
             "try", "catch", "finally", "switch", "case", "default", "break", "continue", "var", "function",
             "property", "construct", "class", "interface", "structure", "enum", "enhancement", "extends",
             "implements", "uses", "package", "null", "true", "false", "as", "typeis", "typeas", "typeof",
             "statictypeof", "using", "assert", "eval", "static", "final", "abstract", "override", "public",
             "private", "protected", "internal", "transient", "readonly", "delegate", "represents", "void",
             "outer", "block", "print"}
_UNRESOLVED = "External, dynamic or unresolved target in this snapshot."
_ASSIGNMENTS = {"=", "+=", "-=", "*=", "/="}
_MAX_DEPTH = 12
_MAX_NAMED_CHAIN = 16


def _string_end(text, begin, stop):
    """(end offset, interpolation holes) of the string literal opened at begin; a hole is (start, end) of the code
    between the braces of `${ }`. An unterminated literal ends at its line."""
    quote, holes, index = text[begin], [], begin + 1
    while index < stop:
        char = text[index]
        if char == "\\":
            index += 2
        elif char == quote:
            return index + 1, holes
        elif char == "\n":
            return index, holes
        elif char == "$" and text.startswith("{", index + 1):
            depth, cursor = 1, index + 2
            while cursor < stop and depth:
                if text[cursor] in "\"'":
                    cursor = _string_end(text, cursor, stop)[0]
                    continue
                depth += (text[cursor] == "{") - (text[cursor] == "}")
                cursor += 1
            holes.append((index + 2, cursor - 1 if depth == 0 else cursor))
            index = cursor
        else:
            index += 1
    return stop, holes


def _lex_range(text, start, stop, tokens, comments, newlines):
    """Appends the code tokens and the comments of text[start:stop] (absolute offsets) to the two lists."""
    def add(kind, begin, end, target=tokens, value=None):
        target.append(_Token(kind, text[begin:end] if value is None else value, begin, end,
                             bisect.bisect_left(newlines, begin) + 1, bisect.bisect_left(newlines, max(end - 1, begin)) + 1))

    index = start
    while index < stop:
        char = text[index]
        if char.isspace():
            index += 1
        elif text.startswith("//", index):
            end = text.find("\n", index, stop)
            end = stop if end < 0 else end
            add("comment", index, end, comments)
            index = end
        elif text.startswith("/*", index):
            end = text.find("*/", index + 2, stop)
            end = stop if end < 0 else end + 2
            add("comment", index, end, comments)
            index = end
        elif char in "\"'":
            end, holes = _string_end(text, index, stop)
            add("string", index, end)
            for hole_start, hole_end in holes:
                _lex_range(text, hole_start, hole_end, tokens, comments, newlines)
            index = end
        else:
            match = _IDENT.match(text, index)
            kind = "ident"
            if not match:
                match, kind = _NUMBER.match(text, index), "number"
            if not match:
                match, kind = _OPERATOR.match(text, index), "op"
            add(kind, index, match.end(), value="." if match.group() == "?." else None)
            index = match.end()


def _lex(text, start=0, stop=None):
    tokens, comments = [], []
    _lex_range(text, start, len(text) if stop is None else stop, tokens, comments,
               [match.start() for match in re.finditer("\n", text)])
    return tokens


_pairs = code_graph_go._pairs


def _template_spans(text):
    """[(kind, begin, end)] of the code regions of a template: `directive` for `<%@ ... %>`, `scriptlet` for
    `<% ... %>` and `<%= ... %>`, `hole` for `${ ... }`. An opener without a closer ends that closer for the rest of
    the text, so the text is scanned once."""
    spans, position, open_closers = [], 0, {"%>", "}"}
    match = _TEMPLATE_OPENER.search(text, position)
    while match and open_closers:
        start = match.start()
        if match.group() == "${":
            kind, begin, closer = "hole", start + 2, "}"
        elif text.startswith("<%@", start):
            kind, begin, closer = "directive", start + 3, "%>"
        else:
            kind, begin, closer = "scriptlet", start + 2 + (text[start + 2:start + 3] in ("=", "-")), "%>"
        end = text.find(closer, begin) if closer in open_closers else -1
        if end < 0:
            open_closers.discard(closer)
            position = start + 1
        else:
            spans.append((kind, begin, end))
            position = end + len(closer)
        match = _TEMPLATE_OPENER.search(text, position)
    return spans


def _template_code(text):
    """The code of a template with every other character blanked (line breaks kept, so offsets and lines stay), and
    the span of each `<%@ ... %>` directive."""
    code, directives = [" " if char != "\n" else char for char in text], []
    for kind, begin, end in _template_spans(text):
        if kind == "directive":
            directives.append((begin, end))
        else:
            code[begin:end] = text[begin:end]
    return "".join(code), directives


class _Reader:
    """Declarations of one Gosu file: types with their members, `uses`, and the statement ranges outside declarations."""

    def __init__(self, path, text):
        self.path, self.text = path, text
        self.package, self.uses, self.types, self.statements = "", [], [], []
        self.file_record, self.extra, self._arrows = None, [], None
        suffix = posixpath.splitext(path)[1].lower()
        stem = posixpath.splitext(posixpath.basename(path))[0]
        if suffix == ".gst":
            self._template(stem)
        else:
            self.tokens = _lex(text)
            self.pairs = _pairs(self.tokens)
            index = self._header(0)
            if suffix == ".gsp":
                self.file_record = self._record("program", stem, None, 1, text.count("\n") + 1, None)
                self.scan(index, len(self.tokens), self.file_record)
            else:
                self.scan(index, len(self.tokens), None)

    def _template(self, stem):
        code, directives = _template_code(self.text)
        self.tokens = _lex(code)
        self.pairs = _pairs(self.tokens)
        self.file_record = self._record("template", stem, None, 1, self.text.count("\n") + 1, None)
        self.statements.append((0, len(self.tokens)))
        for begin, end in directives:
            tokens = _lex(self.text, begin, end)
            self.extra.extend(tokens)
            pairs = _pairs(tokens)
            saved = self.tokens, self.pairs
            self.tokens, self.pairs = tokens, pairs
            self._header(0, template=True)
            for index, token in enumerate(tokens):
                if token.text == "params" and index + 1 < len(tokens) and tokens[index + 1].text == "(":
                    self.file_record["params"] = self.parameters(index + 1)
                elif token.text == "extends" and index + 1 < len(tokens):
                    self.file_record["supers"].append(self.type_ref(index + 1, len(tokens))[0])
            self.tokens, self.pairs = saved

    def arrow_positions(self):
        """Sorted token indexes of every `->` of the file, computed once."""
        if self._arrows is None:
            self._arrows = [index for index, token in enumerate(self.tokens) if token.text == "->"]
        return self._arrows

    def _record(self, kind, name, owner, line, end, body):
        dotted = f"{owner['name']}.{name}" if owner else name
        fqn = f"{owner['fqn']}.{name}" if owner else f"{self.package}.{name}" if self.package else name
        return {"kind": kind, "name": dotted, "short": name, "fqn": fqn, "path": self.path, "line": line, "end": end,
                "body": body, "owner": owner, "methods": defaultdict(list), "props": {}, "fields": {}, "supers": [],
                "enhanced": None, "inits": [], "params": [], "key": f"{self.path}::{dotted}", "symbol": None}

    def qualified(self, index):
        """(dotted name, wildcard, next index) of the ident chain at index, `.*` included."""
        tokens, parts, wildcard = self.tokens, [], False
        while index < len(tokens) and tokens[index].kind == "ident":
            parts.append(tokens[index].text)
            if index + 2 < len(tokens) and tokens[index + 1].text == "." and tokens[index + 2].text == "*":
                wildcard, index = True, index + 2
            index += 1
            if not (index + 1 < len(tokens) and tokens[index].text == "." and tokens[index + 1].kind == "ident"):
                break
            index += 1
        return ".".join(parts), wildcard, index

    def _header(self, index, template=False):
        tokens = self.tokens
        while index < len(tokens):
            word = tokens[index].text
            if word == "package" and not template:
                self.package, _wild, index = self.qualified(index + 1)
            elif word == "uses":
                line = tokens[index].line
                name, wildcard, index = self.qualified(index + 1)
                member = None
                if index + 1 < len(tokens) and tokens[index].text == "#":
                    member = tokens[index + 1].text
                    index += 2
                if name:
                    self.uses.append({"name": name, "wildcard": wildcard, "member": member, "line": line})
            elif word == ";":
                index += 1
            else:
                break
        return index

    def type_ref(self, index, stop):
        """(dotted type name or None, next index) of the type literal at index; generic arguments are dropped, and
        arrays and blocks have no name."""
        tokens = self.tokens
        if index >= stop or tokens[index].kind != "ident":
            return None, index
        if tokens[index].text == "block" and index + 1 < stop and tokens[index + 1].text == "(":
            index = self.pairs.get(index + 1, index + 1) + 1
            if index < stop and tokens[index].text == ":":
                index = self.type_ref(index + 1, stop)[1]
            return None, index
        parts, index = [tokens[index].text], index + 1
        while index + 1 < stop and tokens[index].text == "." and tokens[index + 1].kind == "ident":
            parts.append(tokens[index + 1].text)
            index += 2
        if index < stop and tokens[index].text == "<":
            depth = 0
            while index < stop:
                depth += (tokens[index].text == "<") - (tokens[index].text == ">")
                index += 1
                if depth <= 0:
                    break
        array = False
        while index + 1 < stop and tokens[index].text == "[" and tokens[index + 1].text == "]":
            array, index = True, index + 2
        return (None if array else ".".join(parts)), index

    def parameters(self, open_index, stop=None):
        """[(name, type name or None, has default)] of the parameter list opened at open_index, or, with stop, of the
        tokens up to stop (a lambda's parameters)."""
        tokens = self.tokens
        close = stop if stop is not None else self.pairs.get(open_index, len(tokens))
        index, found = open_index + 1 if stop is None else open_index, []
        while index < close:
            while index < close and (tokens[index].text == "final" or tokens[index].text == "@"):
                index = self.skip_annotation(index, close) if tokens[index].text == "@" else index + 1
            if index >= close or tokens[index].kind != "ident":
                index += 1
                continue
            name, reference, default = tokens[index].text, None, False
            index += 1
            if index < close and tokens[index].text == ":":
                reference, index = self.type_ref(index + 1, close)
            if index < close and tokens[index].text == "=":
                default = True
            found.append((name, reference, default))
            while index < close and tokens[index].text != ",":
                index = self.pairs[index] + 1 if index in self.pairs else index + 1
            index += 1
        return found

    def skip_annotation(self, index, stop):
        """Index after the annotation at index: `@Name`, a dotted name and optional arguments."""
        tokens = self.tokens
        index += 1
        while index < stop and tokens[index].kind == "ident":
            index += 1
            if index + 1 < stop and tokens[index].text == "." and tokens[index + 1].kind == "ident":
                index += 1
        if index < stop and tokens[index].text == "(" and index in self.pairs:
            index = self.pairs[index] + 1
        return index

    def statement_end(self, start, stop):
        """Index where the expression starting at start ends: the first token of a later line that starts a member."""
        tokens, index = self.tokens, start
        while index < stop:
            if index in self.pairs and tokens[index].text in ("(", "[", "{"):
                index = self.pairs[index] + 1
                continue
            if index > start and tokens[index].line > tokens[index - 1].end_line and tokens[index].text in _MEMBER_WORDS:
                break
            index += 1
        return min(index, stop)

    def scan(self, start, stop, owner):
        """Reads the members between start and stop; tokens that declare nothing are statements of a program or a
        skipped construct."""
        tokens, index = self.tokens, start
        if owner and owner["kind"] == "enum":
            index = self._enum_constants(start, stop, owner)
        while index < stop:
            if tokens[index].text == ";":
                index += 1
                continue
            cursor, modifiers = index, set()
            while cursor < stop and (tokens[cursor].text == "@" or tokens[cursor].text in _MODIFIERS):
                if tokens[cursor].text == "@":
                    cursor = self.skip_annotation(cursor, stop)
                else:
                    modifiers.add(tokens[cursor].text)
                    cursor += 1
            word = tokens[cursor].text if cursor < stop else ""
            following = tokens[cursor + 1] if cursor + 1 < stop else None
            if word in _TYPE_WORDS and following and following.kind == "ident":
                index = self._type(index, cursor, stop, owner, modifiers)
            elif word == "function" and following and following.kind == "ident" and owner:
                index = self._function(index, cursor, stop, owner, modifiers)
            elif word == "construct" and following and following.text == "(" and owner:
                index = self._function(index, cursor, stop, owner, modifiers)
            elif word == "property" and following and following.text in ("get", "set") and owner:
                index = self._property(index, cursor, stop, owner, modifiers)
            elif word == "var" and following and following.kind == "ident" and owner and owner["kind"] not in (
                    "program", "template"):
                index = self._field(index, cursor, stop, owner, modifiers)
            elif word == "delegate" and owner:
                index = self.statement_end(cursor + 1, stop)
            else:
                end = self.pairs[index] if index in self.pairs and tokens[index].text in ("(", "[", "{") else index
                if owner and owner["kind"] == "program":
                    if self.statements and self.statements[-1][1] == index:
                        self.statements[-1] = (self.statements[-1][0], end + 1)
                    else:
                        self.statements.append((index, end + 1))
                index = end + 1

    def _enum_constants(self, start, stop, owner):
        """Declares the constants of an enum as fields of its own type and returns the index of its first member."""
        tokens, index, expect_name = self.tokens, start, True
        while index < stop:
            word = tokens[index].text
            if word == ";":
                return index + 1
            if word in _MEMBER_WORDS:
                return index
            if expect_name and tokens[index].kind == "ident":
                owner["fields"][word] = {"ref": owner["name"], "init": None}
            expect_name = word == ","
            index = self.pairs[index] + 1 if index in self.pairs and word in ("(", "[", "{") else index + 1
        return stop

    def _type(self, first, keyword, stop, owner, modifiers):
        tokens, kind = self.tokens, _TYPE_WORDS[self.tokens[keyword].text]
        name = tokens[keyword + 1].text
        record = self._record(kind, name, owner if owner and owner["kind"] not in ("program", "template") else None,
                              tokens[first].line, tokens[keyword + 1].end_line, None)
        index = keyword + 2
        if index < stop and tokens[index].text == "<":
            depth = 0
            while index < stop:
                depth += (tokens[index].text == "<") - (tokens[index].text == ">")
                index += 1
                if depth <= 0:
                    break
        while index < stop and tokens[index].text != "{":
            word = tokens[index].text
            if word == ":" and kind == "enhancement":
                record["enhanced"], index = self.type_ref(index + 1, stop)
            elif word in ("extends", "implements"):
                index += 1
                while True:
                    reference, index = self.type_ref(index, stop)
                    if reference:
                        record["supers"].append(reference)
                    if index < stop and tokens[index].text == ",":
                        index += 1
                        continue
                    break
            else:
                index = self.pairs[index] + 1 if index in self.pairs and word in ("(", "[") else index + 1
        self.types.append(record)
        if index >= stop:
            return stop
        close = self.pairs.get(index, stop)
        record["body"], record["end"] = (index, close), tokens[min(close, len(tokens) - 1)].end_line
        self.scan(index + 1, close, record)
        return close + 1

    def _body(self, index, stop):
        """((open, close) of the body at index or None, index after the declaration)."""
        if index < stop and self.tokens[index].text == "{":
            close = self.pairs.get(index, stop - 1)
            return (index, close), close + 1
        return None, index

    def _member(self, kind, name, first, owner, modifiers, params, result, body, end_index, accessor=None):
        tokens = self.tokens
        defaults = sum(1 for _name, _ref, default in params if default)
        member = {"kind": kind, "name": f"{owner['name']}.{name}" if owner["kind"] not in ("program", "template")
                  else name, "short": name, "path": self.path, "owner": owner, "line": tokens[first].line,
                  "end": tokens[min(end_index, len(tokens) - 1)].end_line, "body": body, "params": params,
                  "min": len(params) - defaults, "max": len(params), "result": result, "accessor": accessor,
                  "static": "static" in modifiers, "symbol": None}
        return member

    def _function(self, first, keyword, stop, owner, modifiers):
        tokens = self.tokens
        constructor = tokens[keyword].text == "construct"
        name = "construct" if constructor else tokens[keyword + 1].text
        index = keyword + 1 if constructor else keyword + 2
        if index < stop and tokens[index].text == "<":
            depth = 0
            while index < stop:
                depth += (tokens[index].text == "<") - (tokens[index].text == ">")
                index += 1
                if depth <= 0:
                    break
        if index >= stop or tokens[index].text != "(":
            return max(index, first + 1)
        params = self.parameters(index)
        index = self.pairs.get(index, stop - 1) + 1
        result = None
        if index < stop and tokens[index].text == ":":
            result, index = self.type_ref(index + 1, stop)
        body, after = self._body(index, stop)
        member = self._member("function" if owner["kind"] == "program" else "method", name, first, owner, modifiers,
                              params, result, body, (after if body else index) - 1)
        owner["methods"][name].append(member)
        return after if body else index

    def _property(self, first, keyword, stop, owner, modifiers):
        tokens = self.tokens
        accessor, name = tokens[keyword + 1].text, tokens[keyword + 2].text if keyword + 2 < stop else None
        index = keyword + 3
        if not name or index >= stop or tokens[index].text != "(":
            return max(index, first + 1)
        params = self.parameters(index)
        index = self.pairs.get(index, stop - 1) + 1
        result = None
        if index < stop and tokens[index].text == ":":
            result, index = self.type_ref(index + 1, stop)
        if accessor == "set" and params:
            result = params[0][1]
        body, after = self._body(index, stop)
        member = self._member("property", name, first, owner, modifiers, params, result, body,
                              (after if body else index) - 1, accessor)
        entry = owner["props"].setdefault(name, {"get": None, "set": None, "ref": None, "init": None})
        entry[accessor] = member
        entry["ref"] = entry["ref"] or result
        return after if body else index

    def _field(self, first, keyword, stop, owner, modifiers):
        tokens = self.tokens
        name = tokens[keyword + 1].text
        index, reference = keyword + 2, None
        if index < stop and tokens[index].text == ":":
            reference, index = self.type_ref(index + 1, stop)
        exposed, readonly = None, False
        if index + 1 < stop and tokens[index].text == "as":
            index += 1
            if tokens[index].text == "readonly":
                readonly, index = True, index + 1
            exposed = tokens[index].text if index < stop and tokens[index].kind == "ident" else None
            index += 1
        init = None
        if index < stop and tokens[index].text == "=":
            end = self.statement_end(index + 1, stop)
            init, index = (index + 1, end), end
            owner["inits"].append(init)
        field = {"ref": reference, "init": init}
        owner["fields"][name] = field
        if exposed:
            member = self._member("property", exposed, first, owner, modifiers, [], reference, None, index - 1, "get")
            entry = {"get": member, "set": None if readonly else member, "ref": reference, "init": init}
            owner["props"][exposed] = entry
        return max(index, keyword + 2)


def _split_args(tokens, pairs, open_index):
    """Number of arguments of the call opened at open_index."""
    close = pairs.get(open_index, open_index)
    if close == open_index + 1:
        return 0
    count, index = 1, open_index + 1
    while index < close:
        if index in pairs and tokens[index].text in ("(", "[", "{"):
            index = pairs[index]
        elif tokens[index].text == ",":
            count += 1
        index += 1
    return count


class _Project:
    """Types, visibility and member lookup across the Gosu files of a snapshot."""

    def __init__(self, readers):
        self.readers = readers
        self.types = {}
        for path in sorted(readers):
            for record in readers[path].types:
                self.types.setdefault(record["fqn"], record)
        self.by_package = defaultdict(set)
        for record in self.types.values():
            self.by_package[record["fqn"].rpartition(".")[0]].add(record["short"])
        self.enhancements = defaultdict(list)
        for record in self.types.values():
            if record["kind"] == "enhancement" and record["enhanced"]:
                target = self.resolve(record["path"], record["enhanced"], record)
                if target:
                    self.enhancements[target["key"]].append(record)
        self._field_types = {}

    def resolve(self, path, name, scope=None):
        """The project type that `name` (simple or dotted) denotes in the file `path`, or None."""
        if not name:
            return None
        reader = self.readers[path]
        first, _dot, rest = name.partition(".")
        found = None
        walker = scope
        while walker is not None and found is None:
            found = self.types.get(f"{walker['fqn']}.{first}")
            walker = walker["owner"]
        if found is None:
            explicit = next((u for u in reader.uses if not u["wildcard"] and u["name"].rpartition(".")[2] == first
                             and not u["member"]), None)
            if explicit:
                found = self.types.get(explicit["name"])
        if found is None and reader.package:
            found = self.types.get(f"{reader.package}.{first}")
        if found is None and not reader.package:
            found = self.types.get(first)
        if found is None:
            for use in reader.uses:
                if use["wildcard"]:
                    found = self.types.get(f"{use['name']}.{first}")
                    if found:
                        break
        if found is None and "." in name and name in self.types:
            return self.types[name]
        while found is not None and rest:
            part, _dot, rest = rest.partition(".")
            found = self.types.get(f"{found['fqn']}.{part}")
        return found

    def lineage(self, record):
        """The type and its supertypes, nearest first."""
        seen, queue = [], [record]
        while queue and len(seen) < _MAX_DEPTH:
            current = queue.pop(0)
            if any(current is other for other in seen):
                continue
            seen.append(current)
            for reference in current["supers"]:
                parent = self.resolve(current["path"], reference, current)
                if parent:
                    queue.append(parent)
        return seen

    def _lookup(self, record, name, table):
        chain = self.lineage(record)
        for item in chain:
            if name in item[table]:
                return item[table][name], item, None
        for item in chain:
            for enhancement in self.enhancements.get(item["key"], ()):
                if name in enhancement[table]:
                    return enhancement[table][name], enhancement, enhancement
        return None, None, None

    def method(self, record, name, argc):
        """(method, enhancement or None) of `name` in the type: the only candidate, or the only one taking argc
        arguments; (None, None) when missing or ambiguous."""
        found, _owner, via = self._lookup(record, name, "methods") if record else (None, None, None)
        if not found:
            return None, None
        if len(found) == 1:
            return found[0], via
        fitting = [m for m in found if m["min"] <= argc <= m["max"]]
        return (fitting[0], via) if len(fitting) == 1 else (None, None)

    def constructor(self, record, argc):
        found = record["methods"].get("construct", [])
        if len(found) == 1:
            return found[0]
        fitting = [m for m in found if m["min"] <= argc <= m["max"]]
        return fitting[0] if len(fitting) == 1 else None

    def property(self, record, name):
        entry, owner, via = self._lookup(record, name, "props") if record else (None, None, None)
        return entry, owner, via

    def field(self, record, name):
        entry, owner, _via = self._lookup(record, name, "fields") if record else (None, None, None)
        return entry, owner

    def member_type(self, member):
        if member["result"]:
            return self.resolve(member["path"], member["result"], member["owner"])
        return None

    def declared_type(self, entry, owner, evaluate):
        """Type of a field or property entry: its written type, else the type of its initializer expression."""
        if entry.get("ref"):
            return self.resolve(owner["path"], entry["ref"], owner)
        key = (owner["key"], id(entry))
        if entry.get("init") and key not in self._field_types:
            self._field_types[key] = None
            self._field_types[key] = evaluate(owner, entry["init"])
        return self._field_types.get(key)


class _Body:
    """Calls made by the code of one symbol: a body, the statements of a program or the initializers of a type."""

    def __init__(self, project, reader, owner, ranges, params):
        self.project, self.reader, self.owner = project, reader, owner
        self.tokens, self.pairs = reader.tokens, reader.pairs
        self.arrows = reader.arrow_positions()
        self.ranges = ranges
        self.scope = [owner]
        enhanced = project.resolve(owner["path"], owner["enhanced"], owner) if owner["enhanced"] else None
        if owner["kind"] == "enhancement" and enhanced:
            self.scope = [enhanced, owner]
        self.scope.extend(o for o in self._outers(owner))
        self.typed = {}
        for name, reference, _default in params:
            self.typed[name] = project.resolve(owner["path"], reference, owner) if reference else None
        self.found, self.consumed = [], set()

    @staticmethod
    def _outers(owner):
        walker = owner["owner"]
        while walker is not None:
            yield walker
            walker = walker["owner"]

    def run(self):
        for start, stop in self.ranges:
            self._walk(start, stop)
        return self.found

    def _ref_type(self, reference):
        return self.project.resolve(self.owner["path"], reference, self.owner) if reference else None

    def _declare(self, name, record):
        self.typed[name] = record

    def _walk(self, start, stop):
        tokens, pairs = self.tokens, self.pairs
        index = start
        while index < stop:
            token = tokens[index]
            text = token.text
            nxt = tokens[index + 1] if index + 1 < len(tokens) else None
            if text == "var" and nxt is not None and nxt.kind == "ident":
                self._var(index, stop)
                index += 2
                continue
            if text == "for" and nxt is not None and nxt.text == "(":
                self._for(index + 1)
            elif text == "catch" and nxt is not None and nxt.text == "(":
                for name, reference, _d in self.reader.parameters(index + 1):
                    self._declare(name, self._ref_type(reference))
            elif text == "\\":
                found = bisect.bisect_left(self.arrows, index + 1)
                arrow = self.arrows[found] if found < len(self.arrows) and self.arrows[found] < stop else None
                if arrow is not None:
                    for name, reference, _d in self.reader.parameters(index + 1, arrow):
                        self._declare(name, self._ref_type(reference))
                    index = arrow + 1
                    continue
            elif index not in self.consumed and self._is_head(index):
                self._evaluate(index, stop, True)
            elif index not in self.consumed and token.kind == "ident" and nxt is not None and nxt.text == "(" \
                    and index > 0 and tokens[index - 1].text == "." and text not in _KEYWORDS:
                self.found.append({"target": None, "expression": f"….{text}", "line": token.line, "via": None})
            index += 1

    def _is_head(self, index):
        token = self.tokens[index]
        if token.kind != "ident" or (index > 0 and self.tokens[index - 1].text == "."):
            return False
        return token.text in ("new", "this", "super") or token.text not in _KEYWORDS

    def _var(self, index, stop):
        tokens = self.tokens
        name, cursor, record = tokens[index + 1].text, index + 2, None
        if cursor < stop and tokens[cursor].text == ":":
            reference, cursor = self.reader.type_ref(cursor + 1, stop)
            record = self._ref_type(reference)
        elif cursor + 1 < stop and tokens[cursor].text == "=" and self._is_head(cursor + 1):
            record, end = self._evaluate(cursor + 1, stop, False)
            ends_statement = end >= stop or tokens[end].text in (")", "}", ",", ";") \
                or tokens[end].line > tokens[end - 1].end_line
            record = record if ends_statement else None
        self._declare(name, record)

    def _for(self, open_index):
        tokens, close = self.tokens, self.pairs.get(open_index, open_index)
        index = open_index + 1
        while index < close:
            if tokens[index].kind == "ident" and tokens[index].text not in _KEYWORDS:
                self._declare(tokens[index].text, None)
                if tokens[index + 1].text == ":":
                    reference, _next = self.reader.type_ref(index + 2, close)
                    self._declare(tokens[index].text, self._ref_type(reference))
                break
            index += 1
        for k in range(open_index + 1, close):
            if tokens[k].text in ("index", "iterator") and k + 1 < close and tokens[k + 1].kind == "ident":
                self._declare(tokens[k + 1].text, None)

    def _unqualified_method(self, name, argc):
        for record in self.scope:
            method, via = self.project.method(record, name, argc)
            if method:
                return method, via
        for use in self.reader.uses:
            if use["member"] in (name, "*"):
                record = self.project.resolve(self.owner["path"], use["name"], self.owner)
                method, via = self.project.method(record, name, argc) if record else (None, None)
                if method:
                    return method, via
        return None, None

    def _unqualified_value(self, name):
        """(type, property entry or None, found) of a bare name that is a field or property of the scope."""
        for record in self.scope:
            entry, owner, via = self.project.property(record, name)
            if entry:
                return self.project.declared_type(entry, owner, self._infer), entry, via, True
            field, owner = self.project.field(record, name)
            if field:
                return self.project.declared_type(field, owner, self._infer), None, None, True
        return None, None, None, False

    def _infer(self, owner, init_range):
        body = _Body(self.project, self.reader if owner["path"] == self.owner["path"] else self.project.readers[
            owner["path"]], owner, [], [])
        start, stop = init_range
        if start < stop and body._is_head(start):
            return body._evaluate(start, stop, False)[0]
        return None

    def _emit(self, record, target, expression, line, via=None):
        if record:
            self.found.append({"target": target, "expression": expression, "line": line, "via": via})

    def _evaluate(self, head, stop, record):
        """(type of the chain starting at head, index after it). With record, every call, constructor and property
        reached by the chain is added to the result."""
        tokens, pairs, project = self.tokens, self.pairs, self.project
        token = tokens[head]
        current, index, names = None, head + 1, [token.text]
        if token.text == "new":
            reference, index = self.reader.type_ref(head + 1, stop)
            current = self._ref_type(reference)
            if record:
                self.consumed.update(range(head + 1, index))
            if index < stop and tokens[index].text == "(":
                if current:
                    target = project.constructor(current, _split_args(tokens, pairs, index)) or {"class": current}
                    self._emit(record, target, f"new {reference}", token.line)
                index = pairs.get(index, index) + 1
            names = [f"new {reference}"]
        elif token.text in ("this", "super"):
            current = self.scope[0] if token.text == "this" else (
                next(iter(project.lineage(self.scope[0])[1:2]), None))
        elif index < stop and tokens[index].text == "(" and token.text not in self.typed:
            argc = _split_args(tokens, pairs, index)
            target, via = self._unqualified_method(token.text, argc)
            self._emit(record, target, token.text, token.line, via)
            current = project.member_type(target) if target else None
            index = pairs.get(index, index) + 1
        elif token.text in self.typed:
            current = self.typed[token.text]
            if index < stop and tokens[index].text == "(":
                current, index = None, pairs.get(index, index) + 1
        else:
            value, entry, via, found = self._unqualified_value(token.text)
            if found:
                current = value
                if entry and record:
                    self._property_edge(entry, via, head, token.text, stop)
            else:
                parts, cursor = [token.text], head + 1
                current = project.resolve(self.owner["path"], token.text, self.owner)
                while current is None and len(parts) < _MAX_NAMED_CHAIN and cursor + 1 < stop \
                        and tokens[cursor].text == "." \
                        and tokens[cursor + 1].kind == "ident" and (cursor + 2 >= stop or tokens[cursor + 2].text != "("):
                    parts.append(tokens[cursor + 1].text)
                    cursor += 2
                    current = project.types.get(".".join(parts))
                if current is not None:
                    index, names = cursor, [current["short"]]
        return self._continue(current, index, stop, names, record)

    def _property_edge(self, entry, via, name_index, name, stop):
        following = self.tokens[name_index + 1].text if name_index + 1 < len(self.tokens) else ""
        accessor = entry["set"] if following in _ASSIGNMENTS and entry["set"] else entry["get"] or entry["set"]
        if accessor:
            self.found.append({"target": accessor, "expression": name, "line": self.tokens[name_index].line,
                               "via": via})

    def _continue(self, current, index, stop, names, record):
        tokens, pairs, project = self.tokens, self.pairs, self.project
        while index < stop:
            if tokens[index].text == "[" and index in pairs:
                current, index = None, pairs[index] + 1
                names = ["…"]
                continue
            if not (tokens[index].text == "." and index + 1 < stop and tokens[index + 1].kind == "ident"):
                break
            name_token = tokens[index + 1]
            after = index + 2
            if after < stop and tokens[after].text == "(":
                argc = _split_args(tokens, pairs, after)
                target, via = project.method(current, name_token.text, argc) if current else (None, None)
                expression = ".".join(names + [name_token.text]) if names[0] != "…" else f"….{name_token.text}"
                self._emit(record, target, expression, name_token.line, via)
                if record:
                    self.consumed.add(index + 1)
                current = project.member_type(target) if target else None
                index = pairs.get(after, after) + 1
                names = ["…"]
            else:
                entry, owner, via = project.property(current, name_token.text) if current else (None, None, None)
                if entry:
                    if record:
                        self._property_edge(entry, via, index + 1, name_token.text, stop)
                    current = project.declared_type(entry, owner, self._infer)
                else:
                    field, owner = project.field(current, name_token.text) if current else (None, None)
                    nested = project.types.get(f"{current['fqn']}.{name_token.text}") if current else None
                    current = project.declared_type(field, owner, self._infer) if field else nested
                if names[0] != "…":
                    names.append(name_token.text)
                    if len(names) > _MAX_NAMED_CHAIN:
                        names[:] = ["…"]
                index += 2
        return current, index


def analyze(sources, limits=None):
    """Symbols, resolved calls, file dependencies and unresolved calls of the Gosu files in sources (path -> text).
    limits caps symbols and edges ({'symbols': n, 'edges': n}); 'left_out' counts what the caps dropped."""
    limits = limits or {}
    max_symbols, max_edges = limits.get("symbols", float("inf")), limits.get("edges", float("inf"))
    paths = sorted(path for path in sources if path.lower().endswith(EXTENSIONS))
    if not paths:
        return {"parsed": []}
    readers, diagnostics = {}, []
    for path in paths:
        try:
            readers[path] = _Reader(path, sources[path])
        except Exception as exc:
            diagnostics.append({"path": path, "reason": f"Gosu reader failed ({type(exc).__name__}: {exc})"[:250]})
    project = _Project(readers)
    symbols, left_out = [], {"symbols": 0, "edges": 0}
    seen = set()

    def new_symbol(record_like, kind, name, line, end):
        symbol_id = f"{record_like['path']}::{name}"
        if symbol_id in seen:
            symbol_id = f"{symbol_id}@{line}"
        seen.add(symbol_id)
        if len(symbols) >= max_symbols:
            left_out["symbols"] += 1
            return None
        symbol = {"id": symbol_id, "path": record_like["path"], "name": name, "kind": kind, "language": "gosu",
                  "start_line": line, "end_line": end}
        symbols.append(symbol)
        return symbol

    for path in paths:
        reader = readers.get(path)
        if reader is None:
            continue
        records = ([reader.file_record] if reader.file_record else []) + reader.types
        for record in records:
            record["symbol"] = new_symbol(record, record["kind"], record["name"], record["line"], record["end"])
            for members in record["methods"].values():
                for member in members:
                    member["symbol"] = new_symbol(member, member["kind"], member["name"], member["line"], member["end"])
            for entry in record["props"].values():
                for accessor in {id(m): m for m in (entry["get"], entry["set"]) if m}.values():
                    accessor["symbol"] = new_symbol(accessor, "property", accessor["name"], accessor["line"],
                                                    accessor["end"])
    calls, unresolved, dependencies = [], [], []

    def symbol_of(target):
        if "class" in target:
            return target["class"]["symbol"]
        return target["symbol"]

    def add_calls(path, reader, record, source, ranges, params):
        if source is None:
            return
        body = _Body(project, reader, record, ranges, params)
        for call in body.run():
            target = symbol_of(call["target"]) if call["target"] else None
            if call["target"] is None:
                if len(unresolved) < 1000:
                    unresolved.append({"path": path, "line": call["line"], "expression": call["expression"],
                                       "reason": _UNRESOLVED})
            elif target is None:
                left_out["edges"] += 1
            elif len(calls) < max_edges:
                calls.append({"source": source["id"], "target": target["id"], "line": call["line"], "kind": "call",
                              "resolution": "static"})
                if call.get("via") and call["via"]["path"] != path:
                    dependencies.append({"source": path, "target": call["via"]["path"],
                                         "specifier": call["via"]["fqn"], "line": call["line"],
                                         "kind": "enhancement", "resolution": "resolved"})
            else:
                left_out["edges"] += 1

    for path in paths:
        reader = readers.get(path)
        if reader is None:
            continue
        if reader.file_record:
            record = reader.file_record
            add_calls(path, reader, record, record["symbol"], reader.statements, record["params"])
        for record in reader.types:
            for members in record["methods"].values():
                for member in members:
                    if member["body"]:
                        add_calls(path, reader, record, member["symbol"], [(member["body"][0] + 1, member["body"][1])],
                                  member["params"])
            for entry in record["props"].values():
                for accessor in {id(m): m for m in (entry["get"], entry["set"]) if m}.values():
                    if accessor["body"]:
                        add_calls(path, reader, record, accessor["symbol"],
                                  [(accessor["body"][0] + 1, accessor["body"][1])], accessor["params"])
            if record["inits"]:
                add_calls(path, reader, record, record["symbol"], record["inits"], [])
        for member in (m for ms in (reader.file_record["methods"].values() if reader.file_record else ()) for m in ms):
            if member["body"]:
                add_calls(path, reader, reader.file_record, member["symbol"],
                          [(member["body"][0] + 1, member["body"][1])], member["params"])
    dependencies.extend(_file_dependencies(project, readers))
    return {"symbols": symbols, "calls": calls, "unresolved": unresolved, "dependencies": dependencies,
            "diagnostics": diagnostics, "parsed": [p for p in paths if p in readers], "left_out": left_out}


def _file_dependencies(project, readers):
    """File-level edges: each file to the files declaring a type it names, and its external `uses`."""
    dependencies = []
    for path, reader in readers.items():
        linked = set()
        for use in reader.uses:
            internal = use["name"] in project.by_package if use["wildcard"] else use["name"] in project.types
            if not internal:
                dependencies.append({"source": path, "target": None, "specifier": use["name"], "line": use["line"],
                                     "kind": "import", "resolution": "external"})
        tokens = reader.tokens + reader.extra
        for index, token in enumerate(tokens):
            if token.kind != "ident" or (index and tokens[index - 1].text == ".") or token.text in _KEYWORDS:
                continue
            parts, cursor, record = [token.text], index, project.resolve(path, token.text)
            while record is None and len(parts) < _MAX_NAMED_CHAIN and cursor + 2 < len(tokens) \
                    and tokens[cursor + 1].text == "." \
                    and tokens[cursor + 2].kind == "ident":
                parts.append(tokens[cursor + 2].text)
                cursor += 2
                record = project.types.get(".".join(parts))
            if record is None or record["path"] == path or record["path"] in linked:
                continue
            linked.add(record["path"])
            explicit = any(u["name"].rpartition(".")[2] == parts[0] and not u["wildcard"] for u in reader.uses)
            implicit = len(parts) == 1 and not explicit and record["fqn"].rpartition(".")[0] == reader.package
            dependencies.append({"source": path, "target": record["path"], "specifier": record["fqn"],
                                 "line": token.line, "kind": "package" if implicit else "import",
                                 "resolution": "resolved"})
    return dependencies
