# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import json
from datetime import datetime, timedelta

from freezegun import freeze_time

from odoo.fields import Command
from odoo.tests.common import HttpCase, new_test_user, tagged
from odoo.tools import mute_logger

from .common import ApiProfileHttpCommon


@tagged("post_install", "-at_install")
class TestApiProfile(ApiProfileHttpCommon, HttpCase):
    def _get_logs(self):
        return self.env["fastapi.profile.log"].search(
            [("route", "=", "/test-vendor/v1/vendors")]
        )

    def test_01_create_then_search(self):
        """Create a vendor from the keys known by the external system, find it"""
        vendor = {
            "name": "API Vendor A",
            "code": "V-001",
            "type": "contact",
            "comment": "Not readable",
            "parent": {"ref": "HOLD-1"},
            "tags": [{"name": "API Vendor"}],
            "contacts": [
                {"name": "Contact 1", "tags": [{"name": "API Other"}]},
                {"name": "Contact 2"},
            ],
        }
        response = self._call(body=vendor)
        self.assertEqual(response.status_code, 201, response.text)
        partner = self.env["res.partner"].search([("ref", "=", "V-001")])
        self.assertEqual(partner.parent_id, self.parent)
        self.assertEqual(partner.category_id, self.tag_vendor)
        self.assertIn("Not readable", partner.comment)
        self.assertEqual(partner.create_uid, self.api_user)
        self.assertEqual(partner.child_ids.mapped("name"), ["Contact 1", "Contact 2"])
        result = response.json()
        # Aware date, for the caller to know it is UTC
        updated_at = datetime.fromisoformat(result.pop("updated_at"))
        self.assertEqual(updated_at.replace(tzinfo=None), partner.write_date)
        self.assertTrue(updated_at.tzinfo)
        # No id, and nothing else than the readable fields
        self.assertEqual(
            result,
            {
                "name": "API Vendor A",
                "code": "V-001",
                "type": "contact",
                "parent": {"ref": "HOLD-1", "name": "API Holding"},
                "tags": [{"name": "API Vendor"}],
                "contacts": [
                    {"name": "Contact 1", "tags": [{"name": "API Other"}]},
                    {"name": "Contact 2", "tags": []},
                ],
            },
        )
        # Same record from each kind of filter
        for params in (
            {"code": "V-001"},
            {"parent.ref": "HOLD-1"},
            {"parent.ref": "HOLD-1", "type": "contact", "name": "API Vendor A"},
            {"code": "V-001", "updated_at_gte": "2020-01-01T00:00:00+07:00"},
        ):
            page = self._call(params).json()
            self.assertEqual(page["count"], 1, params)
            self.assertEqual(page["items"][0]["code"], "V-001")
        page = self._call({"code": "V-001", "updated_at_lte": "2020-01-01"}).json()
        self.assertEqual(page, {"count": 0, "items": []})

    def test_02_search_domain_and_paging(self):
        """The domain always applies, pages do not overlap"""
        self.parent.copy({"name": "API Holding 2", "ref": "HOLD-2"})
        page = self._call().json()
        self.assertEqual(page["count"], 2)
        self.assertEqual([i["code"] for i in page["items"]], ["HOLD-1", "HOLD-2"])
        self.assertIsNone(page["items"][0]["parent"])
        page = self._call({"limit": 1, "offset": 1}).json()
        self.assertEqual(page["count"], 2)
        self.assertEqual([i["code"] for i in page["items"]], ["HOLD-2"])
        # Out of the domain
        self.assertEqual(self._call({"code": "HIDE-1"}).json()["count"], 0)

    def test_03_refused_values(self):
        """Anything not configured is refused, before reaching Odoo"""
        self._configure(self.resource, field_ids=[self._field("color", can_write=True)])
        for params in (
            {"comment": "x"},  # not searchable
            {"cod": "V-001"},  # misspelled: must not return everything
            {"parent.vat": "x"},  # not a lookup key
            {"limit": 51},
            {"type": "unknown"},
        ):
            self.assertEqual(self._call(params).status_code, 422, params)
        for body in (
            {"code": "V-002"},  # name is required
            {"name": "A", "vat": "x"},  # not configured
            {"name": "A", "updated_at": "2026-01-01"},  # read only
            {"name": "A", "type": "unknown"},
            {"name": "A", "parent": {}},
            {"name": "A", "parent": {"ref": None}},
            {"name": "A", "parent": {"ref": ""}},  # the partners without reference
            {"name": "A", "parent": {"vat": "x"}},
            {"name": "A", "parent": 5},
            {"name": "A", "contacts": [{"tags": []}]},
            {"name": "A", "color": 2**31},  # too large for the database
        ):
            self.assertEqual(self._call(body=body).status_code, 422, body)
        # Not JSON
        for key in (self.api_key, "wrong"):
            response = self.url_open(
                "/test-vendor/v1/vendors",
                data="{",
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                },
            )
            self.assertEqual(response.status_code, 422)
            self.assertIn("JSON decode error", response.text)
        self.assertFalse(self.env["res.partner"].search([("name", "=", "A")]))

    @mute_logger("odoo.http")
    def test_04_lookup_error_is_rolled_back_and_logged(self):
        """The error names the field as the caller knows it"""
        body = {
            "name": "API Vendor B",
            "contacts": [{"name": "C", "tags": [{"name": "Unknown"}]}],
        }
        response = self._call(body=body)
        self.assertEqual(response.status_code, 400)
        self.assertIn('\'tags\': {"name": "Unknown"}', response.json()["detail"])
        self.assertFalse(
            self.env["res.partner"].search([("name", "=", "API Vendor B")])
        )
        log = self._get_logs()
        self.assertEqual(log.status_code, 400)
        self.assertEqual((log.model, log.function_name), ("res.partner", "create"))
        self.assertEqual(json.loads(log.request), body)
        self.assertIn("Unknown", log.response)

    @mute_logger("odoo.http")
    def test_05_logs(self):
        self._call({"code": "HOLD-1"})
        self._call({"cod": "HOLD-1"})
        refused, done = self._get_logs()
        self.assertEqual((done.status_code, done.function_name), (200, "search"))
        self.assertEqual(done.request, "code=HOLD-1")
        self.assertEqual(json.loads(done.response)["count"], 1)
        self.assertEqual(refused.status_code, 422)
        # They hold values the other users may not read
        logs = refused | done
        self.assertEqual(logs.endpoint_id, self.profile)
        self.assertFalse(logs.with_user(self.api_user)._filtered_access("read"))
        admin = self.env.ref("base.user_admin")
        self.assertEqual(logs.with_user(admin)._filtered_access("read"), logs)
        # Not logged: anyone could fill the logs
        self._call({"code": "HOLD-1"}, key="wrong")
        self.assertEqual(len(self._get_logs()), 2)
        self._configure(self.profile, log_calls=False)
        self._call({"code": "HOLD-1"})
        self.assertEqual(len(self._get_logs()), 2)

    @mute_logger("odoo.http")
    def test_06_api_key(self):
        """A key opens one profile, as long as its user runs it"""
        self.assertEqual(self._call().status_code, 200)
        response = self.url_open("/test-vendor/v1/vendors")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers["WWW-Authenticate"], "Bearer")
        # Keys of the same user, for something else
        other = self.profile.copy({"root_path": "/test-vendor/v2"})
        rpc_key = (
            self.env["res.users.apikeys"]
            .with_user(self.api_user)
            .sudo()
            ._generate("rpc", "RPC", None)
        )
        for key in (other._generate_api_key(), rpc_key, "wrong"):
            self.assertEqual(self._call(key=key).status_code, 401)
        # The key of the profile is refused by the standard API
        response = self._call(body={"domain": []}, path="/json/2/res.partner/search")
        self.assertEqual(response.status_code, 401)
        # New user of the profile
        self.profile.user_id = self.env.ref("base.user_admin")
        self.assertEqual(self.profile.api_key_count, 0)
        self.assertEqual(self._call().status_code, 401)
        self.profile.user_id = self.api_user
        self.assertEqual(self.profile.api_key_count, 1)
        self.assertEqual(self._call().status_code, 200)
        self.profile.action_revoke_api_keys()
        self.assertEqual(self._call().status_code, 401)

    @mute_logger("odoo.http")
    def test_07_access_rights_are_the_limit(self):
        """The profile does not give more than the rights of its user"""
        self.api_user.group_ids -= self.env.ref("base.group_partner_manager")
        response = self._call(body={"name": "API Vendor C"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self._call().status_code, 200)

    @mute_logger("odoo.http")
    def test_08_change_of_configuration(self):
        """The routes and the documentation follow the configuration"""
        self.assertEqual(self.url_open("/test-vendor/v1/docs").status_code, 404)
        self._configure(self.profile, expose_doc_urls=True)
        schemas = self.url_open("/test-vendor/v1/openapi.json").json()["components"]
        properties = schemas["schemas"]["VendorsCreate"]["properties"]
        self.assertIn("comment", properties)
        self.assertNotIn("updated_at", properties)
        self._configure(self._get_line("code"), can_read=False)
        self.assertNotIn("code", self._call().json()["items"][0])
        comment = self._get_line("comment")
        self._configure(self.resource, field_ids=[Command.delete(comment.id)])
        response = self._call(body={"name": "A", "comment": "x"})
        self.assertEqual(response.status_code, 422)
        self._configure(self.resource, allow_create=False)
        self.assertEqual(self._call(body={"name": "A"}).status_code, 405)

    def test_09_online_once_saved(self):
        """Saved from the web client, the routes exist after the commit"""
        new_test_user(
            self.env,
            "api_admin",
            groups="base.group_system,fastapi.group_fastapi_manager",
        )
        self.authenticate("api_admin", "api_admin")
        vals = {
            "name": "Other System",
            "app": "profile",
            "root_path": "/test-other/v1",
            "user_id": self.api_user.id,
            "resource_ids": [Command.create(self._get_resource_vals())],
        }
        profile_id = self.make_jsonrpc_request(
            "/web/dataset/call_kw/fastapi.endpoint/create",
            {
                "model": "fastapi.endpoint",
                "method": "create",
                "args": [vals],
                "kwargs": {},
            },
        )
        key = self.env["fastapi.endpoint"].browse(profile_id)._generate_api_key()
        response = self._call(
            {"code": "HOLD-1"}, key=key, path="/test-other/v1/vendors"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 1)

    def test_10_old_logs(self):
        """Logs are deleted after the number of days of their profile"""
        Log = self.env["fastapi.profile.log"]
        Log._log_call(
            endpoint_id=self.profile.id,
            route="/test-vendor/v1/vendors",
            request='{"name": "A\0"}',
            response="{}",
            status_code=200,
        )
        log = self._get_logs()
        self.assertEqual(log.request, '{"name": "A"}')
        for log_days, age, is_kept in ((30, 29, True), (0, 99, True), (30, 31, False)):
            now = log.create_date + timedelta(days=age)
            with self.subTest(log_days=log_days, age=age), freeze_time(now):
                self.profile.log_days = log_days
                Log._gc_logs()
                self.assertEqual(bool(log.exists()), is_kept)

    @mute_logger("odoo.http", "odoo.sql_db")
    def test_11_constraint_of_the_database(self):
        """The logs hold the status given to the caller"""
        self._configure(self._get_line("name"), required=False)
        response = self._call(body={"code": "V-001", "type": "contact"})
        self.assertEqual(response.status_code, 400, response.text)
        log = self._get_logs()
        self.assertEqual(log.status_code, 400)
        self.assertIn("res_partner_check_name", log.response)
