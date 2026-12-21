# SPDX-License-Identifier: Apache-2.0
"""
Workflow Driver Contract Interface for Flock OS.

Defines AbstractWorkflowDriver, the pure Python ABC for DAG orchestration,
execution run lifecycles, and human-in-the-loop (HITL) suspension/resumption.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional


class AbstractWorkflowDriver(ABC):
    """
    Abstract base class governing workflow DAG engine drivers.

    Orchestrates DAG evaluation, step transition state machines, human-in-the-loop
    approval suspensions and resumptions, and execution run telemetry.
    """

    @abstractmethod
    async def trigger_run(
        self,
        tag_or_id: str,
        context: Optional[dict[str, Any]] = None,
        caller: str = "system",
    ) -> dict[str, Any]:
        """
        Initialize and execute a workflow DAG run.

        Args:
            tag_or_id: Workflow tag or unique workflow definition identifier.
            context: Optional initial run context dictionary.
            caller: Principal initiating the run (defaults to 'system').

        Returns:
            Dictionary containing run summary (e.g. run_id, status, outputs).
        """
        ...

    @abstractmethod
    async def resume_run(self, run_id: str, payload: Optional[dict[str, Any]] = None) -> bool:
        """
        Resume a suspended workflow following approval resolution.

        Args:
            run_id: Unique identifier of the suspended workflow run.
            payload: Optional approval resolution payload or updated context.

        Returns:
            True if run was resumed successfully, False otherwise.
        """
        ...

    @abstractmethod
    async def cancel_run(self, run_id: str) -> bool:
        """
        Abort an in-flight workflow DAG execution.

        Args:
            run_id: Unique identifier of the active workflow run.

        Returns:
            True if run was cancelled, False if run does not exist or already completed.
        """
        ...

    @abstractmethod
    async def get_run_state(self, run_id: str) -> dict[str, Any]:
        """
        Inspect execution state, completed step checkpoints, and runtime telemetry.

        Args:
            run_id: Unique identifier of the workflow run.

        Returns:
            Dictionary detailing current execution state, step runs, and output values.
        """
        ...
