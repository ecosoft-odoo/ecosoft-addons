# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import json
from collections import defaultdict
from datetime import UTC

from odoo import api, models
from odoo.exceptions import ValidationError
from odoo.fields import Command, Domain
from odoo.tools import json_default

from ..schemas import LIST_TYPES, LOOKUP_TYPES


class FastapiProfileRecord(models.AbstractModel):
    """Values of the API to the ones of the ORM, and back. Related records are given
    by their keys instead of their Odoo ids."""

    _name = "fastapi.profile.record"
    _description = "API Profile Records"

    @api.model
    def _to_odoo_value(self, field, value):
        """Plain value of the API as expected by the ORM"""
        if value is None:
            return False
        if field.type == "datetime" and value.tzinfo:
            return value.astimezone(UTC).replace(tzinfo=None)
        return value

    @api.model
    def _prepare_vals(self, Model, values, fields, company_id):
        """ORM values of a record, its lines are created. Related records are searched
        in the company of the values, else in ``company_id``."""
        vals = {}
        given = [field for field in fields if field.alias in values]
        # The company first: the related records depend on it
        for field in sorted(given, key=lambda field: field.name != "company_id"):
            value = values[field.alias]
            company_id = vals.get("company_id", company_id)
            if field.type == "one2many":
                Line = self.env[Model._fields[field.name].comodel_name]
                lines = value or []
                self._prefetch_related(Line, lines, field.children, company_id)
                value = [
                    Command.create(
                        self._prepare_vals(Line, line, field.children, company_id)
                    )
                    for line in lines
                ]
            elif field.type == "many2many":
                if not isinstance(value, dict):  # a list alone
                    value = {"mode": "replace", "records": value or []}
                ids = self._find_related(Model, field, value["records"], company_id)
                if value["mode"] == "replace":
                    value = [Command.set(ids)]
                else:
                    value = [Command.link(related_id) for related_id in ids]
            elif field.type == "many2one" and value:
                [value] = self._find_related(Model, field, [value], company_id)
            else:
                value = self._to_odoo_value(field, value)
            vals[field.name] = value
        return vals

    @api.model
    def _find_related(self, Model, field, items, company_id):
        """Ids of the records given by their keys, e.g. {"vat": "0105551234567"}. Each
        one must match exactly one record, within the company Odoo asks for."""
        Related, company_domain = self._get_related_model(Model, field, company_id)
        ids = []
        for item in items:
            keys = self._get_given_keys(field, item)
            domain = self._get_related_domain(keys, item, company_domain)
            record = self._search_related(Related, domain)
            # The id of a new record is given by Odoo
            if (
                not record
                and field.create_missing
                and all(key.can_write for key in keys)
            ):
                record = self._create_related(Related, field, item, keys, domain)
            if not record:
                self._raise_related_error(
                    field, item, keys, self.env._("found no match")
                )
            if len(record) > 1:
                error = self.env._("matched more than 1 record, use another key")
                self._raise_related_error(field, item, keys, error)
            ids.append(record.id)
        return list(dict.fromkeys(ids))  # given twice, linked once

    @api.model
    def _get_related_model(self, Model, field, company_id):
        """Model of the related records, and the domain of the company if any"""
        orm_field = Model._fields[field.name]
        Related = self.env[orm_field.comodel_name]
        if not orm_field.check_company:
            return Related, Domain.TRUE
        # Properties are checked against the current company
        if orm_field.company_dependent:
            company_id = self.env.company.id
        return Related, Domain(Related._check_company_domain(company_id))

    @api.model
    def _get_given_keys(self, field, item):
        return [key for key in field.children if item.get(key.alias) is not None]

    @api.model
    def _get_related_domain(self, keys, item, company_domain, operator="="):
        domain = Domain.AND(Domain(key.name, operator, item[key.alias]) for key in keys)
        # An id is unique
        if any(key.name == "id" for key in keys):
            return domain
        return domain & company_domain

    @api.model
    def _prefetch_related(self, Model, lines, fields, company_id):
        """Search the records related to several lines at once, before the calls of
        ``_find_related``. It still searches the ones given by several keys, or not
        found here."""
        cache = self._get_related_cache()
        for field in fields:
            if field.type not in LOOKUP_TYPES:
                continue
            given = defaultdict(set)
            for line in lines:
                items = line.get(field.alias) or []
                for item in [items] if isinstance(items, dict) else items:
                    keys = self._get_given_keys(field, item)
                    if len(keys) == 1:
                        given[keys[0]].add(item[keys[0].alias])
            Related, company_domain = self._get_related_model(Model, field, company_id)
            for key, values in given.items():
                domain = self._get_related_domain(
                    [key], {key.alias: list(values)}, company_domain, operator="in"
                )
                limit = 2 * len(values)
                # With their fields: Odoo reads them for each new line
                records = Related.search_fetch(domain, limit=limit)
                if len(records) == limit:  # some may be left out
                    continue
                groups = records.grouped(key.name)
                for value in values & groups.keys():
                    domain = self._get_related_domain(
                        [key], {key.alias: value}, company_domain
                    )
                    cache[Related._name, repr(domain)] = groups[value].ids

    @api.model
    def _get_related_cache(self):
        """Related records already found in the call, e.g. the product of several
        lines"""
        return self.env.cr.cache.setdefault("fastapi.profile.record", {})

    @api.model
    def _search_related(self, Related, domain):
        cache = self._get_related_cache()
        key = Related._name, repr(domain)
        if key not in cache:
            record = Related.search(domain, limit=2)
            if not record:  # it may be created later in the call
                return record
            cache[key] = record.ids
        return Related.browse(cache[key])

    @api.model
    def _create_related(self, Related, field, item, keys, domain):
        """Create a missing record from its keys and its other values"""
        # Another call may be creating it
        self.env["fastapi.profile.lock"]._acquire(
            json.dumps(
                [Related._name, sorted((key.name, item[key.alias]) for key in keys)]
            )
        )
        if Related.with_context(active_test=False).search_count(domain, limit=1):
            self._raise_related_error(field, item, keys, self.env._("is archived"))
        missing = [
            sub.alias
            for sub in field.details
            if sub.can_write and sub.required and item.get(sub.alias) in (None, [])
        ]
        if missing:
            error = self.env._(
                "found no match, a new record needs: %s", ", ".join(missing)
            )
            self._raise_related_error(field, item, keys, error)
        record = Related.create(
            self._prepare_vals(
                Related, item, [*keys, *field.details], self.env.company.id
            )
        )
        # It may change the result of any search
        self._get_related_cache().clear()
        return record

    @api.model
    def _raise_related_error(self, field, item, keys, error):
        values = {key.alias: item[key.alias] for key in keys}
        self._raise_key_error(field, values, error)

    @api.model
    def _raise_key_error(self, field, values, error):
        """Name the field and its key as the caller knows them"""
        raise ValidationError(
            self.env._(
                "'%(field)s': %(key)s %(error)s.",
                field=field.alias,
                key=json.dumps(values, ensure_ascii=False, default=json_default),
                error=error,
            )
        )

    @api.model
    def _read_records(self, records, fields):
        """Values of the API, one dict per record"""
        fields = [field for field in fields if field.can_read]
        if not fields:  # read() would give all the fields
            return [{} for _record in records]
        rows = records.read([field.name for field in fields], load=None)
        values = [{} for _row in rows]
        for field in fields:
            column = [row[field.name] for row in rows]
            if field.type == "one2many" or field.type in LOOKUP_TYPES:
                Related = self.env[records._fields[field.name].comodel_name]
                column = self._read_related(Related, field, column)
            else:
                column = [self._to_api_value(field, value) for value in column]
            for row_values, value in zip(values, column, strict=True):
                row_values[field.alias] = value
        return values

    @api.model
    def _read_related(self, Related, field, column):
        """Values of the related records, read once for all the records. The archived
        ones are kept, e.g. the vendor of an old order. The ones the user cannot see
        are left out, web_read() would refuse the call."""
        if field.type == "many2one":
            column = [[related_id] if related_id else [] for related_id in column]
        ids = {related_id for related_ids in column for related_id in related_ids}
        # Lists and values that are not stored would be the ones of this context
        names = [
            sub.name
            for sub in field.sub_fields
            if sub.can_read
            and sub.type not in LIST_TYPES
            and Related._fields[sub.name].store
        ]
        related = Related.with_context(active_test=False).search_fetch(
            [("id", "in", ids)], names
        )
        related = related.with_env(self.env)
        values = dict(
            zip(related.ids, self._read_records(related, field.sub_fields), strict=True)
        )
        positions = {related_id: index for index, related_id in enumerate(values)}
        column = [
            [
                values[related_id]
                for related_id in sorted(
                    positions.keys() & related_ids, key=positions.get
                )
            ]
            for related_ids in column
        ]
        if field.type == "many2one":
            return [items[0] if items else None for items in column]
        return column

    @api.model
    def _to_api_value(self, field, value):
        if value is False and field.type != "boolean":
            return None
        if field.type == "datetime":
            return value.replace(tzinfo=UTC)
        return value
