import asyncio
import io
import os

import pytest
from fastapi import BackgroundTasks, HTTPException, UploadFile

import app.api.omr_routes as omr_routes
from app.api.omr_routes import _download_from_storage, _upload_to_cloudinary, upload_omr
from app.config import settings


class UnexpectedJobsCollection:
    async def insert_one(self, _document):
        raise AssertionError("oversized uploads must not be queued")


class UnexpectedDatabase:
    omr_jobs = UnexpectedJobsCollection()


class RecordingJobsCollection:
    def __init__(self):
        self.docs = []

    async def insert_one(self, document):
        self.docs.append(document)


class RecordingDatabase:
    def __init__(self):
        self.omr_jobs = RecordingJobsCollection()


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


def test_cloudinary_upload_uses_raw_for_pdf_and_image_for_png(monkeypatch):
    calls = []

    def fake_upload(file_obj, **kwargs):
        calls.append((file_obj.read(), kwargs))
        ext = ".pdf" if kwargs["resource_type"] == "raw" else ".png"
        return {
            "secure_url": f"https://res.cloudinary.com/demo/{kwargs['resource_type']}/upload/v1/{kwargs['public_id']}{'' if ext == '.pdf' else ext}",
            "public_id": f"omr-uploads/{kwargs['public_id']}",
        }

    monkeypatch.setattr(omr_routes.cloudinary.uploader, "upload", fake_upload)
    monkeypatch.setattr(settings, "CLOUDINARY_FOLDER", "omr-uploads")

    pdf_url, _ = _upload_to_cloudinary(b"%PDF-1.4", "job1_sheet.pdf")
    png_url, _ = _upload_to_cloudinary(b"\x89PNG", "job2_sheet.png")

    assert calls[0][1]["resource_type"] == "raw"
    assert calls[0][1]["public_id"] == "job1_sheet.pdf"
    assert pdf_url.endswith("job1_sheet.pdf")

    assert calls[1][1]["resource_type"] == "image"
    assert calls[1][1]["public_id"] == "job2_sheet"
    assert png_url.endswith("job2_sheet.png")


def test_upload_omr_queues_cloudinary_and_local_fallback_downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "MAX_UPLOAD_SIZE_MB", 5)
    monkeypatch.setattr(omr_routes, "_cloudinary_configured", False)

    db = RecordingDatabase()
    upload = UploadFile(filename="exam.pdf", file=io.BytesIO(b"%PDF-1.4 test"))
    bg = BackgroundTasks()

    res = asyncio.run(upload_omr(bg, file=upload, exam_id="CLASS-5-SUB-103", db=db))

    assert res["status"] == "queued"
    assert len(db.omr_jobs.docs) == 1
    object_key = db.omr_jobs.docs[0]["object_key"]

    dest = tmp_path / "copied.pdf"
    _download_from_storage(object_key, str(dest))
    assert dest.read_bytes() == b"%PDF-1.4 test"

    staged = f"/tmp/{res['job_id']}_{res['job_id']}_exam.pdf"
    assert os.path.exists(staged)
    os.remove(staged)


def test_staged_local_path_bypasses_http_download(tmp_path):
    staged = tmp_path / "already_staged.pdf"
    staged.write_bytes(b"%PDF-local")
    # Even with an unreachable URL, an already-staged local_path succeeds without HTTP fetch
    _download_from_storage("ignored", str(staged), file_url="https://127.0.0.1:1/blocked.pdf")
    assert staged.read_bytes() == b"%PDF-local"
