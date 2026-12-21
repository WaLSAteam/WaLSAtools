# Developed by: WaLSA Team - Shahin Jafarzadeh et al.
# Part of WaLSAtools: https://github.com/WaLSAteam/WaLSAtools
# Licence: Apache License, Version 2.0.
# https://www.apache.org/licenses/LICENSE-2.0
"""Build a release-indexed MkDocs site for GitHub Pages.

The default website path serves the current version. Older numbered
directories contain documentation built from the corresponding releases.
"""
from __future__ import annotations

import argparse
import ast
import html
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from urllib.parse import urljoin, urlsplit, urlunsplit, unquote

from packaging.version import Version


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def package_version(source, settings):
    path = source / settings["version_file"]
    if path.suffix == ".toml":
        return Version(tomllib.loads(path.read_text(encoding="utf-8"))["project"]["version"])
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return Version(next(ast.literal_eval(k.value) for node in ast.walk(tree)
                        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id == "setup" for k in node.keywords if k.arg == "version"))


def releases(repo, settings):
    result = {}
    minimum = Version(settings["first_version"])
    for tag in git(repo, "tag", "--merged", "HEAD", "--list", "v*").splitlines():
        try:
            version = Version(tag[1:])
        except ValueError:
            continue
        if version < minimum or version.is_prerelease or version.is_devrelease:
            continue
        if version in result:
            raise ValueError(f"Multiple tags for release {version}")
        result[version] = tag
    if not result:
        raise ValueError("No supported release tags found. Fetch the complete release history.")
    return [(v, result[v]) for v in sorted(result, reverse=True)]


def archive_source(repo, revision, destination):
    destination.mkdir()
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", revision],
                       stdout=archive, check=True)
        archive.seek(0)
        with tarfile.open(fileobj=archive) as tar:
            tar.extractall(destination, filter="data")


def build(source, destination, site_url, strict):
    script = (
        "import sys, logging; logging.basicConfig(level=logging.INFO); from mkdocs.config import load_config; "
        "from mkdocs.commands.build import build; "
        "config = load_config(config_file='mkdocs.yml', site_dir=sys.argv[1], "
        "site_url=sys.argv[2], strict=sys.argv[3]=='True'); "
        "build(config)"
    )
    subprocess.run([sys.executable, "-c", script, str(destination), site_url, str(strict)],
                   cwd=source, check=True)
    if not (destination / "index.html").is_file():
        raise ValueError(f"Missing documentation homepage in {source}")


def page_routes(directory):
    pages = set()
    for path in directory.rglob("*.html"):
        relative = path.relative_to(directory).as_posix()
        if path.relative_to(directory).parts[0] in {"theme", "hooks"}:
            continue
        if relative == "index.html":
            pages.add("")
        elif relative.endswith("/index.html"):
            pages.add(relative[:-len("index.html")])
        else:
            pages.add(relative)
    return sorted(pages)


def relative_url(page, target):
    return posixpath.relpath(target, posixpath.dirname(page) or ".")


def archived_link(value, directory, entry, settings, source_revision, source_files, page):
    """Keep archived navigation and source links with their release."""
    try:
        parts = urlsplit(value)
    except ValueError:
        return value
    prefix = entry["path"]
    site = urlsplit(settings["site_url"])
    same_site = parts.netloc.casefold() == site.netloc.casefold()
    site_path = parts.path or ("/" if same_site else "")
    if (same_site or not parts.netloc) and site_path.startswith("/"):
        if not site_path.startswith(("/versions/",)):
            path = unquote(site_path.lstrip("/"))
            candidate = directory / path
            if candidate.is_relative_to(directory) and ".." not in Path(path).parts:
                if candidate.is_file() or (candidate / "index.html").is_file():
                    target = relative_url(page, posixpath.join(prefix, path) or ".")
                    if candidate.is_dir():
                        target = target.rstrip("/") + "/"
                    return urlunsplit(("", "", target, parts.query, parts.fragment))
    if source_revision:
        repo_path = "/WaLSAteam/" + settings["project"]
        path = parts.path
        if parts.netloc.casefold() == "github.com":
            pattern = rf"^({re.escape(repo_path)}/(?:blob|tree|raw)/)main(/.*)$"
        elif parts.netloc.casefold() == "raw.githubusercontent.com":
            pattern = rf"^({re.escape(repo_path)}/)main(/.*)$"
        else:
            return value
        match = re.match(pattern, path, re.IGNORECASE)
        if match:
            source_path = unquote(match[2].lstrip("/"))
            if source_path in source_files or any(p.startswith(source_path + "/") for p in source_files):
                return urlunsplit((parts.scheme, parts.netloc, match[1] + source_revision + match[2],
                                  parts.query, parts.fragment))
    return value



def is_home_link(value, classes, page, entry):
    if "md-logo" in classes:
        return True
    if not {"md-tabs__link", "md-nav__link"} & classes:
        return False
    parts = urlsplit(value)
    if parts.netloc or parts.scheme or not parts.path:
        return False
    target = posixpath.normpath(
        parts.path.lstrip("/") if parts.path.startswith("/")
        else posixpath.join(posixpath.dirname(page), unquote(parts.path))
    )
    home = entry["path"] or "."
    return target in {home, posixpath.normpath(posixpath.join(home, "index.html"))}


class Decorator(HTMLParser):
    """Modify only document tags and relevant link attributes."""
    attribute = re.compile(r"(\b(?:href|src)\s*=\s*)([\"'])(.*?)\2", re.IGNORECASE | re.DOTALL)

    def __init__(self, content, rewrite, selector, styles, script, notice, page, entry):
        super().__init__(convert_charrefs=False)
        self.content = content
        self.rewrite = rewrite
        self.selector = selector
        self.styles = styles
        self.script = script
        self.notice = notice
        self.notice_inserted = False
        self.in_announce = False
        self.page = page
        self.entry = entry
        self.offsets = [0]
        self.offsets.extend(match.end() for match in re.finditer("\n", content))
        self.edits = []
        self.in_header = False
        self.in_project = False
        self.in_project_name = False
        self.inserted = False
        self.feed(content)
        self.close()

    def position(self):
        line, column = self.getpos()
        return self.offsets[line - 1] + column

    def handle_starttag(self, tag, attrs):
        original = self.get_starttag_text()
        start = self.position()
        attributes = dict(attrs)
        classes = set(attributes.get("class", "").split())
        if self.notice and tag == "div" and attributes.get("data-md-component") == "announce":
            self.in_announce = True
        if self.in_announce and not self.notice_inserted and "md-banner__inner" in classes:
            # Use the theme's announcement region above the navigation header.
            self.edits.append((start + len(original), start + len(original), self.notice))
            self.notice_inserted = True
        if tag == "header" and "md-header" in classes:
            self.in_announce = False
            if self.notice and not self.notice_inserted:
                self.edits.append((start, start, self.notice))
                self.notice_inserted = True
            self.in_header = True
        if self.in_header and not self.inserted:
            if tag == "div" and "md-header__topic" in classes and "data-md-component" not in attributes:
                self.in_project = True
            if self.in_project and tag == "span" and "md-ellipsis" in classes:
                self.in_project_name = True
        home = (
            tag == "a" and "href" in attributes
            and is_home_link(self.rewrite(attributes["href"]), classes, self.page, self.entry)
        )

        def replace(match):
            value = html.unescape(match[3])
            if home and match[1].lower().lstrip().startswith("href"):
                rewritten = relative_url(self.page, ".").rstrip("/") + "/"
            else:
                rewritten = self.rewrite(value)
            if rewritten == value:
                return match[0]
            return match[1] + match[2] + html.escape(rewritten, quote=True) + match[2]
        updated = original if tag == "link" and attributes.get("rel") == "canonical" else self.attribute.sub(replace, original)
        if home:
            updated = updated[:-1] + ' data-walsa-home=""' + updated[-1:]
        if updated != original:
            self.edits.append((start, start + len(original), updated))

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag):
        if tag == "span" and self.in_project_name:
            end = self.content.index(">", self.position()) + 1
            self.edits.append((end, end, self.selector))
            self.inserted = True
            self.in_project_name = False
            self.in_project = False
        if tag == "header" and self.in_header:
            if not self.inserted:
                raise ValueError("Documentation header has no project name for the version selector")
            self.in_header = False

    def result(self):
        if self.inserted:
            # Shared assets are referenced relative to this page, including
            # when the website is served from a subdirectory or locally.
            end = self.content.lower().index("</head>")
            self.edits.append((end, end, self.styles + self.script))
        output = self.content
        for start, end, replacement in sorted(self.edits, reverse=True):
            output = output[:start] + replacement + output[end:]
        return output


def decorate(directory, entry, entries, settings, asset_version, revision=None, source_files=frozenset()):
    for path in directory.rglob("*.html"):
        relative = path.relative_to(directory).as_posix()
        page = posixpath.join(entry["path"], relative)
        options = []
        for option in entries:
            selected = " selected" if option["path"] == entry["path"] else ""
            options.append(f'<option value="{html.escape(option["path"], quote=True)}"{selected}>'
                           f'{html.escape(option["label"])}</option>')
        selector = ('<span class="walsa-docs-version"><select aria-label="Documentation version" '
                    'title="Documentation version" id="walsa-docs-version">'
                    + "".join(options) + '</select></span>')
        styles = f'<link rel="stylesheet" href="{relative_url(page, "versions/selector.css")}?v={asset_version}">'
        script = f'<script defer src="{relative_url(page, "versions/selector.js")}?v={asset_version}"></script>'
        notice = ""
        if entry["kind"] == "archive":
            latest = relative_url(page, "index.html")
            notice = (f'<aside class="walsa-docs-version-notice" aria-label="Documentation version">'
                      f'You are viewing version {html.escape(entry["version"])}. '
                      f'<a href="{latest}" data-walsa-latest>Current documentation</a>')
            if relative.endswith("installation/index.html") and not relative.startswith("idl/"):
                notice += (f'<br>Python: <code>pip install {html.escape(settings["project"])}=='
                           f'{html.escape(entry["version"])}</code>')
            notice += "</aside>"
        content = path.read_text(encoding="utf-8")
        if "</head>" not in content.lower() or path.relative_to(directory).parts[0] in {"theme", "hooks"}:
            continue
        rewrite = lambda value: archived_link(value, directory, entry, settings, revision, source_files, page)
        output = Decorator(content, rewrite, selector, styles, script, notice, page, entry).result()
        if output != content:
            path.write_text(output, encoding="utf-8")



def current_version_redirects(site, current):
    for route in current["pages"]:
        page = route if route.endswith(".html") else route + "index.html"
        alias = f'versions/{current["version"]}/{page}'
        destination = site / alias
        destination.parent.mkdir(parents=True, exist_ok=True)
        target = relative_url(alias, page)
        if page.endswith("index.html"):
            target = relative_url(alias, posixpath.dirname(page) or ".").rstrip("/") + "/"
        encoded = html.escape(target, quote=True)
        destination.write_text(
            '<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta http-equiv="refresh" content="0; url={encoded}">'
            '<meta name="robots" content="noindex">'
            '<title>Documentation</title></head><body>'
            f'<a href="{encoded}">Open documentation</a></body></html>\n',
            encoding="utf-8",
        )


def publish_tree(source, repo, output, settings):
    versions = releases(repo, settings)
    current = package_version(source, settings)
    if current < versions[0][0]:
        raise ValueError(f"Current version {current} precedes release {versions[0][0]}")
    versions = [(v, tag) for v, tag in versions if v < current]
    entries = [{"kind": "current", "version": str(current), "path": "", "label": str(current)}]
    entries += [{"kind": "archive", "version": str(v), "path": f"versions/{v}", "label": str(v)}
                for v, _ in versions]
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        manifest = output / "versions.json"
        if not manifest.is_file() or json.loads(manifest.read_text()).get("project") != settings["project"]:
            raise ValueError(f"Refusing to replace non-versioned directory {output}")
    with tempfile.TemporaryDirectory(prefix="walsa-docs-", dir=output.parent) as temp:
        temp = Path(temp)
        site = temp / "site"
        site.mkdir()
        sources = {}
        # Build individual release archives before the root. Build each in
        # its own directory so MkDocs cannot erase another version.
        for entry, (version, tag) in zip(entries[1:], versions):
            revision = settings.get("documentation_revisions", {}).get(tag, tag)
            print(f"Building {settings['project']} {version} from {revision}", flush=True)
            with tempfile.TemporaryDirectory(prefix="release-", dir=temp) as release:
                snapshot = Path(release) / "source"
                archive_source(repo, revision, snapshot)
                if package_version(snapshot, settings) != version:
                    raise ValueError(f"{revision} does not describe release {version}")
                if not (snapshot / "mkdocs.yml").is_file():
                    raise ValueError(f"No documentation configuration at {revision}")
                destination = site / entry["path"]
                build(snapshot, destination, urljoin(settings["site_url"], entry["path"] + "/"),
                      settings["strict"])
                sources[entry["path"]] = (revision, frozenset(
                    p.relative_to(snapshot).as_posix() for p in snapshot.rglob("*") if p.is_file()))
        root = temp / "current"
        build(source, root, settings["site_url"], settings["strict"])
        if any((root / reserved).exists() for reserved in ("versions", "versions.json")):
            raise ValueError("Documentation paths conflict with version directories")
        for child in root.iterdir():
            child.rename(site / child.name)
        for entry in entries:
            directory = site / entry["path"]
            if not entry["path"]:
                # Avoid traversing archives when enumerating the root site.
                entry["pages"] = [p for p in page_routes(directory)
                                  if not p.startswith("versions/")]
            else:
                entry["pages"] = page_routes(directory)
        assets = source / "tools" / "docs_versioning"
        manifest = {"project": settings["project"], "latest": str(current), "entries": entries}
        asset_version = hashlib.sha256(
            json.dumps(manifest, sort_keys=True).encode()
            + (assets / "selector.js").read_bytes()
            + (assets / "selector.css").read_bytes()
        ).hexdigest()[:12]
        # Decorate archived builds first and the root separately below.
        for entry in entries[1:]:
            revision, files = sources.get(entry["path"], (None, frozenset()))
            decorate(site / entry["path"], entry, entries, settings, asset_version, revision, files)
        # Temporarily move version trees out of root to avoid modifying them twice.
        for name in ("versions",):
            if (site / name).exists():
                (site / name).rename(temp / name)
        revision, files = sources.get("", (None, frozenset()))
        decorate(site, entries[0], entries, settings, asset_version, revision, files)
        for name in ("versions",):
            if (temp / name).exists():
                (temp / name).rename(site / name)
        current_version_redirects(site, entries[0])
        shutil.copy2(assets / "selector.css", site / "versions" / "selector.css")
        # A local data script avoids a network request on every navigation.
        script_data = "(() => {\nconst walsaDocsVersions = " + json.dumps(manifest, ensure_ascii=True) + ";\n"
        (site / "versions" / "selector.js").write_text(
            script_data + (assets / "selector.js").read_text(encoding="utf-8") + "\n})();\n", encoding="utf-8")
        (site / "versions.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        for entry in entries:
            folder = site / entry["path"]
            for route in entry["pages"]:
                path = folder / route
                if path.is_dir():
                    path /= "index.html"
                content = path.read_text(encoding="utf-8")
                if route == "" or '<header class="md-header' in content:
                    if content.count('id="walsa-docs-version"') != 1 or f"selector.js?v={asset_version}" not in content:
                        raise ValueError(f"Missing documentation version control: {path}")
        if output.exists():
            output.rename(temp / "previous")
        try:
            site.rename(output)
        except OSError:
            if (temp / "previous").exists():
                (temp / "previous").rename(output)
            raise
    print(f"Versioned documentation: {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("site-versions"))
    parser.add_argument("--repo-dir", type=Path, help="Local Git repository supplying release tags.")
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1]
    repo = (args.repo_dir or source).resolve()
    settings = json.loads((source / "docs-versioning.json").read_text(encoding="utf-8"))
    publish_tree(source, repo, args.output.resolve(), settings)


if __name__ == "__main__":
    main()
