# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import json
import os
from unittest.mock import patch

from freezegun import freeze_time
from psycopg2.errors import SerializationFailure

from odoo.tests.common import HttpCase, new_test_user, tagged
from odoo.tools import mute_logger

from odoo.addons.fastapi_profile.tests.common import URL, ApiProfileHttpCommon

from .common import JobCommon

RESOURCE_PATH = "/test-vendor/v1/vendors"


@tagged("post_install", "-at_install")
class TestCallJob(JobCommon, ApiProfileHttpCommon, HttpCase):
    """Calls of the external system, done by jobs when it asks for it"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.vendor = cls.parent.copy({"name": "API Vendor A", "ref": "V-001"})
        cls.new_vendor = {
            "name": "API Vendor B",
            "code": "V-002",
            "tags": [{"name": "API Vendor"}],
        }

    def _call_later(self, *args, prefer="respond-async", **kwargs):
        """Return the answer and the job, if any"""
        counter = self.job_counter()
        response = self._call(*args, headers={"Prefer": prefer}, **kwargs)
        return response, counter.search_created()

    def _update_later(self, name, code="V-001"):
        return self._call_later({"code": code}, body={"name": name}, method="PATCH")[1]

    def _archive_later(self, code="V-001"):
        path = f"{RESOURCE_PATH}/archive"
        return self._call_later({"code": code}, path=path, method="POST")[1]

    def _get_status(self, job, **kwargs):
        path = "/test-vendor/v1/jobs/status"
        return self._call({"id": job.uuid}, path=path, **kwargs)

    def _get_vendor(self, code):
        return self.env["res.partner"].search([("ref", "=", code)])

    def _patch_archive(self, **kwargs):
        return patch.object(
            self.env.registry["res.partner"], "action_archive", autospec=True, **kwargs
        )

    def test_01_create(self):
        """The external system does not wait for the record"""
        body = {**self.new_vendor, "parent": {"ref": "HOLD-1"}}
        response, job = self._call_later(body=body)
        self.assertEqual(response.status_code, 202, response.text)
        waiting = {
            "id": job.uuid,
            "state": "pending",
            "status_code": None,
            "response": None,
        }
        self.assertEqual(response.json(), waiting)
        self.assertEqual(response.headers["Preference-Applied"], "respond-async")
        self.assertFalse(self._get_vendor("V-002"))
        self.assertRecordValues(
            job,
            [
                {
                    "name": f'POST {RESOURCE_PATH} {{"code": "V-002"}}',
                    "state": "pending",
                    "channel": "root.fastapi_profile_call",
                    "user_id": self.api_user.id,
                    "company_id": self.api_user.company_id.id,
                    "fastapi_endpoint_id": self.profile.id,
                }
            ],
        )
        # It asks for the answer at the address it got
        location = response.headers["Location"]
        response = self._call(path=location)
        self.assertEqual((response.status_code, response.json()), (202, waiting))
        self._run_job(job)
        vendor = self._get_vendor("V-002")
        self.assertEqual(vendor.parent_id, self.parent)
        self.assertEqual(vendor.create_uid, self.api_user)
        response = self._call(path=location)
        self.assertEqual(response.status_code, 200)
        [record] = self._call({"code": "V-002"}).json()["items"]
        self.assertEqual(
            response.json(),
            {"id": job.uuid, "state": "done", "status_code": 201, "response": record},
        )

    @mute_logger("odoo.http", "odoo.sql_db")
    def test_02_same_answer(self):
        """The answer of a job is the one of a direct call, errors included"""
        self._configure(self._get_line("name"), required=False)
        self._configure(self._get_line("updated_at"), can_read=False)
        for status, method, path, code, body in (
            (201, "POST", "", None, {"name": "B", "code": "V-002"}),
            (201, "PUT", "", None, {"name": "C", "code": "V-003"}),
            (200, "PUT", "", None, {"name": "C", "code": "V-001"}),
            (200, "PATCH", "", "V-001", {"name": "D"}),
            (400, "PATCH", "", "V-001", {"parent": {"ref": "NOPE"}}),
            (400, "POST", "", None, {"code": "V-004"}),  # constraint of the database
            (404, "PATCH", "", "NOPE", {"name": "E"}),
            (409, "POST", "", None, {"name": "E", "code": "V-001"}),
            (200, "POST", "/archive", "V-001", None),
        ):
            with self.subTest(status=status, method=method, body=body):
                args = {"code": code} if code else None, body
                kwargs = {"path": f"{RESOURCE_PATH}{path}", "method": method}
                with self.env.cr.savepoint() as savepoint:
                    direct = self._call(*args, **kwargs)
                    savepoint.rollback()
                self.assertEqual(direct.status_code, status, direct.text)
                _response, job = self._call_later(*args, **kwargs)
                self._run_job(job)
                self.assertEqual(
                    self._get_status(job).json(),
                    {
                        "id": job.uuid,
                        "state": "done" if status < 400 else "failed",
                        "status_code": status,
                        "response": direct.json(),
                    },
                )

    @mute_logger("odoo.http")
    def test_03_unexpected_error(self):
        """The details are only for the administrators"""
        path = f"{RESOURCE_PATH}/archive"
        with self._patch_archive(side_effect=KeyError("secret")):
            direct = self._call({"code": "V-001"}, path=path, method="POST")
            job = self._archive_later()
            self._run_job(job)
        self.assertEqual(job.state, "failed")
        self.assertEqual(job.exc_message, "secret")
        # The user of the profile may have the address of the external system
        followers = job.message_partner_ids
        self.assertIn(self.env.ref("base.partner_admin"), followers)
        self.assertNotIn(self.api_user.partner_id, followers)
        status = self._get_status(job).json()
        self.assertEqual(status["status_code"], direct.status_code)
        self.assertEqual(status["response"], direct.json())
        self.assertNotIn("secret", direct.text)

    @mute_logger("odoo.http")
    def test_04_refused_at_once(self):
        """The key and the format of a call are checked before"""
        for status, body, kwargs in (
            (401, {"name": "B"}, {"key": "wrong"}),
            (422, {"name": "B", "unknown": 1}, {}),
            (422, {}, {}),
        ):
            with self.subTest(status=status, body=body):
                response, job = self._call_later(body=body, **kwargs)
                self.assertEqual(response.status_code, status)
                self.assertFalse(job)

    @mute_logger("odoo.addons.queue_job.utils")
    def test_05_direct_calls(self):
        """The other calls are done at once"""
        response, job = self._call_later(
            body={"name": "B", "code": "V-002"}, prefer="Respond-Async, wait=10"
        )
        self.assertEqual((response.status_code, len(job)), (202, 1))
        response, job = self._call_later(
            body={"name": "B", "code": "V-003"}, prefer="return=minimal"
        )
        self.assertEqual((response.status_code, len(job)), (201, 0))
        # Its answer is needed at once
        response, job = self._call_later({"code": "V-001"})
        self.assertEqual((response.status_code, len(job)), (200, 0))
        # Without jobs on this server
        with patch.dict(os.environ, {"QUEUE_JOB__NO_DELAY": "1"}):
            response, job = self._call_later(body={"name": "B", "code": "V-004"})
        self.assertEqual((response.status_code, len(job)), (201, 0))

    @freeze_time("2027-01-15 08:00:00")
    @mute_logger("odoo.http")
    def test_06_order(self):
        """The calls on a record are done in their order, whatever the workers do"""
        _response, create = self._call_later(body=self.new_vendor)
        archive = self._archive_later("V-002")
        self._run_job(archive)
        self.assertEqual((archive.state, archive.retry), ("pending", 0))
        self.assertEqual(self._get_delay(archive), 1)
        self.assertEqual(self._get_status(archive).status_code, 202)
        # The other records do not wait
        job = self._update_later("C")
        self._run_job(job)
        self.assertEqual((job.state, self.vendor.name), ("done", "C"))
        self._run_job(create)
        self.assertTrue(self._get_vendor("V-002"))
        self._run_job(archive)
        self.assertEqual(archive.state, "done")
        self.assertFalse(self._get_vendor("V-002"))
        # A call that is refused does not stop the next ones
        _response, refused = self._call_later(body={"name": "D", "code": "V-001"})
        job = self._update_later("D")
        self._run_job(refused)
        self.assertEqual(refused.state, "failed")
        self._run_job(job)
        self.assertEqual((job.state, self.vendor.name), ("done", "D"))
        # Without key, nothing tells it is the same record
        jobs = [self._call_later(body={"name": "E"})[1] for _i in range(2)]
        self.assertFalse(jobs[1].fastapi_key)
        self._run_job(jobs[1])
        self.assertEqual(jobs[1].state, "done")

    @freeze_time("2027-01-15 08:00:00")
    def test_07_changed_by_another_user(self):
        """Odoo tries again later, as for a direct call"""
        job = self._archive_later()
        with self._patch_archive(side_effect=SerializationFailure):
            self._run_job(job)
        self.assertEqual(job.state, "pending")
        self.assertEqual(self._get_delay(job), 5)
        self.assertEqual(self._get_status(job).json()["state"], "pending")
        self._run_job(job)
        self.assertEqual(job.state, "done")
        self.assertFalse(self.vendor.active)

    @mute_logger("odoo.http")
    def test_08_requeue(self):
        """An administrator fixes Odoo, the external system has nothing to do"""
        _response, job = self._call_later(
            {"code": "V-001"}, body={"parent": {"ref": "HOLD-2"}}, method="PATCH"
        )
        self._run_job(job)
        self.assertIn("HOLD-2", job.exc_message)
        self.assertEqual(self._get_status(job).json()["state"], "failed")
        parent = self.parent.copy({"ref": "HOLD-2"})
        job.requeue()
        self.assertEqual(self._get_status(job).json()["state"], "pending")
        self._run_job(job)
        self.assertEqual(self.vendor.parent_id, parent)
        status = self._get_status(job).json()
        self.assertEqual((status["state"], status["status_code"]), ("done", 200))
        # Or does the work without the job
        for method, state in (
            ("button_done", "done"),
            ("button_cancelled", "cancelled"),
        ):
            job = self._archive_later()
            getattr(job, method)()
            self.assertEqual(
                self._get_status(job).json(),
                {
                    "id": job.uuid,
                    "state": state,
                    "status_code": None,
                    "response": None,
                },
            )

    @mute_logger("odoo.http")
    def test_09_configuration_of_the_profile(self):
        """It may change while a call waits"""
        for record, field in (
            (self.profile, "active"),
            (self.resource, "allow_update"),
        ):
            with self.subTest(field=field):
                job = self._update_later(field)
                self._configure(record, **{field: False})
                self._run_job(job)
                self.assertEqual(job.state, "failed")
                self.assertIn("anymore", job.exc_message)
                self.assertNotEqual(self.vendor.name, field)
                self._configure(record, **{field: True})
                job.requeue()
                self._run_job(job)
                self.assertEqual(self.vendor.name, field)
        # A name that is not used anymore is not ignored: the key would match another
        # record, and a value would be lost
        self.parent.active = False  # one record is left
        name, code = self._get_line("name"), self._get_line("code")
        for method, key, body, line, vals in (
            ("PATCH", "V-999", {"name": "Z"}, code, {"alias": "number"}),
            ("PATCH", "V-999", {"name": "Z"}, code, {"is_key": False}),
            ("PUT", None, {"name": "Z", "code": "V-999"}, code, {"is_key": False}),
            ("PATCH", "V-001", {"name": "Z"}, name, {"alias": "label"}),
            ("PATCH", "V-001", {"name": "Z"}, name, {"can_write": False}),
        ):
            with self.subTest(method=method, vals=vals):
                params = {"code": key} if key else None
                _response, job = self._call_later(params, body=body, method=method)
                old_vals = {field: line[field] for field in vals}
                self._configure(line, **vals)
                self._run_job(job)
                self.assertEqual(job.state, "failed")
                self.assertIn("anymore", job.exc_message)
                self.assertNotEqual(self.vendor.name, "Z")
                self._configure(line, **old_vals)
        self.parent.active = True
        # The company, the user and its rights are the ones of the profile
        company = self.env["res.company"].create({"name": "API Company"})
        self.api_user.company_ids |= company
        job = self._archive_later()
        self._configure(self.profile, company_id=company.id)
        with self._patch_archive(return_value=True) as archive:
            self._run_job(job)
        [vendor] = archive.call_args.args
        self.assertEqual(vendor.env.companies, company)
        job = self._archive_later()
        self.api_user.group_ids -= self.env.ref("base.group_partner_manager")
        self._run_job(job)
        self.assertEqual(self._get_status(job).json()["status_code"], 403)
        self.profile.user_id = self.env.ref("base.user_admin")
        job.requeue()
        self._run_job(job)
        self.assertEqual(self.vendor.write_uid, self.profile.user_id)
        # What is deleted cannot be used
        for records in (self.resource.action_ids, self.resource):
            job.requeue()
            records.unlink()
            self._run_job(job)
            self.assertIn("anymore", job.exc_message)

    def test_10_action_with_commits(self):
        """The jobs refuse them, but with *Allow Commit*"""

        def archive_and_commit(partners):
            partners.active = False
            partners.env.cr.commit()
            return True

        function = self.env.ref("fastapi_profile_queue.queue_job_function_call")
        for allow_commit, state in ((False, "failed"), (True, "done")):
            with self.subTest(allow_commit=allow_commit):
                function.allow_commit = allow_commit
                job = self._archive_later()
                with self._patch_archive(side_effect=archive_and_commit):
                    self._run_job(job)
                self.assertEqual(job.state, state, job.exc_info)
                self.assertNotEqual(self.vendor.active, allow_commit)
        self.assertEqual(self._get_status(job).json()["response"]["code"], "V-001")

    @mute_logger("odoo.http")
    def test_11_status_of_its_own_jobs(self):
        job = self._archive_later()
        self.assertEqual(self._get_status(job, key="wrong").status_code, 401)
        other = self.profile.copy({"root_path": "/test-vendor/v2"})
        self._configure(other)
        response = self._call(
            {"id": job.uuid},
            path="/test-vendor/v2/jobs/status",
            key=other._generate_api_key(),
        )
        self.assertEqual(response.status_code, 404)
        # Nor the ones of the callbacks, nor the ones of other modules
        counter = self.job_counter()
        env = self.env(context=dict(self.env.context, queue_job__no_delay=False))
        env["fastapi.profile.callback"].create(
            {
                "resource_id": self.resource.id,
                "res_model": self.vendor._name,
                "res_id": self.vendor.id,
                "url": URL,
            }
        )._delay_call("{}")
        env["res.partner"].with_delay().action_archive()
        jobs = counter.search_created()
        self.assertEqual(len(jobs), 2)
        for job in jobs:
            self.assertEqual(self._get_status(job).status_code, 404)

    def test_12_logs(self):
        """The call is logged when it is received, not each question about it"""
        body = {"name": "B", "code": "V-002"}
        _response, job = self._call_later(body=body)
        self._get_status(job)
        log = self.env["fastapi.profile.log"].search(
            [("endpoint_id", "=", self.profile.id)]
        )
        self.assertRecordValues(
            log,
            [{"route": RESOURCE_PATH, "function_name": "create", "status_code": 202}],
        )
        self.assertEqual(json.loads(log.request), body)
        self.assertEqual(json.loads(log.response)["id"], job.uuid)

    def test_13_documentation(self):
        self._configure(self.resource, allow_attachments=True)
        self._configure(self.profile, expose_doc_urls=True)
        docs = self.url_open("/test-vendor/v1/openapi.json").json()["paths"]
        for path, method, is_expected in (
            ("/vendors", "post", True),
            ("/vendors", "put", True),
            ("/vendors", "patch", True),
            ("/vendors/archive", "post", True),
            ("/vendors", "get", False),
            ("/vendors/attachments", "post", False),
        ):
            with self.subTest(path=path, method=method):
                call = docs[path][method]
                params = [param["name"] for param in call["parameters"]]
                self.assertEqual("prefer" in params, is_expected)
                self.assertEqual("202" in call["responses"], is_expected)
        self.assertIn("get", docs["/jobs/status"])

    def test_14_job_manager(self):
        """The managers of the job queue may have no access to the profiles"""
        job = self._update_later("B")
        manager = new_test_user(
            self.env,
            "fastapi_call_manager",
            groups="base.group_user,queue_job.group_queue_job_manager",
        )
        job.with_user(manager).button_cancelled()
        job.with_user(manager).requeue()
        self._run_job(job)
        self.assertEqual((job.state, self.vendor.name), ("done", "B"))
