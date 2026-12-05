"""Typed error categories shared by every plane (cahier des charges §16.2).

Error categories are persisted with task attempts and exposed through the API,
so their values are part of the public contract: never rename an existing value.
"""

from __future__ import annotations

from enum import StrEnum


class ErrorCategory(StrEnum):
    INVALID_INPUT = "invalid_input"
    UNSUPPORTED_FORMAT = "unsupported_format"
    ENCRYPTED_ARCHIVE = "encrypted_archive"
    MISSING_SECRET = "missing_secret"  # noqa: S105 - category name, not a secret
    WRONG_SECRET = "wrong_secret"  # noqa: S105 - category name, not a secret
    SECURITY_LIMIT = "security_limit"
    ENGINE_UNAVAILABLE = "engine_unavailable"
    EXECUTION_ERROR = "execution_error"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    DISK_FULL = "disk_full"
    PARTIAL_RESULT = "partial_result"
    STORAGE_ERROR = "storage_error"
    CONFIGURATION_ERROR = "configuration_error"
    INTERNAL_ERROR = "internal_error"
    INTEGRITY_ERROR = "integrity_error"  # evidence hash differs from the recorded one
    DEPENDENCY_FAILED = "dependency_failed"  # a prerequisite task did not succeed
    INTERRUPTED = "interrupted"  # worker or message lost (restart, crash)


class FlowLineError(Exception):
    """Base class for all FlowLine errors. Messages must never contain secrets."""

    category: ErrorCategory = ErrorCategory.INTERNAL_ERROR

    def __init__(self, message: str, *, category: ErrorCategory | None = None) -> None:
        super().__init__(message)
        if category is not None:
            self.category = category


class ConfigurationError(FlowLineError):
    category = ErrorCategory.CONFIGURATION_ERROR


class InvalidInputError(FlowLineError):
    category = ErrorCategory.INVALID_INPUT


class SecurityLimitError(FlowLineError):
    category = ErrorCategory.SECURITY_LIMIT


class InvalidStateTransitionError(FlowLineError):
    category = ErrorCategory.INTERNAL_ERROR


class StorageError(FlowLineError):
    category = ErrorCategory.STORAGE_ERROR


class EngineUnavailableError(FlowLineError):
    category = ErrorCategory.ENGINE_UNAVAILABLE


class NotFoundError(FlowLineError):
    category = ErrorCategory.INVALID_INPUT


class ConflictError(FlowLineError):
    category = ErrorCategory.INVALID_INPUT


class MissingSecretError(FlowLineError):
    category = ErrorCategory.MISSING_SECRET


class WrongSecretError(FlowLineError):
    category = ErrorCategory.WRONG_SECRET
