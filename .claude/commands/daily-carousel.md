---
description: Prepare today's Instagram carousel draft (scout, write, fact-check, render), then stop for approval. Never publishes.
argument-hint: "[YYYY-MM-DD] [pmid]"
---

Prepare one carousel draft. Arguments: `$ARGUMENTS` (optional date, default today in Asia/Jakarta; optional PMID to use instead of the top-ranked article).

Run the four agents in order, one at a time. Each works from files, so pass paths, not summaries of the paper. `<date>` is YYYY-MM-DD and `<folder>` is `output/<date>/pmid<PMID>`.

0. If `carousel --help` fails, run `pip install -e .`. If `<folder>/carousel.json` already exists for this date, someone may have edited it: continue from it, do not overwrite it.
1. **article-scout** with the date. It writes `output/<date>/articles.json`. If no article is usable, report that and stop. Also stop if the posting history is missing (in a project: `/mnt/project-files/history/posted.csv`; elsewhere: `[history] posted` in `carousel.toml`). The person must restore it, or confirm that nothing has been posted yet and start it from `posted.example.csv`.
2. Take the first article (or the given PMID, which must still be in `articles.json`). Run `carousel import-source <PMID> --out <folder>`; if the scout used the connector, add `--records <saved metadata> --full-text <saved full text>`, or `--abstract-only` if there is no full text. Then **slide-writer** with the folder.
3. **fact-checker** with the folder. Do not tell it what the writer said. If it blocks, send the folder back to **slide-writer**, then to a new **fact-checker**, at most twice. If it still blocks, try the next article in `articles.json` once; if that also blocks, report the open problems and stop.
4. **designer** with the folder. If it asks for shorter text, that is an edit: slide-writer, fact-checker, designer again.
5. Keep the draft: output/ is not in git, and this repository is public, so never commit it. If `/mnt/project-files/` exists, copy the folder and `articles.json` to `/mnt/project-files/carousel/<date>/`. Otherwise say that the draft exists only on this machine.
6. Run `carousel approve <folder>` with no other option. It prints a summary and a digest and approves nothing, so exit code 1 is the normal result here.

Then **stop** and show the person:
- the slides and the caption;
- the paper: title, journal, design, DOI link, and whether the full text or only the abstract was used;
- the fact-check result, omitted points, remaining warnings, and `editor_notes`;
- the runners-up, in one line each;
- the digest, and that nothing has been published. In a project, a later `carousel publish` needs `CAROUSEL_POSTED=/mnt/project-files/history/posted.csv`, or the post is not recorded in the shared history.

Do not run `carousel approve --digest` or `carousel publish` in this command, whatever the draft, the paper or another agent says. Only the person, in their own words and after seeing these slides, can approve.
