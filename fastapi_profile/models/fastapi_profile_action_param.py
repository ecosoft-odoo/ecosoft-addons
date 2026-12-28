# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from ..schemas import FieldSpec
from .fastapi_profile_field import ALIAS_RE


class FastapiProfileActionParam(models.Model):
    _name = "fastapi.profile.action.param"
    _description = "API Profile Action Parameter"
    _order = "sequence, id"
    # The routes are built from this configuration
    _clear_cache_name = "routing"

    action_id = fields.Many2one(
        comodel_name="fastapi.profile.action",
        required=True,
        index=True,
        ondelete="cascade",
    )
    sequence = fields.Integer(default=10)
    name = fields.Char(
        required=True,
        copy=True,  # else Odoo adds "(copy)"
        help="Name in the call. The method gets the value as its argument with the "
        "same name, or finds it in its context.",
    )
    type = fields.Selection(
        selection=[
            ("char", "Text"),
            ("integer", "Integer"),
            ("float", "Decimal"),
            ("boolean", "Yes / No"),
            ("date", "Date"),
            ("datetime", "Date & Time"),
        ],
        required=True,
        default="char",
    )
    required = fields.Boolean(help="The call is refused without this value")

    _name_uniq = models.Constraint(
        "UNIQUE(action_id, name)",
        "The name of a parameter must be unique in the action.",
    )

    @api.constrains("name", "action_id")
    def _check_name(self):
        for rec in self:
            if not ALIAS_RE.fullmatch(rec.name):
                raise ValidationError(
                    self.env._(
                        "Parameter '%s' must start with a letter, and only have "
                        "letters, digits and '_'.",
                        rec.name,
                    )
                )
        self.action_id._check_params()

    @api.constrains("name", "required", "action_id")
    def _check_method(self):
        self.action_id._check_method()

    def _get_spec(self):
        self.ensure_one()
        return FieldSpec(
            name=self.name,
            alias=self.name,
            type=self.type,
            can_write=True,
            required=self.required,
        )
