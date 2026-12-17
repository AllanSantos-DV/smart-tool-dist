"""The documentation of a dependency at the version the project locks, not the newest one an agent remembers or a search
returns: the version comes from the manifests (the lockfile when it satisfies the range), the pages that document exactly
that version are named from the package's registry (which also names the license the package declares for it) and, when a question is passed and the network use of `web_fetch` is
allowed, read through that tool and answered from them.

Only the package name and the version reach a registry. The pages that hold one version for sure (the registry's page of
that version, the API docs of that version, the README at that version's tag) are marked `pinned`; the documentation link a
package declares is kept but marked not pinned, because it may describe another version. Nothing is written.
"""
import re
import urllib.parse

import upgrade_preview

MAX_URLS = 4
PROMPT = ("Using only these pages, answer for version {version} of {name}: {query} Say plainly when the pages do not cover "
          "that version or the question, and quote the version numbers the pages show.")
RANGE_PROMPT = " The project declares the range {specifier}, not one version: say where the pages differ inside that range."
EXACT = re.compile(r"(==|=)?\s*v?\d[\w.+\-]*")
NOTE = ("The version is read from the manifests (the lockfile when it satisfies the range). A `pinned` page holds that "
        "version: the registry's page of it, its API documentation or the README at its tag. When no lockfile fixes the "
        "version and the specifier is a range, the version shown is the range's lower bound and no page is `pinned`. A page "
        "that is not pinned is the documentation link the package declares and may describe another version. Only the "
        "package name and the version were sent to the registries. `license` is what the registry declares for that version "
        "(npm, PyPI and crates.io); it is read only when the registry is asked, and a package that declares none says so.")


def _exact(entry):
    """Whether the entry's version is the one the project installs: a lockfile's, or a specifier that names one version."""
    if entry["version_from"] == "lockfile" or entry["key"] in ("Go", "Maven"):
        return True
    return entry["key"] != "Cargo" and EXACT.fullmatch(entry["specifier"].strip()) is not None or \
        entry["specifier"].strip().startswith("=")


def _readme_at_tag(repository, version):
    """The README of a GitHub repository at the two usual tag spellings of `version`."""
    if repository is None:
        return []
    owner, name = repository
    return [f"https://raw.githubusercontent.com/{owner}/{name}/v{version}/README.md",
            f"https://raw.githubusercontent.com/{owner}/{name}/{version}/README.md"]


def _pinned(entry, version):
    """The pages that hold `version` for sure, known from the package name alone.

    Returns: list of {"url", "pinned": True, "kind"}; empty for an ecosystem with no such page.
    """
    key, name = entry["key"], entry["name"]
    quoted = urllib.parse.quote(name, safe="@/")
    if key == "npm":
        return [{"url": f"https://www.npmjs.com/package/{quoted}/v/{version}", "pinned": True, "kind": "package page"}]
    if key in upgrade_preview._PYTHON:
        return [{"url": f"https://pypi.org/project/{urllib.parse.quote(name)}/{version}/", "pinned": True,
                 "kind": "package page"}]
    if key == "Go":
        return [{"url": f"https://pkg.go.dev/{quoted}@v{version}", "pinned": True, "kind": "API documentation"}]
    if key == "Cargo":
        return [{"url": f"https://docs.rs/{urllib.parse.quote(name)}/{version}/", "pinned": True, "kind": "API documentation"}]
    if key == "Maven":
        group, _, artifact = name.partition(":")
        return [{"url": f"https://javadoc.io/doc/{group}/{artifact}/{version}", "pinned": True, "kind": "API documentation"}]
    return []


def _npm_license(doc):
    """The license an npm version document declares: the SPDX string, the legacy {"type"} object or the legacy list."""
    value = doc.get("license")
    if isinstance(value, dict):
        value = value.get("type")
    if not value and isinstance(doc.get("licenses"), list):
        value = " OR ".join(item.get("type") for item in doc["licenses"] if isinstance(item, dict) and item.get("type"))
    return value if isinstance(value, str) and value else None


def _pypi_license(info):
    """The license a PyPI release declares: its SPDX expression, else its license classifiers, else a short license field
    (the field is free text and may hold a whole license, which is not an answer)."""
    if isinstance(info.get("license_expression"), str) and info["license_expression"]:
        return info["license_expression"]
    names = [c.split(" :: ")[-1] for c in info.get("classifiers") or [] if str(c).startswith("License :: ")]
    if names:
        return " OR ".join(names)
    text = info.get("license")
    return text.strip() if isinstance(text, str) and 0 < len(text.strip()) <= 80 and "\n" not in text.strip() else None


def _cargo_license(doc, version):
    """The license crates.io lists for one version of a crate, or None."""
    return next((v.get("license") for v in doc.get("versions") or [] if isinstance(v, dict) and v.get("num") == version), None)


def _declared_links(entry, version, page):
    """The documentation links the registry declares for the package and the README pages at the version's tag; the
    license the same registry page declares for the version is set on `entry["license"]` ({"value", "source"}).

    Parameters: entry (dict) a declared entry; version (str) without a `v`; page (callable) url -> text.
    Returns: list of {"url", "pinned", "kind"}; empty when the registry names nothing.
    Raises: Exception when a registry page cannot be read or is not JSON.
    """
    key, name = entry["key"], entry["name"]
    found = []
    if key == "npm":
        doc = upgrade_preview._json(page(f"https://registry.npmjs.org/{urllib.parse.quote(name, safe='@')}/{version}"))
        repository = doc.get("repository")
        homepage = doc.get("homepage")
        repo = upgrade_preview._repository(repository.get("url") if isinstance(repository, dict) else repository, homepage)
        found += [{"url": homepage, "pinned": False, "kind": "declared documentation link"}] if isinstance(homepage, str) else []
        _set_license(entry, _npm_license(doc), f"https://registry.npmjs.org/{urllib.parse.quote(name, safe='@')}/{version}")
    elif key in upgrade_preview._PYTHON:
        info = upgrade_preview._json(page(f"https://pypi.org/pypi/{urllib.parse.quote(name)}/{version}/json")).get("info") or {}
        links = info.get("project_urls") or {}
        found += [{"url": url, "pinned": False, "kind": "declared documentation link"} for label, url in links.items()
                  if "doc" in label.lower() and isinstance(url, str) and url]
        repo = upgrade_preview._repository(*links.values(), info.get("home_page"))
        _set_license(entry, _pypi_license(info), f"https://pypi.org/pypi/{urllib.parse.quote(name)}/{version}/json")
    elif key == "Go":
        repo = upgrade_preview._repository(name)
        entry["problems"].append("the license of a Go module is not read: the module proxy serves no license field")
    elif key == "Cargo":
        document = upgrade_preview._json(page(f"https://crates.io/api/v1/crates/{urllib.parse.quote(name)}"))
        crate = document.get("crate") or {}
        _set_license(entry, _cargo_license(document, version), f"https://crates.io/api/v1/crates/{urllib.parse.quote(name)}")
        found += [{"url": crate["documentation"], "pinned": False, "kind": "declared documentation link"}] \
            if isinstance(crate.get("documentation"), str) else []
        repo = upgrade_preview._repository(crate.get("repository"), crate.get("homepage"))
    else:
        repo = None
        entry["problems"].append(f"the license of a {entry['ecosystem']} package is not read: no registry document is asked for it")
    return found + [{"url": url, "pinned": True, "kind": "README at the version's tag"}
                    for url in _readme_at_tag(repo, version)]


def _set_license(entry, value, source):
    """Records the license a registry page declares, or says plainly that it declares none."""
    if value:
        entry["license"] = {"value": value, "source": source}
    else:
        entry["problems"].append(f"the registry page {source} declares no license")


def _demote(entry):
    """Marks every page of a range-specified entry as not pinned: its version is only the range's lower bound."""
    for source in entry["sources"]:
        if source["pinned"]:
            source.update(pinned=False, kind=source["kind"] + " of the range's lower bound")


def _sources(entry, web):
    """Fills `sources` and `problems` of a declared entry: its pinned pages first, then what the registry declares."""
    entry["sources"], entry["problems"], entry["license"] = [], [], None
    version = entry["version"] and upgrade_preview._bare(entry["version"])
    if version is None:
        entry["problems"].append(f"the version cannot be read from the specifier {entry['specifier']!r}, so no page of one "
                                 "version can be named")
        return
    entry["sources"] += _pinned(entry, version)
    if not _exact(entry):
        _demote(entry)
        entry["problems"].append(f"the specifier {entry['specifier']!r} is a range and no lockfile fixes the version: "
                                 f"{version} is its lower bound, so no page is pinned to what is installed")
    if not entry["sources"]:
        entry["problems"].append(f"no page of one version is known for the {entry['ecosystem']} package {entry['name']}")
    if web is None:
        entry["problems"].append("the registry was not asked for the documentation links the package declares: the network "
                                 "use web_fetch needs is not available")
        return
    try:
        entry["sources"] += _declared_links(entry, version, web.page)
        if not _exact(entry):
            _demote(entry)
    except Exception as exc:
        entry["problems"].append(f"the registry's documentation links could not be read ({type(exc).__name__}: {exc})")


def _answer(entry, query, web, web_problem):
    """The answer to `query` read from the pinned pages of the entry, or why nothing was read.

    Returns: dict {"read": bool, "reason": str, "sources": [url], "failed": [{"url", "error"}], "text": str}.
    """
    def unread(reason):
        return {"read": False, "reason": reason, "sources": [], "failed": [], "text": ""}

    if query is None:
        return unread("no page was read: pass query=<question> to have the pages read and answered.")
    if web is None:
        return unread(f"no page was read: the network use web_fetch needs is not available ({web_problem or 'no reader given'}).")
    urls = [s["url"] for s in sorted(entry["sources"], key=lambda s: not s["pinned"])][:MAX_URLS]
    if not entry["version"] or not urls:
        return unread("no page was read: " + ("; ".join(entry["problems"]) or "no page is known for this package."))
    try:
        prompt = PROMPT.format(version=upgrade_preview._bare(entry["version"]), name=entry["name"], query=query)
        if not _exact(entry):
            prompt += RANGE_PROMPT.format(specifier=entry["specifier"])
        results = web.answer(urls, prompt)
    except Exception as exc:
        return unread(f"no page was read: {type(exc).__name__}: {exc}")
    read = [r for r in results if r["ok"]]
    failed = [{"url": r["url"], "error": r["error"]} for r in results if not r["ok"]]
    if not read:
        return {**unread("no page was read: none of the pages answered."), "failed": failed}
    return {"read": True, "reason": "", "sources": [r["url"] for r in read], "failed": failed,
            "text": "\n\n".join(f"[{r['url']}]\n{r['text']}" for r in read)}


def lookup(root, package, query=None, web=None, web_problem=""):
    """The pages that document `package` at the version the project locks, and the answer to `query` read from them.

    Parameters: root (str) project folder; package (str) the dependency as a manifest names it; query (str or None) the
    question to answer from the pages; web (upgrade_preview.Web or None) the page and prompt readers of `web_fetch`, given
    only when its network use is allowed; web_problem (str) why `web` is None.
    Returns: dict {"package", "declared": [{"path", "ecosystem", "name", "specifier", "version", "version_from", "sources":
    [{"url", "pinned", "kind"}], "problems": [str]}], "answer": {"read", "reason", "sources", "failed", "text"} for the
    first declared entry, "notes": [str], "note": str}. A part that could not run says why in its own field.
    Raises: ValueError when `package` is not a name, `query` is not a non-empty string or no manifest declares the package.

    Technical doc: docs/scope/technical/_root.md#dependency_docs.py::lookup
    """
    package, _ = upgrade_preview._checked(package, None)
    if query is not None and (not isinstance(query, str) or not query.strip()):
        raise ValueError("query must be a question as text.")
    entries, unread = upgrade_preview._declared(root, package)
    if not entries:
        searched = "; ".join(unread) if unread else "none was found"
        raise ValueError(f"{package!r} is not declared in any manifest of the project (package.json, requirements*.txt, "
                         f"pyproject.toml, go.mod, Cargo.toml, pom.xml); manifests not read: {searched}.")
    for entry in entries:
        _sources(entry, web)
    return {"package": package,
            "declared": [{k: v for k, v in entry.items() if k not in ("key",)} for entry in entries],
            "answer": _answer(entries[0], query and query.strip(), web, web_problem),
            "notes": [f"manifest {text}" for text in unread], "note": NOTE}
