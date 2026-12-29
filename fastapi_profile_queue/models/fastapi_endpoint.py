# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from fastapi import status

from odoo import api, models

from odoo.addons.fastapi_profile.dependencies import call_runner

from ..dependencies import job_runner
from ..routers import job_router
from ..schemas import JobStatus


class FastapiEndpoint(models.Model):
    _inherit = "fastapi.endpoint"

    def _get_app_dependencies_overrides(self):
        overrides = super()._get_app_dependencies_overrides()
        if self.app == "profile":
            overrides[call_runner] = job_runner
        return overrides

    def _get_fastapi_routers(self):
        routers = super()._get_fastapi_routers()
        if self.app == "profile":
            routers.append(job_router)
        return routers

    @api.model
    def _get_call_responses(self):
        return {
            **super()._get_call_responses(),
            status.HTTP_202_ACCEPTED: {
                "model": JobStatus,
                "description": "With the header `Prefer: respond-async`: a job does "
                "the call, the header `Location` is the address of its answer",
            },
        }
