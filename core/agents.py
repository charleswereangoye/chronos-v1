"""Lazy, shared agent instances.

Importing an agent package pulls in heavy dependencies (Playwright, MoviePy,
twikit). Creating each one on first use keeps start-up fast and lets an install
without an agent's dependency group still run the other agents.
"""

from __future__ import annotations

from functools import cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agents.markets_agent.calendar_monitor import CalendarMonitor
    from agents.markets_agent.coordinator import MarketsCoordinator
    from agents.general_chat.chat_agent import ChatAgent
    from agents.job_seeking.job_scraper import JobScraper
    from agents.social_agent.social_coordinator import SocialAgentCoordinator
    from shared.memory import MemoryManager


@cache
def markets() -> MarketsCoordinator:
    from agents.markets_agent.coordinator import MarketsCoordinator

    return MarketsCoordinator()


@cache
def calendar() -> CalendarMonitor:
    from agents.markets_agent.calendar_monitor import CalendarMonitor

    return CalendarMonitor()


@cache
def social() -> SocialAgentCoordinator:
    from agents.social_agent.social_coordinator import SocialAgentCoordinator

    return SocialAgentCoordinator()


@cache
def chat() -> ChatAgent:
    from agents.general_chat.chat_agent import ChatAgent

    return ChatAgent()


@cache
def memory() -> MemoryManager:
    from shared.memory import MemoryManager

    return MemoryManager()


@cache
def jobs() -> JobScraper:
    from agents.job_seeking.job_scraper import JobScraper

    return JobScraper()
