"""Error type used by the capture service and routes.

Routes translate these into the contract's error envelope:
``{"error": {"code": "snake_case", "message": "plain words", ...details}}``.
"""

from typing import Any


class ApiError(Exception):
    """An error that maps to a specific HTTP status and error code."""

    def __init__(self, status_code: int, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details

    def to_envelope(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        payload.update(self.details)
        return {"error": payload}
