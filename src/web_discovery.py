"""
web_discovery.py - Discover new grant sources via web search.

v3 changes:
  - Robust YAML load/save with error recovery
  - Verbose logging at every step for debugging
  - Profile-aware query building (uses actual research keywords)
  - Better JSON extraction from Claude responses
  - Cache freshness check with proper metadata
  - Will NOT discover well-known programs (GRFP, Fulbright, etc.)
"""

import os
import re
import json
import yaml
import time
import logging
import requests
from datetime import datetime, timedelta
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

SOURCE_TTL_DAYS = 7

QUERY_TEMPLATES = [
    "{keyword} research grant graduate student {year}",
    "{keyword} funding fellowship student {year}",
    "{keyword} award scholarship masters phd {year}",
    "{keyword} grant opportunity early career {year}",
]

# URLs containing these are well-known programs — skip them in discovery
WELL_KNOWN_URL_PATTERNS = [
    "nsf.gov/grfp", "nsfgrfp", "nsf.gov/cise", "nsf.gov/bio",
    "nsf.gov/geo", "nsf.gov/eng", "nsf.gov/edu",
    "fulbright", "ford-foundation", "fordfoundation",
    "ndseg", "hertz-foundation", "gemfellowship",
    "nsf.gov/awardsearch",
    "research.gov/awardapi",
]


def _make_source_key(url: str, title: str = "") -> str:
    """Generate a human-readable source key from a URL."""
    parsed = urlparse(url)
    domain = parsed.hostname or ""
    domain = re.sub(r"^(www\.|blog\.|grants\.)", "", domain)
    domain_parts = domain.split(".")
    domain_short = domain_parts[0] if len(domain_parts) >= 2 else domain

    path_parts = [p for p in parsed.path.strip("/").split("/") if p]
    path_suffix = path_parts[-1] if path_parts else ""
    path_suffix = re.sub(r"\.(html?|php|asp|jsp)$", "", path_suffix)

    if path_suffix and path_suffix != domain_short:
        key = domain_short + "_" + path_suffix
    else:
        key = domain_short

    key = re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")
    return key[:50] or "web_source"


def _is_well_known_url(url: str) -> bool:
    """Check if a URL points to a well-known broad program."""
    url_lower = url.lower()
    for pattern in WELL_KNOWN_URL_PATTERNS:
        if pattern in url_lower:
            return True
    return False


def _load_yaml_safe(path: str) -> dict:
    """Load YAML file with fallback to empty structure."""
    if not os.path.exists(path):
        return {"_metadata": {}, "discovered_sources": {}}
    try:
        with open(path) as f:
            data = yaml.safe_load(f)
        if not isinstance(data, dict):
            logger.warning("Discovery: %s is not a dict, resetting", path)
            return {"_metadata": {}, "discovered_sources": {}}
        # Ensure required keys exist
        if "discovered_sources" not in data:
            data["discovered_sources"] = {}
        if "_metadata" not in data:
            data["_metadata"] = {}
        # Ensure discovered_sources is a dict, not None
        if data["discovered_sources"] is None:
            data["discovered_sources"] = {}
        return data
    except Exception as e:
        logger.warning("Discovery: failed to load %s: %s", path, e)
        return {"_metadata": {}, "discovered_sources": {}}


def _save_yaml_safe(path: str, data: dict):
    """Save YAML file with error handling."""
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            f.write("# Discovered Grant Sources - AUTO-POPULATED\n")
            f.write("# Last updated: " + datetime.now().strftime("%Y-%m-%d %H:%M") + "\n")
            total = len([k for k in data.get("discovered_sources", {})
                         if not k.startswith("_")])
            f.write("# Total: " + str(total) + " sources\n\n")
            yaml.dump(data, f, default_flow_style=False, sort_keys=False)
        logger.info("Discovery: saved %s (%d sources)", path, total)
    except Exception as e:
        logger.error("Discovery: FAILED to save %s: %s", path, e)


class WebDiscovery:
    """Discover new grant source URLs via Claude web search."""

    def __init__(self, config_dir):
        self.api_key = os.getenv("ANTHROPIC_API_KEY", "")
        self.model = os.getenv("DISCOVERY_MODEL",
                               os.getenv("SCORER_MODEL", "claude-haiku-4-5-20251001"))
        self.config_dir = config_dir
        self.discovered_path = os.path.join(config_dir, "discovered_sources.yaml")
        self.custom_path = os.path.join(config_dir, "custom_urls.yaml")
        self.sources_path = os.path.join(config_dir, "sources.yaml")

    def discover_new_sources(self, profile_keywords, max_searches=5,
                             profiles=None):
        """Run web searches to find new grant pages."""
        if not self.api_key:
            logger.info("Discovery: No API key, skipping")
            return []

        if self._cache_is_fresh():
            logger.info("Discovery: cache is fresh (< %dd old), skipping",
                        SOURCE_TTL_DAYS)
            return []

        known_urls = self._get_all_known_urls()
        logger.info("Discovery: %d known URLs", len(known_urls))

        year = datetime.now().year
        queries = self._build_queries(profile_keywords, year, max_searches,
                                      profiles)
        logger.info("Discovery: %d search queries planned", len(queries))

        new_sources = []
        for i, query in enumerate(queries):
            logger.info("Discovery [%d/%d]: %s", i + 1, len(queries), query)
            try:
                results = self._search_with_claude(query)
                logger.info("Discovery [%d/%d]: %d URLs returned",
                            i + 1, len(queries), len(results))
                for result in results:
                    url = result.get("url", "")
                    if not url:
                        continue
                    if url in known_urls:
                        logger.debug("  SKIP (known): %s", url[:60])
                        continue
                    if _is_well_known_url(url):
                        logger.info("  SKIP (well-known): %s", url[:60])
                        continue
                    result["discovered_via"] = query
                    new_sources.append(result)
                    known_urls.add(url)
                    logger.info("  NEW: %s — %s", url[:60],
                                result.get("title", "")[:40])
            except Exception as e:
                if "429" in str(e):
                    wait = 2 ** (i + 1)  # 2, 4, 8, 16, 32s
                    logger.warning("Discovery [%d/%d]: rate limited, "
                                   "waiting %ds...", i + 1, len(queries), wait)
                    time.sleep(wait)
                    # Retry once after backoff
                    try:
                        results = self._search_with_claude(query)
                        logger.info("Discovery [%d/%d] retry: %d URLs",
                                    i + 1, len(queries), len(results))
                        for result in results:
                            url = result.get("url", "")
                            if url and url not in known_urls and not _is_well_known_url(url):
                                result["discovered_via"] = query
                                new_sources.append(result)
                                known_urls.add(url)
                                logger.info("  NEW: %s", url[:60])
                    except Exception as retry_err:
                        logger.warning("Discovery [%d/%d] retry failed: %s",
                                       i + 1, len(queries), retry_err)
                else:
                    logger.warning("Discovery [%d/%d] failed: %s", i + 1,
                                   len(queries), e)

        if new_sources:
            self._save_discoveries(new_sources)
            logger.info("Discovery: saved %d new sources", len(new_sources))
        else:
            logger.info("Discovery: no new sources found")
            self._touch_cache_timestamp()

        return new_sources

    def _cache_is_fresh(self) -> bool:
        data = _load_yaml_safe(self.discovered_path)
        last_updated = data.get("_metadata", {}).get("last_updated")
        if not last_updated:
            logger.debug("Discovery: no last_updated timestamp, cache stale")
            return False
        try:
            if isinstance(last_updated, str):
                last_dt = datetime.fromisoformat(last_updated)
            else:
                return False
            age = datetime.now() - last_dt
            fresh = age.days < SOURCE_TTL_DAYS
            logger.debug("Discovery: cache age=%dd, fresh=%s", age.days, fresh)
            return fresh
        except Exception:
            return False

    def _touch_cache_timestamp(self):
        data = _load_yaml_safe(self.discovered_path)
        data["_metadata"]["last_updated"] = datetime.now().isoformat()
        data["_metadata"]["ttl_days"] = SOURCE_TTL_DAYS
        _save_yaml_safe(self.discovered_path, data)

    def _build_queries(self, keywords, year, max_searches, profiles=None):
        """Build search queries from actual profile keywords."""
        queries = []
        top_keywords = keywords[:5] if keywords else ["research grant"]

        for kw in top_keywords:
            for template in QUERY_TEMPLATES:
                q = template.format(keyword=kw, year=year)
                if q not in queries:
                    queries.append(q)
                if len(queries) >= max_searches:
                    break
            if len(queries) >= max_searches:
                break

        if profiles and len(queries) < max_searches:
            for p in profiles:
                degree = p.get("degree_level", "graduate")
                dept = p.get("department", "")
                kws = p.get("keywords", [])
                if kws:
                    top_kw = sorted(kws, key=lambda k: k.get("weight", 0),
                                    reverse=True)[0]["term"]
                    q = (top_kw + " " + degree + " student funding "
                         + dept + " " + str(year))
                    if q not in queries:
                        queries.append(q)
                if len(queries) >= max_searches:
                    break

        return queries[:max_searches]

    def _search_with_claude(self, query):
        """Use Claude API with web_search tool."""
        prompt = (
            "Search the web for: " + query + "\n\n"
            "Find URLs that are NICHE grant listing pages — small society "
            "awards, foundation grants, zoo conservation funds, specialized "
            "fellowships. These are pages where a student could find and "
            "apply for grants.\n\n"
            "SKIP well-known programs (NSF GRFP, Fulbright, Ford Foundation). "
            "SKIP news articles, blog posts, journal papers, login pages, "
            "and pages listing already-funded projects.\n\n"
            "For each relevant URL, respond with a JSON array:\n"
            '[{"url": "https://...", "title": "Page title", '
            '"description": "What grants are listed"}]\n\n'
            "If nothing relevant: []\n"
            "Respond ONLY with the JSON array."
        )

        resp = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": self.model,
                "max_tokens": 1500,
                "tools": [{"type": "web_search_20250305", "name": "web_search"}],
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=90,
        )
        resp.raise_for_status()
        data = resp.json()

        text_parts = []
        for block in data.get("content", []):
            if block.get("type") == "text":
                text_parts.append(block.get("text", ""))

        if not text_parts:
            logger.warning("Discovery: no text in response. stop=%s types=%s",
                           data.get("stop_reason"),
                           [b.get("type") for b in data.get("content", [])])
            return []

        text = "\n".join(text_parts).strip()
        logger.debug("Discovery response: %s", text[:300])

        text = re.sub(r"```json\s*", "", text)
        text = re.sub(r"```\s*", "", text)

        json_match = re.search(r"\[.*\]", text, re.DOTALL)
        if json_match:
            try:
                results = json.loads(json_match.group())
                if isinstance(results, list):
                    return [r for r in results
                            if isinstance(r, dict) and r.get("url", "").startswith("http")]
            except (json.JSONDecodeError, TypeError) as e:
                logger.warning("Discovery: JSON parse failed: %s", e)

        return []

    def _get_all_known_urls(self):
        urls = set()
        for path in [self.sources_path, self.custom_path, self.discovered_path]:
            if not os.path.exists(path):
                continue
            try:
                with open(path) as f:
                    data = yaml.safe_load(f) or {}
                for key in ["sources", "custom_sources", "discovered_sources"]:
                    sources = data.get(key, {})
                    if not isinstance(sources, dict):
                        continue
                    for name, config in sources.items():
                        if name.startswith("_"):
                            continue
                        if isinstance(config, dict):
                            for url in config.get("urls", []):
                                urls.add(url)
            except Exception as e:
                logger.warning("Failed to read %s: %s", path, e)
        return urls

    def _save_discoveries(self, new_sources):
        data = _load_yaml_safe(self.discovered_path)
        existing = data.get("discovered_sources", {})
        if not isinstance(existing, dict):
            existing = {}

        now = datetime.now()
        existing_keys = set(existing.keys())

        for source in new_sources:
            url = source.get("url", "")
            title = source.get("title", "")

            key = _make_source_key(url, title)
            base_key = key
            counter = 2
            while key in existing_keys:
                key = base_key + "_" + str(counter)
                counter += 1
            existing_keys.add(key)

            existing[key] = {
                "description": title or ("Discovered: " + url[:60]),
                "urls": [url],
                "discovered_date": now.strftime("%Y-%m-%d"),
                "discovered_via": source.get("discovered_via", "web search"),
                "enabled": True,
                "scrape_count": 0,
                "last_scraped": None,
            }
            logger.info("Discovery: added '%s' -> %s", key, url[:60])

        data["_metadata"]["last_updated"] = now.isoformat()
        data["_metadata"]["ttl_days"] = SOURCE_TTL_DAYS
        data["_metadata"]["total_sources"] = len(
            [k for k in existing if not k.startswith("_")]
        )
        data["discovered_sources"] = existing
        _save_yaml_safe(self.discovered_path, data)

    def mark_source_scraped(self, source_name: str):
        if not os.path.exists(self.discovered_path):
            return
        try:
            data = _load_yaml_safe(self.discovered_path)
            sources = data.get("discovered_sources", {})
            if source_name in sources and isinstance(sources[source_name], dict):
                sources[source_name]["last_scraped"] = datetime.now().strftime("%Y-%m-%d")
                sources[source_name]["scrape_count"] = \
                    sources[source_name].get("scrape_count", 0) + 1
                _save_yaml_safe(self.discovered_path, data)
        except Exception as e:
            logger.debug("mark_source_scraped failed: %s", e)

    def get_all_dynamic_sources(self):
        all_sources = []
        for path, key in [
            (self.custom_path, "custom_sources"),
            (self.discovered_path, "discovered_sources"),
        ]:
            if not os.path.exists(path):
                continue
            try:
                data = _load_yaml_safe(path) if "discovered" in path else {}
                if not data:
                    with open(path) as f:
                        data = yaml.safe_load(f) or {}
                sources = data.get(key, {})
                if not isinstance(sources, dict):
                    continue
                for name, config in sources.items():
                    if name.startswith("_"):
                        continue
                    if not isinstance(config, dict):
                        continue
                    if not config.get("enabled", True):
                        continue
                    all_sources.append({
                        "name": name,
                        "type": "scrape",
                        "enabled": True,
                        "description": config.get("description", name),
                        "urls": config.get("urls", []),
                    })
            except Exception as e:
                logger.warning("Failed to load %s: %s", path, e)
        return all_sources

    def cleanup_stale_sources(self, max_age_days: int = 30):
        if not os.path.exists(self.discovered_path):
            return
        try:
            data = _load_yaml_safe(self.discovered_path)
            sources = data.get("discovered_sources", {})
            if not isinstance(sources, dict):
                return

            cutoff = (datetime.now() - timedelta(days=max_age_days)).strftime("%Y-%m-%d")
            to_remove = []
            for name, config in sources.items():
                if name.startswith("_"):
                    continue
                if not isinstance(config, dict):
                    continue
                discovered = config.get("discovered_date", "")
                scrape_count = config.get("scrape_count", 0)
                if discovered < cutoff and scrape_count == 0:
                    to_remove.append(name)

            if to_remove:
                for name in to_remove:
                    del sources[name]
                data["discovered_sources"] = sources
                _save_yaml_safe(self.discovered_path, data)
                logger.info("Cleaned up %d stale sources", len(to_remove))
        except Exception as e:
            logger.warning("Cleanup failed: %s", e)
