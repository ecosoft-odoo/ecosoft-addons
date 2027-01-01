# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import io
import json
from unittest.mock import patch

from PIL import Image

from odoo.fields import Command
from odoo.tests.common import HttpCase, tagged
from odoo.tools import mute_logger

from .common import ApiProfileHttpCommon

PDF = b"%PDF-1.4 vendor contract"


@tagged("post_install", "-at_install")
class TestApiAttachment(ApiProfileHttpCommon, HttpCase):
    """Files attached to one record, given by its key"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.vendor = cls.env["res.partner"].create(
            {
                "name": "API Vendor A",
                "ref": "V-001",
                "category_id": [Command.set(cls.tag_vendor.ids)],
            }
        )

    @classmethod
    def _get_resource_vals(cls):
        return {**super()._get_resource_vals(), "allow_attachments": True}

    def _attach(self, *files, code="V-001", key=None, field="files", **kwargs):
        """``files`` are (name, content)"""
        return self.url_open(
            "/test-vendor/v1/vendors/attachments",
            params={"code": code},
            files=[(field, file) for file in files] or None,
            headers={"Authorization": f"Bearer {key or self.api_key}"},
            method="POST",
            **kwargs,
        )

    def _get_attachments(self, record=None):
        record = record or self.vendor
        return self.env["ir.attachment"].search(
            [("res_model", "=", record._name), ("res_id", "=", record.id)], order="id"
        )

    def test_01_attach(self):
        response = self._attach(("สัญญา.pdf", PDF), ("note.txt", b"Hello"))
        self.assertEqual(response.status_code, 200, response.text)
        contract, note = self._get_attachments()
        self.assertEqual(
            response.json(),
            [
                {
                    "id": contract.id,
                    "name": "สัญญา.pdf",
                    "mimetype": "application/pdf",
                    "size": len(PDF),
                },
                {
                    "id": note.id,
                    "name": "note.txt",
                    "mimetype": "text/plain",
                    "size": 5,
                },
            ],
        )
        self.assertEqual(contract.raw.content, PDF)
        self.assertEqual(contract.create_uid, self.api_user)
        self.assertEqual(contract.company_id, self.api_user.company_id)

    @mute_logger("odoo.http", "python_multipart.multipart")
    def test_02_raw_calls(self):
        """Name in filename*, as sent by .NET, and a call that is not multipart"""

        def attach(body):
            return self.url_open(
                "/test-vendor/v1/vendors/attachments",
                params={"code": "V-001"},
                data=body,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "multipart/form-data; boundary=limit",
                },
            )

        response = attach(
            b"--limit\r\n"
            b'Content-Disposition: form-data; name=files; filename="=?utf-8?B?4LiB?="; '
            b"filename*=utf-8''%E0%B8%81.pdf\r\n\r\n" + PDF + b"\r\n--limit--\r\n"
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self._get_attachments().name, "ก.pdf")
        self.assertEqual(attach(b"not multipart").status_code, 400)

    def test_03_attach_again(self):
        """A call sent twice adds nothing, a new version of the file is added"""
        picture = io.BytesIO()
        Image.new("RGB", (2500, 10)).save(picture, "PNG")
        files = [("a.pdf", PDF), ("large.png", picture.getvalue()), ("a.pdf", PDF)]
        first = self._attach(*files)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(
            [file["name"] for file in first.json()], ["a.pdf", "large.png"]
        )
        self.assertEqual(self._attach(*files).json(), first.json())
        self.assertEqual(len(self._get_attachments()), 2)
        self._attach(("a.pdf", PDF + b" v2"), ("b.pdf", PDF))
        self.assertEqual(
            self._get_attachments().mapped("name"),
            ["a.pdf", "large.png", "a.pdf", "b.pdf"],
        )
        # The same file is still attached to another record
        self.vendor.copy({"ref": "V-002"})
        response = self._attach(("a.pdf", PDF), code="V-002")
        self.assertNotIn(response.json()[0], first.json())

    def test_04_main_attachment(self):
        """The PDF is the preview of the document, when the model has one"""
        calls = []
        with patch.object(
            type(self.env["res.partner"]),
            "_message_set_main_attachment_id",
            lambda record, attachments: calls.append((record.id, attachments.ids)),
            create=True,
        ):
            self._attach(("a.pdf", PDF), ("b.pdf", PDF))
        self.assertEqual(calls, [(self.vendor.id, self._get_attachments().ids)])

    @mute_logger("odoo.http")
    def test_05_attach_refused(self):
        file = ("a.pdf", PDF)
        for code, response in (
            (400, self._attach(file, ("empty.pdf", b""))),
            (401, self._attach(file, key="wrong")),
            (404, self._attach(file, code="NOPE")),
            (404, self._attach(file, code="HIDE-1")),
            (422, self._attach(file, code="")),
            (422, self._attach(file, field="file")),
            (422, self._attach()),
            (422, self._attach(data={"files": "a.pdf"})),
            (422, self._attach(json={"files": ["a.pdf"]})),
        ):
            with self.subTest(body=response.text):
                self.assertEqual(response.status_code, code)
        self.env["ir.config_parameter"].sudo().set_int("web.max_file_upload_size", 100)
        self.assertEqual(self._attach(("a.pdf", PDF * 10)).status_code, 413)
        # All the files of a call, or none
        self.assertFalse(self._get_attachments())
        self.assertFalse(self._get_attachments(self.hidden))

    @mute_logger("odoo.http")
    def test_06_access_rights_are_the_limit(self):
        self.api_user.group_ids -= self.env.ref("base.group_partner_manager")
        self.assertEqual(self._attach(("a.pdf", PDF)).status_code, 403)
        self.assertFalse(self._get_attachments())

    @mute_logger("odoo.http")
    def test_07_not_allowed(self):
        self._configure(self.resource, allow_attachments=False)
        self.assertEqual(self._attach(("a.pdf", PDF)).status_code, 404)

    @mute_logger("odoo.http")
    def test_08_logs(self):
        """Names and sizes, not the content of the files"""
        self._attach(("a.pdf", PDF), ("สัญญา.pdf", PDF))
        self._attach(("a.pdf", PDF), field="file")
        self._attach(data={"files": "secret"})
        text, wrong, done = self.env["fastapi.profile.log"].search(
            [("route", "=", "/test-vendor/v1/vendors/attachments?code=V-001")]
        )
        self.assertEqual((done.status_code, done.function_name), (200, "attach"))
        self.assertEqual(
            json.loads(done.request),
            [
                {"field": "files", "name": "a.pdf", "size": len(PDF)},
                {"field": "files", "name": "สัญญา.pdf", "size": len(PDF)},
            ],
        )
        self.assertEqual(wrong.status_code, 422)
        self.assertEqual(
            json.loads(wrong.request),
            [{"field": "file", "name": "a.pdf", "size": len(PDF)}],
        )
        self.assertEqual(text.status_code, 422)
        for log in text | wrong | done:
            self.assertNotIn("contract", f"{log.request}{log.response}")

    def test_09_documentation(self):
        self._configure(self.profile, expose_doc_urls=True)
        docs = self.url_open("/test-vendor/v1/openapi.json").json()
        call = docs["paths"]["/vendors/attachments"]["post"]
        self.assertEqual(
            call["summary"], f"Attach files to {self.resource.model_id.name}"
        )
        params = [p["name"] for p in call["parameters"] if p["in"] == "query"]
        self.assertEqual(params, ["code"])
        self.assertEqual(list(call["requestBody"]["content"]), ["multipart/form-data"])
