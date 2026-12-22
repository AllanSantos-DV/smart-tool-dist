"""High-confidence unsafe calls in the tracked code, with file and line. Only shapes that are almost never safe are listed,
because a false alarm costs more than a silence: `shell=True` or `os.system` on a command built at run time, `pickle.load`
and `pickle.loads`, `yaml.load` with no loader or an unsafe one, an HTTP call with `verify=False`, `eval` and `exec` on a
non-literal (Python, read from its syntax tree), and an `innerHTML` assignment or an `eval` on a non-literal in JavaScript
and TypeScript (read from the text).

C# and PowerShell are read from the token streams of the lexers of the code graph, so strings and comments never match:
in C# a process started from a built or non-literal string, a `BinaryFormatter`, `NetDataContractSerializer`,
`SoapFormatter` or `LosFormatter` `Deserialize`, `Assembly.Load*` of a non-literal and SQL text built by concatenation or
interpolation; in PowerShell `Invoke-Expression` of a non-literal, `Add-Type` with inline source, `Start-Process`, `&` and
`Invoke-Command` on a built command, `&` on a variable that is not a trusted one, and `Assembly.Load*` of a non-literal. A file whose lexer does not reach the end is
named as unparsed and never read by pattern.

The source text of a finding is never returned. Nothing is written. `added` narrows the findings of one file to the ones
an edit or a diff adds.
"""
import ast
import posixpath
import re
import warnings
from collections import Counter

import code_graph_csharp
import code_graph_powershell
import project_scan

DEFAULT_LIMIT = 30
PYTHON = (".py",)
SCRIPT = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx")
CSHARP = (".cs",)
POWERSHELL = (".ps1", ".psm1")
NOTE = ("Listed: subprocess calls and os.system with shell=True or a command that is not a literal string, pickle.load and "
        "pickle.loads, yaml.load with no loader or the Loader, FullLoader or UnsafeLoader, an HTTP call (requests, httpx, "
        "a session method) with verify=False, eval and exec on a non-literal, and in JavaScript and TypeScript an innerHTML "
        "assignment or an eval on a non-literal. In C#: Process.Start and ProcessStartInfo (constructor, FileName, "
        "Arguments) from a built or non-literal string, a Deserialize of BinaryFormatter, NetDataContractSerializer, "
        "SoapFormatter or LosFormatter, Assembly.Load, LoadFrom and LoadFile of a non-literal, and new SqlCommand or "
        "CommandText built by concatenation or interpolation. In PowerShell: Invoke-Expression (iex) of a non-literal, "
        "Add-Type with inline source (-TypeDefinition, -MemberDefinition or a here-string), Start-Process, & and "
        "Invoke-Command ([scriptblock]::Create) on an interpolated or concatenated command, & on a variable other than "
        "$PSScriptRoot, $PSCommandPath, $PSHome, $HOME, $PWD and $env:*, and Assembly.Load of a non-literal; "
        "-ExecutionPolicy Bypass, Activator.CreateInstance and Regex are not flagged. Python is read from its "
        "syntax tree, so strings and comments never match and a file that does not parse is named in `unparsed`; C# and "
        "PowerShell are read from the tokens of the code graph lexers, so they never match in strings and comments either, "
        "and a file whose lexer does not reach the end is named in `unparsed`; JavaScript is read from the text, line "
        "comments left out. A name the project defines or imports from elsewhere is not the builtin; a C# receiver is a "
        "ProcessStartInfo or a formatter only when the file declares it with that type. Files under tests folders and "
        "test-named files (*Test.cs, *Tests.cs, *.Tests.ps1, test projects) are skipped unless they are the only code, and "
        "so are node_modules, vendor, third_party and .min. files. A call that is unsafe through a variable or a wrapper "
        "is not seen.")

_TEST_FOLDERS = {"tests", "test", "__tests__"}
_VENDOR_FOLDERS = {"node_modules", "vendor", "third_party"}
_TEST_PROJECT = re.compile(r"(?:^|[.\-_])tests?$|[a-z0-9](?-i:Tests?)$", re.I)
_TEST_NAME = re.compile(r"^(?:test_.*\.py|.*_test\.py|conftest\.py|.*\.(?:test|spec)\.[cm]?[jt]sx?|.*Tests?\.cs|.*_test\.go|.*\.Tests\.ps1)$")
_SHELL_CALLS = {"subprocess.run", "subprocess.call", "subprocess.check_call", "subprocess.check_output", "subprocess.Popen"}
_PICKLE = {"pickle.load", "pickle.loads", "cPickle.load", "cPickle.loads", "_pickle.load", "_pickle.loads"}
_YAML = {"yaml.load", "yaml.load_all"}
_UNSAFE_LOADERS = {"yaml.Loader", "yaml.UnsafeLoader", "yaml.FullLoader", "yaml.CLoader", "yaml.CUnsafeLoader",
                   "yaml.CFullLoader"}
_HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "request", "send", "stream"}
_HTTP_CLIENTS = {"httpx.Client", "httpx.AsyncClient"}
_INNER_HTML = re.compile(r"\.innerHTML\s*\+?=(?![=>])\s*")
_EVAL = re.compile(r"(?<![\w.$])eval\s*\(\s*")
_FORMATTERS = {"BinaryFormatter", "NetDataContractSerializer", "SoapFormatter", "LosFormatter"}
_CS_ASSEMBLY_LOADS = {"Load", "LoadFrom", "LoadFile", "LoadWithPartialName", "UnsafeLoadFrom"}
_CS_STRING_TYPES = {"string", "String"}
_CS_DECLARATION_ENDS = {"=", ";", ",", ")", "{", "=>"}
_PS_ASSEMBLY_LOADS = {name.lower() for name in _CS_ASSEMBLY_LOADS}
_PS_ASSEMBLY_TYPES = {"system.reflection.assembly", "reflection.assembly"}
_PS_SCRIPT_BLOCK_TYPES = {"scriptblock", "system.management.automation.scriptblock"}
_PS_SWITCHES = ("-nonewwindow", "-passthru", "-wait", "-loaduserprofile", "-usenewenvironment")
_PS_VALUE_PARAMETERS = ("-erroraction", "-errorvariable", "-warningaction", "-informationaction", "-outvariable",
                        "-outbuffer", "-pipelinevariable")
_PS_INTERPOLATION = re.compile(r"(?<!`)\$(?:\{([^}]*)\}|(\w+(?::\w+)?)|\()")
_PS_TRUSTED = {"psscriptroot", "pscommandpath", "pshome", "home", "pwd", "true", "false", "null"}


def _is_test(rel):
    folders = rel.split("/")[:-1]
    if set(folders) & _TEST_FOLDERS or _TEST_NAME.match(posixpath.basename(rel)):
        return True
    return rel.lower().endswith(CSHARP + POWERSHELL) and any(
        folder.lower() in _TEST_FOLDERS or _TEST_PROJECT.search(folder) for folder in folders)


def _is_vendored(rel):
    return bool(set(rel.split("/")[:-1]) & _VENDOR_FOLDERS) or ".min." in posixpath.basename(rel)


def _literal(node):
    """Whether a Python expression is a constant string with nothing built at run time."""
    return isinstance(node, ast.Constant) or (isinstance(node, ast.JoinedStr)
                                              and not any(isinstance(part, ast.FormattedValue) for part in node.values))


class _Names:
    """What each name of a Python module stands for, from its imports, and the names the module defines itself."""

    def __init__(self, tree):
        self.origin, self.defined = {}, set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.origin[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else alias.name.split(".")[0]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                for alias in node.names:
                    self.origin[alias.asname or alias.name] = f"{node.module}.{alias.name}"
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self.defined.add(node.name)

    def dotted(self, node):
        """The dotted name an expression of names and attributes stands for, or None when it is not one or is the project's."""
        if isinstance(node, ast.Name):
            if node.id in self.origin:
                return self.origin[node.id]
            return None if node.id in self.defined else node.id
        if isinstance(node, ast.Attribute):
            base = self.dotted(node.value)
            return f"{base}.{node.attr}" if base else None
        return None


def _keyword(call, name):
    return next((item.value for item in call.keywords if item.arg == name), None)


def _first_argument(call):
    return call.args[0] if call.args else _keyword(call, "args")


def _yaml_unsafe(call, names):
    """Whether a `yaml.load` call has no loader or an unsafe one; a loader it cannot resolve is not judged."""
    if any(isinstance(arg, ast.Starred) for arg in call.args) or any(item.arg is None for item in call.keywords):
        return False
    loader = call.args[1] if len(call.args) > 1 else _keyword(call, "Loader")
    return loader is None or names.dotted(loader) in _UNSAFE_LOADERS


def _call_kind(call, names):
    """The kind of unsafe call a Python call node is, or None."""
    name = names.dotted(call.func)
    final = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", None)
    shell, verify = _keyword(call, "shell"), _keyword(call, "verify")
    command = _first_argument(call)
    if name in _SHELL_CALLS and isinstance(shell, ast.Constant) and shell.value is True and command is not None \
            and not _literal(command):
        return "shell=True"
    if name == "os.system" and command is not None and not _literal(command):
        return "os.system"
    if name in _PICKLE:
        return f"pickle.{name.rpartition('.')[2]}"
    if name in _YAML and _yaml_unsafe(call, names):
        return "yaml.load"
    if isinstance(verify, ast.Constant) and verify.value is False and (final in _HTTP_METHODS or name in _HTTP_CLIENTS):
        return "verify=False"
    if name in ("eval", "exec") and call.args and not _literal(call.args[0]):
        return name
    return None


def parse_python(text):
    """The syntax tree of a Python source, with the interpreter's own warnings muted.

    Raises: SyntaxError, ValueError or RecursionError when the text does not parse.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return ast.parse(text)


def _python(text):
    """The (line, kind) of the unsafe calls of a Python file, in line order.

    Raises: SyntaxError, ValueError or RecursionError when the file does not parse.
    """
    tree = parse_python(text)
    names = _Names(tree)
    found = [(node.lineno, _call_kind(node, names)) for node in ast.walk(tree) if isinstance(node, ast.Call)]
    return sorted((line, kind) for line, kind in found if kind)


def _plain_literal(text, start, closers):
    """Whether the expression at `start` is one string literal (a template without `${`) that ends where a `closers`
    character, a line comment or the end of the text comes next."""
    quote = text[start:start + 1]
    if quote not in ("'", '"', "`"):
        return False
    at = start + 1
    while at < len(text) and text[at] != quote:
        if text[at] == "\\":
            at += 1
        elif quote == "`" and text.startswith("${", at) or quote != "`" and text[at] == "\n":
            return False
        at += 1
    at += 1
    while text[at:at + 1] in (" ", "\t"):
        at += 1
    return at >= len(text) or text[at] in closers or text.startswith("//", at)


def _commented(text, offset):
    line_start = text.rfind("\n", 0, offset) + 1
    before = text[line_start:offset]
    return before.lstrip().startswith(("//", "/*", "*")) or re.search(r"(?<!:)//", before) is not None


def _script(text):
    """The (line, kind) of the unsafe calls of a JavaScript or TypeScript file, in line order."""
    found = []
    for match in _INNER_HTML.finditer(text):
        if not _plain_literal(text, match.end(), ";\n}),") and not _commented(text, match.start()):
            found.append((match.start(), "innerHTML"))
    for match in _EVAL.finditer(text):
        if text[match.end():match.end() + 1] != ")" and not _plain_literal(text, match.end(), ")") \
                and not _commented(text, match.start()):
            found.append((match.start(), "eval"))
    return sorted((text.count("\n", 0, offset) + 1, kind) for offset, kind in found)


class Unterminated(ValueError):
    """The lexer of a C# or PowerShell file reached the end of the text inside a block comment, string or here-string."""


def _csharp_string_open(text):
    """Whether a lexed C# string literal lacks its closing quote."""
    quote = text.index('"')
    prefix, body = text[:quote], text[quote:]
    if "@" not in prefix and body.startswith('"""'):
        quotes = len(body) - len(body.lstrip('"'))
        return len(body) < 2 * quotes or not body.endswith('"' * quotes)
    if not body.endswith('"') or len(body) < 2:
        return True
    if "@" in prefix:
        return "$" not in prefix and body.count('"') % 2 == 1
    return (len(body) - 1 - len(body[:-1].rstrip("\\"))) % 2 == 1


def csharp_tokens(text):
    """The code tokens of a C# file and the matching index of each opening bracket, from the lexer of the code graph.

    Parameters: text (str) file contents.
    Returns: (tokens, pairs): the lexer's tokens (kind, text, start, end, line, end_line) in order, an interpolation hole
    right after its string; pairs maps the index of each `(`, `[` or `{` to the index of its closing bracket.
    Raises: Unterminated when a block comment or string literal never closes.
    """
    tokens, comments = code_graph_csharp._lex(text)
    open_comment = any(comment.text.startswith("/*") and (len(comment.text) < 4 or not comment.text.endswith("*/"))
                       for comment in comments)
    if open_comment or any(token.kind == "string" and _csharp_string_open(token.text) for token in tokens):
        raise Unterminated("a block comment or string literal never closes")
    return tokens, code_graph_csharp._pairs(tokens)


def powershell_tokens(text):
    """The code tokens of a PowerShell file, its bracket pairs and the tokens where a statement starts, from the lexer of
    the code graph.

    Parameters: text (str) file contents.
    Returns: (tokens, pairs, starts): the lexer's tokens (kind, text, start, end, line, end_line, sub) in order; pairs maps
    the index of each opening bracket to its closing one; starts is the set of indexes where a command can begin.
    Raises: Unterminated when a string, here-string or block comment never closes.
    """
    lexed = code_graph_powershell._lex(text)
    if lexed is None:
        raise Unterminated("a string, here-string or block comment never closes")
    tokens, _comments = lexed
    pairs, parent = code_graph_powershell._pair(tokens)
    starts = {index for index, token in enumerate(tokens)
              if token.kind != "nl" and code_graph_powershell._starts_statement(tokens, parent, index)}
    return tokens, pairs, starts


def _csharp_step(tokens, pairs, index):
    """Index of the token after the one at index, jumping over a bracket group or a string with its holes."""
    token = tokens[index]
    if token.kind == "string":
        following = index + 1
        while following < len(tokens) and tokens[following].start < token.end:
            following += 1
        return following
    if token.kind == "op" and index in pairs:
        return pairs[index] + 1
    return index + 1


def csharp_arguments(tokens, pairs, opener):
    """The arguments of the call or attribute whose `(` is at opener.

    Parameters: tokens, pairs as `csharp_tokens` gives them; opener (int) index of the opening parenthesis.
    Returns: list of (first, last + 1) token ranges, one per argument split at the commas of the top level; empty when the
    parenthesis never closes or holds nothing.
    """
    close = pairs.get(opener)
    if close is None:
        return []
    found, start, index = [], opener + 1, opener + 1
    while index < close:
        if tokens[index].kind == "op" and tokens[index].text == ",":
            found.append((start, index))
            start = index + 1
        index = _csharp_step(tokens, pairs, index)
    if start < close:
        found.append((start, close))
    return found


class _CSharpSinks:
    """The unsafe calls of one lexed C# file. A receiver is a ProcessStartInfo or a formatter, and a lone identifier a
    string, only when the name is declared with that type (`Type name`, `name = new Type`) in the member that uses it or
    as a field of the enclosing type."""

    def __init__(self, tokens, pairs):
        self.tokens, self.pairs = tokens, pairs
        self.opens = {closer: opener for opener, closer in pairs.items()}
        self.parent = self._parents()
        self.strings, self.start_infos, self.formatters = self._declared()

    def _parents(self):
        parent, stack = [], []
        for index in range(len(self.tokens)):
            if index in self.opens and stack:
                stack.pop()
            parent.append(stack[-1] if stack else None)
            if index in self.pairs:
                stack.append(index)
        return parent

    def text(self, index):
        return self.tokens[index].text if 0 <= index < len(self.tokens) else ""

    def _declared_name(self, index):
        """The name declared with the type written at index (`Type name =`, `Type name;`), or None."""
        after = self.tokens[index + 1:index + 3]
        if len(after) == 2 and after[0].kind == "ident" and after[1].kind == "op" and after[1].text in _CS_DECLARATION_ENDS:
            return after[0].text
        return None

    def _assigned_name(self, index):
        """The name that `name = new Type` assigns, for the Type at index, or None."""
        before = self.tokens[index - 3:index] if index >= 3 else []
        if len(before) == 3 and before[0].kind == "ident" and before[1].text == "=" and before[2].text == "new":
            return before[0].text
        return None

    def _scope(self, index):
        """The token range (first, stop) where a name declared at index is visible: the innermost block around it, or for
        a declaration in parentheses (a parameter) the body or expression that follows them."""
        opener = self.parent[index]
        while opener is not None:
            if self.text(opener) == "{":
                return opener, self.pairs.get(opener, len(self.tokens) - 1) + 1
            if self.text(opener) == "(":
                following = self.pairs.get(opener, len(self.tokens) - 1) + 1
                while following < len(self.tokens) and self.text(following) not in ("{", ";", "=>"):
                    following = self.step(following)
                if self.text(following) == "{":
                    return opener, self.pairs.get(following, len(self.tokens) - 1) + 1
                if self.text(following) == "=>":
                    return opener, self.value_end(following + 1)
                return opener, following + 1
            opener = self.parent[opener]
        return 0, len(self.tokens)

    def _literal_initializer(self, index):
        """Whether the string declared with the type written at index (`string name = ...`) is initialized with one plain
        string literal and nothing else before the `;`."""
        if self.text(index + 2) != "=":
            return False
        first, end = index + 3, self.value_end(index + 3)
        return end - first == 1 and self.tokens[first].kind == "string" and not self.built_string(first) \
            and self.text(end) == ";"

    def _declared(self):
        """The names declared as a string, a ProcessStartInfo or a formatter: three dicts name -> [(first, stop, what)],
        what being `literal` or `string` for a string (by its initializer)."""
        strings, start_infos, formatters = {}, {}, {}
        for index, token in enumerate(self.tokens):
            if token.kind != "ident":
                continue
            named = self._declared_name(index)
            if token.text in _CS_STRING_TYPES:
                table, name, what = strings, named, "literal" if self._literal_initializer(index) else "string"
            elif token.text == "ProcessStartInfo":
                table, name, what = start_infos, named or self._assigned_name(index), True
            elif token.text in _FORMATTERS:
                table, name, what = formatters, named or self._assigned_name(index), token.text
            else:
                continue
            if name:
                table.setdefault(name, []).append((*self._scope(index), what))
        return strings, start_infos, formatters

    @staticmethod
    def _declaration(table, name, index):
        """What the innermost declaration of name whose scope holds the token at index declared, or None."""
        best = None
        for first, stop, what in table.get(name, ()):
            if first <= index < stop and (best is None or stop - first < best[0]):
                best = (stop - first, what)
        return best[1] if best else None

    def step(self, index):
        return _csharp_step(self.tokens, self.pairs, index)

    def args(self, opener):
        return csharp_arguments(self.tokens, self.pairs, opener)

    def value_end(self, start):
        """Index after the expression that starts at start: where a `,`, `;` or unmatched closing bracket comes next."""
        index = start
        while index < len(self.tokens):
            token = self.tokens[index]
            if token.kind == "op" and token.text in (",", ";", ")", "]", "}"):
                break
            index = self.step(index)
        return index

    def built_string(self, index):
        """Whether the string at index is interpolated with at least one hole."""
        token = self.tokens[index]
        prefix = token.text[:token.text.index('"')]
        if "$" not in prefix:
            return False
        if index + 1 < len(self.tokens) and self.tokens[index + 1].start < token.end:
            return True
        return token.text[len(prefix):].startswith('"""') and "{" * prefix.count("$") in token.text

    def shape(self, start, end):
        """`literal` for plain strings joined by `+`, `built` for an interpolated or concatenated expression and for
        `string.Format` and `string.Concat`, else `other`. A lone name declared with a single string literal is `literal`."""
        if end - start == 1 and self.tokens[start].kind == "ident" \
                and self._declaration(self.strings, self.text(start), start) == "literal":
            return "literal"
        if self.text(start) in _CS_STRING_TYPES and self.text(start + 1) == "." and self.text(start + 2) in ("Format", "Concat"):
            return "built"
        pieces, index = [], start
        while index < end:
            token = self.tokens[index]
            if token.kind == "string":
                if self.built_string(index):
                    return "built"
                pieces.append("string")
            elif token.kind == "op" and token.text == "+":
                pieces.append("+")
            else:
                pieces.append("other")
            index = self.step(index)
        if "other" not in pieces and "string" in pieces:
            return "literal"
        return "built" if "+" in pieces else "other"

    def call_open(self, index, names):
        """Index of the `(` of `Receiver.Name(` for the receiver written at index when Name is in names, else None."""
        if self.text(index + 1) == "." and self.text(index + 3) == "(" and self.text(index + 2) in names \
                and self.tokens[index + 2].kind == "ident":
            return index + 3
        return None

    def constructor_args(self, index):
        """The arguments of `new Type(...)` for the Type at index, or None when it is not a constructor call."""
        if self.text(index - 1) != "new" or self.text(index + 1) != "(":
            return None
        return self.args(index + 1)

    def assigned(self, index):
        """The token range assigned to the member at index by `=` or `+=`, or None."""
        operator, after = self.text(index + 1), self.text(index + 2)
        if operator == "+=" or (operator == "=" and after != "="):
            end = self.value_end(index + 2)
            return (index + 2, end) if index + 2 < end else None
        return None

    def start_info_initializer(self, opener):
        if opener is None or self.text(opener) != "{":
            return False
        previous = opener - 1
        if self.text(previous) == "ProcessStartInfo":
            return True
        if self.text(previous) == ")":
            start = self.opens.get(previous)
            return start is not None and self.text(start - 1) == "ProcessStartInfo"
        return self.text(previous) == "=" and self.text(previous - 1) == "StartInfo"

    def on_start_info(self, index):
        before = self.text(index - 1)
        if before == ".":
            receiver = self.tokens[index - 2] if index >= 2 else None
            return receiver is not None and receiver.kind == "ident" \
                and (receiver.text == "StartInfo" or self._declaration(self.start_infos, receiver.text, index))
        return before in ("{", ",") and self.start_info_initializer(self.parent[index])

    def declared_string(self, arg):
        """Whether the argument (start, end) is one name declared as a string that is not a single literal."""
        start, end = arg
        return end - start == 1 and self._declaration(self.strings, self.text(start), start) == "string"

    def process_start(self, index):
        opener = self.call_open(index, {"Start"})
        args = self.args(opener) if opener is not None else []
        if len(args) == 1:
            shape = self.shape(*args[0])
            return "Process.Start" if shape == "built" or (shape == "other" and self.declared_string(args[0])) else None
        if len(args) > 1 and (self.shape(*args[0]) != "literal" or self.shape(*args[1]) == "built"
                              or (len(args) == 2 and self.declared_string(args[1]))):
            return "Process.Start"
        return None

    def start_info_constructor(self, index):
        args = self.constructor_args(index)
        return "ProcessStartInfo" if args and any(self.shape(*arg) != "literal" for arg in args) else None

    def start_info_member(self, index):
        value = self.assigned(index)
        if value and self.on_start_info(index) and self.shape(*value) != "literal":
            return "ProcessStartInfo"
        return None

    def assembly_load(self, index):
        opener = self.call_open(index, _CS_ASSEMBLY_LOADS)
        args = self.args(opener) if opener is not None else []
        return "Assembly.Load" if args and self.shape(*args[0]) != "literal" else None

    def sql_constructor(self, index):
        args = self.constructor_args(index)
        return "SqlCommand" if args and self.shape(*args[0]) == "built" else None

    def command_text(self, index):
        value = self.assigned(index)
        if value and self.text(index - 1) in (".", "{", ",") and self.shape(*value) == "built":
            return "CommandText"
        return None

    def deserialize(self, index):
        if self.text(index - 1) != "." or self.text(index + 1) != "(" or index < 2:
            return None
        receiver = self.tokens[index - 2]
        formatter = self._declaration(self.formatters, receiver.text, index) if receiver.kind == "ident" else None
        if formatter:
            return f"{formatter}.Deserialize"
        opener = self.opens.get(index - 2) if receiver.text == ")" else None
        if opener is not None and self.text(opener - 1) in _FORMATTERS and self.text(opener - 2) == "new":
            return f"{self.text(opener - 1)}.Deserialize"
        return None

    def run(self):
        """The (line, kind) of every unsafe call, in token order."""
        handlers = {"Process": self.process_start, "ProcessStartInfo": self.start_info_constructor,
                    "FileName": self.start_info_member, "Arguments": self.start_info_member,
                    "Assembly": self.assembly_load, "SqlCommand": self.sql_constructor,
                    "CommandText": self.command_text, "Deserialize": self.deserialize}
        found = []
        for index, token in enumerate(self.tokens):
            handler = handlers.get(token.text) if token.kind == "ident" else None
            kind = handler(index) if handler else None
            if kind:
                found.append((token.line, kind))
        return found


def _csharp(text):
    """The (line, kind) of the unsafe calls of a C# file, in line order.

    Raises: Unterminated when the file does not lex to its end.
    """
    return sorted(_CSharpSinks(*csharp_tokens(text)).run())


def _untrusted(text):
    """Whether a double-quoted PowerShell string interpolates something other than the script root or an environment
    variable."""
    for match in _PS_INTERPOLATION.finditer(text):
        name = (match.group(1) or match.group(2) or "$(").lower()
        if name not in _PS_TRUSTED and not name.startswith("env:"):
            return True
    return False


def _abbreviates(flag, full):
    return len(flag) >= 2 and full.startswith(flag.lower())


def _start_process_role(flag):
    """What the value after a Start-Process parameter is: `file`, `args`, `value` (not judged), None for a switch."""
    lower = flag.lower()
    if _abbreviates(lower, "-filepath"):
        return "file"
    if _abbreviates(lower, "-argumentlist") or lower == "-args":
        return "args"
    return None if len(lower) > 2 and any(name.startswith(lower) for name in _PS_SWITCHES) else "value"


class _PowerShellSinks:
    """The unsafe commands of one lexed PowerShell file, found wherever a statement can start."""

    def __init__(self, tokens, pairs, starts):
        self.tokens, self.pairs, self.starts = tokens, pairs, starts
        self.opens = {closer: opener for opener, closer in pairs.items()}
        self.commands = {"invoke-expression": ("Invoke-Expression", self.invoke_expression),
                         "iex": ("Invoke-Expression", self.invoke_expression),
                         "add-type": ("Add-Type", self.add_type),
                         "start-process": ("Start-Process", self.start_process),
                         "saps": ("Start-Process", self.start_process),
                         "invoke-command": ("Invoke-Command", self.invoke_command),
                         "icm": ("Invoke-Command", self.invoke_command)}

    def arguments(self, index):
        return code_graph_powershell._args(self.tokens, self.pairs, index + 1, len(self.tokens))

    def piece_end(self, index):
        """Index of the token after the string at index and the subexpression tokens inside it."""
        following = index + 1
        while following < len(self.tokens) and self.tokens[following].start < self.tokens[index].end:
            following += 1
        return following

    def interpolates(self, token):
        return token.text.startswith(('"', '@"')) and _untrusted(token.text)

    def literal(self, arg):
        token = self.tokens[arg.index]
        return token.kind == "string" and self.piece_end(arg.index) == arg.end and not self.interpolates(token)

    def group_built(self, opener):
        """Whether the parenthesized expression at opener holds an interpolated string or a `+` joining a non-literal."""
        close = self.pairs.get(opener)
        if close is None:
            return False
        plus = other = False
        index = opener + 1
        while index < close:
            token = self.tokens[index]
            if token.kind == "string":
                if self.interpolates(token):
                    return True
                index = self.piece_end(index)
                continue
            if token.text == "+" and token.kind in ("word", "op"):
                plus = True
            elif token.kind != "nl":
                other = True
            index += 1
        return plus and other

    def built(self, index):
        """Whether the expression whose first token is at index is an interpolated string or a parenthesized
        concatenation."""
        token = self.tokens[index]
        if token.kind == "string":
            return self.interpolates(token)
        return token.kind == "op" and token.text == "(" and self.group_built(index)

    def piped_non_literal(self, index):
        """Whether the command at index receives, through a pipe, something other than a single literal string."""
        pipe = index - 1
        while pipe >= 0 and self.tokens[pipe].kind == "nl":
            pipe -= 1
        if pipe < 0 or self.tokens[pipe].kind != "op" or self.tokens[pipe].text != "|":
            return False
        start = pipe - 1
        while start >= 0:
            token = self.tokens[start]
            if token.kind == "op" and token.text in code_graph_powershell._CLOSERS:
                start = self.opens.get(start, start) - 1
            elif token.kind == "nl" or (token.kind == "op" and token.text in code_graph_powershell._START_OPS):
                break
            else:
                start -= 1
        first = start + 1
        if first >= pipe:
            return False
        token = self.tokens[first]
        return not (token.kind == "string" and self.piece_end(first) == pipe and not self.interpolates(token))

    def positional(self, index):
        """The arguments of the command at index that are neither a `-Parameter` nor the value of a common parameter that
        takes one."""
        found, skip = [], False
        for arg in self.arguments(index):
            if arg.bare and arg.text.startswith("-"):
                skip = any(_abbreviates(arg.text, name) for name in _PS_VALUE_PARAMETERS)
            elif skip:
                skip = False
            else:
                found.append(arg)
        return found

    def invoke_expression(self, index):
        positional = self.positional(index)
        return not self.literal(positional[0]) if positional else self.piped_non_literal(index)

    def add_type(self, index):
        args = self.arguments(index)
        for number, arg in enumerate(args):
            flag = arg.bare and arg.text.startswith("-")
            if flag and (_abbreviates(arg.text, "-typedefinition") or _abbreviates(arg.text, "-memberdefinition")):
                return True
            token = self.tokens[arg.index]
            here = token.kind == "string" and token.text.startswith(("@'", '@"'))
            previous_flag = number and args[number - 1].bare and args[number - 1].text.startswith("-")
            if here and not previous_flag:
                return True
        return False

    def start_process(self, index):
        positional, role = 0, None
        for arg in self.arguments(index):
            if arg.bare and arg.text.startswith("-"):
                role = _start_process_role(arg.text)
                continue
            if role == "args":
                judged = True
            elif role == "file":
                judged, role = True, None
            elif role == "value":
                judged, role = False, None
            else:
                judged, positional = positional < 2, positional + 1
            if judged and self.built(arg.index):
                return True
        return False

    def type_at(self, index):
        """(lower-case type name, index after it) of the type literal at index, written `[Name]` or as `[` Name `]`."""
        token = self.tokens[index]
        if token.kind == "type":
            return token.text[1:-1].lower(), index + 1
        if token.kind == "op" and token.text == "[" and index + 2 < len(self.tokens) \
                and self.tokens[index + 1].kind == "word" and self.tokens[index + 2].text == "]":
            return self.tokens[index + 1].text.lower(), index + 3
        return None

    def static_call(self, index, names):
        """Index of the `(` of `::Name(` at index when the lower-case Name is in names, else None."""
        if index + 2 < len(self.tokens) and self.tokens[index].text == "::" and self.tokens[index + 1].kind == "word" \
                and self.tokens[index + 1].text.lower() in names and self.tokens[index + 2].text == "(":
            return index + 2
        return None

    def invoke_command(self, index):
        args = self.arguments(index)
        for position in range(index + 1, args[-1].end if args else index + 1):
            found = self.type_at(position)
            opener = self.static_call(found[1], {"create"}) if found and found[0] in _PS_SCRIPT_BLOCK_TYPES else None
            if opener is not None and self.group_built(opener):
                return True
        return False

    def assembly_load(self, index):
        found = self.type_at(index)
        opener = self.static_call(found[1], _PS_ASSEMBLY_LOADS) if found and found[0] in _PS_ASSEMBLY_TYPES else None
        if opener is None:
            return False
        inner = self.tokens[opener + 1:self.pairs.get(opener, opener + 1)]
        return bool(inner) and not (len(inner) == 1 and inner[0].kind == "string" and not self.interpolates(inner[0]))

    def untrusted_variable(self, index):
        """Whether the token at index is a variable other than the script root, the home and working folders, the
        PowerShell home and the environment variables."""
        token = self.tokens[index]
        if token.kind != "variable":
            return False
        name = token.text[1:].strip("{}").lower()
        return name not in _PS_TRUSTED and not name.startswith("env:")

    def command(self, index):
        token = self.tokens[index]
        if token.kind == "op" and token.text == "&":
            operand = index + 1
            return "&" if operand < len(self.tokens) and (self.built(operand) or self.untrusted_variable(operand)) else None
        found = self.commands.get(token.text.lower()) if token.kind == "word" else None
        return found[0] if found and found[1](index) else None

    def run(self):
        """The (line, kind) of every unsafe command, in token order."""
        found = []
        for index, token in enumerate(self.tokens):
            kind = "Assembly.Load" if self.assembly_load(index) else None
            if kind is None and index in self.starts:
                kind = self.command(index)
            if kind:
                found.append((token.line, kind))
        return found


def _powershell(text):
    """The (line, kind) of the unsafe commands of a PowerShell file, in line order.

    Raises: Unterminated when the file does not lex to its end.
    """
    return sorted(_PowerShellSinks(*powershell_tokens(text)).run())


def _scan_file(rel, text):
    lower = rel.lower()
    if lower.endswith(PYTHON):
        return _python(text)
    if lower.endswith(CSHARP):
        return _csharp(text)
    if lower.endswith(POWERSHELL):
        return _powershell(text)
    return _script(text)


def _keyed(rel, text):
    """The findings of a file as ((kind, stripped text of its line), line): the text tells a finding that only moved from one
    the edit wrote, and it never leaves this module."""
    lines = text.split("\n")
    return [((kind, "".join(lines[line - 1:line]).strip()), line) for line, kind in _scan_file(rel, text)]


def added(rel, before, after):
    """The unsafe calls of a file that its new text has and the old one did not.

    A finding of `after` is old when `before` has one of the same kind on a line with the same text, once per such finding, so
    a call that moved or whose file gained lines elsewhere is not reported, and a copy of an old call is.

    Parameters: rel (str) file path, whose suffix picks the language; before (str or None) text before the edit, None for a
    new file; after (str) text after it.
    Returns: list of {"line" (1-based, in `after`), "kind"} in line order; empty for a file that is not Python, JavaScript,
    TypeScript, C# or PowerShell.
    Raises: ValueError naming the file when either text does not parse or, for C# and PowerShell, does not lex to its end.
    """
    if not rel.lower().endswith(PYTHON + SCRIPT + CSHARP + POWERSHELL):
        return []
    try:
        old = Counter(key for key, _line in _keyed(rel, before)) if before else Counter()
        new = _keyed(rel, after)
    except (SyntaxError, ValueError, RecursionError) as error:
        raise ValueError(f"{rel} could not be read for unsafe calls ({type(error).__name__})") from error
    found = []
    for key, line in new:
        if old[key]:
            old[key] -= 1
        else:
            found.append({"line": line, "kind": key[0]})
    return found


def tracked_code(root, extensions):
    """The tracked files a code scan reads: vendored and minified files left out, test files left out unless they are the
    only code.

    Parameters: root (str) project folder, a git repository; extensions (tuple of str) lowercase suffixes to keep.
    Returns: (files, tests_left_out, unreadable): files is a list of (path, text), tests_left_out the number of test files
    skipped because other code exists, unreadable the number of files that are not readable text.
    Raises: ValueError when git cannot list the folder.
    """
    code, tests, skipped = [], [], 0
    for rel, text in project_scan.tracked_texts(root, extensions):
        if _is_vendored(rel):
            continue
        if text is None:
            skipped += 1
        else:
            (tests if _is_test(rel) else code).append((rel, text))
    return (code, len(tests), skipped) if code else (tests, 0, skipped)


def scan(root, limit=DEFAULT_LIMIT):
    """The high-confidence unsafe calls of the tracked Python, JavaScript, TypeScript, C# and PowerShell files.

    Parameters: root (str) project folder, a git repository; limit (int) findings returned.
    Returns: dict {"findings": [{"path", "line", "kind"}] in file and line order, "total": int, "by_kind": {kind: count},
    "files_checked": int, "files_skipped": int (not readable text), "tests_skipped": int (test files left out because
    other code exists), "unparsed": [{"path", "why"}] (files that did not parse, or whose C# or PowerShell lexer did not
    reach the end), "note": str}.
    Raises: ValueError when git cannot list the folder.
    """
    chosen, left_out, skipped = tracked_code(root, PYTHON + SCRIPT + CSHARP + POWERSHELL)
    findings, unparsed = [], []
    for rel, text in chosen:
        try:
            findings += [{"path": rel, "line": line, "kind": kind} for line, kind in _scan_file(rel, text)]
        except (SyntaxError, ValueError, RecursionError) as error:
            where = f" at line {error.lineno}" if getattr(error, "lineno", None) else ""
            unparsed.append({"path": rel, "why": type(error).__name__ + where})
    by_kind = {}
    for item in findings:
        by_kind[item["kind"]] = by_kind.get(item["kind"], 0) + 1
    return {"findings": findings[:limit], "total": len(findings), "by_kind": by_kind, "files_checked": len(chosen) - len(unparsed),
            "files_skipped": skipped, "tests_skipped": left_out, "unparsed": unparsed, "note": NOTE}
