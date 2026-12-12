import os
import asyncio
import uuid
import json
import logging
from pathlib import Path
from typing import List, Dict, Any, Optional
import cv2
import numpy as np
import boto3
from botocore.config import Config
from fastapi import APIRouter, UploadFile, File, BackgroundTasks, HTTPException, Depends, Query

try:
    import pymupdf as fitz
except ImportError:
    import fitz

from app.database import get_db
from app.config import settings
from app.omr.sheet_detector import SheetDetector
from app.omr.answer_recognizer import AnswerRecognizer

logger = logging.getLogger(__name__)
router = APIRouter()

TEMPLATE_NAME = "x_school_30q_template.json"

# S3 / Cloudflare R2 client (lazy init)
s3_client = None
_s3_initialized = False


def _get_s3_client():
    global s3_client, _s3_initialized
    if not _s3_initialized:
        _s3_initialized = True
        if settings.S3_BUCKET_NAME and settings.S3_ACCESS_KEY_ID and settings.S3_SECRET_ACCESS_KEY:
            s3_client = boto3.client(
                "s3",
                endpoint_url=settings.S3_ENDPOINT_URL or None,
                aws_access_key_id=settings.S3_ACCESS_KEY_ID,
                aws_secret_access_key=settings.S3_SECRET_ACCESS_KEY,
                config=Config(retries={"max_attempts": 3}),
            )
            logger.info("S3/R2 client initialized for bucket: %s", settings.S3_BUCKET_NAME)
        else:
            logger.warning("S3/R2 not configured. File uploads will use local /tmp storage only.")
    return s3_client


def _find_template_path() -> Path:
    candidates = []
    env = os.environ.get("OMR_TEMPLATE_PATH")
    if env:
        candidates.append(Path(env))
    candidates.append(Path.cwd() / "templates" / TEMPLATE_NAME)
    for parent in Path(__file__).resolve().parents:
        candidates.append(parent / "templates" / TEMPLATE_NAME)
    for c in candidates:
        if c.is_file():
            return c
    raise RuntimeError(
        "OMR template '%s' not found. Tried: %s. Set OMR_TEMPLATE_PATH or put it in a "
        "'templates' folder." % (TEMPLATE_NAME, ", ".join(str(c) for c in candidates))
    )


def _load_template() -> Dict[str, Any]:
    path = _find_template_path()
    with open(path, "r", encoding="utf-8") as f:
        tpl = json.load(f)
    for key in ("page_dimensions_mm", "mcq_layout", "student_grids", "options"):
        if key not in tpl:
            raise RuntimeError("Template %s is missing required key '%s'" % (path, key))
    logger.info("Loaded OMR template %s (v%s) from %s", tpl.get("template_id"), tpl.get("version"), path)
    return tpl


OMR_TEMPLATE = _load_template()


def render_pdf_page_to_cv2(page, dpi: int = 300) -> np.ndarray:
    """Renders a single PyMuPDF page directly into an OpenCV BGR image."""
    pix = page.get_pixmap(dpi=dpi)
    img_array = np.frombuffer(pix.samples, dtype=np.uint8)
    if pix.alpha:
        img_array = img_array.reshape((pix.height, pix.width, 4))
        img = cv2.cvtColor(img_array, cv2.COLOR_RGBA2BGR)
    else:
        img_array = img_array.reshape((pix.height, pix.width, 3))
        img = cv2.cvtColor(img_array, cv2.COLOR_RGB2BGR)
    return img


USE_BUILTIN_ALIGNER = True


def fix_polarity(img):
    """Negative photo (dark paper, light ink) -> normal."""
    g = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return (255 - img) if np.median(g) < 110 else img


def align_by_markers(img, out_w=2480, out_h=3508, page=(210.0, 297.0),
                     centres=((8.5, 8.5), (201.5, 8.5), (8.5, 288.5), (201.5, 288.5))):
    g = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    h, w = g.shape
    want = (7.0 * w / page[0]) ** 2
    found = []
    for cx, cy in ((0, 0), (w, 0), (0, h), (w, h)):
        x0, x1 = (0, int(w * .18)) if cx == 0 else (int(w * .82), w)
        y0, y1 = (0, int(h * .13)) if cy == 0 else (int(h * .87), h)
        roi = cv2.GaussianBlur(g[y0:y1, x0:x1], (3, 3), 0)
        _, m = cv2.threshold(roi, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        best = None
        for c in cs:
            x, y, bw, bh = cv2.boundingRect(c)
            if not (0.4 * want < bw * bh < 2.5 * want and 0.7 < bw / bh < 1.43 and cv2.contourArea(c) > 0.75 * bw * bh):
                continue
            d = (x0 + x + bw / 2 - cx) ** 2 + (y0 + y + bh / 2 - cy) ** 2
            if best is None or d < best[0]:
                best = (d, (x0 + x + bw / 2, y0 + y + bh / 2))
        if best is None:
            return None
        found.append(best[1])
    src = np.float32(found)
    dst = np.float32([[mx / page[0] * out_w, my / page[1] * out_h] for mx, my in centres])
    return cv2.warpPerspective(g, cv2.getPerspectiveTransform(src, dst), (out_w, out_h), borderValue=255)


def align_sheet(image: np.ndarray) -> np.ndarray:
    image = fix_polarity(image)
    if USE_BUILTIN_ALIGNER:
        aligned = align_by_markers(image)
        if aligned is not None:
            return aligned
        logger.warning("Built-in aligner found no 4 markers; falling back to SheetDetector")
    return SheetDetector.align_and_normalize(image)


# ---- human review rules ----
REVIEW_MESSAGE = "এটা মানুষ দেখবে"
REQUIRED_FIELDS = ("class", "subject", "roll")
MIN_ALIGNMENT = 0.35


def find_review_reasons(info: Dict[str, Any], questions: Dict[str, Any],
                        alignment: Dict[str, float]) -> List[str]:
    """Only flag for human review if student identity is unreadable or sheet alignment failed.
    Partial fills, ticks, squares, and multiple marks are graded directly as WRONG."""
    reasons: List[str] = []
    for f in REQUIRED_FIELDS:
        v = info.get(f)
        if v is None:
            reasons.append("%s: ফাঁকা" % f)
        elif "?" in str(v):
            reasons.append("%s: অস্পষ্ট (%s)" % (f, v))
    if info.get("section") == "?":
        reasons.append("section: অস্পষ্ট")

    weak = [k for k, v in alignment.items() if k != "set" and v < MIN_ALIGNMENT]
    if weak:
        reasons.append("ছবির অ্যালাইনমেন্ট অনেক দুর্বল: %s" % ", ".join(weak))
    return reasons


_OPTION_ALIASES = {
    "A": "A", "B": "B", "C": "C", "D": "D",
    "1": "A", "2": "B", "3": "C", "4": "D",
    "ক": "A", "খ": "B", "গ": "C", "ঘ": "D",
    "১": "A", "২": "B", "৩": "C", "৪": "D",
}

_INVALID_REASON_BN = {
    "tick_or_square": "টিক বা স্কয়ার চিহ্ন দেওয়া হয়েছে (সঠিক গোল ভরাট নয়)",
    "partial_fill": "অল্প গোল ভরাট করা হয়েছে (সম্পূর্ণ ভরাট নয়)",
}


def normalize_answer_key(raw: Any) -> Dict[str, str]:
    """Turns an exam's answer key into {"1": "A", "2": "C", ...}."""
    if not raw:
        return {}
    items = raw.items() if isinstance(raw, dict) else enumerate(raw, start=1)
    key: Dict[str, str] = {}
    for q, ans in items:
        letter = _OPTION_ALIASES.get(str(ans).strip().upper() if str(ans).strip().isascii() else str(ans).strip())
        if letter:
            key[str(q).strip()] = letter
    return key


def grade_questions(questions: Dict[str, Any], answer_key: Dict[str, str]) -> Dict[str, Any]:
    """Compares detected answers with the key for every question (1..30).

    - Missing in answer_key        -> wrong
    - Tick / square / partial fill -> wrong (explicitly labeled)
    - Multiple bubbles filled      -> wrong
    - Blank (with valid key)       -> unanswered
    - Exact match                  -> right
    """
    right, wrong, unanswered = [], [], []
    wrong_answers: Dict[str, Dict[str, Any]] = {}

    for q in sorted(questions, key=lambda x: int(x)):
        data = questions[q]
        marked = data.get("detected_answer")
        status = data.get("question_status")
        correct = answer_key.get(q)

        if correct is None:
            wrong.append(int(q))
            wrong_answers[q] = {
                "marked": marked or status,
                "correct": None,
                "reason": "উত্তরমালায় এই প্রশ্নের উত্তর নেই",
            }
            continue

        if status == "invalid_mark":
            inv = data.get("invalid_marks", [])
            details = [
                f"{item['option']}: {_INVALID_REASON_BN.get(item['mark_type'], 'অবৈধ দাগ')}"
                for item in inv
            ]
            wrong.append(int(q))
            wrong_answers[q] = {
                "marked": "invalid_mark",
                "invalid_options": [item["option"] for item in inv],
                "correct": correct,
                "reason": "; ".join(details) if details else "সঠিকভাবে গোল ভরাট করা হয়নি",
            }
        elif status == "multiple_marked":
            wrong.append(int(q))
            wrong_answers[q] = {
                "marked": "multiple",
                "correct": correct,
                "reason": "একাধিক গোল ভরাট করা হয়েছে",
            }
        elif marked is None:
            unanswered.append(int(q))
        elif marked == correct:
            right.append(int(q))
        else:
            wrong.append(int(q))
            wrong_answers[q] = {
                "marked": marked,
                "correct": correct,
                "reason": "ভুল উত্তর",
            }

    return {
        "total_questions": len(questions),
        "right": len(right),
        "wrong": len(wrong),
        "unanswered": len(unanswered),
        "right_questions": right,
        "wrong_questions": wrong,
        "unanswered_questions": unanswered,
        "wrong_answers": wrong_answers,
    }


def read_sheet(image: np.ndarray) -> Dict[str, Any]:
    """Aligns and reads one sheet (no exam / grading yet)."""
    aligned = align_sheet(image)
    sheet_output = AnswerRecognizer(OMR_TEMPLATE).process_sheet(aligned)
    return {
        "info": sheet_output.get("student_info", {}),
        "questions": sheet_output.get("questions", {}),
        "alignment": sheet_output.get("alignment", {}),
    }


def build_sheet_result(read: Dict[str, Any], exam: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Turns a read sheet into the final per-sheet result, grading it against `exam`."""
    info, questions = read["info"], read["questions"]
    result = {
        "class": info.get("class"),
        "section": info.get("section"),
        "subject": info.get("subject"),
        "roll": info.get("roll"),
        "reg": info.get("reg"),
        "mcq": sum(1 for d in questions.values() if d.get("detected_answer")),
    }

    reasons = find_review_reasons(info, questions, read.get("alignment", {}))
    answer_key = normalize_answer_key((exam or {}).get("answer_key"))

    if exam is None:
        reasons.append("এই শ্রেণি ও বিষয় কোডের কোনো পরীক্ষা (উত্তরমালা) পাওয়া যায়নি")
    elif not answer_key:
        reasons.append("পরীক্ষা %s-এ ব্যবহারযোগ্য উত্তরমালা নেই" % exam.get("exam_id"))

    if exam is not None:
        result["exam_id"] = exam.get("exam_id")

    if reasons:
        result.update({"needs_review": True, "message": REVIEW_MESSAGE, "review_reasons": reasons})
    else:
        result["needs_review"] = False
        result.update(grade_questions(questions, answer_key))
    return result


def process_single_sheet_image(image: np.ndarray, exam: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Read + grade one sheet."""
    return build_sheet_result(read_sheet(image), exam)


async def find_exam_for_sheet(db, info: Dict[str, Any], fallback_exam_id: Optional[str],
                              cache: Dict[Any, Any]) -> Optional[Dict[str, Any]]:
    """Picks the exam from what is printed on the sheet: class + subject code."""
    cls, subj = info.get("class"), info.get("subject")
    readable = cls and subj and "?" not in str(cls) and "?" not in str(subj)

    if readable:
        key = ("cs", str(cls), str(subj))
        if key not in cache:
            cache[key] = await db.exams.find_one(
                {"class_name": str(cls), "subject_code": str(subj)},
                sort=[("updated_at", -1)],
            )
        return cache[key]

    if fallback_exam_id:
        key = ("id", fallback_exam_id)
        if key not in cache:
            cache[key] = await db.exams.find_one({"exam_id": fallback_exam_id})
        return cache[key]
    return None


async def _download_from_storage(object_key: str, local_path: str) -> None:
    """Download a file from S3/R2 to a local temp path."""
    client = _get_s3_client()
    if client:
        client.download_file(settings.S3_BUCKET_NAME, object_key, local_path)
    else:
        # Fallback: object_key may be an explicit path or a filename under STORAGE_DIR
        candidate = object_key if os.path.exists(object_key) else os.path.join(settings.STORAGE_DIR, object_key)
        if not os.path.exists(candidate):
            raise FileNotFoundError(f"File not found: {candidate}")
        import shutil
        shutil.copy(candidate, local_path)


async def run_omr_job(job_id: str, object_key: str, exam_id: Optional[str], db):
    """Processes single-sheet images or multi-page PDFs from cloud storage / temp."""
    local_path = f"/tmp/{job_id}_{os.path.basename(object_key)}"
    try:
        await db.omr_jobs.update_one(
            {"job_id": job_id},
            {"$set": {"status": "processing"}},
        )

        exam_cache: Dict[Any, Any] = {}

        async def handle(img: np.ndarray) -> Dict[str, Any]:
            read = await asyncio.to_thread(read_sheet, img)
            exam = await find_exam_for_sheet(db, read["info"], exam_id, exam_cache)
            return build_sheet_result(read, exam)

        # Download file from cloud storage to /tmp (ephemeral on Render)
        await asyncio.to_thread(_download_from_storage, object_key, local_path)

        ext = os.path.splitext(local_path)[1].lower()
        sheets_results = []

        if ext == ".pdf":
            doc = fitz.open(local_path)
            total_pages = len(doc)

            for page_index in range(total_pages):
                try:
                    page = doc.load_page(page_index)
                    img = render_pdf_page_to_cv2(page)
                    sheets_results.append(await handle(img))
                except Exception as page_err:
                    logger.exception("Failed processing page %s", page_index + 1)
                    sheets_results.append({
                        "page": page_index + 1,
                        "class": None, "section": None, "subject": None,
                        "roll": None, "reg": None, "mcq": None,
                        "needs_review": True, "message": REVIEW_MESSAGE,
                        "error": "%s: %s" % (type(page_err).__name__, page_err),
                    })
            doc.close()
        else:
            img = cv2.imread(local_path)
            if img is None:
                raise ValueError("Could not decode image file")
            sheets_results.append(await handle(img))

        failed_sheets = sum(1 for s_ in sheets_results if s_.get("error"))
        graded_sheets = sum(1 for s_ in sheets_results if "right" in s_)
        if failed_sheets == len(sheets_results):
            final_status = "failed"
        elif failed_sheets:
            final_status = "completed_with_errors"
        else:
            final_status = "completed"

        result_id = str(uuid.uuid4())
        result_doc = {
            "result_id": result_id,
            "job_id": job_id,
            "exam_id": exam_id,
            "total_sheets": len(sheets_results),
            "failed_sheets": failed_sheets,
            "graded_sheets": graded_sheets,
            "review_sheets": sum(1 for s_ in sheets_results if s_.get("needs_review")),
            "sheets": sheets_results,
            "status": final_status,
        }

        await db.results.insert_one(result_doc)
        await db.omr_jobs.update_one(
            {"job_id": job_id},
            {"$set": {
                "status": final_status,
                "result_id": result_id,
                "total_sheets": len(sheets_results),
                "failed_sheets": failed_sheets,
            }},
        )

    except Exception as e:
        logger.exception("Error processing job %s", job_id)
        await db.omr_jobs.update_one(
            {"job_id": job_id},
            {"$set": {"status": "failed", "error": str(e)}},
        )
    finally:
        # Clean up temp file
        if os.path.exists(local_path):
            try:
                os.remove(local_path)
            except Exception:
                pass


@router.post("/upload")
async def upload_omr(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    exam_id: Optional[str] = Query(None, description="Optional fallback exam_id, used only if class/subject cannot be read from the sheet"),
    db=Depends(get_db),
):
    filename = file.filename or ""
    valid_exts = (".pdf", ".png", ".jpg", ".jpeg")
    if not filename.lower().endswith(valid_exts):
        raise HTTPException(status_code=400, detail="Unsupported file format")

    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    job_id = str(uuid.uuid4())
    safe_filename = f"{job_id}_{os.path.basename(filename)}"

    try:
        # Read file into memory (Render free tier: small uploads only)
        contents = await file.read()
        if len(contents) == 0:
            raise HTTPException(status_code=400, detail="Uploaded file is empty")
        if len(contents) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Upload exceeds the {settings.MAX_UPLOAD_SIZE_MB} MB limit",
            )

        # Upload to cloud storage (S3 / Cloudflare R2)
        client = _get_s3_client()
        if client:
            try:
                client.put_object(
                    Bucket=settings.S3_BUCKET_NAME,
                    Key=safe_filename,
                    Body=contents,
                    ContentType=file.content_type or "application/octet-stream",
                )
            except Exception as exc:
                logger.exception("Object storage upload failed for %s", safe_filename)
                raise HTTPException(
                    status_code=502,
                    detail=f"Object storage upload failed ({type(exc).__name__}). Verify S3/R2 settings or clear S3_* env vars for local storage.",
                ) from exc
            storage_location = f"s3://{settings.S3_BUCKET_NAME}/{safe_filename}"
        else:
            # Fallback: save to /tmp (ephemeral, will be lost on redeploy/restart)
            os.makedirs(settings.STORAGE_DIR, exist_ok=True)
            save_path = os.path.join(settings.STORAGE_DIR, safe_filename)
            with open(save_path, "wb") as f:
                f.write(contents)
            storage_location = save_path
            logger.warning("Using local /tmp storage - files will be lost on restart")

        job_doc = {
            "job_id": job_id,
            "filename": os.path.basename(filename),
            "status": "queued",
            "file_path": storage_location,
            "object_key": safe_filename,
            "exam_id": exam_id,
            "result_id": None,
        }
        await db.omr_jobs.insert_one(job_doc)

    except HTTPException:
        raise
    except Exception:
        raise
    finally:
        await file.close()

    background_tasks.add_task(run_omr_job, job_id, safe_filename, exam_id, db)
    return {
        "job_id": job_id,
        "status": "queued",
        "filename": os.path.basename(filename),
        "exam_id": exam_id,
    }


@router.get("/status/{job_id}")
async def get_job_status(job_id: str, db=Depends(get_db)):
    job = await db.omr_jobs.find_one({"job_id": job_id}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.get("/results/{job_id}")
async def get_job_results(job_id: str, db=Depends(get_db)):
    result = await db.results.find_one(
        {"job_id": job_id},
        {"_id": 0, "job_id": 1, "status": 1, "total_sheets": 1, "failed_sheets": 1, "sheets": 1},
    )
    if not result:
        job = await db.omr_jobs.find_one({"job_id": job_id})
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return {"job_id": job_id, "status": job.get("status"), "message": "Still processing"}
    return result