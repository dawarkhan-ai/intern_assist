"""Per-user data endpoints — everything here requires a valid JWT and
reads/writes ONLY the authenticated user's rows (the ``user_id`` always
comes from the token, never from the client).

    GET  /me/profile                candidate profile (profile JSON)
    PUT  /me/profile                create/update it
    GET  /me/resume                 metadata of stored resume PDFs
    POST /me/resume                 upload the original PDF (stored BYTEA)
    GET  /me/resume/pdf             download the current PDF
    DELETE /me/resume/current       delete the current PDF version
    GET  /me/resume/extracted       structured resume data (resume.json)
    PUT  /me/resume/extracted       store/replace it
    GET  /me/evaluations            AI eligibility evaluations (own only)
    GET  /me/applications           application history (own only)
    GET  /me/applications/{sid}     one history entry (own only)
"""

import logging

from fastapi import (APIRouter, Depends, File, HTTPException, Response,
                     UploadFile)
from sqlalchemy.orm import Session

from app import db_service, resume_parser
from app.models import User
from app.routers.deps import get_current_user, get_db
from app.schemas import (
    AIEvaluationOut,
    ApplicationHistoryOut,
    CandidateProfileIn,
    CandidateProfileOut,
    ExtractedResumeIn,
    ExtractedResumeOut,
    ResumeFileOut,
)

logger = logging.getLogger("user_data")

router = APIRouter(prefix="/me", tags=["user data"])

_MAX_RESUME_BYTES = 10 * 1024 * 1024  # 10 MB — generous for a PDF


def _503() -> HTTPException:
    return HTTPException(
        503, "Database is not configured or unreachable (DATABASE_URL). "
             "Your data files under data/ are still used in that mode."
    )


# ---------------------------------------------------------------
# Candidate profile
# ---------------------------------------------------------------
@router.get("/profile", response_model=CandidateProfileOut)
def get_my_profile(user: User = Depends(get_current_user)):
    row = db_service.get_profile_row(user.id)
    if row is None:
        raise HTTPException(404, "No candidate profile stored yet — "
                                 "PUT /me/profile to create one.")
    return {"profile": dict(row.profile), "updated_at": row.updated_at}


@router.put("/profile", response_model=CandidateProfileOut)
def put_my_profile(payload: CandidateProfileIn,
                   user: User = Depends(get_current_user)):
    stored = db_service.upsert_profile(user.id, payload.profile)
    if stored is None:
        raise _503()
    row = db_service.get_profile_row(user.id)
    return {"profile": stored, "updated_at": row.updated_at if row else None}


# ---------------------------------------------------------------
# Original resume PDF (BYTEA)
# ---------------------------------------------------------------
@router.get("/resume", response_model=list[ResumeFileOut])
def list_my_resumes(user: User = Depends(get_current_user)):
    return db_service.list_resume_files(user.id)


@router.post("/resume", response_model=ResumeFileOut, status_code=201)
async def upload_my_resume(
    file: UploadFile = File(..., description="Resume PDF (max 10 MB)."),
    user: User = Depends(get_current_user),
):
    """Upload the original resume PDF.

    Stored as BYTEA in Neon and marked as the user's current version.
    CHANGED: right after saving, the PDF is parsed automatically —
    raw text is extracted (PyMuPDF) and the local Ollama model turns it
    into the structured resume JSON. No manual JSON entry needed. The
    parse outcome is readable via GET /me/resume/extracted (and can be
    retried via POST /me/resume/parse)."""
    data = await file.read()
    if not data:
        raise HTTPException(422, "Empty file.")
    if len(data) > _MAX_RESUME_BYTES:
        raise HTTPException(413, "Resume PDF larger than 10 MB.")
    if not data[:5].startswith(b"%PDF"):
        raise HTTPException(422, "Not a PDF file (missing %PDF header).")
    resume_id = db_service.save_resume_file(
        user.id,
        filename=file.filename or "resume.pdf",
        content=data,
        content_type=file.content_type or "application/pdf",
    )
    if resume_id is None:
        raise _503()
    row = db_service.get_current_resume_file(user.id)
    if row is None:  # defensive — save just returned an id
        raise _503()

    # NEW — automatic parse: original bytes → raw text → structured JSON
    parsed = resume_parser.parse_resume(data)
    db_service.upsert_extracted_resume(
        user.id,
        parsed["resume"],
        resume_file_id=row.id,
        raw_text=parsed["raw_text"],
        parse_status=parsed["parse_status"],
        parse_error=parsed["parse_error"],
    )
    return row


@router.post("/resume/parse", response_model=ExtractedResumeOut)
def reparse_my_resume(user: User = Depends(get_current_user)):
    """Re-run the automatic parse on the current resume PDF (e.g. after
    the local model was unavailable, or the parsing was improved)."""
    row = db_service.get_current_resume_file(user.id)
    if row is None:
        raise HTTPException(404, "No resume uploaded yet — POST /me/resume.")
    parsed = resume_parser.parse_resume(bytes(row.content))
    db_service.upsert_extracted_resume(
        user.id,
        parsed["resume"],
        resume_file_id=row.id,
        raw_text=parsed["raw_text"],
        parse_status=parsed["parse_status"],
        parse_error=parsed["parse_error"],
    )
    stored = db_service.get_extracted_resume_row(user.id)
    if stored is None:  # defensive — upsert just ran
        raise _503()
    return stored


@router.get("/resume/pdf")
def download_my_resume(user: User = Depends(get_current_user)):
    """Serve the current resume PDF bytes."""
    row = db_service.get_current_resume_file(user.id)
    if row is None:
        raise HTTPException(404, "No resume uploaded yet — POST /me/resume.")
    return Response(
        content=row.content,
        media_type=row.content_type or "application/pdf",
        headers={"Content-Disposition":
                 f'inline; filename="{row.filename}"'},
    )


@router.delete("/resume/current", status_code=204)
def delete_my_current_resume(user: User = Depends(get_current_user),
                             db: Session = Depends(get_db)):
    """Delete the current resume PDF (all versions remain in history).
    The parsed data is reset too — it belonged to that PDF."""
    from sqlalchemy import delete

    from app.models import ResumeFile

    deleted = db.execute(
        delete(ResumeFile)
        .where(ResumeFile.user_id == user.id,
               ResumeFile.is_current.is_(True))
    )
    if deleted.rowcount == 0:
        raise HTTPException(404, "No current resume to delete.")
    db_service.upsert_extracted_resume(user.id, {}, reset_parse=True)
    return Response(status_code=204)


# ---------------------------------------------------------------
# Extracted resume data (auto-parsed from the PDF)
# ---------------------------------------------------------------
@router.get("/resume/extracted", response_model=ExtractedResumeOut)
def get_my_extracted_resume(user: User = Depends(get_current_user)):
    row = db_service.get_extracted_resume_row(user.id)
    if row is None:
        raise HTTPException(404, "No extracted resume stored yet — "
                                 "upload a resume PDF to parse one.")
    return row


@router.put("/resume/extracted", response_model=ExtractedResumeOut)
def put_my_extracted_resume(payload: ExtractedResumeIn,
                            user: User = Depends(get_current_user)):
    """Store the structured resume JSON used by eligibility + filler.

    If a resume PDF is uploaded it is linked automatically; otherwise the
    JSON can stand alone."""
    current = db_service.get_current_resume_file(user.id)
    stored = db_service.upsert_extracted_resume(
        user.id, payload.resume,
        resume_file_id=current.id if current else None,
    )
    if stored is None:
        raise _503()
    row = db_service.get_extracted_resume_row(user.id)
    if row is None:  # defensive — upsert just ran
        raise _503()
    return row


# ---------------------------------------------------------------
# AI evaluations
# ---------------------------------------------------------------
@router.get("/evaluations", response_model=list[AIEvaluationOut])
def list_my_evaluations(
    limit: int = 100,
    user: User = Depends(get_current_user),
):
    """Every Ollama eligibility evaluation recorded for your runs."""
    return db_service.list_evaluations(user.id, limit=max(1, min(limit, 500)))


# ---------------------------------------------------------------
# Application history
# ---------------------------------------------------------------
@router.get("/applications", response_model=list[ApplicationHistoryOut])
def list_my_applications(
    limit: int = 100,
    user: User = Depends(get_current_user),
):
    """Your persisted application history (survives backend restarts)."""
    return db_service.list_application_history(user.id,
                                               limit=max(1, min(limit, 500)))


@router.get("/applications/{session_id}", response_model=ApplicationHistoryOut)
def get_my_application(session_id: str,
                       user: User = Depends(get_current_user)):
    row = db_service.get_application_history(user.id, session_id)
    if row is None:
        raise HTTPException(404, "No application history entry "
                                 f"'{session_id}' for your account.")
    return row
