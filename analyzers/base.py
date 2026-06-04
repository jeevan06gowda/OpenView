"""Abstract analyzer interface and shared result types.

These types define the vocabulary the UI will use to render diagnostic
findings. Implementing them now (without any rules) lets the templates and
routes be designed against a stable shape.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from enum import Enum
from typing import Any, Dict, List

from pydantic import BaseModel, Field


class Severity(str, Enum):
    """Severity levels for a finding, ordered from least to most urgent."""

    OK = "ok"
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class Finding(BaseModel):
    """A single diagnostic observation produced by an analyzer."""

    title: str = Field(description="Short summary of the finding.")
    severity: Severity = Field(default=Severity.INFO)
    detail: str = Field(default="", description="Human-readable explanation.")
    recommendation: str = Field(
        default="",
        description="Suggested remediation step, if any.",
    )


class AnalysisResult(BaseModel):
    """The full output of running an analyzer over collected data."""

    analyzer: str = Field(description="Name of the analyzer that produced this.")
    findings: List[Finding] = Field(default_factory=list)

    @property
    def worst_severity(self) -> Severity:
        order = [Severity.OK, Severity.INFO, Severity.WARNING, Severity.CRITICAL]
        worst = Severity.OK
        for finding in self.findings:
            if order.index(finding.severity) > order.index(worst):
                worst = finding.severity
        return worst


class BaseAnalyzer(ABC):
    """Turns raw collected data into an :class:`AnalysisResult`."""

    #: Human-friendly analyzer name, overridden by subclasses.
    name: str = "base"

    @abstractmethod
    def analyze(self, data: Dict[str, Any]) -> AnalysisResult:
        """Inspect ``data`` and return findings."""
        raise NotImplementedError
