# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from datetime import timedelta

from odoo import api, fields, models
from odoo.tools.constants import GC_UNLINK_LIMIT


class FastapiProfileLog(models.Model):
    """Call of an external system and its answer. Only shown to system administrators:
    it holds values that other users may not be allowed to read."""

    _name = "fastapi.profile.log"
    _description = "API Profile Log"
    _rec_name = "route"
    _order = "id desc"

    endpoint_id = fields.Many2one(
        comodel_name="fastapi.endpoint",
        string="API Profile",
        required=True,
        readonly=True,
        ondelete="cascade",
        index=True,
    )
    route = fields.Char(string="Path", readonly=True)
    model = fields.Char(readonly=True)
    function_name = fields.Char(string="Operation", readonly=True)
    status_code = fields.Integer(string="Status", readonly=True, aggregator=None)
    request = fields.Text(readonly=True)
    response = fields.Text(readonly=True)

    @api.model
    def _log_call(self, new_cursor=False, **vals):
        """Store a call, in its own transaction when the one of the call was rolled
        back"""
        if new_cursor:
            with self.env.registry.cursor() as cr:
                self.with_env(self.env(cr=cr))._log_call(**vals)
            return
        for name in ("route", "request", "response"):
            vals[name] = vals[name].replace("\0", "")  # refused by PostgreSQL
        self.sudo().create(vals)

    @api.autovacuum
    def _gc_logs(self):
        """Delete the logs older than the number of days of their profile"""
        done = 0
        remaining = False
        profiles = self.env["fastapi.endpoint"].with_context(active_test=False)
        for profile in profiles.search([("log_days", ">", 0)]):
            deadline = fields.Datetime.now() - timedelta(days=profile.log_days)
            logs = self.search(
                [("endpoint_id", "=", profile.id), ("create_date", "<", deadline)],
                limit=GC_UNLINK_LIMIT,
            )
            done += len(logs)
            remaining |= len(logs) == GC_UNLINK_LIMIT
            logs.unlink()
        return done, remaining
