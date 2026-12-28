# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo.fields import Command
from odoo.tests.common import HttpCase, tagged

from .common import ApiProfileHttpCommon


@tagged("post_install", "-at_install")
class TestApiSearch(ApiProfileHttpCommon, HttpCase):
    """Conditions and order chosen by the caller"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.partner"].create(
            [
                {
                    "name": name,
                    "ref": ref,
                    "color": color,
                    "partner_latitude": color / 2,
                    "parent_id": cls.parent.id,
                    "category_id": [Command.set(cls.tag_vendor.ids)],
                }
                for name, ref, color in (
                    ("API Blue", "V-001", 1),
                    ("API Red", "V-002", 2),
                    ("API Blue Sky", "V-003", 2),
                )
            ]
        )

    @classmethod
    def _get_resource_vals(cls):
        vals = super()._get_resource_vals()
        vals["field_ids"] += [
            cls._field("color", can_search=True),
            cls._field("partner_latitude", alias="latitude", can_search=True),
        ]
        return vals

    def _search(self, **params):
        response = self._call(params)
        self.assertEqual(response.status_code, 200, response.text)
        return [item["code"] for item in response.json()["items"]]

    def test_01_filters(self):
        for params, expected in (
            # Any of the values
            ({"code": ["V-001", "V-003"]}, ["V-001", "V-003"]),
            ({"color": [1, 2], "code": "V-002"}, ["V-002"]),
            ({"parent.ref": ["HOLD-1", "NOPE"], "color": 1}, ["V-001"]),
            ({"code_in": "V-001,V-003"}, ["V-001", "V-003"]),
            (
                {"code_in": ["V-001, V-002", "V-003"], "color_in": "2,7"},
                ["V-002", "V-003"],
            ),
            ({"type_in": "contact,invoice", "code": "V-001"}, ["V-001"]),
            ({"parent.ref_in": "NOPE,HOLD-1", "color": 1}, ["V-001"]),
            ({"name": ["API Blue, Ltd", "API Red"]}, ["V-002"]),  # not split
            # A part of a text
            ({"name_contains": "blue"}, ["V-001", "V-003"]),
            ({"name_contains": "blue", "color": 2}, ["V-003"]),
            ({"parent.ref_contains": "hold", "color_gt": 0, "color_lt": 2}, ["V-001"]),
            # Ranges
            ({"color_gte": 2}, ["V-002", "V-003"]),
            ({"color_gt": 1, "color_lte": 2}, ["V-002", "V-003"]),
            ({"color_gte": 1, "color_lt": 2}, ["V-001"]),
            ({"color_gt": 2}, []),
            ({"latitude_gte": 0.5, "latitude_lt": 1}, ["V-001"]),
        ):
            with self.subTest(params=params):
                self.assertEqual(self._search(**params), expected)

    def test_02_filters_refused(self):
        for params in (
            {"name_contains": ""},  # would match everything
            {"type_contains": "con"},
            {"comment_contains": "x"},  # not searchable
            {"type": ["contact", "unknown"]},
            {"type_in": "contact,unknown"},
            {"code_in": ""},
            {"code_in": "V-001,"},
            {"color_in": "1,x"},
            {"color_in": ""},
            {"latitude_in": "1,2"},
            {"color_gt": "x"},
            {"name_gt": "A"},
            {"parent.ref_contains": ""},
            {"or.name_contains": ""},
            {"or.comment": "x"},
            {"or.limit": 1},
            {"or": "name"},
            {"sort": "unknown"},
            {"sort": "comment"},
            {"sort": "parent"},
            {"sort": "name desc"},
        ):
            with self.subTest(params=params):
                self.assertEqual(self._call(params).status_code, 422)

    def test_03_sort(self):
        for sort, expected in (
            ("-code", ["V-003", "V-002", "V-001"]),
            ("-color", ["V-002", "V-003", "V-001"]),  # then by id
            ("-color,name", ["V-003", "V-002", "V-001"]),
            (["color", "-name"], ["V-001", "V-002", "V-003"]),
        ):
            with self.subTest(sort=sort):
                self.assertEqual(self._search(sort=sort, color_gte=1), expected)
        self.assertEqual(self._search(sort="-code", limit=1, offset=3), ["HOLD-1"])
        # Not sorted by a value that is not returned to the caller by a search
        self._configure(self._get_line("color"), can_search=False)
        self.assertEqual(self._call({"sort": "color"}).status_code, 422)

    def test_04_search_related(self):
        """Same conditions on the fields of the related records, at any depth"""
        self.parent.write({"email": "Buyer@example.com", "country_id": False})
        blue, red = self.env["res.partner"].search(
            [("ref", "in", ("V-001", "V-002"))], order="ref"
        )
        blue.child_ids = [
            Command.create({"name": "Ann", "color": 5}),
            Command.create({"name": "Bob", "color": 50}),
        ]
        red.child_ids = [
            Command.create(
                {
                    "name": "Ann",
                    "color": 50,
                    "category_id": [Command.set(self.tag_other.ids)],
                }
            )
        ]
        self._configure(self._get_line("contacts"), child_ids=[Command.clear()])
        self._configure(
            self._get_line("contacts"),
            child_ids=[
                self._field("name", can_search=True),
                self._field("color", can_search=True),
                self._field("create_date", alias="created", can_search=True),
                self._field("category_id", alias="tags", can_search=True),
                self._field("email"),
            ],
        )
        self._configure(
            self._get_line("parent"),
            can_search=False,
            child_ids=[
                self._field("email", can_search=True),
                self._field(
                    "country_id",
                    keys=["code"],
                    children=[
                        self._field(
                            "currency_id",
                            model="res.country",
                            keys=["name"],
                            can_search=True,
                        )
                    ],
                ),
            ],
        )
        for params, expected in (
            ({"contacts.color_gt": 10}, ["V-001", "V-002"]),
            ({"contacts.color": [5, 6]}, ["V-001"]),
            ({"contacts.color_in": "5,6"}, ["V-001"]),
            ({"contacts.name_contains": "ann"}, ["V-001", "V-002"]),
            (
                {"contacts.created_gte": "2020-01-01", "code_contains": "v-"},
                ["V-001", "V-002"],
            ),
            ({"contacts.tags.name": "API Other"}, ["V-002"]),
            # The same contact matches all the conditions: V-001 has one for each
            ({"contacts.name": "Ann", "contacts.color_gt": 10}, ["V-002"]),
            ({"contacts.name": "Ann", "contacts.color_lt": 10}, ["V-001"]),
            # With the conditions of the record
            ({"contacts.color_gt": 10, "name_contains": "blue"}, ["V-001"]),
            ({"contacts.color_gt": 10, "sort": "-code"}, ["V-002", "V-001"]),
            ({"parent.email_contains": "buyer"}, ["V-001", "V-002", "V-003"]),
            ({"parent.email_contains": "seller"}, []),
            ({"parent.country.currency.name": "THB"}, []),
        ):
            with self.subTest(params=params):
                self.assertEqual(self._search(**params), expected)
        self.parent.country_id = self.env.ref("base.th")
        params = {"parent.country.currency.name": "THB", "contacts.color": 5}
        self.assertEqual(self._search(**params), ["V-001"])
        # Only the ones chosen in the profile
        for params in (
            {"contacts.email": "x"},
            {"contacts.colour_gt": 1},
            {"parent.ref": "HOLD-1"},
            {"parent.country.code": "TH"},
            {"contacts": "Ann"},
            {"sort": "contacts.color"},
        ):
            with self.subTest(params=params):
                self.assertEqual(self._call(params).status_code, 422)

    def test_05_search_or(self):
        """One of the filters with 'or.' has to match, with all the other filters"""
        blue = self.env["res.partner"].search([("ref", "=", "V-001")])
        blue.child_ids = [
            Command.create({"name": "Ann", "color": 5}),
            Command.create({"name": "Bob", "color": 50}),
        ]
        self._configure(self._get_line("contacts"), child_ids=[Command.clear()])
        self._configure(
            self._get_line("contacts"),
            child_ids=[
                self._field("name", can_search=True),
                self._field("color", can_search=True),
            ],
        )
        for params, expected in (
            ({"or.name": "API Red", "or.latitude_lt": 0.6}, ["V-001", "V-002"]),
            ({"or.code": ["V-001", "V-003"], "or.name": "x"}, ["V-001", "V-003"]),
            ({"or.color_lt": 2, "or.color_gt": 1}, ["V-001", "V-002", "V-003"]),
            ({"or.code_in": "V-001,V-003", "or.color": 7}, ["V-001", "V-003"]),
            # Alone, it has to match
            ({"or.name": "API Red"}, ["V-002"]),
            # With the filters of all the records
            (
                {"or.name": "API Red", "or.name_contains": "sky", "color": 2},
                ["V-002", "V-003"],
            ),
            ({"or.name": "API Red", "or.name_contains": "sky", "color": 1}, []),
            # On the record or on its related records
            ({"or.code": "V-002", "or.contacts.name": "Ann"}, ["V-001", "V-002"]),
            ({"or.code": "V-002", "or.parent.ref": "NOPE"}, ["V-002"]),
            # Not one contact for both, each filter is on its own
            ({"or.contacts.name": "Ann", "or.contacts.color": 7}, ["V-001"]),
            ({"or.contacts.name": "Ann", "contacts.color": 50}, ["V-001"]),
        ):
            with self.subTest(params=params):
                params = {"color_gt": 0, **params}
                self.assertEqual(self._search(**params), expected)
        # Within the records of the profile
        self._configure(self.resource, domain="[('ref', '!=', 'V-002')]")
        params = {"or.name": "API Red", "or.name_contains": "sky"}
        self.assertEqual(self._search(**params), ["V-003"])
