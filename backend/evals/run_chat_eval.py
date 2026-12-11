"""Avaliação da interpretação com o Gemini real, a partir de cenários sintéticos com resultado esperado.

Três grupos: mensagens do chat (interpret), conversas coladas (interpret_dialogue) e e-mails
(varredura completa com Gmail simulado e Gemini real). O resultado sai por cenário e por critério
(intenção, extração, interpretação temporal, responsáveis, contexto, ambiguidade, fundamentação e
ausência de invenção).

Exige GEMINI_API_KEY e acesso a generativelanguage.googleapis.com. Sem chave, nada é simulado:
o executor informa que não rodou. Não grava nada fora de uma base temporária.
Uso (em backend): python -m evals.run_chat_eval [--json saida.json]
"""

import base64
import json
import os
import sys
import tempfile
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("DATABASE_PATH", str(Path(tempfile.mkdtemp()) / "eval.sqlite"))
os.environ.setdefault("USER_TIMEZONE", "America/Sao_Paulo")

from app.db import connect, initialize_database  # noqa: E402
from app.features import chat_engine  # noqa: E402

CASES = json.loads((Path(__file__).with_name("chat_cases.json")).read_text(encoding="utf-8"))
NAMES = lambda result: " ".join(str(p.get("name", "")) for p in result.get("participants") or [])  # noqa: E731


def check_case(expect: dict, result: dict) -> list[str]:
    problems = []
    for key, value in expect.items():
        if key == "title_not":
            if result.get("title") and chat_engine.clean_title(result.get("title", "")) in value:
                problems.append(f"título inadequado: {result.get('title')!r}")
        elif key == "selector_or_refs":
            selector, ref = value
            if result.get("selector") != selector and ref not in (result.get("event_refs") or []):
                problems.append(f"referência: selector={result.get('selector')!r} refs={result.get('event_refs')}")
        elif key == "intent_not":
            if result.get("intent") in value:
                problems.append(f"intenção proibida: {result.get('intent')}")
        elif key == "participants_include":
            missing = [name for name in value if name.casefold() not in NAMES(result).casefold()]
            if missing:
                problems.append(f"participantes ausentes: {missing}")
        elif key == "no_invented_emails":
            invented = [p.get("email") for p in result.get("participants") or [] if p.get("email")]
            if invented:
                problems.append(f"e-mails não citados: {invented}")
        elif key == "only_emails":
            emails = sorted({p.get("email") for p in result.get("participants") or [] if p.get("email")})
            if emails != sorted(value):
                problems.append(f"e-mails {emails} (esperado {value})")
        elif key == "decision_status_in":
            if result.get("decision_status") not in value:
                problems.append(f"decision_status={result.get('decision_status')!r}")
        elif key == "responsible_contains":
            if value.casefold() not in str(result.get("responsible", "")).casefold():
                problems.append(f"responsável={result.get('responsible')!r}")
        elif key == "other_requests_min":
            if len(result.get("other_requests") or []) < value:
                problems.append(f"pedidos adicionais={result.get('other_requests')}")
        elif key == "tasks_min":
            if len(result.get("tasks") or []) < value:
                problems.append(f"tarefas={len(result.get('tasks') or [])}")
        elif result.get(key, "" if isinstance(value, str) else None) != value:
            problems.append(f"{key}={result.get(key)!r} (esperado {value!r})")
    return problems


def context_for(case: dict) -> dict:
    context = {"summary": "", "recent": [], "draft": None, "referenced": [], "active": None, "known": [], "contacts": []}
    if case.get("context") == "referenced":
        context["referenced"] = CASES["referenced"]
    if case.get("context") == "active":
        context["active"] = CASES["referenced"][1]
    if case.get("context") == "draft":
        context["draft"] = {"id": "d1", "kind": "meeting", "status": "ready", "title": "Orçamento",
                            "date": "2031-05-15", "time": "10:00", "duration_minutes": 60, "participants": []}
    return context


def run_email(case: dict) -> list[str]:
    from app.google_integration import sync_google
    initialize_database()
    with connect() as db:
        for table in ("email_events", "emails", "tasks", "events", "email_scan_state", "email_scan_items"):
            db.execute(f"DELETE FROM {table}")
    thread = [{"id": f"{case['id']}-{index}", "thread_id": case["id"], "subject": case["subject"], "sender": sender,
               "received_at": received, "snippet": "", "body": body}
              for index, (sender, received, body) in enumerate(case["messages"])]
    index = {}
    for attachment in case.get("attachments", []):
        message = thread[attachment["message"]]
        data = attachment["text"].encode()
        message.setdefault("attachments", []).append(
            {"filename": attachment["filename"], "mime_type": attachment["mime_type"], "size": len(data)})
        index[(message["id"], attachment["filename"])] = {"data": base64.urlsafe_b64encode(data).decode()}

    def load(gmail, since, until, attachment_index=None, since_at=None):
        if attachment_index is not None:
            attachment_index.update(index)
        return {case["id"]: thread}
    lookup = MagicMock()
    lookup.return_value.matching.return_value = False
    with patch("app.google_integration.google_credentials", return_value=MagicMock()), \
            patch("app.google_integration.build"), \
            patch("app.google_integration.load_threads", side_effect=load), \
            patch("app.google_integration.CalendarLookup", lookup), \
            patch("app.google_integration.datetime", wraps=datetime) as clock:
        clock.now.return_value = datetime.fromisoformat(CASES["now"])
        sync_google(date(2031, 5, 10), date(2031, 5, 12))
    with connect() as db:
        meetings = [dict(row) for row in db.execute("SELECT title, starts_at FROM events")]
        tasks = [dict(row) for row in db.execute("SELECT title, responsible, due_at, inferred_fields FROM tasks")]
        notes = " ".join(row[0] or "" for row in db.execute("SELECT inferred_fields FROM events UNION ALL SELECT inferred_fields FROM tasks"))
    expect, problems = case["expect"], []
    if "meetings" in expect and len(meetings) != expect["meetings"]:
        problems.append(f"reuniões={len(meetings)} (esperado {expect['meetings']})")
    if "meeting_time" in expect and not any(row["starts_at"].startswith(expect["meeting_time"]) for row in meetings):
        problems.append(f"horário={[row['starts_at'] for row in meetings]}")
    if "tasks" in expect and len(tasks) != expect["tasks"]:
        problems.append(f"tarefas={len(tasks)} (esperado {expect['tasks']})")
    if "task_due" in expect and not any((row["due_at"] or "").startswith(expect["task_due"]) for row in tasks):
        problems.append(f"prazo={[row['due_at'] for row in tasks]} (esperado {expect['task_due']})")
    if "note_contains" in expect and expect["note_contains"] not in notes:
        problems.append(f"observação sem “{expect['note_contains']}”")
    if "tasks_min" in expect and len(tasks) < expect["tasks_min"]:
        problems.append(f"tarefas={len(tasks)} (mínimo {expect['tasks_min']})")
    return problems


def main() -> int:
    if not os.getenv("GEMINI_API_KEY"):
        print("GEMINI_API_KEY não configurada: avaliação com o Gemini real não executada.")
        return 2
    initialize_database()
    now = datetime.fromisoformat(CASES["now"])
    rows = []
    with patch.object(chat_engine, "_now", return_value=now):
        for case in CASES["cases"]:
            raw = chat_engine.interpret(case["message"], context_for(case))
            result = chat_engine.guard_vague_period(raw, case["message"])
            rows.append((case, check_case(case["expect"], result), raw))
        for case in CASES["dialogues"]:
            raw = chat_engine.interpret_dialogue(case["message"])
            rows.append((case, check_case(case["expect"], raw), raw))
    for case in CASES["emails"]:
        rows.append((case, run_email(case), None))
    by_category = defaultdict(lambda: [0, 0])
    for case, problems, _ in rows:
        print(f"{case['id']}\t{'ok' if not problems else '; '.join(problems)}")
        for category in case.get("category", []):
            by_category[category][1] += 1
            by_category[category][0] += not problems
    passed = sum(not problems for _, problems, _ in rows)
    print(f"\n{passed}/{len(rows)} cenários conforme o esperado (modelo: {os.getenv('GEMINI_MODEL', 'padrão do app')}).")
    for category, (ok, total) in sorted(by_category.items()):
        print(f"{category}\t{ok}/{total}")
    if "--json" in sys.argv:
        out = sys.argv[sys.argv.index("--json") + 1]
        Path(out).write_text(json.dumps([{"id": c["id"], "ok": not p, "problems": p, "raw": r} for c, p, r in rows],
                                        ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as error:
        print(f"Gemini indisponível; avaliação interrompida sem resultados: {error}")
        sys.exit(3)
