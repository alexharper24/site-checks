#!/usr/bin/env python3
"""
Static-site checks for the hand-written sites in C:\\Git_Repos.

Dependency-free (stdlib only), no build step, no browser. Run it from a site
repo's root, or point it at one:

    python check_site.py                 # checks the current directory
    python check_site.py path/to/repo
    python check_site.py --warnings-as-errors

Every check here exists because the underlying bug actually shipped on one of
these sites at least once. See .claude/guides/repo-standards.md for the history.

Exit codes:  0 = clean (warnings allowed)   1 = at least one error

Per-repo configuration is optional. Drop a .sitecheck.json in the repo root:

    {
      "require_analytics": true,
      "expect_domain": "hopebaptistwarsaw.org",
      "ignore_files": ["Phillips-OnePage-Preview.html"],
      "ignore_checks": ["sitemap"],
      "asset_dirs": ["img", "images", "assets", "css", "js"]
    }
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from html.parser import HTMLParser
from urllib.parse import unquote, urlparse

# ---------------------------------------------------------------------------
# findings
# ---------------------------------------------------------------------------

ERROR, WARN = "error", "warning"


class Findings:
    def __init__(self) -> None:
        self.items: list[tuple[str, str, str, str]] = []  # level, check, where, message

    def add(self, level: str, check: str, where: str, message: str) -> None:
        self.items.append((level, check, where, message))

    def error(self, check: str, where: str, message: str) -> None:
        self.add(ERROR, check, where, message)

    def warn(self, check: str, where: str, message: str) -> None:
        self.add(WARN, check, where, message)

    @property
    def errors(self) -> int:
        return sum(1 for level, *_ in self.items if level == ERROR)

    @property
    def warnings(self) -> int:
        return sum(1 for level, *_ in self.items if level == WARN)


# ---------------------------------------------------------------------------
# a tolerant HTML reader
# ---------------------------------------------------------------------------

VOID = {"img", "br", "hr", "input", "meta", "link", "source", "area", "base", "col"}


class Page(HTMLParser):
    """Collects what the checks need, and is deliberately forgiving of bad markup."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.refs: list[tuple[str, str, int]] = []   # attr, value, line
        self.ids: list[tuple[str, int]] = []
        self.imgs: list[tuple[dict, int]] = []
        self.metas: list[dict] = []
        self.links: list[dict] = []
        self.title: str | None = None
        self.text_chunks: list[tuple[str, int]] = []
        self.nav_targets: list[str] = []
        self.has_gtag = False
        self._skip_depth = 0
        self._in_title = False
        self._in_nav = 0

    def handle_starttag(self, tag, attrs_list):
        attrs = {k.lower(): (v or "") for k, v in attrs_list}
        line = self.getpos()[0]

        if tag in ("script", "style", "template", "noscript"):
            self._skip_depth += 1
            src = attrs.get("src", "")
            if "googletagmanager.com/gtag" in src or "cloudflareinsights" in src:
                self.has_gtag = True
        if tag == "title":
            self._in_title = True
        if tag in ("nav", "header"):
            self._in_nav += 1

        if "id" in attrs:
            self.ids.append((attrs["id"], line))
        if tag == "img":
            self.imgs.append((attrs, line))
        if tag == "meta":
            self.metas.append(attrs)
        if tag == "link":
            self.links.append(attrs)

        for attr in ("src", "href", "poster", "content", "srcset", "data-src"):
            if attr not in attrs:
                continue
            val = attrs[attr]
            if attr == "content" and not _looks_like_path(val):
                continue
            if attr == "srcset":
                for cand in _srcset_urls(val):
                    self.refs.append((attr, cand, line))
                continue
            self.refs.append((attr, val, line))

        if tag == "a" and self._in_nav and "href" in attrs:
            self.nav_targets.append(attrs["href"])

    def handle_endtag(self, tag):
        if tag in ("script", "style", "template", "noscript") and self._skip_depth:
            self._skip_depth -= 1
        if tag == "title":
            self._in_title = False
        if tag in ("nav", "header") and self._in_nav:
            self._in_nav -= 1

    def handle_data(self, data):
        if self._in_title:
            # Captured as the title, deliberately NOT added to body text: a dash
            # separating a label from a location is fine in a title.
            self.title = (self.title or "") + data
            return
        if self._skip_depth == 0 and data.strip():
            self.text_chunks.append((data, self.getpos()[0]))

    def error(self, message):  # HTMLParser hook; never abort a run over bad markup
        pass


def is_redirect_stub(page: Page) -> bool:
    """A page whose only job is to bounce the visitor elsewhere.

    alexharper's pricing.html and terms.html are `http-equiv=refresh` stubs
    pointing at plans.html. They never render, so demanding a viewport meta, a
    colour-scheme meta, or a meta description of them is noise.
    """
    for meta in page.metas:
        if meta.get("http-equiv", "").lower() == "refresh":
            return True
    return False


def is_noindex(page: Page) -> bool:
    for meta in page.metas:
        if meta.get("name", "").lower() == "robots" and "noindex" in meta.get("content", "").lower():
            return True
    return False


def _srcset_urls(value: str) -> list:
    """The candidate URLs in a srcset, read the way the HTML spec reads them.

    A URL runs to the next whitespace, so a comma inside it belongs to it, as in a Wix image
    address such as .../w_640,h_427,q_85,enc_auto/i.jpg. Splitting on every comma reported
    "enc_auto/i.jpg" as a missing file on every Puppy Connection page with a Wix photo.
    """
    urls, i, n = [], 0, len(value)
    while i < n:
        while i < n and (value[i].isspace() or value[i] == ","):
            i += 1
        start = i
        while i < n and not value[i].isspace():
            i += 1
        url = value[start:i]
        if url.endswith(","):
            url = url.rstrip(",")
        else:
            depth = 0  # skip the descriptors up to the comma that ends this candidate
            while i < n and not (value[i] == "," and depth == 0):
                depth += {"(": 1, ")": -1}.get(value[i], 0)
                i += 1
        if url:
            urls.append(url)
    return urls


def _looks_like_path(value: str) -> bool:
    v = value.strip()
    if not v or " " in v.strip():
        return bool(re.match(r"^[^\s]+\.(png|jpe?g|webp|svg|ico|gif|avif)$", v, re.I))
    return bool(re.search(r"\.(png|jpe?g|webp|svg|ico|gif|avif)(\?|$)", v, re.I)) or v.startswith(
        ("http://", "https://", "/")
    )


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def is_external(url: str) -> bool:
    u = url.strip()
    return u.startswith(
        ("http://", "https://", "//", "mailto:", "tel:", "sms:", "data:", "javascript:", "#")
    ) or u == ""


def strip_query(url: str) -> str:
    return urlparse(url).path


def resolve_local(root: str, value: str, base_path: str) -> str | None:
    """Map a local URL to a repo-relative path, honouring base_path.

    Root-relative URLs are legitimate on these sites: a 404 page can be served
    from any depth, so it must link absolutely. On a GitHub Pages *project* URL
    those absolute links carry the repo name as a prefix (the site's base_path),
    which is not part of the on-disk layout and has to be stripped before the
    path can be resolved. Getting this wrong reports a correct 404.html as
    entirely broken.
    """
    path = unquote(strip_query(value))
    if not path:
        return None
    if path.startswith("/"):
        path = path[1:]
        if base_path and (path == base_path or path.startswith(base_path + "/")):
            path = path[len(base_path) :].lstrip("/")
    return path or None


def detect_base_path(root: str, cfg: dict, pages: list[str]) -> str:
    """Config wins; otherwise infer from root-relative links that name a folder."""
    if "base_path" in cfg:
        return cfg["base_path"].strip("/")
    repo_name = os.path.basename(root.rstrip(os.sep))
    for name in pages:
        try:
            raw = open(os.path.join(root, name), encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        if re.search(r'["\'](?:/' + re.escape(repo_name) + r')/', raw):
            return repo_name
    return ""


def exact_case_exists(root: str, rel: str) -> bool | None:
    """True/False if the path exists with exactly this casing; None if undecidable.

    Windows resolves paths case-insensitively, so os.path.isfile happily accepts
    img/Logo.PNG for a file named img/logo.png. GitHub Pages does not. Comparing
    against the real directory entries is the only way to catch that here.
    """
    parts = rel.replace("/", os.sep).split(os.sep)
    current = root
    for i, part in enumerate(parts):
        try:
            entries = os.listdir(current)
        except OSError:
            return None
        if part not in entries:
            return False
        current = os.path.join(current, part)
        if i < len(parts) - 1 and not os.path.isdir(current):
            return False
    return True


def tracked_files(root: str) -> set[str] | None:
    try:
        out = subprocess.run(
            ["git", "-C", root, "ls-files"],
            capture_output=True, text=True, timeout=60, check=False,
        )
        if out.returncode != 0:
            return None
        return {line.strip().replace("/", os.sep) for line in out.stdout.splitlines() if line.strip()}
    except (OSError, subprocess.SubprocessError):
        return None


def load_config(root: str) -> dict:
    path = os.path.join(root, ".sitecheck.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"  ! could not read .sitecheck.json ({exc}); using defaults", file=sys.stderr)
        return {}


def html_files(root: str, ignore: list[str]) -> list[str]:
    out = []
    for name in sorted(os.listdir(root)):
        if not name.lower().endswith(".html"):
            continue
        if name in ignore:
            continue
        out.append(name)
    return out


def visible_text(page: Page) -> list[tuple[str, int]]:
    """Prose a visitor reads. Excludes title-style label fields on purpose.

    An em dash separating a label from a location is ordinary typography:
    `Phillips Haircutting & Barber Shop — Louisville, KY`. An em dash joining
    clauses inside a sentence is the thing that reads as AI-written:
    `A real neighborhood barber shop — sharp cuts, honest prices`. Only the
    second kind is a finding, so <title> / og:title / twitter:title are not
    scanned. Descriptions ARE scanned, because they are sentences.
    """
    chunks = list(page.text_chunks)
    for attrs, line in page.imgs:
        for key in ("alt", "title"):
            if attrs.get(key):
                chunks.append((attrs[key], line))
    for meta in page.metas:
        name = meta.get("name", "").lower()
        prop = meta.get("property", "").lower()
        if name in ("description", "author") or prop in (
            "og:description",
            "twitter:description",
        ):
            if meta.get("content"):
                chunks.append((meta["content"], 0))
    return chunks


# ---------------------------------------------------------------------------
# the checks
# ---------------------------------------------------------------------------

def check_repo(root: str, cfg: dict, f: Findings) -> None:
    ignore_files = cfg.get("ignore_files", [])
    skip = set(cfg.get("ignore_checks", []))
    pages = html_files(root, ignore_files)
    if not pages:
        f.warn("setup", ".", "no .html files at the repo root; nothing to check")
        return

    tracked = tracked_files(root)
    base_path = detect_base_path(root, cfg, pages)
    parsed: dict[str, Page] = {}

    for name in pages:
        path = os.path.join(root, name)
        raw = open(path, encoding="utf-8", errors="replace").read()
        page = Page()
        page.feed(raw)
        parsed[name] = page

        if "assets" not in skip:
            _check_assets(root, name, page, tracked, base_path, f)
        if "cachebust" not in skip:
            _check_cachebust(name, raw, f)
        if "lightmode" not in skip:
            _check_lightmode(name, raw, page, f)
        if "dashes" not in skip:
            _check_dashes(name, page, f)
        if "links" not in skip:
            _check_links(root, name, page, pages, base_path, f)
        if "seo" not in skip:
            _check_seo(name, page, cfg, f)
        if "ids" not in skip:
            _check_ids(name, page, f)
        if "alt" not in skip:
            _check_alt(name, page, f)
        if "analytics" not in skip and cfg.get("require_analytics"):
            if not page.has_gtag and "gtag(" not in raw and "cloudflareinsights" not in raw:
                f.error("analytics", name, "analytics tag missing (require_analytics is on)")

    if "sitemap" not in skip:
        _check_sitemap(root, pages, parsed, f)
    if "nav" not in skip:
        _check_nav_consistency(parsed, base_path, f)
    if "css" not in skip:
        # Discover stylesheets from the pages themselves. Guessing filenames
        # missed studio.css, css/style.css, and assets/css/styles.css, which
        # silently skipped the CSS checks on five sites.
        css_text, css_names = _collect_css(root, parsed, base_path)
        if css_text:
            _check_css(css_text, ", ".join(css_names) or "stylesheet", f)
        else:
            f.warn("css", ".", "no external stylesheet linked; CSS checks skipped (styles may be inline)")
    if "forms" not in skip:
        _check_forms(root, pages, f)


def _check_assets(root, name, page, tracked, base_path, f):
    for attr, value, line in page.refs:
        if is_external(value):
            continue
        rel = resolve_local(root, value, base_path)
        if not rel or rel.lower().endswith(".html"):
            continue
        if not re.search(r"\.(png|jpe?g|webp|svg|ico|gif|avif|css|js|pdf|woff2?)$", rel, re.I):
            continue
        disk = os.path.join(root, rel.replace("/", os.sep))
        if not os.path.isfile(disk):
            f.error("assets", f"{name}:{line}", f"{attr}=\"{value}\" does not exist on disk")
            continue
        if tracked is not None and rel.replace("/", os.sep) not in tracked:
            f.error(
                "assets",
                f"{name}:{line}",
                f"{attr}=\"{value}\" exists locally but is NOT COMMITTED "
                f"(this is the broken-image-in-production bug)",
            )
        # Only a genuine case mismatch matters. The file existing with different
        # casing works on Windows and 404s on GitHub Pages.
        if exact_case_exists(root, rel) is False:
            f.error(
                "assets",
                f"{name}:{line}",
                f"{attr}=\"{value}\" resolves only case-insensitively; Pages is "
                f"case-sensitive and will 404",
            )
        if value.startswith("/") and not value.startswith("//") and not base_path:
            f.warn(
                "assets",
                f"{name}:{line}",
                f"{attr}=\"{value}\" is root-relative with no base_path; "
                f"breaks on a Pages project subpath",
            )


def _check_cachebust(name, raw, f):
    for m in re.finditer(r"""<link[^>]+href=["']([^"']*\.css)(\?[^"']*)?["']""", raw, re.I):
        href, query = m.group(1), m.group(2) or ""
        if is_external(href):
            continue
        if "v=" not in query:
            f.error("cachebust", name, f"{href} has no ?v= cache-buster")
    for m in re.finditer(r"""<script[^>]+src=["']([^"']*\.js)(\?[^"']*)?["']""", raw, re.I):
        src, query = m.group(1), m.group(2) or ""
        if is_external(src):
            continue
        if "v=" not in query:
            f.error("cachebust", name, f"{src} has no ?v= cache-buster")
    for m in re.finditer(
        r"""<link[^>]+rel=["'][^"']*icon[^"']*["'][^>]*href=["']([^"']+?)(\?[^"']*)?["']""", raw, re.I
    ):
        href, query = m.group(1), m.group(2) or ""
        if not is_external(href) and "v=" not in query:
            f.warn("cachebust", name, f"favicon {href} has no ?v=; browsers cache icons through a hard refresh")


def _check_lightmode(name, raw, page, f):
    if is_redirect_stub(page):
        return
    has_meta = any(
        m.get("name", "").lower() in ("color-scheme", "supported-color-schemes") for m in page.metas
    )
    if not has_meta:
        f.error("lightmode", name, "no <meta name=\"color-scheme\">; iOS Safari will invert the page")


# An en dash between two numbers or clock times is a range, which is exactly what
# an en dash is for: "8am\u20136pm", "9:00am \u2013 4:00pm", "2020\u20132024". Flagging those would
# be flagging correct typography. Only prose dashes read as AI-written.
RANGE_DASH = re.compile(
    r"\d\s*(?:am|pm|a\.m\.|p\.m\.)?\s*[\u2013\u2014]\s*\d",
    re.I,
)


def _strip_ranges(text: str) -> str:
    return RANGE_DASH.sub(lambda m: m.group(0).replace("\u2013", "-").replace("\u2014", "-"), text)


def _check_dashes(name, page, f):
    for text, line in visible_text(page):
        cleaned = _strip_ranges(text)
        for ch, label in (("\u2014", "em dash"), ("\u2013", "en dash")):
            if ch in cleaned:
                snippet = re.sub(r"\s+", " ", text.strip())[:70]
                f.error(
                    "dashes", f"{name}:{line}", f"{label} in copy: \u201c{snippet}\u201d"
                )
                break


def _check_links(root, name, page, pages, base_path, f):
    for attr, value, line in page.refs:
        if attr != "href" or is_external(value):
            continue
        bare = value.split("#")[0]
        if not bare or not strip_query(bare).lower().endswith(".html"):
            continue
        target = resolve_local(root, bare, base_path)
        if not target:
            continue
        if not os.path.isfile(os.path.join(root, target.replace("/", os.sep))):
            f.error("links", f"{name}:{line}", f"link to {value} does not resolve")


def _check_seo(name, page, cfg, f):
    if not (page.title or "").strip():
        f.error("seo", name, "no <title>")
    if is_redirect_stub(page):
        return
    # A page telling crawlers not to index it does not need indexable metadata.
    # This is the correct state for 404 pages and thank-you pages, not an omission.
    indexable = not is_noindex(page)
    if indexable and not any(m.get("name", "").lower() == "description" for m in page.metas):
        f.error("seo", name, "no meta description")
    if not indexable:
        return
    canon = [l for l in page.links if l.get("rel", "").lower() == "canonical"]
    if not canon:
        f.warn("seo", name, "no canonical link")
    elif cfg.get("expect_domain"):
        href = canon[0].get("href", "")
        if cfg["expect_domain"] not in href:
            f.error("seo", name, f"canonical {href!r} does not use expected domain {cfg['expect_domain']!r}")
    if not any(m.get("property", "").lower() == "og:title" for m in page.metas):
        f.warn("seo", name, "no og:title")


def _check_ids(name, page, f):
    seen = defaultdict(list)
    for ident, line in page.ids:
        seen[ident].append(line)
    for ident, lines in seen.items():
        if len(lines) > 1:
            f.error("ids", f"{name}:{lines[1]}", f"duplicate id \"{ident}\" (also line {lines[0]})")


def _check_alt(name, page, f):
    for attrs, line in page.imgs:
        if "alt" not in attrs:
            f.error("alt", f"{name}:{line}", f"<img src=\"{attrs.get('src','?')}\"> has no alt attribute")


def _check_sitemap(root, pages, parsed, f):
    path = os.path.join(root, "sitemap.xml")
    if not os.path.isfile(path):
        f.warn("sitemap", ".", "no sitemap.xml")
        return
    sitemap = open(path, encoding="utf-8", errors="replace").read()
    for name in pages:
        if name in ("404.html",):
            continue
        page = parsed.get(name)
        # A redirect stub or a noindex page belongs out of the sitemap, not in it.
        if page is not None and (is_redirect_stub(page) or is_noindex(page)):
            continue
        stem = name[:-5]
        if name not in sitemap and f"/{stem}" not in sitemap and not (
            name == "index.html" and re.search(r"<loc>[^<]*/</loc>", sitemap)
        ):
            f.error("sitemap", "sitemap.xml", f"{name} is not listed")


def _check_nav_consistency(parsed, base_path, f):
    if len(parsed) < 2:
        return
    sets = {}
    for name, page in parsed.items():
        # 404.html is excluded on purpose: it is served from arbitrary depths, so
        # it links absolutely and may carry a reduced nav. Comparing it against
        # the normal pages reports a difference that is correct by design.
        if name == "404.html":
            continue
        targets = set()
        for t in page.nav_targets:
            if is_external(t) or not strip_query(t).lower().endswith(".html"):
                continue
            rel = resolve_local(".", t.split("#")[0], base_path)
            if rel:
                targets.add(rel)
        if targets:
            sets[name] = frozenset(targets)
    if len(set(sets.values())) > 1:
        counts = defaultdict(list)
        for name, targets in sets.items():
            counts[targets].append(name)
        majority = max(counts, key=lambda k: len(counts[k]))
        for targets, names in counts.items():
            if targets == majority:
                continue
            missing = sorted(majority - targets)
            extra = sorted(targets - majority)
            detail = []
            if missing:
                detail.append(f"missing {', '.join(missing)}")
            if extra:
                detail.append(f"extra {', '.join(extra)}")
            f.error("nav", ", ".join(sorted(names)), f"header/nav differs from the other pages: {'; '.join(detail)}")


def _collect_css(root, parsed, base_path):
    """Concatenate every locally-linked stylesheet, in first-seen order."""
    names: list[str] = []
    for page in parsed.values():
        for link in page.links:
            if "stylesheet" not in link.get("rel", "").lower():
                continue
            href = link.get("href", "")
            if is_external(href):
                continue
            rel = resolve_local(root, href, base_path)
            if rel and rel not in names and os.path.isfile(
                os.path.join(root, rel.replace("/", os.sep))
            ):
                names.append(rel)
    text = ""
    for rel in names:
        try:
            text += open(
                os.path.join(root, rel.replace("/", os.sep)), encoding="utf-8", errors="replace"
            ).read() + "\n"
        except OSError:
            continue
    return text, names


# (label, pattern, missing-block severity).
#
# `@media (hover: none)` is an error: without it, hover-styled elements need two
# taps on iOS, which is a real functional bug.
#
# `@media (prefers-color-scheme: dark)` is only a warning. Measured 2026-07-31 on
# faithsblissfuldelights, which has no such block: in a genuine dark-mode browser
# it still rendered a cream canvas with dark text, because `color-scheme: light
# only` on :root is what actually prevents the inversion. The override block is
# defence-in-depth, and a careless one washes out intentionally-dark elements
# (that same site has a dark footer that must stay dark). Caveat: this was
# measured in Chromium; iOS Safari could not be tested here, which is why the
# finding is still reported rather than dropped.
#
# `@media print` is a warning: nice to have, not a bug.
CSS_BLOCKS = (
    ("@media print", r"@media\s+print\s*\{", WARN),
    ("@media (hover: none)", r"@media\s*\([^)]*hover\s*:\s*none[^)]*\)\s*\{", ERROR),
    (
        "@media (prefers-color-scheme: dark)",
        r"@media\s*\([^)]*prefers-color-scheme\s*:\s*dark[^)]*\)\s*\{",
        WARN,
    ),
)


def _hover_lift_selectors(css: str) -> list[str]:
    """:hover rules that move or shadow an element, i.e. the double-tap risk.

    A hover rule that only changes colour is harmless on touch: there is no
    pointer, so nothing sticks in a way anyone notices. A hover rule that applies
    a transform or a box-shadow leaves the element visibly lifted after a tap and
    is the reason the first tap does not activate the link. Only the second kind
    justifies requiring an `@media (hover: none)` block.
    """
    found = []
    for m in re.finditer(r"([^{}]*:hover[^{}]*)\{([^{}]*)\}", css):
        body = m.group(2).lower()
        if re.search(r"(?:^|;)\s*(transform|box-shadow)\s*:", body):
            sel = " ".join(m.group(1).split())
            if sel and sel not in found:
                found.append(sel)
    return found


def _check_css(css, where, f):
    lift = _hover_lift_selectors(css)
    for label, pattern, severity in CSS_BLOCKS:
        if label == "@media (hover: none)" and not lift:
            continue  # colour-only hovers; nothing to neutralise
        m = re.search(pattern, css, re.I)
        if not m:
            detail = ""
            if label == "@media (hover: none)":
                detail = (
                    f" ({len(lift)} hover rule(s) apply a transform or box-shadow, "
                    f"which stays stuck after a tap on iOS)"
                )
            f.add(severity, "css", where, f"no {label} block found{detail}")
            continue
        body = _brace_body(css, m.end() - 1)
        if body is None:
            f.error("css", where, f"{label} block has unbalanced braces")
        elif not body.strip():
            f.error("css", where, f"{label} block is empty")
    if "color-scheme" not in css:
        f.error("css", where, "no color-scheme declaration; needed for the light-mode lock")
    opens, closes = css.count("{"), css.count("}")
    if opens != closes:
        f.error("css", where, f"unbalanced braces ({opens} open, {closes} close); a block may be silently dropped")


def _brace_body(text: str, open_idx: int) -> str | None:
    depth = 0
    for i in range(open_idx, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[open_idx + 1 : i]
    return None


def _check_forms(root, pages, f):
    for name in pages:
        raw = open(os.path.join(root, name), encoding="utf-8", errors="replace").read()
        if "YOUR_FORM_ID" in raw:
            f.warn("forms", name, "form endpoint is still YOUR_FORM_ID (expected before launch)")
        if "<form" in raw.lower() and not re.search(r"_gotcha|_honey\b|honeypot", raw, re.I):
            f.warn("forms", name, "a form with no honeypot field")


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def main(argv: list[str]) -> int:
    strict = "--warnings-as-errors" in argv
    args = [a for a in argv[1:] if not a.startswith("--")]
    root = os.path.abspath(args[0]) if args else os.getcwd()
    if not os.path.isdir(root):
        print(f"not a directory: {root}", file=sys.stderr)
        return 2

    cfg = load_config(root)
    f = Findings()
    check_repo(root, cfg, f)

    label = os.path.basename(root.rstrip(os.sep))
    print(f"\n=== {label} ===")
    if not f.items:
        print("  clean: no issues found")
        return 0

    order = {ERROR: 0, WARN: 1}
    for level, check, where, message in sorted(f.items, key=lambda i: (order[i[0]], i[1], i[2])):
        tag = "ERROR" if level == ERROR else "warn "
        print(f"  {tag} [{check}] {where}: {message}")

    print(f"\n  {f.errors} error(s), {f.warnings} warning(s)")
    if f.errors or (strict and f.warnings):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
