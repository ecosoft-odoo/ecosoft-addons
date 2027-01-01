# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

{
    "name": "API Profiles (FastAPI): Job Queue",
    "summary": "Do the calls to and from the external systems in the background",
    "version": "20.0.1.0.0",
    "license": "AGPL-3",
    "category": "Tools",
    "author": "Ecosoft, Odoo Community Association (OCA)",
    "website": "https://github.com/ecosoft-odoo/ecosoft-addons",
    "maintainers": ["Saran440"],
    "depends": ["fastapi_profile", "queue_job"],
    "data": [
        "data/queue_job_data.xml",
        "views/queue_job.xml",
        "views/fastapi_endpoint.xml",
        "views/fastapi_profile_resource.xml",
    ],
}
