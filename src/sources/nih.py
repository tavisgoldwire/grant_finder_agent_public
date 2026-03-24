"""
nih.py - NIH Reporter API integration.
"""

import requests
import logging
from datetime import datetime
from typing import Optional
from .base import GrantSource, Grant

logger = logging.getLogger(__name__)


class NIHSource(GrantSource):
    def __init__(self, config: dict):
        super().__init__("nih_reporter", config)
        self.base_url = config.get(
            "base_url",
            "https://api.reporter.nih.gov/v2/projects/search"
        )

    def search(self, keywords: list[str]) -> list[Grant]:
        if not self.enabled:
            return []
        all_grants = []
        for kw in keywords:
            try:
                results = self._search_keyword(kw)
                all_grants.extend(results)
                logger.info("NIH: %r -> %d results", kw, len(results))
            except Exception as e:
                logger.error("NIH error for %r: %s", kw, e)
        return all_grants

    def _search_keyword(self, keyword: str) -> list[Grant]:
        payload = {
            "criteria": {
                "advanced_text_search": {
                    "operator": "and",
                    "search_field": "terms",
                    "search_text": keyword,
                }
            },
            "offset": 0,
            "limit": 25,
            "sort_field": "project_start_date",
            "sort_order": "desc",
        }
        resp = requests.post(
            self.base_url,
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        results = data.get("results", [])
        grants = []
        for r in results:
            g = self._parse_result(r)
            if g:
                grants.append(g)
        return grants

    def _parse_result(self, result: dict) -> Optional[Grant]:
        try:
            amount = None
            amt_val = result.get("award_amount")
            if amt_val:
                try:
                    amount = float(amt_val)
                except (ValueError, TypeError):
                    pass

            deadline = None
            end_date = result.get("project_end_date")
            if end_date:
                try:
                    deadline = datetime.fromisoformat(
                        end_date.replace("Z", "+00:00")
                    )
                except ValueError:
                    pass

            project_num = result.get("project_num", "")
            url = "https://reporter.nih.gov/project-details/" + str(project_num)

            return Grant(
                title=result.get("project_title", "Unknown"),
                description=result.get("abstract_text", "") or "",
                url=url,
                source_name="nih_reporter",
                amount_max=amount,
                deadline=deadline,
            )
        except Exception as e:
            logger.warning("Failed to parse NIH result: %s", e)
            return None
