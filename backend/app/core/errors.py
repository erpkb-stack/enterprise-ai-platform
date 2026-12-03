from typing import Any


class AppError(Exception):
    code = "internal_error"
    status = 500
    retryable = False

    def __init__(self, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}


class ValidationFailed(AppError):
    code, status = "validation_error", 422


class Unauthenticated(AppError):
    code, status = "unauthenticated", 401


class PermissionDenied(AppError):
    code, status = "permission_denied", 403


class NotFound(AppError):
    code, status = "not_found", 404


class Conflict(AppError):
    code, status = "conflict", 409


class RateLimited(AppError):
    code, status, retryable = "rate_limited", 429, True


class BudgetExceeded(AppError):
    """A spending limit refused the call. Waiting does not help until the period resets, so it is never retried."""

    code, status = "budget_exceeded", 402


class PolicyViolation(AppError):
    """A guardrail refused the operation (SQL policy, egress policy, limits)."""

    code, status = "policy_violation", 400


class ProviderUnconfigured(AppError):
    code, status = "provider_unconfigured", 424


class ProviderError(AppError):
    code, status = "provider_error", 502

    def __init__(self, message: str, details: dict[str, Any] | None = None, retryable: bool = True):
        super().__init__(message, details)
        self.retryable = retryable


class OperationTimeout(AppError):
    code, status, retryable = "timeout", 504, True


class ApprovalRequired(AppError):
    """Control-flow signal: execution must pause until a human decides."""

    code, status = "approval_required", 409

    def __init__(self, approval_id: str, message: str = "Human approval required"):
        super().__init__(message, {"approval_id": approval_id})
        self.approval_id = approval_id


class Cancelled(AppError):
    code, status = "cancelled", 409
