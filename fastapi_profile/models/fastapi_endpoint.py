# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from odoo.addons.base.models.res_users import check_identity

from ..routers import build_router


class FastapiEndpoint(models.Model):
    _inherit = "fastapi.endpoint"

    app = fields.Selection(
        selection_add=[("profile", "API Profile")], ondelete={"profile": "cascade"}
    )
    resource_ids = fields.One2many(
        comodel_name="fastapi.profile.resource",
        inverse_name="endpoint_id",
        string="Resources",
        copy=True,
    )
    log_calls = fields.Boolean(
        default=True,
        help="Store the calls and their answers in the logs, except the ones without "
        "a valid API key.",
    )
    log_days = fields.Integer(
        string="Keep Logs (Days)",
        default=30,
        help="Older logs are deleted once a day. 0: they are kept.",
    )
    api_key_count = fields.Integer(
        string="Active API Keys", compute="_compute_api_key_count"
    )

    @api.depends("user_id")
    def _compute_api_key_count(self):
        for rec in self:
            rec.api_key_count = len(rec._get_api_keys())

    @api.constrains("app", "user_id")
    def _check_profile_user(self):
        for rec in self:
            user = rec.user_id
            if rec.app == "profile" and (
                not user or user._is_public() or user._is_superuser()
            ):
                raise ValidationError(
                    self.env._(
                        "API profile '%s' needs its own user: its access rights are "
                        "the upper limit of what the API can do.",
                        rec.name,
                    )
                )

    @api.constrains("active", "app", "root_path")
    def _check_profile_root_path(self):
        """The path of a call gives the user: two endpoints cannot share it"""
        for rec in self.filtered("active"):
            path = rec._normalize_url_path(rec.root_path)
            for other in self.sudo().search([("id", "!=", rec.id)]):
                if (
                    "profile" in (rec.app, other.app)
                    and other._normalize_url_path(other.root_path) == path
                ):
                    raise ValidationError(
                        self.env._(
                            "Root path '%(path)s' is already used by '%(name)s'.",
                            path=rec.root_path,
                            name=other.name,
                        )
                    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("app") == "profile":
                # Stateless, and the documentation is public when enabled
                vals.setdefault("save_http_session", False)
                vals.setdefault("expose_doc_urls", False)
        records = super().create(vals_list)
        records._sync_profile_routes()
        return records

    def write(self, vals):
        res = super().write(vals)
        self._sync_profile_routes()
        return res

    def copy_data(self, default=None):
        vals_list = super().copy_data(default)
        for rec, vals in zip(self, vals_list, strict=True):
            if rec.app == "profile":
                vals.setdefault("root_path", f"{rec.root_path}-copy")
        return vals_list

    def get_formview_id(self, access_uid=None):
        """Links to a profile open its own form"""
        if self.app == "profile":
            return self.env.ref("fastapi_profile.fastapi_endpoint_view_form").id
        return super().get_formview_id(access_uid=access_uid)

    def _sync_profile_routes(self):
        """Profiles are online once saved, without 'Sync Registry'"""
        profiles = self.filtered(
            lambda rec: rec.app == "profile" and not rec.registry_sync
        )
        if profiles:  # write() is called again
            profiles.action_sync_registry()

    def _handle_registry_sync_post_commit(self, record_ids=None):
        """Use a new cursor: Odoo 20 closes the one of the request before running
        the post-commit hooks. To be dropped once endpoint_route_handler does it."""
        with self.env.registry.cursor() as cr:
            self.with_env(self.env(cr=cr))._handle_registry_sync(record_ids)

    @api.model
    def _fastapi_app_fields(self):
        return [
            *super()._fastapi_app_fields(),
            "app",
            "company_id",
            "description",
            "log_calls",
            "name",
        ]

    def _get_fastapi_routers(self):
        if self.app == "profile":
            resources = tuple(resource._get_spec() for resource in self.resource_ids)
            return [self._get_profile_router(resources, self.log_calls)]
        return super()._get_fastapi_routers()

    @api.model
    @api.ormcache("resources", "log_calls", cache="routing")
    def _get_profile_router(self, resources, log_calls):
        """Router shared by the apps of the profile, most of their time and memory:
        OCA fastapi keeps one app per path called, and builds them again once Odoo
        clears any cache. The key is the configuration itself: a selection may change
        without it, e.g. the languages."""
        return build_router(resources, log_calls, self._get_call_responses())

    @api.model
    def _get_call_responses(self):
        """Other answers of the calls changing records, for the documentation: a
        module overriding ``call_runner`` adds its own ones."""
        return {}

    @api.model
    def _get_api_key_scope(self, endpoint_id):
        """Scope of the keys of a profile. Odoo compares scopes as is: these keys
        are refused by other profiles, /json/2 and XML-RPC."""
        return f"{self._name}:{endpoint_id}"

    def _get_api_keys(self):
        self.ensure_one()
        return (
            self.env["res.users.apikeys"]
            .sudo()
            .search(
                [
                    ("scope", "=", self._get_api_key_scope(self._origin.id)),
                    ("user_id", "=", self.user_id.id),
                ]
            )
        )

    def _check_manage_api_keys(self):
        """A key gives the rights of another user"""
        if not self.env.is_system():
            raise AccessError(
                self.env._("Only a system administrator can manage these API keys.")
            )

    def _generate_api_key(self):
        """New key of the profile, without expiration date. It is not stored."""
        self.ensure_one()
        self._check_manage_api_keys()
        return (
            self.env["res.users.apikeys"]
            .with_user(self.user_id)
            .sudo()
            ._generate(self._get_api_key_scope(self.id), self.name, None)
        )

    @check_identity
    def action_generate_api_key(self):
        key = self._generate_api_key()
        return {
            "type": "ir.actions.act_window",
            "res_model": "res.users.apikeys.show",
            "name": self.env._("Save your API Key"),
            "views": [(False, "form")],
            "target": "new",
            "context": {
                "default_key": key,
                "default_scope": self._get_api_key_scope(self.id),
                "default_base_url": f"{self.get_base_url()}{self.root_path}",
            },
        }

    def action_revoke_api_keys(self):
        """Remove every key of the profile, also the ones of its former users"""
        self._check_manage_api_keys()
        scopes = [self._get_api_key_scope(rec.id) for rec in self]
        self.env["res.users.apikeys"].sudo().search([("scope", "in", scopes)])._remove()
