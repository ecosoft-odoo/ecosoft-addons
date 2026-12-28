# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import json
from datetime import date
from unittest.mock import patch

from odoo.fields import Command
from odoo.tests.common import HttpCase, tagged
from odoo.tools import mute_logger

from .common import ApiProfileHttpCommon


@tagged("post_install", "-at_install")
class TestApiProfileUpdate(ApiProfileHttpCommon, HttpCase):
    """Calls on one record, given by its key"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.vendor = cls.env["res.partner"].create(
            {
                "name": "API Vendor A",
                "ref": "V-001",
                "comment": "Before",
                "parent_id": cls.parent.id,
                "category_id": [Command.set(cls.tag_vendor.ids)],
                "child_ids": [Command.create({"name": "Contact 1"})],
            }
        )

    def _update(self, body, code="V-001", params=None):
        return self._call(params or {"code": code}, body=body, method="PATCH")

    def _archive(self, code="V-001"):
        return self._call(
            {"code": code}, path="/test-vendor/v1/vendors/archive", method="POST"
        )

    def _patch_archive(self, method):
        """Another behaviour of the button run by the action"""
        return patch.object(type(self.env["res.partner"]), "action_archive", method)

    def test_01_update(self):
        """Only the given fields change"""
        response = self._update({"name": "API Vendor B"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["name"], "API Vendor B")
        self.assertEqual(response.json()["parent"]["ref"], "HOLD-1")
        self.assertEqual(self.vendor.name, "API Vendor B")
        self.assertEqual(self.vendor.write_uid, self.api_user)
        self.assertIn("Before", self.vendor.comment)
        self.assertEqual(self.vendor.child_ids.name, "Contact 1")
        # Lists are replaced
        response = self._update(
            {
                "tags": {
                    "mode": "replace",
                    "records": [{"name": "API Vendor"}, {"name": "API Other"}],
                },
                "contacts": {
                    "mode": "replace",
                    "records": [{"name": "Contact 2"}, {"name": "Contact 3"}],
                },
            }
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.vendor.category_id, self.tag_vendor | self.tag_other)
        self.assertEqual(
            self.vendor.child_ids.mapped("name"), ["Contact 2", "Contact 3"]
        )
        # Null and empty lists empty a field
        response = self._update(
            {
                "comment": None,
                "parent": None,
                "tags": {"mode": "replace", "records": []},
            }
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(self.vendor.comment)
        self.assertFalse(self.vendor.parent_id)
        self.assertFalse(self.vendor.category_id)
        self.assertEqual(len(self.vendor.child_ids), 2)

    @mute_logger("odoo.http")
    def test_02_update_refused(self):
        for body in (
            {},
            {"code": "V-002"},  # the key does not change
            {"name": None},  # required
            {"contacts": None},  # must not remove the lines
            {"updated_at": "2026-01-01"},
            {"vat": "x"},
        ):
            self.assertEqual(self._update(body).status_code, 422, body)
        for params in ({"code": ""}, {"name": "API Vendor A"}, {"limit": 1}):
            response = self._update({"name": "B"}, params=params)
            self.assertEqual(response.status_code, 422, params)
        response = self._call(body={"name": "B"}, method="PATCH")
        self.assertEqual(response.status_code, 422)
        # Unknown, or out of the domain
        for code in ("NOPE", "HIDE-1"):
            response = self._update({"name": "B"}, code=code)
            self.assertEqual(response.status_code, 404)
            self.assertIn(code, response.json()["detail"])
        self.assertEqual(self.hidden.name, "API Hidden")
        # Never several records at once
        self.vendor.copy({"ref": "V-001"})
        self.assertEqual(self._update({"name": "B"}).status_code, 409)
        self.assertEqual(self._archive().status_code, 409)
        self.assertEqual(self.vendor.name, "API Vendor A")
        self._configure(self.resource, allow_update=False)
        self.assertEqual(self._update({"name": "B"}).status_code, 405)

    @mute_logger("odoo.http")
    def test_03_no_duplicate(self):
        """A call sent again does not create a second record"""
        body = {"name": "API Vendor C", "code": "V-003"}
        self.assertEqual(self._call(body=body).status_code, 201)
        partner = self.env["res.partner"].search([("ref", "=", "V-003")])
        response = self._call(body=body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], '{"code": "V-003"} already exists.')
        # Also when the first one is no longer within reach of the API
        self.assertNotIn(self.tag_vendor, partner.category_id)
        partner.active = False
        self.assertEqual(self._call(body=body).status_code, 409)
        self.assertEqual(self._call(body={**body, "code": ""}).status_code, 422)
        # Not protected without key
        for _i in range(2):
            self.assertEqual(self._call(body={"name": "No key"}).status_code, 201)
        # The key is the combination of its fields
        self._configure(self._get_line("parent"), is_key=True)
        self.assertEqual(self._call(body=body).status_code, 201)
        body["parent"] = {"ref": "HOLD-1"}
        self.assertEqual(self._call(body=body).status_code, 201)
        response = self._call(body=body)
        self.assertEqual(response.status_code, 409)
        self.assertIn("parent.ref", response.json()["detail"])
        # Found by the same combination, a part of it is not enough
        response = self._update({"name": "API Vendor D"}, code="V-003")
        self.assertEqual(response.status_code, 422)
        self.assertIn("code + parent", response.text)
        partner = self.env["res.partner"].search(
            [("ref", "=", "V-003"), ("parent_id", "=", self.parent.id)]
        )
        partner.category_id = self.tag_vendor
        params = {"code": "V-003", "parent.ref": "HOLD-1"}
        response = self._update({"name": "API Vendor D"}, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(partner.name, "API Vendor D")

        # Or by the key given by Odoo
        self._configure(self._get_line("type"), is_key=True, can_write=False)
        response = self._update(
            {"name": "B"}, params={"code": "V-003", "type": "other"}
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            self._update({"name": "B"}, params={"code": "V-003"}).status_code, 422
        )

    @mute_logger("odoo.http")
    def test_04_action(self):
        response = self._archive()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["code"], "V-001")
        self.assertFalse(self.vendor.active)
        for code in ("V-001", "HIDE-1"):
            self.assertEqual(self._archive(code).status_code, 404)
        self.assertTrue(self.hidden.active)
        response = self._call(
            {"code": "HOLD-1"},
            path="/test-vendor/v1/vendors/action_archive",
            method="POST",
        )
        self.assertEqual(response.status_code, 404)

    @mute_logger("odoo.http")
    def test_05_action_as_a_button(self):
        """Same checks as the button, an unfinished action is not a success"""

        def ask_more(records):
            records.name = "Changed"
            return {
                "type": "ir.actions.act_window",
                "res_model": "res.partner",
                "target": "new",
            }

        with self._patch_archive(ask_more):
            response = self._archive()
        self.assertEqual(response.status_code, 400)
        self.assertIn("more information", response.json()["detail"])
        self.assertEqual(self.vendor.name, "API Vendor A")

        def open_wizard(records):
            return {
                "type": "ir.actions.act_window",
                "res_model": "base.language.install",
            }

        with self._patch_archive(open_wizard):
            self.assertEqual(self._archive().status_code, 400)

        def keep_context(records):
            records.comment = str(records.env.context.get("validate_analytic"))
            return {"type": "ir.actions.act_window", "res_model": "res.partner"}

        with self._patch_archive(keep_context):
            response = self._archive()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("True", self.vendor.comment)

    def test_06_action_context(self):
        """The same button with several answers, chosen in the configuration"""
        self._configure(
            self.resource,
            action_ids=[
                Command.create(
                    {
                        "path": "archive-quick",
                        "method": "action_archive",
                        "context": "{'skip_ask': True, 'validate_analytic': False}",
                    }
                )
            ],
        )

        def keep_context(records):
            context = records.env.context
            records.comment = str(
                (context.get("skip_ask"), context.get("validate_analytic"))
            )

        with self._patch_archive(keep_context):
            for path, expected in (
                ("archive", "(None, True)"),
                ("archive-quick", "(True, False)"),
            ):
                response = self._call(
                    {"code": "V-001"},
                    path=f"/test-vendor/v1/vendors/{path}",
                    method="POST",
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertIn(expected, self.vendor.comment)

    @mute_logger("odoo.http")
    def test_07_action_success_condition(self):
        """The record tells whether the action is done, not the window"""
        window = {
            "type": "ir.actions.act_window",
            "res_model": "base.language.install",
            "target": "new",
        }

        def button(comment, result):
            def run(records):
                records.comment = comment
                return result

            return run

        for domain, comment, result, status, error in (
            ("[('comment', 'ilike', 'Done')]", "Done", window, 200, None),
            ("[('comment', 'ilike', 'Done')]", "Done", True, 200, None),
            ("[('comment', 'ilike', 'Done')]", "Asked", window, 400, "window"),
            ("[('comment', 'ilike', 'Done')]", "Asked", True, 400, "expected result"),
            # An empty condition is no condition
            ("[]", "Done", window, 400, "window"),
            (False, "Done", window, 400, "window"),
            ("[]", "Done", True, 200, None),
        ):
            with self.subTest(domain=domain, comment=comment, result=result):
                self.vendor.comment = "Before"
                self._configure(self.resource.action_ids, success_domain=domain)
                with self._patch_archive(button(comment, result)):
                    response = self._archive()
                self.assertEqual(response.status_code, status, response.text)
                if error:
                    self.assertIn(error, response.json()["detail"])
                self.assertIn("Before" if error else comment, self.vendor.comment)

    @mute_logger("odoo.http")
    def test_08_action_params(self):
        """Values of the caller, only the ones declared"""
        Param = self.env["fastapi.profile.action.param"]
        action = self.resource.action_ids
        self._configure(action, context="{'fixed': 1}")
        params = Param.create(
            [
                {"action_id": action.id, "name": name, "type": param_type}
                for name, param_type in (
                    ("count", "integer"),
                    ("day", "date"),
                    ("moment", "datetime"),
                )
            ]
        )
        count = params[0]
        self._configure(count, required=False)

        def keep_context(records):
            context = records.env.context
            records.comment = str(
                [context.get(key) for key in ("fixed", "count", "day", "moment")]
            )

        def archive(body=None):
            return self._call(
                {"code": "V-001"},
                path="/test-vendor/v1/vendors/archive",
                method="POST",
                body=body,
            )

        with self._patch_archive(keep_context):
            for body, expected in (
                (None, "[1, None, None, None]"),
                ({}, "[1, None, None, None]"),
                ({"count": 200, "day": None}, "[1, 200, None, None]"),
                ({"count": 0}, "[1, 0, None, None]"),
                ({"day": "2026-02-01"}, "[1, None, datetime.date(2026, 2, 1), None]"),
                (
                    {"moment": "2026-02-01T10:00:00+07:00"},
                    "[1, None, None, datetime.datetime(2026, 2, 1, 3, 0)]",
                ),
            ):
                with self.subTest(body=body):
                    response = archive(body)
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertIn(expected, self.vendor.comment)
            self.vendor.comment = "Before"
            for body in ({"other": 1}, {"fixed": 2}, {"count": "x"}, {"day": 5.5}):
                with self.subTest(body=body):
                    self.assertEqual(archive(body).status_code, 422)
            self._configure(count, required=True)
            for body in (None, {}, {"count": None}, {"day": "2026-02-01"}):
                with self.subTest(body=body):
                    response = archive(body)
                    self.assertEqual(response.status_code, 422, response.text)
            self.assertIn("Before", self.vendor.comment)
            self.assertEqual(archive({"count": 3}).status_code, 200)
        log = self.env["fastapi.profile.log"].search(
            [("function_name", "=", "action_archive")], limit=1, order="id desc"
        )
        self.assertEqual(json.loads(log.request), {"count": 3})
        # The caller finds them in the documentation
        self._configure(self.profile, expose_doc_urls=True)
        docs = self.url_open("/test-vendor/v1/openapi.json").json()
        self.assertIn("requestBody", docs["paths"]["/vendors/archive"]["post"])
        params = docs["components"]["schemas"]["VendorsArchiveParams"]
        self.assertEqual(list(params["properties"]), ["count", "day", "moment"])
        self.assertEqual(params["required"], ["count"])

    @mute_logger("odoo.http")
    def test_09_logs(self):
        """The key of the record is in the logs"""
        self._update({"name": "API Vendor B"})
        self._update({"name": "B"}, code="NOPE")
        self._archive()
        archive, refused, update = self.env["fastapi.profile.log"].search(
            [("route", "=like", "/test-vendor/v1/vendors%")]
        )
        self.assertEqual(update.route, "/test-vendor/v1/vendors?code=V-001")
        self.assertEqual((update.status_code, update.function_name), (200, "update"))
        self.assertEqual(json.loads(update.request), {"name": "API Vendor B"})
        self.assertEqual((refused.status_code, refused.function_name), (404, "update"))
        self.assertEqual(archive.route, "/test-vendor/v1/vendors/archive?code=V-001")
        self.assertEqual(archive.function_name, "action_archive")

    @mute_logger("odoo.http")
    def test_10_access_rights_are_the_limit(self):
        self.api_user.group_ids -= self.env.ref("base.group_partner_manager")
        self.assertEqual(self._update({"name": "B"}).status_code, 403)
        self.assertEqual(self._archive().status_code, 403)
        self.assertTrue(self.vendor.active)

    def test_11_documentation(self):
        self._configure(self.profile, expose_doc_urls=True)
        docs = self.url_open("/test-vendor/v1/openapi.json").json()
        self.assertEqual(
            set(docs["paths"]["/vendors"]), {"get", "post", "patch", "put"}
        )
        action = docs["paths"]["/vendors/archive"]["post"]
        params = [p["name"] for p in action["parameters"] if p["in"] == "query"]
        self.assertEqual(params, ["code"])
        self.assertNotIn("requestBody", action)
        properties = docs["components"]["schemas"]["VendorsUpdate"]["properties"]
        self.assertIn("name", properties)
        self.assertNotIn("code", properties)

    def _change_lines(self, mode, *records):
        return self._update({"contacts": {"mode": mode, "records": list(records)}})

    def test_12_add_lines(self):
        line = self.vendor.child_ids
        response = self._change_lines("add", {"name": "Contact 2"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            [contact["name"] for contact in response.json()["contacts"]],
            ["Contact 1", "Contact 2"],
        )
        self.assertIn(line, self.vendor.child_ids)
        # Together with other fields
        response = self._update(
            {
                "name": "API Vendor B",
                "contacts": {"mode": "add", "records": [{"name": "Contact 3"}]},
            }
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.vendor.name, "API Vendor B")
        self.assertEqual(len(self.vendor.child_ids), 3)
        # The current lines are only deleted when the call says it
        response = self._change_lines("replace", {"name": "Contact 4"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.vendor.child_ids.name, "Contact 4")
        self.assertFalse(line.exists())
        response = self._change_lines("replace")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(self.vendor.child_ids)

    def test_13_update_lines(self):
        """Only the given lines and fields change, the others are created"""
        line = self.vendor.child_ids
        other = line.copy({"name": "Contact 2", "comment": "Kept"})
        line.comment = "Kept"
        records = [
            {"name": "Contact 1", "tags": [{"name": "API Other"}]},
            {"name": "Contact 3"},
        ]
        for _i in range(2):  # same result when the call is sent again
            response = self._change_lines("update", *records)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(
                self.vendor.child_ids.mapped("name"),
                ["Contact 1", "Contact 2", "Contact 3"],
            )
        self.assertLess(line | other, self.vendor.child_ids)
        self.assertEqual(line.category_id, self.tag_other)
        self.assertIn("Kept", line.comment)
        self.assertFalse(other.category_id)
        self.assertEqual(line.write_uid, self.api_user)

    @mute_logger("odoo.http")
    def test_14_update_lines_by_id(self):
        """The id only gives the lines of the document"""
        contacts = self._get_line("contacts")
        self._configure(contacts, child_ids=[self._field("id", is_key=True)])
        line = self.vendor.child_ids
        line_id = self._call({"code": "V-001"}).json()["items"][0]["contacts"][0]["id"]
        self.assertEqual(line_id, line.id)
        response = self._change_lines(
            "update", {"id": line.id, "tags": [{"name": "API Other"}]}
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(line.category_id, self.tag_other)
        for line_id in (self.hidden.id, self.vendor.id, 0):
            response = self._change_lines("update", {"id": line_id, "tags": []})
            self.assertEqual(response.status_code, 400)
            self.assertIn("found no match", response.json()["detail"])
        self.assertEqual(self.hidden.category_id, self.tag_other)
        self.assertEqual(len(self.vendor.child_ids), 1)

    @mute_logger("odoo.http")
    def test_15_line_changes_refused(self):
        for contacts in (
            [{"name": "Contact 2"}],  # must not replace silently
            [],
            {"records": [{"name": "Contact 1"}]},
            {"mode": "remove", "records": [{"name": "Contact 1"}]},
            {"mode": "replace", "records": [{"tags": []}]},
            {"mode": "add", "records": []},
            {"mode": "add", "records": [{"tags": []}]},
            {"mode": "add"},
            {"mode": "update", "records": [{"tags": []}]},  # no key
            {"mode": "update", "records": [{"name": "Contact 1", "vat": "x"}]},
            {"mode": "delete", "records": []},
            {"mode": "delete", "records": [{}]},  # no key
            {"mode": "delete", "records": [{"name": "Contact 1", "tags": []}]},
        ):
            response = self._update({"contacts": contacts})
            self.assertEqual(response.status_code, 422, contacts)
        for contacts in ([{"name": "Contact 2"}], {"mode": "remove", "records": []}):
            response = self._update({"contacts": contacts})
            self.assertIn("replace, add, update, delete", response.text)
        self.assertEqual(self.vendor.child_ids.name, "Contact 1")
        # Refused by Odoo: the caller knows which line
        contact = {"name": "Contact 1"}
        response = self._change_lines("update", contact, contact)
        self.assertEqual(response.status_code, 400)
        self.assertIn("given twice", response.json()["detail"])
        self.vendor.child_ids.copy({"name": "Contact 1"})
        response = self._change_lines("update", contact)
        self.assertEqual(response.status_code, 400)
        self.assertIn(
            '\'contacts\': {"name": "Contact 1"} matched more than 1 line',
            response.json()["detail"],
        )
        tags = self._get_line("contacts").child_ids.filtered(
            lambda line: line.alias == "tags"
        )
        self._configure(tags, required=True)
        response = self._change_lines("update", {"name": "Contact 9"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("a new line needs: tags", response.json()["detail"])
        self.assertEqual(len(self.vendor.child_ids), 2)
        # Without key, there is no way to give a line
        name = self._get_line("contacts").child_ids - tags
        self._configure(name, is_key=False)
        for mode in ("update", "delete"):
            response = self._change_lines(mode, contact)
            self.assertEqual(response.status_code, 422)

    def test_16_update_lines_of_lines(self):
        """The lines of an updated line are replaced, as any list"""
        contacts = self._get_line("contacts")
        self._configure(
            contacts,
            child_ids=[
                self._field(
                    "child_ids",
                    alias="contacts",
                    can_write=True,
                    children=[self._field("name", can_write=True)],
                )
            ],
        )
        line = self.vendor.child_ids
        for name in ("Sub 1", "Sub 2"):
            response = self._change_lines(
                "update", {"name": "Contact 1", "contacts": [{"name": name}]}
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(line.child_ids.name, name)

    @mute_logger("odoo.http")
    def test_17_delete_lines(self):
        """Only the given lines are deleted: all of them, or none"""
        contacts = self._get_line("contacts")
        self._configure(
            contacts, child_ids=[self._field("id", is_key=True)], required=True
        )
        lines = self.vendor.child_ids
        for name in ("Contact 2", "Contact 3", "Contact 4"):
            lines += lines[0].copy({"name": name})
        # One of the lines is not found: nothing is deleted
        for record in (
            {"id": self.hidden.id},
            {"id": self.vendor.id},
            {"name": "Contact 9"},  # the mode update would create it
        ):
            response = self._change_lines("delete", {"id": lines[0].id}, record)
            self.assertEqual(response.status_code, 400)
            self.assertIn("found no match", response.json()["detail"])
        self.assertEqual(self.vendor.child_ids, lines)
        self.assertTrue(self.hidden.exists())
        response = self._change_lines(
            "delete", {"id": lines[0].id}, {"id": lines[1].id}, {"name": "Contact 3"}
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(response.json()["contacts"]), 1)
        self.assertEqual(self.vendor.child_ids, lines[3])
        self.assertEqual(lines.exists(), lines[3])
        # Required lines: same limit as the mode replace
        response = self._change_lines("delete", {"id": lines[3].id})
        self.assertEqual(response.status_code, 400)
        self.assertIn("at least one line", response.json()["detail"])
        self._configure(contacts, required=False)
        response = self._change_lines("delete", {"id": lines[3].id})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(self.vendor.child_ids)

    def test_18_action_arguments_and_result(self):
        """A method called with values of the caller, that returns its own answer"""
        self._configure(
            self.resource,
            action_ids=[
                Command.create(
                    {
                        "path": "comment",
                        "method": "message_post",
                        "return_result": True,
                        "param_ids": [
                            Command.create({"name": name, "required": name == "body"})
                            for name in ("body", "subject", "lang")
                        ],
                    }
                )
            ],
        )
        Partner = type(self.env["res.partner"])
        message_post = Partner.message_post

        def extended_message_post(records, **kwargs):
            return message_post(records, **kwargs)

        for method in (message_post, extended_message_post):
            with self.subTest(method=method.__name__):
                self.patch(Partner, "message_post", method)
                self._configure(self.resource)
                self.assertEqual(
                    self.resource._get_spec().actions[1].arguments, ("body", "subject")
                )
                text = f"Checked by {method.__name__}"
                response = self._call(
                    {"code": "V-001"},
                    path="/test-vendor/v1/vendors/comment",
                    method="POST",
                    body={"body": text, "subject": "Check", "lang": "en_US"},
                )
                self.assertEqual(response.status_code, 200, response.text)
                message = self.vendor.message_ids[0]
                self.assertEqual(response.json(), {"result": message.ids})
                self.assertIn(text, message.body)
                self.assertEqual(message.subject, "Check")
                self.assertEqual(message.author_id, self.api_user.partner_id)
        # Any value
        self._configure(self.resource.action_ids[0], return_result=True)
        for value, expected in (
            (None, None),
            (
                {"total": 1.5, "day": date(2026, 2, 1)},
                {"total": 1.5, "day": "2026-02-01"},
            ),
            ([1, "a"], [1, "a"]),
        ):
            with self._patch_archive(lambda records, value=value: value):
                self.assertEqual(self._archive().json(), {"result": expected})
