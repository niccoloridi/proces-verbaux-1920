"""Offline-testable LLM annotation infrastructure. Importing performs no live calls."""

from .runner import arun, run

__all__ = ["arun", "run"]
