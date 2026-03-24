#!/usr/bin/env python3
"""
run_search.py - On-demand grant search.
Searches ALL sources including scrapers and dynamic URLs.
Includes pre-filtering to remove junk before scoring.
"""

import os, sys, yaml, logging, argparse
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.sources.grants_gov import GrantsGovSource
from src.sources.nsf import NSFSource
from src.sources.nih import NIHSource
from src.sources.web_scraper import WebScraperSource
from src.web_discovery import WebDiscovery
from src.scorer import GrantScorer
from src.report import build_report
from src.filters import filter_grants, filter_scored_grants

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("grant_search")


def main():
    parser = argparse.ArgumentParser(description="On-demand grant search")
    parser.add_argument("--query", required=True)
    parser.add_argument("--profile", default=None)
    parser.add_argument("--apis-only", action="store_true",
                        help="Only search APIs, skip scraping")
    parser.add_argument("--min-confidence", type=int, default=30)
    parser.add_argument("--max-results", type=int, default=40)
    args = parser.parse_args()

    load_dotenv()

    profile = None
    if args.profile:
        ppath = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "config", "profiles", args.profile + ".yaml")
        if os.path.exists(ppath):
            with open(ppath) as fh:
                profile = yaml.safe_load(fh)
        else:
            logger.warning("Profile %s not found", args.profile)

    keywords = [args.query]

    # API sources (always included)
    sources = [
        GrantsGovSource({"enabled": True}),
        NSFSource({"enabled": True}),
        NIHSource({"enabled": True}),
    ]

    # Add scraper sources unless --apis-only
    if not args.apis_only:
        config_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config")
        sources_path = os.path.join(config_dir, "sources.yaml")

        if os.path.exists(sources_path):
            with open(sources_path) as fh:
                src_cfg = yaml.safe_load(fh).get("sources", {})
            for name, cfg in src_cfg.items():
                if cfg.get("type") == "scrape" and cfg.get("enabled", True):
                    sources.append(WebScraperSource(name, cfg))

        disc = WebDiscovery(config_dir)
        for src in disc.get_all_dynamic_sources():
            if src.get("urls"):
                sources.append(WebScraperSource(src["name"], src))

    logger.info("Searching %d sources...", len(sources))

    all_grants = []
    for source in sources:
        try:
            results = source.search(keywords)
            all_grants.extend(results)
            if results:
                logger.info("%s: %d results", source.name, len(results))
        except Exception as e:
            logger.error("%s error: %s", source.name, e)

    logger.info("Total raw results: %d", len(all_grants))

    if not all_grants:
        print("No grants found.")
        return

    grant_dicts = [g.to_dict() for g in all_grants]

    # Pre-filter
    if profile:
        grant_dicts = filter_grants(grant_dicts, profile)
        logger.info("After pre-filters: %d", len(grant_dicts))

    if not grant_dicts:
        print("No grants remaining after filtering.")
        return

    # Score
    if profile:
        scorer = GrantScorer()
        grant_dicts = scorer.score_batch(grant_dicts, profile)
        grant_dicts = filter_scored_grants(
            grant_dicts,
            min_confidence=args.min_confidence,
            max_results=args.max_results,
        )

    # Display results
    print("")
    print("=" * 80)
    print("RESULTS FOR: " + args.query)
    print("=" * 80)
    sorted_g = sorted(grant_dicts, key=lambda x: x.get("confidence", 0), reverse=True)
    for g in sorted_g:
        conf = g.get("confidence", "N/A")
        print("")
        print("  [" + str(conf) + "%] " + g["title"][:70])
        print("        Source: " + g["source_name"] + " | URL: " + g["url"])
        if g.get("deadline"):
            print("        Deadline: " + str(g["deadline"]))
        if g.get("rationale"):
            print("        Rationale: " + g["rationale"])

    if profile:
        project_root = os.path.dirname(os.path.abspath(__file__))
        mascot_path = os.path.join(project_root, "assets", "Grant_Finder.png")
        html = build_report(
            grant_dicts,
            profile,
            mascot_path=mascot_path if os.path.exists(mascot_path) else None,
        )
        with open("search_results.html", "w") as fh:
            fh.write(html)
        print("")
        print("HTML report saved to search_results.html")


if __name__ == "__main__":
    main()
