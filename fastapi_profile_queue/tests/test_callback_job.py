# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import json
from datetime import timedelta
from unittest.mock import patch

import requests
from freezegun import freeze_time

from odoo import SUPERUSER_ID, fields
from odoo.tests.common import TransactionCase, new_test_user, tagged
from odoo.tools import mute_logger

from odoo.addons.fastapi_profile.tests.common import (
    ALLOWED_URL,
    URL,
    ApiProfileCallbackCommon,
)
from odoo.addons.queue_job.exception import FailedJobError, RetryableJobError
from odoo.addons.queue_job.job import Job

from .common import JobCommon

LOGGER = "odoo.addons.fastapi_profile.models.fastapi_profile_callback"


@tagged("post_install", "-at_install")
@freeze_time("2027-01-15 08:00:00")
class TestCallbackJob(JobCommon, ApiProfileCallbackCommon, TransactionCase):
    """The external system is called by jobs, saved with the changes of the record"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # The error of a call is saved with another cursor
        cls.enterClassContext(cls.registry_test_mode())

    def _change_record(self, records=None):
        """Jobs saved when the webhook action runs"""
        counter = self.job_counter()
        self._run_action(records, queue_job__no_delay=False)
        return counter.search_created().sorted("id")

    def _run_job(self, job, status=200, **kwargs):
        """Return the call sent, if any. Without the rollback of the job runner: in a
        test, it would undo the error saved with another cursor."""
        runner = Job.load(self.env, job.uuid)
        runner.set_started()
        runner.store()
        answer = self._get_answer(status)
        with patch("requests.post", return_value=answer, **kwargs) as post:
            try:
                runner.perform()
                runner.set_done()
            except RetryableJobError as error:
                runner.postpone(result=str(error), seconds=error.seconds)
                runner.set_pending(reset_retry=False)
            except FailedJobError as error:
                runner.set_failed(exc_message=str(error))
        runner.store()
        self.env.invalidate_all()
        return post.call_args

    def _get_failed_job(self):
        """The external system never accepted the call"""
        job = self._change_record()
        job.retry = job.max_retries - 1
        self._run_job(job, status=500)
        self.assertEqual(job.state, "failed")
        return job

    def test_01_job_saved_with_the_change(self):
        self.assertFalse(self._change_record())  # nobody asked for it
        self._set_url(URL)
        self.env.cr.postcommit.clear()
        with patch("requests.post") as post:
            job = self._change_record()
            self.env.cr.postcommit.run()
            post.assert_not_called()
        self.assertRecordValues(
            job,
            [
                {
                    "name": "Callback of API Vendor A",
                    "state": "pending",
                    "channel": "root.fastapi_profile_callback",
                    "max_retries": 28,
                    "user_id": SUPERUSER_ID,
                    "fastapi_endpoint_id": self.profile.id,
                }
            ],
        )
        self.assertEqual(job.records, self._get_callback())
        # Each external system has its own job
        other = self.profile.copy()
        self._set_url(f"{ALLOWED_URL}/other", other.resource_ids)
        jobs = self._change_record()
        self.assertEqual(jobs.fastapi_endpoint_id, self.profile | other)
        self.assertEqual(len(jobs), 2)
        other.active = False
        self.assertEqual(len(self._change_record()), 1)

    def test_02_new_record(self):
        """An automation rule can run before the URL of a new record is saved"""
        self.env.cr.postcommit.clear()
        self.assertFalse(self._change_record())
        self._set_url(URL)
        counter = self.job_counter()
        with patch("requests.post") as post:
            self.env.cr.postcommit.run()
            post.assert_not_called()
        job = counter.search_created()
        self.assertEqual(job.fastapi_endpoint_id, self.profile)
        self.assertEqual(self._run_job(job).args, (URL,))

    def test_03_call(self):
        self._set_url(URL)
        job = self._change_record()
        self.vendor.ref = "V-002"
        call = self._run_job(job)
        self.assertEqual(call.args, (URL,))
        self.assertEqual(call.kwargs["timeout"], 10)
        self.assertEqual(
            call.kwargs["headers"],
            {"Content-Type": "application/json", "webhook-id": job.uuid},
        )
        # As it was when it changed
        self.assertEqual(json.loads(call.kwargs["data"])["ref"], "V-001")
        self.assertEqual(job.state, "done")
        self.assertRecordValues(
            self._get_callback(),
            [{"last_call_date": fields.Datetime.now(), "last_error": False}],
        )

    @mute_logger(LOGGER)
    def test_04_call_again(self):
        self._set_url(URL)
        job = self._change_record()
        minute, hour = 60, 3600
        for delay, kwargs in (
            (minute, {"status": 500}),
            (5 * minute, {"status": 404}),
            (15 * minute, {"side_effect": requests.ReadTimeout()}),
            (hour, {"side_effect": requests.ConnectionError(f"No route: {URL}")}),
            (hour, {"status": 500}),
        ):
            with self.subTest(retry=job.retry, kwargs=kwargs):
                call = self._run_job(job, **kwargs)
                self.assertEqual(call.kwargs["headers"]["webhook-id"], job.uuid)
                self.assertEqual(job.state, "pending")
                self.assertEqual(self._get_delay(job), delay)
                self.assertTrue(self._get_callback().last_error)
                self.assertNotIn("token", job.result)
        self._run_job(job)
        self.assertEqual(job.state, "done")
        self.assertFalse(self._get_callback().last_error)
        # Not forever
        job = self._get_failed_job()
        self.assertIn("Not accepted", job.exc_message)
        self.assertNotIn("token", job.exc_message)

    @mute_logger(LOGGER)
    def test_05_order(self):
        """An old value never replaces a new one in the external system"""
        self._set_url(URL)
        first = self._change_record()
        self.vendor.ref = "V-002"
        second = self._change_record()
        third = self._change_record()
        # Run at the same time by other workers: each one waits for its turn
        for job, delay in ((second, 1), (third, 2)):
            self.assertFalse(self._run_job(job))
            self.assertEqual((job.state, job.retry), ("pending", 0))
            self.assertEqual(self._get_delay(job), delay)
        # The external system is down when the record changes
        self._run_job(first, status=500)
        self.assertFalse(self._run_job(second))
        self.assertEqual(second.eta, first.eta + timedelta(seconds=1))
        # The other records do not wait
        other = self.vendor.copy({"ref": "V-003"})
        self._set_url(URL, record=other)
        self.assertTrue(self._run_job(self._change_record(other)))
        for job, ref in ((first, "V-001"), (second, "V-002"), (third, "V-002")):
            call = self._run_job(job)
            self.assertEqual(json.loads(call.kwargs["data"])["ref"], ref)
        # A call that is given up does not stop the next ones
        first, second = self._change_record(), self._change_record()
        first.retry = first.max_retries - 1
        self._run_job(first, status=500)
        self.assertEqual(first.state, "failed")
        self.assertTrue(self._run_job(second))

    @mute_logger(LOGGER)
    def test_06_requeue(self):
        """The administrator sends again the calls that failed"""
        self._set_url(URL)
        job = self._get_failed_job()
        job.requeue()
        self.assertTrue(self._run_job(job))
        self.assertEqual(job.state, "done")
        # Too late, the external system has newer values
        job = self._get_failed_job()
        self.assertTrue(self._run_job(self._change_record()))
        job.requeue()
        self.assertFalse(self._run_job(job))
        self.assertEqual(job.state, "done")
        self.assertIn("newer values", job.result)
        # Another action may send other values
        job = self._get_failed_job()
        self.webhook = self.webhook.copy()
        self.assertTrue(self._run_job(self._change_record()))
        job.requeue()
        self.assertTrue(self._run_job(job))

    @mute_logger(LOGGER)
    def test_07_url_not_used_anymore(self):
        """The configuration, or the external system, changes while the job waits"""
        self._set_url(URL)
        job = self._change_record()
        self.resource.allowed_callback_url = "https://caller.example.com/new"
        self.assertFalse(self._run_job(job))
        self.assertEqual(job.state, "pending")
        self.assertIn("anymore", self._get_callback().last_error)
        self.resource.allowed_callback_url = ALLOWED_URL
        self.assertTrue(self._run_job(job))
        # The administrator stops the calls
        for record, field in (
            (self.profile, "active"),
            (self.resource, "allowed_callback_url"),
        ):
            with self.subTest(field=field):
                job = self._change_record()
                value = record[field]
                record[field] = False
                self.assertFalse(self._change_record())
                self.assertFalse(self._run_job(job))
                self.assertEqual(job.state, "done")
                self.assertIn("Not sent", job.result)
                record[field] = value
        # The external system does not want them anymore
        job = self._change_record()
        self._set_url(None)
        self.assertFalse(self._run_job(job))
        self.assertEqual(job.state, "done")
        self.assertIn("Not sent", job.result)

    @mute_logger(LOGGER)
    def test_08_deleted_record(self):
        """The call about the deletion is sent, even after the daily clean-up"""
        Callback = self.env["fastapi.profile.callback"]
        self._set_url(URL)
        job = self._change_record()
        self.vendor.unlink()
        Callback._gc_deleted_records()
        job.retry = job.max_retries - 1
        self.assertTrue(self._run_job(job, status=500))
        self.assertEqual(job.state, "failed")
        Callback._gc_deleted_records()
        job.requeue()
        self.assertTrue(self._run_job(job))
        self.assertEqual(job.state, "done")
        Callback._gc_deleted_records()
        self.assertFalse(self._get_callback())

    def test_09_job_manager(self):
        """The managers of the job queue do not see the URL, with its password"""
        self._set_url(URL)
        job = self._change_record()
        manager = new_test_user(
            self.env,
            "fastapi_job_manager",
            groups="base.group_user,queue_job.group_queue_job_manager",
        )
        job_as_manager = job.with_user(manager)
        self.assertNotIn(ALLOWED_URL, str(job_as_manager.read()))
        # But they can open the record
        action = job_as_manager.open_related_action()
        self.assertEqual(action["res_model"], self.vendor._name)
        self.assertEqual(action["res_id"], self.vendor.id)
        job_as_manager.button_cancelled()
        self.assertEqual(job.state, "cancelled")
        job_as_manager.requeue()
        self.assertEqual(job.state, "pending")
        self.assertTrue(self._run_job(job))

    def test_10_without_delay(self):
        """Without jobs, e.g. in the tests of other modules, as fastapi_profile"""
        self._set_url(URL)
        self.env.cr.postcommit.clear()
        counter = self.job_counter()
        with patch("requests.post", return_value=self._get_answer()) as post:
            self._run_action(queue_job__no_delay=True)
            post.assert_not_called()
            self.env.cr.postcommit.run()
        self.assertNotIn("webhook-id", post.call_args.kwargs["headers"])
        self.assertFalse(counter.search_created())
