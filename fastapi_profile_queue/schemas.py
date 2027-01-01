# Copyright 2026 Ecosoft Co., Ltd. (http://ecosoft.co.th)
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from typing import Any, Literal

from pydantic import BaseModel, Field


class JobStatus(BaseModel):
    """A call done by a job"""

    id: str
    state: Literal["pending", "done", "failed", "cancelled"]
    status_code: int | None = Field(
        None, description="Status of the answer, as without the job"
    )
    response: Any = Field(None, description="Body of the answer, as without the job")
