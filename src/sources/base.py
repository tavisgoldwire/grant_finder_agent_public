"""
base.py - Abstract base class for all grant sources.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field, asdict
from typing import Optional
from datetime import datetime
import hashlib


@dataclass
class Grant:
    """Standardized grant record. Every source must produce these."""
    title: str
    description: str
    url: str
    source_name: str
    amount_min: Optional[float] = None
    amount_max: Optional[float] = None
    deadline: Optional[datetime] = None
    eligibility: Optional[str] = None
    requirements: Optional[str] = None
    posted_date: Optional[datetime] = None
    grant_id: str = ""

    def __post_init__(self):
        if not self.grant_id:
            raw = self.title + "|" + self.source_name + "|" + self.url
            self.grant_id = hashlib.sha256(raw.encode()).hexdigest()[:16]

    def to_dict(self) -> dict:
        d = asdict(self)
        for key in ("deadline", "posted_date"):
            if d[key] is not None:
                d[key] = d[key].isoformat()
        return d


class GrantSource(ABC):
    """Abstract base class. Each source implements search()."""

    def __init__(self, name: str, config: dict):
        self.name = name
        self.config = config
        self.enabled = config.get("enabled", True)

    @abstractmethod
    def search(self, keywords: list[str]) -> list[Grant]:
        pass

    def __repr__(self):
        status = "enabled" if self.enabled else "disabled"
        return "<" + self.__class__.__name__ + " " + self.name + " (" + status + ")>"
