"""选课核心服务（Owner: A）。"""
from .domain import DomainError, SlotOutcome
from .strategy import STRATEGIES, get_strategy, normalize

__all__ = ["DomainError", "SlotOutcome", "STRATEGIES", "get_strategy", "normalize"]
