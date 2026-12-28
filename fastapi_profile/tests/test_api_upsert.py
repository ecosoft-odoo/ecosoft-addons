# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo.tests.common import HttpCase, tagged
from odoo.tools import mute_logger

from .common import ApiProfileHttpCommon


@tagged("post_install", "-at_install")
class TestApiUpsert(ApiProfileHttpCommon, HttpCase):
    """One call to create a record, or update the one with the same key"""

    def _put(self, body):
        return self._call(body=body, method="PUT")

    def _get_vendor(self, code="V-001"):
        return self.env["res.partner"].search([("ref", "=", code)])

    def test_01_create_then_update(self):
        body = {
            "name": "API Vendor A",
            "code": "V-001",
            "comment": "Kept",
            "tags": [{"name": "API Vendor"}],
            "contacts": [{"name": "Contact 1"}, {"name": "Contact 2"}],
        }
        response = self._put(body)
        self.assertEqual(response.status_code, 201, response.text)
        vendor = self._get_vendor()
        self.assertEqual(vendor.child_ids.mapped("name"), ["Contact 1", "Contact 2"])
        # The lists are the ones of the call, what is not given does not change
        body = {
            "name": "API Vendor B",
            "code": "V-001",
            "tags": [{"name": "API Vendor"}, {"name": "API Other"}],
            "contacts": [{"name": "Contact 3"}],
        }
        for _i in range(2):
            response = self._put(body)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["name"], "API Vendor B")
            self.assertEqual(self._get_vendor(), vendor)
            self.assertEqual(vendor.child_ids.name, "Contact 3")
            self.assertEqual(vendor.category_id, self.tag_vendor | self.tag_other)
            self.assertIn("Kept", vendor.comment)
        response = self._put({"name": "API Vendor C", "code": "V-001"})
        self.assertEqual(vendor.child_ids.name, "Contact 3")
        logs = self.env["fastapi.profile.log"].search(
            [("route", "=", "/test-vendor/v1/vendors")]
        )
        self.assertEqual(set(logs.mapped("function_name")), {"create_update"})

    @mute_logger("odoo.http")
    def test_02_refused(self):
        vendor = self.parent.copy({"ref": "V-001", "name": "API Vendor A"})
        for status, body in (
            (422, {"name": "A"}),  # no key
            (422, {"name": "A", "code": None}),
            (422, {"code": "V-001"}),  # name is required, as to create
            (422, {"name": "A", "code": "V-001", "vat": "x"}),
            (409, {"name": "A", "code": "HIDE-1"}),  # out of the domain
            (400, {"name": "A", "code": "V-001", "parent": {"ref": "NOPE"}}),
        ):
            with self.subTest(body=body):
                self.assertEqual(self._put(body).status_code, status)
        vendor.copy({"ref": "V-001"})
        self.assertEqual(self._put({"name": "A", "code": "V-001"}).status_code, 409)
        self.assertEqual(vendor.name, "API Vendor A")
        self.assertEqual(self.hidden.name, "API Hidden")
        # Both rights are needed, and the key of the external system
        body = {"name": "A", "code": "V-002"}
        for name in ("allow_create", "allow_update"):
            self._configure(self.resource, **{name: False})
            self.assertEqual(self._put(body).status_code, 405)
            self._configure(self.resource, **{name: True})
        self._configure(self._get_line("code"), can_write=False)
        self.assertEqual(self._put({"name": "A"}).status_code, 405)
