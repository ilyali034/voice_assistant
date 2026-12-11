"""Declarative runtime plans.

A plan describes which capabilities may be initialized. It does not install
software, download models, or start services; those actions require a separate
explicit user decision.
"""

from dataclasses import dataclass
from enum import StrEnum


class RuntimeMode(StrEnum):
    ACTIONS = "actions"
    CLOUD = "cloud"
    LOCAL = "local"
    HYBRID = "hybrid"
    SERVER = "server"


@dataclass(frozen=True, slots=True)
class RuntimePlan:
    mode: RuntimeMode
    actions_enabled: bool = True
    llm_provider: str | None = None
    voice_enabled: bool = False
    semantic_search_enabled: bool = False
    docker_enabled: bool = False

    def __post_init__(self) -> None:
        if self.llm_provider not in {None, "cloud", "local"}:
            raise ValueError("llm_provider must be None, 'cloud', or 'local'")

        expected_provider = {
            RuntimeMode.ACTIONS: None,
            RuntimeMode.CLOUD: "cloud",
            RuntimeMode.LOCAL: "local",
            RuntimeMode.HYBRID: "local",
            RuntimeMode.SERVER: None,
        }[self.mode]
        if self.llm_provider != expected_provider:
            raise ValueError(
                f"{self.mode.value} runtime requires llm_provider={expected_provider!r}"
            )

        if self.mode is RuntimeMode.ACTIONS and self.semantic_search_enabled:
            raise ValueError("Actions-only runtime cannot enable semantic search")

        if self.docker_enabled and self.mode is not RuntimeMode.SERVER:
            raise ValueError("Docker is reserved for the optional server runtime")

    @classmethod
    def for_mode(
        cls,
        mode: RuntimeMode | str,
        *,
        voice_enabled: bool = False,
        semantic_search_enabled: bool = False,
        docker_enabled: bool = False,
    ) -> "RuntimePlan":
        mode = RuntimeMode(mode)
        provider = {
            RuntimeMode.ACTIONS: None,
            RuntimeMode.CLOUD: "cloud",
            RuntimeMode.LOCAL: "local",
            RuntimeMode.HYBRID: "local",
            RuntimeMode.SERVER: None,
        }[mode]
        return cls(
            mode=mode,
            actions_enabled=True,
            llm_provider=provider,
            voice_enabled=voice_enabled,
            semantic_search_enabled=semantic_search_enabled,
            docker_enabled=docker_enabled,
        )

    @property
    def local_inference_enabled(self) -> bool:
        return self.llm_provider == "local"

    @property
    def cloud_inference_enabled(self) -> bool:
        return self.llm_provider == "cloud"
