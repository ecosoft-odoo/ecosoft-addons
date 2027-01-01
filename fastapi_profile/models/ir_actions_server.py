# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import json

from odoo import api, fields, models


class IrActionsServer(models.Model):
    _inherit = "ir.actions.server"

    webhook_to_callback = fields.Boolean(
        string="To the Callback URL",
        help="Call the address given by each external system for the record, with the "
        "'callback_url' of its API profile, instead of one URL for all the records.",
    )

    @api.model
    def default_get(self, fields):
        """Propose to call the external system, for an action added from a profile"""
        defaults = super().default_get(fields)
        if self.env.context.get("new_action_to_callback"):
            values = {"state": "webhook", "webhook_to_callback": True}
            defaults.update({key: values[key] for key in values if key in fields})
        return defaults

    def _run_action_webhook(self, eval_context=None):
        if not self.webhook_to_callback:
            return super()._run_action_webhook(eval_context=eval_context)
        record = self.env[self.model_id.model].browse(self.env.context.get("active_id"))
        if not record:
            return None
        # Same values as the ones sent to a fixed URL
        values = {
            "_model": record._name,
            "_id": record.id,
            "_action": f"{self.name}(#{self.id})",
        }
        if self.webhook_field_ids:
            names = self.webhook_field_ids.mapped("name")
            values.update(record.read(names, load=None)[0])
        payload = json.dumps(values, sort_keys=True, default=str)
        self.env["fastapi.profile.callback"]._call_after_commit(record, payload)
        return None
