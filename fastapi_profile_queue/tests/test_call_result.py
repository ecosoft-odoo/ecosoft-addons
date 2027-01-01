# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import json
from contextlib import suppress
from unittest.mock import patch

from freezegun import freeze_time
from psycopg2.errors import SerializationFailure

from odoo import SUPERUSER_ID
from odoo.tests.common import TransactionCase, new_test_user, tagged
from odoo.tools import mute_logger

from odoo.addons.fastapi_profile.tests.common import (
    ALLOWED_URL,
    URL,
    ApiProfileCallbackCommon,
)
from odoo.addons.queue_job.exception import RetryableJobError
from odoo.addons.queue_job.job import Job

from .common import JobCommon

CALL_URL = f"{ALLOWED_URL}/calls?token=abc"


@tagged("post_install", "-at_install")
@freeze_time("2027-01-15 08:00:00")
class TestCallResult(JobCommon, ApiProfileCallbackCommon, TransactionCase):
    """The external system is told when a call done by a job ends"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # The job runner saves the errors with another cursor
        cls.enterClassContext(cls.registry_test_mode())
        cls.env = cls.env(context=dict(cls.env.context, queue_job__no_delay=False))
        cls.resource = cls.resource.with_env(cls.env)
        cls.resource.send_job_result = True

    def _delay(self, function, **kwargs):
        resource = self.resource.with_user(self.api_user)
        spec = self.resource._get_spec()
        return resource._delay_call("CALL", function, spec, **kwargs)

    def _create_later(self, **values):
        values = {"name": "B", "code": "V-002", "callback_url": CALL_URL, **values}
        return self._delay("_create_record", values=values)

    def _archive_later(self, code="V-001"):
        return self._delay(
            "_run_action", keys={"code": code}, action="archive", values={}
        )

    def _patch_archive(self, **kwargs):
        return patch.object(
            self.env.registry["res.partner"], "action_archive", autospec=True, **kwargs
        )

    def _end_job(self, job):
        """Run the job of a call, return the one telling its result, if any"""
        counter = self.job_counter()
        self._run_job(job)
        return counter.search_created()

    def _send(self, job, status=200):
        """Return the call sent, if any"""
        answer = self._get_answer(status)
        with patch("requests.post", return_value=answer) as post:
            self._run_job(job)
        return post.call_args

    def _check_sent(self, result_job, job, url=CALL_URL):
        """The external system gets what it would read with the id of its call"""
        call = self._send(result_job)
        self.assertEqual(result_job.state, "done", result_job.exc_info)
        self.assertEqual(call.args, (url,))
        self.assertEqual(call.kwargs["headers"]["webhook-id"], result_job.uuid)
        payload = json.loads(call.kwargs["data"])
        self.assertEqual(payload, job._get_fastapi_status().model_dump())
        self.assertEqual(payload["id"], job.uuid)
        return payload

    def test_01_done(self):
        job = self._create_later()
        result_job = self._end_job(job)
        self.assertRecordValues(
            result_job,
            [
                {
                    "name": f"Result of {job.name}",
                    "state": "pending",
                    "channel": "root.fastapi_profile_callback",
                    "max_retries": 28,
                    "user_id": SUPERUSER_ID,
                    "fastapi_endpoint_id": self.profile.id,
                }
            ],
        )
        payload = self._check_sent(result_job, job)
        self.assertEqual((payload["state"], payload["status_code"]), ("done", 201))
        self.assertEqual(payload["response"]["code"], "V-002")

    @mute_logger("odoo.http")
    def test_02_failed(self):
        """No record is created, the external system is told why"""
        job = self._create_later(code="V-001")
        payload = self._check_sent(self._end_job(job), job)
        self.assertEqual((payload["state"], payload["status_code"]), ("failed", 409))
        self.assertIn("already exists", payload["response"]["detail"])
        # The details of an unexpected error are only for the administrators
        self._set_url(URL)
        job = self._archive_later()
        with self._patch_archive(side_effect=KeyError("secret")):
            result_job = self._end_job(job)
        payload = self._check_sent(result_job, job, URL)
        self.assertEqual(payload["status_code"], 500)
        self.assertNotIn("secret", str(payload))

    def test_03_url_of_the_record(self):
        """An action has no callback URL, the one of its record is used"""
        self.assertFalse(self._end_job(self._archive_later()))
        self.assertFalse(self.vendor.active)
        self.vendor.active = True
        self._set_url(URL)
        job = self._archive_later()
        payload = self._check_sent(self._end_job(job), job, URL)
        self.assertEqual(payload["state"], "done")
        # Also when the record is not found by a search anymore
        self.assertFalse(self.vendor.active)
        # The one of another record, or of another profile, is not used
        values = {"name": "B", "code": "V-002"}
        job = self._delay("_create_record", values=values)
        self.assertFalse(self._end_job(job))
        self.vendor.active = True
        self.resource = self.profile.copy().resource_ids.with_env(self.env)
        self.assertTrue(self.resource.send_job_result)
        self.assertFalse(self._end_job(self._archive_later()))

    @mute_logger("odoo.http")
    def test_04_nobody_to_tell(self):
        # Only when the profile says so
        self.resource.send_job_result = False
        job = self._create_later()
        self.assertFalse(self._end_job(job))
        self.assertEqual(job.state, "done")
        self.resource.send_job_result = True
        # Refused because of its address: it must not be called
        job = self._create_later(callback_url="https://other.example.com")
        self.assertFalse(self._end_job(job))
        self.assertEqual(job.state, "failed")
        self._set_url(URL)
        job = self._delay(
            "_update_record",
            keys={"code": "V-001"},
            values={"name": "C", "callback_url": None},
        )
        self.assertFalse(self._end_job(job))
        self.assertEqual(job.state, "done")

    @mute_logger("odoo.http")
    def test_05_configuration_changed(self):
        """The state of the job is saved, whatever the profile became"""
        self._set_url(URL)
        code = self._get_line("code")
        for record, vals in (
            (code, {"alias": "number"}),
            (self.profile, {"active": False}),
            (self.resource, {"allowed_callback_url": False}),
        ):
            with self.subTest(vals=vals):
                job = self._archive_later()
                old_vals = {name: record[name] for name in vals}
                record.write(vals)
                self.assertFalse(self._end_job(job))
                self.assertIn(job.state, ("done", "failed"))
                record.write(old_vals)
                self.vendor.active = True
        # Between the end of the call and the sending
        result_job = self._end_job(self._create_later())
        self.resource.allowed_callback_url = False
        self.assertFalse(self._send(result_job))
        self.assertIn("Not sent", result_job.result)
        self.resource.allowed_callback_url = ALLOWED_URL
        job = self._create_later(code="V-003")
        self.resource.unlink()
        self.assertFalse(self._end_job(job))
        self.assertEqual(job.state, "failed")

    @mute_logger("odoo.addons.fastapi_profile.models.fastapi_profile_callback")
    def test_06_send_again(self):
        job = self._create_later()
        result_job = self._end_job(job)
        vendor = self.env["res.partner"].search([("ref", "=", "V-002")])
        self.assertEqual(self._get_callback(vendor).url, CALL_URL)
        # The reason is with the address of the record. Without the job runner nor
        # assertRaises: in a test, their rollback would undo it.
        runner = Job.load(self.env, result_job.uuid)
        with (
            patch("requests.post", return_value=self._get_answer(500)),
            suppress(RetryableJobError),
        ):
            runner.perform()
        self.env.invalidate_all()
        self.assertIn("500", self._get_callback(vendor).last_error)
        self.assertTrue(self._send(result_job, status=500))
        self.assertEqual(result_job.state, "pending")
        self.assertEqual(self._get_delay(result_job), 60)
        for value in (result_job.name, result_job.result, str(result_job.args)):
            self.assertNotIn("token", value)
        self._check_sent(result_job, job)

    @mute_logger("odoo.http")
    def test_07_requeue(self):
        """The external system is told again when an administrator fixes Odoo"""
        job = self._create_later(parent={"ref": "HOLD-2"})
        first = self._end_job(job)
        self.parent.copy({"ref": "HOLD-2"})
        job.requeue()
        # Too late to tell the error
        self.assertFalse(self._send(first))
        self.assertIn("done again", first.result)
        payload = self._check_sent(self._end_job(job), job)
        self.assertEqual(payload["state"], "done")

    def test_08_not_ended(self):
        """Odoo tries again later by itself"""
        self._set_url(URL)
        job = self._archive_later()
        with self._patch_archive(side_effect=SerializationFailure):
            self.assertFalse(self._end_job(job))
        self.assertEqual(job.state, "pending")
        self.assertEqual(len(self._end_job(job)), 1)

    def test_09_job_manager(self):
        """The managers of the job queue may have no access to the profiles"""
        manager = new_test_user(
            self.env,
            "fastapi_result_manager",
            groups="base.group_user,queue_job.group_queue_job_manager",
        )
        for method, state in (
            ("button_done", "done"),
            ("button_cancelled", "cancelled"),
        ):
            with self.subTest(method=method):
                job = self._create_later(code=state)
                counter = self.job_counter()
                getattr(job.with_user(manager), method)()
                payload = self._check_sent(counter.search_created(), job)
                self.assertEqual(payload["state"], state)
