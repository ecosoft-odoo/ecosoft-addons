# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import hashlib

from odoo import api, fields, models
from odoo.tools import SQL


class FastapiProfileLock(models.Model):
    """One row per key of a record created by the API, to run the calls creating the
    same record one after the other. Rows are useless once the call is over."""

    _name = "fastapi.profile.lock"
    _description = "API Profile Lock"
    _log_access = False

    name = fields.Char(required=True, readonly=True)
    date = fields.Datetime(required=True, readonly=True)

    _name_uniq = models.Constraint("UNIQUE(name)", "This key is already locked.")

    @api.model
    def _acquire(self, key):
        """Wait for the other transactions using ``key``. If one was committed since
        this one started, PostgreSQL raises a serialization failure: Odoo runs the
        call again, which then sees the new record."""
        self.env.cr.execute(
            SQL(
                """
                INSERT INTO fastapi_profile_lock (name, date)
                VALUES (%s, now() AT TIME ZONE 'UTC')
                ON CONFLICT (name) DO UPDATE SET date = EXCLUDED.date
                """,
                hashlib.sha256(key.encode()).hexdigest(),
            ),
            log_exceptions=False,
        )

    @api.autovacuum
    def _gc_locks(self):
        self.env.cr.execute(
            "DELETE FROM fastapi_profile_lock "
            "WHERE date < now() AT TIME ZONE 'UTC' - INTERVAL '1 day'"
        )
