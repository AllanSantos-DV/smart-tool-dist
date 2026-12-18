"""The environment-variable section of a change review: the variables the changed files start reading, by a literal name, that no
README or `docs` file names. It reads the changed files at the base and now with `undocumented_env._reads` and asks the docs
only when the diff adds a read. It is advisory: nothing here blocks, and a check that cannot run says why instead of
coming back empty.
"""
import doc_check
import undocumented_env

NOTE = ("a read with a name built at run time is not seen, and a variable counts as documented when a README or `docs` file "
        "writes its name as a whole word; document it, or confirm it is internal.")


def _section(findings=(), problem="", note=""):
    return {"findings": list(findings), "problem": problem, "note": note}


def describe(item):
    """One sentence for a finding of `review`."""
    return f"`{item['name']}` is read at {item['path']}:{item['line']} and no README or docs file names it"


def review(root, versions):
    """The variables the diff starts reading that the README and `docs` files do not name.

    Parameters: root (str) project folder, a git repository; versions (iterable) of (project-relative path, absolute path,
    text before or None for a new file, text after or None for a deleted one), as `pr_impact._versions` gives them.
    Returns: dict {"findings": [{"name", "path", "line"}] in file and line order of the first read, "problem": str (why the docs
    could not be listed, "" when they were), "note": ""}. A name any changed file already read at the base is not new.
    """
    known, now = set(), {}
    for rel, _full, before, after in versions:
        if not doc_check.supported(rel):
            continue
        known.update(name for name, _line in (undocumented_env._reads(rel, before) if before else ()))
        for name, line in undocumented_env._reads(rel, after) if after else ():
            now.setdefault(name, (rel, line))
    added = {name: site for name, site in now.items() if name not in known}
    if not added:
        return _section()
    try:
        words = undocumented_env.words_of(undocumented_env.doc_texts(root))
    except (OSError, ValueError) as exc:
        return _section(problem=f"the documentation could not be listed: {exc}")
    return _section({"name": name, "path": path, "line": line} for name, (path, line) in added.items() if name not in words)
