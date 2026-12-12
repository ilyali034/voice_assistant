"""Hardware-aware runtime planning for Voice Assistant.

This package is intentionally lightweight: importing it does not load Ollama,
PyTorch, audio backends, or desktop UI dependencies.
"""

from .capabilities import CapabilityAnalyzer, HardwareAssessment, HardwareTier
from .hardware import HardwareDetector, HardwareSnapshot
from .plan import RuntimeMode, RuntimePlan, RuntimeProfile
from .selector import RuntimeSelector

__all__ = [
    "CapabilityAnalyzer",
    "HardwareAssessment",
    "HardwareDetector",
    "HardwareSnapshot",
    "HardwareTier",
    "RuntimeMode",
    "RuntimePlan",
    "RuntimeProfile",
    "RuntimeSelector",
]
