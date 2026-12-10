"""Structured errors an LLM can act on: a stable code, whether a retry can help, when,
and a plain-language hint about what to do next."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ToolFailure(Exception):
    code: str
    message: str
    retryable: bool = False
    retry_after_s: float | None = None
    hint: str = ""
    details: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        out = {"code": self.code, "message": self.message, "retryable": self.retryable}
        if self.retry_after_s is not None:
            out["retry_after_seconds"] = round(self.retry_after_s, 2)
        if self.hint:
            out["hint"] = self.hint
        if self.details:
            out["details"] = self.details
        return out


def unauthorized(message: str = "missing or invalid bearer token") -> ToolFailure:
    return ToolFailure("UNAUTHORIZED", message, hint="Configure a valid token for this client.")


def forbidden(scope: str) -> ToolFailure:
    return ToolFailure(
        "FORBIDDEN",
        f"this client lacks the '{scope}' scope",
        hint="Ask a human operator to perform this action or to grant the scope.",
    )


def invalid(message: str, **details) -> ToolFailure:
    return ToolFailure("INVALID_ARGUMENT", message, hint="Fix the argument and call again.", details=details)


def not_found(what: str, ident: str) -> ToolFailure:
    return ToolFailure(f"{what.upper()}_NOT_FOUND", f"{what} {ident} not found", hint=f"Check the {what} id.")
