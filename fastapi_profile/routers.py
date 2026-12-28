# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).
"""Build the FastAPI routes of an API profile."""

import json
import logging
from functools import partial
from typing import Annotated

import psycopg2
from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi import Body as BodyParam
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse
from werkzeug.http import parse_options_header

from odoo.api import Environment
from odoo.exceptions import ConcurrencyError
from odoo.tools import json_default

from odoo.addons.fastapi.context import odoo_env_ctx
from odoo.addons.fastapi.dependencies import fastapi_endpoint_id, odoo_env
from odoo.addons.fastapi.error_handlers import convert_exception_to_status_body

from .schemas import (
    ATTACHMENTS_PATH,
    ActionResult,
    AttachedFile,
    camel,
    get_key_filters,
    input_model,
    key_model,
    output_model,
    page_model,
    params_model,
    update_model,
    upsert_model,
)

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
    request.state.profile_id = endpoint_id
    return env


def get_file_name(file):
    """Name of an uploaded file. Clients in .NET give the names that are not in ASCII
    in ``filename*``, not read by starlette."""
    header = file.headers.get("content-disposition", "")
    if "filename*=" in header:
        return parse_options_header(header)[1].get("filename") or file.filename
    return file.filename


class ProfileRoute(APIRoute):
    """Store authenticated calls in the logs, refused ones included"""

    def get_route_handler(self):
        handler = super().get_route_handler()
        log_key = self.endpoint.log_key

        async def profile_handler(request: Request):
            if request.method != "GET":
                # Kept by the request, for the logs. Not read later: a2wsgi may lose
                # an exception raised right after the body is read (error 500).
                await request.body()
            try:
                response = await handler(request)
            except (psycopg2.OperationalError, ConcurrencyError):
                raise  # Odoo runs the request again
            except Exception as exc:
                code, body = convert_exception_to_status_body(exc)
                is_authenticated = hasattr(request.state, "profile_id")
                if code < 500 and not is_authenticated:
                    # e.g. invalid JSON: nothing to undo, nor to raise, see above
                    return JSONResponse(body, code, getattr(exc, "headers", None))
                if isinstance(exc, RequestValidationError | StarletteHTTPException):
                    # Mistake of the caller: no traceback in the server log
                    exc.loglevel = logging.INFO
                if log_key and is_authenticated:
                    # The caller gets no detail of an unexpected error
                    body = body if code < 500 else {"detail": repr(exc)}
                    body = json.dumps(body, ensure_ascii=False, default=json_default)
                    log = await self._prepare_log(request, code, body)
                    # Written once the failed call is rolled back
                    odoo_env_ctx.get().cr.postrollback.add(
                        partial(log, new_cursor=True)
                    )
                raise
            if log_key:
                log = await self._prepare_log(
                    request, response.status_code, response.body.decode()
                )
                log()
            return response

        return profile_handler

    async def _prepare_log(self, request, code, body):
        model, function = self.endpoint.log_key
        route, query = request.url.path, request.url.query
        if request.method == "GET":
            data = query
        else:
            data = await self._get_log_data(request)
            if query:  # key of the record
                route = f"{route}?{query}"
        return partial(
            odoo_env_ctx.get()["fastapi.profile.log"]._log_call,
            endpoint_id=request.state.profile_id,
            model=model,
            function_name=function,
            route=route,
            status_code=code,
            request=data,
            response=body,
        )

    async def _get_log_data(self, request):
        return (await request.body()).decode(errors="replace")


class ProfileFileRoute(ProfileRoute):
    """Files are described in the logs, their content is not stored again"""

    async def _get_log_data(self, request):
        form = await request.form()  # already parsed: the call is authenticated
        values = [
            {"field": name, "name": get_file_name(value), "size": value.size}
            if hasattr(value, "filename")
            else {"field": name}
            for name, value in form.multi_items()
        ]
        return json.dumps(values, ensure_ascii=False)


def build_router(resources, log_calls=True):
    """Router with the routes of the ``ResourceSpec`` resources"""
    router = APIRouter(route_class=ProfileRoute)
    for resource in resources:
        _add_resource_routes(router, resource, log_calls)
    return router


def _add_resource_routes(router, resource, log_calls):
    """No parameter in the paths: OCA fastapi keeps one app per path called"""
    name = camel(resource.path)
    Record = output_model(name, resource.fields)
    path = f"/{resource.path}"
    not_found = {"description": "No record matches the key"}
    several = {"description": "Several records match the key"}
    duplicate = {"description": "A record with the same key exists"}

    def add_route(method, path, endpoint, function, verb, **kwargs):
        endpoint.log_key = log_calls and (resource.model, function)
        router.add_api_route(
            path,
            endpoint,
            methods=[method],
            operation_id=f"{verb}_{resource.path}",
            tags=[resource.path],
            **{
                "response_model": Record,
                "summary": f"{verb.capitalize()} {resource.label}",
                **kwargs,
            },
        )

    if resource.allow_search:
        add_route(
            "GET",
            path,
            _search_endpoint(resource),
            "search",
            "search",
            response_model=page_model(f"{name}Page", Record),
        )
    if resource.allow_create:
        add_route(
            "POST",
            path,
            _create_endpoint(
                resource,
                input_model(
                    f"{name}Create", resource.fields, resource.allowed_callback_url
                ),
            ),
            "create",
            "create",
            status_code=status.HTTP_201_CREATED,
            responses={409: duplicate},
        )
    if (
        resource.allow_create
        and resource.allow_update
        and any(field.is_key and field.can_write for field in resource.fields)
    ):
        add_route(
            "PUT",
            path,
            _create_or_update_endpoint(
                resource,
                upsert_model(
                    f"{name}Replace", resource.fields, resource.allowed_callback_url
                ),
            ),
            "create_update",
            "create_or_update",
            summary=f"Create or update {resource.label}",
            responses={
                201: {"description": "Created", "model": Record},
                409: several,
            },
        )
    if not get_key_filters(resource.fields):
        return
    Key = key_model(resource)
    responses = {404: not_found, 409: several}
    if resource.allow_update:
        Body = update_model(
            f"{name}Update", resource.fields, resource.allowed_callback_url
        )
        add_route(
            "PATCH",
            path,
            _update_endpoint(resource, Key, Body),
            "update",
            "update",
            responses=responses,
        )
    if resource.allow_attachments:
        add_route(
            "POST",
            f"{path}/{ATTACHMENTS_PATH}",
            _attach_endpoint(resource, Key),
            "attach",
            ATTACHMENTS_PATH,
            summary=f"Attach files to {resource.label}",
            response_model=list[AttachedFile],
            responses={**responses, 413: {"description": "The files are too large"}},
            route_class_override=ProfileFileRoute,
        )
    for action in resource.actions:
        add_route(
            "POST",
            f"{path}/{action.path}",
            _action_endpoint(
                resource,
                Key,
                action,
                input_model(f"{name}{camel(action.path)}Params", action.params),
            ),
            action.method,
            action.path,
            response_model=ActionResult if action.return_result else Record,
            responses=responses,
        )


def _search_endpoint(resource):
    Params = params_model(resource)

    def search(
        params: Annotated[Params, Query()],
        env: Annotated[Environment, Depends(authenticated_env)],
    ):
        values = params.model_dump(by_alias=True, exclude_none=True)
        return env["fastapi.profile.api"]._search_records(resource, values)

    return search


def _create_endpoint(resource, Body):
    def create(
        body: Body,
        env: Annotated[Environment, Depends(authenticated_env)],
    ):
        values = body.model_dump(by_alias=True, exclude_unset=True)
        return env["fastapi.profile.api"]._create_record(resource, values)

    return create


def _create_or_update_endpoint(resource, Body):
    def create_or_update(
        body: Body,
        response: Response,
        env: Annotated[Environment, Depends(authenticated_env)],
    ):
        values = body.model_dump(by_alias=True, exclude_unset=True)
        result, is_new = env["fastapi.profile.api"]._create_or_update_record(
            resource, values
        )
        if is_new:
            response.status_code = status.HTTP_201_CREATED
        return result

    return create_or_update


def _update_endpoint(resource, Key, Body):
    def update(
        key: Annotated[Key, Query()],
        body: Body,
        env: Annotated[Environment, Depends(authenticated_env)],
    ):
        keys = key.model_dump(by_alias=True, exclude_none=True)
        values = body.model_dump(by_alias=True, exclude_unset=True)
        return env["fastapi.profile.api"]._update_record(resource, keys, values)

    return update


def _attach_endpoint(resource, Key):
    def attach(
        key: Annotated[Key, Query()],
        files: Annotated[
            list[UploadFile], File(min_length=1, description="One or several files")
        ],
        env: Annotated[Environment, Depends(authenticated_env)],
    ):
        keys = key.model_dump(by_alias=True, exclude_none=True)
        contents = [(get_file_name(file), file.file) for file in files]
        return env["fastapi.profile.api"]._attach_files(resource, keys, contents)

    return attach


def _action_endpoint(resource, Key, action, Params):
    def run_action(
        key: Annotated[Key, Query()],
        env: Annotated[Environment, Depends(authenticated_env)],
    ):
        return run(key, env, None)

    # The body can be left out when it has no required value
    if any(param.required for param in action.params):
        Values, default = Params, BodyParam(...)
    else:
        Values, default = Params | None, BodyParam(None)

    def run_action_with_params(
        key: Annotated[Key, Query()],
        env: Annotated[Environment, Depends(authenticated_env)],
        params: Values = default,
    ):
        return run(key, env, params)

    def run(key, env, params):
        keys = key.model_dump(by_alias=True, exclude_none=True)
        values = params.model_dump(by_alias=True, exclude_none=True) if params else {}
        return env["fastapi.profile.api"]._run_action(resource, keys, action, values)

    return run_action_with_params if action.params else run_action
