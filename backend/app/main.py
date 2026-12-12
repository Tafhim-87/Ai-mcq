import logging
import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pymongo.errors import PyMongoError

from app.config import settings
from app.api.omr_routes import router as omr_router
from app.api.exam_routes import router as exam_router
from app.api.result_routes import router as result_router

logger = logging.getLogger(__name__)

app = FastAPI(
    title="AI-Powered OMR Evaluation Backend",
    version="1.0.0",
    description="Backend API for 100-Question OMR scanning, alignment, recognition, scoring, and review."
)

_cors_origins = [o for o in settings.CORS_ORIGINS if "*" not in o]
_render_url = os.environ.get("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
if _render_url and _render_url not in _cors_origins:
    _cors_origins.append(_render_url)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "Accept"],
)


@app.exception_handler(PyMongoError)
async def pymongo_exception_handler(request: Request, exc: PyMongoError):
    """Return structured JSON (with CORS headers) when MongoDB Atlas is unreachable or misconfigured."""
    logger.error("Database error on %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=503,
        content={
            "detail": f"Database connection error ({type(exc).__name__}). Verify MONGO_URI and MongoDB Atlas network access."
        },
    )


os.makedirs(settings.STORAGE_DIR, exist_ok=True)

app.include_router(omr_router, prefix="/api/omr", tags=["OMR Processing"])
app.include_router(exam_router, prefix="/api/exams", tags=["Exams"])
app.include_router(result_router, prefix="/api/results", tags=["Results & Auditing"])


@app.get("/", response_class=HTMLResponse)
async def demo_frontend():
    """Serve the demo frontend (.ejs) at the backend root."""
    template_path = Path(__file__).resolve().parent / "templates" / "index.ejs"
    return template_path.read_text(encoding="utf-8")


@app.get("/health")
async def health_check():
    return {
        "status": "healthy",
        "template": "multigraphics_100q_v1",
        "max_upload_size_mb": settings.MAX_UPLOAD_SIZE_MB,
    }