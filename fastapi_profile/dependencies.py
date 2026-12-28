# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from odoo.api import Environment

from odoo.addons.fastapi.dependencies import fastapi_endpoint_id, odoo_env

bearer = HTTPBearer(auto_error=False, description="API key of the profile")


def authenticated_env(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    endpoint_id: Annotated[int, Depends(fastapi_endpoint_id)],
    env: Annotated[Environment, Depends(odoo_env)],
) -> Environment:
    """Environment of the profile's user, once the API key is checked. The key
    must be one of this profile, and belong to its current user."""
    uid = credentials and env["res.users.apikeys"]._check_credentials(
        scope=env["fastapi.endpoint"]._get_api_key_scope(endpoint_id),
        key=credentials.credentials,
    )
    if not uid or uid != env.uid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid API key",
            headers={"WWW-Authenticate": "Bearer"},
        )
    # As Odoo does for its own requests, but not the FastAPI dispatcher: lines of
    # some models (e.g. contacts of a partner) are created by the default user
    env.transaction.default_env = env
    # For the logs, see ProfileRoute
    request.state.profile = env["fastapi.endpoint"].browse(endpoint_id)
    return env


def call_runner(
    response: Response,
    env: Annotated[Environment, Depends(authenticated_env)],
) -> Callable:
    """Runs the calls changing records: a method of ``fastapi.profile.api``, which
    returns the status and the body of the answer. Other modules can run them in
    another way, see ``_get_app_dependencies_overrides`` of OCA fastapi."""

    def run(function, resource, **kwargs):
        method = getattr(env["fastapi.profile.api"], function)
        response.status_code, result = method(resource, **kwargs)
        return result

    return run
