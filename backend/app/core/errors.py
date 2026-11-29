"""Uniform API errors: {"error": "<CODE>", "message": "..."}."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str = "",
                 headers: dict[str, str] | None = None, *, commit: bool = False) -> None:
        super().__init__(f"{code}: {message}")
        # commit=True: the request fails, but what the transaction did so far must be
        # kept (e.g. revoking a refresh-token family after detecting token reuse)
        self.commit = commit
        self.status = status
        self.code = code
        self.message = message or code.replace("_", " ").lower()
        self.headers = headers


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse({"error": exc.code, "message": exc.message}, status_code=exc.status,
                            headers=exc.headers)
