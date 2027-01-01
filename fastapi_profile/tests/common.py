# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import json

import requests

from odoo.fields import Command
from odoo.tests.common import new_test_user

from odoo.addons.fastapi.pools import fastapi_app_pool

ALLOWED_URL = "https://caller.example.com/odoo"
URL = f"{ALLOWED_URL}/vendors/1?token=abc"


class ApiProfileCommon:
    """Profile of an external system managing vendors (res.partner)"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(
            context=dict(
                cls.env.context,
                tracking_disable=True,
                # Same results when fastapi_profile_queue is installed
                queue_job__no_delay=True,
            )
        )
        cls.api_user = new_test_user(
            cls.env,
            # One per class: they can be run at the same time on a database
            login=f"api_user_{cls.__name__.lower()}",
            groups="base.group_user,base.group_partner_manager",
        )
        cls.tag_vendor, cls.tag_other = cls.env["res.partner.category"].create(
            [{"name": "API Vendor"}, {"name": "API Other"}]
        )
        cls.parent, cls.hidden = cls.env["res.partner"].create(
            [
                {
                    "name": "API Holding",
                    "ref": "HOLD-1",
                    "category_id": [Command.set(cls.tag_vendor.ids)],
                },
                {
                    "name": "API Hidden",
                    "ref": "HIDE-1",
                    "category_id": [Command.set(cls.tag_other.ids)],
                },
            ]
        )
        cls.profile = cls.env["fastapi.endpoint"].create(
            {
                "name": "Vendor System",
                "app": "profile",
                "root_path": "/test-vendor/v1",
                "user_id": cls.api_user.id,
                "resource_ids": [Command.create(cls._get_resource_vals())],
            }
        )
        cls.resource = cls.profile.resource_ids

    @classmethod
    def _get_resource_vals(cls):
        return {
            "model_id": cls.env["ir.model"]._get_id("res.partner"),
            "path": "vendors",
            "allow_create": True,
            "allow_update": True,
            "max_limit": 50,
            "domain": "[('category_id.name', '=', 'API Vendor')]",
            "field_ids": [
                cls._field("name", can_write=True, required=True, can_search=True),
                cls._field(
                    "ref", alias="code", can_write=True, can_search=True, is_key=True
                ),
                cls._field("type", can_write=True, can_search=True),
                cls._field("write_date", alias="updated_at", can_search=True),
                cls._field("comment", can_read=False, can_write=True),
                cls._field(
                    "parent_id", keys=["ref", "name"], can_write=True, can_search=True
                ),
                cls._field("category_id", alias="tags", can_write=True),
                cls._field(
                    "child_ids",
                    alias="contacts",
                    can_write=True,
                    children=[
                        cls._field("name", can_write=True, required=True, is_key=True),
                        cls._field("category_id", alias="tags", can_write=True),
                    ],
                ),
            ],
            "action_ids": [
                Command.create({"path": "archive", "method": "action_archive"})
            ],
        }

    @classmethod
    def _field(cls, name, model="res.partner", keys=None, children=None, **vals):
        IrFields = cls.env["ir.model.fields"]
        field = IrFields._get(model, name)
        vals["field_id"] = field.id
        if keys:
            key_ids = [IrFields._get(field.relation, key).id for key in keys]
            vals["key_ids"] = [Command.set(key_ids)]
        if children:
            vals["child_ids"] = children
        return Command.create(vals)

    def _get_line(self, alias):
        return self.resource.field_ids.filtered(lambda line: line.alias == alias)


class ApiProfileHttpCommon(ApiProfileCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Done after commit on a real server
        cls.profile._handle_registry_sync()
        fastapi_app_pool.invalidate(cls.env)
        cls.addClassCleanup(fastapi_app_pool.invalidate, cls.env)
        cls.api_key = cls.profile._generate_api_key()

    def _call(
        self,
        params=None,
        body=None,
        key=None,
        path="/test-vendor/v1/vendors",
        method=None,
        headers=None,
    ):
        """GET with query parameters, or POST when there is a body"""
        headers = {"Authorization": f"Bearer {key or self.api_key}", **(headers or {})}
        if body is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(body)
        return self.url_open(
            path, data=body, params=params, headers=headers, method=method
        )

    def _configure(self, record, **vals):
        """Change the configuration. The apps are built again after the commit,
        which does not happen in a test."""
        record.write(vals)
        fastapi_app_pool.invalidate(self.env)
        self.addCleanup(fastapi_app_pool.invalidate, self.env)


class ApiProfileCallbackCommon(ApiProfileCommon):
    """The external system can give an address for a vendor, called by the webhook
    action of Odoo"""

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

    def _run_action(self, records=None, **context):
        """Run the webhook action, as an automation rule does"""
        records = records or self.vendor
        self.webhook.with_context(
            active_model=records._name, active_ids=records.ids, **context
        ).run()

    def _get_answer(self, status=200, headers=None):
        """Answer of the external system"""
        answer = requests.Response()
        answer.status_code = status
        answer.headers.update(headers or {})
        return answer
