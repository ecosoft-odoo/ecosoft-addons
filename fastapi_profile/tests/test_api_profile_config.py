# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from dataclasses import replace

from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Command
from odoo.tests.common import TransactionCase, new_test_user, tagged

from .common import ApiProfileCommon


@tagged("post_install", "-at_install")
class TestApiProfileConfig(ApiProfileCommon, TransactionCase):
    def _add_field(self, name, **vals):
        self.resource.field_ids = [self._field(name, **vals)]

    def _create_tag_resource(self):
        return self.env["fastapi.profile.resource"].create(
            {
                "endpoint_id": self.profile.id,
                "model_id": self.env["ir.model"]._get_id("res.partner.category"),
            }
        )

    def _get_param_id(self):
        return self.resource.action_ids.param_ids.id

    def test_01_defaults(self):
        """Names and lookup keys are proposed, the profile is online and closed"""
        self.assertTrue(self.profile.registry_sync)
        self.assertFalse(self.profile.expose_doc_urls)
        self.assertFalse(self.profile.save_http_session)
        view = self.env.ref("fastapi_profile.fastapi_endpoint_view_form")
        self.assertEqual(self.profile.get_formview_id(), view.id)
        self._add_field("country_id")
        line = self.resource.field_ids[-1]
        self.assertEqual(line.alias, "country")
        self.assertEqual(line.key_ids.name, "name")
        self.assertEqual(self._create_tag_resource().path, "res-partner-category")

    def test_02_duplicate_profile(self):
        """Same configuration for another system"""
        # The name of a user is not stored: no lookup key by default
        user = {"keys": ["login"], "children": [self._field("name", model="res.users")]}
        self._add_field("user_id", **user)
        self.assertEqual(self.resource.field_ids[-1].key_ids.name, "login")
        with self.assertRaisesRegex(ValidationError, "already a lookup key"):
            children = [self._field("login", model="res.users")]
            self._add_field("write_uid", keys=["login"], children=children)
        contacts = self._get_line("contacts")
        contacts.child_ids = [self._field("user_id", **user)]
        self.assertEqual(contacts.child_ids[-1].key_ids.name, "login")
        with self.assertRaisesRegex(ValidationError, "belong to the related model"):
            country = self.env["ir.model.fields"]._get("res.partner", "country_id")
            contacts.child_ids[-1].write(
                {"field_id": country.id, "key_ids": [Command.clear()]}
            )
        # All at once, as an unsaved form or a data file
        self.env["fastapi.endpoint"].create(
            {
                "name": "Users",
                "app": "profile",
                "root_path": "/test-vendor/users",
                "user_id": self.api_user.id,
                "resource_ids": [
                    Command.create(
                        {
                            "model_id": self.resource.model_id.id,
                            "field_ids": [
                                self._field(
                                    "child_ids",
                                    children=[self._field("user_id", **user)],
                                )
                            ],
                        }
                    )
                ],
            }
        )
        copy = self.profile.copy()
        self.assertEqual(copy.root_path, "/test-vendor/v1-copy")
        self.assertEqual(
            replace(copy.resource_ids._get_spec(), id=self.resource.id),
            self.resource._get_spec(),
        )

    def test_03_invalid_field(self):
        for message, name, vals in (
            ("not supported", "image_1920", {}),
            ("cannot be written", "create_date", {"can_write": True}),
            ("lines cannot be searched", "bank_ids", {"can_search": True}),
            ("at least one lookup key", "country_id", {"key_ids": False}),
            ("given twice", "name", {"alias": "other"}),
            ("given twice", "email", {"alias": "name"}),
            ("must start with a letter", "email", {"alias": "e-mail"}),
            ("used by the filters", "email", {"alias": "or"}),
            ("Several searchable", "email", {"alias": "limit", "can_search": True}),
            ("cannot be a key", "active", {"is_key": True}),
            ("Several searchable", "email", {"alias": "sort", "can_search": True}),
            (
                "Several searchable",
                "email",
                {"alias": "name_contains", "can_search": 1},
            ),
            ("does not belong", "email", {"child_ids": [self._field("name")]}),
        ):
            with (
                self.subTest(field=name, message=message),
                self.assertRaisesRegex(ValidationError, message),
            ):
                self._add_field(name, **vals)
        with self.assertRaisesRegex(ValidationError, "does not belong"):
            self.resource.field_ids = [self._field("code", model="res.country")]
        with self.assertRaisesRegex(ValidationError, "lookup key is not"):
            country_code = self.env["ir.model.fields"]._get("res.country", "code")
            self._add_field("user_id", key_ids=[Command.set(country_code.ids)])

        # Other fields of a related record
        parent = self._get_line("parent")
        for message, child in (
            ("does not belong", self._field("code", model="res.country")),
            ("already a lookup key", self._field("ref")),
            ("already a lookup key", self._field("email", alias="name")),
            ("one of its filters", self._field("email", alias="name_contains")),
            ("use the lookup keys", self._field("email", is_key=True)),
        ):
            with (
                self.subTest(message=message),
                self.assertRaisesRegex(ValidationError, message),
            ):
                parent.child_ids = [child]
        # The parameters of each level are distinct
        with self.assertRaisesRegex(ValidationError, "Several searchable"):
            parent.child_ids = [
                self._field("color", can_search=True),
                self._field("email", alias="color_gt", can_search=True),
            ]
        parent.child_ids = [self._field("email", alias="limit", can_search=True)]
        parent.child_ids.alias = "email"
        with self.assertRaisesRegex(ValidationError, "already a lookup key"):
            parent.key_ids += parent.child_ids.field_id

        # Same checks from the form of a field, and when it is moved
        code = self._get_line("code")
        for message, vals in (
            ("given twice", {"alias": "name"}),
            ("Several searchable", {"alias": "limit"}),
            ("does not belong", {"resource_id": self._create_tag_resource().id}),
        ):
            with (
                self.subTest(vals=vals),
                self.assertRaisesRegex(ValidationError, message),
            ):
                code.write(vals)

    def test_04_invalid_resource(self):
        with self.assertRaisesRegex(ValidationError, "does not belong"):
            model = self._create_tag_resource().model_id
            self.resource.write({"model_id": model.id, "domain": False})
        for vals in (
            {"path": "Vendors"},
            {"path": "a/b"},
            {"domain": "[('unknown', '=', 1)]"},
            {"domain": "["},
            {"allowed_callback_url": "vendor-a.example.com"},
            {"allowed_callback_url": "ftp://vendor-a.example.com"},
            {"allowed_callback_url": "https://user:pwd@vendor-a.example.com"},
            {"allowed_callback_url": "https://vendor-a.example.com/odoo?a=1"},
        ):
            with self.subTest(vals=vals), self.assertRaises(ValidationError):
                self.resource.write(vals)

    def test_05_user_and_keys(self):
        """No profile without its own user, keys only for system administrators"""
        for xmlid in ("base.public_user", "base.user_root"):
            with self.assertRaisesRegex(ValidationError, "needs its own user"):
                self.profile.user_id = self.env.ref(xmlid)
        manager = new_test_user(
            self.env, "fastapi_manager", groups="fastapi.group_fastapi_manager"
        )
        profile = self.profile.with_user(manager)
        with self.assertRaises(AccessError):
            profile._generate_api_key()
        with self.assertRaises(AccessError):
            profile.action_revoke_api_keys()
        with self.assertRaises(AccessError):
            profile.resource_ids.max_limit = 1000

    def test_06_duplicate_root_path(self):
        """A path answers with the rights of one user, whatever its writing"""
        vals = {"name": "Other", "app": "profile", "user_id": self.api_user.id}
        for root_path in ("/test-vendor/v1", "/Test-Vendor/v1/"):
            with (
                self.subTest(root_path=root_path),
                self.assertRaisesRegex(ValidationError, "already used by"),
            ):
                self.profile.create({**vals, "root_path": root_path})
        self.profile.active = False
        other = self.profile.create({**vals, "root_path": "/test-vendor/v1"})
        with self.assertRaisesRegex(ValidationError, "already used by"):
            self.profile.active = True
        other.root_path = "/test-vendor/v2"
        self.profile.active = True

    def test_07_key_is_needed(self):
        """Without key, there is no way to give the record to change"""
        for vals in (
            {"action_ids": [Command.clear()]},
            {"allow_update": False},
            {
                "action_ids": [Command.clear()],
                "allow_update": False,
                "allow_attachments": True,
            },
        ):
            with (
                self.subTest(vals=vals),
                self.assertRaisesRegex(ValidationError, "choose a key field"),
            ):
                code = Command.update(self._get_line("code").id, {"is_key": False})
                self.resource.write({**vals, "field_ids": [code]})
        # Another key, in the same change
        self.resource.field_ids = [
            Command.update(self._get_line("code").id, {"is_key": False}),
            Command.update(self._get_line("name").id, {"is_key": True}),
        ]
        self.resource.write(
            {
                "allow_update": False,
                "action_ids": [Command.clear()],
                "field_ids": [
                    Command.update(self._get_line("name").id, {"is_key": False})
                ],
            }
        )

    def test_08_invalid_action(self):
        for message, method in (
            ("no public method", "unknown"),
            ("no public method", "_compute_display_name"),
            ("not the method of a button", "unlink"),
            ("not the method of a button", "name_search"),
            ("needs arguments", "check_vat_al"),
        ):
            with (
                self.subTest(method=method),
                self.assertRaisesRegex(ValidationError, message),
            ):
                self.resource.action_ids.method = method
        with self.assertRaisesRegex(ValidationError, "lowercase"):
            self.resource.action_ids.path = "Archive/all"
        # The value of an argument is needed in every call
        self.resource.action_ids.write(
            {
                "method": "check_vat_al",
                "param_ids": [Command.create({"name": "vat", "required": True})],
            }
        )
        self.assertEqual(self.resource._get_spec().actions[0].arguments, ("vat",))
        for vals in (
            {"param_ids": [Command.clear()]},
            {"param_ids": [Command.update(self._get_param_id(), {"name": "tin"})]},
        ):
            with self.assertRaisesRegex(ValidationError, "needs arguments"):
                self.resource.action_ids.write(vals)
        with self.assertRaisesRegex(ValidationError, "needs arguments"):
            self.resource.action_ids.param_ids.required = False
        # A method that extends it may give the value itself
        self.patch(
            type(self.env["res.partner"]),
            "check_vat_al",
            lambda records, **kwargs: True,
        )
        self.resource.action_ids.param_ids.required = False
        self.assertEqual(self.resource._get_spec().actions[0].arguments, ("vat",))
        self.resource.action_ids.write(
            {"method": "action_archive", "param_ids": [Command.clear()]}
        )
        with self.assertRaisesRegex(ValidationError, "address of the files"):
            self.resource.action_ids.path = "attachments"
        for context in (
            "skip_backorder",
            "{'skip_backorder': true}",
            "{'ids': [id]}",
            "{'a': 1",
            "[1]",
            "{1: 1}",
            "{[]: 1}",
        ):
            with (
                self.subTest(context=context),
                self.assertRaisesRegex(ValidationError, "the context must be like"),
            ):
                self.resource.action_ids.context = context
        for domain in ("[('unknown', '=', 1)]", "[('name'", "name"):
            with (
                self.subTest(domain=domain),
                self.assertRaisesRegex(ValidationError, "Invalid success condition"),
            ):
                self.resource.action_ids.success_domain = domain

    def test_09_invalid_action_param(self):
        action = self.resource.action_ids
        action.context = "{'fixed': 1}"
        for name, message in (
            ("payment date", "must start with a letter"),
            ("_date", "must start with a letter"),
            ("fixed", "not both"),
        ):
            with (
                self.subTest(name=name),
                self.assertRaisesRegex(ValidationError, message),
            ):
                action.param_ids = [Command.create({"name": name})]
        action.param_ids = [Command.create({"name": "date", "type": "date"})]
        with self.assertRaisesRegex(ValidationError, "'date' is either a parameter"):
            action.context = "{'date': '2026-01-01'}"
        copy = self.profile.copy({"root_path": "/test-vendor/v2"})
        self.assertEqual(copy.resource_ids.action_ids.param_ids.name, "date")

    def test_10_shared_router(self):
        """The apps of a profile have the same router until its configuration changes,
        or what it depends on"""

        def get_router():
            # Other modules may add their own ones
            router, *_others = self.profile._get_fastapi_routers()
            return router

        self._add_field("lang", can_write=True)
        router = get_router()
        self.assertIs(get_router(), router)
        self.resource.max_limit = 10
        self.assertIsNot(get_router(), router)
        router = get_router()
        Lang = self.env["res.lang"].with_context(active_test=False)
        Lang.search([("active", "=", False)], limit=1).active = True
        self.assertIsNot(get_router(), router)
