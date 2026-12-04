"""Shared helpers for the service layer."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from enum import Enum
from typing import Any, TypeVar

from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from cme.core.exceptions import CMEValidationError, ReferenceIntegrityError

M = TypeVar("M", bound=BaseModel)


def build_model(model_cls: type[M], data: dict[str, Any]) -> M:
    """Instantiate a Pydantic model, translating validation failures into CMEValidationError."""
    try:
        return model_cls.model_validate(data)
    except PydanticValidationError as exc:
        raise CMEValidationError(f"{model_cls.__name__}: {exc}") from exc


def enum_value(value: Any) -> str:
    """Return the plain string value of an enum member or pass through a string."""
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, str):
        return value
    raise CMEValidationError(f"expected an enum member or string, got: {value!r}")


def ensure_ids_exist(
    check: Callable[[str], bool],
    ids: Iterable[str],
    *,
    field: str,
    entity: str,
) -> None:
    """Raise ReferenceIntegrityError if any id does not pass the existence check (spec 8.2)."""
    missing = [item for item in dict.fromkeys(ids) if not check(item)]
    if missing:
        raise ReferenceIntegrityError(
            f"{field} references missing {entity}: {missing}"
        )
