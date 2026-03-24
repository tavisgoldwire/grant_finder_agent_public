"""
nsf.py - NSF Awards API integration.
"""

import requests
import logging
from datetime import datetime
from typing import Optional
from .base import GrantSource, Grant

logger = logging.getLogger(__name__)


class NSFSource(GrantSource):
    def __init__(self, config: dict):
        super().__init__("nsf", config)
        self.base_url = config.get(
            "base_url",
            "https://www.research.gov/awardapi-service/v1/awards.json"
        )

    def search(self, keywords: list[str]) -> list[Grant]:
        if not self.enabled:
            return []
        all_grants = []
        for kw in keywords:
            try:
                results = self._search_keyword(kw)
                all_grants.extend(results)
                logger.info("NSF: %r -> %d results", kw, len(results))
            except Exception as e:
                logger.error("NSF error for %r: %s", kw, e)
        return all_grants

    def _search_keyword(self, keyword: str) -> list[Grant]:
        params = {
            "keyword": keyword,
            "printFields": "title,abstractText,startDate,expDate,fundsObligatedAmt,id",
            "pageSize": 25,
        }
        resp = requests.get(self.base_url, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        awards = data.get("response", {}).get("award", [])
        grants = []
        for a in awards:
            g = self._parse_award(a)
            if g:
                grants.append(g)
        return grants

    def _parse_award(self, award: dict) -> Optional[Grant]:
        try:
            amount = None
            amt_str = award.get("fundsObligatedAmt")
            if amt_str:
                try:
                    amount = float(str(amt_str).replace(",", ""))
                except (ValueError, TypeError):
                    pass

            deadline = None
            exp_date = award.get("expDate")
            if exp_date:
                try:
                    deadline = datetime.strptime(exp_date, "%m/%d/%Y")
                except ValueError:
                    pass

            award_id = award.get("id", "")
            url = "https://www.nsf.gov/awardsearch/showAward?AWD_ID=" + str(award_id)

            return Grant(
                title=award.get("title", "Unknown"),
                description=award.get("abstractText", ""),
                url=url,
                source_name="nsf",
                amount_max=amount,
                deadline=deadline,
            )
        except Exception as e:
            logger.warning("Failed to parse NSF award: %s", e)
            return None
