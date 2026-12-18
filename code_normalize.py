"""Comment- and whitespace-insensitive form of a piece of source code, so a stamp of the code changes when a real token
changes and stays when only comments, docstrings or layout do.

Python goes through `tokenize` (comments, non-logical newlines and docstring statements dropped); the C-like languages
(JavaScript, TypeScript, Java, Go, C#) and the hash-comment ones (PowerShell) through a scanner that knows strings,
character literals, templates, verbatim and raw strings, here-strings and regular expression literals, so a comment
marker inside a string is code. The result is the code's tokens joined by one space; the same code always gives the
same text, whatever its comments and layout.

A text the reader cannot follow (a tokenize error, an unterminated string or comment) raises NormalizeError: the
caller decides how to stay loud and must never take the failure for a normalized text. The exception is JSX and TSX,
where the text of an element (found after a `<` that cannot be an operator and is followed by a tag name that is not
the type parameter of a generic arrow or function type in TSX) is kept as plain tokens, so a `//`, `/*` or quote in it
is text; plain `.js`, `.mjs` and `.cjs` files read JSX the same way, since React code is often written in them. A quote
that finds no closing quote on its line in JSX or TSX is an apostrophe and reads as a plain character. A `/` after the
`++` or `--` of an operand divides, and a `//` after a `:` in code is a comment. In C# a preprocessor line (`#region`,
`#if`) is skipped as the C# graph reader skips it."""
import ast
import functools
import io
import posixpath
import re
import tokenize

PYTHON = (".py",)
C_LIKE = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts", ".java", ".go", ".cs")
HASH = (".ps1", ".psm1")
SUPPORTED = PYTHON + C_LIKE + HASH
JSX = (".js", ".jsx", ".tsx", ".mjs", ".cjs")
MARKUP = (".jsx", ".tsx")
SCRIPT = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts")
CACHE_SIZE = 4096
WORD = re.compile(r"\w+")
TAG_NAME = re.compile(r"(?:[^\W\d]|\$)[\w$.:-]*")
TYPE_TOKEN = re.compile(r"\w+|[^\w\s]")
TYPE_CONSTRAINT =re.compile(r"\s+extends\b")
TYPE_CHARACTERS = frozenset(" \t_$.,|&[]?:")
QUOTES = re.compile(r'"+')
CSHARP_PREFIX = re.compile(r'[$@]{1,2}(?=")')
REGEX_AFTER_PUNCTUATION = frozenset("(,=:[!&|?{};+-*%<>~^}")
REGEX_AFTER_KEYWORD = frozenset({"return", "typeof", "instanceof", "in", "of", "new", "delete", "void", "throw", "case",
                                 "do", "else", "yield", "await"})
HASH_COMMENT_AFTER = frozenset(" \t\r\n;(){}|,=&")
HERE_STRING_END = {"'": "\n'@", '"': '\n"@'}
INDENT, DEDENT, NEWLINE = "<INDENT>", "<DEDENT>", "\n"


class NormalizeError(ValueError):
    """The text could not be read as code of its language, so no normalized form exists."""


def supported(path):
    """True when the extension of path is one of the languages normalize reads.

    Technical doc: docs/scope/technical/_root.md#code_normalize.py::supported
    """
    return posixpath.splitext(str(path))[1].lower() in SUPPORTED


def normalize(path, text):
    """The code of text without comments, docstrings and layout, as one string of tokens.

    Parameters: path (str) file name or path, whose extension picks the language; text (str) the code, a whole file or
    a piece that is itself well formed (a function).
    Returns: str, the tokens joined by one space.
    Raises: NormalizeError when the extension is not supported or the text cannot be read.

    Technical doc: docs/scope/technical/_root.md#code_normalize.py::normalize
    """
    extension = posixpath.splitext(str(path))[1].lower()
    if extension not in SUPPORTED:
        raise NormalizeError(f"no code normalizer for '{extension or path}' files")
    return _normalized(extension, text)


@functools.lru_cache(maxsize=CACHE_SIZE)
def _normalized(extension, text):
    if extension in PYTHON:
        return _python(text)
    if extension in HASH:
        return " ".join(_Hash(text).tokens())
    return " ".join(_CLike(text, extension).tokens())


def _char_column(line, byte_column):
    return len(line.encode("utf-8")[:byte_column].decode("utf-8", "ignore"))


def _docstring_spans(tree, lines):
    """(start, end) positions, in tokenize's (row, character column), of every docstring statement in tree."""
    spans = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        first = node.body[0] if node.body else None
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
            spans.append(((first.lineno, _char_column(lines[first.lineno - 1], first.col_offset)),
                          (first.end_lineno, _char_column(lines[first.end_lineno - 1], first.end_col_offset))))
    return spans


def _python(text):
    prefixed = text[:1] in (" ", "\t")
    source = "if 1:\n" + text if prefixed else text
    try:
        tree = ast.parse(source)
        spans = _docstring_spans(tree, source.split("\n"))
        found = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (SyntaxError, tokenize.TokenError, ValueError) as error:
        raise NormalizeError(f"Python code cannot be tokenized: {error}") from error
    tokens, after_docstring = [], False
    for token in found:
        kind, string = token.type, token.string
        if prefixed and token.start[0] == 1:
            continue
        if kind == tokenize.STRING and any(start <= token.start < end for start, end in spans):
            after_docstring = True
            continue
        if kind in (tokenize.COMMENT, tokenize.NL):
            continue
        if kind == tokenize.NEWLINE and after_docstring:
            after_docstring = False
            continue
        after_docstring = False
        if kind == tokenize.ENDMARKER:
            continue
        tokens.append(INDENT if kind == tokenize.INDENT else DEDENT if kind == tokenize.DEDENT
                      else NEWLINE if kind == tokenize.NEWLINE else string)
    return " ".join(tokens)


class _Scanner:
    """Shared cursor of the two scanners: the text, the position and the token list."""

    def __init__(self, text):
        self.text = text
        self.i = 0
        self.out = []

    def fail(self, what):
        raise NormalizeError(f"unterminated {what} at line {self.text.count(chr(10), 0, self.i) + 1}")

    def emit(self, token):
        self.out.append(token)

    def quoted(self, quote, escape, multiline=False, doubled=False):
        """Consumes the literal that starts at the cursor (its opening quote) and returns its text. `escape` is the
        escape character or None; `doubled` makes two quotes in a row one quote of the literal."""
        text, start, j = self.text, self.i, self.i + 1
        while j < len(text):
            char = text[j]
            if escape and char == escape:
                j += 2
            elif char == quote:
                if doubled and text[j + 1:j + 2] == quote:
                    j += 2
                    continue
                self.i = j + 1
                return text[start:self.i]
            elif char == "\n" and not multiline:
                break
            else:
                j += 1
        self.i = start
        self.fail("string")

    def interpolated(self, prefix, escape, quote, opener, closer, scan, doubled_quote=False, doubled_braces=False,
                     multiline=True, what="string"):
        """Consumes a string with holes that starts at the cursor (`prefix` characters, then the opening quote): the
        text pieces are emitted as atoms and `scan(closer)` reads the code of each hole, which ends with `closer`."""
        text, start = self.text, self.i
        piece_start = start
        self.i += prefix + 1
        while self.i < len(text):
            char = text[self.i]
            if escape and char == escape:
                self.i += 2
            elif char == quote:
                if doubled_quote and text[self.i + 1:self.i + 2] == quote:
                    self.i += 2
                    continue
                self.i += 1
                self.emit(text[piece_start:self.i])
                return
            elif doubled_braces and char in "{}" and text[self.i + 1:self.i + 2] == char:
                self.i += 2
            elif text.startswith(opener, self.i):
                self.i += len(opener)
                self.emit(text[piece_start:self.i])
                scan(closer)
                piece_start = self.i
            elif char == "\n" and not multiline:
                break
            else:
                self.i += 1
        self.i = start
        self.fail(what)


class _CLike(_Scanner):
    """Scanner of the languages with // and /* */ comments."""

    def __init__(self, text, extension):
        super().__init__(text)
        self.extension = extension
        self.script = extension in SCRIPT
        self.markup = extension in JSX

    def tokens(self):
        self.code(None)
        return self.out

    def code(self, closing):
        """Scans code until the end of the text or, inside an interpolation hole, the `}` that closes it."""
        text, depth = self.text, 0
        while self.i < len(text):
            char = text[self.i]
            if char.isspace():
                self.i += 1
            elif text.startswith("//", self.i):
                end = text.find("\n", self.i)
                self.i = len(text) if end < 0 else end
            elif char == "#" and self.extension == ".cs" and self.at_line_start():
                end = text.find("\n", self.i)
                self.i = len(text) if end < 0 else end
            elif text.startswith("/*", self.i):
                end = text.find("*/", self.i + 2)
                if end < 0:
                    self.fail("block comment")
                self.i = end + 2
            elif char == "}" and closing and depth == 0:
                self.i += 1
                self.emit("}")
                return
            elif char == "<" and self.markup and not self.operand_before() and not self.after_postfix() \
                    and self.tag_follows():
                self.element()
            elif not self.literal(char):
                if char == "{":
                    depth += 1
                elif char == "}":
                    depth = max(0, depth - 1)
                self.plain()

    def at_line_start(self):
        """Whether only blanks lie between the start of the line and the cursor."""
        return not self.text[self.text.rfind("\n", 0, self.i) + 1:self.i].strip()

    def plain(self):
        """Emits the word or the single character at the cursor."""
        word = WORD.match(self.text, self.i)
        token = word.group() if word else self.text[self.i]
        self.i += len(token)
        self.emit(token)

    def tag_follows(self):
        """Whether the `<` at the cursor starts a tag or a fragment, and not (in TSX, the only JSX dialect with types)
        the type parameters of a generic arrow or function type (`<T,>(`, `<T extends X>(`, `<T>(`)."""
        text = self.text
        if text.startswith("<>", self.i):
            return True
        name = TAG_NAME.match(text, self.i + 1)
        if not name:
            return False
        if self.extension != ".tsx":
            return True
        end = self.type_arguments_end(name.end())
        return not (text.startswith(",", end) or TYPE_CONSTRAINT.match(text, end) or text.startswith(">(", end))

    def type_arguments_end(self, at):
        """The character index after the balanced `<...>` of type arguments that starts at `at`, or `at` when the text there
        is not one.

        Only words and the punctuation of `TYPE_CHARACTERS` may appear inside, so a function type, an object type, a
        default, a string literal type or a comment makes it return `at`; `routes._type_arguments_end` reads the same
        shapes over tokens and accepts them."""
        text, depth = self.text, 0
        for j in range(at, len(text)):
            char = text[j]
            if char == "<":
                depth += 1
            elif char == ">":
                depth -= 1
                if depth == 0:
                    return j + 1
            elif depth == 0 or not (char.isalnum() or char in TYPE_CHARACTERS):
                break
        return at

    def element(self):
        """Consumes the JSX element that starts at the cursor: tags and text between tags as plain tokens, so a `//` or
        `/*` in the text stays text, attribute strings as strings and each `{hole}` as code. A `}` in the text ends it
        without being consumed, since it can only belong to the code around, and so does the end of the text."""
        text = self.text
        if not self.tag():
            return
        while self.i < len(text):
            char = text[self.i]
            if char.isspace():
                self.i += 1
            elif char == "{":
                self.hole()
            elif char == "}":
                return
            elif text.startswith("</", self.i):
                self.tag()
                return
            elif char == "<" and self.tag_follows():
                self.element()
            else:
                self.plain()

    def hole(self):
        """Consumes the `{` at the cursor and the code up to the `}` that closes it."""
        self.i += 1
        self.emit("{")
        self.code("}")

    def tag(self):
        """Consumes the tag at the cursor (from its `<` to its `>`); True when it opens an element that has children."""
        text, closing = self.text, self.text.startswith("</", self.i)
        self.i += 1
        self.emit("<")
        while self.i < len(text):
            char = text[self.i]
            if char.isspace():
                self.i += 1
            elif text.startswith("//", self.i):
                end = text.find("\n", self.i)
                self.i = len(text) if end < 0 else end
            elif text.startswith("/*", self.i):
                end = text.find("*/", self.i + 2)
                if end < 0:
                    self.fail("block comment")
                self.i = end + 2
            elif char == ">":
                self.i += 1
                self.emit(">")
                return not closing
            elif char == "/" and text.startswith("/>", self.i):
                self.i += 1
                self.emit("/")
                self.i += 1
                self.emit(">")
                return False
            elif char == "{":
                self.hole()
            elif char in "\"'":
                self.string(char)
            elif char == "<" and not closing and self.type_arguments_end(self.i) > self.i:
                for token in TYPE_TOKEN.finditer(text, self.i, self.type_arguments_end(self.i)):
                    self.i = token.end()
                    self.emit(token.group())
            else:
                self.plain()
        return False

    def literal(self, char):
        """Consumes and emits the string, character, template or regular expression literal at the cursor; False when
        the cursor is not at one."""
        text, extension = self.text, self.extension
        if extension == ".cs" and char in "$@":
            prefix = CSHARP_PREFIX.match(text, self.i)
            if prefix:
                self.csharp_string(prefix.group())
                return True
        if char == '"':
            run = QUOTES.match(text, self.i).end() - self.i
            if extension in (".java", ".cs") and run >= 3:
                self.text_block(run)
            else:
                self.string(char)
        elif char == "'":
            self.string(char)
        elif char == "`":
            if self.script:
                self.template()
            else:
                self.emit(self.quoted("`", None, multiline=True))
        elif char == "/" and self.script and self.regex():
            pass
        else:
            return False
        return True

    def string(self, quote):
        """Consumes the single- or double-quoted string at the cursor. In JSX and TSX a quote with no closing quote on its
        line is text between tags (an apostrophe), so it is emitted as a plain character instead of failing."""
        try:
            self.emit(self.quoted(quote, "\\"))
        except NormalizeError:
            if self.extension not in MARKUP:
                raise
            self.i += 1
            self.emit(quote)

    def text_block(self, run):
        """Java text block or C# raw string: the opening run of quotes and the same run closes it."""
        text, start, j = self.text, self.i, self.i + run
        closing = '"' * run
        while j < len(text):
            if self.extension == ".java" and text[j] == "\\":
                j += 2
            elif text.startswith(closing, j):
                self.i = j + run
                self.emit(text[start:self.i])
                return
            else:
                j += 1
        self.i = start
        self.fail("text block")

    def csharp_string(self, prefix):
        """C# string with a $ and/or @ prefix: verbatim doubles its quotes, interpolated has {holes}."""
        verbatim = "@" in prefix
        if "$" not in prefix:
            self.i += len(prefix)
            self.emit(prefix + self.quoted('"', None, multiline=True, doubled=True))
            return
        self.interpolated(len(prefix), "\\" if not verbatim else None, '"', "{", "}", self.code,
                          doubled_quote=verbatim, doubled_braces=True, multiline=verbatim, what="interpolated string")

    def template(self):
        """JavaScript template literal: the text pieces are atoms and each ${hole} is scanned as code."""
        self.interpolated(0, "\\", "`", "${", "}", self.code, what="template literal")

    def operand_before(self, back=1):
        """Whether the token `back` places before the next one ends an operand, so that a `/` or `<` that follows is an
        operator and not the start of a regular expression or an element."""
        token = self.out[-back] if len(self.out) >= back else None
        return token is not None and token not in REGEX_AFTER_KEYWORD and not (
            len(token) == 1 and token in REGEX_AFTER_PUNCTUATION)

    def after_postfix(self):
        """Whether the cursor follows the `++` or `--` of an operand."""
        step = self.out[-1] if self.out else None
        return step in ("+", "-") and len(self.out) >= 2 and self.out[-2] == step and self.operand_before(3) \
            and self.text[:self.i].rstrip().endswith(step * 2)

    def regex(self):
        """Consumes a regular expression literal when the previous token allows one and it closes on the same line."""
        if self.operand_before() or self.after_postfix():
            return False
        text, j, in_class = self.text, self.i + 1, False
        while j < len(text) and text[j] != "\n":
            char = text[j]
            if char == "\\":
                j += 1
            elif char == "[":
                in_class = True
            elif char == "]":
                in_class = False
            elif char == "/" and not in_class:
                self.emit(text[self.i:j + 1])
                self.i = j + 1
                return True
            j += 1
        return False


class _Hash(_Scanner):
    """Scanner of the languages with # and <# #> comments (PowerShell)."""

    def tokens(self):
        self.code(None)
        return self.out

    def code(self, closing):
        """Scans code until the end of the text or, inside a $( ) subexpression, the `)` that closes it."""
        text, depth = self.text, 0
        while self.i < len(text):
            char = text[self.i]
            if char.isspace():
                self.i += 1
            elif text.startswith("<#", self.i):
                end = text.find("#>", self.i + 2)
                if end < 0:
                    self.fail("block comment")
                self.i = end + 2
            elif char == "#" and (not self.i or text[self.i - 1] in HASH_COMMENT_AFTER):
                end = text.find("\n", self.i)
                self.i = len(text) if end < 0 else end
            elif char == ")" and closing and depth == 0:
                self.i += 1
                self.emit(")")
                return
            elif char == "@" and text[self.i + 1:self.i + 2] in HERE_STRING_END:
                self.here_string(text[self.i + 1])
            elif char == "'":
                self.emit(self.quoted("'", None, multiline=True, doubled=True))
            elif char == '"':
                self.double_quoted()
            else:
                if char == "(":
                    depth += 1
                elif char == ")":
                    depth = max(0, depth - 1)
                word = WORD.match(text, self.i)
                token = word.group() if word else char
                self.i += len(token)
                self.emit(token)

    def here_string(self, quote):
        end = self.text.find(HERE_STRING_END[quote], self.i + 2)
        if end < 0:
            self.fail("here-string")
        start, self.i = self.i, end + len(HERE_STRING_END[quote])
        self.emit(self.text[start:self.i])

    def double_quoted(self):
        """Double-quoted string: the text pieces are atoms and each $( ) subexpression is scanned as code."""
        self.interpolated(0, "`", '"', "$(", ")", self.code, doubled_quote=True, what="string")
