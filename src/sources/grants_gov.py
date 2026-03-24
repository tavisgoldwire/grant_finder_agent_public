"""
grants_gov.py - Grants.gov API integration.
Uses the public Grants.gov REST API (no key required).
"""

import requests
import logging
from datetime import datetime
from typing import Optional
from .base import GrantSource, Grant

logger = logging.getLogger(__name__)


class GrantsGovSource(GrantSource):
    """Search the Grants.gov API for federal grant opportunities."""

    def __init__(self, config: dict):
        super().__init__("grants_gov", config)
        self.base_url = config.get(
            "base_url", "https://api.grants.gov/v1/api/search2"
        )

    def search(self, keywords: list[str]) -> list[Grant]:
        if not self.enabled:
            return []
        all_grants = []
        for kw in keywords:
            try:
                results = self._search_keyword(kw)
                all_grants.extend(results)
                logger.info("Grants.gov: %r -> %d results", kw, len(results))
            except Exception as e:
                logger.error("Grants.gov error for %r: %s", kw, e)
        return all_grants

    def _search_keyword(self, keyword: str) -> list[Grant]:
        payload = {
            "keyword": keyword,
            "oppStatuses": "posted",
            "rows": 25,
            "sortBy": "openDate|desc",
        }
        resp = requests.post(
            self.base_url,
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=30,
        )
        resp.raise_for_status()
        hits = resp.json().get("oppHits", [])
        grants = []
        for hit in hits:
            g = self._parse_hit(hit)
            if g:
                grants.append(g)
        return grants

    def _parse_hit(self, hit: dict) -> Optional[Grant]:
        try:
            opp_id = hit.get("id", "")
            url = "https://www.grants.gov/search-results-detail/" + str(opp_id)

            return Grant(
                title=hit.get("title", "Unknown"),
                description=hit.get("description", hit.get("synopsis", "")),
                url=url,
                source_name="grants_gov",
                amount_min=self._parse_amount(hit.get("awardFloor")),
                amount_max=self._parse_amount(hit.get("awardCeiling")),
                deadline=self._parse_date(hit.get("closeDate")),
                eligibility=hit.get("eligibleApplicants"),
                posted_date=self._parse_date(hit.get("openDate")),
            )
        except Exception as e:
            logger.warning("Failed to parse hit: %s", e)
            return None

    @staticmethod
    def _parse_date(s):
        if not s:
            return None
        try:
            return datetime.strptime(s, "%m/%d/%Y")
        except ValueError:
            return None

    @staticmethod
    def _parse_amount(s):
        if not s:
            return None
        try:
            return float(str(s).replace(",", ""))
        except (ValueError, TypeError):
            return None
