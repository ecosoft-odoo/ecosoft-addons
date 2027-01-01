# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.fields import Command
from odoo.tests.common import HttpCase, tagged
from odoo.tools import mute_logger

from .common import ApiProfileHttpCommon


@tagged("post_install", "-at_install")
class TestApiRelated(ApiProfileHttpCommon, HttpCase):
    """Related records: more fields to read, created when missing, added to a list"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.thailand = cls.env.ref("base.th")
        cls.vendor = cls.env["res.partner"].create(
            {
                "name": "API Vendor A",
                "ref": "V-001",
                "parent_id": cls.parent.id,
                "category_id": [Command.set(cls.tag_vendor.ids)],
            }
        )

    def _allow_new_parents(self, **country_vals):
        """Parents are created with their phone, needed, and their country"""
        self._configure(
            self._get_line("parent"),
            create_missing=True,
            child_ids=[
                self._field("phone", can_write=True, required=True),
                self._field(
                    "country_id", keys=["code"], can_write=True, **country_vals
                ),
            ],
        )

    def _get_partners(self, ref):
        return self.env["res.partner"].search([("ref", "=", ref)])

    def test_01_read_details(self):
        """At any depth"""
        self.parent.write({"phone": "02-111", "country_id": self.thailand.id})
        self._configure(
            self._get_line("parent"),
            child_ids=[
                self._field("phone"),
                self._field(
                    "country_id",
                    keys=["code"],
                    children=[
                        self._field(
                            "currency_id",
                            model="res.country",
                            keys=["name"],
                            children=[
                                self._field("rounding", model="res.currency"),
                                self._field("active", model="res.currency"),
                            ],
                        )
                    ],
                ),
                self._field("vat", can_read=False),
            ],
        )
        parent = {
            "ref": "HOLD-1",
            "name": "API Holding",
            "phone": "02-111",
            "country": {
                "code": "TH",
                "currency": {
                    "name": "THB",
                    "rounding": self.thailand.currency_id.rounding,
                    "active": self.thailand.currency_id.active,
                },
            },
        }
        response = self._call({"code": "V-001"})
        self.assertEqual(response.json()["items"][0]["parent"], parent)
        # Archived since
        self.parent.active = False
        response = self._call({"code": "V-001"})
        self.assertEqual(response.json()["items"][0]["parent"], parent)
        self.parent.country_id = False
        response = self._call({"code": "V-001"})
        self.assertEqual(
            response.json()["items"][0]["parent"], {**parent, "country": None}
        )
        # They are only read
        response = self._call(
            {"code": "V-001"},
            body={"parent": {"ref": "HOLD-1", "phone": "1"}},
            method="PATCH",
        )
        self.assertEqual(response.status_code, 422)

    def test_02_create_missing(self):
        self._allow_new_parents()
        parent = {
            "ref": "NEW-1",
            "name": "API New",
            "phone": "02-222",
            "country": {"code": "TH"},
        }
        response = self._call(
            body={"name": "API Vendor B", "code": "V-002", "parent": parent}
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["parent"], parent)
        new_parent = self._get_partners("NEW-1")
        self.assertEqual(new_parent.country_id, self.thailand)
        self.assertEqual(new_parent.create_uid, self.api_user)
        self.assertFalse(new_parent.company_id)
        # It exists now: used as it is
        response = self._call(
            {"code": "V-001"},
            body={"parent": {**parent, "phone": "02-333"}},
            method="PATCH",
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.vendor.parent_id, new_parent)
        self.assertEqual(new_parent.phone, "02-222")
        self.assertEqual(self._get_partners("NEW-1"), new_parent)

    def test_03_create_missing_once(self):
        """The same new record given twice in a call"""
        self._configure(self._get_line("tags"), create_missing=True)
        tags = self._get_line("contacts").child_ids.filtered(
            lambda line: line.alias == "tags"
        )
        self._configure(tags, create_missing=True)
        new_tag = {"name": "API New Tag"}
        response = self._call(
            body={
                "name": "API Vendor B",
                "tags": [new_tag, {"name": "API Vendor"}, new_tag],
                "contacts": [
                    {"name": "Contact 1", "tags": [new_tag]},
                    {"name": "Contact 2", "tags": [new_tag, {"name": "API Tag 2"}]},
                ],
            }
        )
        self.assertEqual(response.status_code, 201, response.text)
        tag = self.env["res.partner.category"].search([("name", "=", "API New Tag")])
        self.assertEqual(len(tag), 1)
        partner = self.env["res.partner"].search([("name", "=", "API Vendor B")])
        self.assertEqual(partner.category_id, tag | self.tag_vendor)
        self.assertEqual(partner.child_ids[0].category_id, tag)

    @mute_logger("odoo.http")
    def test_04_create_missing_refused(self):
        def update(parent):
            return self._call(
                {"code": "V-001"}, body={"parent": parent}, method="PATCH"
            )

        new = {"ref": "NEW-1", "name": "API New", "phone": "1"}
        # Closed by default
        self.assertEqual(update(new).status_code, 422)
        self._allow_new_parents(create_missing=True)
        self.parent.copy({"ref": "OLD-1", "name": "API Old", "active": False})
        for status, message, parent in (
            (422, "at least one key: name, ref", {"phone": "1"}),
            (422, "Extra inputs", {**new, "vat": "1"}),
            (400, "a new record needs: phone", {"ref": "NEW-1", "name": "API New"}),
            (400, "is archived", {**new, "ref": "OLD-1", "name": "API Old"}),
            # The user of the profile cannot create countries
            (403, "Country", {**new, "country": {"code": "ZZ"}}),
        ):
            with self.subTest(parent=parent):
                response = update(parent)
                self.assertEqual(response.status_code, status, response.text)
                self.assertIn(message, response.text)
        self.assertFalse(self._get_partners("NEW-1"))
        self.assertEqual(self.vendor.parent_id, self.parent)
        # A new record cannot choose its id
        key = self.env["ir.model.fields"]._get("res.partner", "id")
        self._configure(self._get_line("parent"), key_ids=[Command.link(key.id)])
        response = update({"id": 999999999, **new})
        self.assertEqual(response.status_code, 400)
        self.assertIn("found no match", response.json()["detail"])

    @mute_logger("odoo.http")
    def test_05_add_to_list(self):
        """Tags are added to the current ones, or replace them"""

        def change(tags):
            return self._call({"code": "V-001"}, body={"tags": tags}, method="PATCH")

        both = self.tag_vendor | self.tag_other
        for mode, name, expected in (
            ("add", "API Other", both),
            ("add", "API Other", both),
            ("replace", "API Vendor", self.tag_vendor),
        ):
            response = change({"mode": mode, "records": [{"name": name}]})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(self.vendor.category_id, expected)
        for status, tags in (
            (422, [{"name": "API Other"}]),
            (422, {"records": [{"name": "API Other"}]}),
            (422, {"mode": "delete", "records": [{"name": "API Other"}]}),
            (422, {"mode": "add", "records": []}),
            (400, {"mode": "add", "records": [{"name": "Unknown"}]}),
        ):
            with self.subTest(tags=tags):
                self.assertEqual(change(tags).status_code, status)
        self.assertEqual(self.vendor.category_id, self.tag_vendor)

    def test_06_company_of_related_records(self):
        """A key used in each company gives the record of the right one"""
        company = self.env["res.company"].create({"name": "API Company B"})
        self.parent.company_id = self.env.company
        twin = self.parent.copy({"ref": "HOLD-1", "company_id": company.id})
        key = self.env["ir.model.fields"]._get("res.partner", "id")
        self._get_line("parent").key_ids += key
        self.resource.field_ids = [
            self._field("company_id", alias="company", keys=["name"], can_write=True)
        ]
        fields = self.resource._get_spec().fields
        Records = self.env["fastapi.profile.record"]
        Partner = self.env["res.partner"]

        def get_parent(parent, **values):
            vals = Records._prepare_vals(
                Partner, {"parent": parent, **values}, fields, self.env.company.id
            )
            return Partner.browse(vals["parent_id"])

        with self.assertRaisesRegex(ValidationError, "matched more than 1 record"):
            get_parent({"ref": "HOLD-1"})
        with patch.object(Partner._fields["parent_id"], "check_company", True):
            self.assertEqual(get_parent({"ref": "HOLD-1"}), self.parent)
            self.assertEqual(
                get_parent({"ref": "HOLD-1"}, company={"name": company.name}), twin
            )
            self.assertEqual(get_parent({"id": twin.id}), twin)

    def test_07_company_of_new_records(self):
        """Shared between the companies as on screen, unless one is given"""
        self._configure(
            self.resource,
            field_ids=[
                self._field(
                    "company_id", alias="company", keys=["name"], can_write=True
                )
            ],
        )
        company = self.env.company
        for values, expected in (
            ({}, self.env["res.company"]),
            ({"company": None}, self.env["res.company"]),
            ({"company": {"name": company.name}}, company),
        ):
            with self.subTest(values=values):
                body = {
                    "name": "API Vendor B",
                    "tags": [{"name": "API Vendor"}],
                    **values,
                }
                response = self._call(body=body)
                self.assertEqual(response.status_code, 201, response.text)
                vendor = self.env["res.partner"].search(
                    [("name", "=", "API Vendor B")], limit=1, order="id desc"
                )
                self.assertEqual(vendor.company_id, expected)

    def test_08_lines_searched_at_once(self):
        """One query for the related records of all the lines"""
        Tag = self.env["res.partner.category"]
        tags = Tag.create([{"name": f"API Tag {index}"} for index in range(5)])
        same_name = Tag.create([{"name": "API Same Name"}] * 2)
        spec = self.resource._get_spec()

        def get_tags(names):
            """Tags of the contacts, one name for each contact"""
            self.env["fastapi.profile.record"]._get_related_cache().clear()
            contacts = [{"name": name, "tags": [{"name": name}]} for name in names]
            vals = self.env["fastapi.profile.record"]._prepare_vals(
                self.env["res.partner"],
                {"contacts": contacts},
                spec.fields,
                self.env.company.id,
            )
            return [line["category_id"] for _command, _id, line in vals["child_ids"]]

        names = tags.mapped("name")
        get_tags(names)  # warm the caches of Odoo
        with self.assertQueryCount(1):
            result = get_tags([*names, names[0]])
        self.assertEqual(result, [[Command.set(tag.ids)] for tag in (*tags, tags[0])])
        for name, message in (
            (same_name[0].name, "matched more than 1 record"),
            ("API Unknown", "found no match"),
        ):
            for other_names in (names, []):
                with (
                    self.subTest(name=name, other_names=other_names),
                    self.assertRaisesRegex(ValidationError, message),
                ):
                    get_tags([*other_names, name])
