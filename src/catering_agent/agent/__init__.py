"""Bounded proposal-pipeline orchestration."""

from catering_agent.agent.menu_selection import MenuSelectionResult
from catering_agent.agent.pipeline import (
    PipelineRequest,
    PipelineResult,
    run_pipeline,
)
from catering_agent.rules.pricing import PricingResult

__all__ = [
    "MenuSelectionResult",
    "DraftGenerationError",
    "DraftGenerationResult",
    "PipelineRequest",
    "PipelineResult",
    "PricingResult",
    "run_pipeline",
    "generate_draft",
]


def __getattr__(name: str) -> object:
    """Avoid loading draft generation while proposal assembly is importing."""

    if name not in {"DraftGenerationError", "DraftGenerationResult", "generate_draft"}:
        raise AttributeError(name)
    from catering_agent.agent.draft_generation import (
        DraftGenerationError,
        DraftGenerationResult,
        generate_draft,
    )

    return {
        "DraftGenerationError": DraftGenerationError,
        "DraftGenerationResult": DraftGenerationResult,
        "generate_draft": generate_draft,
    }[name]
