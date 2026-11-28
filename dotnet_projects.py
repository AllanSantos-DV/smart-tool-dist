"""The solution and project graph of a .NET repository, so the impact of a change crosses project boundaries: the projects of
the `.sln` and `.slnx` files and of the `.csproj`, `.fsproj` and `.vbproj` files git tracks, what each one targets and
references, the C# files each one owns, and the edges between projects that the C# code graph shows.

A project owns the C# files under its folder except `bin` and `obj` at its root, the folders of nested projects and what a
`Compile Remove` takes out, plus what a `Compile Include` adds (so a linked file can belong to two projects). A call or import
from a file of project P to a file of project Q is a P -> Q edge: it is `undeclared` when P has no `ProjectReference` to Q
(`transitive` when a chain of references still reaches Q), and a `ProjectReference` with no code edge is an `unused_reference`.
With a symbol, `crosses` names the projects whose files call it. A project file that is not well-formed XML, that has a DOCTYPE
(never expanded) or a solution line that does not parse is a `problems` entry with its path. Nothing is written.
"""
import ntpath
import os
import posixpath
import re
import xml.etree.ElementTree as ElementTree

import code_graph
import code_impact
import project_scan

DEFAULT_LIMIT = 30
SAMPLE = 3
PROJECT_SUFFIXES = (".csproj", ".fsproj", ".vbproj")
SOLUTION_SUFFIXES = (".sln", ".slnx")
SOLUTION_FOLDER = "2150e333-8fdc-42a3-9474-1a3956d46de8"
OUTPUT_FOLDERS = ("bin", "obj")
NOTE = ("Projects, references and packages are read from the project files as written, and the edges from the static C# "
        "code graph. Not seen: conditional items (an item or group with a Condition is not evaluated: a `Compile` one is "
        "listed unresolved and not applied, a reference is marked conditional), MSBuild properties in paths (a path with "
        "`$(...)` is listed unresolved), values set in Directory.Build.props or imported targets, `Compile Update`, links and "
        "code generated at build time, and projects of other languages. A project reference counts as used when a C# file of "
        "the project calls or imports a C# file of the referenced one; a reference kept for reflection, runtime loading, "
        "generated code or a language the graph does not read can look unused, and a project that is only reached through "
        "another one's references is marked transitive, not declared. Calls through dynamic dispatch or names built at run "
        "time are not edges.")

_SOLUTION_LINE = re.compile(r'^Project\("\{([0-9A-Fa-f-]+)\}"\)\s*=\s*"([^"]*)"\s*,\s*"([^"]*)"\s*,\s*"\{([0-9A-Fa-f-]+)\}"')
_XML_MARKUP = re.compile(r"<!--.*?-->|<\?.*?\?>|(<!DOCTYPE)", re.I | re.S)


def _local(tag):
    """The element name without its XML namespace."""
    return tag.rsplit("}", 1)[-1]


def _read_xml(root, rel):
    """The root element of an XML file under the project, or (None, why) when it cannot be trusted or read.

    A DOCTYPE declaration is refused before parsing, so no entity is ever defined or expanded; one inside a comment or a
    processing instruction is not a declaration.
    """
    try:
        with open(os.path.join(root, *rel.split("/")), "rb") as stream:
            text = stream.read().decode("utf-8-sig")
    except OSError as exc:
        return None, f"unreadable: {exc}"
    except UnicodeDecodeError as exc:
        return None, f"not valid UTF-8: {exc}"
    if any(match.group(1) for match in _XML_MARKUP.finditer(text)):
        return None, "contains a DOCTYPE declaration, refused so no XML entity is expanded"
    try:
        return ElementTree.fromstring(text), None
    except ElementTree.ParseError as exc:
        return None, f"malformed XML: {exc}"


def _is_rooted(written):
    """Whether a path written in a solution is absolute or drive-qualified, so it does not belong to the project folder."""
    normal = written.replace("\\", "/")
    return posixpath.isabs(normal) or bool(ntpath.splitdrive(normal)[0])


def _resolve(folder, written):
    """The project-relative path of a path written in a project or solution file, or None when it holds an MSBuild property."""
    if "$(" in written:
        return None
    return posixpath.normpath(posixpath.join(folder, written.replace("\\", "/")))


def _glob(folder, pattern):
    """A case-insensitive regex for an MSBuild glob written relative to `folder`: `*`, `?` and `**`."""
    full = posixpath.normpath(posixpath.join(folder, pattern.replace("\\", "/")))
    out, index = [], 0
    while index < len(full):
        if full.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif full.startswith("**", index):
            out.append(".*")
            index += 2
        elif full[index] == "*":
            out.append("[^/]*")
            index += 1
        elif full[index] == "?":
            out.append("[^/]")
            index += 1
        else:
            out.append(re.escape(full[index]))
            index += 1
    return re.compile("".join(out) + r"\Z", re.I)


def _parse_project(root, rel):
    """One project file as ({"name", "path", "target_frameworks", "output_type", "sdk_style", "project_references",
    "package_references", "unresolved"}, compile) or (None, why).

    `compile` is {"default": bool, "includes": [str], "removes": [str]}; a reference carries `exists` and `project` later.
    """
    element, why = _read_xml(root, rel)
    if element is None:
        return None, why
    if _local(element.tag) != "Project":
        return None, f"not an MSBuild project: the root element is <{_local(element.tag)}>"
    folder = posixpath.dirname(rel)
    sdk = bool(element.get("Sdk")) or any(
        _local(child.tag) == "Sdk" or (_local(child.tag) == "Import" and child.get("Sdk")) for child in element)
    frameworks, output, default_compile = [], "Library", sdk
    unresolved, references, packages = [], [], []
    compile_items = {"default": False, "includes": [], "removes": []}
    for group in element:
        kind = _local(group.tag)
        if kind == "PropertyGroup":
            for prop in group:
                name, value = _local(prop.tag), (prop.text or "").strip()
                if name in ("TargetFramework", "TargetFrameworks", "TargetFrameworkVersion"):
                    for item in filter(None, (part.strip() for part in value.split(";"))):
                        if "$(" in item:
                            unresolved.append({"item": name, "value": item, "why": "holds an MSBuild property"})
                        elif item not in frameworks:
                            frameworks.append(item)
                elif name == "OutputType" and value:
                    output = value
                elif name == "EnableDefaultCompileItems" and value.lower() == "false":
                    default_compile = False
        elif kind == "ItemGroup":
            for item in group:
                _read_item(folder, item, bool(group.get("Condition")), compile_items, references, packages, unresolved)
    compile_items["default"] = default_compile
    project = {"name": posixpath.splitext(posixpath.basename(rel))[0], "path": rel, "solutions": [],
               "target_frameworks": frameworks, "output_type": output, "sdk_style": sdk,
               "project_references": references, "package_references": packages, "unresolved": unresolved}
    return project, compile_items


def _read_item(folder, item, group_conditional, compile_items, references, packages, unresolved):
    """Adds one `ItemGroup` child to the compile globs, the project references, the packages or the unresolved list."""
    kind = _local(item.tag)
    conditional = group_conditional or bool(item.get("Condition"))
    if kind == "Compile":
        for attribute, target in (("Include", "includes"), ("Remove", "removes")):
            for value in filter(None, (part.strip() for part in (item.get(attribute) or "").split(";"))):
                if "$(" in value:
                    unresolved.append({"item": "Compile", "value": value, "why": "holds an MSBuild property"})
                elif conditional:
                    unresolved.append({"item": "Compile", "value": value, "why": "has a Condition, not evaluated"})
                else:
                    compile_items[target].append(value)
    elif kind == "ProjectReference" and item.get("Include"):
        written = item.get("Include").strip()
        path = _resolve(folder, written)
        references.append({"include": written, "path": path, "exists": False, "project": None,
                           "conditional": conditional, "used": None})
        if path is None:
            unresolved.append({"item": "ProjectReference", "value": written, "why": "holds an MSBuild property"})
    elif kind == "PackageReference" and item.get("Include"):
        version = item.get("Version")
        for child in item:
            if _local(child.tag) == "Version" and (child.text or "").strip():
                version = child.text.strip()
        packages.append({"name": item.get("Include").strip(), "version": version})


def _parse_sln(root, rel):
    """(project paths relative to the solution folder, problems) of a `.sln`; a `Project(` line that does not parse is a
    problem with its line number."""
    try:
        with open(os.path.join(root, *rel.split("/")), "rb") as stream:
            lines = stream.read().decode("utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        return [], [{"path": rel, "why": f"unreadable: {exc}"}]
    found, problems = [], []
    for number, line in enumerate(lines, 1):
        if not line.lstrip().startswith("Project("):
            continue
        match = _SOLUTION_LINE.match(line.strip())
        if match is None:
            problems.append({"path": rel, "why": f"line {number} does not parse as a solution project: {line.strip()[:160]}"})
        elif match.group(1).lower() != SOLUTION_FOLDER:
            found.append(match.group(3))
    return found, problems


def _parse_slnx(root, rel):
    """(project paths relative to the solution folder, problems) of a `.slnx`: every `Project` element with a `Path`."""
    element, why = _read_xml(root, rel)
    if element is None:
        return [], [{"path": rel, "why": why}]
    if _local(element.tag) != "Solution":
        return [], [{"path": rel, "why": f"not a solution: the root element is <{_local(element.tag)}>"}]
    return [node.get("Path") for node in element.iter() if _local(node.tag) == "Project" and node.get("Path")], []


def _owners(projects, compile_by_path, cs_files):
    """Which projects own each C# file: dict file -> set of project paths.

    The default compile items of a project are the files whose nearest project folder is its own and that are not under its
    `bin` or `obj`, found by walking each file's folders up to the nearest project folder; `Compile Include` adds files
    (linked ones too) and `Compile Remove` takes files out.
    """
    folders = {path: posixpath.dirname(path) for path in projects}
    in_folder = {}
    for path, folder in folders.items():
        in_folder.setdefault(folder, []).append(path)
    owned = {path: set() for path in projects}
    for rel in cs_files:
        folder = posixpath.dirname(rel)
        while folder not in in_folder and folder:
            folder = posixpath.dirname(folder)
        if folder not in in_folder:
            continue
        inside = rel[len(folder) + 1:] if folder else rel
        if inside.split("/")[0].lower() in OUTPUT_FOLDERS:
            continue
        for path in in_folder[folder]:
            if compile_by_path[path]["default"]:
                owned[path].add(rel)
    for path, folder in folders.items():
        spec = compile_by_path[path]
        for pattern in spec["includes"]:
            regex = _glob(folder, pattern)
            owned[path].update(rel for rel in cs_files if regex.match(rel))
        for pattern in spec["removes"]:
            regex = _glob(folder, pattern)
            owned[path] -= {rel for rel in owned[path] if regex.match(rel)}
    owners = {}
    for path, files in owned.items():
        for rel in files:
            owners.setdefault(rel, set()).add(path)
    return owners


def _reach(direct, start):
    """The projects reachable from `start` through project references of any length."""
    seen, stack = set(), list(direct.get(start, ()))
    while stack:
        current = stack.pop()
        if current not in seen:
            seen.add(current)
            stack.extend(direct.get(current, ()))
    return seen


def _edges(data, owners, by_id):
    """The cross-project edges of the graph: dict (from project, to project) -> {"pairs": set of (source file, target
    file), "calls": int, "imports": int}. A file owned by both projects of a pair is not a crossing."""
    found = {}

    def add(source, target, key):
        if source == target:
            return
        for origin in owners.get(source, ()):
            if origin in owners.get(target, ()):
                continue
            for destination in owners.get(target, ()):
                row = found.setdefault((origin, destination), {"pairs": set(), "calls": 0, "imports": 0})
                row["pairs"].add((source, target))
                row[key] += 1

    for dependency in data.get("dependencies") or []:
        if dependency.get("kind") == "import" and dependency.get("target"):
            add(dependency["source"], dependency["target"], "imports")
    for call in data.get("calls") or []:
        source, target = by_id.get(call["source"]), by_id.get(call["target"])
        if source and target:
            add(source["path"], target["path"], "calls")
    return found


def _crosses(data, symbol, owners, direct, by_id):
    """(defined_in, crosses) for a symbol: the projects that define it and, per other project, the call sites of its files."""
    found = code_impact.resolve(data, symbol)
    callers, _callees = code_impact.call_index(data.get("calls") or [])
    defined = sorted({project for item in found for project in owners.get(item["path"], ())})
    rows = {}
    for item in found:
        homes = owners.get(item["path"], set())
        for call in callers[item["id"]]:
            caller = by_id.get(call["source"])
            if caller is None or caller["id"] == item["id"]:
                continue
            for project in owners.get(caller["path"], ()):
                if project in homes:
                    continue
                row = rows.setdefault(project, {"project": project, "name": posixpath.splitext(posixpath.basename(project))[0],
                                                "callers": 0, "sample": [], "declared": False})
                row["callers"] += 1
                row["declared"] = row["declared"] or bool(homes & direct.get(project, set()))
                if len(row["sample"]) < SAMPLE:
                    row["sample"].append({"function": caller["name"], "path": caller["path"], "line": call["line"]})
    return defined, [rows[key] for key in sorted(rows)]


def report(root, view_id=None, limit=DEFAULT_LIMIT, symbol=None):
    """The projects of a .NET repository, their references and the edges between them seen in the C# code graph.

    Parameters: root (str) project folder, a git repository; view_id (str or None) index view; limit (int, 1 or more) rows
    of each list; symbol (str or None) a function or class whose callers' projects are listed.
    Returns: dict {"projects": [{"name", "path", "solutions", "target_frameworks", "output_type", "sdk_style",
    "project_references": [{"include" as written, "path" resolved or None, "exists", "project" (its project path or None),
    "conditional", "used" (True, False, or None when it cannot be judged)}], "package_references": [{"name", "version"}],
    "files" (the C# files it owns, up to limit), "file_count", "unresolved": [{"item", "value", "why"}]}], "solutions":
    [{"path", "projects"}], "edges": [{"from", "to", "from_name", "to_name", "file_pairs", "calls", "imports", "sample":
    [{"source", "target"}], "declared", "undeclared", "transitive"}] undeclared first, "unused_references": [{"project",
    "reference", "path"}], "problems": [{"path", "why"}], "notes": [str], "counts": {"projects", "solutions", "edges",
    "undeclared", "unused_references", "problems", "unowned_files"}, "graph_empty": bool, "view", "note": str, "left_out"
    (only when the graph was cut)}; with `symbol`, also "defined_in" (project paths) and "crosses": [{"project", "name",
    "callers" (call sites), "sample": [{"function", "path", "line"}], "declared"}].
    Raises: ValueError when limit is not a positive integer, git cannot list the folder, the symbol is unknown, or a symbol
    is asked while the code graph holds no C# file.
    """
    if type(limit) is not int or limit < 1:
        raise ValueError("limit must be an integer of 1 or more.")
    tracked = project_scan.tracked_files(root)
    problems, notes = [], []
    project_files = {rel for rel in tracked if rel.lower().endswith(PROJECT_SUFFIXES)}
    tracked_projects = {rel.lower(): rel for rel in project_files}
    solutions = []
    for rel in sorted(rel for rel in tracked if rel.lower().endswith(SOLUTION_SUFFIXES)):
        written, found = (_parse_sln if rel.lower().endswith(".sln") else _parse_slnx)(root, rel)
        problems.extend(found)
        members = []
        for entry in written:
            path = _resolve(posixpath.dirname(rel), entry)
            if path is None:
                notes.append(f"{entry} in {rel} holds an MSBuild property and was not resolved.")
            elif _is_rooted(entry):
                problems.append({"path": rel, "why": f"lists {entry}, an absolute or drive-qualified path outside the project "
                                                     "folder, not read"})
            elif not path.lower().endswith(PROJECT_SUFFIXES):
                notes.append(f"{path} in {rel} is not a C#, F# or VB project and was not read.")
            elif path == ".." or path.startswith("../") or not os.path.isfile(os.path.join(root, *path.split("/"))):
                problems.append({"path": rel, "why": f"lists {entry}, but {path} is not a file of the project folder"})
            else:
                path = tracked_projects.get(path.lower(), path)
                members.append(path)
                project_files.add(path)
        solutions.append({"path": rel, "projects": members})
    projects, compile_by_path = {}, {}
    for rel in sorted(project_files):
        project, extra = _parse_project(root, rel)
        if project is None:
            problems.append({"path": rel, "why": extra})
        else:
            projects[rel], compile_by_path[rel] = project, extra
    for solution in solutions:
        solution["projects"] = sorted({path for path in solution["projects"] if path in projects})
        for path in solution["projects"]:
            projects[path]["solutions"].append(solution["path"])
    notes.extend(f"{rel} is a build property file of the repository and is not read: its values are not applied."
                 for rel in sorted(tracked) if posixpath.basename(rel) == "Directory.Build.props")

    by_key = {path.lower(): path for path in projects}
    direct = {}
    for path, project in projects.items():
        for reference in project["project_references"]:
            target = reference["path"]
            if target is not None:
                reference["exists"] = os.path.isfile(os.path.join(root, *target.split("/")))
                reference["project"] = by_key.get(target.lower())
            if reference["project"]:
                direct.setdefault(path, set()).add(reference["project"])
    cs_files = sorted(rel for rel in tracked if rel.lower().endswith(".cs"))
    owners = _owners(projects, compile_by_path, cs_files)
    owned_by = {path: [] for path in projects}
    for rel in cs_files:
        for path in owners.get(rel, ()):
            owned_by[path].append(rel)
    for path, project in projects.items():
        project["file_count"], project["files"] = len(owned_by[path]), owned_by[path][:limit]

    data = code_graph.build_current(root, view_id, shared=True)
    parsed = {item["path"] for item in data.get("files") or []
              if item.get("analysis") == "parsed" and item["path"].lower().endswith(".cs")}
    graph_empty = not parsed
    if not data.get("files"):
        graph_note = (" The code graph is empty: index the project first (project_manage action=index); no edge was "
                      "computed and no reference was judged.")
    elif graph_empty:
        graph_note = " The code graph holds no parsed C# file, so no edge was computed and no reference was judged."
    else:
        graph_note = ""
    if graph_empty and symbol is not None:
        raise ValueError(f"The code graph of {root} is empty of C# files: index the project first (project_manage action=index).")

    by_id = {item["id"]: item for item in data.get("symbols") or []}
    edges = {} if graph_empty else _edges(data, owners, by_id)
    rows = []
    for (origin, destination), edge in edges.items():
        declared = destination in direct.get(origin, set())
        pairs = sorted(edge["pairs"])
        rows.append({"from": origin, "to": destination, "from_name": projects[origin]["name"],
                     "to_name": projects[destination]["name"], "file_pairs": len(pairs), "calls": edge["calls"],
                     "imports": edge["imports"],
                     "sample": [{"source": source, "target": target} for source, target in pairs[:SAMPLE]],
                     "declared": declared, "undeclared": not declared,
                     "transitive": not declared and destination in _reach(direct, origin)})
    rows.sort(key=lambda row: (not row["undeclared"], -row["file_pairs"], row["from"], row["to"]))

    unused = []
    owning = {path: any(rel in parsed for rel in owned_by[path]) for path in projects}
    for path, project in projects.items():
        for reference in project["project_references"]:
            target = reference["project"]
            if graph_empty or not target or not owning[path] or not owning[target]:
                continue
            reference["used"] = (path, target) in edges
            if not reference["used"]:
                unused.append({"project": path, "reference": reference["include"], "path": target})

    note = NOTE + graph_note
    if data.get("truncated"):
        note += f" {code_graph.left_out_sentence(data)} Edges beyond the cut are not seen."
    answer = {"projects": [projects[path] for path in sorted(projects)][:limit],
              "solutions": solutions[:limit], "edges": rows[:limit], "unused_references": unused[:limit],
              "problems": problems[:limit], "notes": notes[:limit],
              "counts": {"projects": len(projects), "solutions": len(solutions), "edges": len(rows),
                         "undeclared": sum(row["undeclared"] for row in rows), "unused_references": len(unused),
                         "problems": len(problems), "unowned_files": sum(rel not in owners for rel in cs_files)},
              "graph_empty": graph_empty, "view": (data.get("selected") or {}).get("label"), "note": note,
              **({"left_out": data["left_out"]} if data.get("truncated") else {})}
    if symbol is not None:
        answer["defined_in"], crosses = _crosses(data, symbol, owners, direct, by_id)
        answer["crosses"] = crosses[:limit]
    return answer
