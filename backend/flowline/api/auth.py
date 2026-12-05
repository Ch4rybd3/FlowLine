"""Authentication and authorization dependencies."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from flowline.api.context import ApiContext
from flowline.auth.tokens import Scope, effective_scopes
from flowline.database.repository import Repository
from flowline.database.session import transaction


@dataclass(frozen=True)
class Principal:
    token_id: UUID
    name: str
    scopes: frozenset[Scope]

    @property
    def actor(self) -> str:
        return f"token:{self.name}:{self.token_id}"


def get_context(request: Request) -> ApiContext:
    ctx: ApiContext = request.app.state.ctx
    return ctx


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="missing or invalid token",
        headers={"WWW-Authenticate": "Bearer"},
    )


# Declares the scheme in OpenAPI; errors are produced below (uniform 401).
_bearer = HTTPBearer(auto_error=False, description="API token: `Authorization: Bearer flt_...`")


def authenticate(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),  # noqa: B008
    ctx: ApiContext = Depends(get_context),  # noqa: B008
) -> Principal:
    if credentials is None or not credentials.credentials.strip():
        raise _unauthorized()
    with transaction(ctx.sessions) as s:
        row = Repository(s).authenticate(credentials.credentials.strip())
        if row is None:
            raise _unauthorized()
        return Principal(token_id=row.id, name=row.name, scopes=effective_scopes(row.scopes))


def require(scope: Scope) -> Callable[[Principal], Principal]:
    def dependency(principal: Principal = Depends(authenticate)) -> Principal:  # noqa: B008
        if scope not in principal.scopes:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="insufficient scope")
        return principal

    return dependency
