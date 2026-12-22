"""Processes a program starts by a literal name: `Process.Start("tool.exe")` and `ProcessStartInfo` in C#,
`subprocess.run([...])` and `os.system` in Python, `child_process` calls in JavaScript, `new ProcessBuilder(...)` and
`Runtime.getRuntime().exec(...)` in Java, `exec.Command(...)` in Go.

Only a name written as a string literal is followed; a path built at run time stays unseen. A literal names a project
file when it is a script (`.ps1`, `.py`, `.js`, `.bat`, `.cmd`, `.sh`) found by its path next to the caller, from the
project root or by a basename no other file shares, or an `.exe` whose name is the folder of a C# program."""
import bisect
import io
import posixpath
import re
import tokenize

SCRIPTS = (".ps1", ".psm1", ".py", ".js", ".mjs", ".cjs", ".bat", ".cmd", ".sh")
_HEADS = {
    ".cs": re.compile(r"\b(?:Process\.Start|new\s+ProcessStartInfo|FileName\s*=|Arguments\s*=)"),
    ".py": re.compile(r"\b(?:subprocess\.(?:run|Popen|call|check_call|check_output)|os\.(?:system|startfile|popen))\s*\("),
    ".java": re.compile(r"\b(?:new\s+ProcessBuilder|Runtime\s*\.\s*getRuntime\s*\(\s*\)\s*\.\s*exec)\s*\("),
    ".go": re.compile(r"\bexec\.Command(?:Context)?\s*\("),
}
_JS_CALLS = r"(?:spawn|spawnSync|exec|execSync|execFile|execFileSync)\s*\("
_CHILD_PROCESS = r"""['"](?:node:)?child_process['"]"""
_JS_ALIASES = re.compile(r"(?:\b(?:const|let|var)\s+([\w$]+)\s*=\s*require\(\s*" + _CHILD_PROCESS + r"\s*\)"
                         r"|\bimport\s+(?:\*\s+as\s+)?([\w$]+)\s+from\s+" + _CHILD_PROCESS + ")")
_LITERAL = re.compile(r'@?"((?:[^"\\\n]|\\.)*)"|\'((?:[^\'\\\n]|\\.)*)\'')
_WORD = re.compile(r'"[^"]*"|\'[^\']*\'|\S+')
_PREFIX = re.compile(r"(?:[rRbBfFuU]{1,2}|\$@?|@\$)(?=['\"])")
_CODE = re.compile(r"[^\s,()\[\]{}'\";=]+(\s*=(?!=))?")
_CONSTRUCTOR = {"new", "ProcessStartInfo"}
_CHAINS = {"&&", "||", "|", ";"}
_INTERPRETER = re.compile(r"(?:python[\d.]*|py|node|pwsh|powershell|cmd|bash|sh)(?:\.exe)?")
_ENV = re.compile(r"env(?:\.exe)?")
_VALUE_OPTIONS = {"-W", "-X", "-w", "-r", "--require", "--import", "--loader", "--experimental-loader"}
_VALUE_OPTIONS_ANY_CASE = {"-executionpolicy", "-windowstyle", "-version", "-workingdirectory", "-configurationname",
                           "-inputformat", "-outputformat"}
_CODE_OPTIONS = {"-c", "-m", "--eval", "--print"}
_CODE_OPTIONS_ANY_CASE = {"-command", "-encodedcommand", "-ec"}
_INERT = re.compile(r"//[^\n]*|/\*[\s\S]*?\*/|" + _LITERAL.pattern)
_INERT_TOKENS = {getattr(tokenize, name) for name in ("STRING", "COMMENT", "FSTRING_MIDDLE", "TSTRING_MIDDLE")
                 if hasattr(tokenize, name)}
_FILE_NAME = re.compile(r'FileName\s*=\s*(@?"(?:[^"\\\n]|\\.)*")')
_JS_COMMENT =re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
_COMMENTS = {".py": re.compile(r"#[^\n]*"), ".js": _JS_COMMENT, ".mjs": _JS_COMMENT, ".cjs": _JS_COMMENT}
_ENTRY_NAMES =("<script>", "<top-level>", "<module>")


def _head(extension, text):
    """The regex that finds the process-starting calls of a file, or None for a language without one.

    A JavaScript `exec(`/`spawn(` counts on `child_process`, on a name the file binds to it, or bare (a destructured
    import); on any other receiver (`/x/.exec(`) it is not a process call.
    """
    if extension not in (".js", ".mjs", ".cjs"):
        return _HEADS.get(extension)
    receivers = ["child_process"] + [re.escape(name) for found in _JS_ALIASES.findall(text) for name in found if name]
    return re.compile(r"(?<![\w$.])(?:(?:" + "|".join(receivers) + r")\s*\.\s*)?" + _JS_CALLS
                      + r"|\brequire\(\s*" + _CHILD_PROCESS + r"\s*\)\s*\.\s*" + _JS_CALLS)


def _statement(text, start, enclosed=False, extension=""):
    """The text from start to the `;` or line end that closes the statement, parentheses and brackets kept whole and
    the comments of the language (`#` in Python, `//` and `/* */` in JavaScript) left out.

    When start is inside a call's parentheses (enclosed), the statement runs across lines to the matching `)`.
    """
    comments = _COMMENTS.get(extension)
    depth, index, kept, piece = 0, start, [], start
    while index < len(text):
        char = text[index]
        if char in "\"'":
            literal = _LITERAL.match(text, index)
            if literal:
                index = literal.end()
                continue
        comment = comments.match(text, index) if comments and char in "#/" else None
        if comment:
            kept.append(text[piece:index])
            index = piece = comment.end()
            continue
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth < 0:
                break
        elif char == ";" and depth <= 0:
            break
        elif char == "\n" and depth <= 0 and not enclosed:
            break
        index += 1
    return " ".join(kept + [text[piece:index]])


def _file_like(word):
    return word.lower().endswith(SCRIPTS + (".exe",))


def _elements(statement):
    """The statement as a list of elements, each a list of (is_literal, word) pairs.

    Commas and brackets end an element. A string literal contributes its whitespace-separated words, one element each
    after the first; any other run of code is one non-literal word, except a `name =` (a keyword or property name) and
    the `new ProcessStartInfo` of a C# constructor, which are dropped.
    """
    elements, current, index = [], [], 0

    def close():
        nonlocal current
        if current:
            elements.append(current)
        current = []

    while index < len(statement):
        char = statement[index]
        prefix = _PREFIX.match(statement, index)
        if prefix:
            index = prefix.end()
            continue
        literal = _LITERAL.match(statement, index) if char in "\"'@" else None
        if literal:
            raw = literal.group(1) if literal.group(1) is not None else literal.group(2)
            for number, word in enumerate(_WORD.findall(raw.replace("\\\\", "/").replace("\\", "/"))):
                if number:
                    close()
                word = word.strip("\"'")
                chained = len(word) > 1 and word.endswith(";")
                current.append((True, word[:-1] if chained else word))
                if chained:
                    close()
                    elements.append([(True, ";")])
            index = literal.end()
        elif char in ",()[]{};":
            close()
            index += 1
        else:
            code = _CODE.match(statement, index)
            if not code:
                index += 1
                continue
            index = code.end()
            if not code.group(1) and code.group(0) not in _CONSTRUCTOR:
                current.append((False, code.group(0)))
    close()
    return elements


def _after_program(word, found):
    """The state that follows a program word: it is recorded when it names a file, and an interpreter expects a script
    next, `env` another program."""
    if _file_like(word):
        found.append(word)
    name = posixpath.basename(word.lower())
    if _ENV.fullmatch(name):
        return "env"
    return "script" if _INTERPRETER.fullmatch(name) else "skip"


def _after_option(word):
    """The state that follows an interpreter option: `skip` for one whose value is code or a module, `value` for one
    that takes the next word, `script` for any other."""
    if word in _CODE_OPTIONS or word.lower() in _CODE_OPTIONS_ANY_CASE:
        return "skip"
    if word in _VALUE_OPTIONS or word.lower() in _VALUE_OPTIONS_ANY_CASE:
        return "value"
    return "script"


def _names(statement):
    """Words of the string literals of a statement that name a project file the program it starts runs.

    The first element is the program. When it is a literal, only it counts, plus the script a known interpreter runs: the
    first word that is not an option nor the value of one (`python -W ignore tools/build.py`, `pwsh -File tools/x.ps1`,
    `cmd /c x.bat`); `-c`, `-m` and `-Command` end the search. `env` before an interpreter is transparent. Every other
    literal is data for that program. `&&`, `||`, `|` and `;` inside a command string start the next program. When the
    program is computed (`[sys.executable, ...]`, `[tool, ...]`), any literal that looks like a file counts.
    """
    elements = _elements(statement)
    if not elements or not all(is_literal for is_literal, _ in elements[0]):
        return [word for element in elements for is_literal, word in element if is_literal and _file_like(word)]
    found, state = [], "program"
    for element in elements:
        literals = [word for is_literal, word in element if is_literal]
        word = literals[0] if len(element) == 1 and literals else None
        if word in _CHAINS:
            state = "program"
        elif state in ("program", "env"):
            if word is None:
                state = "skip"
            elif state == "env" and (word.startswith("-") or "=" in word):
                continue
            else:
                state = _after_program(word, found)
        elif state == "value":
            state = "script"
        elif state == "script":
            if word is not None and word.startswith("-"):
                state = _after_option(word)
            elif word is None or word.lower() not in ("/c", "/k", "&"):
                found += literals[-1:] if literals and _file_like(literals[-1]) else []
                state = "skip"
    return found


def _inert_spans(text, extension, newlines):
    """The (start, end) offsets, in order, of the strings and comments of a file, where a call is not code.

    Python is read with `tokenize`; a file it stops on keeps the spans found before the stop. Other languages use the
    literal and comment patterns of the statement reader.
    """
    if extension != ".py":
        return [match.span() for match in _INERT.finditer(text)]
    lines, spans = [0] + [at + 1 for at in newlines], []
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type in _INERT_TOKENS:
                (first, column), (last, end) = token.start, token.end
                spans.append((lines[first - 1] + column, lines[last - 1] + end))
    except (tokenize.TokenError, SyntaxError):
        pass
    return spans


def _inside(spans, offset):
    """Whether offset falls within one of the ordered, disjoint (start, end) spans."""
    index = bisect.bisect_right(spans, (offset, float("inf"))) - 1
    return index >= 0 and offset < spans[index][1]


def _program_of(text, match):
    """The `FileName` literal of the `ProcessStartInfo` that an `Arguments =` match belongs to, followed by a comma so
    it reads as the program of the arguments; empty when the object or its file name is not found."""
    start = text.rfind("ProcessStartInfo", 0, match.start())
    end = text.find(";", match.end())
    found = _FILE_NAME.search(text, start, len(text) if end < 0 else end) if start >= 0 else None
    return found.group(1) + ", " if found else ""


def _resolve(name, caller, files, programs):
    """The project file a literal names, or None when it is not there or more than one file fits."""
    lowered = name.lower().removeprefix("./")
    if lowered.endswith(".exe"):
        return programs.get(posixpath.basename(lowered)[:-4])
    for base in (posixpath.dirname(caller).lower(), ""):
        candidate = posixpath.normpath(posixpath.join(base, lowered))
        if candidate in files:
            return files[candidate]
    same = [path for key, path in files.items() if posixpath.basename(key) == posixpath.basename(lowered)]
    return same[0] if len(same) == 1 else None


def _programs(sources):
    """Executable stem -> the entry file of the C# program that is built in the folder of that name."""
    found = {}
    for path in sources:
        if path.lower().endswith(".cs") and posixpath.basename(path).lower() == "program.cs":
            found.setdefault(posixpath.basename(posixpath.dirname(path)).lower(), path)
    return found


def _entry_symbol(symbols, path):
    own = [s for s in symbols if s["path"] == path]
    named = next((s for s in own if s["name"] in _ENTRY_NAMES), None)
    return named or next((s for s in own if s["name"].split(".")[-1] in ("Main", "main")
                          and s["kind"] in ("function", "method")), None)


def _enclosing(symbols, path, line):
    inside = [s for s in symbols if s["path"] == path and s["kind"] in ("function", "method", "constructor", "property")
              and s["start_line"] <= line <= s["end_line"]]
    return min(inside, key=lambda s: s["end_line"] - s["start_line"], default=None)


def analyze(sources, symbols):
    """Process-start relations of the files in sources.

    Parameters: sources (dict) path -> text; symbols (list) graph symbols of the snapshot.
    Returns: dict {"dependencies": [...], "calls": [...]}: a dependency of kind "process" from the file that starts the
    process to the file it runs (resolution "resolved"), and a call of kind "process" from the function that starts it
    to the entry of the started file when that file has one.
    """
    files = {path.lower(): path for path in sources}
    programs = _programs(sources)
    dependencies, calls, seen = [], [], set()
    for path, text in sorted(sources.items()):
        extension = posixpath.splitext(path)[1].lower()
        head = _head(extension, text)
        if head is None:
            continue
        matches = list(head.finditer(text))
        if not matches:
            continue
        newlines = [m.start() for m in re.finditer("\n", text)]
        inert = _inert_spans(text, extension, newlines)
        for match in matches:
            if _inside(inert, match.start()):
                continue
            line = bisect.bisect_left(newlines, match.start()) + 1
            start = text.rfind("\n", 0, match.start()) + 1
            if text[start:match.start()].lstrip().startswith(("//", "#", "*", "/*")):
                continue
            statement = _statement(text, match.end(), enclosed=match.group().endswith("("), extension=extension)
            if match.group().startswith("Arguments"):
                statement = _program_of(text, match) + statement
            for name in _names(statement):
                target = _resolve(name, path, files, programs)
                if target is None or target == path or (path, target) in seen:
                    continue
                seen.add((path, target))
                dependencies.append({"source": path, "target": target, "specifier": name, "line": line,
                                     "kind": "process", "resolution": "resolved"})
                source, entry = _enclosing(symbols, path, line), _entry_symbol(symbols, target)
                if source and entry:
                    calls.append({"source": source["id"], "target": entry["id"], "line": line, "kind": "process",
                                  "resolution": "static"})
    return {"dependencies": dependencies, "calls": calls}
