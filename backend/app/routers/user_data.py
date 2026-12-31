"""Per-user data endpoints — everything here requires a valid JWT and
reads/writes ONLY the authenticated user's rows (the ``user_id`` always
comes from the token, never from the client).

    GET  /me/profile                candidate profile (assembled dict)
    PUT  /me/profile                create/update it (stored structured)
    GET  /me/resume                 metadata of stored resume PDFs
    POST /me/resume                 upload the original PDF (stored BYTEA)
    GET  /me/resume/pdf             download the current PDF
    GET  /me/resume/text            extract raw PDF text for browser auto-fill
    DELETE /me/resume/current       delete the current PDF version
    GET  /me/evaluations            AI eligibility evaluations (own only)
    GET  /me/applications           application history (own only)
    GET  /me/applications/{sid}     one history entry (own only)

CHANGED — structured storage: PUT /me/profile decomposes the incoming
dict into the profile_* relational tables (via app.db.repository);
GET /me/profile assembles it back into the same dict shape. Parsed
resume tables were removed — the browser parses the PDF text on the
fly to auto-fill the candidate profile form.
"""

import json
import logging

from fastapi import (APIRouter, Depends, File, HTTPException, Response,
                     UploadFile)
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.db import repository as db_service
from app.db.models import ResumeFile, User
from app.routers.deps import get_db
from app.schemas import (
    AIEvaluationOut,
    ApplicationHistoryOut,
    CandidateProfileIn,
    CandidateProfileOut,
    ResumeFileOut,
    ResumeTextOut,
)
from app.services import resume_parser

logger = logging.getLogger("user_data")

router = APIRouter(prefix="/me", tags=["user data"])

_MAX_RESUME_BYTES = 10 * 1024 * 1024  # 10 MB — generous for a PDF


# ---------------------------------------------------------------
# Candidate profile (structured profile_* tables)
# ---------------------------------------------------------------
@router.get("/profile", response_model=CandidateProfileOut)
def get_my_profile(user: User = Depends(get_current_user)):
    profile = db_service.profile_as_dict(user.id)
    if profile is None:
        raise HTTPException(404, "No candidate profile stored yet — "
                                 "PUT /me/profile to create one.")
    row = db_service.get_profile_row(user.id)
    return {"profile": profile,
            "updated_at": row.updated_at if row else None}


@router.put("/profile", response_model=CandidateProfileOut)
def put_my_profile(payload: CandidateProfileIn,
                   user: User = Depends(get_current_user)):
    stored = db_service.store_profile(user.id, payload.profile)
    if stored is None:
        raise HTTPException(503, "Could not store the profile — the "
                                 "database write failed. Try again.")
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
    """Upload the original resume PDF (stored as BYTEA in ``resumes``)."""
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
        raise HTTPException(503, "Could not store the resume — the "
                                 "database write failed. Try again.")
    row = db_service.get_current_resume_file(user.id)
    if row is None:  # defensive — save just returned an id
        raise HTTPException(503, "Resume write did not persist — try again.")
    return row


@router.get("/resume/text", response_model=ResumeTextOut)
def get_my_resume_text(user: User = Depends(get_current_user)):
    """Extract raw text on the fly from the user's current PDF so the
    browser can parse it with local Ollama and auto-fill the profile."""
    row = db_service.get_current_resume_file(user.id)
    if row is None:
        raise HTTPException(404, "No resume uploaded yet — POST /me/resume.")
    try:
        raw_text = resume_parser.extract_pdf_text(bytes(row.content))
        return ResumeTextOut(raw_text=raw_text, error=None)
    except ValueError as exc:
        return ResumeTextOut(raw_text="", error=str(exc))


@router.get("/resume/pdf")
def download_my_resume(user: User = Depends(get_current_user)):
    """Serve the current resume PDF bytes."""
    row = db_service.get_current_resume_file(user.id)
    if row is None:
        raise HTTPException(404, "No resume uploaded yet — POST /me/resume.")
    safe_name = (
        row.filename.replace("\\", "/").rsplit("/", 1)[-1]
        .replace('"', "").replace("\r", "").replace("\n", "")
        .strip()
        or "resume.pdf"
    )
    return Response(
        content=row.content,
        media_type=row.content_type or "application/pdf",
        headers={"Content-Disposition": f'inline; filename="{safe_name}"'},
    )


@router.delete("/resume/current", status_code=204)
def delete_my_current_resume(user: User = Depends(get_current_user),
                             db: Session = Depends(get_db)):
    """Delete the current resume PDF (all versions remain in history).
    The parsed data is reset too — it belonged to that PDF."""
    from sqlalchemy import delete as _delete

    deleted = db.execute(
        _delete(ResumeFile)
        .where(ResumeFile.user_id == user.id,
               ResumeFile.is_current.is_(True))
    )
    if deleted.rowcount == 0:
        raise HTTPException(404, "No current resume to delete.")
    return Response(status_code=204)


# ---------------------------------------------------------------
# AI evaluations
# ---------------------------------------------------------------
@router.get("/evaluations", response_model=list[AIEvaluationOut])
def list_my_evaluations(
    limit: int = 100,
    user: User = Depends(get_current_user),
):
    """Every Ollama eligibility evaluation recorded for your runs."""
    rows = db_service.list_evaluations(user.id, limit=max(1, min(limit, 500)))
    out = []
    for row in rows:
        try:
            raw = json.loads(row.raw_result) if row.raw_result else None
        except json.JSONDecodeError:
            raw = None
        out.append(AIEvaluationOut(
            id=row.id, session_id=row.session_id, job_url=row.job_url,
            model=row.model, eligible=row.eligible, reason=row.reason,
            matching_score=row.matching_score, raw_result=raw,
            created_at=row.created_at,
        ))
    return out


# ---------------------------------------------------------------
# Application history
# ---------------------------------------------------------------
@router.get("/applications", response_model=list[ApplicationHistoryOut])
def list_my_applications(
    limit: int = 100,
    user: User = Depends(get_current_user),
):
    """Your persisted application history (survives backend restarts)."""
    rows = db_service.list_application_history(
        user.id, limit=max(1, min(limit, 500)))
    return [_history_out(row) for row in rows]


@router.get("/applications/{session_id}",
            response_model=ApplicationHistoryOut)
def get_my_application(session_id: str,
                       user: User = Depends(get_current_user)):
    row = db_service.get_application_history(user.id, session_id)
    if row is None:
        raise HTTPException(404, "No application history entry "
                                 f"'{session_id}' for your account.")
    return _history_out(row)


def _history_out(row) -> ApplicationHistoryOut:
    try:
        result = json.loads(row.result) if row.result else None
    except json.JSONDecodeError:
        result = None
    try:
        events = json.loads(row.events) if row.events else None
    except json.JSONDecodeError:
        events = None
    return ApplicationHistoryOut(
        session_id=row.session_id, job_url=row.job_url, status=row.status,
        current_page=row.current_page, last_message=row.last_message,
        error=row.error, result=result, events=events,
        created_at=row.created_at, updated_at=row.updated_at,
    )
