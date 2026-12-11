"""Verificação de disponibilidade usada pelo chat e pela confirmação final de reuniões.

A consulta combina os compromissos da EunomIA com os calendários Google conectados. Se o
Google não puder ser consultado, o resultado é marcado como não verificado: nenhuma camada
pode tratar essa situação como horário livre.
"""

from collections.abc import Callable
from datetime import date, datetime, time, timedelta

from .db import connect
from .mail_scan import scan_timezone

Lookup = Callable[[datetime, datetime], list[dict]]

WINDOWS = {
    "morning": (time(8, 0), time(12, 0), "pela manhã"),
    "after_lunch": (time(13, 0), time(18, 0), "depois do almoço"),
    "afternoon": (time(13, 0), time(18, 0), "à tarde"),
    "evening": (time(18, 0), time(20, 0), "no fim do dia"),
    "any": (time(8, 0), time(18, 0), "no horário comercial"),
}
SLOT_STEP = timedelta(minutes=30)


def _parse(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=scan_timezone())


def _local_busy(lower: datetime, upper: datetime, ignore_id: str) -> tuple[list[dict], set[str]]:
    with connect() as connection:
        rows = connection.execute(
            """SELECT id, title, starts_at, ends_at, status, provider_id FROM events
               WHERE user_id='demo' AND status IN ('confirmed','pending','detected')""",
        ).fetchall()
        linked = connection.execute(
            "SELECT event_id, provider_id FROM event_calendar_links"
        ).fetchall()
    provider_ids: set[str] = set()
    for row in rows:
        if row["provider_id"]:
            provider_ids.add(row["provider_id"])
    for row in linked:
        provider_ids.add(row["provider_id"])
    found = []
    for row in rows:
        if row["id"] == ignore_id:
            continue
        start, end = _parse(row["starts_at"]), _parse(row["ends_at"])
        if start is None or end is None or not (start < upper and lower < end):
            continue
        confirmed = row["status"] == "confirmed"
        found.append({
            "ref": row["id"], "title": row["title"], "starts_at": start.isoformat(), "ends_at": end.isoformat(),
            "status": row["status"], "origin": "eunomia",
            "certainty": "confirmed" if confirmed else "possible",
            "reason": "" if confirmed else "aguardando aprovação",
        })
    return found, provider_ids


def busy_between(lower: datetime, upper: datetime, ignore_id: str, lookup: Lookup) -> dict:
    """Ocupações no intervalo. verified=False quando o Google não pôde ser consultado."""
    local, provider_ids = _local_busy(lower, upper, ignore_id)
    items = list(local)
    verified, warning = True, None
    try:
        remote = lookup(lower, upper)
    except Exception:  # noqa: BLE001 - qualquer falha deixa a disponibilidade sem verificação
        remote, verified = [], False
        warning = "Não consegui consultar o Google Agenda; a disponibilidade não foi verificada no Google."
    local_keys = {(item["title"].casefold(), item["starts_at"]) for item in local}
    for item in remote:
        # O mesmo evento já gravado pela EunomIA (inclusive a própria reunião em revisão) não conta duas vezes.
        if item.get("provider_id") in provider_ids or item.get("recurring_id") in provider_ids:
            continue
        start, end = _parse(item.get("starts_at")), _parse(item.get("ends_at"))
        if start is None or end is None or not (start < upper and lower < end):
            continue
        key = (str(item.get("title", "")).casefold(), start.isoformat())
        if key in local_keys:
            continue
        items.append({**item, "starts_at": start.isoformat(), "ends_at": end.isoformat(), "origin": "google",
                      "certainty": item.get("certainty", "confirmed"), "reason": item.get("reason", "")})
    items.sort(key=lambda item: item["starts_at"])
    return {"items": items, "verified": verified, "warning": warning}


def check_slot(start: datetime, end: datetime, ignore_id: str, lookup: Lookup) -> dict:
    result = busy_between(start, end, ignore_id, lookup)
    conflicts = result["items"]
    return {
        "conflicts": conflicts,
        "confirmed": [item for item in conflicts if item["certainty"] == "confirmed"],
        "possible": [item for item in conflicts if item["certainty"] != "confirmed"],
        "verified": result["verified"],
        "warning": result["warning"],
    }


def free_slots(day: date, duration_minutes: int, window: str, ignore_id: str, lookup: Lookup,
               now: datetime | None = None, limit: int = 3) -> dict:
    """Horários livres no dia, dentro da faixa pedida, sem sobrepor nenhuma ocupação conhecida."""
    tz = scan_timezone()
    first, last, label = WINDOWS.get(window) or WINDOWS["any"]
    lower = datetime.combine(day, first, tz)
    upper = datetime.combine(day, last, tz)
    duration = timedelta(minutes=max(15, int(duration_minutes or 60)))
    result = busy_between(lower, upper, ignore_id, lookup)
    busy = [(_parse(item["starts_at"]), _parse(item["ends_at"])) for item in result["items"]]
    now = now or datetime.now(tz)
    slots = []
    cursor = lower
    while cursor + duration <= upper and len(slots) < limit:
        candidate_end = cursor + duration
        if cursor > now and not any(start < candidate_end and cursor < end for start, end in busy):
            slots.append(cursor)
        cursor += SLOT_STEP
    return {"slots": slots, "verified": result["verified"], "warning": result["warning"], "label": label}
