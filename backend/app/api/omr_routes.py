import io
import os
import asyncio
import shutil
import uuid
import json
import logging
import urllib.error
import urllib.request
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple
from urllib.parse import unquote, urlparse
import cv2
import numpy as np
import cloudinary
import cloudinary.uploader
import cloudinary.utils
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

# Cloudinary client (lazy init)
_cloudinary_configured: Optional[bool] = None


def _is_placeholder(val: str) -> bool:
    v = val.strip()
    return not v or (v.startswith("<") and v.endswith(">"))


def _configure_cloudinary() -> bool:
    """Configure Cloudinary SDK from CLOUDINARY_* settings. Returns True if enabled."""
    global _cloudinary_configured
    if _cloudinary_configured is not None:
        return _cloudinary_configured

    cloud_name = settings.CLOUDINARY_CLOUD_NAME.strip()
    api_key = settings.CLOUDINARY_API_KEY.strip()
    api_secret = settings.CLOUDINARY_API_SECRET.strip()

    if not (_is_placeholder(cloud_name) or _is_placeholder(api_key) or _is_placeholder(api_secret)):
        cloudinary.config(cloud_name=cloud_name, api_key=api_key, api_secret=api_secret, secure=True)
        _cloudinary_configured = True
        logger.info("Cloudinary configured for cloud: %s", cloud_name)
        return True

    raw_url = settings.CLOUDINARY_URL.strip()
    if raw_url.startswith("cloudinary://") and not _is_placeholder(raw_url):
        parsed = urlparse(raw_url)
        if parsed.username and parsed.password and parsed.hostname:
            cloudinary.config(
                cloud_name=parsed.hostname,
                api_key=unquote(parsed.username),
                api_secret=unquote(parsed.password),
                secure=True,
            )
            _cloudinary_configured = True
            logger.info("Cloudinary configured via CLOUDINARY_URL for cloud: %s", parsed.hostname)
            return True

    _cloudinary_configured = False
    logger.warning("Cloudinary not configured. File uploads will use local STORAGE_DIR (%s).", settings.STORAGE_DIR)
    return False


def _upload_to_cloudinary(contents: bytes, safe_filename: str) -> Tuple[str, str]:
    """Upload PDF (resource_type='raw') or image (resource_type='image') to Cloudinary."""
    ext = os.path.splitext(safe_filename)[1].lower()
    is_pdf = ext == ".pdf"
    resource_type = "raw" if is_pdf else "image"
    public_id = safe_filename if is_pdf else os.path.splitext(safe_filename)[0]
    folder = settings.CLOUDINARY_FOLDER.strip() or None

    result = cloudinary.uploader.upload(
        io.BytesIO(contents),
        resource_type=resource_type,
        public_id=public_id,
        folder=folder,
        overwrite=True,
        use_filename=False,
        unique_filename=False,
    )
    secure_url = result.get("secure_url")
    if not secure_url:
        raise RuntimeError("Cloudinary upload did not return a secure_url")
    return secure_url, result.get("public_id", public_id)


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


def _download_from_storage(
    object_key: str,
    local_path: str,
    file_url: Optional[str] = None,
) -> None:
    """Download a file from Cloudinary URL (or copy from local STORAGE_DIR) to a temp path."""
    if os.path.exists(local_path):
        return

    if file_url and file_url.startswith(("http://", "https://")):
        try:
            with urllib.request.urlopen(file_url, timeout=60) as resp, open(local_path, "wb") as out:
                shutil.copyfileobj(resp, out)
            return
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403) and _configure_cloudinary():
                ext = os.path.splitext(local_path)[1].lstrip(".").lower()
                res_type = "raw" if ext == "pdf" else "image"
                signed_url = cloudinary.utils.private_download_url(
                    object_key,
                    "" if res_type == "raw" else ext,
                    resource_type=res_type,
                )
                try:
                    with urllib.request.urlopen(signed_url, timeout=60) as resp, open(local_path, "wb") as out:
                        shutil.copyfileobj(resp, out)
                    return
                except urllib.error.HTTPError as signed_exc:
                    raise RuntimeError(
                        f"Cloudinary denied file download (HTTP {signed_exc.code}). "
                        "If uploading PDFs on a Free Cloudinary plan, enable "
                        "'Allow delivery of PDF and ZIP files' under Settings -> Security."
                    ) from signed_exc
            if exc.code in (401, 403):
                raise RuntimeError(
                    f"Cloudinary denied file download (HTTP {exc.code}). "
                    "If uploading PDFs on a Free Cloudinary plan, enable "
                    "'Allow delivery of PDF and ZIP files' under Settings -> Security."
                ) from exc
            raise

    # Fallback: object_key may be an explicit path or a filename under STORAGE_DIR
    candidate = object_key if os.path.exists(object_key) else os.path.join(settings.STORAGE_DIR, object_key)
    if not os.path.exists(candidate):
        raise FileNotFoundError(f"File not found: {candidate}")
    shutil.copy(candidate, local_path)


async def run_omr_job(
    job_id: str,
    object_key: str,
    exam_id: Optional[str],
    db,
    file_url: Optional[str] = None,
    cloudinary_public_id: Optional[str] = None,
):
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

        # Use staged /tmp copy if present, otherwise download from Cloudinary / STORAGE_DIR
        await asyncio.to_thread(
            _download_from_storage,
            cloudinary_public_id or object_key,
            local_path,
            file_url,
        )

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
    staged_local_path = f"/tmp/{job_id}_{os.path.basename(safe_filename)}"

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

        # Upload to Cloudinary when configured, otherwise fall back to STORAGE_DIR
        file_url: Optional[str] = None
        object_key = safe_filename
        if _configure_cloudinary():
            try:
                file_url, object_key = await asyncio.to_thread(_upload_to_cloudinary, contents, safe_filename)
            except Exception as exc:
                logger.exception("Cloudinary upload failed for %s", safe_filename)
                raise HTTPException(
                    status_code=502,
                    detail=f"Cloudinary upload failed ({type(exc).__name__}): {exc}",
                ) from exc
            storage_location = file_url
        else:
            os.makedirs(settings.STORAGE_DIR, exist_ok=True)
            save_path = os.path.join(settings.STORAGE_DIR, safe_filename)
            with open(save_path, "wb") as f:
                f.write(contents)
            storage_location = save_path
            logger.warning("Using local %s storage (Cloudinary not configured)", settings.STORAGE_DIR)

        # Stage a temp copy so background OMR processing runs immediately without re-downloading
        with open(staged_local_path, "wb") as f:
            f.write(contents)

        job_doc = {
            "job_id": job_id,
            "filename": os.path.basename(filename),
            "status": "queued",
            "file_path": storage_location,
            "object_key": object_key,
            "exam_id": exam_id,
            "result_id": None,
        }
        await db.omr_jobs.insert_one(job_doc)

    except HTTPException:
        if os.path.exists(staged_local_path):
            os.remove(staged_local_path)
        raise
    except Exception:
        if os.path.exists(staged_local_path):
            os.remove(staged_local_path)
        raise
    finally:
        await file.close()

    background_tasks.add_task(run_omr_job, job_id, safe_filename, exam_id, db, file_url, object_key)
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