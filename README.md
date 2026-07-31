# site-checks

Automated checks for the hand-written static sites in `C:\Git_Repos`. One
dependency-free Python script plus a reusable GitHub Actions workflow.

**Every check here exists because the underlying bug actually shipped on one of
these sites.** This is the going-live checklist from
`.claude/guides/static-sites.md`, turned from something a human has to remember
into something that fails loudly.

## Run it locally

```bash
python check_site.py                      # current directory
python check_site.py ../hope-website-repo
python check_site.py ../hope-website-repo --warnings-as-errors
```

Exit code is `0` when clean (warnings allowed) and `1` when any error is found.

## Turn it on for a site

Add `.github/workflows/site-checks.yml` to the site repo:

```yaml
name: Site checks
on:
  push:
  pull_request:
jobs:
  check:
    uses: alexharper24/site-checks/.github/workflows/site-checks.yml@main
```

While a site still has known findings, start in report-only mode so the build
stays green and you can burn the list down gradually:

```yaml
    with:
      continue-on-error: true
```

Findings appear in the run's job summary either way.

## What it checks

| Check | Why it exists |
|---|---|
| `assets` | A referenced image exists locally but **is not committed**. HTML deployed without its images is the single most common production bug across these repos. Also catches case-only mismatches, which work on Windows and 404 on GitHub Pages. |
| `cachebust` | `style.css` / `main.js` / favicon references with no `?v=`. Pages sends `max-age=600` and browsers cache favicons through a hard refresh, so a correct fix can sit live and invisible. This one bit `mldesigns` twice. |
| `lightmode` | Missing `<meta name="color-scheme">`. iOS Safari inverts pages without it into unreadable dark-on-dark. |
| `dashes` | Em or en dashes in anything a visitor can read, including `alt`, `title`, and meta descriptions. They read as AI-generated. |
| `links` | Relative `.html` links that do not resolve. |
| `css` | The `@media (hover: none)`, `prefers-color-scheme: dark`, and `@media print` blocks exist and are non-empty, plus balanced braces. A CSS syntax error silently drops an entire block and is invisible in normal rendering. |
| `seo` | Per page: `<title>`, meta description, canonical, `og:title`. Optionally asserts the canonical uses the expected domain. |
| `sitemap` | Every root page appears in `sitemap.xml`. Adding a page and forgetting the sitemap is easy. |
| `nav` | The header/nav link set matches across pages. The shared shell is copy-pasted into every page, so it drifts. |
| `ids` | Duplicate `id` attributes on a page. |
| `alt` | `<img>` with no `alt` attribute. |
| `analytics` | Opt-in. Hope's GA4 tag was silently dropped once by committing an older copy of a page, which flatlined analytics with no error. |
| `forms` | Warns on an unconfigured `YOUR_FORM_ID` and on a form with no honeypot. |

## Per-repo configuration

Optional `.sitecheck.json` in the site repo root. Everything is optional:

```json
{
  "require_analytics": true,
  "expect_domain": "hopebaptistwarsaw.org",
  "base_path": "williamssisters-website-repo",
  "ignore_files": ["Phillips-OnePage-Preview.html", "hero-options.html"],
  "ignore_checks": ["sitemap"]
}
```

- **`base_path`** matters for sites on a GitHub Pages *project* URL. Their
  `404.html` links absolutely and carries the repo name as a prefix, which is not
  part of the on-disk layout. Without this the checker reports a correct 404 page
  as entirely broken. It is auto-detected from the repo folder name, so set it
  only when the repo name and the Pages path differ.
- **`ignore_files`** is the right home for single-file previews and
  `hero-options.html` style pages that are never hosted.
- **`ignore_checks`** takes any check name from the table above.

## Known non-issues

Do not "fix" these; the checker already accounts for them:

- `404.html` is excluded from the nav-consistency check. It is served from
  arbitrary depths, so it links absolutely and may carry a reduced nav.
- **Redirect stubs** (a page whose `<meta http-equiv="refresh">` bounces the
  visitor elsewhere, like alexharper's `pricing.html`) skip the light-mode, SEO,
  and sitemap checks. They never render, so a viewport meta or a meta description
  would be pointless.
- **`noindex` pages** are not required to carry a meta description or appear in
  `sitemap.xml`. That is the correct state for a 404 or thank-you page.
- A form honeypot legitimately sits outside the viewport.
- An unconfigured `YOUR_FORM_ID` is a warning, not an error. Shipping the guard
  is deliberate pre-launch behaviour.
- A filename merely *containing* uppercase is fine. Only a genuine case
  **mismatch** between the reference and the file breaks on Pages, and Windows
  cannot detect that via `os.path.isfile`, so directory entries are compared.

## Generated sites

`williamssisters-website-repo` builds every page from `data/*.json` via
`scripts/build_site.py`. Findings there must be fixed in the **template or the
build script**, never in the output HTML, which is overwritten on the next build.
`css/kitchens.css` is likewise generated; `css/style.css` is hand-written.

## Adding a check

Add a `_check_*` function, call it from `check_repo`, and gate it behind its name
in `ignore_checks`. Then add a row to the table above saying **which real bug it
prevents** — a check that cannot cite one is probably noise.

Verify both directions before committing: that it no longer fires on the false
positive, and that it still catches a deliberately injected instance of the real
bug.
