from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from pydantic import BaseModel
from typing import Optional, List
import csv, io

from app.database import get_db
from app.routers.deps import get_current_user
from app.models.user import User
from app.models.screening import ScreeningSession, ScreeningResult, ComplianceReport
from app.services import screening_service
from app.services.report_service import generate_pdf_report, send_report_email

router = APIRouter(prefix="/screening", tags=["screening"])


class ScreenRequest(BaseModel):
    name: str
    country: Optional[str] = None
    entity_type: Optional[str] = None
    date_of_birth: Optional[str] = None
    sources: Optional[List[str]] = None


class ScreenResponse(BaseModel):
    session_id: str
    query_name: str
    status: str
    total_results: int
    hit_count: int
    possible_count: int
    overall_result: str
    results: list
    sources_checked: list
    ai_narrative: Optional[str] = None


@router.post("", response_model=ScreenResponse)
def screen_entity(
    req: ScreenRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    session = screening_service.screen_entity(
        db=db,
        tenant_id=str(current_user.tenant_id),
        user_id=str(current_user.id),
        query_name=req.name,
        query_country=req.country,
        query_type=req.entity_type,
        query_dob=req.date_of_birth,
        sources=req.sources,
        ip_address=request.client.host if request.client else None,
    )
    return _session_to_response(session)


@router.post("/batch")
async def screen_batch(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    content = await file.read()
    rows: list[dict] = []

    filename = (file.filename or "").lower()
    if filename.endswith(".xlsx") or filename.endswith(".xls"):
        try:
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
            ws = wb.active
            headers = [str(c.value or "").strip().lower() for c in next(ws.iter_rows(min_row=1, max_row=1))]
            for row in ws.iter_rows(min_row=2, values_only=True):
                rows.append({headers[i]: (str(v).strip() if v is not None else "") for i, v in enumerate(row)})
        except ImportError:
            raise HTTPException(400, "openpyxl not installed — XLSX not supported on this server")
    else:
        text = content.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        rows = [{k.lower(): v for k, v in r.items()} for r in reader]

    sessions = []
    for row in rows:
        name = row.get("name") or row.get("entity") or ""
        if not name.strip():
            continue
        country = row.get("country") or None
        etype   = row.get("type") or None
        s = screening_service.screen_entity(
            db=db,
            tenant_id=str(current_user.tenant_id),
            user_id=str(current_user.id),
            query_name=name.strip(),
            query_country=country,
            query_type=etype,
            sources=None,
        )
        sessions.append(_session_to_response(s))

    return {"total": len(sessions), "sessions": sessions}


class EmailReportRequest(BaseModel):
    recipient: str


@router.post("/{session_id}/report/email")
async def email_report(
    session_id: str,
    req: EmailReportRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    s = db.query(ScreeningSession).filter_by(id=session_id, tenant_id=current_user.tenant_id).first()
    if not s:
        raise HTTPException(404, "Session not found")
    pdf_bytes = generate_pdf_report(s, current_user)
    await send_report_email(
        to=req.recipient,
        session=s,
        pdf_bytes=pdf_bytes,
        sender_name=current_user.full_name,
    )
    return {"status": "sent", "recipient": req.recipient}


@router.get("/history")
def get_history(
    page: int = 1,
    per_page: int = 20,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    q = db.query(ScreeningSession)\
          .filter(ScreeningSession.tenant_id == current_user.tenant_id)\
          .order_by(ScreeningSession.created_at.desc())
    total = q.count()
    items = q.offset((page - 1) * per_page).limit(per_page).all()
    return {
        "total": total, "page": page, "per_page": per_page,
        "items": [_session_summary(s) for s in items],
    }


@router.get("/{session_id}")
def get_session(
    session_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    s = db.query(ScreeningSession).filter_by(id=session_id, tenant_id=current_user.tenant_id).first()
    if not s:
        raise HTTPException(404, "Session not found")
    return _session_to_response(s)


@router.get("/{session_id}/report/download")
def download_report(
    session_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    s = db.query(ScreeningSession).filter_by(id=session_id, tenant_id=current_user.tenant_id).first()
    if not s:
        raise HTTPException(404, "Session not found")
    pdf_bytes = generate_pdf_report(s, current_user)
    from datetime import datetime
    date_str = datetime.utcnow().strftime("%Y%m%d")
    safe_name = "".join(c if c.isalnum() else "_" for c in (s.query_name or "entity"))[:30]
    filename = f"CIS_{date_str}_{safe_name}.pdf"
    return StreamingResponse(
        io.BytesIO(pdf_bytes),
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


def _session_to_response(s: ScreeningSession) -> dict:
    if s.hit_count > 0:
        overall = "hit"
    elif s.possible_count > 0:
        overall = "possible_match"
    else:
        overall = "clear"

    results = []
    for r in (s.results or []):
        detail = r.match_detail or {}
        results.append({
            "id": str(r.id),
            "score": r.score,
            "result": r.match_result.value if r.match_result else "clear",
            "name": r.matched_name,
            "source": r.matched_source,
            "type": r.matched_type,
            "country": r.matched_country,
            "program": r.matched_program,
            "date_of_birth": detail.get("date_of_birth"),
            "place_of_birth": detail.get("place_of_birth"),
            "aliases": detail.get("aliases") or [],
            "reason": detail.get("reason"),
            "passport_number": detail.get("passport_number"),
            "national_id": detail.get("national_id"),
            "related_entities": detail.get("aliases") or [],
            "detail": detail,
        })

    return {
        "session_id": str(s.id),
        "query_name": s.query_name,
        "status": s.status.value if s.status else "completed",
        "total_results": s.total_results,
        "hit_count": s.hit_count,
        "possible_count": s.possible_count,
        "overall_result": overall,
        "results": sorted(results, key=lambda x: -x["score"]),
        "sources_checked": s.sources_checked or [],
        "ai_narrative": s.ai_narrative or "",
        "created_at": s.created_at.isoformat() if s.created_at else None,
    }


def _session_summary(s: ScreeningSession) -> dict:
    if s.hit_count > 0:
        overall = "hit"
    elif s.possible_count > 0:
        overall = "possible_match"
    else:
        overall = "clear"
    return {
        "session_id": str(s.id),
        "query_name": s.query_name,
        "overall_result": overall,
        "hit_count": s.hit_count,
        "possible_count": s.possible_count,
        "sources_checked": s.sources_checked or [],
        "created_at": s.created_at.isoformat() if s.created_at else None,
    }
