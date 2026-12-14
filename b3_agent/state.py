# B3 session state -- adapted from Hermes (NousResearch/hermes-agent).
# MIT License -- Copyright (c) 2025 Nous Research; see B3 LICENSE for full text.
"""Canonical B3 state entry point (Hermes ``hermes_state`` renamed for B3).

The implementation lives in :mod:`b3_agent.persistence` (StateDB, including
root-first ``ancestors`` / breadth-first ``descendants`` lineage); this module
re-exports it so ``from b3_agent.state import StateDB`` works like Hermes.
"""
from .persistence import *  # noqa: F401,F403
from .persistence import StateDB

__all__ = ["StateDB"]
