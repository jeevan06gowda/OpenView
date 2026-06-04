"""Analyzers package for ES Doctor.

Analyzers consume the raw data produced by collectors and turn it into
actionable findings (warnings, recommendations, severity levels). They are
deliberately decoupled from data collection so the same analysis logic can run
against live data or recorded snapshots.

:mod:`analyzers.scoring` provides the first concrete analyzer: a health scoring
engine that condenses the collected diagnostics into a 0-100 score with a
Healthy / Warning / Critical status.
"""

from .base import AnalysisResult, BaseAnalyzer, Finding, Severity
from .recommendations import (
    Recommendation,
    RecommendationAction,
    build_recommendations,
)
from .scoring import Deduction, HealthScore, HealthStatus, score_health

__all__ = [
    "AnalysisResult",
    "BaseAnalyzer",
    "Finding",
    "Severity",
    "Deduction",
    "HealthScore",
    "HealthStatus",
    "score_health",
    "Recommendation",
    "RecommendationAction",
    "build_recommendations",
]
