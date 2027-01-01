# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import json
from collections import defaultdict
from dataclasses import replace

from fastapi import HTTPException, status

from odoo import api, models
from odoo.exceptions import UserError, ValidationError
from odoo.fields import Command, Domain
from odoo.models import BaseModel, get_public_method
from odoo.tools import json_default
from odoo.tools.safe_eval import safe_eval

from ..schemas import (
    ATTACHMENTS_PATH,
    CALLBACK_URL,
    LOOKUP_TYPES,
    OR_PREFIX,
    PAGING_PARAMS,
    SORT_PARAM,
    get_filters,
    get_key_filters,
)


class FastapiProfileApi(models.AbstractModel):
    """What the routes of an API profile do. Everything runs as the user of the
    profile: its access rights are the upper limit, the profile only narrows
    them. The calls changing records return the status and the body of the answer,
    see ``call_runner``."""

    _name = "fastapi.profile.api"
    _inherit = "fastapi.profile.record"
    _description = "API Profile Calls"

    @api.model
    def _eval_domain(self, domain):
        return Domain(
            safe_eval(
                domain or "[]",
                {
                    "uid": self.env.uid,
                    "company_id": self.env.company.id,
                    "company_ids": self.env.companies.ids,
                },
            )
        )

    @api.model
    def _search_records(self, resource, params):
        """Page of records matching the query parameters, within the domain of
        the resource"""
        domain = self._eval_domain(resource.domain)
        domain &= self._get_search_domain(get_filters(resource.fields), params)
        limit, offset = (params[name] for name in PAGING_PARAMS)
        Model = self.env[resource.model]
        records = Model.search_fetch(
            domain,
            [field.name for field in resource.fields if field.can_read],
            limit=limit,
            offset=offset,
            order=self._get_order(resource, params.get(SORT_PARAM, [])),
        )
        # As the lists of Odoo: the last page gives the total
        count = offset + len(records)
        if len(records) == limit or (offset and not records):
            count = Model.search_count(domain)
        return {
            "count": count,
            "items": self._read_records(records, resource.fields),
        }

    @api.model
    def _get_order(self, resource, sort):
        """The id comes last: the pages do not overlap"""
        names = {field.alias: field.name for field in resource.fields}
        order = {
            names[item.removeprefix("-")]: "desc" if item.startswith("-") else "asc"
            for item in sort
        }
        order.setdefault("id", "asc")
        return ", ".join(f"{name} {direction}" for name, direction in order.items())

    @api.model
    def _get_search_domain(self, filters, params):
        """All the filters match, and at least one of the ones with 'or.'"""
        domain = self._get_filter_domain(filters, params)
        or_params = {
            name.removeprefix(OR_PREFIX): value
            for name, value in params.items()
            if name.startswith(OR_PREFIX)
        }
        if or_params:
            domain &= Domain.OR(
                self._get_filter_domain([item], or_params)
                for item in filters
                if item.param in or_params
            )
        return domain

    @api.model
    def _get_filter_domain(self, filters, params):
        domains = []
        related = defaultdict(list)
        for item in filters:
            if item.param not in params:
                continue
            name, *path = item.path
            if path:
                related[name].append(replace(item, path=tuple(path)))
                continue
            value = params[item.param]
            if item.operator == "in":
                value = [self._to_odoo_value(item.field, sub) for sub in value]
            else:
                value = self._to_odoo_value(item.field, value)
            domains.append(Domain(name, item.operator, value))
        # One related record, e.g. one line, matches all its conditions
        domains += [
            Domain(name, "any", self._get_filter_domain(sub_filters, params))
            for name, sub_filters in related.items()
        ]
        return Domain.AND(domains)

    @api.model
    def _create_or_update_record(self, resource, values):
        """Update the record with the same key, else create it"""
        keys = self._get_new_key(resource, values)
        self._lock_key(resource, keys)
        record = self._search_by_key(resource, keys)
        if not record:
            return self._create_record(resource, values)
        aliases = {field.alias for field in resource.fields if field.is_key}
        self._write_record(
            resource,
            record,
            {alias: value for alias, value in values.items() if alias not in aliases},
        )
        return status.HTTP_200_OK, self._get_result(resource, record)

    @api.model
    def _create_record(self, resource, values):
        self._check_duplicate(resource, values)
        Model = self.env[resource.model]
        record = Model.create(
            self._prepare_vals(Model, values, resource.fields, self.env.company.id)
        )
        self._set_callback_url(resource, record, values)
        return status.HTTP_201_CREATED, self._get_result(resource, record)

    @api.model
    def _update_record(self, resource, keys, values):
        record = self._find_record(resource, keys)
        self._write_record(resource, record, values)
        return status.HTTP_200_OK, self._get_result(resource, record)

    @api.model
    def _write_record(self, resource, record, values):
        """Lists are {"mode": ..., "records": [...]}, or replaced when given alone"""
        self._set_callback_url(resource, record, values)
        company_id = self.env.company.id
        if "company_id" in record._fields:
            company_id = record.company_id.id or company_id
        line_fields = [field for field in resource.fields if field.type == "one2many"]
        fields = [field for field in resource.fields if field not in line_fields]
        vals = self._prepare_vals(record, values, fields, company_id)
        company_id = vals.get("company_id", company_id)
        for field in line_fields:
            if field.alias in values:
                vals[field.name] = self._get_line_commands(
                    record, field, values[field.alias], company_id
                )
        if vals:
            record.write(vals)

    @api.model
    def _set_callback_url(self, resource, record, values):
        """Address called when the record changes, see ir.actions.server"""
        if resource.allowed_callback_url and CALLBACK_URL in values:
            self.env["fastapi.profile.callback"]._set_url(
                resource, record, values[CALLBACK_URL]
            )

    @api.model
    def _get_line_commands(self, record, field, change, company_id):
        """ORM commands replacing the lines, adding some, or updating or deleting the
        ones given by their key. The other lines do not change."""
        if not isinstance(change, dict):  # a list alone
            change = {"mode": "replace", "records": change or []}
        lines = record[field.name]
        mode = change["mode"]
        commands = []
        if mode == "replace":
            commands = [Command.delete(line_id) for line_id in lines.ids]
        if mode != "delete":
            self._prefetch_related(lines, change["records"], field.children, company_id)
        seen = set()
        for values in change["records"]:
            line = lines.browse()
            if mode in ("update", "delete"):
                keys = self._get_key_values(field.children, values)
                line = self._find_line(lines, field, keys, values, mode)
                line_key = line.id or self._dump_keys(keys)
                if line_key in seen:
                    self._raise_key_error(
                        field, keys, self.env._("is given twice in the call")
                    )
                seen.add(line_key)
            if mode == "delete":
                commands.append(Command.delete(line.id))
                continue
            # The key of an existing line does not change
            fields = [sub for sub in field.children if not (line and sub.is_key)]
            vals = self._prepare_vals(line, values, fields, company_id)
            if not line:
                commands.append(Command.create(vals))
                continue
            for name in vals:
                if line._fields[name].type == "one2many":
                    vals[name] = [
                        *(Command.delete(sub_id) for sub_id in line[name].ids),
                        *vals[name],
                    ]
            commands.append(Command.update(line.id, vals))
        if mode == "delete" and field.required and len(commands) == len(lines):
            raise ValidationError(
                self.env._("'%s': at least one line must remain.", field.alias)
            )
        return commands

    @api.model
    def _find_line(self, lines, field, keys, values, mode):
        """The line given by the key among the lines of the record, or an empty one
        when it has to be created, in mode update only"""
        domain = self._get_filter_domain(get_key_filters(field.children), keys)
        line = lines.filtered_domain(domain)
        if len(line) > 1:
            self._raise_key_error(
                field, keys, self.env._("matched more than 1 line, use another key")
            )
        if line:
            return line
        # A key given by Odoo, e.g. the id, is the one of an existing line
        if mode == "delete" or any(
            sub.is_key and not sub.can_write and values.get(sub.alias) is not None
            for sub in field.children
        ):
            self._raise_key_error(field, keys, self.env._("found no match"))
        missing = [
            sub.alias
            for sub in field.children
            if sub.can_write and sub.required and values.get(sub.alias) in (None, [])
        ]
        if missing:
            self._raise_key_error(
                field,
                keys,
                self.env._("found no match, a new line needs: %s", ", ".join(missing)),
            )
        return line

    @api.model
    def _attach_files(self, resource, keys, files):
        """Attach (name, file object) to a record. The files it already has are not
        added again, e.g. when the caller got no answer and sends its call again."""
        record = self._find_record(resource, keys)
        record.check_access("write")
        self.env["fastapi.profile.lock"]._acquire(
            json.dumps([resource.model, record.id, ATTACHMENTS_PATH])
        )
        Attachment = attachments = self.env["ir.attachment"]
        company = record._mail_get_companies()[record.id] or self.env.company
        for name, file in files:
            content = file.read()
            if not content:
                raise ValidationError(self.env._("'%s' is empty.", name))
            # What is stored may differ from the file, e.g. a large image is resized
            vals = Attachment._check_contents(
                {
                    "name": name,
                    "raw": content,
                    "res_model": record._name,
                    "res_id": record.id,
                    "company_id": company.id,
                }
            )
            attachments |= Attachment.search(
                [
                    ("res_model", "=", record._name),
                    ("res_id", "=", record.id),
                    ("name", "=", name),
                    ("checksum", "=", Attachment._compute_checksum(vals["raw"])),
                ],
                limit=1,
            ) or Attachment.create(vals)
        # Preview of the document. Not _post_add_create(): it may fill a vendor bill
        # from its file, and commits.
        if hasattr(record, "_message_set_main_attachment_id"):
            record._message_set_main_attachment_id(attachments)
        self.env.flush_all()
        return [
            {
                "id": attachment.id,
                "name": attachment.name,
                "mimetype": attachment.mimetype,
                "size": attachment.file_size,
            }
            for attachment in attachments
        ]

    @api.model
    def _run_action(self, resource, keys, action, values):
        [action] = [item for item in resource.actions if item.path == action]
        values = {
            param.name: self._to_odoo_value(param, values[param.alias])
            for param in action.params
            if param.alias in values
        }
        arguments = {
            name: values.pop(name) for name in action.arguments if name in values
        }
        context = {
            # As the buttons of Odoo do: mandatory analytic accounts are checked
            "validate_analytic": True,
            **values,
            **action.context,
        }
        record = self._find_record(resource, keys).with_context(**context)
        result = get_public_method(record, action.method)(record, **arguments)
        record = record.with_env(self.env)
        is_wizard = self._is_wizard(result)
        # A window may also be opened once the work is done, only the record tells it
        condition = self._eval_domain(action.success_domain)
        if condition.is_true():
            is_done = not is_wizard
        else:
            is_done = bool(record.filtered_domain(condition))
        if not is_done and is_wizard:
            raise UserError(
                self.env._(
                    "Odoo asks for more information in a window: this action has to "
                    "be done in Odoo for this record."
                )
            )
        if not is_done:
            raise UserError(
                self.env._(
                    "The action did not give the expected result for this record, "
                    "nothing was saved."
                )
            )
        if action.return_result:
            self.env.flush_all()
            result = json.loads(json.dumps(result, default=self._dump_value))
            return status.HTTP_200_OK, {"result": result}
        return status.HTTP_200_OK, self._get_result(resource, record)

    @api.model
    def _dump_value(self, value):
        """Records are returned as their ids"""
        return value.ids if isinstance(value, BaseModel) else json_default(value)

    @api.model
    def _is_wizard(self, result):
        """Whether the button opens a window to go on. Other windows only show the
        result, e.g. the invoice that was created."""
        if (
            not isinstance(result, dict)
            or result.get("type") != "ir.actions.act_window"
        ):
            return False
        Model = self.env.get(result.get("res_model"))
        return result.get("target") == "new" or (
            Model is not None and Model.is_transient()
        )

    @api.model
    def _get_result(self, resource, record):
        # Raise the errors of pending computations here, where they are logged
        self.env.flush_all()
        return self._read_records(record, resource.fields)[0]

    @api.model
    def _find_record(self, resource, keys):
        record = self._search_by_key(resource, keys)
        if not record:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=self.env._("%s found no match.", self._dump_keys(keys)),
            )
        return record

    @api.model
    def _search_by_key(self, resource, keys):
        """The record given by the key, within the domain of the resource"""
        domain = self._eval_domain(resource.domain)
        domain &= self._get_filter_domain(get_key_filters(resource.fields), keys)
        record = self.env[resource.model].search(domain, limit=2)
        if len(record) > 1:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=self.env._(
                    "%s matched more than 1 record.", self._dump_keys(keys)
                ),
            )
        return record

    @api.model
    def _dump_keys(self, keys):
        return json.dumps(keys, ensure_ascii=False, default=json_default)

    @api.model
    def _get_key_values(self, fields, values):
        """Key found in the values of a record, as the parameters of
        get_key_filters"""
        keys = {}
        for field in fields:
            value = values.get(field.alias)
            if not field.is_key or value is None:
                continue
            if field.type in LOOKUP_TYPES:
                for key in field.children:
                    if value.get(key.alias) is not None:
                        keys[f"{field.alias}.{key.alias}"] = value[key.alias]
            else:
                keys[field.alias] = value
        return keys

    @api.model
    def _get_new_key(self, resource, values):
        """Key of the record a call creates, if any: a part of a key is not a key"""
        key_fields = [sub for sub in resource.fields if sub.is_key and sub.can_write]
        if any(values.get(sub.alias) is None for sub in key_fields):
            return {}
        return self._get_key_values(key_fields, values)

    @api.model
    def _check_duplicate(self, resource, values):
        """Refuse a second record with the same key, e.g. when the caller got no
        answer and sends its call again. Records out of the domain count too: the
        first one may have been confirmed since."""
        keys = self._get_new_key(resource, values)
        if not keys:
            return
        self._lock_key(resource, keys)
        domain = self._get_filter_domain(get_key_filters(resource.fields), keys)
        Model = self.env[resource.model].with_context(active_test=False)
        if Model.search_count(domain, limit=1):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=self.env._("%s already exists.", self._dump_keys(keys)),
            )

    @api.model
    def _lock_key(self, resource, keys):
        self.env["fastapi.profile.lock"]._acquire(
            json.dumps([resource.model, sorted(keys.items())], default=json_default)
        )
