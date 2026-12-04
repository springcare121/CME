"""Exception hierarchy for the Cognitive Memory Engine (CME).

All errors raised intentionally by CME derive from :class:`CMEError`, so
that future interfaces (CLI / HTTP API / MCP Server) can map them to
uniform, predictable error responses (spec section 7.3 / 15.3).

``CMEError`` also derives from ``ValueError`` so that CME exceptions
raised inside Pydantic validators are collected by Pydantic into its
``ValidationError`` (which the service layer then translates back into
``CMEValidationError`` via ``build_model``).
"""

from __future__ import annotations


class CMEError(ValueError):
    """Base class for all CME errors."""

    def __init__(self, message: str, *, code: str = "cme_error") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class InvalidIDError(CMEError):
    """An identifier does not match the required type prefix / format."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="invalid_id")


class CMEValidationError(CMEError):
    """Data-model level validation failed."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="validation_error")


class NotFoundError(CMEError):
    """The requested object does not exist."""

    def __init__(self, entity_type: str, entity_id: str) -> None:
        super().__init__(f"{entity_type} not found: {entity_id}", code="not_found")
        self.entity_type = entity_type
        self.entity_id = entity_id


class ReferenceIntegrityError(CMEError):
    """An object references another object that does not exist (spec 8.2)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="reference_integrity")


class DuplicateError(CMEError):
    """A uniqueness constraint was violated."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="duplicate")


class ConstraintViolationError(CMEError):
    """A business rule / structural constraint was violated."""

    def __init__(self, message: str, *, code: str = "constraint_violation") -> None:
        super().__init__(message, code=code)


class ImmutableError(ConstraintViolationError):
    """An immutable object or field was modified (e.g. raw_content, old path versions)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="immutable")


class StorageError(CMEError):
    """A database-level error occurred."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="storage")


class TransactionRolledBackError(StorageError):
    """A transaction ended in rollback though the caller saw no exception.

    Raised when the outermost ``Database.transaction()`` block exits
    normally but an inner (nested) transaction block raised an exception
    that some intermediate caller swallowed. Rollback-only semantics:
    once any nested block fails, the whole outer transaction is doomed
    and commits nothing - silently accepting a partial commit would be
    worse than failing loudly.
    """

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or "Transaction was rolled back: an inner transaction block raised "
            "an exception (rollback-only semantics - nothing was committed)."
        )
