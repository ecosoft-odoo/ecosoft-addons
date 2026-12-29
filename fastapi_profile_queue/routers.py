# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from odoo.api import Environment

from odoo.addons.fastapi.dependencies import fastapi_endpoint_id
from odoo.addons.fastapi_profile.dependencies import authenticated_env
from odoo.addons.fastapi_profile.routers import ProfileRoute

from .schemas import JobStatus

# In two parts: a resource can have the path "jobs"
JOB_STATUS_PATH = "/jobs/status"

job_router = APIRouter(route_class=ProfileRoute)


@job_router.get(
    JOB_STATUS_PATH,
    operation_id="get_job_status",
    tags=["jobs"],
    responses={
        202: {"model": JobStatus, "description": "The call is not done yet"},
        404: {"description": "No job has this id"},
    },
)
def get_job_status(
    job_id: Annotated[str, Query(alias="id", description="Given by the call")],
    response: Response,
    endpoint_id: Annotated[int, Depends(fastapi_endpoint_id)],
    env: Annotated[Environment, Depends(authenticated_env)],
) -> JobStatus:
    """Answer of a call done by a job"""
    job = (
        env["queue.job"]
        .sudo()
        .search(
            [
                ("uuid", "=", job_id),
                ("fastapi_endpoint_id", "=", endpoint_id),
                # Not the ones of the callbacks
                ("model_name", "=", "fastapi.profile.resource"),
            ]
        )
    )
    if not job:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=env._("No job has the id '%s'.", job_id),
        )
    job_status = job._get_fastapi_status()
    if job_status.state == "pending":
        response.status_code = status.HTTP_202_ACCEPTED
    return job_status
