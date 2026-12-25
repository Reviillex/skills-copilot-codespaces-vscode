"""Deterministic checks: free, instant, and run again after every manual edit.

Errors block rendering; warnings are for the reviewing doctor to judge.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .config import WritingConfig
from .pubmed import Paper
from .schema import Carousel, FreeformCarousel

NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
HIGHLIGHT_RE = re.compile(r"\*\*(.+?)\*\*")

# Causal wording that an observational design cannot support.
CAUSAL_WORDS = ["menyebabkan", "penyebab", "mencegah", "menyembuhkan", "membuktikan", "terbukti"]
# Pronoun families: mixing families inside one carousel reads as two authors.
SECOND_PERSON = {"kamu": "kamu", "anda": "Anda", "lo": "lo", "lu": "lo", "elo": "lo", "elu": "lo", "loe": "lo"}
FIRST_PERSON = {"aku": "aku", "gue": "gue", "gua": "gue", "gw": "gue", "saya": "saya"}
# Overclaiming wording that no single study supports.
ABSOLUTE_WORDS = ["pasti", "selalu", "dijamin", "100% aman", "obat ajaib", "menyembuhkan", "sembuh total"]
# Quantities without digits, which the number check cannot trace to the source.
WORDED_QUANTITY_RE = re.compile(
    r"\b(?:(?:dua|tiga|empat|lima|enam|tujuh|delapan|sembilan|sepuluh|berkali|\d+)[- ]?(?:kali|x) lipat"
    r"|separuh|setengah|sepertiga|seperempat|(?:dua|tiga) per (?:tiga|empat)|mayoritas)\b"
)
MEDICATION_RE = re.compile(
    r"(?<!jangan )\b(?:hentikan|berhenti (?:minum|makan)|stop|ganti|kurangi|tambah|mulai minum) (?:\w+ )?(?:obat|dosis|insulin)\b"
)
TIME_UNITS = {"detik": "second", "menit": "minute", "jam": "hour", "hari": "day", "minggu": "week",
              "bulan": "month", "tahun": "year"}
UNIT_NUMBER_RE = re.compile(r"(\d+(?:[.,]\d+)*)\s+(" + "|".join(TIME_UNITS) + r")\b")
SOURCE_UNIT_RE = re.compile(
    r"(\d+(?:[.,]\d+)*)(?:\s*(?:-|to|and|or)\s*(\d+(?:[.,]\d+)*))?[\s-]*(second|minute|min|hour|h|day|week|month|year)s?\b"
)
UNIT_ALIASES = {"min": "minute", "h": "hour"}
CI_LEVEL_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*%\s*(?:ci|cri|ui|(?:confidence|credible|uncertainty|prediction) interval)", re.I)
CI_WORDS_RE = re.compile(r"\b(?:ci|ik|interval|kepercayaan|keyakinan)\b")
# Direction of effect. Only a one-sided slide against one-sided quotes is flagged.
UP_ID = re.compile(r"\b(?:meningkat\w*|naik|bertambah|lebih (?:tinggi|lama|lambat|besar|banyak|panjang))\b")
DOWN_ID = re.compile(r"\b(?:menurun\w*|turun|berkurang|mengurangi|lebih (?:rendah|singkat|cepat|kecil|sedikit|pendek))\b")
UP_EN = re.compile(r"\b(?:higher|increas\w+|longer|greater|more|rose)\b")
DOWN_EN = re.compile(r"\b(?:lower\w*|reduc\w+|decreas\w+|shorter|fewer|less|smaller|declin\w+)\b")
MIN_QUOTE_WORDS = 3
ENGLISH_NUMBERS = {w: i for i, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen"
    " seventeen eighteen nineteen".split(), start=1)}
ENGLISH_TENS = {w: i * 10 for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), start=2)}
ENGLISH_NUMBER_RE = re.compile(
    rf"\b(?:({'|'.join(ENGLISH_TENS)})(?:[- ]({'|'.join(list(ENGLISH_NUMBERS)[:9])}))?|({'|'.join(ENGLISH_NUMBERS)}))\b")


@dataclass
class Issue:
    level: str  # "error" | "warning"
    where: str
    message: str

    def __str__(self) -> str:
        return f"[{self.level.upper()}] {self.where}: {self.message}"


# --------------------------------------------------------------------------- helpers


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    for ch in "‐‑‒–—−":
        text = text.replace(ch, "-")
    text = text.replace("‘", "'").replace("’", "'").replace("“", '"').replace("”", '"')
    return " ".join(text.split())


def quote_in_source(quote: str, source: str) -> bool:
    """True if every ellipsis-separated fragment of ``quote`` occurs verbatim in ``source``."""
    fragments = [f.strip(" .,;:") for f in re.split(r"\.\.\.|…", normalize(quote))]
    fragments = [f for f in fragments if f]
    return bool(fragments) and all(f in source for f in fragments)


def _dec(s: str) -> Decimal | None:
    try:
        return Decimal(s).normalize()
    except InvalidOperation:
        return None


def number_values(token: str) -> set[Decimal]:
    """All plausible values of a numeric token under Indonesian and English conventions.

    Indonesian writes 5.320 (thousands) and 0,75 (decimal); English sources write
    5,320 and 0.75. "5.320" is therefore read as both 5320 and 5.32.
    """
    values: set[Decimal] = set()
    has_dot, has_comma = "." in token, "," in token
    if not has_dot and not has_comma:
        values.add(_dec(token))
    elif has_dot and has_comma:
        last = max(token.rfind("."), token.rfind(","))
        integer = re.sub(r"[.,]", "", token[:last])
        values.add(_dec(f"{integer}.{token[last + 1:]}"))
    else:
        sep = "." if has_dot else ","
        groups = token.split(sep)
        if len(groups) == 2:
            values.add(_dec(f"{groups[0]}.{groups[1]}"))  # decimal reading
        if all(len(g) == 3 for g in groups[1:]):
            values.add(_dec("".join(groups)))  # thousands reading
    return {v for v in values if v is not None}


def numbers_in(text: str) -> list[str]:
    return NUMBER_RE.findall(text)


def source_number_values(text: str) -> set[Decimal]:
    """Values in English source text, including JAMA's "49 331" and The Lancet's "0\u00b72".

    The spaced form is read both ways (49331, and 49 and 331) because a table row
    can put two separate numbers next to each other.
    """
    text = unicodedata.normalize("NFKC", text).replace("\u00b7", ".")
    values: set[Decimal] = set()
    for tok in numbers_in(text):
        values |= number_values(tok)
    for tok in re.findall(r"(?<![\d.,])\d{1,3}(?: \d{3})+(?!\d)", text):
        values.add(_dec(tok.replace(" ", "")))
    return values


def word_count(text: str) -> int:
    return len(HIGHLIGHT_RE.sub(r"\1", text).split())


def english_number_values(text: str) -> set[Decimal]:
    """Numbers under 100 that the source spells out, e.g. "Twenty-four trials"."""
    return {Decimal(ENGLISH_NUMBERS[single] if single else ENGLISH_TENS[tens] + ENGLISH_NUMBERS.get(unit, 0))
            for tens, unit, single in ENGLISH_NUMBER_RE.findall(text.lower())}


def _source_units(text: str) -> dict[Decimal, set[str]]:
    """Time units that follow each number in English text; "8 to 12 weeks" gives weeks to both."""
    units: dict[Decimal, set[str]] = {}
    for first, second, unit in SOURCE_UNIT_RE.findall(normalize(text)):
        for tok in (first, second):
            for value in number_values(tok) if tok else ():
                units.setdefault(value, set()).add(UNIT_ALIASES.get(unit, unit))
    return units


def meaning_issues(where: str, text: str, quotes: str, source: str) -> list[Issue]:
    """Catch common ways a slide can reuse real numbers and quotes but say something else.

    These rules cannot understand a sentence. The fact-check review is the real
    guard; this only stops the plain cases early.
    """
    issues: list[Issue] = []
    text = normalize(HIGHLIGHT_RE.sub(r"\1", text))

    # An error against the slide's own quotes; elsewhere the same number may be used
    # for something else ("aged 30 or over", "30 minutes"), so only a warning.
    quoted, anywhere = _source_units(quotes), _source_units(source)
    for tok, unit in UNIT_NUMBER_RE.findall(text):
        for level, origin, units in (("error", "slide's quotes give", quoted), ("warning", "source gives", anywhere)):
            found = set().union(*(units.get(v, set()) for v in number_values(tok)))
            if found:
                if TIME_UNITS[unit] not in found:
                    issues.append(Issue(level, where, f"'{tok} {unit}' but the {origin} {tok} in {', '.join(sorted(found))}s"))
                break

    without_ci = CI_LEVEL_RE.sub(" ", source)
    ci_levels = set().union(*(number_values(t) for t in CI_LEVEL_RE.findall(source)))
    elsewhere = set().union(*(number_values(t) for t in numbers_in(without_ci)))
    if not CI_WORDS_RE.search(text):
        for tok in re.findall(r"(\d+(?:[.,]\d+)*)\s*(?:%|persen)", text):
            vals = number_values(tok)
            if vals & ci_levels and not vals & elsewhere:
                issues.append(Issue("error", where, f"{tok}% is only a confidence level in the source, not a result"))

    quotes = normalize(quotes)
    up, down = bool(UP_ID.search(text)), bool(DOWN_ID.search(text))
    q_up, q_down = bool(UP_EN.search(quotes)), bool(DOWN_EN.search(quotes))
    if up != down and q_up != q_down and up != q_up:
        issues.append(Issue("warning", where, "the slide and its quotes seem to point in opposite directions"))

    for m in WORDED_QUANTITY_RE.finditer(text):
        issues.append(Issue("warning", where, f"'{m.group()}' cannot be matched to a number in the source"))
    for m in MEDICATION_RE.finditer(text):
        issues.append(Issue("warning", where, f"medication advice: '{m.group()}'"))
    return issues


# --------------------------------------------------------------------------- checks


def voice_issues(texts: list[tuple[str, str]], expected_second: str | None = None) -> list[Issue]:
    """Warn when a carousel mixes pronoun families (kamu / lo / Anda; aku / gue / saya).

    ``texts`` is [(where, text)]. With ``expected_second`` set, any other
    second-person family is flagged even if it is the only one used.
    """
    issues: list[Issue] = []
    for families, label in ((SECOND_PERSON, "second-person"), (FIRST_PERSON, "first-person")):
        found: dict[str, list[str]] = {}
        pattern = re.compile(r"\b(" + "|".join(families) + r")\b")
        for where, text in texts:
            for word in pattern.findall(normalize(text)):
                found.setdefault(families[word], [])
                if where not in found[families[word]]:
                    found[families[word]].append(where)
        expected = expected_second if label == "second-person" else None
        if expected:
            for family, wheres in found.items():
                if family.lower() != expected.lower():
                    issues.append(Issue("warning", ", ".join(wheres),
                                        f"uses '{family}' but sapaan is '{expected}'"))
        elif len(found) > 1:
            detail = "; ".join(f"'{f}' in {', '.join(w)}" for f, w in found.items())
            issues.append(Issue("warning", "voice", f"mixed {label} pronouns: {detail}"))
    return issues


def check_freeform(spec: FreeformCarousel, writing: WritingConfig) -> list[Issue]:
    """Style checks for hand-written carousels. No evidence rules: these are opinion posts."""
    issues: list[Issue] = []
    slides = spec.slides
    if slides and slides[0].kind != "cover":
        issues.append(Issue("warning", "slide 1", "first slide is not a cover"))
    if slides and slides[-1].kind != "cta":
        issues.append(Issue("warning", f"slide {len(slides)}", "last slide is not a call to action"))
    texts: list[tuple[str, str]] = []
    for i, s in enumerate(slides, start=1):
        where = f"slide {i}"
        hw = word_count(s.headline)
        tw = word_count(" ".join([s.lead, s.body, s.callout]))
        if hw > writing.max_headline_words:
            issues.append(Issue("warning", where, f"headline has {hw} words (max {writing.max_headline_words})"))
        if tw > writing.max_body_words:
            issues.append(Issue("warning", where, f"text has {tw} words (max {writing.max_body_words})"))
        texts.append((where, " ".join([s.kicker, s.headline, s.lead, s.body, s.callout, s.question, s.note])))
    issues += voice_issues(texts + [("caption", spec.caption)])
    return issues


def check_carousel(carousel: Carousel, paper: Paper, writing: WritingConfig) -> list[Issue]:
    issues: list[Issue] = []
    source = normalize(paper.source_text())
    source_values = source_number_values(paper.source_text()) | number_values(paper.year)

    slides = carousel.slides
    n = len(slides)
    if not writing.min_slides <= n <= writing.max_slides:
        issues.append(
            Issue("error", "carousel", f"{n} content slides; expected {writing.min_slides} to {writing.max_slides}")
        )
    if slides and slides[0].role != "hook":
        issues.append(Issue("error", "slide 1", "first slide must be the hook"))
    if slides and slides[-1].role != "takeaway":
        issues.append(Issue("error", f"slide {n}", "last content slide must be the takeaway"))
    if not any(s.role == "caveat" for s in slides):
        issues.append(Issue("error", "carousel", "no caveat slide; every carousel states the study's limits"))
    if "retracted publication" in {t.lower() for t in paper.pub_types}:
        issues.append(Issue("error", "source", "PubMed lists this paper as retracted"))

    source_values |= english_number_values(paper.source_text())
    label = f"{carousel.evidence_label} {carousel.topic_tag}"
    for tok in numbers_in(label):
        if not number_values(tok) & source_values:
            issues.append(Issue("error", "cover label", f"number {tok} does not appear anywhere in the source"))
    issues += meaning_issues("cover label", label, "", paper.source_text())

    for i, s in enumerate(slides, start=1):
        where = f"slide {i} ({s.role})"
        hw, bw = word_count(s.headline), word_count(s.body)
        if hw > writing.max_headline_words:
            issues.append(Issue("warning", where, f"headline has {hw} words (max {writing.max_headline_words})"))
        if bw > writing.max_body_words:
            issues.append(Issue("warning", where, f"body has {bw} words (max {writing.max_body_words})"))
        if s.role == "number" and not s.big_number.strip():
            issues.append(Issue("error", where, "number slide without big_number"))

        if not s.evidence:
            issues.append(Issue("error", where, "no supporting quote"))
        for q in s.evidence:
            if not quote_in_source(q.quote, source):
                issues.append(Issue("error", where, f"quote not found verbatim in source: \"{q.quote[:90]}\""))
            elif word_count(q.quote) < MIN_QUOTE_WORDS:
                issues.append(Issue("error", where, f"quote too short to support a claim: \"{q.quote}\""))

        slide_values: set[Decimal] = set()
        for q in s.evidence:
            slide_values |= source_number_values(q.quote)
        for tok in numbers_in(" ".join([s.headline, s.body, s.big_number])):
            vals = number_values(tok)
            if vals & slide_values:
                continue
            if vals & source_values:
                issues.append(Issue("warning", where, f"number {tok} is in the source but not in this slide's quotes"))
            else:
                issues.append(Issue("error", where, f"number {tok} does not appear anywhere in the source"))

        issues += meaning_issues(where, f"{s.big_number} {s.headline} {s.body}",
                                 " ".join(q.quote for q in s.evidence), paper.source_text())

        text = normalize(f"{s.headline} {s.body}")
        if paper.needs_association_wording:
            for w in CAUSAL_WORDS:
                if re.search(rf"(?<!tidak )(?<!belum )\b{w}\b", text):  # "belum terbukti" is the cautious form
                    issues.append(Issue("warning", where, f"causal word '{w}', but this design cannot show causation"))
        for w in ABSOLUTE_WORDS:
            if re.search(rf"\b{re.escape(w)}\b", text):
                issues.append(Issue("warning", where, f"overclaiming word '{w}'"))

    texts = [(f"slide {i}", f"{s.headline} {s.body}") for i, s in enumerate(slides, start=1)]
    issues += voice_issues(texts + [("caption", carousel.caption)], expected_second=writing.sapaan)

    for tok in numbers_in(carousel.caption):
        if not number_values(tok) & source_values:
            issues.append(Issue("error", "caption", f"number {tok} does not appear anywhere in the source"))
    issues += meaning_issues("caption", carousel.caption, "", paper.source_text())
    caption_len = len(caption_text(carousel, paper))
    if caption_len > 2200:
        issues.append(Issue("error", "caption", f"{caption_len} characters; Instagram allows 2,200"))
    if len(carousel.hashtags) > writing.max_hashtags:
        issues.append(Issue("warning", "hashtags", f"{len(carousel.hashtags)} hashtags (max {writing.max_hashtags})"))

    return issues


def caption_text(carousel: Carousel, paper: Paper) -> str:
    tags = " ".join("#" + t.lstrip("#").replace(" ", "") for t in carousel.hashtags)
    return f"{carousel.caption.strip()}\n\nSumber: {paper.full_citation}\n\n{tags}".strip()


def has_errors(issues: list[Issue]) -> bool:
    return any(i.level == "error" for i in issues)
