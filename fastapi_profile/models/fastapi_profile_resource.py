# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import re

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from ..schemas import CALLBACK_URL, ResourceSpec

PATH_RE = re.compile(r"[a-z0-9]+([_-][a-z0-9]+)*")
# A server and a path: no user, password nor parameter
BASE_URL_RE = re.compile(r"https?://[^\s/?#@\\]+(/[^\s?#\\]*)?")


class FastapiProfileResource(models.Model):
    _name = "fastapi.profile.resource"
    _description = "API Profile Resource"
    _order = "sequence, id"
    _rec_name = "path"
    # The routes are built from this configuration
    _clear_cache_name = "routing"

    endpoint_id = fields.Many2one(
        comodel_name="fastapi.endpoint",
        string="API Profile",
        required=True,
        index=True,
        ondelete="cascade",
    )
    sequence = fields.Integer(default=10)
    model_id = fields.Many2one(
        comodel_name="ir.model",
        required=True,
        ondelete="cascade",
        domain=[("abstract", "=", False), ("transient", "=", False)],
    )
    model_name = fields.Char(related="model_id.model", string="Model Name")
    path = fields.Char(
        compute="_compute_path",
        store=True,
        precompute=True,
        readonly=False,
        required=True,
        help="Address of the resource after the root path of the profile, "
        "e.g. purchase-orders",
    )
    allow_search = fields.Boolean(default=True)
    allow_create = fields.Boolean()
    allow_update = fields.Boolean()
    allow_attachments = fields.Boolean(
        help="The external system can attach files to a record, e.g. the PDF of a "
        "vendor bill. The files are not returned by the API.",
    )
    allowed_callback_url = fields.Char(
        string="Allowed Callback URL",
        help="Lets the external system give an address inside this one, as "
        "'callback_url', to be called when the record changes. An automation rule says "
        "when, with the action Send Webhook Notification. Empty: not allowed.",
    )
    max_limit = fields.Integer(
        default=100, required=True, help="Maximum number of records of one search call"
    )
    domain = fields.Char(
        string="Record Domain",
        help="Only these records can be found, updated or used by an action. The "
        "access rights of the user of the profile apply as well.",
    )
    field_ids = fields.One2many(
        comodel_name="fastapi.profile.field",
        inverse_name="resource_id",
        string="Fields",
        copy=True,
    )
    action_ids = fields.One2many(
        comodel_name="fastapi.profile.action",
        inverse_name="resource_id",
        string="Actions",
        copy=True,
    )

    _path_uniq = models.Constraint(
        "UNIQUE(endpoint_id, path)",
        "The path of a resource must be unique in the API profile.",
    )
    _max_limit_positive = models.Constraint(
        "CHECK(max_limit > 0)",
        "The maximum limit must be positive.",
    )

    @api.depends("model_id")
    def _compute_path(self):
        for rec in self:
            rec.path = (rec.model_name or "").replace(".", "-").replace("_", "-")

    @api.constrains("path")
    def _check_path(self):
        for rec in self:
            if not PATH_RE.fullmatch(rec.path):
                raise ValidationError(
                    self.env._(
                        "Path '%s' can only have lowercase letters, digits, '-' and "
                        "'_', e.g. purchase-orders.",
                        rec.path,
                    )
                )

    @api.constrains("domain", "model_id")
    def _check_domain(self):
        for rec in self:
            try:
                domain = self.env["fastapi.profile.api"]._eval_domain(rec.domain)
                domain.validate(self.env[rec.model_name].sudo())
            except Exception as exc:
                raise ValidationError(
                    self.env._(
                        "Invalid record domain of '%(path)s': %(error)s",
                        path=rec.path,
                        error=exc,
                    )
                ) from exc

    @api.constrains("model_id")
    def _check_fields(self):
        """The fields and the actions must belong to the new model"""
        self.field_ids._check_configuration()
        self.action_ids._check_method()
        self.action_ids._check_success_domain()

    @api.constrains("allow_update", "allow_attachments", "field_ids", "action_ids")
    def _check_key(self):
        for rec in self:
            if (
                rec.allow_update or rec.allow_attachments or rec.action_ids
            ) and not any(rec.field_ids.mapped("is_key")):
                raise ValidationError(
                    self.env._(
                        "'%s': choose a key field, it gives the record to update, to "
                        "attach files to or to run an action on.",
                        rec.path,
                    )
                )

    @api.constrains("allowed_callback_url")
    def _check_callback_url(self):
        for rec in self.filtered("allowed_callback_url"):
            if not BASE_URL_RE.fullmatch(rec.allowed_callback_url):
                raise ValidationError(
                    self.env._(
                        "'%(path)s': the allowed callback URL must be like %(example)s",
                        path=rec.path,
                        example="https://vendor-a.example.com/odoo",
                    )
                )
            if CALLBACK_URL in rec.field_ids.mapped("alias"):
                raise ValidationError(
                    self.env._(
                        "'%(path)s': the API name '%(name)s' is used by the callback "
                        "URL, change the one of the field.",
                        path=rec.path,
                        name=CALLBACK_URL,
                    )
                )

    def action_open_automations(self):
        """Choose when Odoo calls the callback URLs"""
        self.ensure_one()
        if "base.automation" not in self.env:
            raise UserError(
                self.env._(
                    "Install the module Automation Rules (base_automation) to choose "
                    "when Odoo calls the external system."
                )
            )
        action = self.env["ir.actions.act_window"]._for_xml_id(
            "base_automation.base_automation_act"
        )
        action["domain"] = [
            ("model_id", "=", self.model_id.id),
            ("action_server_ids.webhook_to_callback", "=", True),
        ]
        action["context"] = {
            "default_model_id": self.model_id.id,
            # Not a "default_" key: they are not given to the actions of the rule
            "new_action_to_callback": True,
        }
        return action

    def _get_spec(self):
        self.ensure_one()
        return ResourceSpec(
            id=self.id,
            path=self.path,
            model=self.model_name,
            label=self.model_id.name,
            domain=self.domain or "[]",
            max_limit=self.max_limit,
            allow_search=self.allow_search,
            allow_create=self.allow_create,
            allow_update=self.allow_update,
            allow_attachments=self.allow_attachments,
            allowed_callback_url=self.allowed_callback_url or "",
            fields=tuple(line._get_spec() for line in self.field_ids),
            actions=tuple(action._get_spec() for action in self.action_ids),
        )
