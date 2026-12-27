#!/usr/bin/env python3
"""
Build `realms-index.yml` — the curated realm catalogue every appliance can read WITHOUT a token.

WHY THIS FILE EXISTS AT ALL. An appliance discovers realms two ways. It can scan GitHub, which is
live but rate-limited: unauthenticated, GitHub allows ~60 requests an hour, so the scan reads repo
listings only and never opens a realm's manifest. Everything a manifest says — the description its
author wrote, its version, and its `maturity` claim — is therefore invisible to a public browse, and
a surface that wanted to hide unfinished realms had nothing to hide them by.

This index is one document, fetched in one request, carrying exactly those manifest facts. It is
GENERATED, never hand-edited: a hand-maintained catalogue drifts from the repos it describes, and a
stale `maturity` claim is worse than none — it either hides a realm that was finished months ago or
vouches for one that has since been torn up.

One line is not the manifest's: `needsUpdate`, read from the files the realm ships (`needs_update`).

Run it with a token (the scan reads every manifest and file list, two to four requests per repo):

    GITHUB_TOKEN=$(gh auth token) python3 scripts/build-realms-index.py

Only PUBLIC repositories are listed. A private realm's clone URL is useless to anybody who cannot
see it, and its name is nobody else's business; a token-bearing scan still finds those directly.

CATEGORIES. A realm says what it is FOR with `category`, one id from `realm-categories.yml`, the
authoritative list. The index carries the claim only when it is on that list, and carries the list
itself, so one fetch tells an appliance both what the categories are and which realm is in which.
A realm is checked against the list BEFORE it is published, with no token and no network:

    python3 scripts/build-realms-index.py --check path/to/realm.yml

That exits non-zero on a missing or unlisted category, naming the ids it could have been. The
build itself never fails on one realm's category: it drops the claim and says so, because one
misspelled line in one repository must not stop the catalogue everybody reads.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.github.com"

# The accounts to describe, mirroring `assistant.directory.realm-sources`.
SOURCES = [("embabel-worlds", "orgs"), ("embabel", "orgs")]

# Names the appliance's own scan refuses to offer, kept out of here for the same reasons: `spec` is
# the specification of what a realm IS (it ships an example manifest, so no inspection excludes it),
# and the rest are forks of the unrelated Realm mobile database's SDKs, which the `realm-` prefix
# collects by accident. The index applies no exclusions of its own, so a name listed here WOULD be
# offered — hence this list, in step with GitHubRealmDirectoryProperties.DEFAULT_EXCLUDED_REALMS.
EXCLUDED = {"spec", "swift", "js", "core", "java", "dotnet", "kotlin", "cocoa", "dart"}

# Manifest keys worth carrying. `maturity` is the one this index was built for; the others make the
# catalogue worth reading on its own, since a public scan has only the repo's one-line description.
CARRIED = ("description", "version", "author", "tags", "maturity")

MATURITIES = {"experimental", "beta", "stable", "deprecated"}

CATEGORIES_FILE = Path(__file__).resolve().parent.parent / "realm-categories.yml"
INDEX_FILE = CATEGORIES_FILE.with_name("realms-index.yml")


def categories() -> list[dict]:
    """The authoritative list, refused outright if it is malformed: every realm is judged against it."""
    import yaml

    listed = yaml.safe_load(CATEGORIES_FILE.read_text()) or []
    ids = [c.get("id") for c in listed if isinstance(c, dict)]
    if len(ids) != len(listed) or not all(isinstance(i, str) and i and c.get("label") for i, c in zip(ids, listed)):
        sys.exit(f"{CATEGORIES_FILE.name}: every category needs an `id` and a `label`")
    if len(set(ids)) != len(ids):
        sys.exit(f"{CATEGORIES_FILE.name}: an id is listed twice")
    return listed


def checked_category(value: object, known: list[str]) -> tuple[str | None, str | None]:
    """The category a manifest claims if it is on the list, else why not. No claim is neither."""
    if value is None or not str(value).strip():
        return None, None
    claim = str(value).strip().lower()
    if claim in known:
        return claim, None
    near = difflib.get_close_matches(claim, known, n=1)
    hint = f" — did you mean '{near[0]}'?" if near else ""
    return None, f"declares category '{value}', which is not one of {known}{hint}"


def check(path: str) -> None:
    """Judge ONE manifest against the list, for a realm's author or its CI, before it is published."""
    import yaml

    listed = categories()
    known = [c["id"] for c in listed]
    declared = yaml.safe_load(Path(path).read_text())
    if not isinstance(declared, dict):
        sys.exit(f"{path} is not a realm manifest")
    category, problem = checked_category(declared.get("category"), known)
    if problem:
        sys.exit(f"{path} {problem}")
    if not category:
        sys.exit(f"{path} declares no category. Add `category:` with one of {known}")
    label = next(c["label"] for c in listed if c["id"] == category)
    print(f"{path}: category {category} ({label})")


def token() -> str:
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "GITHUB_PERSONAL_ACCESS_TOKEN"):
        if os.environ.get(name):
            return os.environ[name]
    sys.exit(
        "No token in GITHUB_TOKEN / GH_TOKEN / GITHUB_PERSONAL_ACCESS_TOKEN.\n"
        "Without one GitHub refuses the volume of manifest reads this needs; try\n"
        "  GITHUB_TOKEN=$(gh auth token) python3 scripts/build-realms-index.py"
    )


# What could not be read this run, as opposed to what is not there.
UNREAD: set[str] = set()


def get(url: str, accept: str = "application/vnd.github+json") -> bytes | None:
    request = urllib.request.Request(url, headers={
        "Accept": accept,
        "Authorization": f"Bearer {token()}",
        "User-Agent": "embabel-realms-index",
    })
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read()
    except urllib.error.HTTPError as e:
        # A missing manifest is ordinary (a repo may ship neither realm.yml nor pack.yml); anything
        # else is worth seeing, because a silent 403 would quietly shrink the catalogue.
        if e.code != 404:
            print(f"  ! {url} → HTTP {e.code}", file=sys.stderr)
            UNREAD.add(url)
        return None


def repos() -> list[dict]:
    found: list[dict] = []
    for account, kind in SOURCES:
        page = 1
        while True:
            body = get(f"{API}/{kind}/{account}/repos?per_page=100&page={page}")
            if not body:
                break
            batch = json.loads(body)
            found += batch
            if len(batch) < 100:
                break
            page += 1
    return found


def manifest(full_name: str) -> dict | None:
    """The realm's own manifest, realm.yml first and legacy pack.yml second — the host's order."""
    import yaml  # local import so --help works without PyYAML installed

    for name in ("realm.yml", "pack.yml"):
        raw = get(f"{API}/repos/{full_name}/contents/{name}", accept="application/vnd.github.raw+json")
        if raw is None:
            continue
        try:
            loaded = yaml.safe_load(raw.decode())
        except yaml.YAMLError as e:
            print(f"  ! {full_name}/{name} is not readable YAML: {e}", file=sys.stderr)
            UNREAD.add(f"{API}/repos/{full_name}/contents/{name}")
            return None
        if isinstance(loaded, dict):
            return loaded
    return None


# One token of a `realm.ts`. A quote, a backtick or a comment left open matches none of the whole
# forms, falls through to `mark`, and is refused there.
TOKEN = re.compile(
    r"""(?P<skip>\s+|//[^\n]*|/\*.*?\*/)
      | (?P<text>"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*')
      | (?P<template>`(?:[^`\\]|\\.)*`)
      | (?P<word>[\w$]+)
      | (?P<mark>\.\.\.|.)""",
    re.DOTALL | re.VERBOSE,
)
REGEX = re.compile(r"/(?![*/])(?:[^/\\\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/\w*")
OPENS = {"{": "}", "[": "]", "(": ")"}


class Unclear(Exception):
    """A `realm.ts` written in a way the text alone does not settle."""


def tokens(source: str) -> list[tuple[str, str]]:
    """The code of a `realm.ts` as (kind, text), without its comments."""
    found: list[tuple[str, str]] = []
    at = 0
    while at < len(source):
        match = TOKEN.match(source, at)
        kind, text = match.lastgroup, match.group()
        if kind == "mark" and text == "/":
            # A slash after a value divides; anywhere else it opens a regular expression.
            before = found[-1] if found else ("mark", "")
            divides = before[1] in (")", "]", "}") or (before[0] != "mark" and before[1] != "return")
            if not divides:
                match = REGEX.match(source, at)
                if not match:
                    raise Unclear("a slash that closes nothing")
                kind, text = "regex", match.group()
        elif kind == "mark" and text in "\"'`":
            raise Unclear("a quote that is not closed")
        elif kind == "template" and "${" in text and "}" not in text[text.rfind("${"):]:
            raise Unclear("a template inside a template")
        if kind != "skip":
            found.append((kind, text))
        at = match.end()
    return found


def closing(code: list[tuple[str, str]], start: int) -> int:
    """Where the bracket opened at `start` closes."""
    waiting: list[str] = []
    for at in range(start, len(code)):
        kind, text = code[at]
        if kind != "mark":
            continue
        if text in OPENS:
            waiting.append(OPENS[text])
        elif text in OPENS.values():
            if waiting.pop() != text:
                break
            if not waiting:
                return at
    raise Unclear("brackets that do not match")


def exported(code: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """What is between the braces of the object a `realm.ts` exports by default."""
    texts = [text if kind in ("word", "mark") else "" for kind, text in code]
    starts = [i + 2 for i in range(len(texts) - 1) if texts[i:i + 2] == ["export", "default"]]
    if len(starts) != 1:
        raise Unclear("no single default export")
    start = starts[0]
    if texts[start:start + 2] == ["defineRealm", "("]:
        start += 2
    elif code[start:] and code[start][0] == "word":
        # `const realm = {...}; export default realm`, when nothing else touches that name.
        name = texts[start]
        # Another object's key of the same name is no use of it.
        uses = [i for i, text in enumerate(texts)
                if text == name and (texts[i - 1] == "const" or texts[i + 1:i + 2] != [":"])]
        if len(uses) != 2 or uses[1] != start or texts[uses[0] - 1] != "const":
            raise Unclear("the default export is not an object written out")
        start = uses[0] + 1
        if texts[start:start + 1] == [":"]:
            start += 2
        if texts[start:start + 1] != ["="]:
            raise Unclear("the default export is not an object written out")
        start += 1
    if texts[start:start + 1] != ["{"]:
        raise Unclear("the default export is not an object written out")
    end = closing(code, start)
    # `satisfies Realm`, `;`, the call's own bracket or the next statement; an operator is not.
    if code[end + 1:] and code[end + 1][0] != "word" and texts[end + 1] not in (";", ")"):
        raise Unclear("the default export is worked out")
    return code[start + 1:end]


def members(body: list[tuple[str, str]]) -> dict[str, list[tuple[str, str]]]:
    """An object's own keys and the tokens of each value. The last of two equal keys wins."""
    found: dict[str, list[tuple[str, str]]] = {}
    at = 0
    while at < len(body):
        end = at
        while end < len(body) and body[end] != ("mark", ","):
            end = closing(body, end) + 1 if body[end][0] == "mark" and body[end][1] in OPENS else end + 1
        member = body[at:end]
        at = end + 1
        if not member:
            continue
        kind, key = member[0]
        if kind == "text" and "\\" not in key:
            key = key[1:-1]
        elif kind != "word":
            raise Unclear("a spread or a computed key")
        if len(member) == 1:
            found[key] = member
        elif member[1] == ("mark", ":"):
            found[key] = member[2:]
        elif member[1] == ("mark", "("):
            found[key] = member[1:]
        else:
            raise Unclear("a key that is not plain")
    return found


def docker_in_realm_ts(source: str) -> bool:
    """
    Whether a `realm.ts` puts its functions in Docker. An appliance evaluates the file and takes
    `host` from the object it exports by default; this reads the same field from the text and never
    runs it. So it answers only for an object written out in the file whose `host` is a plain
    string, and raises `Unclear` for a spread, a constant, a condition or anything else that
    decides the host elsewhere. A `handlers` written as a name counts as having functions.
    """
    declared = members(exported(tokens(source)))
    nothing = ([("word", "undefined")], [("word", "null")])
    empty = ([("mark", "{"), ("mark", "}")], [("mark", "["), ("mark", "]")])
    if all(declared.get(key, nothing[0]) in nothing + empty for key in ("handlers", "typeMethods")):
        return False
    host = declared.get("host", nothing[0])
    if host in nothing:
        return False
    if host[1:] == [("word", "as"), ("word", "const")]:
        host = host[:1]
    if len(host) != 1 or host[0][0] != "text" or "\\" in host[0][1]:
        raise Unclear("a host that is not a plain string")
    return host[0][1][1:-1].strip().lower() == "docker"


def needs_update(full_name: str, declared: dict) -> bool:
    """
    Whether the realm has functions that its author has yet to move to WebAssembly: they run in
    Docker (`host: docker`), or they are only a Node bundle that names no host. A realm that runs in
    WebAssembly by default is not one, whatever else it can be built for, nor is one with no
    functions. A `realm.ts` decides alone, because an appliance reads no `realm.yml` beside it.

    When a `realm.ts` does not settle it, the realm is NOT marked, and the run says so: a mark tells
    people not to count on a realm's functions, so a wrong one costs a working realm its users,
    while a missing one only leaves the realm listed as it was.
    """
    tree = f"{API}/repos/{full_name}/git/trees/HEAD?recursive=1"
    listed = json.loads(get(tree) or b"{}")
    if listed.get("truncated"):
        UNREAD.add(tree)
    paths = {f["path"] for f in listed.get("tree", [])}
    contents = f"{API}/repos/{full_name}/contents"
    if "realm.ts" in paths:
        raw = get(f"{contents}/realm.ts", accept="application/vnd.github.raw+json")
        if raw is None:
            return False
        try:
            return docker_in_realm_ts(raw.decode(errors="replace"))
        except Unclear as e:
            print(f"  ! {full_name}/realm.ts does not say plainly where its functions run ({e}) — "
                  "not marked", file=sys.stderr)
            return False
    host = str(declared.get("host") or "").strip().lower()
    if host not in ("", "docker"):
        return False
    source = any(p.startswith("wasm/handlers.") for p in paths)
    if source or "dist/handlers.wasm" in paths:
        return host == "docker"
    if "dist/manifest.json" not in paths:
        return False
    raw = get(f"{contents}/dist/manifest.json", accept="application/vnd.github.raw+json")
    try:
        built = json.loads(raw) if raw else {}
    except ValueError as e:
        print(f"  ! {full_name}/dist/manifest.json is not readable JSON: {e}", file=sys.stderr)
        return False
    return isinstance(built, dict) and bool(built.get("entries"))


def marked() -> set[str]:
    """The realms the published index says need an update."""
    import yaml

    published = yaml.safe_load(INDEX_FILE.read_text()) if INDEX_FILE.exists() else None
    return {r["name"] for r in (published or {}).get("realms", []) if r.get("needsUpdate")}


def entry(repo: dict, known: list[str], before: set[str]) -> dict | None:
    name = repo["name"]
    for prefix in ("realm-", "pack-"):
        if name.startswith(prefix):
            display = name[len(prefix):]
            break
    else:
        return None
    if display in EXCLUDED or repo.get("private") or repo.get("archived"):
        return None

    out = {
        "name": display,
        # What an install needs, and what a person reads: the appliance requires `source`, and
        # treats `url` as the page to open.
        "source": repo["clone_url"],
        "url": repo["html_url"],
        "description": (repo.get("description") or "").strip(),
    }
    declared = manifest(repo["full_name"]) or {}
    for key in CARRIED:
        value = declared.get(key)
        if key == "maturity":
            claim = str(value).strip().lower() if value is not None else ""
            # An unrecognized claim is dropped rather than published: the spec requires a host to
            # read one as unstated anyway, and a typo passed along here would be a claim nobody made.
            if claim and claim not in MATURITIES:
                print(f"  ! {display} declares maturity '{value}', which is not one of "
                      f"{sorted(MATURITIES)} — dropped", file=sys.stderr)
            elif claim:
                out["maturity"] = claim
        elif isinstance(value, list) and value:
            out[key] = [str(v) for v in value]
        elif isinstance(value, str) and value.strip():
            out[key] = " ".join(value.split()) if key == "description" else value.strip()
        elif value is not None and key == "version":
            out[key] = str(value)
    if not out["description"]:
        out.pop("description")
    # A claim off the list is dropped rather than published, as an unrecognized maturity is: the
    # realm is still offered, uncategorised, and its author is told which ids it could have been.
    category, problem = checked_category(declared.get("category"), known)
    if category:
        out["category"] = category
    elif problem:
        print(f"  ! {display} {problem} — dropped", file=sys.stderr)
    stale = needs_update(repo["full_name"], declared)
    # A read that failed says nothing about the realm, so what was published stands.
    if any(url.startswith(f"{API}/repos/{repo['full_name']}/") for url in UNREAD):
        stale = display in before
    if stale:
        out["needsUpdate"] = True
    return out


def main() -> None:
    import yaml

    if len(sys.argv) == 3 and sys.argv[1] == "--check":
        return check(sys.argv[2])

    listed = categories()
    known = [c["id"] for c in listed]
    before = marked()
    entries = sorted(
        (e for e in (entry(r, known, before) for r in repos()) if e),
        key=lambda e: e["name"],
    )
    claims = sum(1 for e in entries if "maturity" in e)
    uncategorised = [e["name"] for e in entries if "category" not in e]
    # The list travels with the realms it judges, ahead of them: a reader that wants only the
    # realms takes the `realms:` key, as it always has.
    document = {
        "categories": listed,
        "realms": entries,
    }
    target = INDEX_FILE
    header = (
        "# The realm catalogue, as one document an appliance can read with no token.\n"
        "#\n"
        "# GENERATED by scripts/build-realms-index.py — do not edit. Every field below is the\n"
        "# realm's own manifest speaking, so a `maturity` claim here is the author's, not a\n"
        "# curator's opinion. Regenerate when a realm is published, retired, or changes its claim.\n"
        "#\n"
        "# `categories` is realm-categories.yml, the authoritative list; a realm's `category` is on it\n"
        "# or is not carried.\n"
        "#\n"
        "# `needsUpdate` is read from what the realm ships: its functions run in Docker, or are only a\n"
        "# Node bundle, and wait for its author to move them to WebAssembly. A realm that needs nothing\n"
        "# carries no such line.\n"
        "#\n"
        "# Public repositories only: a private realm's clone URL is no use to anybody who cannot\n"
        "# see it. An appliance with a token still finds those by scanning directly.\n"
    )
    target.write_text(header + yaml.safe_dump(document, sort_keys=False, allow_unicode=True, width=100))
    print(f"{len(entries)} realms → {target} ({claims} declare a maturity, "
          f"{len(entries) - len(uncategorised)} a category)")
    stale = [e["name"] for e in entries if e.get("needsUpdate")]
    if stale:
        print(f"  ! needs an update: {', '.join(stale)}", file=sys.stderr)
    if uncategorised:
        print(f"  ! no category: {', '.join(uncategorised)}", file=sys.stderr)


if __name__ == "__main__":
    main()
