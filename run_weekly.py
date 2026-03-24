#!/usr/bin/env python3
"""
run_weekly.py - Weekly grant search pipeline.

Pipeline:
  1. Load profiles and sources (core + custom + discovered)
  2. Optionally discover new sources (with TTL caching)
  3. Search all sources for each profile's keywords
  4. PRE-FILTER: remove expired, junk, duplicates, wrong-institution
  5. LLM SCORE: remaining grants against researcher profile
  6. POST-FILTER: cap results, sort by urgency then confidence
  7. Build tiered HTML email report
  8. Send or save dry-run preview
"""

import os
import sys
import glob
import yaml
import logging
import argparse
from datetime import datetime
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.sources.grants_gov import GrantsGovSource
from src.sources.nsf import NSFSource
from src.sources.nih import NIHSource
from src.sources.web_scraper import WebScraperSource
from src.sources.email_inbox import EmailInboxSource
from src.web_discovery import WebDiscovery
from src.database import GrantDatabase
from src.scorer import GrantScorer
from src.report import build_report
from src.emailer import EmailSender
from src.filters import filter_grants, filter_scored_grants

logging.basicConfig(level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler("grant_finder.log")])
logger = logging.getLogger("grant_finder")


def load_profiles(profile_dir, specific=None):
    pattern = os.path.join(profile_dir, "*.yaml")
    profiles = []
    for path in sorted(glob.glob(pattern)):
        filename = os.path.basename(path).replace(".yaml", "")
        if filename == "TEMPLATE":
            continue
        with open(path) as fh:
            profile = yaml.safe_load(fh)
            profile["_filename"] = filename
            if specific and filename != specific:
                continue
            profiles.append(profile)
    return profiles


def load_sources(sources_path):
    with open(sources_path) as fh:
        return yaml.safe_load(fh).get("sources", {})


def build_source_instances(source_configs, dynamic_sources=None):
    instances = []
    api_map = {
        "grants_gov": lambda c: GrantsGovSource(c),
        "nsf": lambda c: NSFSource(c),
        "nih_reporter": lambda c: NIHSource(c),
        "newsletter_inbox": lambda c: EmailInboxSource(c),
    }
    for name, config in source_configs.items():
        if not config.get("enabled", True):
            continue
        if name in api_map:
            instances.append(api_map[name](config))
        elif config.get("type") == "scrape":
            instances.append(WebScraperSource(name, config))
    if dynamic_sources:
        for src in dynamic_sources:
            if src.get("enabled", True) and src.get("urls"):
                instances.append(WebScraperSource(src["name"], src))
    return instances


def get_search_keywords(profile):
    keywords = profile.get("keywords", [])
    sorted_kw = sorted(keywords, key=lambda k: k.get("weight", 0), reverse=True)
    return [kw["term"] for kw in sorted_kw[:8]]


def _keyword_prerank(grants, profile, limit):
    """Quick keyword match to prioritize grants for LLM scoring.
    This ensures the most promising candidates get scored first
    instead of being randomly cut off."""
    keywords = profile.get("keywords", [])
    kw_terms = [(kw["term"].lower(), kw.get("weight", 0.5))
                for kw in keywords]

    scored = []
    for g in grants:
        text = ((g.get("title") or "") + " " +
                (g.get("description") or "")[:500]).lower()
        score = 0
        for term, weight in kw_terms:
            if term in text:
                score += weight
        scored.append((score, g))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [g for _, g in scored[:limit]]


def main():
    parser = argparse.ArgumentParser(description="Grant Finder Weekly Pipeline")
    parser.add_argument("--dry-run", action="store_true",
                        help="Save email preview instead of sending")
    parser.add_argument("--profile", type=str,
                        help="Run for specific profile only")
    parser.add_argument("--min-confidence", type=int, default=50,
                        help="Minimum confidence threshold (default: 50)")
    parser.add_argument("--max-results", type=int, default=40,
                        help="Maximum grants per email (default: 40)")
    parser.add_argument("--skip-discovery", action="store_true",
                        help="Skip web discovery phase")
    parser.add_argument("--discovery-searches", type=int, default=5,
                        help="Max discovery searches per run")
    parser.add_argument("--skip-scoring", action="store_true",
                        help="Skip LLM scoring (use keyword fallback)")
    parser.add_argument("--rescore", action="store_true",
                        help="Clear cached scores and re-evaluate with "
                        "current scoring prompt")
    args = parser.parse_args()

    load_dotenv()

    project_root = os.path.dirname(os.path.abspath(__file__))
    config_dir = os.path.join(project_root, "config")
    profile_dir = os.path.join(config_dir, "profiles")
    sources_path = os.path.join(config_dir, "sources.yaml")
    mascot_path = os.path.join(project_root, "assets", "Grant_Finder.png")

    # ── Load profiles ────────────────────────────────────────────────
    profiles = load_profiles(profile_dir, args.profile)
    if not profiles:
        logger.error("No profiles found")
        sys.exit(1)
    logger.info("Loaded %d profile(s)", len(profiles))

    # ── Load sources ─────────────────────────────────────────────────
    source_configs = load_sources(sources_path)
    discovery = WebDiscovery(config_dir)
    dynamic_sources = discovery.get_all_dynamic_sources()
    logger.info("Dynamic sources: %d (custom + discovered)", len(dynamic_sources))

    sources = build_source_instances(source_configs, dynamic_sources)
    logger.info("Total active sources: %d", len(sources))

    db = GrantDatabase()
    scorer = GrantScorer()
    emailer = EmailSender()

    # ── Web discovery (with TTL caching) ─────────────────────────────
    if not args.skip_discovery:
        all_kw = []
        for p in profiles:
            all_kw.extend(get_search_keywords(p))
        unique_kw = list(dict.fromkeys(all_kw))

        logger.info("=== Web discovery phase ===")
        new_disc = discovery.discover_new_sources(
            unique_kw, args.discovery_searches, profiles=profiles
        )
        if new_disc:
            logger.info("Discovered %d new source URLs", len(new_disc))
            # Add newly discovered sources to this run
            fresh = discovery.get_all_dynamic_sources()
            for src in fresh:
                if src.get("enabled") and src.get("urls"):
                    if not any(s.name == src["name"] for s in sources):
                        sources.append(WebScraperSource(src["name"], src))
            logger.info("Sources after discovery: %d", len(sources))

        # Cleanup stale sources (older than 30 days, never scraped)
        discovery.cleanup_stale_sources(max_age_days=30)

    # ── Process each profile ─────────────────────────────────────────
    for profile in profiles:
        pname = profile["_filename"]
        logger.info("=" * 60)
        logger.info("Processing: %s", pname)
        logger.info("=" * 60)

        keywords = get_search_keywords(profile)
        logger.info("Keywords: %s", ", ".join(keywords[:5]))

        # ── Phase 1: Scrape all sources → grow the library ───────────
        new_count = 0
        new_grant_ids = set()  # Track which grants are new this run
        for source in sources:
            try:
                grants = source.search(keywords)
                for grant in grants:
                    is_new = db.upsert_grant(grant)
                    if is_new:
                        new_count += 1
                        new_grant_ids.add(grant.grant_id)
                if grants:
                    logger.info("  %s: %d results", source.name, len(grants))
                    discovery.mark_source_scraped(source.name)
            except Exception as e:
                logger.error("  %s failed: %s", source.name, e)

        logger.info("Library: %d new grants added this run", new_count)

        # ── Phase 2: Pull ALL active grants from library ─────────────
        all_active = db.get_active_grants()
        logger.info("Library has %d active (non-expired) grants", len(all_active))

        # ── Phase 3: Pre-filter ──────────────────────────────────────
        candidates = filter_grants(all_active, profile)
        logger.info("After pre-filters: %d candidates", len(candidates))

        if not candidates:
            logger.info("All grants filtered out for %s", pname)
            continue

        # ── Phase 4: Score (with caching) ────────────────────────────
        # Check cache first — only LLM-score grants without a fresh score
        if args.rescore:
            db.clear_scores(pname)
            logger.info("Rescore mode: cleared cached scores for %s", pname)

        to_score = []
        already_scored = []
        for g in candidates:
            gid = g.get("grant_id", "")
            cached = db.get_cached_score(gid, pname)
            if cached and not args.rescore:
                g["confidence"] = cached["confidence"]
                g["rationale"] = cached["rationale"]
                already_scored.append(g)
            else:
                to_score.append(g)

        logger.info("Scores: %d cached, %d need LLM scoring",
                     len(already_scored), len(to_score))

        # Cap LLM calls to control costs — but prioritize the most
        # promising candidates using a quick keyword relevance pre-rank
        MAX_LLM_CALLS = 150
        if len(to_score) > MAX_LLM_CALLS:
            logger.info("Ranking %d candidates by keyword relevance "
                         "to pick top %d for LLM scoring",
                         len(to_score), MAX_LLM_CALLS)
            to_score = _keyword_prerank(to_score, profile, MAX_LLM_CALLS)

        if to_score:
            if args.skip_scoring:
                newly_scored = scorer.score_batch(to_score, profile)
            else:
                newly_scored = scorer.score_batch(to_score, profile)
            # Cache the new scores
            for g in newly_scored:
                db.cache_score(
                    g.get("grant_id", ""), pname,
                    g.get("confidence", 0), g.get("rationale", "")
                )
        else:
            newly_scored = []

        all_scored = already_scored + newly_scored

        # ── Phase 5: Post-filter ─────────────────────────────────────
        filtered = filter_scored_grants(
            all_scored,
            min_confidence=args.min_confidence,
            max_results=args.max_results,
        )
        logger.info("Above %d%% confidence: %d grants",
                     args.min_confidence, len(filtered))

        if not filtered:
            logger.info("No grants to send for %s this week", pname)
            continue

        # Tag which grants are new this run
        for g in filtered:
            g["is_new"] = g.get("grant_id", "") in new_grant_ids
        new_in_email = sum(1 for g in filtered if g.get("is_new"))
        logger.info("Of %d grants in email, %d are new finds",
                     len(filtered), new_in_email)

        # ── Build report ─────────────────────────────────────────────
        html = build_report(
            filtered,
            profile,
            mascot_path=mascot_path if os.path.exists(mascot_path) else None,
            source_count=len(sources),
        )

        date_str = datetime.now().strftime("%b %d")
        subject = ("Grant Finder: " + str(len(filtered))
                   + " opportunities (" + date_str + ")")
        email_addr = profile.get("email", "")

        # ── Send or dry-run ──────────────────────────────────────────
        if args.dry_run:
            preview_path = "grant_digest_" + pname + "_preview.html"
            emailer.send(email_addr, subject, html, dry_run=True)
            logger.info("Dry run complete for %s", pname)
        else:
            if emailer.send(email_addr, subject, html):
                for g in filtered:
                    db.record_send(g["grant_id"], pname, g.get("confidence", 0))
                logger.info("Email sent to %s (%s)", pname, email_addr)

    # ── Wrap up ──────────────────────────────────────────────────────
    stats = db.get_stats()
    logger.info("DB stats: %s", stats)
    db.close()
    logger.info("Weekly run complete!")


if __name__ == "__main__":
    main()
