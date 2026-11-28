"""PowerShell scripts and modules read without PowerShell: the functions each file declares, their comment-based help
and the static calls between functions and scripts.

A lexer following the PowerShell language specification (line and block comments, single- and double-quoted strings
with their escapes, `$(...)` subexpressions inside double-quoted strings, here-strings, variables, type literals and
splatting) feeds a reader that finds a command wherever a statement can start: after a line break, `;`, `|`, `&`,
`&&`, `||`, an opening bracket, an assignment or `return`. Words inside strings, comments and here-strings are never
commands. A file whose lexer does not reach the end (an unterminated string, here-string or block comment) is not
parsed and contributes nothing.

A function is visible to a script when the script declares it or dot-sources / imports (`. .\\lib.ps1`,
`Import-Module .\\x.psm1`) a file, directly or through other dot-sourced files, that does; PowerShell matches names
case-insensitively and a call resolves to the first declaration of the name. A script reference
(`& .\\other.ps1`, `. .\\lib.ps1`, `pwsh -File other.ps1`, `Start-Process pwsh -ArgumentList '-File','x.ps1'`) resolves
against the calling script's folder and then by a unique file name in the project; a path built from a variable is left
unresolved."""
import bisect
import posixpath
import re
import textwrap
from collections import defaultdict, namedtuple

_EXTENSIONS = (".ps1", ".psm1")
_UNRESOLVED = "External, dynamic or unresolved target in this snapshot."
_DYNAMIC = "$(expr)"
_FUNCTION_WORDS = {"function", "filter", "workflow"}
_KEYWORDS = {"if", "elseif", "else", "switch", "foreach", "for", "while", "do", "until", "try", "catch", "finally",
             "trap", "return", "break", "continue", "throw", "exit", "param", "begin", "process", "end",
             "dynamicparam", "class", "enum", "using", "data", "default", "parallel", "sequence", "in",
             "configuration", "inlinescript"} | _FUNCTION_WORDS
_ASSIGNMENTS = {"=", "+=", "-=", "*=", "/=", "%=", "??="}
_START_WORDS = _ASSIGNMENTS | {"return", "throw", "in", "."}
_START_OPS = {";", "|", "||", "&&", "&", "(", "$(", "@(", "{"}
_STOPS = {";", "|", "||", "&&", "&", ")", "}", "]"}
_OPENERS = {"(": ")", "$(": ")", "@(": ")", "{": "}", "@{": "}", "[": "]"}
_CLOSERS = {")", "}", "]"}
_SHELLS = {"pwsh", "pwsh.exe", "powershell", "powershell.exe"}
_VALUE_PARAMS = {"-erroraction", "-ea", "-warningaction", "-wa", "-prefix", "-version", "-minimumversion",
                 "-requiredversion", "-maximumversion", "-scope", "-function", "-cmdlet", "-variable", "-alias"}
_TWO_CHAR_OPS = ("&&", "||", "::", ">>")

_WORD = re.compile(r"(?:`.|[^\s;|&(){}'\"`$@,\[\]<>#\ufeff])(?:`.|[^\s;|&(){}'\"`$,\[\]<>\ufeff])*")
_VARIABLE = re.compile(r"\$(?:\{[^}]*\}|\w+(?::\w+)?|[$?^])")
_SPLAT = re.compile(r"@\w+")
_TYPE = re.compile(r"\[[A-Za-z_][\w.+]*(?:\[[^\[\]\n]*\])*\]")
_HERE = re.compile(r"@(['\"])[ \t]*\r?\n")
_CONTINUATION = re.compile(r"`\r?\n")
_ROOT = re.compile(r"(?:\$\{?PSScriptRoot\}?(?!\w)|\$\(\s*\$PSScriptRoot\s*\)"
                   r"|\$\(\s*Split-Path\s+(?:-Parent\s+)?\$(?:PSCommandPath|MyInvocation\.MyCommand\.(?:Path|Definition))"
                   r"\s*\))", re.I)
_SELF_PATH = re.compile(r"PSCommandPath|MyInvocation", re.I)
_FILE_FLAG = re.compile(r"-f(?:i(?:l(?:e)?)?)?$", re.I)
_VERB_NOUN = re.compile(r"^[A-Za-z]+-[A-Za-z][\w.]*$")
_SCOPE_PREFIX = re.compile(r"^(?:global|script|local|private):", re.I)
_SPLIT_WORDS = re.compile(r"\"[^\"]*\"|'[^']*'|\S+")
_PATH_LIKE = re.compile(r"[\\/]|\.ps[dm]?1$", re.I)
_ABSOLUTE = re.compile(r"^(?:/|[A-Za-z]:)")

_Token = namedtuple("_Token", "kind text start end line end_line sub")
_Arg = namedtuple("_Arg", "text bare index end")


class _Unfinished(Exception):
    """The lexer reached the end of the text inside a string, here-string, block comment or subexpression."""


class _Lexer:
    """Splits PowerShell text into code tokens and comments. Token kinds: nl, word, op, variable, splat, type and
    string (quoted, here-string or double-quoted with its subexpression tokens right after it, flagged `sub`)."""

    def __init__(self, text):
        self.text = text
        self.newlines = [match.start() for match in re.finditer("\n", text)]
        self.tokens, self.comments, self.level = [], [], 0

    def token(self, kind, start, end):
        return _Token(kind, self.text[start:end], start, end, bisect.bisect_left(self.newlines, start) + 1,
                      bisect.bisect_left(self.newlines, end - 1) + 1, self.level > 0)

    def emit(self, kind, start, end):
        self.tokens.append(self.token(kind, start, end))
        return end

    def scan(self, pos, region):
        """Lexes from pos to the end of the text, or, for a `$(` inside a string, to its unmatched `)`; returns the
        position after the last character read."""
        text, size, depth = self.text, len(self.text), 0
        while pos < size:
            if region and text[pos] == ")" and depth == 0:
                return self.emit("op", pos, pos + 1)
            before = len(self.tokens)
            pos = self.step(pos)
            if len(self.tokens) == before + 1 and self.tokens[-1].kind == "op":
                depth += (self.tokens[-1].text in ("(", "$(", "@(")) - (self.tokens[-1].text == ")" and depth > 0)
        if region:
            raise _Unfinished
        return pos

    def step(self, pos):
        text, char = self.text, self.text[pos]
        if char == "\n":
            return self.emit("nl", pos, pos + 1)
        if char.isspace() or char == "\ufeff":
            return pos + 1
        continuation = _CONTINUATION.match(text, pos)
        if continuation:
            return continuation.end()
        if char == "#":
            return self.comment(pos, text.find("\n", pos))
        if text.startswith("<#", pos):
            end = text.find("#>", pos + 2)
            if end < 0:
                raise _Unfinished
            return self.comment(pos, end + 2)
        handler = {"'": self.single, '"': self.double, "@": self.at, "$": self.dollar, "[": self.bracket}
        return handler.get(char, self.other)(pos)

    def comment(self, start, end):
        end = len(self.text) if end < 0 else end
        self.comments.append(self.token("comment", start, end))
        return end

    def single(self, start):
        pos = start + 1
        while True:
            quote = self.text.find("'", pos)
            if quote < 0:
                raise _Unfinished
            if self.text.startswith("''", quote):
                pos = quote + 2
                continue
            return self.emit("string", start, quote + 1)

    def double(self, start):
        text, slot, pos = self.text, len(self.tokens), start + 1
        self.tokens.append(None)
        while pos < len(text):
            char = text[pos]
            if char == "`" or (char == '"' and text.startswith('""', pos)):
                pos += 2
            elif char == '"':
                self.tokens[slot] = self.token("string", start, pos + 1)
                return pos + 1
            elif char == "$" and text.startswith("$(", pos):
                self.level += 1
                if self.level > 50:
                    raise _Unfinished
                pos = self.scan(self.emit("op", pos, pos + 2), True)
                self.level -= 1
            else:
                pos += 1
        raise _Unfinished

    def at(self, pos):
        text = self.text
        here = _HERE.match(text, pos)
        if here:
            end = text.find("\n" + here.group(1) + "@", here.end() - 1)
            if end < 0:
                raise _Unfinished
            return self.emit("string", pos, end + 3)
        if text.startswith(("@(", "@{"), pos):
            return self.emit("op", pos, pos + 2)
        splat = _SPLAT.match(text, pos)
        return self.emit("splat", pos, splat.end()) if splat else self.emit("op", pos, pos + 1)

    def dollar(self, pos):
        if self.text.startswith("$(", pos):
            return self.emit("op", pos, pos + 2)
        variable = _VARIABLE.match(self.text, pos)
        return self.emit("variable", pos, variable.end()) if variable else self.emit("op", pos, pos + 1)

    def bracket(self, pos):
        literal = _TYPE.match(self.text, pos)
        previous = self.text[pos - 1] if pos else " "
        if literal and not (previous.isalnum() or previous in "_$)]}\"'"):
            return self.emit("type", pos, literal.end())
        return self.emit("op", pos, pos + 1)

    def other(self, pos):
        if self.text.startswith(_TWO_CHAR_OPS, pos):
            return self.emit("op", pos, pos + 2)
        word = _WORD.match(self.text, pos)
        return self.emit("word", pos, word.end()) if word else self.emit("op", pos, pos + 1)


def _lex(text):
    """Code tokens and comments of one file, or None when the lexer does not finish."""
    lexer = _Lexer(text)
    try:
        lexer.scan(0, False)
    except _Unfinished:
        return None
    return lexer.tokens, lexer.comments


def _pair(tokens):
    """Index of the closing token of each opening bracket, and the index of the opening bracket enclosing each token
    (None at the top level)."""
    pairs, parent, stack = {}, [None] * len(tokens), []
    for index, token in enumerate(tokens):
        parent[index] = stack[-1] if stack else None
        if token.kind != "op":
            continue
        if token.text in _OPENERS:
            stack.append(index)
        elif token.text in _CLOSERS:
            for depth in range(len(stack) - 1, -1, -1):
                if _OPENERS[tokens[stack[depth]].text] == token.text:
                    pairs[stack[depth]] = index
                    del stack[depth:]
                    break
            parent[index] = stack[-1] if stack else None
    return pairs, parent


def _is_attribute(tokens, index):
    """True for a `[` that opens an attribute (`[CmdletBinding()]`) and false for an index (`$a[0]`)."""
    before = tokens[index - 1] if index else None
    if before is None or before.end != tokens[index].start:
        return True
    return not (before.kind in ("variable", "word", "string")
                or (before.kind == "op" and before.text in (")", "]", "}")))


def _in_attribute(tokens, parent, index):
    owner = parent[index]
    while owner is not None:
        text = tokens[owner].text
        if text in ("{", "@{"):
            return False
        if text == "[" and _is_attribute(tokens, owner):
            return True
        owner = parent[owner]
    return False


def _starts_statement(tokens, parent, index):
    """True when the token at index is where a command or statement can begin."""
    if _in_attribute(tokens, parent, index):
        return False
    before = tokens[index - 1] if index else None
    hashtable = parent[index] is not None and tokens[parent[index]].text == "@{"
    if before is None:
        return True
    if before.kind == "nl":
        back = index - 1
        while back >= 0 and tokens[back].kind == "nl":
            back -= 1
        continued = back >= 0 and tokens[back].kind == "op" and tokens[back].text == ","
        return not (continued or hashtable)
    if before.kind == "op":
        return before.text in _START_OPS and not (before.text == ";" and hashtable)
    return before.kind == "word" and before.text.lower() in _START_WORDS


def _parameter_parens(tokens, parent, pairs, starts, owner, begin, stop):
    """(open, close) token indexes of the first `param(...)` directly inside `owner` between begin and stop."""
    for index in range(begin, stop):
        token = tokens[index]
        if parent[index] == owner and token.kind == "word" and token.text.lower() == "param" \
                and (index in starts or tokens[index - 1].text == "]") \
                and index + 1 in pairs and tokens[index + 1].text == "(":
            return index + 1, pairs[index + 1]
    return None


def _functions(tokens, parent, pairs, starts):
    """Every `function`, `filter` and `workflow` declaration with a braced body: name, lines, the indexes of the
    keyword, the body braces and the parameter parentheses (None when the parameters are not inline)."""
    found = []
    for index, token in enumerate(tokens):
        if token.kind != "word" or index not in starts or token.text.lower() not in _FUNCTION_WORDS:
            continue
        name = tokens[index + 1] if index + 1 < len(tokens) else None
        if name is None or name.kind != "word":
            continue
        after, inline = index + 2, None
        if after in pairs and tokens[after].text == "(":
            inline, after = (after, pairs[after]), pairs[after] + 1
        while after < len(tokens) and tokens[after].kind == "nl":
            after += 1
        if after not in pairs or tokens[after].text != "{":
            continue
        close = pairs[after]
        name_text = _SCOPE_PREFIX.sub("", name.text)
        if name_text:
            found.append({"name": name_text, "start": token.line, "end": tokens[close].end_line, "keyword": index,
                          "open": after, "close": close,
                          "parameters": inline or _parameter_parens(tokens, parent, pairs, starts, after,
                                                                    after + 1, close)})
    return found


def _owners(count, functions):
    """Index of the innermost function containing each token (None for the script body)."""
    owners = [None] * count
    for number, function in enumerate(functions):
        for index in range(function["open"] + 1, function["close"]):
            owners[index] = number
    return owners


def _blank_comments(text, comments):
    chars = list(text)
    for comment in comments:
        for index in range(comment.start, comment.end):
            if chars[index] != "\n":
                chars[index] = " "
    return "".join(chars)


def _first_on_line(tokens):
    first = {}
    for token in tokens:
        if token.kind != "nl":
            for line in range(token.line, token.end_line + 1):
                first.setdefault(line, token.start)
    return first


def _parse(text):
    """Tokens, brackets, statement starts, functions and comments of one file, or None when the lexer does not
    finish."""
    lexed = _lex(text)
    if lexed is None:
        return None
    tokens, comments = lexed
    pairs, parent = _pair(tokens)
    starts = {index for index, token in enumerate(tokens)
              if token.kind != "nl" and _starts_statement(tokens, parent, index)}
    functions = _functions(tokens, parent, pairs, starts)
    first = _first_on_line(tokens)
    lead = [c for c in comments if first.get(c.line, float("inf")) > c.start]
    return {"text": text, "tokens": tokens, "pairs": pairs, "parent": parent, "starts": starts,
            "functions": functions, "owners": _owners(len(tokens), functions), "comments": comments,
            "bare": _blank_comments(text, comments),
            "blocks": {c.end_line: c for c in lead if c.text.startswith("<#")},
            "lead_blocks": [c for c in lead if c.text.startswith("<#")],
            "hashes": {c.line: c for c in lead if not c.text.startswith("<#")}}


def _block_text(raw):
    """Text of a `<# ... #>` block: markers and surrounding blank lines removed, the indentation of the body
    removed."""
    lines = raw[2:-2].splitlines()
    if not lines:
        return ""
    head = lines[0].strip()
    body = textwrap.dedent("\n".join(lines[1:]))
    text = body if not head else head + "\n" + body
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


def _doc_above(parsed, line):
    block = parsed["blocks"].get(line - 1)
    if block:
        return _block_text(block.text) or None
    lines, number = [], line - 1
    while number in parsed["hashes"]:
        lines.append(re.sub(r"^#+[ \t]?", "", parsed["hashes"][number].text).rstrip())
        number -= 1
    return "\n".join(reversed(lines)).strip() or None


def _doc_inside(parsed, open_index):
    tokens = parsed["tokens"]
    code = open_index + 1
    while code < len(tokens) and tokens[code].kind == "nl":
        code += 1
    limit = tokens[code].start if code < len(tokens) else float("inf")
    for comment in parsed["comments"]:
        if tokens[open_index].end <= comment.start < limit and comment.text.startswith("<#"):
            return _block_text(comment.text) or None
    return None


def _signature(parsed, name, parens):
    if parens is None:
        return f"{name}()"
    tokens = parsed["tokens"]
    inner = parsed["bare"][tokens[parens[0]].end:tokens[parens[1]].start]
    return f"{name}({' '.join(inner.split())})"


def _body_start(parsed):
    """First line of code outside every function: where the script's own statements begin, or None when it has none."""
    spans = [(function["start"], function["end"]) for function in parsed["functions"]]
    return next((token.line for token in parsed["tokens"]
                 if token.kind != "nl" and not any(a <= token.line <= b for a, b in spans)), None)


def _script_entry(parsed):
    tokens = parsed["tokens"]
    first = next((token for token in tokens if token.kind != "nl"), None)
    limit = first.start if first else float("inf")
    block = next((c for c in parsed["lead_blocks"] if c.start < limit), None)
    if block is None or (first is not None and first.kind == "word" and first.text.lower() in _FUNCTION_WORDS
                         and block.end_line == first.line - 1):
        return None
    parens = _parameter_parens(tokens, parsed["parent"], parsed["pairs"], parsed["starts"], None, 0, len(tokens))
    doc = _block_text(block.text) or None
    start = _body_start(parsed)
    if start is None:
        return None
    return {"name": "<script>", "kind": "script", "start": start, "end": _line_count(parsed["text"]), "doc": doc,
            "docstring": doc, "signature": _signature(parsed, "<script>", parens)}


def _function_entry(parsed, function):
    doc = _doc_above(parsed, function["start"]) or _doc_inside(parsed, function["open"])
    return {"name": function["name"], "kind": "function", "start": function["start"], "end": function["end"],
            "doc": doc, "docstring": doc, "signature": _signature(parsed, function["name"], function["parameters"])}


def _line_count(text):
    return max(1, text.count("\n") + (0 if not text or text.endswith("\n") else 1))


def declarations(text):
    """The functions of one PowerShell file, and the script itself when its top comment-based help block documents it.

    Parameters: text (str) the file content.
    Returns: list of dicts {'name', 'kind' ('function' or 'script'), 'start', 'end', 'doc', 'docstring', 'signature'}
    in source order, the script entry first. `doc` is the help block above the function or first inside its body, or
    the `#` lines right above it (None when there is none); `signature` is `Name(<parameters>)` with the inline
    parameter list or the `param(...)` block collapsed to single spaces; the script entry is named '<script>' and
    spans the whole file. A file the lexer cannot finish (an unterminated string or comment) gives an empty list."""
    parsed = _parse(text)
    if parsed is None:
        return []
    script = _script_entry(parsed)
    return ([script] if script else []) + [_function_entry(parsed, f) for f in parsed["functions"]]


def _string_value(token):
    text = token.text
    if text.startswith("@"):
        return text[3:-2]
    if text[0] == "'":
        return text[1:-1].replace("''", "'")
    return re.sub(r"`(.)", r"\1", text[1:-1].replace('""', '"'), flags=re.S)


def _join(values):
    path = values[0]
    for value in values[1:]:
        path = path.rstrip("/\\") + "/" + value.lstrip("/\\")
    return path


def _paren_text(tokens, pairs, index):
    """Path text of a parenthesized expression: `Join-Path` and `Split-Path` of the script's own path are
    understood, anything else is dynamic."""
    close = pairs.get(index)
    if close is None or close == index + 1:
        return _DYNAMIC
    inner = tokens[index + 1]
    if inner.kind == "variable" and close == index + 2:
        return inner.text
    if inner.kind != "word":
        return _DYNAMIC
    args = _args(tokens, pairs, index + 2, close)
    values = [arg.text for arg in args if not (arg.bare and arg.text.startswith("-"))]
    name = inner.text.lower()
    if name == "join-path" and values:
        return _join(values)
    if name == "split-path" and values and not any(arg.bare and arg.text.lower() in ("-leaf", "-leafbase", "-extension")
                                                    for arg in args):
        if _SELF_PATH.search(values[0]):
            return "$PSScriptRoot"
        if values[0].lower() in ("$psscriptroot", "${psscriptroot}"):
            return "$PSScriptRoot/.."
    return _DYNAMIC


def _piece(tokens, pairs, index, stop):
    """(text, next index, end offset) of the argument piece starting at index, or None when no piece starts there."""
    token = tokens[index]
    if token.kind == "word":
        return re.sub(r"`(.)", r"\1", token.text), index + 1, token.end
    if token.kind == "string":
        following = index + 1
        while following < len(tokens) and tokens[following].start < token.end:
            following += 1
        return _string_value(token), following, token.end
    if token.kind in ("variable", "type"):
        return token.text, index + 1, token.end
    if token.kind == "splat":
        return "$" + token.text[1:], index + 1, token.end
    if token.kind == "op" and token.text in _OPENERS:
        close = pairs.get(index)
        if close is None or close >= stop:
            return _DYNAMIC, stop, tokens[stop - 1].end
        text = _paren_text(tokens, pairs, index) if token.text == "(" else _DYNAMIC
        return text, close + 1, tokens[close].end
    return None


def _argument(tokens, pairs, index, stop):
    """The argument starting at index: the adjacent pieces (`$PSScriptRoot\\lib.ps1`) joined, or None."""
    texts, position, last_end = [], index, None
    while position < stop:
        if last_end is not None and tokens[position].start != last_end:
            break
        piece = _piece(tokens, pairs, position, stop)
        if piece is None:
            break
        text, position, last_end = piece
        texts.append(text)
    return _Arg("".join(texts), tokens[index].kind == "word", index, position) if texts else None


def _args(tokens, pairs, start, stop):
    """Arguments of a command whose name ends before start, up to the end of its statement."""
    found, index = [], start
    while index < stop:
        token = tokens[index]
        if token.kind == "nl" or (token.kind == "op" and token.text in _STOPS):
            break
        argument = None if token.kind == "op" and token.text == "," else _argument(tokens, pairs, index, stop)
        if argument is None:
            index += 1
            continue
        found.append(argument)
        index = argument.end
    return found


def _literal_path(text):
    """Relative path written in a script reference, or None when it depends on a variable or a wildcard."""
    root = _ROOT.match(text)
    rest = (text[root.end():] if root else text).replace("\\", "/")
    if root:
        rest = rest.lstrip("/")
    while rest.startswith("./"):
        rest = rest[2:]
    return None if not rest or any(char in rest for char in "$%*?~") else rest


def _command_words(text):
    """The words of an argument that is a whole command line (`-NoProfile -File x.ps1`); any other argument is one
    word."""
    if not text.startswith("-") or not text.split()[1:]:
        return [text]
    return [word.strip("\"'") for word in _SPLIT_WORDS.findall(text)]


class _Commands:
    """The commands and script references of one parsed file, in token order."""

    def __init__(self, parsed):
        self.parsed, self.tokens, self.pairs = parsed, parsed["tokens"], parsed["pairs"]
        self.events, self.consumed = [], set()

    def add(self, kind, index, **data):
        self.events.append({"kind": kind, "line": self.tokens[index].line,
                            "owner": self.parsed["owners"][index], **data})

    def run(self):
        for index, token in enumerate(self.tokens):
            if index in self.consumed or index not in self.parsed["starts"]:
                continue
            if token.kind == "op" and token.text == "&":
                self.invoke(index, "script", "&")
            elif token.kind == "word" and token.text == ".":
                self.invoke(index, "import", ".")
            elif token.kind == "word":
                self.command(index, token.text)
        return self.events

    def reference(self, index, text, kind, label):
        literal = _literal_path(text)
        if literal is None:
            self.add("dynamic", index, expression=f"{label} {text}")
        else:
            self.add("reference", index, specifier=text, literal=literal, dependency=kind)

    def invoke(self, index, kind, label):
        """`& target` and `. target`: a script path is a reference, a variable is dynamic, a command name is left to
        the command reader."""
        operand = index + 1
        if operand >= len(self.tokens) or self.tokens[operand].kind == "nl":
            return
        first = self.tokens[operand]
        if first.kind == "op" and (first.text == "{" or first.text in _STOPS):
            return
        argument = _argument(self.tokens, self.pairs, operand, len(self.tokens))
        if argument is None:
            return
        script = argument.text.lower().endswith(_EXTENSIONS)
        if first.kind == "word" and not script:
            return
        self.consumed.update(range(operand, argument.end))
        if script:
            self.reference(index, argument.text, kind, label)
        elif "$" in argument.text:
            self.add("dynamic", index, expression=f"{label} {argument.text}")

    def command(self, index, name):
        lower = name.lower()
        if lower.startswith(("-", ":")) or lower in _KEYWORDS or lower in _ASSIGNMENTS:
            return
        handled = False
        if posixpath.basename(lower.replace("\\", "/")) in _SHELLS:
            handled = self.shell(index)
        elif lower == "import-module":
            handled = self.import_module(index)
        elif lower == "start-process":
            handled = self.start_process(index)
        elif lower.endswith(_EXTENSIONS) and _PATH_LIKE.search(name):
            self.reference(index, name, "script", "&")
            handled = True
        if not handled:
            self.add("command", index, name=name)

    def arguments(self, index):
        return _args(self.tokens, self.pairs, index + 1, len(self.tokens))

    def shell(self, index):
        args = self.arguments(index)
        for number, arg in enumerate(args[:-1]):
            if arg.bare and _FILE_FLAG.match(arg.text):
                self.reference(index, args[number + 1].text, "script", "-File")
                return True
        return False

    def import_module(self, index):
        names, skip = [], False
        for arg in self.arguments(index):
            if skip:
                skip = False
            elif arg.bare and arg.text.startswith("-"):
                skip = arg.text.lower() in _VALUE_PARAMS
            else:
                names.append(arg.text)
        if not names:
            return False
        chosen = next((name for name in names if _PATH_LIKE.search(name)), names[0])
        self.reference(index, chosen, "import", "Import-Module")
        return True

    def start_process(self, index):
        args = self.arguments(index)
        positional = [arg.text for arg in args if not (arg.bare and arg.text.startswith("-"))]
        if not any(posixpath.basename(text.lower().replace("\\", "/")) in _SHELLS for text in positional):
            return False
        flag = next((n for n, arg in enumerate(args) if arg.bare and arg.text.lower().startswith("-arg")), None)
        if flag is None:
            return False
        items = []
        for arg in args[flag + 1:]:
            if arg.bare and arg.text.startswith("-"):
                break
            items.extend(_command_words(arg.text))
        for number, item in enumerate(items[:-1]):
            if _FILE_FLAG.match(item):
                self.reference(index, items[number + 1], "script", "-File")
                return True
        return False


def _resolve(caller, literal, paths, bases):
    """The project file a script reference names: relative to the caller's folder first, then a unique file name."""
    names = [literal] if literal.lower().endswith(_EXTENSIONS) else [literal + ".psm1", literal + ".ps1"]
    if not _ABSOLUTE.match(literal):
        for name in names:
            joined = posixpath.normpath(posixpath.join(posixpath.dirname(caller), name))
            if joined.lower() in paths:
                return paths[joined.lower()]
    for name in names:
        matches = bases.get(posixpath.basename(name).lower(), [])
        if len(matches) == 1:
            return matches[0]
    return None


def _link(files, scripts):
    """Resolves every script reference of the parsed files; returns the dependencies and, per file, the files it
    dot-sources or imports."""
    paths = {path.lower(): path for path in scripts}
    bases = defaultdict(list)
    for path in scripts:
        bases[posixpath.basename(path).lower()].append(path)
    dependencies, imports = [], defaultdict(list)
    for path, parsed in files.items():
        for event in parsed["events"]:
            if event["kind"] != "reference":
                continue
            event["target"] = _resolve(path, event["literal"], paths, bases)
            dependencies.append({"source": path, "target": event["target"], "specifier": event["specifier"],
                                 "line": event["line"], "kind": event["dependency"],
                                 "resolution": "resolved" if event["target"] else "external"})
            if event["target"] and event["dependency"] == "import":
                imports[path].append(event["target"])
    return dependencies, imports


def _function_symbols(files):
    """Symbol of every function per file (aligned with the file's functions) and each file's name table."""
    declared, tables, used = {}, {}, set()
    for path, parsed in files.items():
        seen, declared[path], tables[path] = set(), [], {}
        for function in parsed["functions"]:
            key, base = function["name"].lower(), f"{path}::{function['name']}"
            symbol_id = base if key not in seen else f"{base}@{function['start']}"
            while symbol_id in used:
                symbol_id += "'"
            seen.add(key)
            used.add(symbol_id)
            declared[path].append({"id": symbol_id, "path": path, "name": function["name"], "kind": "function",
                                   "language": "powershell", "start_line": function["start"],
                                   "end_line": function["end"]})
            tables[path].setdefault(key, symbol_id)
    return declared, tables


def _visible(path, tables, imports):
    """Name -> symbol id of the functions a file sees: its own first, then those of the files it dot-sources or
    imports, followed through their own dot-sources without revisiting a file."""
    names, seen, queue = {}, {path}, [path]
    while queue:
        current = queue.pop(0)
        for key, symbol_id in tables.get(current, {}).items():
            names.setdefault(key, symbol_id)
        for target in imports.get(current, ()):
            if target not in seen:
                seen.add(target)
                queue.append(target)
    return names


def _script_id(path):
    return f"{path}::<script>"


def _edges(files, declared, tables, imports):
    """Raw (source id, target id, line) calls, the unresolved commands and the files whose script symbol is used."""
    raw, unresolved, used = [], [], set()

    def note(path, event, expression):
        if len(unresolved) < 1000:
            unresolved.append({"path": path, "line": event["line"], "expression": expression, "reason": _UNRESOLVED})

    for path, parsed in files.items():
        names = _visible(path, tables, imports)
        for event in parsed["events"]:
            if event["kind"] == "dynamic":
                note(path, event, event["expression"])
                continue
            target = names.get(event["name"].lower()) if event["kind"] == "command" else event.get("target")
            if event["kind"] == "command" and target is None:
                if _VERB_NOUN.match(event["name"]):
                    note(path, event, event["name"])
                continue
            if target is None:
                continue
            if event["kind"] == "reference":
                target = _script_id(target)
                used.add(target)
            owner = event["owner"]
            if owner is None:
                used.add(_script_id(path))
            raw.append((declared[path][owner]["id"] if owner is not None else _script_id(path), target,
                        event["line"]))
    return raw, unresolved, used


def _head(items, limit):
    return items if limit == float("inf") else items[:limit]


def analyze(sources, limits=None):
    """Functions, script references and resolved calls of the PowerShell files in sources.

    Parameters: sources (dict) path -> text of the project files; only `.ps1` and `.psm1` files (any case) are read.
    limits (dict or None) {'symbols': n, 'edges': n} caps the symbols and call edges returned.
    Returns: {'parsed': [paths read], 'symbols', 'dependencies', 'calls', 'unresolved', 'left_out': {'symbols', 'edges'}},
    or just {'parsed': []} when there is no PowerShell file. A file whose lexer does not finish (unterminated string,
    here-string or block comment) is not in 'parsed' and adds nothing. Symbols are the functions
    ('path::Name', '@line' added when a name repeats in the file) and a '<script>' symbol (kind 'module') for each
    script that makes a resolved call or is the target of a resolved script reference. Dependencies are
    {'source', 'target' (None when external), 'specifier', 'line', 'kind' ('import' for dot-source and Import-Module,
    'script' for `&`, `-File` and Start-Process), 'resolution' ('resolved' or 'external')}. Calls are
    {'source', 'target', 'line', 'kind': 'call', 'resolution': 'static'} between symbol ids, including calls to the
    '<script>' symbol of a referenced script. 'unresolved' lists {'path', 'line', 'expression', 'reason'} for cmdlets
    and variable targets (at most 1000). 'left_out' counts the symbols and calls dropped at the limits."""
    limits = limits or {}
    max_symbols, max_edges = limits.get("symbols", float("inf")), limits.get("edges", float("inf"))
    scripts = {path: text for path, text in sources.items() if path.lower().endswith(_EXTENSIONS)}
    if not scripts:
        return {"parsed": []}
    files = {path: parsed for path in sorted(scripts) if (parsed := _parse(scripts[path])) is not None}
    for path, parsed in files.items():
        parsed["events"] = _Commands(parsed).run()
    dependencies, imports = _link(files, scripts)
    declared, tables = _function_symbols(files)
    raw, unresolved, used = _edges(files, declared, tables, imports)
    symbols = [symbol for path in files for symbol in declared[path]]
    symbols += [{"id": _script_id(path), "path": path, "name": "<script>", "kind": "module", "language": "powershell",
                 "start_line": _body_start(files[path]) or 1, "end_line": _line_count(scripts[path])}
                for path in sorted(scripts) if _script_id(path) in used]
    kept = _head(symbols, max_symbols)
    kept_ids = {symbol["id"] for symbol in kept}
    calls, dropped = [], 0
    for source, target, line in raw:
        if source in kept_ids and target in kept_ids and len(calls) < max_edges:
            calls.append({"source": source, "target": target, "line": line, "kind": "call", "resolution": "static"})
        else:
            dropped += 1
    return {"parsed": [path for path in sources if path in files], "symbols": kept, "dependencies": dependencies,
            "calls": calls, "unresolved": unresolved,
            "left_out": {"symbols": len(symbols) - len(kept), "edges": dropped}}
