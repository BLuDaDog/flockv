# SPDX-License-Identifier: Apache-2.0
"""Abstract Contract for Substrate: Inference."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional


class AbstractInferenceDriver(ABC):
    """Abstract interface for local/remote inference and compute worker routing."""

    @abstractmethod
    def discover_hardware(self) -> list[dict[str, Any]]:
        """Discovers available accelerators (GPUs/NPUs) and available memory capacity."""
        ...

    @abstractmethod
    async def ensure_worker(self, profile: str = "default") -> dict[str, Any]:
        """Ensures a compute worker container is provisioned and ready for a profile."""
        ...

    @abstractmethod
    async def generate(
        self,
        prompt: str,
        model_profile: str,
        sampling_params: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Dispatches text completion to an active worker endpoint."""
        ...

    @abstractmethod
    async def stream_generate(
        self,
        prompt: str,
        model_profile: str,
        target_bus_channel: str,
    ) -> str:
        """Streams text generation chunks directly onto a Redis pub/sub channel."""
        ...

    @abstractmethod
    async def embed(self, text: str, model: Optional[str] = None, **kwargs: Any) -> list[float]:
        """Generates vector embeddings for a given input string."""
        ...

    @abstractmethod
    async def list_models(self) -> list[dict[str, Any]]:
        """Enumerates active and configurable model profiles."""
        ...

    async def discover_models(self) -> list[str]:
        """Discovers locally cached or available model weights from host/storage."""
        return []
