"""Business categories for the notification timeline."""

from enum import StrEnum


class MessageType(StrEnum):
    RESEARCH = "research"
    CALENDAR = "calendar"
    OPPORTUNITY = "opportunity"
    TRADE = "trade"
    RISK = "risk"
    MARKET = "market"
    SYSTEM = "system"
