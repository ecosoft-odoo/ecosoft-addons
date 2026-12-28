# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import json
from unittest.mock import patch

import requests

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Command
from odoo.tests import Form
from odoo.tests.common import HttpCase, new_test_user, tagged
from odoo.tools import mute_logger

from ..models.fastapi_profile_callback import get_allowed_url
from .common import ApiProfileHttpCommon

ALLOWED_URL = "https://caller.example.com/odoo"
URL = f"{ALLOWED_URL}/vendors/1?token=abc"
LOGGER = "odoo.addons.fastapi_profile.models.fastapi_profile_callback"


@tagged("post_install", "-at_install")
class TestApiCallback(ApiProfileHttpCommon, HttpCase):
    """Address given by the caller, called by the webhook action of Odoo"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        IrFields = cls.env["ir.model.fields"]
        cls.webhook = cls.env["ir.actions.server"].create(
            {
                "name": "Call the caller",
                "model_id": cls.env["ir.model"]._get_id("res.partner"),
                "state": "webhook",
                "webhook_to_callback": True,
                "webhook_field_ids": [
                    Command.set(IrFields._get("res.partner", "ref").ids)
                ],
            }
        )
        cls.vendor = cls.env["res.partner"].create(
            {
                "name": "API Vendor A",
                "ref": "V-001",
                "category_id": [Command.set(cls.tag_vendor.ids)],
            }
        )

    @classmethod
    def _get_resource_vals(cls):
        return {**super()._get_resource_vals(), "allowed_callback_url": ALLOWED_URL}

    def _get_callback(self, record=None):
        record = record or self.vendor
        return self.env["fastapi.profile.callback"].search(
            [("res_model", "=", record._name), ("res_id", "=", record.id)]
        )

    def _set_url(self, url, resource=None, record=None):
        spec = (resource or self.resource)._get_spec()
        record = record or self.vendor
        self.env["fastapi.profile.callback"]._set_url(spec, record, url)

    def _run_webhook(self, status=200, headers=None, records=None, **kwargs):
        """Calls sent once the transaction is saved"""
        answer = requests.Response()
        answer.status_code = status
        answer.headers.update(headers or {})
        records = records or self.vendor
        action = self.webhook.with_context(
            active_model="res.partner", active_ids=records.ids
        )
        self.env.cr.postcommit.clear()  # the routes of the profile
        with patch("requests.post", return_value=answer, **kwargs) as post:
            action.run()
            post.assert_not_called()
            self.env.cr.postcommit.run()
        self.env.invalidate_all()
        return post.call_args_list

    def test_01_set_url(self):
        body = {"name": "API Vendor B", "code": "V-002", "callback_url": URL}
        response = self._call(body={**body, "tags": [{"name": "API Vendor"}]})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertNotIn("callback_url", response.json())
        vendor = self.env["res.partner"].search([("ref", "=", "V-002")])
        self.assertEqual(self._get_callback(vendor).url, URL)
        key = {"code": "V-002"}
        for method, params, values, expected in (
            ("PATCH", key, {"name": "B"}, URL),
            ("PATCH", key, {"callback_url": f"{URL}&v=2"}, f"{URL}&v=2"),
            ("PUT", None, {**key, "name": "B", "callback_url": URL}, URL),
            ("PUT", None, {**key, "name": "C"}, URL),
            ("PATCH", key, {"callback_url": None}, False),
        ):
            with self.subTest(method=method, values=values):
                response = self._call(params, body=values, method=method)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(self._get_callback(vendor).url, expected)

    @mute_logger("odoo.http")
    def test_02_url_refused(self):
        for status, url in (
            (422, "caller.example.com/odoo"),
            (422, "ftp://caller.example.com/odoo"),
            (400, "https://other.example.com/odoo"),
            (400, "https://caller.example.com/other"),
        ):
            body = {"name": "B", "code": "V-002", "callback_url": url}
            with self.subTest(url=url):
                self.assertEqual(self._call(body=body).status_code, status)
                self.assertFalse(
                    self.env["res.partner"].search_count([("ref", "=", "V-002")])
                )
        # Not a value of the resource without allowed address
        self._configure(self.resource, allowed_callback_url=False)
        body = {"name": "B", "code": "V-002", "callback_url": URL}
        self.assertEqual(self._call(body=body).status_code, 422)
        # Nor for a user who cannot change the record
        user = new_test_user(self.env, "api_reader")
        self.resource.allowed_callback_url = ALLOWED_URL
        Callback = self.env["fastapi.profile.callback"].with_user(user)
        with self.assertRaises(AccessError):
            Callback._set_url(
                self.resource._get_spec(), self.vendor.with_user(user), URL
            )

    def test_03_allowed_url(self):
        for url in (
            ALLOWED_URL,
            f"{ALLOWED_URL}/",
            f"{ALLOWED_URL}?next=/../a%2Fb",
            f"{ALLOWED_URL}/orders/1?token=abc",
        ):
            for allowed_url in (ALLOWED_URL, f"{ALLOWED_URL}/"):
                with self.subTest(url=url, allowed_url=allowed_url):
                    self.assertEqual(get_allowed_url(url, allowed_url), url)
        for url in (
            "http://caller.example.com/odoo",
            "https://caller.example.com:8443/odoo",
            "https://caller.example.com/odoo2",
            "https://caller.example.com/odoo/../admin",
            "https://caller.example.com/odoo/%2e%2e/admin",
            "https://caller.example.com/odoo/%252e%252e/admin",
            "https://caller.example.com/odoo/a%5c..%5c..%5cadmin",
            "https://caller.example.com.evil.com/odoo",
            "https://user:pwd@caller.example.com/odoo",
            "https://evil.com\\@caller.example.com/odoo",
            "https://evil.com#@caller.example.com/odoo",
            "//evil.com/odoo",
        ):
            with self.subTest(url=url):
                self.assertIsNone(get_allowed_url(url, ALLOWED_URL))
        self.assertEqual(get_allowed_url(URL, "https://caller.example.com"), URL)
        self.assertIsNone(get_allowed_url(URL, False))

    def test_04_call(self):
        self.assertFalse(self._run_webhook())  # nobody asked for it
        self._set_url(URL)
        [call] = self._run_webhook()
        self.assertEqual(call.args, (URL,))
        self.assertFalse(call.kwargs["allow_redirects"])
        self.assertEqual(
            json.loads(call.kwargs["data"]),
            {
                "_action": f"Call the caller(#{self.webhook.id})",
                "_id": self.vendor.id,
                "_model": "res.partner",
                "id": self.vendor.id,
                "ref": "V-001",
            },
        )
        callback = self._get_callback()
        self.assertTrue(callback.last_call_date)
        self.assertFalse(callback.last_error)
        # Each external system has its own address
        other = self.profile.copy()
        other_url = f"{ALLOWED_URL}/other"
        self._set_url(other_url, other.resource_ids)
        urls = {call.args[0] for call in self._run_webhook()}
        self.assertEqual(urls, {URL, other_url})
        other.active = False
        self.assertEqual([call.args[0] for call in self._run_webhook()], [URL])
        # The webhooks to a fixed address do not change
        self.webhook.write({"webhook_to_callback": False, "webhook_url": other_url})
        self.assertEqual([call.args[0] for call in self._run_webhook()], [other_url])

    @mute_logger(LOGGER)
    def test_05_call_errors(self):
        """They are shown to the administrator, and do not stop the user"""
        self._set_url(URL)
        for message, kwargs in (
            ("500 Server Error", {"status": 500}),
            ("not followed", {"status": 307, "headers": {"Location": "https://e.com"}}),
            ("without answer", {"side_effect": requests.ReadTimeout()}),
            ("No route", {"side_effect": requests.ConnectionError("No route")}),
        ):
            with self.subTest(message=message):
                self.assertEqual(len(self._run_webhook(**kwargs)), 1)
                self.assertIn(message, self._get_callback().last_error)
        self._run_webhook()
        self.assertFalse(self._get_callback().last_error)
        # An unexpected one does not stop the calls of the other records
        other = self.vendor.copy({"ref": "V-002"})
        self._set_url(URL, record=other)
        self.assertEqual(
            len(
                self._run_webhook(
                    records=self.vendor | other,
                    side_effect=[TypeError("Unexpected"), requests.ReadTimeout()],
                )
            ),
            2,
        )
        self.assertFalse(self._get_callback().last_error)
        self.assertTrue(self._get_callback(other).last_error)
        # The address was allowed when it was given
        self.resource.allowed_callback_url = "https://caller.example.com/new"
        self.assertFalse(self._run_webhook())
        self.assertIn("anymore", self._get_callback().last_error)

    def test_06_url_changed_during_the_call(self):
        """The external system updates the record before it answers"""
        for url in (f"{URL}&v=2", None):
            with self.subTest(url=url):
                self._set_url(URL)

                def answer(*args, url=url, **kwargs):
                    self._set_url(url)
                    raise requests.ReadTimeout()

                with self.assertLogs(LOGGER, "WARNING") as logs:
                    self.assertEqual(len(self._run_webhook(side_effect=answer)), 1)
                self.assertEqual(len(logs.output), 1, logs.output)
                self.assertEqual(self._get_callback().url, url or False)

    def test_07_deleted_records(self):
        self._set_url(URL)
        Callback = self.env["fastapi.profile.callback"]
        Callback._gc_deleted_records()
        self.assertTrue(self._get_callback())
        self.vendor.unlink()
        Callback._gc_deleted_records()
        self.assertFalse(self._get_callback())

    def test_08_configuration(self):
        with self.assertRaisesRegex(ValidationError, "used by the callback URL"):
            self.resource.field_ids = [self._field("email", alias="callback_url")]
        with self.assertRaisesRegex(ValidationError, "used by the callback URL"):
            self._get_line("type").alias = "callback_url"

    def test_09_when_to_call(self):
        """An automation rule, ready to call the external system"""
        if "base.automation" not in self.env:
            with self.assertRaisesRegex(UserError, "Automation Rules"):
                self.resource.action_open_automations()
            self.skipTest("Automation Rules (base_automation) is not installed")
        action = self.resource.action_open_automations()
        Automation = self.env["base.automation"].with_context(**action["context"])
        with Form(Automation) as form:
            form.name = "Call"
            form.trigger = "on_archive"
            with form.action_server_ids.new() as line:
                self.assertEqual(line.state, "webhook")
                self.assertTrue(line.webhook_to_callback)
        automation = form.record
        self.assertEqual(automation.action_server_ids.model_id, self.resource.model_id)
        self.assertEqual(automation.search(action["domain"]), automation)
