"""Rotas das funcionalidades de produtividade (ver app/features/productivity.py)."""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from google.auth.exceptions import GoogleAuthError
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from pydantic import BaseModel, Field

from .account_session import account_operation
from .assistant import GeminiUnavailableError
from .calendar_agenda import busy_in_google
from .db import connect
from .features import productivity
from .google_integration import google_account_entries, google_credentials
from .mail_scan import message_body, scan_timezone

router = APIRouter()


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=scan_timezone())


def _not_found(error: LookupError) -> HTTPException:
    return HTTPException(status_code=404, detail=str(error) or "Não encontrado.")


# --------------------------------------------------------------------------- resumo

@router.get("/api/productivity/summary")
@account_operation
def summary():
    """Contagens para a visão geral e o selo da extensão."""
    reminders = productivity.list_reminders()
    followups = productivity.list_followups()
    return {
        "reminders_due": sum(item["due"] for item in reminders),
        "followups_open": sum(not item["snoozed"] for item in followups),
        "followups_overdue": sum(item["overdue"] and not item["snoozed"] for item in followups),
    }


# --------------------------------------------------------------------------- adiamento

class SnoozeRequest(BaseModel):
    kind: Literal["meeting", "deadline", "followup", "reminder"]
    id: str = Field(min_length=1, max_length=64)
    until: datetime


@router.get("/api/snooze/options")
def snooze_options():
    return {"options": productivity.snooze_options()}


@router.post("/api/snooze")
@account_operation
def snooze(request: SnoozeRequest):
    try:
        return productivity.snooze(request.kind, request.id, _aware(request.until))
    except LookupError as error:
        raise _not_found(error) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.delete("/api/snooze/{kind}/{record_id}")
@account_operation
def unsnooze(kind: Literal["meeting", "deadline", "followup", "reminder"], record_id: str):
    try:
        return productivity.unsnooze(kind, record_id)
    except LookupError as error:
        raise _not_found(error) from error


# --------------------------------------------------------------------------- lembretes

class ReminderRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    rule: Literal["once", "daily", "weekdays", "weekly", "monthly"]
    at: str = Field(pattern=r"^\d{2}:\d{2}$")
    start_date: date | None = None
    weekday: int | None = Field(default=None, ge=0, le=6)
    monthday: int | None = Field(default=None, ge=1, le=31)


@router.get("/api/reminders")
@account_operation
def reminders():
    return {"reminders": productivity.list_reminders()}


@router.post("/api/reminders")
@account_operation
def create_reminder(request: ReminderRequest):
    try:
        return productivity.create_reminder(request.title, request.rule, request.at, request.start_date,
                                            request.weekday, request.monthday)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post("/api/reminders/{reminder_id}/done")
@account_operation
def complete_reminder(reminder_id: UUID):
    try:
        return productivity.complete_reminder(str(reminder_id))
    except LookupError as error:
        raise _not_found(error) from error


@router.delete("/api/reminders/{reminder_id}")
@account_operation
def delete_reminder(reminder_id: UUID):
    try:
        productivity.delete_reminder(str(reminder_id))
    except LookupError as error:
        raise _not_found(error) from error
    return {"id": str(reminder_id), "deleted": True}


# --------------------------------------------------------------------------- pedidos a terceiros

class FollowupStatusRequest(BaseModel):
    status: Literal["open", "resolved_by_user", "dismissed"]


@router.get("/api/followups")
@account_operation
def followups(include_closed: bool = False):
    return {"followups": productivity.list_followups(include_closed)}


@router.patch("/api/followups/{followup_id}")
@account_operation
def update_followup(followup_id: UUID, request: FollowupStatusRequest):
    try:
        return productivity.set_followup_status(str(followup_id), request.status)
    except LookupError as error:
        raise _not_found(error) from error


@router.post("/api/followups/{followup_id}/draft")
@account_operation
def followup_draft(followup_id: UUID):
    try:
        return productivity.followup_draft(str(followup_id))
    except LookupError as error:
        raise _not_found(error) from error


# --------------------------------------------------------------------------- reuniões

class PreparationRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    due_at: datetime | None = None


@router.get("/api/events/{event_id}/briefing")
@account_operation
def briefing(event_id: UUID, summary: bool = False):
    try:
        return productivity.meeting_briefing(str(event_id), busy_in_google, with_summary=summary)
    except LookupError as error:
        raise _not_found(error) from error


@router.post("/api/events/{event_id}/preparation")
@account_operation
def add_preparation(event_id: UUID, request: PreparationRequest):
    try:
        return productivity.add_preparation_task(str(event_id), request.title,
                                                 _aware(request.due_at) if request.due_at else None)
    except LookupError as error:
        raise _not_found(error) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


# --------------------------------------------------------------------------- planejamento

class ReserveRequest(BaseModel):
    task_id: UUID
    starts_at: datetime
    ends_at: datetime


class EstimateRequest(BaseModel):
    estimate_minutes: int = Field(ge=15, le=480)


@router.get("/api/planning")
@account_operation
def planning(days: int = 5):
    return productivity.plan_tasks(days, busy_in_google)


@router.post("/api/planning/reserve")
@account_operation
def reserve(request: ReserveRequest):
    try:
        return productivity.reserve_focus_block(str(request.task_id), _aware(request.starts_at), _aware(request.ends_at),
                                                busy_in_google)
    except LookupError as error:
        raise _not_found(error) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.post("/api/tasks/{task_id}/estimate")
@account_operation
def estimate(task_id: UUID, request: EstimateRequest):
    with connect() as connection:
        result = connection.execute("UPDATE tasks SET estimate_minutes=? WHERE id=? AND user_id='demo'",
                                    (request.estimate_minutes, str(task_id)))
    if not result.rowcount:
        raise HTTPException(status_code=404, detail="Tarefa não encontrada.")
    return {"id": str(task_id), "estimate_minutes": request.estimate_minutes}


# --------------------------------------------------------------------------- pesquisa nos e-mails

class SearchRequest(BaseModel):
    question: str = Field(min_length=4, max_length=500)


def gmail_services() -> list[tuple[str, object]]:
    services = []
    for account in google_account_entries():
        credentials = google_credentials(account["account_email"] or None)
        if credentials is not None:
            services.append((account["account_email"], build("gmail", "v1", credentials=credentials)))
    return services


def read_body(gmail, message: dict) -> str:
    return message_body(message.get("payload", {}), gmail, message.get("id"))


def run_search(question: str) -> dict:
    try:
        return productivity.search_emails(question, gmail_services(), read_body)
    except GeminiUnavailableError as error:
        raise HTTPException(status_code=503, detail=str(error), headers={"Retry-After": "30"}) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except LookupError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except (HttpError, GoogleAuthError, OSError) as error:
        raise HTTPException(status_code=502, detail="Não foi possível consultar o Gmail agora. Tente novamente.") from error


@router.post("/api/search/emails")
@account_operation
def search(request: SearchRequest):
    return run_search(request.question)
