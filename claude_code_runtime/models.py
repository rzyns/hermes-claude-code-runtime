from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ReviewRunRequest:
    tier: str
    brief: str
    workspace: Path | None = None
    run_id: str | None = None
    model: str = "opus"
    effort: str = "high"
    max_turns: int = 8
    max_budget_usd: float = 1.0
