# SPDX-License-Identifier: Apache-2.0
"""
Flock OS V SDK — Exception Hierarchy.

Standard exception types mapped to the JSON-RPC error code registry
defined in FLOCK-SPEC-V-A §A.0.5.
"""

from __future__ import annotations

import builtins


class FlockError(Exception):
    """Base exception for all Flock OS SDK errors."""

    code: int = 0

    def __init__(self, message: str = "", **kwargs: object) -> None:
        super().__init__(message)
        self.message = message
        for k, v in kwargs.items():
            setattr(self, k, v)


# ── CBAC / Approval errors (2xxx) ─────────────────────────────────


class SecurityCapabilityError(FlockError, PermissionError):
    """
    CAPABILITY_DENIED (2000).

    Raised when a caller's manifest lacks the required CBAC capability
    token for the requested primitive + action + resource combination.
    """

    code = 2000

    def __init__(
        self,
        message: str = "",
        *,
        action: str = "",
        resource: str = "",
        caller: str = "",
    ) -> None:
        super().__init__(message)
        self.action = action
        self.resource = resource
        self.caller = caller

    def __str__(self) -> str:
        if self.caller or self.action or self.resource:
            return (
                f"CAPABILITY_DENIED: caller={self.caller!r} "
                f"action={self.action!r} resource={self.resource!r}"
                + (f" — {self.message}" if self.message else "")
            )
        return self.message or "CAPABILITY_DENIED"


class CapabilityDeniedException(SecurityCapabilityError):
    """
    CAPABILITY_DENIED (2000).

    Inbound request lacks the required CBAC capability grant.
    """

    code = 2000


class ApprovalRequiredException(FlockError):
    """
    APPROVAL_REQUIRED (2001).

    Raised when an action is gated by HITL approval.  The approval
    request has already been published to
    ``approvals:requests``.  The caller must subscribe to
    ``approvals:resolved`` and await the verdict.
    """

    code = 2001

    def __init__(
        self,
        message: str = "",
        *,
        approval_id: str = "",
        action: str = "",
        params_hash: str = "",
    ) -> None:
        super().__init__(message)
        self.approval_id = approval_id
        self.action = action
        self.params_hash = params_hash

    def __str__(self) -> str:
        if self.approval_id or self.action:
            return (
                f"APPROVAL_REQUIRED: approval_id={self.approval_id!r} "
                f"action={self.action!r}"
                + (f" — {self.message}" if self.message else "")
            )
        return self.message or "APPROVAL_REQUIRED"


class ApprovalRejectedException(FlockError):
    """
    APPROVAL_REJECTED (2002).

    A prior approval request for this action was explicitly rejected
    by an authorized principal.
    """

    code = 2002


class ApprovalExpiredException(FlockError):
    """
    APPROVAL_EXPIRED (2003).

    Approval request timed out before any principal acted.
    """

    code = 2003


# ── Param / lookup errors (1xxx / 3xxx) ────────────────────────────


class UnknownActionError(FlockError, LookupError):
    """
    UNKNOWN_ACTION (1000).

    Method name not found in target appendage's dispatch.serve set.
    """

    code = 1000


class InvalidParamsError(FlockError, ValueError):
    """
    INVALID_PARAMS (1001).

    Params dict failed JSON Schema validation for the target method.
    """

    code = 1001


class QuotaExceededError(FlockError):
    """
    QUOTA_EXCEEDED (1010).

    Raised when a principal exceeds their configured local or cloud token quota.
    """

    code = 1010


class SealedPackIntegrityError(FlockError):
    """
    SEALED_PACK_INTEGRITY_ERROR (1005).

    Raised when a sealed commercial pack fails ML-DSA-87 signature verification,
    JCS SHA-512 digest verification, callee closure checks, or immutability checks.
    """

    code = 1005


class SubstrateNotFoundError(FlockError, LookupError):
    """
    SUBSTRATE_NOT_FOUND (3000).

    Target substrate socket or destination substrate not found.
    """

    code = 3000


# ── Driver errors (5xxx) ──────────────────────────────────────────


class DriverError(FlockError):
    """
    DRIVER_ERROR (5000).

    Underlying driver (Redis, Postgres, Docker, etc.) returned an error.
    """

    code = 5000


class DriverConnectionError(DriverError):
    """
    DRIVER_UNAVAILABLE (5001).

    Driver connection could not be established or was lost.
    """

    code = 5001


class SubstrateUnavailableError(DriverConnectionError):
    """
    SUBSTRATE_UNAVAILABLE (5001).

    Target substrate socket connection could not be established or was lost.
    """

    code = 5001


# ── Timeout errors (4xxx) ──────────────────────────────────────────


class TimeoutError(FlockError, builtins.TimeoutError):
    """
    TIMEOUT (4000).

    IPC call or substrate operation timed out.
    """

    code = 4000


# ── Runtime errors ─────────────────────────────────────────────────


class InternalError(FlockError):
    """
    INTERNAL_ERROR (1002).

    Internal execution failure or unclassified runtime error.
    """

    code = 1002


class TaskExecutionError(InternalError):
    """
    Generic runtime task failure.

    Used for unclassified errors during action handler execution,
    timeout-based termination, or precondition failures.
    """

    code = 1002
