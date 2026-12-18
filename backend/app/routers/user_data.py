"""Per-user data endpoints — everything here requires a valid JWT and
reads/writes ONLY the authenticated user's rows (the ``user_id`` always
comes from the token, never from the client).

    GET  /me/profile                candidate profile (assembled dict)
    PUT  /me/profile                create/update it (stored structured)
    GET  /me/resume                 metadata of stored resume PDFs
    POST /me/resume                 upload the original PDF (stored BYTEA)
    GET  /me/resume/pdf             download the current PDF
    DELETE /me/resume/current       delete the current PDF version
    GET  /me/resume/extracted       structured resume (assembled dict)
    PUT  /me/resume/extracted       store/replace it (stored structured)
    POST /me/resume/parse           store the browser-parsed resume
                                    (no body = legacy backend parse)
    GET  /me/evaluations            AI eligibility evaluations (own only)
    GET  /me/applications           application history (own only)
    GET  /me/applications/{sid}     one history entry (own only)

CHANGED — structured storage: PUT /me/profile and the resume endpoints
decompose the incoming dict into the profile_* / resume_* relational
tables (via app.db.repository); GET responses are assembled back into
the same dict shapes, so the frontend contract is unchanged.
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
    ExtractedResumeIn,
    ExtractedResumeOut,
    ParsedResumeIn,
    ResumeFileOut,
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
    """Upload the original resume PDF.

    Stored as BYTEA in the database and marked as the user's current
    version.

    CHANGED (local AI placement): the Ollama model runs on the USER'S
    machine, so the backend no longer calls it. Here the backend only
    extracts the raw PDF text (PyMuPDF — plain text extraction, not
    AI) and stores it with ``parse_status="pending"``. The FRONTEND
    then parses that text with the user's own Ollama
    (frontend/src/lib/localAI.ts) and stores the structured result via
    POST /me/resume/parse {"resume": …}. The outcome is readable via
    GET /me/resume/extracted."""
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

    # CHANGED — text extraction only (NOT AI): the browser does the
    # structured parsing on the user's own local model afterwards.
    raw_text = ""
    parse_status = "pending"
    parse_error = None
    try:
        raw_text = resume_parser.extract_pdf_text(data)
    except ValueError as exc:
        # Scanned/image PDF (no text layer) — there is nothing for the
        # browser to parse either, so mark it failed right away.
        parse_status = "failed"
        parse_error = str(exc)
    db_service.store_resume(
        user.id,
        {},
        resume_file_id=row.id,
        raw_text=raw_text,
        parse_status=parse_status,
        parse_error=parse_error,
    )
    return row


@router.post("/resume/parse", response_model=ExtractedResumeOut)
def parse_my_resume(
    payload: ParsedResumeIn | None = None,
    user: User = Depends(get_current_user),
):
    """Store the browser-parsed structured resume (primary path), or
    re-run the legacy backend-side parse (fallback).

    CHANGED (local AI placement):

    * WITH a body (``{"resume": …}``): the user's browser already ran
      the raw resume text through THEIR OWN Ollama
      (frontend/src/lib/localAI.ts). The backend validates + normalises
      the payload and stores it row-by-row with
      ``parse_status="parsed"`` (or "failed" when unusable).
    * WITHOUT a body: the legacy behaviour — the backend extracts the
      PDF text and calls its own Ollama client. Only useful when the
      backend runs on the same machine as the model (native setup)."""
    row = db_service.get_current_resume_file(user.id)
    if row is None:
        raise HTTPException(404, "No resume uploaded yet — POST /me/resume.")

    if payload is not None:
        # PRIMARY — browser-parsed result. Validate + normalise, then
        # store. An unusable payload is recorded as parse_status=
        # "failed" (NOT a 400) so the raw text survives for a retry.
        try:
            shaped = resume_parser.shape_parsed_resume(payload.resume)
        except ValueError as exc:
            db_service.store_resume(
                user.id, {}, resume_file_id=row.id,
                parse_status="failed", parse_error=str(exc),
            )
            return _extracted_resume_response(user.id)
        db_service.store_resume(
            user.id, shaped, resume_file_id=row.id,
            parse_status="parsed", parse_error=None,
        )
        return _extracted_resume_response(user.id)

    # FALLBACK — the legacy backend-side parse (own Ollama client).
    parsed = resume_parser.parse_resume(bytes(row.content))
    db_service.store_resume(
        user.id,
        parsed["resume"],
        resume_file_id=row.id,
        raw_text=parsed["raw_text"],
        parse_status=parsed["parse_status"],
        parse_error=parsed["parse_error"],
    )
    return _extracted_resume_response(user.id)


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
    from sqlalchemy import delete as _delete

    deleted = db.execute(
        _delete(ResumeFile)
        .where(ResumeFile.user_id == user.id,
               ResumeFile.is_current.is_(True))
    )
    if deleted.rowcount == 0:
        raise HTTPException(404, "No current resume to delete.")
    db_service.store_resume(user.id, {}, reset_parse=True)
    return Response(status_code=204)


# ---------------------------------------------------------------
# Parsed resume (structured resume_* tables)
# ---------------------------------------------------------------
def _extracted_resume_response(user_id) -> ExtractedResumeOut:
    resume = db_service.resume_as_dict(user_id)
    info = db_service.get_resume_info_row(user_id)
    if resume is None and info is None:
        raise HTTPException(404, "No extracted resume stored yet — "
                                 "upload a resume PDF to parse one.")
    return ExtractedResumeOut(
        resume=resume or {},
        extracted_at=info.extracted_at,
        raw_text=info.raw_text if info else "",
        parse_status=info.parse_status if info else "manual",
        parse_error=info.parse_error if info else None,
    )


@router.get("/resume/extracted", response_model=ExtractedResumeOut)
def get_my_extracted_resume(user: User = Depends(get_current_user)):
    return _extracted_resume_response(user.id)


@router.put("/resume/extracted", response_model=ExtractedResumeOut)
def put_my_extracted_resume(payload: ExtractedResumeIn,
                            user: User = Depends(get_current_user)):
    """Store the structured resume used by eligibility + filler.

    The dict is decomposed into the resume_* tables; if a resume PDF is
    uploaded it is linked automatically, otherwise the data stands
    alone."""
    current = db_service.get_current_resume_file(user.id)
    stored = db_service.store_resume(
        user.id, payload.resume,
        resume_file_id=current.id if current else None,
    )
    if stored is None:
        raise HTTPException(503, "Could not store the resume data — the "
                                 "database write failed. Try again.")
    return _extracted_resume_response(user.id)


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
