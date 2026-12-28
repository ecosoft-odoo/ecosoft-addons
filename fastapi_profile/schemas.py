# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).
"""Turn the configuration of an API profile into pydantic models.

The configuration is first read into plain ``ResourceSpec`` / ``FieldSpec``
values: FastAPI apps are kept between requests, so they cannot hold records.
They are hashable, as key of the cached router.
"""

import re
from dataclasses import dataclass, replace
from datetime import date, datetime
from itertools import chain
from typing import Annotated, Any, Literal, Union

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Discriminator,
    Field,
    Tag,
    create_model,
    model_validator,
)

SCALAR_TYPES = {
    "boolean": bool,
    "char": str,
    "date": date,
    "datetime": datetime,
    "float": float,
    "html": str,
    "integer": int,
    "monetary": float,
    "selection": str,
    "text": str,
}
# Relational fields whose records are given by a lookup {key: value}
LOOKUP_TYPES = ("many2one", "many2many")
# Types usable as lookup key
KEY_TYPES = ("char", "integer", "selection")
LIST_TYPES = ("many2many", "one2many")
# Types with their own fields in the configuration
RELATIONAL_TYPES = (*LOOKUP_TYPES, "one2many")
DATE_TYPES = ("date", "datetime")
# Types searched by range, or by a part of their value
RANGE_TYPES = (*DATE_TYPES, "float", "integer", "monetary")
RANGE_OPERATORS = {"_gt": ">", "_gte": ">=", "_lt": "<", "_lte": "<="}
TEXT_TYPES = ("char", "html", "text")
FIELD_TYPES = (*SCALAR_TYPES, *LOOKUP_TYPES, "one2many")
PAGING_PARAMS = ("limit", "offset")
SORT_PARAM = "sort"
# Before the name of a filter: one of the filters with it has to match, not all
OR_PREFIX = "or."
# Address of the files of a record, after the path of the resource
ATTACHMENTS_PATH = "attachments"
# Value of the calls writing a record: address called by the outbound webhooks
CALLBACK_URL = "callback_url"
DEFAULT_LIMIT = 80
# Largest value of an integer field in PostgreSQL
MAX_INTEGER = 2**31 - 1
CONFIG = ConfigDict(extra="forbid", allow_inf_nan=False)


@dataclass(frozen=True)
class FieldSpec:
    name: str  # Odoo field
    alias: str  # name in the API
    type: str
    label: str = ""
    can_read: bool = False
    can_write: bool = False
    can_search: bool = False
    can_sort: bool = False
    required: bool = False
    is_key: bool = False
    # A related record that is not found is created
    create_missing: bool = False
    selection: tuple[str, ...] = ()
    # Lookup keys of many2one/many2many, lines' fields of one2many
    children: tuple["FieldSpec", ...] = ()
    # Other fields of the records of many2one/many2many
    details: tuple["FieldSpec", ...] = ()

    @property
    def sub_fields(self):
        return (*self.children, *self.details)


@dataclass(frozen=True)
class ActionSpec:
    path: str
    method: str
    context: dict
    success_domain: str
    return_result: bool
    params: tuple[FieldSpec, ...] = ()
    # Parameters given as arguments of the method, the other ones in its context
    arguments: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResourceSpec:
    id: int
    path: str
    model: str
    label: str
    domain: str
    max_limit: int
    allow_search: bool
    allow_create: bool
    allow_update: bool
    allow_attachments: bool
    allowed_callback_url: str
    fields: tuple[FieldSpec, ...]
    actions: tuple[ActionSpec, ...] = ()


class ActionResult(BaseModel):
    """What the method of an action returns"""

    result: Any


class AttachedFile(BaseModel):
    """A file of a record, as stored by Odoo"""

    id: int
    name: str
    mimetype: str
    size: int = Field(description="Size in bytes")


@dataclass(frozen=True)
class FilterSpec:
    """A query parameter and the domain condition it gives"""

    param: str
    path: tuple[str, ...]  # names of the relational fields, then of the field
    operator: str
    field: FieldSpec
    is_split: bool = False  # several values in one, separated by commas


def get_filters(fields):
    """Query parameters of the searchable fields, and of the ones of their related
    records at any depth, e.g. lines.qty_gt"""
    filters = []
    for field in fields:
        if field.can_search:
            filters += _get_search_filters(field)
        sub_fields = field.children if field.type == "one2many" else field.details
        filters += _nest_filters(field, get_filters(sub_fields))
    return filters


def _get_search_filters(field):
    """The parameters of a field depend on its type"""
    if field.type in LOOKUP_TYPES:
        # The ones of its lookup keys, without a range: they are ids and codes
        filters = chain.from_iterable(map(_get_search_filters, field.children))
        return _nest_filters(
            field,
            [item for item in filters if item.operator in ("in", "ilike")],
        )
    operators = {}
    if field.type not in DATE_TYPES:
        # Given several times, it matches any of the values
        operators[""] = "in" if field.type in KEY_TYPES else "="
    if field.type in RANGE_TYPES:
        operators |= RANGE_OPERATORS
    elif field.type in TEXT_TYPES:
        operators["_contains"] = "ilike"
    if field.type in KEY_TYPES:
        operators["_in"] = "in"
    return [
        FilterSpec(
            f"{field.alias}{suffix}", (field.name,), operator, field, suffix == "_in"
        )
        for suffix, operator in operators.items()
    ]


def _nest_filters(field, filters):
    """Filters of the related records of a field"""
    return [
        replace(
            item, param=f"{field.alias}.{item.param}", path=(field.name, *item.path)
        )
        for item in filters
    ]


def get_key_filters(fields):
    """Query parameters of the key fields, they identify one record"""
    return [
        item for field in fields if field.is_key for item in _get_value_filters(field)
    ]


def get_key_groups(fields):
    """The ways to give one record: the key fields set by the external system, the
    ones set by Odoo, or the id. All the fields of a group are needed: a part of a key
    may match the record of someone else."""
    keys = [field for field in fields if field.is_key]
    groups = (
        [field.alias for field in keys if field.can_write],
        [field.alias for field in keys if not field.can_write and field.name != "id"],
        [field.alias for field in keys if field.name == "id"],
    )
    return [group for group in groups if group]


def _get_value_filters(field):
    """Parameters equal to the field, or to its lookup keys"""
    if field.type in LOOKUP_TYPES:
        keys = map(_get_value_filters, field.children)
        return _nest_filters(field, chain.from_iterable(keys))
    return [FilterSpec(field.alias, (field.name,), "=", field)]


def _make_model(name, definitions, validator=None):
    """Pydantic model from [(alias, type, required, description)]. Attributes
    are prefixed: an alias like 'copy' or 'json' exists on BaseModel.
    ``validator`` is called with each instance."""
    return create_model(
        name,
        __config__=CONFIG,
        __validators__={"check": model_validator(mode="after")(validator)}
        if validator
        else None,
        **{
            f"f_{re.sub(r'[^0-9A-Za-z_]', '__', alias)}": (
                annotation,
                Field(
                    default=... if required else None,
                    alias=alias,
                    description=description or None,
                ),
            )
            for alias, annotation, required, description in definitions
        },
    )


def camel(*names):
    return "".join(
        part[:1].upper() + part[1:]
        for name in names
        for part in re.split(r"[^0-9A-Za-z]+", name)
    )


def _lookup_validator(keys):
    aliases = [key.alias for key in keys]

    def check_not_empty(self):
        values = self.model_dump(by_alias=True, exclude_none=True)
        if values.keys().isdisjoint(aliases):
            raise ValueError(f"Give a value for at least one key: {', '.join(aliases)}")
        return self

    return check_not_empty


def _check_any_field(self):
    if not self.model_fields_set:
        raise ValueError("Give at least one field to update")
    return self


def _key_validator(fields, label):
    """Validator of a model holding a key: one group of key fields is complete"""
    groups = get_key_groups(fields)

    def check_complete(self):
        values = self.model_dump(by_alias=True, exclude_none=True)
        given = {param.partition(".")[0] for param in values}
        if not any(given.issuperset(group) for group in groups):
            expected = " or ".join(" + ".join(group) for group in groups)
            raise ValueError(f"Give the key of the {label}: {expected}")
        return self

    return check_complete


def _input_type(name, field):
    if field.type == "many2one":
        return _item_type(name, field)
    if field.type in LIST_TYPES:
        return _list_type(_item_type(name, field), field)
    if field.type == "integer":
        return Annotated[int, Field(ge=-MAX_INTEGER, le=MAX_INTEGER)]
    return _key_type(field) if field.is_key else _scalar_type(field)


def _item_type(name, field):
    """A line, or a related record given by its keys. When it can be created, its
    other values are only used for that."""
    if field.type == "one2many":
        return input_model(name, field.children)
    fields = list(field.children)
    if field.create_missing:
        fields += [detail for detail in field.details if detail.can_write]
    return _make_model(
        name,
        [
            (
                sub.alias,
                _input_type(camel(name, sub.alias), sub) | None,
                False,
                sub.label,
            )
            for sub in fields
        ],
        validator=_lookup_validator(field.children),
    )


def _list_type(item_type, field):
    items = list[item_type]
    return Annotated[items, Field(min_length=1)] if field.required else items


def _scalar_type(field):
    if field.selection:
        return Literal[field.selection]
    return SCALAR_TYPES[field.type]


def _key_type(field):
    """An empty key would match the records without value"""
    if field.type == "char":
        return Annotated[str, Field(min_length=1)]
    return _scalar_type(field)


def _output_type(name, field):
    if field.type in LIST_TYPES:
        return list[output_model(name, field.sub_fields)]
    if field.type == "many2one":
        return output_model(name, field.sub_fields)
    return SCALAR_TYPES[field.type]


def input_model(name, fields, callback_url=False):
    """Body of a create call: writable fields"""
    definitions = [_callback_url_definition()] if callback_url else []
    for field in fields:
        if field.can_write:
            annotation = _input_type(camel(name, field.alias), field)
            if not field.required:
                annotation = annotation | None
            definitions.append(
                (field.alias, annotation, field.required, field.label),
            )
    return _make_model(name, definitions)


def upsert_model(name, fields, callback_url=False):
    """Body of a call creating a record, or updating the one with the same key"""
    return input_model(
        name,
        [
            replace(field, required=True) if field.is_key and field.can_write else field
            for field in fields
        ],
        callback_url,
    )


def _callback_url_definition():
    return (
        CALLBACK_URL,
        Annotated[str, Field(pattern=r"^https?://\S+$")] | None,
        False,
        "Address called by Odoo when the record changes, null to stop the calls",
    )


def update_model(name, fields, callback_url=False):
    """Body of an update call: only the given fields change. The key of a record does
    not change."""
    definitions = [_callback_url_definition()] if callback_url else []
    for field in fields:
        if field.can_write and not field.is_key:
            sub_name = camel(name, field.alias)
            if field.type in LIST_TYPES:
                annotation = _list_change_type(sub_name, field)
            else:
                annotation = _update_type(sub_name, field)
            definitions.append((field.alias, annotation, False, field.label))
    return _make_model(name, definitions, validator=_check_any_field)


def _update_type(name, field):
    """Null empties a field, except a required one, and lists: an empty list does it"""
    annotation = _input_type(name, field)
    if field.required or field.type in LIST_TYPES:
        return annotation
    return annotation | None


def _list_change_type(name, field):
    """List of an update call: {"mode": ..., "records": [...]}. A list alone is
    refused, as it does not say what happens to the current records."""
    Item = _item_type(name, field)
    choices = {
        "replace": _list_type(Item, field),
        "add": Annotated[list[Item], Field(min_length=1)],
    }
    if field.type == "one2many" and get_key_groups(field.children):
        LineUpdate = _line_update_model(f"{name}LineUpdate", field.children)
        choices["update"] = Annotated[list[LineUpdate], Field(min_length=1)]
        LineKey = _line_key_model(f"{name}LineKey", field.children)
        choices["delete"] = Annotated[list[LineKey], Field(min_length=1)]
    types = []
    for mode, records in choices.items():
        Change = create_model(
            f"{name}{mode.capitalize()}",
            __config__=CONFIG,
            mode=(Literal[mode], ...),
            records=(records, ...),
        )
        types.append(Annotated[Change, Tag(mode)])

    def get_choice(value):
        if isinstance(value, dict):
            return value.get("mode")
        return getattr(value, "mode", None)

    return Annotated[
        Union[tuple(types)],  # noqa: UP007
        Discriminator(
            get_choice,
            custom_error_type="list_mode",
            custom_error_message="Give an object with 'mode' "
            f"({', '.join(choices)}) and 'records'",
        ),
    ]


def _line_update_model(name, fields):
    """A line given by its key, with the fields to change. A line that does not exist
    is created: its required fields are checked then."""
    definitions = []
    for field in fields:
        sub_name = camel(name, field.alias)
        if field.is_key:
            annotation = _input_type(sub_name, field) | None
        elif field.can_write:
            annotation = _update_type(sub_name, field)
        else:
            continue
        definitions.append((field.alias, annotation, False, field.label))
    return _make_model(name, definitions, validator=_key_validator(fields, "line"))


def _line_key_model(name, fields):
    """A line given by its key only"""
    definitions = [
        (
            field.alias,
            _input_type(camel(name, field.alias), replace(field, create_missing=False))
            | None,
            False,
            field.label,
        )
        for field in fields
        if field.is_key
    ]
    return _make_model(name, definitions, validator=_key_validator(fields, "line"))


def output_model(name, fields):
    """A returned record: readable fields, null when not set"""
    return _make_model(
        name,
        [
            (
                field.alias,
                _output_type(camel(name, field.alias), field) | None,
                False,
                field.label,
            )
            for field in fields
            if field.can_read
        ],
    )


def params_model(resource):
    """Query parameters of a search call. Unknown ones are refused: ignoring a
    misspelled filter would return every record."""
    definitions = [
        (
            item.param,
            _filter_type(item),
            False,
            f"{item.field.label}, comma separated"
            if item.is_split
            else item.field.label,
        )
        for item in get_filters(resource.fields)
    ]
    definitions += [
        (f"{OR_PREFIX}{param}", annotation, required, f"Or: {label}")
        for param, annotation, required, label in definitions
    ]
    model = _make_model(camel(resource.path, "params"), definitions)
    sort = {}
    choices = [field.alias for field in resource.fields if field.can_sort]
    if choices:
        choices += [f"-{alias}" for alias in choices]
        sort[SORT_PARAM] = (
            Annotated[list[Literal[tuple(choices)]], BeforeValidator(_split_values)],
            Field(default=[], description="Comma separated, '-' for descending order"),
        )
    return create_model(
        model.__name__,
        __base__=model,
        **sort,
        limit=(
            int,
            Field(
                default=min(DEFAULT_LIMIT, resource.max_limit),
                ge=1,
                le=resource.max_limit,
            ),
        ),
        offset=(int, Field(default=0, ge=0)),
    )


def _filter_type(item):
    if item.operator == "ilike":  # an empty text is in every value
        return Annotated[str, Field(min_length=1)] | None
    if item.is_split:  # an empty list of the caller is an error
        return Annotated[
            list[_key_type(item.field)] | None, BeforeValidator(_split_values)
        ]
    value_type = _scalar_type(item.field)
    return (list[value_type] if item.operator == "in" else value_type) | None


def _split_values(values):
    return [part.strip() for value in values for part in value.split(",")]


def key_model(resource):
    """Query parameters of the calls on one record"""
    return _make_model(
        camel(resource.path, "key"),
        [
            (item.param, _key_type(item.field) | None, False, item.field.label)
            for item in get_key_filters(resource.fields)
        ],
        validator=_key_validator(resource.fields, "record"),
    )


def page_model(name, item_model):
    return create_model(
        name,
        __base__=BaseModel,
        count=(int, Field(description="Number of records matching the filters")),
        items=(list[item_model], ...),
    )


def body_model(resource, function, action=None):
    """Body of a call changing records, None when the resource does not allow it.
    ``function`` is the method of ``fastapi.profile.api``, ``action`` a path."""
    name = camel(resource.path)
    args = resource.fields, resource.allowed_callback_url
    has_key = bool(get_key_filters(resource.fields))
    has_new_key = any(field.is_key and field.can_write for field in resource.fields)
    if function == "_create_record" and resource.allow_create:
        return input_model(f"{name}Create", *args)
    if function == "_create_or_update_record" and (
        resource.allow_create and resource.allow_update and has_new_key
    ):
        return upsert_model(f"{name}Replace", *args)
    if function == "_update_record" and resource.allow_update and has_key:
        return update_model(f"{name}Update", *args)
    if function == "_run_action" and has_key:
        for item in resource.actions:
            if item.path == action:
                return input_model(f"{name}{camel(action)}Params", item.params)
    return None
