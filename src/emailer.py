"""
emailer.py - Send HTML email digests via SMTP.

Supports dry-run mode that saves preview HTML to disk.
"""

import os
import smtplib
import logging
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

logger = logging.getLogger(__name__)


class EmailSender:
    """Send HTML emails via SMTP."""

    def __init__(self):
        self.host = os.getenv("SMTP_HOST", "smtp.gmail.com")
        self.port = int(os.getenv("SMTP_PORT", "587"))
        self.user = os.getenv("SMTP_USER", "")
        self.password = os.getenv("SMTP_PASSWORD", "")

    def send(self, to_email: str, subject: str, html_body: str,
             dry_run: bool = False) -> bool:
        if dry_run:
            # Save preview to disk
            preview_path = "last_email_preview.html"
            with open(preview_path, "w") as f:
                f.write(html_body)
            logger.info("[DRY RUN] Would send to %s: %s", to_email, subject)
            logger.info("Email preview saved to %s", preview_path)
            return True

        if not self.user or not self.password:
            logger.error(
                "SMTP credentials not configured. "
                "Set SMTP_USER and SMTP_PASSWORD in .env or secrets."
            )
            return False

        try:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = subject
            msg["From"] = self.user
            msg["To"] = to_email
            msg.attach(MIMEText(html_body, "html"))

            with smtplib.SMTP(self.host, self.port) as server:
                server.starttls()
                server.login(self.user, self.password)
                server.send_message(msg)

            logger.info("Email sent to %s: %s", to_email, subject)
            return True
        except Exception as e:
            logger.error("Failed to send email to %s: %s", to_email, e)
            return False
