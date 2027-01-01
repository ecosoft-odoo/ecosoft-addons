# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import json

from odoo import SUPERUSER_ID, api, models

from odoo.addons.queue_job.exception import RetryableJobError
from odoo.addons.queue_job.job import CANCELLED, DONE, PENDING
from odoo.addons.queue_job.utils import must_run_without_delay

# About one day, with the retry pattern of the job function
MAX_RETRIES = 28


class FastapiProfileCallback(models.Model):
    _inherit = "fastapi.profile.callback"
    # No user waits for the answer
    _call_timeout = 10

    @api.model
    def _call_after_commit(self, record, payload):
        """Save the jobs with the changes of the record: both or none of them"""
        if not must_run_without_delay(self.env):
            callbacks = self.with_user(SUPERUSER_ID)._get_callbacks(
                record._name, record.id
            )
            if callbacks:
                callbacks._delay_call(payload)
                return
        # No URL yet: the one of a new record is saved after its creation
        super()._call_after_commit(record, payload)

    @api.model
    def _call(self, res_model, res_id, payload):
        """After the commit, for the URL of a new record"""
        if must_run_without_delay(self.env):
            super()._call(res_model, res_id, payload)
            return
        with self.env.registry.cursor() as cr:
            Callback = self.with_env(self.env(cr=cr, user=SUPERUSER_ID))
            Callback._get_callbacks(res_model, res_id)._delay_call(payload)

    def _delay_call(self, payload):
        """One job for each external system"""
        for callback in self:
            record = self.env[callback.res_model].browse(callback.res_id)
            job = callback.with_delay(
                description=self.env._("Callback of %s", record.display_name),
                max_retries=MAX_RETRIES,
            )._call_job(payload)
            job.db_record().write(
                {
                    "fastapi_endpoint_id": callback.endpoint_id.id,
                    "fastapi_key": f"{callback._name},{callback.id}",
                }
            )

    def _call_job(self, payload):
        """Call the external system, again later until it accepts the call"""
        self.ensure_one()
        resource = self.exists().resource_id
        if not (resource.endpoint_id.active and resource.allowed_callback_url):
            return self.env._("Not sent: this callback URL is not used anymore.")
        job = self.env["queue.job"]._get_running_job()
        if self._is_outdated(job):
            return self.env._("Not sent: the external system has newer values.")
        job._check_previous_job()
        if self._call_target(self._get_target(), payload):
            # The error may show the URL, with a password of the external system
            raise RetryableJobError(
                self.env._("Not accepted, see the last error of the callback URL.")
            )
        return self.env._("Sent.")

    @api.model
    def _delay_result(self, job):
        """Tell the external system the result of a call done by a job"""
        result_job = self.with_delay(
            description=self.env._("Result of %s", job.name), max_retries=MAX_RETRIES
        )._send_result_job(job.uuid)
        result_job.db_record().fastapi_endpoint_id = job.fastapi_endpoint_id

    @api.model
    def _send_result_job(self, job_uuid):
        """Send what the external system would read with the id of its call, at the
        time of the sending: an old result never replaces a new one"""
        job = self.env["queue.job"].search([("uuid", "=", job_uuid)])
        url = job and job._get_callback_url()
        if not url:
            return self.env._("Not sent: this callback URL is not used anymore.")
        result = job._get_fastapi_status()
        if result.state == PENDING:
            return self.env._("Not sent: the call is done again.")
        resource = job.records.sudo()
        callback = resource._find_callback(job.kwargs["values"], job.kwargs.get("keys"))
        target = {
            # Where the error is saved, unless the record was not created
            "id": callback.id if callback.url == url else False,
            "record": job.name,
            "url": url,
            "allowed_url": resource.allowed_callback_url,
            "profile": job.fastapi_endpoint_id.name,
        }
        if self._call_target(target, result.model_dump_json()):
            # The error may show the URL, with a password of the external system
            raise RetryableJobError(
                self.env._(
                    "Not accepted, see the last error of its callback URL, if any."
                )
            )
        return self.env._("Sent.")

    def _is_outdated(self, job):
        """A job that failed can be requeued after the next ones: its old values do
        not replace the ones already sent by the same action"""
        next_jobs = job.search(
            [
                ("fastapi_key", "=", job.fastapi_key),
                ("state", "=", DONE),
                ("id", ">", job.id),
            ]
        )
        action, *next_actions = [
            json.loads(args[0])["_action"] for args in (job + next_jobs).mapped("args")
        ]
        return action in next_actions

    @api.model
    def _get_headers(self):
        """The id is the same when a call is sent again: the external system can skip
        the ones it already has"""
        headers = super()._get_headers()
        job_uuid = self.env.context.get("job_uuid")
        return {**headers, "webhook-id": job_uuid} if job_uuid else headers

    @api.model
    def _get_gc_domain(self):
        """Not the ones of the calls that wait, or that can be requeued"""
        jobs = self.env["queue.job"].search(
            [("model_name", "=", self._name), ("state", "not in", [DONE, CANCELLED])]
        )
        callbacks = self.union(*(job.records for job in jobs))
        return super()._get_gc_domain() + [("id", "not in", callbacks.ids)]
