# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

{
    "name": "API Profiles (FastAPI)",
    "summary": "Configure REST APIs on screen: models, fields and lookup keys",
    "version": "20.0.1.0.0",
    "license": "AGPL-3",
    "category": "Tools",
    "author": "Ecosoft, Odoo Community Association (OCA)",
    "website": "https://github.com/ecosoft-odoo/ecosoft-addons",
    "maintainers": ["Saran440"],
    "depends": ["fastapi", "mail"],
    "data": [
        "security/ir.access.csv",
        "views/fastapi_profile_callback.xml",
        "views/fastapi_profile_log.xml",
        "views/fastapi_profile_resource.xml",
        "views/fastapi_endpoint.xml",
        "views/ir_actions_server.xml",
    ],
}
