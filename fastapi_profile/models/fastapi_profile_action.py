# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import inspect
from ast import literal_eval

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.models import BaseModel, get_public_method
from odoo.tools import frozendict

from ..schemas import ATTACHMENTS_PATH, ActionSpec
from .fastapi_profile_resource import PATH_RE


class FastapiProfileAction(models.Model):
    _name = "fastapi.profile.action"
    _description = "API Profile Action"
    _order = "sequence, id"
    _rec_name = "path"
    # The routes are built from this configuration
    _clear_cache_name = "routing"

    resource_id = fields.Many2one(
        comodel_name="fastapi.profile.resource",
        required=True,
        index=True,
        ondelete="cascade",
    )
    sequence = fields.Integer(default=10)
    path = fields.Char(
        string="API Name",
        required=True,
        help="Address of the action after the path of the resource, e.g. confirm",
    )
    method = fields.Char(
        required=True,
        help="Method called by the button in Odoo, e.g. button_confirm. In developer "
        "mode, it is shown when the mouse is over the button.",
    )
    context = fields.Char(
        help="Given to the method, e.g. {'skip_backorder': True} to answer a question "
        "of Odoo in advance. The external system cannot change it.",
    )
    model_name = fields.Char(related="resource_id.model_name")
    success_domain = fields.Char(
        string="Success Condition",
        help="State of the record when the action is done, e.g. Status = Posted. If it "
        "does not match, the call is an error and nothing is saved. Without condition, "
        "the call is an error when Odoo opens a window to ask for more information.",
    )
    return_result = fields.Boolean(
        help="The answer is what the method returns, instead of the record",
    )
    param_ids = fields.One2many(
        comodel_name="fastapi.profile.action.param",
        inverse_name="action_id",
        string="Parameters",
        copy=True,
        help="Values the external system can send with the call. The method gets them "
        "as its arguments with the same name, or finds them in its context.",
    )

    _path_uniq = models.Constraint(
        "UNIQUE(resource_id, path)",
        "The API name of an action must be unique in the resource.",
    )

    @api.constrains("path")
    def _check_path(self):
        for rec in self:
            if not PATH_RE.fullmatch(rec.path):
                raise ValidationError(
                    self.env._(
                        "API name '%s' can only have lowercase letters, digits, '-' "
                        "and '_', e.g. confirm.",
                        rec.path,
                    )
                )
            if rec.path == ATTACHMENTS_PATH:
                raise ValidationError(
                    self.env._(
                        "API name '%s' is the address of the files of a record, "
                        "choose another one.",
                        rec.path,
                    )
                )

    @api.constrains("method", "resource_id", "param_ids")
    def _check_method(self):
        for rec in self:
            error = rec._get_method_error()
            if error:
                raise ValidationError(
                    self.env._(
                        "Method '%(method)s': %(error)s", method=rec.method, error=error
                    )
                )

    @api.constrains("context")
    def _check_context(self):
        for rec in self:
            try:
                context = rec._get_context()
            except (ValueError, SyntaxError, TypeError):
                context = None
            if not isinstance(context, dict) or not all(
                isinstance(key, str) for key in context
            ):
                raise ValidationError(
                    self.env._(
                        "Action '%(path)s': the context must be like %(example)s.",
                        path=rec.path,
                        example="{'skip_backorder': True}",
                    )
                )

    @api.constrains("success_domain", "resource_id")
    def _check_success_domain(self):
        for rec in self:
            try:
                domain = self.env["fastapi.profile.api"]._eval_domain(
                    rec.success_domain
                )
                domain.validate(self.env[rec.model_name].sudo())
            except Exception as exc:
                raise ValidationError(
                    self.env._(
                        "Invalid success condition of action '%(path)s': %(error)s",
                        path=rec.path,
                        error=exc,
                    )
                ) from exc

    @api.constrains("context", "param_ids")
    def _check_params(self):
        """The context of the action is fixed"""
        for rec in self:
            fixed = set(rec._get_context()).intersection(rec.param_ids.mapped("name"))
            if fixed:
                raise ValidationError(
                    self.env._(
                        "Action '%(path)s': '%(name)s' is either a parameter or in the "
                        "context, not both.",
                        path=rec.path,
                        name="', '".join(sorted(fixed)),
                    )
                )

    def _get_context(self):
        self.ensure_one()
        return literal_eval(self.context or "{}")

    def _get_spec(self):
        self.ensure_one()
        return ActionSpec(
            path=self.path,
            method=self.method,
            context=frozendict(self._get_context()),
            success_domain=self.success_domain or "[]",
            return_result=self.return_result,
            params=tuple(param._get_spec() for param in self.param_ids),
            arguments=tuple(
                name
                for name in self._get_arguments()
                if name in self.param_ids.mapped("name")
            ),
        )

    def _get_arguments(self):
        """Names of the arguments of the method, and whether it needs them.

        A method with ``**kwargs`` also takes the arguments of the method it extends,
        e.g. ``message_post`` of purchase orders. They are not needed: it may give
        them itself."""
        methods = [
            cls.__dict__[self.method]
            for cls in type(self.env[self.model_name]).__mro__
            if self.method in cls.__dict__
        ]
        arguments = {}
        for index, method in enumerate(methods):
            _self, *params = inspect.signature(method).parameters.values()
            for param in params:
                if param.kind not in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
                    is_needed = index == 0 and param.default is param.empty
                    arguments.setdefault(param.name, is_needed)
            if all(param.kind != param.VAR_KEYWORD for param in params):
                break
        return arguments

    def _get_method_error(self):
        """Only what a button does: a method of the record. Its mandatory arguments
        are parameters of the action."""
        self.ensure_one()
        model_name = self.resource_id.model_name
        try:
            method = get_public_method(self.env[model_name], self.method)
        except (AccessError, AttributeError):
            return self.env._("no public method of model %s has this name", model_name)
        # e.g. unlink or copy, but not action_archive
        is_orm = hasattr(BaseModel, self.method) and not self.method.startswith(
            "action_"
        )
        if is_orm or getattr(method, "_api_model", False):
            return self.env._("this is not the method of a button")
        given = self.param_ids.filtered("required").mapped("name")
        missing = [
            name
            for name, is_needed in self._get_arguments().items()
            if is_needed and name not in given
        ]
        if missing:
            return self.env._(
                "this method needs arguments, add them as required parameters: %s",
                ", ".join(missing),
            )
        return None
