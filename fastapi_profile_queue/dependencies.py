# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Header, Request, Response, status
from starlette.responses import JSONResponse

from odoo.api import Environment

from odoo.addons.fastapi_profile.dependencies import authenticated_env, call_runner
from odoo.addons.queue_job.utils import must_run_without_delay

from .routers import JOB_STATUS_PATH

RESPOND_ASYNC = "respond-async"


def job_runner(
    request: Request,
    response: Response,
    env: Annotated[Environment, Depends(authenticated_env)],
    prefer: Annotated[
        str | None,
        Header(
            description=f"`{RESPOND_ASYNC}`: a job does the call, the answer is 202"
        ),
    ] = None,
) -> Callable:
    """``call_runner``, or a job when the external system asks for it (RFC 7240)"""
    if RESPOND_ASYNC not in (prefer or "").lower() or must_run_without_delay(env):
        return call_runner(response, env)

    def run(function, resource, **kwargs):
        name = f"{request.method} {request.url.path}"
        record = env["fastapi.profile.resource"].browse(resource.id)
        job = record._delay_call(name, function, resource, **kwargs)
        root_path = request.scope["root_path"]
        return JSONResponse(
            job._get_fastapi_status().model_dump(),
            status.HTTP_202_ACCEPTED,
            {
                "Location": f"{root_path}{JOB_STATUS_PATH}?id={job.uuid}",
                "Preference-Applied": RESPOND_ASYNC,
            },
        )

    return run
