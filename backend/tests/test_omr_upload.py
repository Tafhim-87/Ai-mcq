import asyncio
import io
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks, HTTPException, UploadFile

from app.api.omr_routes import upload_omr
from app.config import settings


class UnexpectedJobsCollection:
    async def insert_one(self, _document):
        raise AssertionError("oversized uploads must not be queued")


class UnexpectedDatabase:
    omr_jobs = UnexpectedJobsCollection()


def test_oversized_upload_is_rejected_and_partial_file_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "MAX_UPLOAD_SIZE_MB", 1)
    upload = UploadFile(
        filename="sheet.jpg",
        file=io.BytesIO(b"x" * (1024 * 1024 + 1)),
    )

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(
            upload_omr(
                BackgroundTasks(),
                file=upload,
                exam_id="exam-1",
                db=UnexpectedDatabase(),
            )
        )

    assert exc_info.value.status_code == 413
    assert list(tmp_path.iterdir()) == []
