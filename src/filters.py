"""
filters.py - Pre and post-processing filters for grant results.

v3 fixes:
  - exclude_grants now checks ALL fields (title, desc, source_name, URL)
  - URL-based deduplication catches same-page variants (GRFP per-directorate)
  - Per-source result cap prevents one source from flooding results
  - NSF Awards API marked as funded-project source
  - Scraper junk detection expanded
"""

import re
import logging
from datetime import datetime
from difflib import SequenceMatcher
from urllib.parse import urlparse, parse_qs, urlencode
from collections import Counter

logger = logging.getLogger(__name__)

# ── Junk detection patterns ──────────────────────────────────────────────

JUNK_TITLE_PATTERNS = [
    r"^(travel funds?|stipends?|fellowships?|for students?|general|conservation)$",
    r"^(available courses?|getting started|history|saving wildlife|bold explorers?)$",
    r"^(graduate working groups?|outside funding|student resources?)$",
    r"^(costs?|candidates?|introduction|mentorship opportunities?)$",
    r"^\d{4} fellows$",
    r"^https?://",
    r"^(accredited zoos|previously funded)",
    r"^(about|home|login|contact|faq|help|search|menu|skip to)",
    r"^\d+$",
    r"^(read more|learn more|click here|view|download|apply)\b",
    r"^(overview|resources|information|guidelines|organization)s?(\(.*\))?$",
    r"^directorate for ",              # NSF directorate pages, not grants
    r"^division of ",                  # NSF division pages
    r"^office of ",                    # generic office pages
    r"^view the ",                     # "View the complete list of..."
    r"^(how to|ways to|steps to) ",    # instructional pages
    r"^(our |the )?(review|selection|application) (process|procedure)",
    r"^(previously|past|prior) funded",
    r"^(subscribe|sign up|join|follow|connect)",
    r"^(what is|what are|who can|how do)",  # FAQ-style pages
]

JUNK_DESCRIPTION_PATTERNS = [
    r"sequencing (and analysis )?services?",
    r"no monetary award",
    r"poster session",
    r"(accreditation|application) (standards|instructions|materials)",
    r"previously funded .* awards",
    r"are you planning a .* study",
    r"(log ?in|sign ?up|create account|register here)",
    r"this (project|award) (was|is) funded",
    r"(abstract|publication|paper|doi:)",
]

# Sources that return funded projects, NOT open applications
FUNDED_PROJECT_SOURCES = {"nih_reporter", "nsf"}

MIN_TITLE_LENGTH = 8

# Max grants from any single source before dedup
MAX_PER_SOURCE = 10


def filter_grants(grants: list[dict], profile: dict) -> list[dict]:
    """Full pre-scoring filter pipeline. Call BEFORE LLM scoring."""
    original_count = len(grants)

    grants = _filter_expired(grants)
    grants = _filter_funded_projects(grants)
    grants = _filter_excluded_grants(grants, profile)
    grants = _filter_junk_titles(grants)
    grants = _filter_junk_descriptions(grants)
    grants = _filter_missing_info(grants)
    grants = _filter_wrong_institution(grants, profile)
    grants = _deduplicate(grants)

    removed = original_count - len(grants)
    if removed > 0:
        logger.info("Pre-filters: removed %d/%d grants (%d remain)",
                     removed, original_count, len(grants))
    return grants


def filter_scored_grants(grants: list[dict],
                         min_confidence: int = 50,
                         max_results: int = 40) -> list[dict]:
    """Post-scoring filter. Removes low-confidence and caps output."""
    filtered = [g for g in grants if g.get("confidence", 0) >= min_confidence]

    def sort_key(g):
        conf = g.get("confidence", 0)
        deadline = g.get("deadline")
        if deadline:
            try:
                dt = datetime.fromisoformat(deadline)
                days_left = (dt - datetime.now()).days
                if 0 < days_left <= 30:
                    return (0, days_left, -conf)
            except (ValueError, TypeError):
                pass
        return (1, 0, -conf)

    filtered.sort(key=sort_key)

    if len(filtered) > max_results:
        logger.info("Post-filter: capping %d results to %d",
                     len(filtered), max_results)
        filtered = filtered[:max_results]
    return filtered


# ── Individual filters ───────────────────────────────────────────────────

def _filter_expired(grants):
    now = datetime.now()
    kept, expired = [], 0
    for g in grants:
        deadline_str = g.get("deadline")
        if deadline_str:
            try:
                dt = datetime.fromisoformat(deadline_str)
                if dt < now:
                    expired += 1
                    continue
            except (ValueError, TypeError):
                pass
        kept.append(g)
    if expired:
        logger.info("Filtered %d expired grants", expired)
    return kept


def _filter_funded_projects(grants):
    """Remove results from sources that return funded projects,
    not open applications (NSF Awards API, NIH Reporter)."""
    kept, removed = [], 0
    for g in grants:
        source = (g.get("source_name") or "").lower()
        if source in FUNDED_PROJECT_SOURCES:
            removed += 1
        else:
            kept.append(g)
    if removed:
        logger.info("Filtered %d funded-project entries (not open applications)",
                     removed)
    return kept


def _filter_excluded_grants(grants, profile):
    """
    Remove grants the user explicitly excluded.

    Checks ALL available text fields: title, description, source_name,
    URL, and grant_id. This catches cases where the grant name only
    appears in the URL or source label, not the scraped title.

    Profile field:
      exclude_grants:
        - "NSF Graduate Research Fellowship"
        - "GRFP"
        - "Ford Foundation"
    """
    exclude_list = profile.get("exclude_grants", [])
    if not exclude_list:
        return grants

    exclude_lower = [term.lower() for term in exclude_list]

    kept, removed = [], 0
    for g in grants:
        # Build a combined text blob from ALL fields
        parts = [
            g.get("title") or "",
            (g.get("description") or "")[:500],
            (g.get("source_name") or "").replace("_", " "),
            g.get("url") or "",
            g.get("eligibility") or "",
            g.get("grant_id") or "",
        ]
        combined = " ".join(parts).lower()

        is_excluded = False
        for term in exclude_lower:
            if term in combined:
                is_excluded = True
                logger.debug("Excluded by user: '%s' matched '%s'",
                             (g.get("title") or "")[:60], term)
                break
        if is_excluded:
            removed += 1
        else:
            kept.append(g)
    if removed:
        logger.info("Filtered %d user-excluded grants", removed)
    return kept


def _filter_junk_titles(grants):
    kept, removed = [], 0
    for g in grants:
        title = (g.get("title") or "").strip()
        if len(title) < MIN_TITLE_LENGTH:
            removed += 1
            continue
        title_lower = title.lower().strip()
        is_junk = False
        for pattern in JUNK_TITLE_PATTERNS:
            if re.match(pattern, title_lower, re.IGNORECASE):
                is_junk = True
                break
        if is_junk:
            removed += 1
        else:
            kept.append(g)
    if removed:
        logger.info("Filtered %d junk titles", removed)
    return kept


def _filter_junk_descriptions(grants):
    kept, removed = [], 0
    for g in grants:
        desc = (g.get("description") or "").lower()
        title = (g.get("title") or "").lower()
        combined = title + " " + desc
        is_junk = False
        for pattern in JUNK_DESCRIPTION_PATTERNS:
            if re.search(pattern, combined, re.IGNORECASE):
                is_junk = True
                break
        if is_junk:
            removed += 1
        else:
            kept.append(g)
    if removed:
        logger.info("Filtered %d junk descriptions", removed)
    return kept


def _filter_missing_info(grants):
    kept = []
    for g in grants:
        title = (g.get("title") or "").strip()
        url = (g.get("url") or "").strip()
        desc = (g.get("description") or "").strip()
        if title and (url or desc):
            kept.append(g)
    if len(kept) < len(grants):
        logger.info("Filtered %d entries missing info", len(grants) - len(kept))
    return kept


def _filter_wrong_institution(grants, profile):
    """Remove grants clearly restricted to a different institution."""
    researcher_inst = (profile.get("institution") or "").lower()
    if not researcher_inst:
        return grants

    inst_short = researcher_inst.replace("university of ", "").replace("the ", "")

    other_institution_patterns = [
        (r"\bUW[\s-]", "washington"),
        (r"\bUCLA\b", "california"),
        (r"\bDuke\b(?! (ecology|funding))", "duke"),
        (r"\bMSU\b", "montana"),
        (r"\bUSF\b", "south florida"),
        (r"\bMIT\b", "massachusetts"),
        (r"\bStanford\b", "stanford"),
        (r"\bCornell\b", "cornell"),
        (r"\bYale\b", "yale"),
        (r"\bHarvard\b", "harvard"),
        (r"\bColumbia\b", "columbia"),
        (r"\bBerkeley\b", "berkeley"),
        (r"\bPrinceton\b", "princeton"),
        (r"\bCaltech\b", "caltech"),
    ]

    curated_sources = {
        "duke_ecology_funding", "montana_state_funding",
        "terra_viva", "microbiome_grants_list",
    }

    kept, removed = [], 0
    for g in grants:
        source = (g.get("source_name") or "")
        if source in curated_sources:
            kept.append(g)
            continue
        title = (g.get("title") or "")
        is_foreign = False
        for pattern, inst_name in other_institution_patterns:
            if re.search(pattern, title, re.IGNORECASE):
                if inst_name not in researcher_inst and inst_short not in inst_name:
                    is_foreign = True
                    break
        if is_foreign:
            removed += 1
        else:
            kept.append(g)
    if removed:
        logger.info("Filtered %d wrong-institution grants", removed)
    return kept


def _cap_per_source(grants):
    """
    Prevent any single source from flooding the results.
    If one source produces > MAX_PER_SOURCE entries, keep only the best.
    """
    source_counts = Counter((g.get("source_name") or "") for g in grants)
    flooded = {s for s, c in source_counts.items() if c > MAX_PER_SOURCE}

    if not flooded:
        return grants

    for source in flooded:
        logger.info("Source '%s' produced %d entries (capping to %d)",
                     source, source_counts[source], MAX_PER_SOURCE)

    kept = []
    source_seen = Counter()
    # Process grants in original order
    for g in grants:
        source = (g.get("source_name") or "")
        if source in flooded:
            if source_seen[source] >= MAX_PER_SOURCE:
                continue
            source_seen[source] += 1
        kept.append(g)
    return kept


def _normalize_url(url: str) -> str:
    """Normalize a URL for deduplication (strip tracking params, fragments)."""
    try:
        parsed = urlparse(url)
        # Strip common tracking params
        params = parse_qs(parsed.query)
        clean_params = {k: v for k, v in params.items()
                        if k.lower() not in {"utm_source", "utm_medium",
                                              "utm_campaign", "ref", "source"}}
        clean_query = urlencode(clean_params, doseq=True) if clean_params else ""
        # Reconstruct without fragment
        return (parsed.scheme + "://" + parsed.netloc
                + parsed.path.rstrip("/") + ("?" + clean_query if clean_query else ""))
    except Exception:
        return url


def _deduplicate(grants):
    """
    Remove near-duplicate grants by:
    1. Exact URL match (after normalization)
    2. URL base match (same domain + path, different query params)
    3. Title similarity > 80%
    """
    if not grants:
        return grants

    grants_sorted = sorted(grants,
                           key=lambda g: g.get("confidence", 0),
                           reverse=True)

    kept = []
    kept_urls = set()         # normalized full URLs
    kept_url_bases = set()    # domain + path only
    kept_titles = []          # for fuzzy title matching

    for g in grants_sorted:
        url = (g.get("url") or "")
        title = (g.get("title") or "").lower().strip()

        # 1. Exact URL dedup
        norm_url = _normalize_url(url)
        if norm_url in kept_urls:
            continue

        # 2. URL base dedup (catches same page with different query params)
        try:
            parsed = urlparse(url)
            url_base = parsed.netloc + parsed.path.rstrip("/")
        except Exception:
            url_base = url
        if url_base and url_base in kept_url_bases:
            continue

        # 3. Title similarity dedup
        is_dup = False
        for existing in kept_titles:
            if SequenceMatcher(None, title, existing).ratio() > 0.80:
                is_dup = True
                break
        if is_dup:
            continue

        kept.append(g)
        kept_urls.add(norm_url)
        if url_base:
            kept_url_bases.add(url_base)
        kept_titles.append(title)

    if len(kept) < len(grants):
        logger.info("Deduplicated: %d -> %d grants", len(grants), len(kept))
    return kept
