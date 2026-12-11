"""Translate a hardware assessment into a recommendation, never an auto-switch."""

from dataclasses import dataclass

from .capabilities import HardwareAssessment, HardwareTier
from .plan import RuntimeMode


@dataclass(frozen=True, slots=True)
class RuntimeRecommendation:
    mode: RuntimeMode
    explanation: str
    alternatives: tuple[RuntimeMode, ...]


class RuntimeSelector:
    """Recommend a starting mode while leaving the final choice to the user."""

    def recommend(self, assessment: HardwareAssessment) -> RuntimeRecommendation:
        if assessment.tier is HardwareTier.LOW:
            return RuntimeRecommendation(
                mode=RuntimeMode.ACTIONS,
                explanation=(
                    "Use the lightweight Actions runtime. It does not require "
                    "Ollama, local model downloads, or Docker."
                ),
                alternatives=(RuntimeMode.CLOUD,),
            )
        if assessment.hybrid_recommended:
            return RuntimeRecommendation(
                mode=RuntimeMode.HYBRID,
                explanation="The device may support local inference and cloud fallback.",
                alternatives=(RuntimeMode.LOCAL, RuntimeMode.CLOUD, RuntimeMode.ACTIONS),
            )
        if assessment.local_llm_recommended:
            return RuntimeRecommendation(
                mode=RuntimeMode.LOCAL,
                explanation="The device may support selected quantized local models.",
                alternatives=(RuntimeMode.CLOUD, RuntimeMode.ACTIONS),
            )
        return RuntimeRecommendation(
            mode=RuntimeMode.CLOUD,
            explanation=(
                "Prefer Cloud + Actions to avoid loading a local inference runtime "
                "on this device."
            ),
            alternatives=(RuntimeMode.ACTIONS,),
        )
