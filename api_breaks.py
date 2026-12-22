"""The public functions that a release would break for their users: those removed or given another signature since the latest
tag, each with the callers outside the file that defined it.

The diff against the tag, the removed functions and the changed signatures are those `pr_impact` builds for a pull request,
restricted to public names (`release_notes._public`). With `languages`, the files read are those of the languages named and
the exported functions of JavaScript and TypeScript files join the Python ones. Nothing is written, tagged or published.
"""
import functools
import os
import posixpath
import re

import affected_tests
import api_surface
import code_graph
import cross_project_search
import doc_check
import doc_scope
import indexer
import pr_impact
import project_admission
import project_identity
import release_notes
import removed_callers
import signature_preview
import structural_search

DEFAULT_LIMIT = 30
LANGUAGES = {**structural_search.LANGUAGES, "csharp": doc_check.CSHARP, "java": doc_check.JAVA, "go": doc_check.GO}
SURFACE_LANGUAGES = ("java", "go")
SCRIPT_LANGUAGES = ("javascript", "typescript")

RULE = ("Compared with the latest tag reachable from HEAD, working tree included: a public function (no private segment in "
        "its name) is `removed` when a changed code file no longer defines its name (a rename counts), and `resigned` when "
        "the file still defines it once with other parameters, order, defaults or return annotation. `callers` are the calls "
        "the code graph found in other files, by definition or by name, plus the imports of a removed name and the calls a "
        "removed function leaves in its own file; a function nothing calls is listed with no caller. Static analysis: a call "
        "through a framework, a string or a name built at run time is not seen, and only the first "
        f"{pr_impact.MAX_CHECKED_FILES} changed files are read.")
SCRIPT_RULE = ("For JavaScript and TypeScript a function counts when it is exported (`export function`, `export const f = "
               "(...) =>`, `export default function`, a later `export { name }` or `export { name as alias }` list, "
               "`export default name`, or CommonJS `module.exports = { a, b }`, `module.exports.name = ...` and "
               "`exports.name = ...`, `module.exports = name`; an anonymous function or arrow assigned to `module.exports` or "
               "exported by default is named `default`; and the methods of an object literal that is exported "
               "(`export const api = { g(h) {} }`, `export default { g(h) {} }`, `module.exports = { g(h) {} }`, or an object "
               "exported later by name, `const api = { g(h) {} }; export { api }`)): it is `removed` when the file no longer "
               "exports its name (an alias is the name), and `resigned` when the parameters (destructured ones included) or "
               "the return annotation differ; a changed body is not a change. Class methods and functions that are not "
               "exported are not part of the API. Re-exports (`export * from './x'`, `export { a } from './x'`) are followed "
               "one level: the target is read in the same project at the tag and now (a relative path with or without its "
               "extension, a `.js` path for a `.ts` file, the index file of a folder) and the names it passes on are compared "
               "as exports of the file; a target that cannot be read (a package, an alias, a missing or unparsable file) or "
               "that re-exports again is named in the note. A name imported from another module and exported by list is a "
               "re-export, named in the note, not a removed function.")
CSHARP_RULE = ("For C# a function counts when it is a public method, constructor or operator or protected member of a public type, as the C# "
               "reader sees it, overrides excluded (a method that becomes an override is listed as `removed`): it is `removed` when the file no "
               "longer offers its name outside the assembly (a method made private or internal counts), and `resigned` when its "
               "parameters or return type differ (a modifier alone is not a change). Properties and types are not compared, and internal types are not part of the API.")
CROSS_RULE = ("With `projects`, the code graph of every other registered project (or the registered projects among the folders listed; "
              "a folder that is not one is named as skipped) is read too, and "
              "`other_projects` lists the calls in it that name a removed or re-signed function: by name only, as an unresolved call "
              "that is bare or reached through a module or object, so a call through a framework, a string, an import or a name "
              "built at run time is not seen and a function of the same name in that project can be listed by mistake; a "
              "project without a readable index is named with the reason and is never indexed by this call.")
JAVA_RULE = ("For Java a method counts when it is public or protected, or a member of an interface, in a type that is public or "
             "protected at every level, and is not an `@Override`: it is `removed` when the file no longer offers that name with "
             "those parameter types publicly (a method made private or package-private, or given other parameter types, counts), "
             "and `resigned` when its return type differs; an annotation, a modifier or a parameter name alone is not a change. "
             "Package-private types, fields and types are not compared.")
GO_RULE = ("For Go a function or method counts when it is exported, in a package other than `main` and outside `_test.go` files, "
           "leaving out the methods Go interfaces make common (`Error`, `Read`, `ServeHTTP`, `String`, `Write`, `Unwrap`, and "
           "`Len`, `Less` and `Swap` of a sortable type): it is `removed` when the file no longer defines its name, and `resigned` "
           "when its parameter types, type parameters or results differ; a parameter name alone is not a change. Types, constants "
           "and variables are not compared.")
MAX_SITES = 5
NO_TAG = "The repository has no tag, so there is no release to compare the public API with."


def _latest_tag(root):
    """The latest tag reachable from HEAD, None when the repository has none.

    Raises: ValueError when the folder is not a git repository.
    """
    affected_tests._git(root, "rev-parse", "--git-dir")
    try:
        return affected_tests._git(root, "describe", "--tags", "--abbrev=0").strip()
    except ValueError:
        return None


_EXPORTED = re.compile(r"\s*export\s+(?:default\s+)?(?:async\s+)?(?:function\*?\s*(\w+)?|(?:const|let|var)\s+(\w+))")
_OPENERS, _CLOSERS = "([{", ")]}"
_QUOTES = "'\"`"
_TYPE_BRACE_PREVIOUS = (":", "|", "&", ",", "?", "=>")


def _languages(languages):
    """The languages asked for, in the order given.

    Raises: ValueError when `languages` is not a non-empty list of the names `LANGUAGES` holds.
    """
    accepted = ", ".join(LANGUAGES)
    if not isinstance(languages, list) or not languages:
        raise ValueError(f"languages must be a non-empty list of: {accepted}.")
    unknown = [item for item in languages if not isinstance(item, str) or item not in LANGUAGES]
    if unknown:
        raise ValueError(f"languages: unknown value {unknown[0]!r}; use one or more of: {accepted}.")
    return list(dict.fromkeys(languages))


def _arrow_follows(text, index):
    """Whether another `=>` comes at bracket depth 0 from `index` before a body brace or a `;`."""
    depth = 0
    while index < len(text):
        char = text[index]
        if char in _QUOTES:
            index = signature_preview.string_end(text, index)
        elif char in _OPENERS:
            if depth == 0 and char == "{":
                return False
            depth += 1
        elif char in _CLOSERS:
            depth -= 1
        elif depth == 0 and char == ";":
            return False
        elif depth == 0 and text.startswith("=>", index):
            return True
        index += 1
    return False


def _signature(lines, function):
    """The text of an exported function from its keyword to the end of its parameter list and return annotation.

    The scan finds the parameter list (the first `(` outside any bracket) and then the body: the first `{` or arrow outside
    any bracket that does not belong to the return type. A `{` right after `:`, `|`, `&`, `,` or `?` opens an object type,
    `<...>` holds braces and arrows of the type, and an arrow in the return type of a `function` declaration, or one that
    is followed by the arrow of an arrow function, is a function type.
    """
    text = "\n".join(lines[function["start"] - 1:function["end"]])
    depth = angle = 0
    params = after_params = in_type = declaration = False
    type_start = previous = ""
    index = 0
    while index < len(text):
        char = text[index]
        if char in _QUOTES:
            index = signature_preview.string_end(text, index) + 1
            previous = char
            continue
        top = depth == 0 and angle == 0
        if text.startswith("=>", index):
            if top and not (in_type and (declaration or type_start in "(<" and _arrow_follows(text, index + 2))):
                return text[:index]
            previous, index = "=>", index + 2
            continue
        if char.isspace():
            index += 1
            continue
        if after_params and char not in ":{":
            return text[:index]
        after_params = False
        if char in _OPENERS:
            if top and char == "{" and (not in_type or previous not in _TYPE_BRACE_PREVIOUS):
                return text[:index]
            if top and char == "(" and not params:
                params, declaration = True, re.search(r"\bfunction\b", text[:index]) is not None
            depth += 1
        elif char in _CLOSERS:
            depth -= 1
            after_params = params and depth == 0 and not in_type
        elif depth == 0 and char == "<":
            angle += 1
        elif depth == 0 and char == ">" and angle:
            angle -= 1
        elif top and char == ":" and params and not in_type:
            in_type, type_start = True, ""
            previous, index = char, index + 1
            continue
        if in_type and not type_start:
            type_start = char
        previous = char
        index += 1
    return text


_LATE_LIST = re.compile(r"^[ \t]*export\s*\{([^}]*)\}(\s*from\b)?", re.M)
_LATE_DEFAULT = re.compile(r"^[ \t]*export\s+default\s+([\w$]+)[ \t]*;?[ \t]*$", re.M)
_REEXPORT_STATEMENT = re.compile(r"^[ \t]*export\s*(?:\*(?:\s+as\s+([\w$]+))?|\{([^}]*)\})\s*from\s*(['\"])([^'\"]+)\3", re.M)
_DEFAULT_LITERAL = re.compile(r"\bexport\s+default\s*\{")
_LITERAL_BINDING = re.compile(r"\b(?:const|let|var)\s+([\w$]+)\s*(?::[^=;{]+)?=\s*\{")
_ANONYMOUS = re.compile(r"^[ \t]*(?:export[ \t]+default|module\.exports[ \t]*=)[ \t]*(?:async[ \t]+)?"
                        r"(?:function\b[ \t]*\*?[ \t]*([\w$]*)[ \t]*[(<]|\(|[\w$]+[ \t]*=>)", re.M)
_DEFAULT_NAME = re.compile(r"^[ \t]*export[ \t]+default[ \t]+(?:async[ \t]+)?(?:function\*?[ \t]*([\w$]+)|([\w$]+)[ \t]*;?[ \t]*$)", re.M)
_IMPORT_EQUALS = re.compile(r"^[ \t]*import\s+([\w$]+)\s*=\s*require\s*\(", re.M)
_SCRIPT_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")
_SOURCE_OF_COMPILED = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}
_COMMONJS_OBJECT = re.compile(r"\bmodule\.exports\s*=\s*\{")
_COMMONJS_MEMBER = re.compile(r"^[ \t]*(?:module\.)?exports\.([\w$]+)[ \t]*=[ \t]*(?:([\w$]+)[ \t]*;?[ \t]*$)?", re.M)
_LIST_ENTRY = re.compile(r"([\w$]+)(?:\s+as\s+([\w$]+))?")
_OBJECT_ENTRY = re.compile(r"([\w$]+)(?:\s*:\s*([\w$]+))?")
_NOT_NAMES = {"function", "class", "async"}
_COMMENT_SPACE = re.compile(r"[^\n]")
_IMPORT = re.compile(r"^[ \t]*import\s+([^'\";]+?)\s+from\s*['\"]", re.M)
_REQUIRE = re.compile(r"\b(?:const|let|var)\s+(\{[^}]*\}|[\w$]+)\s*=\s*(?:await\s+)?(?:require|import)\s*\(")
_BRACED = re.compile(r"\{([^}]*)\}")
_LITERAL_EXPORT = re.compile(r"\bexport\s+(?:const|let|var)\s+[\w$]+\s*(?::[^=;{]+)?=\s*\{")
_LITERAL_METHOD = re.compile(r"(?:async\s+)?\*?\s*([\w$]+)\s*(?:\(|:\s*(?:async\s+)?(?:function\b|\(|[\w$]+\s*=>))")
_COMMONJS_NAME = re.compile(r"^[ \t]*module\.exports[ \t]*=[ \t]*([\w$]+)[ \t]*;?[ \t]*$", re.M)
UNRESOLVED_NOTE = ("{rel} re-exports from {specs}, which could not be read as a script file of the project at the tag or now "
                   "(a package, an alias, a path outside the project, a missing or unparsable file), so the names it passes "
                   "on from there are not compared.")
NESTED_NOTE = ("{rel} re-exports from {specs}, which re-exports from other modules too: the second level is not followed, so "
               "the names it passes on are not compared.")
NAMESPACE_NOTE = "{rel} re-exports a namespace (`export * as name from`), whose members are not compared."
IMPORTED_NOTE = ("{rel} exports {names} imported from another module (a re-export), which is not followed, so the "
                 "{noun} not compared.")


def _entries(text, brace):
    """The comma-separated entries between the `{` at `brace` and its closing `}`, split at bracket depth 0, as
    [(offset in `text`, entry text)]."""
    entries, depth, start, index = [], 0, brace + 1, brace
    while index < len(text):
        char = text[index]
        if char in _QUOTES:
            index = signature_preview.string_end(text, index)
        elif char in _OPENERS:
            depth += 1
        elif char in _CLOSERS:
            depth -= 1
            if depth == 0:
                entries.append((start, text[start:index]))
                break
        elif char == "," and depth == 1:
            entries.append((start, text[start:index]))
            start = index + 1
        index += 1
    return entries


def _without_comments(text):
    """`text` with every comment replaced by spaces, newlines kept, so a scan by text neither reads an export a comment
    names nor loses the line numbers."""
    out, index = [], 0
    while index < len(text):
        if text[index] in _QUOTES:
            end = min(signature_preview.string_end(text, index) + 1, len(text))
        elif text.startswith("//", index):
            end = text.find("\n", index)
            end = len(text) if end < 0 else end
            out.append(" " * (end - index))
            index = end
            continue
        elif text.startswith("/*", index):
            end = text.find("*/", index + 2)
            end = len(text) if end < 0 else end + 2
            out.append(_COMMENT_SPACE.sub(" ", text[index:end]))
            index = end
            continue
        else:
            end = index + 1
        out.append(text[index:end])
        index = end
    return "".join(out)


def _imported(text):
    """The names a script text binds from other modules, by `import` or by `require`."""
    names = set()
    for match in _IMPORT.finditer(text):
        clause = match.group(1)
        for group in _BRACED.findall(clause):
            for entry in group.split(","):
                parsed = _LIST_ENTRY.fullmatch(re.sub(r"^type\s+", "", entry.strip()))
                if parsed:
                    names.add(parsed.group(2) or parsed.group(1))
        names.update(re.findall(r"[\w$]+", _BRACED.sub("", clause)))
    names.update(match.group(1) for match in _IMPORT_EQUALS.finditer(text))
    for match in _REQUIRE.finditer(text):
        clause = match.group(1)
        if clause.startswith("{"):
            for entry in clause[1:-1].split(","):
                parsed = _OBJECT_ENTRY.fullmatch(entry.strip())
                if parsed:
                    names.add(parsed.group(2) or parsed.group(1))
        else:
            names.add(clause)
    return names - {"as", "type"}


def _literal_entry(text, offset, entry):
    """The export of one entry of an exported object literal when it holds a function (`g(h) {}`, `g: (h) => h`,
    `g: function () {}`): (name, name, line of the entry, the entry's text from its name), else None."""
    parsed = _LITERAL_METHOD.match(entry.lstrip())
    if not parsed:
        return None
    skipped = len(entry) - len(entry.lstrip())
    return parsed.group(1), parsed.group(1), text.count("\n", 0, offset + skipped) + 1, entry.lstrip()


def _late_exports(text):
    """The exports a file makes apart from the declaration: [(exported name, local function name or None, line, text of the
    entry or None)]. The local name is None when the function is written in the assignment itself, on `line`; an entry of an
    exported object literal carries its own text, which holds its signature, and is the function of that name on `line`.

    Parameters: text (str) the file's text without comments.
    """
    found = []
    for match in _LATE_LIST.finditer(text):
        if match.group(2):
            continue
        for entry in match.group(1).split(","):
            parsed = _LIST_ENTRY.fullmatch(entry.strip())
            if parsed:
                local, alias = parsed.groups()
                found.append((alias if alias and alias != "default" else local, local, 0, None))
    found += [(match.group(1), match.group(1), 0, None) for pattern in (_LATE_DEFAULT, _COMMONJS_NAME)
              for match in pattern.finditer(text) if match.group(1) not in _NOT_NAMES]
    named = {local for _name, local, _line, _entry in found if local}
    literals = [*_COMMONJS_OBJECT.finditer(text), *_DEFAULT_LITERAL.finditer(text), *_LITERAL_EXPORT.finditer(text),
                *(match for match in _LITERAL_BINDING.finditer(text) if match.group(1) in named)]
    for match in literals:
        for offset, entry in _entries(text, match.end() - 1):
            parsed = _OBJECT_ENTRY.fullmatch(entry.strip())
            if parsed:
                found.append((parsed.group(1), parsed.group(2) or parsed.group(1), 0, None))
            elif method := _literal_entry(text, offset, entry):
                found.append(method)
    for match in _COMMONJS_MEMBER.finditer(text):
        found.append((match.group(1), match.group(2), text.count("\n", 0, match.start()) + 1, None))
    found += [(match.group(1) or "default", None, text.count("\n", 0, match.start()) + 1, None)
              for match in _ANONYMOUS.finditer(text)]
    return found


def _reexported(text):
    """The names a script text exports by list or by `module.exports` that it imported from another module, in order."""
    clean = _without_comments(text)
    imported = _imported(clean)
    return list(dict.fromkeys(name for name, local, _line, _entry in _late_exports(clean) if local in imported))


def _exports(rel, text, symbols):
    """The exported functions of one script file: {name: [signature hash]} (a list longer than one is an overload).

    A function is exported by its declaration (`export function f`, `export const f = ...`) or by a later `export { f }`,
    `export { f as g }`, `export default f`, `module.exports = f`, `module.exports = { f }`, `module.exports.f = ...`,
    `exports.f = ...` or a method of an exported object literal (`export const api = { f() {} }`); an aliased export is
    named by its alias.
    """
    lines = text.split("\n")
    functions = doc_check.functions(rel, text, symbols)
    found, seen = {}, set()

    def add(name, function, entry=None):
        if (name, function["start"]) not in seen:
            seen.add((name, function["start"]))
            signed = _signature(entry.split("\n"), {"start": 1, "end": entry.count("\n") + 1}) if entry else _signature(lines, function)
            found.setdefault(name, []).append(doc_scope.signature_hash(signed))

    for function in functions:
        declared = _EXPORTED.match(function["signature"])
        if declared and (declared.group(1) or declared.group(2) or "default") == function["name"]:
            add(function["name"], function)
    for exported, local, line, entry in _late_exports(_without_comments(text)):
        for function in functions:
            if function["name"] == local and (entry is None or function["start"] == line) \
                    or local is None and function["start"] == line:
                add(exported, function, entry)
    return found


def _analyzed(paths, texts):
    """The analyzer symbols of each non-empty text of script files, keyed by the text's position, and the positions of the
    non-empty texts that could not be parsed.

    Parameters: paths (list of str) the file of each text; texts (list of str or None).
    Raises: RuntimeError when the analyzer could not run.
    """
    names = {index: f"v{index}/{os.path.basename(paths[index])}" for index, text in enumerate(texts) if text}
    if not names:
        return {}, []
    analysis = code_graph._javascript_graph({name: texts[index] for index, name in names.items()})
    if analysis.get("retryable"):
        reasons = "; ".join(item["reason"] for item in analysis.get("diagnostics") or [])
        raise RuntimeError(f"The JavaScript/TypeScript analyzer could not read {paths[0]}: {reasons or 'no answer'}.")
    parsed = set(analysis.get("parsed") or [])
    symbols = {index: [symbol for symbol in analysis.get("symbols") or [] if symbol.get("path") == name]
               for index, name in names.items() if name in parsed}
    return symbols, [index for index, name in names.items() if name not in parsed]


def _script_symbols(rel, texts):
    """The analyzer symbols of each non-empty text of one script file, keyed by the text's position, and the reason a text
    could not be read ("" when all were).

    Raises: RuntimeError when the analyzer could not run.
    """
    symbols, failed = _analyzed([rel] * len(texts), texts)
    if failed:
        return {}, f"{rel} could not be parsed, so its exported functions were not compared."
    return symbols, ""


def _reexports(text):
    """The `export { a, b as c } from 'x'` and `export * from 'x'` statements of a script text without comments, in order:
    [{"spec", "star" (bool), "namespace" (bool, `export * as name from`), "entries": [(name in the module, name exported)]}]."""
    links = []
    for match in _REEXPORT_STATEMENT.finditer(text):
        namespace, braced, _quote, spec = match.groups()
        entries = []
        for entry in (braced or "").split(","):
            parsed = _LIST_ENTRY.fullmatch(entry.strip())
            if parsed:
                entries.append((parsed.group(1), parsed.group(2) or parsed.group(1)))
        links.append({"spec": spec, "star": braced is None, "namespace": bool(namespace), "entries": entries})
    return links


def _candidates(rel, spec):
    """The project paths the relative module specifier `spec` of file `rel` may name, most likely first; none for a package,
    an alias or a path above the project."""
    if not spec.startswith("."):
        return []
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(rel), spec))
    if joined.startswith(".."):
        return []
    stem, ext = posixpath.splitext(joined)
    paths = [joined] if ext in _SCRIPT_SUFFIXES else []
    paths += [stem + source for source in _SOURCE_OF_COMPILED.get(ext, ())]
    return paths + [joined + suffix for suffix in _SCRIPT_SUFFIXES] + [f"{joined}/index{suffix}" for suffix in _SCRIPT_SUFFIXES]


def _module_text(root, base, rel, spec, now):
    """The (project path, text) of the script file the relative `spec` of `rel` names, in the working tree (`now`) or at the
    revision `base`; None when it names no readable file."""
    for path in _candidates(rel, spec):
        try:
            if now:
                with open(os.path.join(root, *path.split("/")), encoding="utf-8") as stream:
                    return path, stream.read()
            return path, affected_tests._git(root, "show", f"{base}:./{path}")
        except (OSError, UnicodeDecodeError, ValueError):
            continue
    return None


@functools.lru_cache(maxsize=32)
def _target_exports(path, text):
    """The exports of a re-exported module: (exports as `_exports` gives them, the name its default function is exported
    under or None, whether it re-exports from other modules too); None when it cannot be parsed. An empty file exports
    nothing."""
    if not text:
        return {}, None, False
    symbols, problem = _script_symbols(path, [text])
    if problem:
        return None
    exports = _exports(path, text, symbols[0])
    clean = _without_comments(text)
    match = _DEFAULT_NAME.search(clean)
    default = match and (match.group(1) or match.group(2))
    default = default if default in exports else "default" if "default" in exports else None
    return exports, default, bool(_reexports(clean))


def _followed(root, base, rel, text, now):
    """What the re-export statements of a script file's text pass on, read in the target files one level deep.

    Parameters: root (str) project folder; base (str) git revision; rel (str) the file; text (str or None); now (bool) read the
    targets in the working tree, else at `base`.
    Returns: tuple (list of (specifier, whether it is `export *`, {exported name: [signature hash]}) per statement; specifiers
    that could not be read; specifiers whose module re-exports from others too; whether a namespace was re-exported). `export *`
    leaves out the target's default function.
    """
    links = _reexports(_without_comments(text)) if text else []
    targets, lost, nested, passed = {}, [], [], []
    for spec in dict.fromkeys(link["spec"] for link in links if not link["namespace"]):
        read = _module_text(root, base, rel, spec, now)
        targets[spec] = _target_exports(*read) if read else None
        if targets[spec] is None:
            lost.append(spec)
        elif targets[spec][2]:
            nested.append(spec)
    for link in links:
        if targets.get(link["spec"]) is None:
            continue
        exports, default, _deep = targets[link["spec"]]
        if link["star"]:
            names = {name: signed for name, signed in exports.items() if name != default}
        else:
            names = {exported: exports[default if name == "default" else name] for name, exported in link["entries"]
                     if (default if name == "default" else name) in exports}
        passed.append((link["spec"], link["star"], names))
    return passed, lost, nested, any(link["namespace"] for link in links)


def _passed_on(passed, lost):
    """The exports the statements of `_followed` pass on, those of a module in `lost` left out; a name listed explicitly wins
    over `export *`."""
    found = {}
    for spec, star, names in sorted(passed, key=lambda item: item[1]):
        if spec not in lost:
            for name, signed in names.items():
                found.setdefault(name, signed)
    return found


def _script_pair(root, base, rel, before, after, unread):
    """The exports of a script file at the base and now, the names it still defines now and the names it now exports that it
    imported from another module; ({}, {}, set(), set()) when it cannot be parsed, and then its name is added to `unread`,
    which also gets the notes of what the file re-exports and could not be followed.

    The names passed on by `export { a } from` and `export * from` are read in the target files one level deep, at the base
    for the old exports and in the working tree for the new ones, and count as exports of the file.
    """
    symbols, problem = _script_symbols(rel, [before, after])
    if problem:
        unread.append(problem)
        return {}, {}, set(), set()
    passed_old, lost_old, nested_old, space_old = _followed(root, base, rel, before, False)
    passed_new, lost_new, nested_new, space_new = _followed(root, base, rel, after, True)
    lost = {*lost_old, *lost_new}
    for note, specs in ((UNRESOLVED_NOTE, [*lost_old, *lost_new]), (NESTED_NOTE, [*nested_old, *nested_new])):
        if specs:
            unread.append(note.format(rel=rel, specs=", ".join(f"`{spec}`" for spec in dict.fromkeys(specs))))
    if space_old or space_new:
        unread.append(NAMESPACE_NOTE.format(rel=rel))
    reexported = {text: _reexported(text) for text in (before, after) if text}
    names = list(dict.fromkeys(name for text in (before, after) if text for name in reexported[text]))
    if names:
        unread.append(IMPORTED_NOTE.format(rel=rel, names=", ".join(f"`{name}`" for name in names),
                                           noun="name is" if len(names) == 1 else "names are"))
    old = {**_passed_on(passed_old, lost), **(_exports(rel, before, symbols[0]) if before else {})}
    new = {**_passed_on(passed_new, lost), **(_exports(rel, after, symbols[1]) if after else {})}
    defined = {function["name"] for function in doc_check.functions(rel, after, symbols[1])} if after else set()
    return old, new, defined, set(reexported.get(after, ()))


def _script_removed(root, rel, before, after, pair):
    """`removed_callers.review` for the exports of one script file: the exported names the file no longer exports, whether
    it dropped the function or only its `export`. `pair` reads the file's exports, as `_script_pair` does."""
    old, new, defined, reexported = pair(rel, before, after)
    gone = [name for name in old if name not in new and name not in reexported]
    dropped = [(name, name) for name in gone if name not in defined]
    unexported = [(name, name) for name in gone if name in defined]
    parts = [removed_callers._findings(root, rel, group, after or "", removed) for group, removed in
             ((dropped, True), (unexported, False)) if group]
    return {"removed": gone, "findings": [item for part in parts for item in part["findings"]],
            "note": " ".join(dict.fromkeys(part["note"] for part in parts if part["note"]))}


def _script_resigned(root, rel, before, after, pair):
    """`removed_callers.signature_review` for the exports of one script file; `pair` is as in `_script_removed`."""
    old, new, _defined, _kept = pair(rel, before, after)
    changed = [name for name, signed in old.items()
               if len(signed) == 1 and len(new.get(name, ())) == 1 and new[name] != signed]
    if not changed:
        return {"changed": [], "findings": [], "note": ""}
    return {"changed": changed, **removed_callers._findings(root, rel, [(name, name) for name in changed], after, False)}


def _public_method(function):
    """Whether a C# declaration is a public method of a public type, the only kind of C# function the API holds."""
    return bool(function.get("required")) and function.get("kind") in ("function", "method")


def _by_language(languages, python, script, empty, csharp=None, surface=None):
    """A review that sends each file to the reader of its language and gives `empty` for a file of a language not asked for."""
    extensions = {language: LANGUAGES[language] for language in languages}
    scripts = tuple(ext for language in languages if language in SCRIPT_LANGUAGES for ext in extensions[language])
    surfaces = tuple(ext for language in languages if language in SURFACE_LANGUAGES for ext in extensions[language])

    def review(root, rel, before, after):
        if "python" in extensions and rel.endswith(extensions["python"]):
            return python(root, rel, before, after)
        if rel.endswith(scripts):
            return script(root, rel, before, after)
        if "csharp" in extensions and rel.endswith(extensions["csharp"]):
            return csharp(root, rel, before, after)
        if rel.endswith(surfaces):
            return surface(root, rel, before, after)
        return empty
    return review


def _unreadable(review, unread):
    """`review` that names a file the reader could not parse in `unread` and gives nothing for it, instead of failing the whole report."""
    def run(root, rel, before, after):
        try:
            return review(root, rel, before, after)
        except ValueError as exc:
            unread.append(str(exc))
            return {"removed": [], "changed": [], "findings": [], "note": ""}
    return run


def _tagged(review):
    """`review` with the file it was asked about added to its answer, which the answer does not carry."""
    def run(root, rel, before, after):
        return {**review(root, rel, before, after), "path": rel}
    return run


def _rows(answers, key):
    """One row per public function an answer names under `key`, with its callers (none when the graph found no call)."""
    rows = []
    for answer in answers:
        found = {item["name"]: item for item in answer["findings"]}
        for name in answer[key]:
            if release_notes._public(f"{answer['path']}::{name}"):
                rows.append(found.get(name) or {"name": name, "path": answer["path"], "callers": [], "total": 0,
                                                "also_defined_in": []})
    return sorted(rows, key=lambda row: (row["path"], row["name"]))


def _of_languages(changes, languages):
    """`changes` with only the changed code files whose extension belongs to one of `languages`: the test and other
    files are never reviewed, so they must not use up the cap on the files read."""
    suffixes = tuple(ext for language in languages for ext in LANGUAGES[language])
    return {**changes, "changed": {"code": [rel for rel in changes["changed"]["code"] if rel.endswith(suffixes)],
                                   "tests": [], "other": []}}


def _read(root, base, view_id, languages=None):
    """The removed and re-signed answers of every changed code file against `base`, and the notes of what was left out.
    With `languages`, only the files of those languages are read (the cap on the files read counts them alone), the script
    ones by their exports.

    Raises: RuntimeError when the code graph cannot be read.
    """
    changes = affected_tests.affected(root, base, pr_impact.ALL_ROWS, view_id)
    if languages:
        changes = _of_languages(changes, languages)
    changed_code = set(changes["changed"]["code"])
    versions = pr_impact._versions(root, base, changes)
    review, signature_review, unread = removed_callers.review, removed_callers.signature_review, []
    if languages:
        pair = functools.lru_cache(maxsize=None)(lambda rel, before, after: _script_pair(root, base, rel, before, after, unread))
        review = _by_language(languages, review, functools.partial(_script_removed, pair=pair),
                              {"removed": [], "findings": [], "note": ""},
                              functools.partial(removed_callers.review, visible=_public_method),
                              _unreadable(functools.partial(removed_callers.review, reader=api_surface.functions), unread))
        signature_review = _by_language(languages, signature_review, functools.partial(_script_resigned, pair=pair),
                                        {"changed": [], "findings": [], "note": ""},
                                        functools.partial(removed_callers.signature_review, visible=_public_method),
                                        _unreadable(functools.partial(removed_callers.signature_review, reader=api_surface.functions), unread))
    removed, problem = pr_impact._reviewed(root, versions, changed_code, _tagged(review), "removed", "removed functions")
    resigned, resigned_problem = pr_impact._reviewed(root, versions, changed_code, _tagged(signature_review), "changed",
                                                     "functions with a changed signature")
    if problem or resigned_problem:
        raise RuntimeError(problem or resigned_problem)
    notes = list(dict.fromkeys([*(answer["note"] for answer in removed + resigned if answer["note"]), *unread]))
    skipped = len({*changes["changed"]["code"], *changes["changed"]["tests"], *changes["changed"]["other"]}) - len(versions)
    if skipped > 0:
        notes.append(f"{skipped} changed file(s) were not compared (past the first {pr_impact.MAX_CHECKED_FILES} or not "
                     "UTF-8 text).")
    return removed, resigned, notes


def _skipped(project, root, reason):
    return {"project": project.get("name") or root if project else root, "root": root, "callers": [], "skipped": reason}


def _calls_in(project, root, rows):
    """The row of one other project: the calls by name there to the broken functions of `rows` ([(row, "removed" or
    "resigned")]), or why the project was not read."""
    if project is None:
        return _skipped(None, root, "not a registered project; register it to read its code graph.")
    junk = project_admission.junk_reason(project)
    if junk:
        return _skipped(project, root, f"this registered folder is not a usable project: {junk}.")
    info = indexer.info(root)
    if info.get("error"):
        return _skipped(project, root, f"its index cannot be read ({info['error']}).")
    if not info.get("chunks"):
        return _skipped(project, root, "it has no index yet; index it (project_manage action=index) to read its calls.")
    try:
        data = code_graph.build_current(root, None, shared=True)
    except (ValueError, RuntimeError) as exc:
        return _skipped(project, root, f"its code graph could not be read: {exc}")
    callers = []
    for row, kind in rows:
        sites = sorted(removed_callers.calls_by_name(data, row["name"], posixpath.splitext(posixpath.basename(row["path"]))[0]))
        if sites:
            callers.append({"name": row["name"], "path": row["path"], "kind": kind,
                            "sites": [{"path": path, "line": line} for path, line in sites[:MAX_SITES]], "total": len(sites)})
    note = removed_callers._note(data)
    return {**_skipped(project, root, None), "callers": callers, **({"note": note} if note else {})}


def _other_projects(root, projects, gone, signed):
    """`other_projects`: for each registered project but the one at `root`, the calls by name to the broken functions."""
    own = project_identity.canonical_root(root)
    rows = [(row, "removed") for row in gone] + [(row, "resigned") for row in signed]
    if not rows:
        return {"projects": [], "counts": {"projects": 0, "skipped": 0, "callers": 0},
                "note": "No function was removed or re-signed, so no other project was read."}
    found = [_calls_in(project, project["root"] if project else path, rows)
             for project, path in cross_project_search.targets(projects)
             if project_identity.canonical_root(project["root"] if project else path) != own]
    read = [row for row in found if row["skipped"] is None]
    return {"projects": found, "counts": {"projects": len(read), "skipped": len(found) - len(read),
                                          "callers": sum(item["total"] for row in read for item in row["callers"])}}


def report(root, view_id=None, limit=DEFAULT_LIMIT, languages=None, projects=None):
    """The public functions removed or re-signed since the latest tag, with their callers outside the defining file.

    Parameters: root (str) project folder; view_id (str or None) index view; limit (int) rows in each list; languages (list
    of str or None) `python`, `javascript`, `typescript`, `csharp`, `java` and `go`: read only the files of those languages,
    the script ones by their exported functions, the C# and Java ones by their public methods and the Go ones by their
    exported functions; None keeps the answer that reads every changed code file as it is and adds no key.
    Returns: dict {"tag": str or None (None when the repository has no tag; both lists are then empty), "removed":
    [{"name", "path", "callers": [{"path", "line"}] (up to 5), "total": int, "also_defined_in": [paths]}], "resigned": same
    rows for the functions with another signature, "counts": {"removed", "resigned", "callers"} (whole totals, before
    `limit`), "note": str (what the graph cut, what was not compared, or that there is no tag; "" otherwise), "rule": str,
    "languages": the list asked for, only when `languages` was given, and "other_projects", only when `projects` was
    given: {"projects": [{"project", "root", "callers": [{"name", "path", "kind", "sites": [{"path", "line"}] (up to 5),
    "total"}], "skipped": why the project was not read or None, "note" when its graph was cut}], "counts": {"projects"
    read, "skipped", "callers"}, "note" when nothing was read}}.
    Raises: ValueError when the folder is not a git repository, `languages` is not a non-empty list of known names or
    `projects` is not "all" or a non-empty list of folders;
    RuntimeError when the code graph or the script analyzer cannot be read.
    """
    asked = _languages(languages) if languages is not None else None
    if projects is not None:
        cross_project_search.validate(projects)
    rule = RULE if asked is None else " ".join([RULE, *(text for names, text in ((SCRIPT_LANGUAGES, SCRIPT_RULE),
                                                                                  (("csharp",), CSHARP_RULE),
                                                                                  (("java",), JAVA_RULE), (("go",), GO_RULE))
                                                        if any(name in asked for name in names))])
    extra = {} if asked is None else {"languages": asked}
    if projects is not None:
        rule = f"{rule} {CROSS_RULE}"
    tag = _latest_tag(root)
    if tag is None:
        none = {} if projects is None else {"other_projects": {
            "projects": [], "counts": {"projects": 0, "skipped": 0, "callers": 0}, "note": NO_TAG + " No other project was read."}}
        return {"tag": None, "removed": [], "resigned": [], "counts": {"removed": 0, "resigned": 0, "callers": 0},
                "note": NO_TAG, "rule": rule, **extra, **none}
    removed, resigned, notes = _read(root, tag, view_id, asked)
    gone, signed = _rows(removed, "removed"), _rows(resigned, "changed")
    crossed = {} if projects is None else {"other_projects": _other_projects(root, projects, gone, signed)}
    return {"tag": tag, "removed": gone[:limit], "resigned": signed[:limit],
            "counts": {"removed": len(gone), "resigned": len(signed), "callers": sum(row["total"] for row in gone + signed)},
            "note": " ".join(notes), "rule": rule, **extra, **crossed}
