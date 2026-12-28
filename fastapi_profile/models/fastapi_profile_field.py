# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import re
from collections import Counter

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.models import MAGIC_COLUMNS

from ..schemas import (
    FIELD_TYPES,
    KEY_TYPES,
    LOOKUP_TYPES,
    OR_PREFIX,
    PAGING_PARAMS,
    RELATIONAL_TYPES,
    SORT_PARAM,
    FieldSpec,
    get_filters,
)

ALIAS_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*")


class FastapiProfileField(models.Model):
    _name = "fastapi.profile.field"
    _description = "API Profile Field"
    _order = "sequence, id"
    _rec_name = "alias"
    # The routes are built from this configuration
    _clear_cache_name = "routing"

    resource_id = fields.Many2one(
        comodel_name="fastapi.profile.resource", index=True, ondelete="cascade"
    )
    parent_id = fields.Many2one(
        comodel_name="fastapi.profile.field",
        string="Relational Field",
        index=True,
        ondelete="cascade",
    )
    child_ids = fields.One2many(
        comodel_name="fastapi.profile.field",
        inverse_name="parent_id",
        string="Fields of the Related Records",
        copy=True,
        help="Fields of the lines. For many2one and many2many: other fields to read on "
        "the related record, or to give when it is created.",
    )
    sequence = fields.Integer(default=10)
    model_name = fields.Char(compute="_compute_model_name")
    field_id = fields.Many2one(
        comodel_name="ir.model.fields",
        required=True,
        ondelete="cascade",
        domain=f"[('model', '=', model_name), ('ttype', 'in', {list(FIELD_TYPES)})]",
    )
    field_name = fields.Char(related="field_id.name", string="Technical Name")
    ttype = fields.Selection(related="field_id.ttype")
    relation = fields.Char(related="field_id.relation")
    alias = fields.Char(
        string="API Name",
        compute="_compute_alias",
        store=True,
        precompute=True,
        readonly=False,
        required=True,
        help="Name of the field in the API, e.g. vendor for partner_id",
    )
    can_read = fields.Boolean(string="Read", default=True)
    can_write = fields.Boolean(string="Write")
    required = fields.Boolean(help="Must be given to create a record")
    create_missing = fields.Boolean(
        string="Create if Missing",
        help="When no record matches the lookup keys, it is created with the values "
        "given by the external system: the lookup keys and the fields with Write. The "
        "values of a record that exists do not change.",
    )
    can_search = fields.Boolean(string="Search")
    is_key = fields.Boolean(
        string="Key",
        help="Identifies one record, e.g. the document number of the external system. "
        "Needed to update a record or to run an action on it. A record cannot be "
        "created twice with the same key. For the fields of the lines: identifies one "
        "line of the document, to update or delete it without replacing all of them.",
    )
    key_ids = fields.Many2many(
        comodel_name="ir.model.fields",
        relation="fastapi_profile_field_key_rel",
        string="Lookup Keys",
        compute="_compute_key_ids",
        store=True,
        readonly=False,
        domain=f"[('model', '=', relation), ('ttype', 'in', {list(KEY_TYPES)}), "
        "('store', '=', True)]",
        help="Fields of the related record known by the external system. They "
        'replace its id when reading, writing and searching, e.g. {"vat": "..."}.',
    )

    _resource_or_parent = models.Constraint(
        "CHECK((resource_id IS NULL) != (parent_id IS NULL))",
        "A field belongs either to a resource or to a lines field.",
    )

    @api.depends("resource_id.model_name", "parent_id.field_id")
    def _compute_model_name(self):
        for rec in self:
            rec.model_name = (
                rec.parent_id.field_id.relation or rec.resource_id.model_name
            )

    @api.depends("field_id")
    def _compute_alias(self):
        for rec in self:
            name = rec.field_id.name or ""
            if rec.ttype == "many2one":
                name = name.removesuffix("_id")
            rec.alias = name.removeprefix("x_")

    @api.depends("field_id")
    def _compute_key_ids(self):
        IrFields = self.env["ir.model.fields"]
        for rec in self:
            rec.key_ids = False
            if rec.ttype in LOOKUP_TYPES and rec.relation in self.env:
                key = IrFields._get(rec.relation, self.env[rec.relation]._rec_name)
                if key.store and key.ttype in KEY_TYPES:
                    rec.key_ids = key

    @api.constrains("alias")
    def _check_alias(self):
        for rec in self:
            if not ALIAS_RE.fullmatch(rec.alias):
                raise ValidationError(
                    self.env._(
                        "API name '%s' must start with a letter, and only have "
                        "letters, digits and '_'.",
                        rec.alias,
                    )
                )
            if f"{rec.alias}." == OR_PREFIX:
                raise ValidationError(
                    self.env._("API name '%s' is used by the filters.", rec.alias)
                )

    @api.constrains(
        "resource_id",
        "parent_id",
        "field_id",
        "alias",
        "can_read",
        "can_write",
        "can_search",
        "is_key",
        "key_ids",
        "child_ids",
    )
    def _check_configuration(self):
        for rec in self:
            error = rec._get_configuration_error()
            if error:
                raise ValidationError(
                    self.env._(
                        "%(field)s: %(error)s",
                        field=rec.field_id.display_name,
                        error=error,
                    )
                )
        for resource in self.resource_id:
            resource.field_ids._check_same_level()
        for parent in self.parent_id:
            parent.child_ids._check_same_level()
        self.resource_id._check_callback_url()

    def _get_configuration_error(self):
        self.ensure_one()
        field = self.env[self.field_id.model]._fields[self.field_id.name]
        if self.field_id.model != self.model_name:
            return self.env._("this field does not belong to model %s", self.model_name)
        if self.parent_id.ttype in LOOKUP_TYPES:
            if self.is_key:
                return self.env._("use the lookup keys to give a related record")
            if self.parent_id._get_ambiguous_fields():
                return self.env._("this is already a lookup key or one of its filters")
        if field.type not in FIELD_TYPES or field.name == "attachment_ids":
            return self.env._("this field is not supported")
        if any(child.model != field.comodel_name for child in self.child_ids.field_id):
            return self.env._("its own fields do not belong to the related model")
        if field.type in LOOKUP_TYPES and not self.key_ids:
            return self.env._("choose at least one lookup key")
        if any(
            key.model != field.comodel_name
            or key.ttype not in KEY_TYPES
            or not key.store
            for key in self.key_ids
        ):
            return self.env._("a lookup key is not a stored field of the related model")
        ambiguous = self._get_ambiguous_fields()
        if ambiguous:
            return self.env._(
                "%s: this is already a lookup key or one of its filters",
                ", ".join(ambiguous.mapped("alias")),
            )
        if field.type == "one2many" and self.can_search:
            return self.env._("lines cannot be searched, choose it on their fields")
        if (self.can_search or self.is_key) and not field._description_searchable:
            return self.env._("this field cannot be searched")
        if self.is_key and field.type not in (*KEY_TYPES, "many2one"):
            return self.env._("this field cannot be a key")
        if self.can_write and (
            field.name in MAGIC_COLUMNS or not (field.store or field.inverse)
        ):
            return self.env._("this field cannot be written")
        return None

    def _get_ambiguous_fields(self):
        """Fields of the related record that are lookup keys, or named like one or
        like one of its filters"""
        names = {
            param
            for key in self.key_ids
            for param in self._get_params(key.name, key.ttype)
        }
        return self.child_ids.filtered(
            lambda child: child.field_id in self.key_ids or child.alias in names
        )

    @api.model
    def _get_params(self, alias, ttype):
        """Query parameters to search a field"""
        spec = FieldSpec(alias, alias, ttype, can_search=True)
        return [item.param for item in get_filters([spec])]

    def _check_same_level(self):
        """Fields of one resource, or of the same lines, must be distinct"""
        for name in ("alias", "field_name"):
            for value, count in Counter(self.mapped(name)).items():
                if count > 1:
                    raise ValidationError(
                        self.env._("'%s' is given twice in the same level.", value)
                    )
        # Query parameters must be distinct, e.g. a field named 'limit'. The ones of
        # related records have a dot: they only depend on the names checked above.
        seen = set() if self.parent_id else {*PAGING_PARAMS, SORT_PARAM}
        for rec in self:
            if not rec.can_search or rec.ttype in RELATIONAL_TYPES:
                continue
            for param in self._get_params(rec.alias, rec.ttype):
                if param in seen:
                    raise ValidationError(
                        self.env._(
                            "Several searchable fields use the parameter '%s', change "
                            "the API name of one of them.",
                            param,
                        )
                    )
                seen.add(param)

    def _get_spec(self):
        self.ensure_one()
        field = self.env[self.field_id.model]._fields[self.field_id.name]
        children = tuple(line._get_spec() for line in self.child_ids)
        details = ()
        if self.ttype in LOOKUP_TYPES:
            details = children
            children = tuple(
                FieldSpec(
                    name=key.name,
                    alias=key.name,
                    type=key.ttype,
                    label=key.field_description,
                    can_read=True,
                    can_write=self._is_key_writable(key),
                    is_key=True,
                    selection=self._get_selection(key),
                )
                for key in self.key_ids.sorted("name")
            )
        # Lines without any readable (writable) field are left out
        is_lines = self.ttype == "one2many"
        can_read = self.can_read and (not is_lines or any(c.can_read for c in children))
        can_write = self.can_write and (
            not is_lines or any(c.can_write for c in children)
        )
        return FieldSpec(
            name=self.field_id.name,
            alias=self.alias,
            type=self.ttype,
            label=self.field_id.field_description,
            can_read=can_read,
            can_write=can_write,
            can_search=self.can_search,
            can_sort=self.can_search
            and self.ttype not in RELATIONAL_TYPES
            and field._description_sortable(self.env),
            required=self.required,
            is_key=self.is_key,
            create_missing=self.create_missing
            and self.can_write
            and self.ttype in LOOKUP_TYPES,
            selection=self._get_selection(self.field_id),
            children=children,
            details=details,
        )

    @api.model
    def _is_key_writable(self, key):
        """Whether a record can be created with this key, unlike its id"""
        field = self.env[key.model]._fields[key.name]
        return key.name not in MAGIC_COLUMNS and bool(
            field.inverse or not (field.compute and field.readonly)
        )

    @api.model
    def _get_selection(self, field):
        if field.ttype != "selection":
            return ()
        return tuple(self.env[field.model]._fields[field.name].get_values(self.env))
