# CLAUDE.md

Guidance for Claude Code working in this repository.

## Status

Python CLI (`carousel`) that turns one PubMed paper into a source-checked
Indonesian Instagram carousel. See README.md for the workflow and the accuracy
guards. Nothing is posted without the doctor's explicit approval of the exact
slides and caption; never run `approve --digest` or `publish --live` unasked.

## Repository layout

```
.claude/
  settings.json        Permissions, hooks (checked in, shared with the team)
  settings.local.json  Personal overrides (gitignored, never commit)
  hooks/
    session-start.sh   Dependency bootstrap, runs at session start
  agents/              article-scout, slide-writer, fact-checker, designer
  commands/            /daily-carousel: runs the four agents, stops for approval
src/carousel/
  cli.py               Commands: discover, scout, draft, check, review, render, approve,
                       publish, freeform, yt-scan, yt-idea, imagine, sample
  pubmed.py            NCBI E-utilities search/fetch + XML parsing
  scout.py             Exclusions, 1-5 scores, top 3 -> output/<date>/articles.json
  connector.py         PubMed connector: queries within its limits, reads its output
  history.py           posted.csv: skip and record published papers
  llm.py               Claude draft + fact-check calls (structured output)
  source.py            Full text from saved PubMed connector output
  gate.py              Fact-check gate used by `gate` and `render --require-review`
  schema.py            Pydantic output schemas
  checks.py            Deterministic checks (verbatim quotes, sourced numbers)
  render.py            Jinja2 + Playwright -> 1080x1350 PNG or JPEG (health + freeform)
  publish.py           Approval marker + Instagram API; setup in docs/instagram-setup.md
  youtube.py           YouTube Data API v3: search, stats, comments (no author names)
  gemini.py            google-genai: YouTube video briefs, image generation (optional extra)
  insights.py          Claude demand report + freeform drafts from YouTube data
  templates/           carousel.html.j2, base.css (components, tokens only),
                       themes/<name>.css (primitive -> semantic -> component tokens)
  prompts/, sample/
design/                Design system doc + reference slides the noir theme came from
examples/              Free-form carousel specs (JSON + SVG figures)
tests/                 Offline pytest suite (fixtures are synthetic)
carousel.toml          User settings (brand, writing limits, PubMed filters)
CLAUDE.md              This file
```

## Session bootstrap

`.claude/hooks/session-start.sh` runs on every Claude Code on the web session
before the session begins. It detects a dependency manifest (`package.json`,
`pyproject.toml`, `uv.lock`, `requirements.txt`, `Cargo.toml`, `go.mod`,
`Gemfile`) and installs from it. With no manifest present it prints a notice
and exits 0.

It exits immediately outside a remote session (`CLAUDE_CODE_REMOTE != true`),
so it never touches a local dev environment.

To test it by hand:

```bash
CLAUDE_CODE_REMOTE=true ./.claude/hooks/session-start.sh
```

The hook is synchronous: the session waits for it. That guarantees
dependencies exist before any test or lint command runs, at the cost of slower
session startup. To trade that guarantee for speed, make it async by adding
`echo '{"async": true, "asyncTimeout": 300000}'` as the first statement after
`set -euo pipefail`.

Adding a new language to the project means adding its install branch to the
hook — one `if [ -f <manifest> ]` block alongside the existing ones.

## Commands

```
Install: pip install -e '.[dev,gemini]' && playwright install chromium
Test:    python3 -m pytest -q
Demo:    carousel sample [--theme noir]          (no API key needed)
         carousel freeform examples/dota-mekanik/carousel.json
Lint:    (none yet)
```

In Claude Code on the web, Chromium lives at `/opt/pw-browsers/chromium`; set
`CAROUSEL_CHROMIUM=/opt/pw-browsers/chromium` so the render test runs instead of
skipping. NCBI E-utilities works there only if the environment allows
`eutils.ncbi.nlm.nih.gov`; otherwise use the PubMed connector (README, "Daily
shortlist"). The YouTube Data API and the Gemini API are blocked by the web
sandbox proxy, so those calls can only be tested against fixtures and stub
clients there.

## Conventions

- Work on a feature branch; do not commit directly to the default branch.
- Keep `.claude/settings.json` in version control — it is shared configuration.
  Personal tweaks belong in `.claude/settings.local.json`, which is gitignored.
- Secrets stay out of the repo. `.env` files and key material are denied to
  Claude by `permissions.deny` in `.claude/settings.json` and ignored by git;
  a deny rule is a guardrail, not a reason to put a secret in the tree.
