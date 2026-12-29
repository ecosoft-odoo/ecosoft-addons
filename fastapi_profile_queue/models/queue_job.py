# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import json
from contextlib import suppress

from fastapi import HTTPException, status

from odoo import api, fields, models

from odoo.addons.queue_job.exception import RetryableJobError
from odoo.addons.queue_job.job import CANCELLED, DONE, FAILED, PENDING

from ..schemas import JobStatus

FINAL_STATES = (DONE, FAILED, CANCELLED)
WAIT_SECONDS = 1


class QueueJob(models.Model):
    _inherit = "queue.job"

    fastapi_endpoint_id = fields.Many2one(
        comodel_name="fastapi.endpoint",
        string="API Profile",
        readonly=True,
        ondelete="set null",
        index="btree_not_null",
    )
    # The jobs with the same key run one after the other, in their order
    fastapi_key = fields.Char(readonly=True, index="btree_not_null")

    @api.model
    def _subscribe_job_creator(self):
        """Not the user of an API profile: the messages show the unexpected errors, and
        its address may be the one of the external system"""
        return super()._subscribe_job_creator() and not self.fastapi_endpoint_id

    @api.model
    def _get_running_job(self):
        return self.sudo().search([("uuid", "=", self.env.context["job_uuid"])])

    def _check_previous_job(self):
        """Run the job later when another one with the same key is before it"""
        self.ensure_one()
        if not self.fastapi_key:
            return
        [(count, last_eta)] = self._read_group(
            [
                ("fastapi_key", "=", self.fastapi_key),
                ("state", "not in", FINAL_STATES),
                ("id", "<", self.id),
            ],
            aggregates=["__count", "eta:max"],
        )
        if not count:
            return
        # After the last one: they do not all come back at the same time
        now = fields.Datetime.now()
        delay = max(last_eta or now, now) - now
        raise RetryableJobError(
            self.env._("Waiting for the previous call of this record."),
            seconds=delay.total_seconds() + WAIT_SECONDS,
            ignore_retry=True,
        )

    def _related_action_callback(self):
        """Open the record the external system is told about, not its URL"""
        self.ensure_one()
        callback = self.records.exists()
        if not callback:
            return None
        record = self.env[callback.res_model].browse(callback.res_id).exists()
        return record._get_records_action() if record else None

    def _get_fastapi_status(self):
        """What the external system knows about its call"""
        self.ensure_one()
        answer = {}
        if self.state == DONE:
            with suppress(ValueError):  # done by hand: the result is not an answer
                answer = json.loads(self.result)
        elif self.state == FAILED:
            answer = self._get_fastapi_error()
        state = self.state if self.state in FINAL_STATES else PENDING
        return JobStatus(id=self.uuid, state=state, **answer)

    def _get_fastapi_error(self):
        """The status and the detail are in the message of the job, see ``_call_job``.
        The external system gets no detail of an unexpected error."""
        status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
        detail = "Internal Server Error"
        if self.exc_name == f"{HTTPException.__module__}.{HTTPException.__name__}":
            status_code, _separator, detail = self.exc_message.partition(": ")
        return {"status_code": status_code, "response": {"detail": detail}}
