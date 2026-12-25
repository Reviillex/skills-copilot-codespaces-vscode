"""Command line: discover or scout -> draft (+check +review) -> edit JSON by hand -> check -> render -> approve -> publish.\n\nfreeform renders hand-written carousels (no paper) with the same themes."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.error
from importlib import resources
from pathlib import Path

from .checks import check_carousel, check_freeform, has_errors
from .config import Config, load_config
from .gate import gate_issues, stamp
from .pubmed import DESIGN_RANK, Paper, fetch_paper, fetch_papers, find_recent, search
from .schema import Carousel, FreeformCarousel, Review


def _load(folder: Path) -> tuple[Paper, Carousel]:
    paper = Paper.load(folder / "paper.json")
    carousel = Carousel.model_validate_json((folder / "carousel.json").read_text(encoding="utf-8"))
    return paper, carousel


def _run_checks(folder: Path, cfg: Config) -> bool:
    """Print and save deterministic check results; return True if there are no errors."""
    paper, carousel = _load(folder)
    issues = check_carousel(carousel, paper, cfg.writing)
    lines = [str(i) for i in issues] or ["No issues."]
    (folder / "check.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return not has_errors(issues)


def _warn_if_no_credentials() -> None:
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        print("Note: ANTHROPIC_API_KEY is not set; the call only works if you are logged in with `ant auth login`.")


def _append_usage(folder: Path, step: str, record: dict) -> None:
    path = folder / "usage.json"
    log = json.loads(path.read_text()) if path.exists() else []
    log.append({"step": step, "at": dt.datetime.now().isoformat(timespec="seconds"), **record})
    path.write_text(json.dumps(log, indent=2), encoding="utf-8")


def _review_markdown(review: Review, carousel: Carousel) -> str:
    out = [f"# Review: {review.overall}", "", review.summary, ""]
    for r in review.slides:
        if r.verdict == "supported":
            continue
        headline = carousel.slides[r.slide - 1].headline if 0 < r.slide <= len(carousel.slides) else "?"
        out += [f"## Slide {r.slide}: {r.verdict}", f"- Current: {headline}", f"- Problem: {r.problem}",
                f"- Suggested: {r.suggested_fix}", ""]
    if review.caption_problems:
        out += ["## Caption"] + [f"- {p}" for p in review.caption_problems] + [""]
    if review.omitted_points:
        out += ["## Omitted from the carousel"] + [f"- {p}" for p in review.omitted_points] + [""]
    return "\n".join(out)


# --------------------------------------------------------------------------- commands


def cmd_discover(args: argparse.Namespace, cfg: Config) -> int:
    if args.days:
        cfg.pubmed.days = args.days
    if getattr(args, "query", ""):
        cfg.pubmed.query = args.query
    try:
        pmids = search(cfg.pubmed)
        papers = sorted(fetch_papers(pmids, cfg.pubmed), key=lambda p: DESIGN_RANK.get(p.design, 99))
    except urllib.error.URLError as e:
        print(f"PubMed request failed: {e.reason}")
        return 1
    for p in papers:
        if p.integrity_problem:
            print(f"Left out PMID {p.pmid} ({p.integrity_problem}): {p.title[:90]}")
    papers = [p for p in papers if not p.integrity_problem]
    if not papers:
        print(f"No candidates in the last {cfg.pubmed.days} days. Try --days 14 or widen topics in carousel.toml.")
        return 0
    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    out = cfg.output_dir / f"candidates-{dt.date.today():%Y%m%d}.json"
    out.write_text(
        json.dumps([{"pmid": p.pmid, "design": p.design, "journal": p.journal, "title": p.title,
                     "open_access": bool(p.pmcid)} for p in papers], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"{'PMID':<10} {'design':<18} {'OA':<3} {'journal':<24} title")
    for p in papers:
        print(f"{p.pmid:<10} {p.design:<18} {'yes' if p.pmcid else '-':<3} {p.journal[:24]:<24} {p.title[:90]}")
    print(f"\nSaved to {out}. Next: carousel draft <PMID>")
    return 0


def cmd_scout(args: argparse.Namespace, cfg: Config) -> int:
    """Rank new articles and save the best to output/<date>/articles.json."""
    from . import scout
    from .connector import connector_queries, load_records
    from .history import load_posted, posted_path

    if args.days:
        cfg.pubmed.days = args.days
    if args.query:
        cfg.pubmed.query = args.query
    if args.print_queries:
        since = args.date - dt.timedelta(days=cfg.pubmed.days)
        print(json.dumps({"date_from": f"{since:%Y/%m/%d}", "date_to": f"{args.date:%Y/%m/%d}", "datetype": "edat",
                          "queries": connector_queries(cfg.pubmed)}, indent=2))
        return 0

    history = posted_path(cfg, args.posted)
    try:
        posted = load_posted(history)
        leads = scout.load_leads(args.web) if args.web else []
        judgments = scout.load_judgments(args.judgments) if args.judgments else {}
        skipped: list[scout.Skipped] = []
        if args.records:
            papers = load_records(args.records)
            if args.pmids:
                wanted = [p.strip() for p in args.pmids.split(",") if p.strip()]
                found = {p.pmid for p in papers}
                skipped += [scout.Skipped(pmid=p, reason="no PubMed record supplied") for p in wanted if p not in found]
                papers = [p for p in papers if p.pmid in wanted or any(lead.matches(p) for lead in leads)]
            source = "PubMed connector"
        else:
            pmids = args.pmids.split(",") if args.pmids else search(cfg.pubmed)
            for lead in leads:
                pmids += find_recent(lead.pubmed_term(), cfg.pubmed)
            papers = fetch_papers(list(dict.fromkeys(p.strip() for p in pmids if p.strip())), cfg.pubmed)
            source = "PubMed E-utilities"
    except urllib.error.URLError as e:
        print(f"PubMed request failed: {e.reason}\nWithout API access, pass PubMed connector output with --records.")
        return 1
    except (OSError, ValueError) as e:
        print(f"Could not read the scout inputs: {e}")
        return 1

    if not history.exists():
        print(f"Note: no posting history at {history}, so nothing is skipped as already posted.")
    result = scout.rank(papers, cfg, args.date, source, posted, leads, judgments, skipped)
    folder = cfg.output_dir / f"{args.date:%Y-%m-%d}"
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "articles.json"
    out.write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")

    for a in result.articles:
        s = a.scores
        print(f"{a.rank}. {s.total:.2f} (relevance {s.relevance}, evidence {s.evidence}, audience {s.audience}) "
              f"{a.design:<17} PMID {a.pmid}  {a.title[:80]}")
    print(f"\n{result.considered} considered, {len(result.skipped)} skipped. Saved to {out}")
    if not result.articles:
        print("No usable article. Try --days 14 or widen topics in carousel.toml.")
        return 1
    return 0


def cmd_draft(args: argparse.Namespace, cfg: Config) -> int:
    import anthropic

    from .llm import DraftError, draft_carousel, review_carousel, usage_line

    folder = args.out or cfg.output_dir / f"{dt.date.today():%Y-%m-%d}-pmid{args.pmid}"
    if (folder / "carousel.json").exists() and not args.overwrite:
        print(f"{folder}/carousel.json exists (maybe with your edits). Use --overwrite to redraft.")
        return 1
    _warn_if_no_credentials()
    try:
        paper = fetch_paper(args.pmid, cfg.pubmed, with_full_text=not args.abstract_only)
    except (urllib.error.URLError, LookupError) as e:
        print(f"Could not fetch PMID {args.pmid}: {getattr(e, 'reason', e)}")
        return 1
    if paper.integrity_problem:
        print(f"Stopped: PubMed notice on PMID {args.pmid}: {paper.integrity_problem}. Choose another paper.")
        return 1
    folder.mkdir(parents=True, exist_ok=True)
    paper.save(folder / "paper.json")
    scope = "full text" if paper.full_text else "abstract only"
    print(f"Paper: {paper.short_citation} | {paper.design} | {scope}")
    if paper.license:
        print(f"License: {paper.license[:160]}")

    client = anthropic.Anthropic()
    try:
        carousel, usage = draft_carousel(client, cfg, paper)
        (folder / "carousel.json").write_text(carousel.model_dump_json(indent=2), encoding="utf-8")
        _append_usage(folder, "draft", usage)
        print(f"Draft saved. {usage_line(usage)}\n")

        print("Deterministic checks:")
        _run_checks(folder, cfg)

        if not args.no_review:
            stamp(folder)
            review, usage = review_carousel(client, cfg, paper, carousel)
            (folder / "review.json").write_text(review.model_dump_json(indent=2), encoding="utf-8")
            (folder / "review.md").write_text(_review_markdown(review, carousel), encoding="utf-8")
            _append_usage(folder, "review", usage)
            print(f"\nReview: {review.overall}. {review.summary}\n({usage_line(usage)})")
    except DraftError as e:
        print(f"Stopped: {e}")
        return 1
    except anthropic.AuthenticationError:
        print("Anthropic API key missing or invalid. Set ANTHROPIC_API_KEY.")
        return 1

    print(f"\nNext: edit {folder}/carousel.json, then `carousel check {folder}`, `carousel review {folder}` and `carousel render {folder}`.")
    return 0


def cmd_import_source(args: argparse.Namespace, cfg: Config) -> int:
    """Write paper.json without drafting: from PubMed's API, or from saved connector results."""
    from .connector import load_records
    from .source import saved_full_text

    if (args.out / "carousel.json").exists() and not args.overwrite:
        print(f"{args.out}/carousel.json exists (maybe with your edits). Use --overwrite to replace its source.")
        return 1
    try:
        if args.records:
            paper = next((p for p in load_records(args.records) if p.pmid == args.pmid), None)
            if paper is None:
                raise LookupError("not in the saved metadata")
            if args.full_text and not args.abstract_only:
                paper.full_text = saved_full_text(args.pmid, args.full_text)
                if not paper.full_text:
                    raise LookupError("not in the saved full text; pass --abstract-only to continue without it")
        else:
            paper = fetch_paper(args.pmid, cfg.pubmed, with_full_text=not args.abstract_only)
    except (OSError, ValueError, LookupError) as e:  # URLError is an OSError
        print(f"Could not import PMID {args.pmid}: {getattr(e, 'reason', e)}")
        if not args.records:
            print("Without API access, pass PubMed connector output with --records and --full-text.")
        return 1
    if not (paper.abstract or paper.full_text):
        print(f"PMID {args.pmid} has neither abstract nor full text; there is nothing to check claims against.")
        return 1
    if paper.integrity_problem:
        print(f"PMID {args.pmid} has a PubMed notice: {paper.integrity_problem}. Not imported; choose another paper.")
        return 1
    args.out.mkdir(parents=True, exist_ok=True)
    paper.save(args.out / "paper.json")
    scope = "full text" if paper.full_text else "abstract only"
    print(f"Paper: {paper.short_citation} | {paper.design} | {scope}\nSaved {args.out / 'paper.json'}")
    return 0


def cmd_prompt(args: argparse.Namespace, cfg: Config) -> int:
    """Print the exact request `draft` or `review` would send, for an agent to answer without an API key."""
    from .llm import draft_request, review_request

    if args.step == "draft":
        system, user = draft_request(cfg, Paper.load(args.folder / "paper.json"))
        target, schema = "carousel.json", Carousel.model_json_schema()
    else:
        paper, carousel = _load(args.folder)
        system, user = review_request(paper, carousel)
        target, schema = "review.json", Review.model_json_schema()
        stamp(args.folder)
    print(f"{system}\n\n{user}\n\n<output_schema file=\"{target}\">\n"
          f"{json.dumps(schema, ensure_ascii=False)}\n</output_schema>")
    return 0


def _run_gate(folder: Path) -> bool:
    issues = gate_issues(folder)
    print("\n".join(str(i) for i in issues) or "Fact-check gate passed: every slide and the caption are supported.")
    return not issues


def cmd_gate(args: argparse.Namespace, cfg: Config) -> int:
    ok = _run_checks(args.folder, cfg)
    return 0 if _run_gate(args.folder) and ok else 1


def cmd_check(args: argparse.Namespace, cfg: Config) -> int:
    return 0 if _run_checks(args.folder, cfg) else 1


def cmd_review(args: argparse.Namespace, cfg: Config) -> int:
    import anthropic

    from .llm import review_carousel, usage_line

    _warn_if_no_credentials()
    paper, carousel = _load(args.folder)
    stamp(args.folder)
    review, usage = review_carousel(anthropic.Anthropic(), cfg, paper, carousel)
    (args.folder / "review.json").write_text(review.model_dump_json(indent=2), encoding="utf-8")
    (args.folder / "review.md").write_text(_review_markdown(review, carousel), encoding="utf-8")
    _append_usage(args.folder, "review", usage)
    print(f"Review: {review.overall}. {review.summary}\nDetails: {args.folder / 'review.md'} ({usage_line(usage)})")
    return 0


def cmd_render(args: argparse.Namespace, cfg: Config) -> int:
    from .render import render

    if not _run_checks(args.folder, cfg) and not args.force:
        print("\nRendering blocked by errors above. Fix carousel.json or pass --force.")
        return 1
    if not _run_gate(args.folder):
        print(f"\nRendering blocked by the fact-check above. --force does not skip it. Next: carousel review {args.folder}")
        return 1
    paper, carousel = _load(args.folder)
    paths = render(carousel, paper, cfg, args.folder / "slides", theme=args.theme, fmt=args.format)
    print(f"\n{len(paths)} slides + caption.txt in {args.folder / 'slides'}")
    return 0


def cmd_freeform(args: argparse.Namespace, cfg: Config) -> int:
    """Render a hand-written carousel (opinion or hobby series): style checks only, never blocking."""
    from .render import render_freeform

    spec = FreeformCarousel.model_validate_json(args.spec.read_text(encoding="utf-8"))
    issues = check_freeform(spec, cfg.writing)
    print("\n".join(str(i) for i in issues) or "No issues.")
    out = args.out or cfg.output_dir / args.spec.parent.name
    paths = render_freeform(spec, args.spec.parent, cfg, out, theme=args.theme, fmt=args.format)
    print(f"\n{len(paths)} slides rendered to {out}")
    return 0


def cmd_sample(args: argparse.Namespace, cfg: Config) -> int:
    """Render the bundled fictional example: no API key or network needed (except web font)."""
    from .render import render

    sample = resources.files("carousel").joinpath("sample")
    paper = Paper(**json.loads(sample.joinpath("paper.json").read_text(encoding="utf-8")))
    carousel = Carousel.model_validate_json(sample.joinpath("carousel.json").read_text(encoding="utf-8"))
    out = cfg.output_dir / "sample"
    paths = render(carousel, paper, cfg, out, sample=True, theme=args.theme)
    print(f"{len(paths)} slides rendered to {out}")
    return 0


# --------------------------------------------------------------------------- YouTube + Gemini


def _slug(text: str) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", text.lower()))[:40] or "query"


def cmd_yt_scan(args: argparse.Namespace, cfg: Config) -> int:
    """YouTube numbers + comments, Gemini video briefs, Claude demand report."""
    import anthropic

    from . import gemini, youtube as yt
    from .insights import analyze_demand, check_report, report_markdown
    from .llm import DraftError, usage_line

    y = cfg.youtube
    y.days = args.days or y.days
    y.max_videos = args.videos or y.max_videos
    summaries = y.summaries if args.summaries is None else args.summaries
    now = dt.datetime.now(dt.timezone.utc)
    folder = args.out or cfg.output_dir / "yt" / f"{now:%Y-%m-%d}-{_slug(args.query)}"

    try:
        videos = yt.rank_by_momentum(yt.video_details(yt.search_video_ids(args.query, y, now)), now)
        comments = [c for v in videos for c in yt.top_comments(v.id, y.comments_per_video)]
    except (yt.YouTubeError, urllib.error.URLError) as e:
        print(f"YouTube request failed: {getattr(e, 'reason', e)}")
        return 1
    if not videos:
        print(f"No videos for '{args.query}' in the last {y.days} days.")
        return 0
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "videos.json").write_text(yt.to_json(videos), encoding="utf-8")
    (folder / "comments.json").write_text(yt.to_json(comments), encoding="utf-8")
    print(f"{len(videos)} videos, {len(comments)} comments (author names dropped).")

    briefs: dict[str, dict] = {}
    if summaries > 0:
        try:
            gclient = gemini.client()
            for v in videos[:summaries]:
                try:
                    briefs[v.id] = gemini.summarize_video(gclient, cfg.gemini.video_model, v.url).model_dump()
                    print(f"Gemini watched: {v.title[:70]}")
                except Exception as e:  # one failed video (private, too long, quota) must not stop the scan
                    print(f"Gemini skipped {v.id}: {e}")
        except gemini.GeminiError as e:
            print(f"Gemini unavailable, continuing without video briefs: {e}")
        (folder / "briefs.json").write_text(json.dumps(briefs, ensure_ascii=False, indent=2), encoding="utf-8")

    _warn_if_no_credentials()
    try:
        report, usage = analyze_demand(anthropic.Anthropic(), cfg, args.query, videos, comments, briefs, now)
    except DraftError as e:
        print(f"Stopped: {e}")
        return 1
    issues = check_report(report, comments, {v.id for v in videos})
    (folder / "report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    (folder / "report.md").write_text(report_markdown(args.query, report, issues, videos, now), encoding="utf-8")
    _append_usage(folder, "demand", usage)

    print(f"\n{report.summary}\n")
    for i in issues:
        print(i)
    for n, idea in enumerate(report.ideas, start=1):
        print(f"{n}. [{idea.track}] {idea.title}")
    print(f"\nReport: {folder / 'report.md'} ({usage_line(usage)})\nNext: carousel yt-idea {folder} <number>")
    return 0


def cmd_yt_idea(args: argparse.Namespace, cfg: Config) -> int:
    """Health idea -> PubMed discover with its query. Freeform idea -> Claude draft -> noir render."""
    from .schema import DemandReport

    report = DemandReport.model_validate_json((args.folder / "report.json").read_text(encoding="utf-8"))
    if not 1 <= args.number <= len(report.ideas):
        print(f"Idea number must be 1 to {len(report.ideas)}.")
        return 1
    idea = report.ideas[args.number - 1]

    if idea.track == "health":
        print(f"Health idea: {idea.title}\nSearching PubMed (last {args.days} days): {idea.pubmed_query}\n")
        return cmd_discover(argparse.Namespace(days=args.days, query=idea.pubmed_query), cfg)

    import anthropic

    from .insights import draft_freeform
    from .llm import DraftError, usage_line
    from .render import render_freeform

    _warn_if_no_credentials()
    try:
        draft, usage = draft_freeform(anthropic.Anthropic(), cfg, idea, report)
    except DraftError as e:
        print(f"Stopped: {e}")
        return 1
    folder = args.folder / f"idea-{args.number}"
    folder.mkdir(parents=True, exist_ok=True)
    spec = draft.to_carousel(theme=args.theme)
    (folder / "carousel.json").write_text(spec.model_dump_json(indent=2), encoding="utf-8")
    _append_usage(folder, "freeform-draft", usage)
    print(f"Draft: {folder / 'carousel.json'} ({usage_line(usage)})")
    print("\n".join(str(i) for i in check_freeform(spec, cfg.writing)) or "No issues.")
    if not args.no_render:
        paths = render_freeform(spec, folder, cfg, folder / "slides")
        print(f"{len(paths)} slides in {folder / 'slides'}")
    print(f"Edit carousel.json, then: carousel freeform {folder / 'carousel.json'}")
    return 0


def cmd_imagine(args: argparse.Namespace, cfg: Config) -> int:
    """Gemini image for a freeform slide figure. Not for clinical or anatomical visuals."""
    from . import gemini

    try:
        path = gemini.generate_image(gemini.client(), cfg.gemini.image_model, args.prompt, args.out, args.aspect)
    except gemini.GeminiError as e:
        print(f"Stopped: {e}")
        return 1
    print(f"Saved {path} (+ {path.with_suffix('.txt').name} with prompt and AI label reminder).")
    print(f'Use it in a freeform slide: "figure": "{path.name}"')
    return 0


def cmd_approve(args: argparse.Namespace, cfg: Config) -> int:
    """Show what would be posted, then record the person's approval of exactly that version."""
    from .publish import PublishError, load_post, write_approval

    try:
        post = load_post(args.folder)
        print(f"{len(post.slides)} slides in {args.folder / 'slides'}\n\n{post.caption}\n\nDigest: {post.digest[:12]}")
        if post.paper and (args.folder / "carousel.json").exists():
            _, carousel = _load(args.folder)
            errors = [i for i in check_carousel(carousel, post.paper, cfg.writing) if i.level == "error"]
            errors += gate_issues(args.folder)
            if errors:
                print("\nWARNING, evidence or fact-check problems:\n" + "\n".join(str(i) for i in errors))
        digest = args.digest
        if not digest:
            if not sys.stdin.isatty():
                print(f"\nNot approved yet. To approve this version: carousel approve {args.folder} --digest {post.digest[:12]}")
                return 1
            if input("\nType 'approve' to approve these slides and this caption: ").strip().lower() != "approve":
                print("Not approved.")
                return 1
            digest = post.digest
        print(f"Approved: {write_approval(post, digest)}. Next: carousel publish {args.folder}")
    except PublishError as e:
        print(f"Stopped: {e}")
        return 1
    return 0


def cmd_publish(args: argparse.Namespace, cfg: Config) -> int:
    from .publish import PublishError, publish

    try:
        print(publish(args.folder, cfg, live=args.live))
    except PublishError as e:
        print(f"Stopped: {e}")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="carousel", description=__doc__)
    parser.add_argument("--config", type=Path, default=None, help="path to carousel.toml")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("discover", help="list recent candidate papers from PubMed")
    p.add_argument("--days", type=int, default=0)
    p.add_argument("--query", default="", help="custom PubMed terms; replaces topics and journals")
    p.set_defaults(func=cmd_discover)

    p = sub.add_parser("scout", help="score new articles and save the best to output/<date>/articles.json")
    p.add_argument("--date", type=dt.date.fromisoformat, default=dt.date.today(), help="YYYY-MM-DD (default: today)")
    p.add_argument("--days", type=int, default=0)
    p.add_argument("--query", default="", help="custom PubMed terms; replaces topics and journals")
    p.add_argument("--print-queries", action="store_true", help="print searches for the PubMed connector and exit")
    p.add_argument("--records", type=Path, nargs="+", help="PubMed connector output (files or folders), not the API")
    p.add_argument("--pmids", default="", help="comma-separated PMIDs to consider")
    p.add_argument("--web", type=Path, help="JSON list of web search leads: url, title, and doi or pmid")
    p.add_argument("--judgments", type=Path, help="JSON list of pmid, relevance, audience, reason")
    p.add_argument("--posted", type=Path, default=None, help="posting history CSV; overrides carousel.toml")
    p.set_defaults(func=cmd_scout)

    p = sub.add_parser("draft", help="fetch a paper and draft, check and review a carousel")
    p.add_argument("pmid")
    p.add_argument("--out", type=Path, default=None)
    p.add_argument("--abstract-only", action="store_true", help="skip PMC full text")
    p.add_argument("--no-review", action="store_true", help="skip the fact-check call")
    p.add_argument("--overwrite", action="store_true")
    p.set_defaults(func=cmd_draft)

    p = sub.add_parser("import-source", help="write paper.json only (PubMed API or saved connector results)")
    p.add_argument("pmid")
    p.add_argument("--out", type=Path, required=True, help="draft folder")
    p.add_argument("--records", type=Path, nargs="+", help="saved get_article_metadata output, not the API")
    p.add_argument("--full-text", type=Path, nargs="+", help="saved get_full_text_article output")
    p.add_argument("--abstract-only", action="store_true")
    p.add_argument("--overwrite", action="store_true")
    p.set_defaults(func=cmd_import_source)

    p = sub.add_parser("prompt", help="print the draft or review request for an agent to answer (no API key)")
    p.add_argument("step", choices=["draft", "review"])
    p.add_argument("folder", type=Path)
    p.set_defaults(func=cmd_prompt)

    p = sub.add_parser("gate", help="fail unless checks pass and every slide has a current, supported fact-check")
    p.add_argument("folder", type=Path)
    p.set_defaults(func=cmd_gate)

    p = sub.add_parser("check", help="re-run deterministic checks after editing carousel.json")
    p.add_argument("folder", type=Path)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("review", help="re-run the fact-check call")
    p.add_argument("folder", type=Path)
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("render", help="render slides and caption.txt")
    p.add_argument("folder", type=Path)
    p.add_argument("--force", action="store_true", help="render despite check errors; the fact-check is still required")
    p.add_argument("--theme", default=None, help="override [brand] theme, e.g. clinical or noir")
    p.add_argument("--format", choices=["png", "jpeg"], default="png", help="publishing needs jpeg")
    p.set_defaults(func=cmd_render)

    p = sub.add_parser("approve", help="show the final slides and caption and record your approval of them")
    p.add_argument("folder", type=Path)
    p.add_argument("--digest", default="", help="approve without a prompt: the digest shown for the version you reviewed")
    p.set_defaults(func=cmd_approve)

    p = sub.add_parser("publish", help="post an approved folder to Instagram (dry run unless --live)")
    p.add_argument("folder", type=Path)
    p.add_argument("--live", action="store_true", help="really post to Instagram")
    p.set_defaults(func=cmd_publish)

    p = sub.add_parser("freeform", help="render a hand-written carousel spec (no paper, no evidence checks)")
    p.add_argument("spec", type=Path, help="carousel.json in the FreeformCarousel shape")
    p.add_argument("--out", type=Path, default=None)
    p.add_argument("--theme", default=None, help="override the spec's theme")
    p.add_argument("--format", choices=["png", "jpeg"], default="png", help="publishing needs jpeg")
    p.set_defaults(func=cmd_freeform)

    p = sub.add_parser("yt-scan", help="YouTube demand report: numbers, comments, Gemini briefs, Claude analysis")
    p.add_argument("query")
    p.add_argument("--days", type=int, default=0)
    p.add_argument("--videos", type=int, default=0)
    p.add_argument("--summaries", type=int, default=None, help="videos Gemini watches (0 = skip Gemini)")
    p.add_argument("--out", type=Path, default=None)
    p.set_defaults(func=cmd_yt_scan)

    p = sub.add_parser("yt-idea", help="turn an idea from a yt-scan report into a PubMed search or a freeform draft")
    p.add_argument("folder", type=Path)
    p.add_argument("number", type=int)
    p.add_argument("--days", type=int, default=365, help="PubMed window for health ideas")
    p.add_argument("--theme", default="noir")
    p.add_argument("--no-render", action="store_true")
    p.set_defaults(func=cmd_yt_idea)

    p = sub.add_parser("imagine", help="generate an image with Gemini for a freeform slide figure")
    p.add_argument("prompt")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--aspect", default="16:9", help="1:1, 3:4, 4:3, 16:9, 21:9 ...")
    p.set_defaults(func=cmd_imagine)

    p = sub.add_parser("sample", help="render the bundled fictional example")
    p.add_argument("--theme", default=None)
    p.set_defaults(func=cmd_sample)

    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    return args.func(args, cfg)


if __name__ == "__main__":
    sys.exit(main())
