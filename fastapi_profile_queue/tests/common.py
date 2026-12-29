# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from contextlib import suppress

from odoo import fields
from odoo.tools import mute_logger

from odoo.addons.queue_job.controllers.main import RunJobController
from odoo.addons.queue_job.job import Job
from odoo.addons.queue_job.tests.common import JobMixin


class JobCommon(JobMixin):
    @mute_logger("odoo.addons.queue_job.controllers.main")
    def _run_job(self, job):
        """Run a job as the job runner does, whatever its result"""
        transaction = self.env.transaction
        default_env = transaction.default_env
        runner = Job.load(self.env, job.uuid)
        runner.set_started()
        runner.store()
        with suppress(Exception):
            RunJobController._runjob(self.env, runner)
        transaction.default_env = default_env
        self.env.invalidate_all()

    def _get_delay(self, job):
        """Seconds until the next run of the job"""
        return (job.eta - fields.Datetime.now()).total_seconds()
