"""Local, privacy-preserving hardware inspection using lightweight dependencies."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class HardwareSnapshot:
    os_name: str
    architecture: str
    cpu_logical_cores: int
    ram_total_mb: int
    ram_available_mb: int
    disk_free_mb: int
    gpu_name: str | None = None
    gpu_vram_mb: int | None = None

    @property
    def has_discrete_nvidia_gpu(self) -> bool:
        return self.gpu_name is not None and self.gpu_vram_mb is not None


class HardwareDetector:
    """Collect basic resource information without importing ML frameworks."""

    def __init__(self, *, home: Path | None = None, command_timeout: float = 2.0) -> None:
        self.home = home or Path.home()
        self.command_timeout = command_timeout

    def detect(self) -> HardwareSnapshot:
        total_mb, available_mb = self._memory()
        disk_free_mb = self._disk_free()
        gpu_name, gpu_vram_mb = self._nvidia_gpu()
        return HardwareSnapshot(
            os_name=platform.system().lower(),
            architecture=platform.machine().lower(),
            cpu_logical_cores=os.cpu_count() or 1,
            ram_total_mb=total_mb,
            ram_available_mb=available_mb,
            disk_free_mb=disk_free_mb,
            gpu_name=gpu_name,
            gpu_vram_mb=gpu_vram_mb,
        )

    @staticmethod
    def _memory() -> tuple[int, int]:
        try:
            import psutil

            memory = psutil.virtual_memory()
            return memory.total // (1024 * 1024), memory.available // (1024 * 1024)
        except (ImportError, OSError):
            # Windows fallback; Linux/macOS use sysconf where available.
            if hasattr(os, "sysconf"):
                page_size = os.sysconf("SC_PAGE_SIZE")
                total = os.sysconf("SC_PHYS_PAGES") * page_size
                available_pages = os.sysconf("SC_AVPHYS_PAGES")
                return total // (1024 * 1024), available_pages * page_size // (1024 * 1024)
            return 0, 0

    def _disk_free(self) -> int:
        try:
            return shutil.disk_usage(self.home).free // (1024 * 1024)
        except OSError:
            return 0

    def _nvidia_gpu(self) -> tuple[str | None, int | None]:
        executable = shutil.which("nvidia-smi")
        if executable is None:
            return None, None
        try:
            result = subprocess.run(
                [
                    executable,
                    "--query-gpu=name,memory.total",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=self.command_timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None, None
        if result.returncode != 0:
            return None, None

        # Use the first adapter for a conservative single-device estimate.
        first_line = next((line.strip() for line in result.stdout.splitlines() if line.strip()), "")
        if not first_line:
            return None, None
        try:
            name, memory = (part.strip() for part in first_line.rsplit(",", 1))
            return name, int(float(memory))
        except (ValueError, TypeError):
            return None, None
