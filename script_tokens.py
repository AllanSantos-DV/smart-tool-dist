"""Tokens of a JavaScript, TypeScript or Java file with the position of each, read by the scanner `code_normalize` uses for
its comment-insensitive stamp, so a string, a template, a regular expression or a comment never reads as code.

The scanner drops comments and whitespace, so what lies between two tokens in the text is only whitespace and comments.
A text it cannot follow raises `code_normalize.NormalizeError`; the caller names the file and never reads it by pattern.
"""
import bisect
import posixpath
from typing import NamedTuple

import code_normalize

_OPENERS = ("(", "[", "{")
_CLOSERS = (")", "]", "}")


class Token(NamedTuple):
    """One token: its text, the offsets of its first and last+1 character in the file, and its 1-based line."""

    text: str
    start: int
    end: int
    line: int


class _Recorder(code_normalize._CLike):
    """The scanner of `code_normalize` that notes where the cursor stands as each token is emitted."""

    def __init__(self, text, extension):
        super().__init__(text, extension)
        self.ends = []

    def emit(self, token):
        super().emit(token)
        self.ends.append(self.i)


def tokens(path, text):
    """The code tokens of a file, comments left out.

    Parameters: path (str) file name, whose extension picks the language; text (str) its contents.
    Returns: list of Token in file order; a string, a character, a regular expression and each text piece of a template are
    one token, and a template hole is code between its pieces (a piece that opens one ends with `${`).
    Raises: code_normalize.NormalizeError when the extension is not a C-like one or the text has an unterminated string,
    template or comment.
    """
    extension = posixpath.splitext(path)[1].lower()
    if extension not in code_normalize.C_LIKE:
        raise code_normalize.NormalizeError(f"no token reader for '{extension or path}' files")
    scanner = _Recorder(text, extension)
    scanner.tokens()
    newlines = [at for at, char in enumerate(text) if char == "\n"]
    found = []
    for token, end in zip(scanner.out, scanner.ends):
        start = max(end - len(token), 0)
        found.append(Token(token, start, end, bisect.bisect_left(newlines, start) + 1))
    return found


def pairs(found):
    """The closing bracket of each opening one, a template hole's `${` piece included.

    Parameters: found (list of Token) as `tokens` gives them.
    Returns: dict mapping the index of each `(`, `[`, `{` and template piece ending in `${` to the index of its closer; an
    opener that never closes is not a key.
    """
    stack, closing = [], {}
    for index, token in enumerate(found):
        if token.text in _OPENERS or (len(token.text) > 1 and token.text.endswith("${")):
            stack.append(index)
        elif token.text in _CLOSERS and stack:
            closing[stack.pop()] = index
    return closing


def arguments(found, closing, opener):
    """The arguments of the call whose `(` is at index `opener`.

    Parameters: found, closing as `tokens` and `pairs` give them; opener (int) index of the opening parenthesis.
    Returns: list of (first, stop) token ranges, one per argument split at the top-level commas; empty when the parenthesis
    never closes or holds nothing.
    """
    end = closing.get(opener)
    if end is None:
        return []
    spans, first, index = [], opener + 1, opener + 1
    while index < end:
        if found[index].text == ",":
            spans.append((first, index))
            first = index + 1
        index = closing[index] + 1 if index in closing else index + 1
    if first < end:
        spans.append((first, end))
    return spans
