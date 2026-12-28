# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import logging
import re
from functools import partial
from urllib.parse import unquote, urlsplit

import requests

from odoo import SUPERUSER_ID, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.urls import urljoin

_logger = logging.getLogger(__name__)

# Once decoded, some servers still read them as '..' or '/'
UNSAFE_PATH_RE = re.compile(r"\\|%2e|%2f|%5c", re.IGNORECASE)


def get_allowed_url(url, allowed_url):
    """``url`` when it starts with ``allowed_url`` and stays inside it, else None"""
    try:
        url = urljoin((allowed_url or "").rstrip("/"), url)
    except ValueError:
        return None
    return None if UNSAFE_PATH_RE.search(unquote(urlsplit(url).path)) else url


class FastapiProfileCallback(models.Model):
    """Address given by an external system, to be called when a record changes"""

    _name = "fastapi.profile.callback"
    _description = "API Profile Callback URL"
    _order = "id desc"
    _rec_name = "url"
    # In seconds. As the webhooks of Odoo: a slow system does not block the users.
    _call_timeout = 1

    resource_id = fields.Many2one(
        comodel_name="fastapi.profile.resource",
        required=True,
        readonly=True,
        ondelete="cascade",
    )
    endpoint_id = fields.Many2one(
        related="resource_id.endpoint_id", string="API Profile"
    )
    res_model = fields.Char(string="Model", required=True, readonly=True)
    res_id = fields.Many2oneReference(
        string="Record", model_field="res_model", required=True, readonly=True
    )
    url = fields.Char(string="Callback URL", required=True, readonly=True)
    last_call_date = fields.Datetime(string="Last Call", readonly=True)
    last_error = fields.Char(readonly=True, help="Empty when the last call succeeded")

    _record_uniq = models.Constraint(
        "UNIQUE(resource_id, res_model, res_id)",
        "A record has one callback URL per resource.",
    )
    _record_idx = models.Index("(res_model, res_id)")

    @api.model
    def _set_url(self, resource, record, url):
        """Save the address given for a record, None to stop the calls"""
        record.check_access("write")
        callback = self.sudo().search(
            [
                ("resource_id", "=", resource.id),
                ("res_model", "=", record._name),
                ("res_id", "=", record.id),
            ]
        )
        if not url:
            callback.unlink()
            return
        url = get_allowed_url(url, resource.allowed_callback_url)
        if not url:
            raise ValidationError(
                self.env._("'callback_url': the API profile does not allow this URL.")
            )
        if callback.url == url:
            return
        if callback:
            callback.url = url
        else:
            # Another call may be creating it
            self.env["fastapi.profile.lock"]._acquire(
                f"{self._name} {resource.id} {record._name} {record.id}"
            )
            self.sudo().create(
                {
                    "resource_id": resource.id,
                    "res_model": record._name,
                    "res_id": record.id,
                    "url": url,
                }
            )

    @api.model
    def _call_after_commit(self, record, payload):
        """Nothing is sent when the transaction is rolled back"""
        postcommit = self.env.cr.postcommit
        calls = postcommit.data.setdefault(self._name, [])
        if not calls:
            postcommit.add(partial(self._run_calls, calls))
        calls.append((record._name, record.id, payload))

    @api.model
    def _run_calls(self, calls):
        for res_model, res_id, payload in calls:
            try:
                self._call(res_model, res_id, payload)
            except Exception:
                # The changes of the user are saved, this is not an error for them
                _logger.exception(
                    "Callback URL of %s(%s) could not be called", res_model, res_id
                )

    @api.model
    def _call(self, res_model, res_id, payload):
        """Send the payload to the addresses given for a record. No connection to the
        database is kept while waiting for the answers."""
        with self.env.registry.cursor() as cr:
            Callback = self.with_env(api.Environment(cr, SUPERUSER_ID, {}))
            callbacks = Callback._get_callbacks(res_model, res_id)
            targets = [callback._get_target() for callback in callbacks]
        for target in targets:
            self._call_target(target, payload)

    @api.model
    def _get_callbacks(self, res_model, res_id):
        """One address for each external system which gave one for the record"""
        return self.search(
            [
                ("res_model", "=", res_model),
                ("res_id", "=", res_id),
                ("resource_id.endpoint_id.active", "=", True),
                # Emptied to stop the calls
                ("resource_id.allowed_callback_url", "!=", False),
            ]
        )

    def _get_target(self):
        """What ``_call_target`` needs, as plain values"""
        self.ensure_one()
        return {
            "id": self.id,
            "record": f"{self.res_model}({self.res_id})",
            "url": self.url,
            "allowed_url": self.resource_id.allowed_callback_url,
            "profile": self.endpoint_id.name,
        }

    @api.model
    def _call_target(self, target, payload):
        """Send the payload to one address. Save the error if any, and return it."""
        if get_allowed_url(target["url"], target["allowed_url"]):
            error = self._send(target["url"], payload)
        else:
            error = "The API profile does not allow this URL anymore."
        if error:
            # The URL may hold a password of the external system: not in the logs
            _logger.warning(
                "Callback URL of %s failed, see the API profile '%s'",
                target["record"],
                target["profile"],
            )
        with self.env.registry.cursor() as cr:
            Callback = self.with_env(api.Environment(cr, SUPERUSER_ID, {}))
            # The external system may have removed its URL before it answered
            Callback.browse(target["id"]).exists().write(
                {"last_call_date": fields.Datetime.now(), "last_error": error}
            )
        return error

    @api.model
    def _send(self, url, payload):
        """Return the error if any, in English as the ones of ``requests``"""
        try:
            response = requests.post(
                url,
                data=payload.encode(),
                headers=self._get_headers(),
                timeout=self._call_timeout,
                # Only this address was checked
                allow_redirects=False,
            )
            response.raise_for_status()
        except requests.ReadTimeout:
            return f"Sent, without answer after {self._call_timeout} second(s)."
        except requests.RequestException as exc:
            return str(exc)
        if response.is_redirect:
            return "The redirection of this URL is not followed."
        return False

    @api.model
    def _get_headers(self):
        return {"Content-Type": "application/json"}

    @api.autovacuum
    def _gc_deleted_records(self):
        domain = self._get_gc_domain()
        groups = self._read_group(domain, ["res_model"], ["id:recordset"])
        for res_model, callbacks in groups:
            if res_model in self.env:
                records = self.env[res_model].browse(callbacks.mapped("res_id"))
                callbacks -= callbacks.filtered_domain(
                    [("res_id", "in", records.exists().ids)]
                )
            callbacks.unlink()

    @api.model
    def _get_gc_domain(self):
        """Callbacks that can be deleted, when their record is"""
        return []
