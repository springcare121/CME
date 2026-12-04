"""Gap detection package: rule registry + deterministic detector.

The service layer (``cme.core.services.gap_service``) persists results
and owns lifecycle/re-detection orchestration; this package only
describes and executes rules (rules and results stay separated).
"""

from cme.core.detection.detector import GapCandidate, GapDetector
from cme.core.detection.rules import RULES, RuleInfo, rule_set_summary

__all__ = [
    "GapCandidate",
    "GapDetector",
    "RULES",
    "RuleInfo",
    "rule_set_summary",
]
