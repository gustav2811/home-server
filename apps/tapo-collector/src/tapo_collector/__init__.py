"""Read-only, durable collector for enrolled Tapo devices."""

from .model import Observation
from .store import Outbox

__all__ = ["Observation", "Outbox"]
