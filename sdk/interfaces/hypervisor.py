# SPDX-License-Identifier: Apache-2.0
"""Abstract Contract for Substrate: Hypervisor."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional


class AbstractHypervisorDriver(ABC):
    """Abstract interface for local container virtualization and image lifecycle."""

    @abstractmethod
    def ensure_image(
        self,
        base_image: str,
        requirements_path: Optional[str] = None,
        extra_build_args: Optional[dict[str, str]] = None,
    ) -> str:
        """Ensures a container image exists, building on-demand via deterministic hashing."""
        ...

    @abstractmethod
    def spawn_container(
        self,
        image: str,
        name: str,
        command: Optional[list[str] | str] = None,
        mounts: Optional[dict[str, str] | list[dict[str, Any]]] = None,
        env: Optional[dict[str, str]] = None,
        ports: Optional[dict[str, int]] = None,
        device_ids: Optional[list[str]] = None,
        net_profile: str = "bridge",
    ) -> str:
        """Spawns an isolated container with optional hardware and network bindings."""
        ...

    @abstractmethod
    def stop_container(self, container_id_or_name: str, force: bool = False) -> bool:
        """Stops and removes an active container."""
        ...

    @abstractmethod
    def restart_container(self, container_id_or_name: str) -> bool:
        """Restarts a running or stopped container."""
        ...

    @abstractmethod
    def list_active(self, filter_labels: Optional[dict[str, str]] = None) -> list[dict[str, Any]]:
        """Lists active containers managed by this hypervisor."""
        ...

    @abstractmethod
    def reap_orphans(self) -> int:
        """Reaps orphaned or terminated worker containers."""
        ...
