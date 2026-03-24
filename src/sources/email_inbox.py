"""
email_inbox.py - Parse grant announcements from a dedicated newsletter inbox.
"""

import imaplib
import email as email_lib
import logging
import os
from datetime import datetime, timedelta
from email.header import decode_header
from typing import Optional
from bs4 import BeautifulSoup
from .base import GrantSource, Grant

logger = logging.getLogger(__name__)


class EmailInboxSource(GrantSource):
    """Parse grant opportunities from newsletter emails."""

    def __init__(self, config: dict):
        super().__init__("newsletter_inbox", config)
        self.imap_host = os.getenv("IMAP_HOST", "imap.gmail.com")
        self.imap_user = os.getenv("IMAP_USER", "")
        self.imap_password = os.getenv("IMAP_PASSWORD", "")
        self.check_last_days = config.get("check_last_days", 7)

    def search(self, keywords: list[str]) -> list[Grant]:
        if not self.enabled:
            return []
        if not self.imap_user or not self.imap_password:
            logger.warning("Email inbox credentials not configured, skipping")
            return []
        try:
            return self._fetch_and_parse(keywords)
        except Exception as e:
            logger.error("Email inbox error: %s", e)
            return []

    def _fetch_and_parse(self, keywords: list[str]) -> list[Grant]:
        mail = imaplib.IMAP4_SSL(self.imap_host)
        mail.login(self.imap_user, self.imap_password)
        mail.select("INBOX")

        since_date = (datetime.now() - timedelta(days=self.check_last_days))
        date_str = since_date.strftime("%d-%b-%Y")
        _, message_ids = mail.search(None, "(SINCE " + date_str + ")")

        grants = []
        for msg_id in message_ids[0].split():
            try:
                _, msg_data = mail.fetch(msg_id, "(RFC822)")
                msg = email_lib.message_from_bytes(msg_data[0][1])
                grants.extend(self._parse_email(msg, keywords))
            except Exception as e:
                logger.warning("Failed to parse email %s: %s", msg_id, e)

        mail.logout()
        logger.info("Email inbox: found %d candidates", len(grants))
        return grants

    def _parse_email(self, msg, keywords: list[str]) -> list[Grant]:
        subject = self._decode_header(msg["Subject"])
        body = self._get_body(msg)
        if not body:
            return []

        soup = BeautifulSoup(body, "html.parser")
        kw_lower = [k.lower() for k in keywords]
        grants = []

        grant_terms = [
            "grant", "award", "fellowship", "funding",
            "scholarship", "opportunity", "rfp", "rfa",
        ]

        for link in soup.find_all("a", href=True):
            href = link["href"]
            if not href.startswith("http"):
                continue

            link_text = link.get_text(strip=True)
            parent = link.find_parent(["p", "li", "td", "div"])
            context = parent.get_text(strip=True) if parent else link_text
            combined = (link_text + " " + context).lower()

            if any(term in combined for term in grant_terms):
                if any(kw in combined for kw in kw_lower) or not keywords:
                    title = link_text[:200] if len(link_text) > 10 else subject
                    grants.append(Grant(
                        title=title,
                        description=context[:1000],
                        url=href,
                        source_name="newsletter_inbox",
                    ))

        return grants

    @staticmethod
    def _decode_header(header_val) -> str:
        if not header_val:
            return ""
        decoded_parts = decode_header(header_val)
        parts = []
        for content, charset in decoded_parts:
            if isinstance(content, bytes):
                parts.append(content.decode(charset or "utf-8", errors="replace"))
            else:
                parts.append(content)
        return " ".join(parts)

    @staticmethod
    def _get_body(msg) -> Optional[str]:
        if msg.is_multipart():
            for part in msg.walk():
                ct = part.get_content_type()
                if ct == "text/html":
                    return part.get_payload(decode=True).decode("utf-8", errors="replace")
                if ct == "text/plain":
                    return part.get_payload(decode=True).decode("utf-8", errors="replace")
        else:
            return msg.get_payload(decode=True).decode("utf-8", errors="replace")
        return None
