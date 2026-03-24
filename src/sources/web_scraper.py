"""
web_scraper.py - Generic web scraper for department and society pages.

v2 changes:
  - NEVER returns all candidates when no keywords match (was flooding results)
  - Minimum description length to filter nav junk
  - Grant-keyword detection (must look like an actual funding opportunity)
  - Per-page result cap prevents one page from dominating
"""

import requests
import logging
import re
from datetime import datetime
from typing import Optional
from urllib.parse import urljoin
from bs4 import BeautifulSoup
from .base import GrantSource, Grant

logger = logging.getLogger(__name__)

DATE_PATTERNS = [
    (r"(\d{1,2}/\d{1,2}/\d{4})", "%m/%d/%Y"),
    (r"(\d{4}-\d{2}-\d{2})", "%Y-%m-%d"),
]

# Words that suggest this is actually a grant/award/fellowship listing
GRANT_SIGNAL_WORDS = {
    "grant", "grants", "award", "awards", "fellowship", "fellowships",
    "funding", "scholarship", "scholarships", "prize", "stipend",
    "research support", "seed grant", "travel award", "pilot grant",
    "dissertation", "proposal", "application", "deadline", "apply",
    "rfp", "rfa", "noi", "letter of intent",
}

# Max candidates to return from a single page
MAX_PER_PAGE = 15


class WebScraperSource(GrantSource):
    """Scrape web pages for grant/award listings."""

    def __init__(self, name: str, config: dict):
        super().__init__(name, config)
        self.urls = config.get("urls", [])

    def search(self, keywords: list[str]) -> list[Grant]:
        if not self.enabled:
            return []
        all_grants = []
        for url in self.urls:
            try:
                grants = self._scrape_page(url, keywords)
                all_grants.extend(grants)
                if grants:
                    logger.info("Scraper [%s]: %s -> %d candidates",
                                self.name, url, len(grants))
            except Exception as e:
                logger.error("Scraper [%s] error on %s: %s", self.name, url, e)
        return all_grants

    def _scrape_page(self, url: str, keywords: list[str]) -> list[Grant]:
        headers = {"User-Agent": "Mozilla/5.0 (Grant Research Bot; academic use)"}
        resp = requests.get(url, headers=headers, timeout=30)
        resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup.find_all(["nav", "footer", "aside", "script", "style",
                                   "header"]):
            tag.decompose()

        candidates = self._extract_link_blocks(soup, url)
        candidates.extend(self._extract_heading_blocks(soup, url))

        # STEP 1: Filter to entries that look like actual grants
        grant_like = []
        for c in candidates:
            text_lower = (c.title + " " + c.description).lower()
            if self._looks_like_grant(text_lower):
                grant_like.append(c)

        # STEP 2: Further filter by profile keywords (if any match)
        kw_lower = [k.lower() for k in keywords]
        matched = []
        for c in grant_like:
            text_lower = (c.title + " " + c.description).lower()
            if any(kw in text_lower for kw in kw_lower):
                matched.append(c)

        # Return keyword matches if we have them, otherwise grant-like entries.
        # NEVER return raw candidates — that's how we got 9 GRFP directorates.
        results = matched if matched else grant_like

        # Cap per page to prevent one source from flooding
        if len(results) > MAX_PER_PAGE:
            logger.info("Scraper [%s]: capping %d results to %d",
                        self.name, len(results), MAX_PER_PAGE)
            results = results[:MAX_PER_PAGE]

        return results

    def _looks_like_grant(self, text_lower: str) -> bool:
        """Check if the text contains signals that this is a funding opportunity."""
        for signal in GRANT_SIGNAL_WORDS:
            if signal in text_lower:
                return True
        # Also accept entries with dollar amounts
        if re.search(r"\$\d", text_lower):
            return True
        return False

    def _extract_link_blocks(self, soup, page_url: str) -> list[Grant]:
        grants = []
        seen = set()
        for link in soup.find_all("a", href=True):
            title = link.get_text(strip=True)
            if len(title) < 10 or len(title) > 200 or title.lower() in seen:
                continue

            parent = link.find_parent(["li", "p", "div", "td", "article"])
            description = parent.get_text(strip=True) if parent else title

            # Skip entries with very short descriptions (likely nav links)
            if len(description) < 20:
                continue

            href = link["href"]
            if href.startswith("/"):
                href = urljoin(page_url, href)
            elif not href.startswith("http"):
                continue

            # Skip obviously non-grant links
            if any(x in href.lower() for x in [
                "login", "signin", "cart", "facebook.com", "twitter.com",
                "linkedin.com", "youtube.com", "instagram.com", ".pdf",
                "javascript:", "mailto:"
            ]):
                continue

            deadline = self._extract_date(description)
            amount = self._extract_amount(description)

            seen.add(title.lower())
            grants.append(Grant(
                title=title,
                description=description[:1000],
                url=href,
                source_name=self.name,
                deadline=deadline,
                amount_max=amount,
            ))
        return grants

    def _extract_heading_blocks(self, soup, page_url: str) -> list[Grant]:
        grants = []
        seen = set()
        for heading in soup.find_all(["h2", "h3", "h4"]):
            title = heading.get_text(strip=True)
            if len(title) < 5 or len(title) > 200 or title.lower() in seen:
                continue

            desc_parts = []
            for sib in heading.find_next_siblings():
                if sib.name and sib.name.startswith("h"):
                    break
                text = sib.get_text(strip=True)
                if text:
                    desc_parts.append(text)
                if len(desc_parts) >= 3:
                    break

            description = " ".join(desc_parts)[:1000]
            if not description or len(description) < 20:
                continue

            link = heading.find("a", href=True)
            if not link:
                next_el = heading.find_next_sibling(["p", "div"])
                if next_el:
                    link = next_el.find("a", href=True)

            url = page_url
            if link:
                href = link.get("href", "")
                if href.startswith("http"):
                    url = href

            seen.add(title.lower())
            grants.append(Grant(
                title=title,
                description=description,
                url=url,
                source_name=self.name,
                deadline=self._extract_date(description),
                amount_max=self._extract_amount(description),
            ))
        return grants

    @staticmethod
    def _extract_date(text: str) -> Optional[datetime]:
        dates = []
        for pattern, fmt in DATE_PATTERNS:
            for match in re.finditer(pattern, text):
                try:
                    dates.append(datetime.strptime(match.group(1), fmt))
                except ValueError:
                    continue
        for match in re.finditer(r"(\w+ \d{1,2},? \d{4})", text):
            for fmt in ("%B %d, %Y", "%B %d %Y"):
                try:
                    dates.append(datetime.strptime(match.group(1), fmt))
                    break
                except ValueError:
                    continue
        return max(dates) if dates else None

    @staticmethod
    def _extract_amount(text: str) -> Optional[float]:
        amounts = []
        for match in re.finditer(r"\$(\d[\d,]*(?:\.\d{2})?)", text):
            try:
                amounts.append(float(match.group(1).replace(",", "")))
            except ValueError:
                continue
        for match in re.finditer(r"\$(\d+)[kK]", text):
            try:
                amounts.append(float(match.group(1)) * 1000)
            except ValueError:
                continue
        return max(amounts) if amounts else None
