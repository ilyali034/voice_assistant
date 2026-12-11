"""Conservative hardware capability assessment; no model-fit promises."""

from dataclasses import dataclass
from enum import StrEnum

from .hardware import HardwareSnapshot


class HardwareTier(StrEnum):
    LOW = "low"
    MODERATE = "moderate"
    HIGH = "high"


@dataclass(frozen=True, slots=True)
class HardwareAssessment:
    tier: HardwareTier
    local_llm_recommended: bool
    hybrid_recommended: bool
    reasons: tuple[str, ...]


class CapabilityAnalyzer:
    """Estimate whether local inference is a sensible option on this device.

    These are broad recommendations, not guarantees that a particular model
    will fit. Actual compatibility must be checked against a model catalogue,
    quantization, context length, and available memory at launch time.
    """

    def assess(self, hardware: HardwareSnapshot) -> HardwareAssessment:
        ram = hardware.ram_total_mb
        cores = hardware.cpu_logical_cores
        vram = hardware.gpu_vram_mb or 0

        if ram < 8 * 1024 or cores < 4:
            tier = HardwareTier.LOW
        elif ram >= 32 * 1024 or vram >= 8 * 1024:
            tier = HardwareTier.HIGH
        else:
            tier = HardwareTier.MODERATE

        local_ok = (
            (ram >= 16 * 1024 and vram >= 6 * 1024)
            or (ram >= 24 * 1024 and cores >= 6)
        )
        hybrid_ok = (
            (ram >= 32 * 1024 and vram >= 8 * 1024)
            or (ram >= 48 * 1024 and cores >= 8)
        )

        reasons: list[str] = []
        if tier is HardwareTier.LOW:
            reasons.append("Limited system memory or CPU capacity; Actions-only is the safest default.")
        if vram:
            reasons.append(f"Detected NVIDIA GPU with {vram // 1024} GiB VRAM.")
        else:
            reasons.append("No NVIDIA GPU with queryable VRAM was detected.")
        if local_ok:
            reasons.append("Hardware may be suitable for selected quantized local models.")
        else:
            reasons.append("Local inference is not recommended by the conservative baseline.")
        if not hardware.disk_free_mb or hardware.disk_free_mb < 10 * 1024:
            reasons.append("Low or unknown free disk space; avoid automatic model downloads.")

        return HardwareAssessment(
            tier=tier,
            local_llm_recommended=local_ok,
            hybrid_recommended=hybrid_ok,
            reasons=tuple(reasons),
        )
