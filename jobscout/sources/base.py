"""Base class for job sources. Add a new site = subclass Source + register it."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Iterator

from ..models import Job
from ..net import PoliteSession


class Source(ABC):
    name: str = "base"

    def __init__(self, session: PoliteSession, **options):
        self.session = session
        self.options = options

    @abstractmethod
    def fetch(self) -> Iterator[Job]:
        """Yield every listing this source can see for its configured queries."""
