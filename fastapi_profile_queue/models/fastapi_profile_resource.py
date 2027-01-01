# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import hashlib
import json
from typing import Any

import psycopg2
from fastapi import HTTPException, status
from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError

from odoo import fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import json_default

from odoo.addons.fastapi.error_handlers import convert_exception_to_status_body
from odoo.addons.fastapi_profile.schemas import (
    body_model,
    get_key_filters,
    key_model,
)


class FastapiProfileResource(models.Model):
    _inherit = "fastapi.profile.resource"

    send_job_result = fields.Boolean(
        string="Send Job Results",
        help="When a call done in the background ends, successfully or not, its result "
        "is sent to the 'callback_url' of the call, else to the one given before for "
        "the record.",
    )

    def _delay_call(self, name, function, spec, **kwargs):
        """Save a call of the external system, see ``call_runner``. Return its job."""
        self.ensure_one()
        endpoint = self.sudo().endpoint_id
        Api = self.env["fastapi.profile.api"]
        keys = kwargs.get("keys") or Api._get_new_key(spec, kwargs["values"])
        job_key = False
        if keys:
            name = f"{name} {Api._dump_keys(keys)}"
            job_key = json.dumps(
                [endpoint.id, spec.model, sorted(keys.items())], default=json_default
            )
            job_key = hashlib.sha256(job_key.encode()).hexdigest()
        job = self.with_delay(description=name)._call_job(function, **kwargs)
        job = job.db_record()
        job.write({"fastapi_endpoint_id": endpoint.id, "fastapi_key": job_key})
        return job

    def _call_job(self, function, **kwargs):
        """Do a call of the external system, and return its answer. A call that is
        refused is a job that failed: an administrator can requeue it."""
        self.env["queue.job"]._get_running_job()._check_previous_job()
        # Odoo refuses a commit inside a savepoint with flush, see *Allow Commit*
        savepoint = self.env.cr.savepoint(flush=False)
        try:
            status_code, response = self._run_call(function, **kwargs)
            self.env.cr.flush()
        except psycopg2.OperationalError:
            raise  # e.g. another user changes the record: queue_job tries again
        except Exception as exc:
            error = exc
            if isinstance(exc, psycopg2.IntegrityError):
                self.env.transaction.clear()
                savepoint.rollback()
                error = self._get_constraint_error(exc)
            status_code, body = convert_exception_to_status_body(error)
            if status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR:
                raise
            # With keywords: the message of the job is the status and the detail
            raise HTTPException(status_code=status_code, detail=body["detail"]) from exc
        # The same text as the answer of a direct call, e.g. for the dates
        answer = {"status_code": status_code, "response": response}
        return TypeAdapter(dict[str, Any]).dump_json(answer).decode()

    def _run_call(self, function, **kwargs):
        """As a direct call: with the user and the configuration of the profile"""
        resource = self.sudo().exists()
        spec = resource._get_spec() if resource.endpoint_id.active else None
        self._check_call(spec, function, **kwargs)
        endpoint = resource.endpoint_id
        company_ids = endpoint.company_id.ids
        env = self.with_context(allowed_company_ids=company_ids).env
        env = env(user=endpoint.user_id.id)
        env.transaction.default_env = env  # see authenticated_env
        return getattr(env["fastapi.profile.api"], function)(spec, **kwargs)

    def _check_call(self, spec, function, values, keys=None, action=None):
        """The configuration may have changed since the call was received. A name that
        is not used anymore cannot be ignored: without its key, a call would change
        another record."""
        error = self.env._("The API profile does not allow this call anymore.")
        Body = spec and body_model(spec, function, action)
        if not Body:
            raise UserError(error)
        try:
            Body.model_validate(values)
            if keys is not None:
                key_model(spec).model_validate(keys)
        except PydanticValidationError as exc:
            details = [
                f"{'.'.join(map(str, item['loc']))}: {item['msg']}"
                for item in exc.errors()
            ]
            raise UserError("\n".join([error, *details])) from exc

    def _find_callback(self, values, keys=None):
        """Callback URL given before for the record of a call, if any"""
        self.ensure_one()
        Callback = self.env["fastapi.profile.callback"]
        Api = self.env["fastapi.profile.api"]
        spec = self._get_spec()
        filters = get_key_filters(spec.fields)
        keys = keys or Api._get_new_key(spec, values)
        # A name that is not used anymore is not in the domain: without it, the key
        # would match another record
        if not keys or set(keys) - {item.param for item in filters}:
            return Callback
        # The call may have archived the record, or moved it out of the domain
        Model = self.env[spec.model].with_context(active_test=False)
        record = Model.search(Api._get_filter_domain(filters, keys), limit=2)
        if len(record) != 1:
            return Callback
        return Callback.search(
            [
                ("resource_id", "=", self.id),
                ("res_model", "=", record._name),
                ("res_id", "=", record.id),
            ]
        )

    def _get_constraint_error(self, exc):
        """As Odoo does for a direct call, see ``odoo.http.retrying``"""
        model = self.env["base"]
        for name, model_class in self.env.registry.items():
            if model_class._table == exc.diag.table_name:
                model = self.env[name]
                break
        return ValidationError(
            self.env._(
                "The operation cannot be completed: %s",
                model._sql_error_to_message(exc),
            )
        )
