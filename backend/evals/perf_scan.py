"""Medição local de desempenho da varredura e da API com dados sintéticos.

Gmail e Gemini são simulados (sem custo nem rede): o tempo medido é o do backend da EunomIA
(leitura das threads, deduplicação, persistência, cache), não o dos serviços do Google. Os números
valem só para esta máquina e não indicam capacidade em produção.

Uso (em backend): python -m evals.perf_scan
"""

import base64
import json
import os
import resource
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4
from zoneinfo import ZoneInfo

os.environ["DATABASE_PATH"] = str(Path(tempfile.mkdtemp()) / "perf.sqlite")
os.environ.setdefault("USER_TIMEZONE", "America/Sao_Paulo")

from fastapi.testclient import TestClient  # noqa: E402

from app.db import connect, initialize_database  # noqa: E402
from app.google_integration import SCOPES, sync_google  # noqa: E402
from app.main import app  # noqa: E402

TZ = ZoneInfo(os.environ["USER_TIMEZONE"])
MESSAGES_PER_THREAD = 3


def b64(text):
    return base64.urlsafe_b64encode(text.encode()).decode()


class Request:
    def __init__(self, result, counter, key):
        self.result, self.counter, self.key = result, counter, key

    def execute(self, num_retries=0):
        self.counter[self.key] = self.counter.get(self.key, 0) + 1
        return self.result


class FakeGmail:
    """Imita o recorte da Gmail API usado por load_threads: listagem paginada e threads completas."""

    def __init__(self, emails, account):
        self.counter = {}
        now = datetime.now(TZ) - timedelta(hours=2)
        self.threads = {}
        for index in range(emails):
            thread = f"{account}-t{index // MESSAGES_PER_THREAD}"
            body = (f"<p>Mensagem {index}. Podemos falar sobre o projeto {index // MESSAGES_PER_THREAD}?</p>"
                    if index % 2 else f"Mensagem {index} sobre o projeto {index // MESSAGES_PER_THREAD}. " * 20)
            parts = [{"mimeType": "text/html" if index % 2 else "text/plain", "body": {"data": b64(body)}}]
            if index % 10 == 0:
                parts.append({"mimeType": "application/zip", "filename": f"anexo-{index}.zip",
                              "body": {"attachmentId": f"att-{index}", "size": 2048}})
            self.threads.setdefault(thread, []).append({
                "id": f"{account}-m{index}", "threadId": thread, "internalDate": str(int((now - timedelta(minutes=index)).timestamp() * 1000)),
                "labelIds": ["INBOX"], "snippet": body[:60],
                "payload": {"mimeType": "multipart/mixed", "headers": [
                    {"name": "Subject", "value": f"Projeto {index // MESSAGES_PER_THREAD}"},
                    {"name": "From", "value": f"Pessoa {index} <p{index}@exemplo.test>"},
                    {"name": "To", "value": f"{account}@exemplo.test"}], "parts": parts},
            })
        self.refs = [{"id": m["id"], "threadId": m["threadId"]} for messages in self.threads.values() for m in messages]

    def users(self):
        return self

    def messages(self):
        return self

    def attachments(self):
        return self

    def list(self, userId, q, maxResults=500, pageToken=None):
        start = int(pageToken or 0)
        page = {"messages": self.refs[start:start + maxResults]}
        if start + maxResults < len(self.refs):
            page["nextPageToken"] = str(start + maxResults)
        return Request(page, self.counter, "gmail_list")

    def get(self, userId, id, **kwargs):
        if id in self.threads:
            return Request({"messages": self.threads[id]}, self.counter, "gmail_thread_get")
        return Request({"data": b64("binário")}, self.counter, "gmail_other_get")

    def threads_api(self):
        return self


def run_scan(emails, accounts=("ana",)):
    initialize_database()
    with connect() as db:
        for table in ("email_events", "emails", "tasks", "events", "email_scan_state", "email_scan_items", "integrations"):
            db.execute(f"DELETE FROM {table}")
        for account in accounts:
            db.execute("INSERT INTO integrations(name,credentials_json,account_email,account_name,connection_id) VALUES (?,?,?,?,?)",
                       (f"google:{account}@exemplo.test", json.dumps({"token": "t", "scopes": SCOPES}),
                        f"{account}@exemplo.test", account, f"conn-{account}"))
    gmails = {f"{account}@exemplo.test": FakeGmail(emails // len(accounts), account) for account in accounts}
    calls = {"gemini": 0}
    tomorrow = (datetime.now(TZ) + timedelta(days=1)).date().isoformat()

    def extraction(prompt, schema, **kwargs):
        calls["gemini"] += 1
        found = prompt.split('"subject": "Projeto ')[1].split('"')[0] if '"subject": "Projeto ' in prompt else "0"
        number = int(found)
        if number % 3 == 0:  # um terço das conversas tem reunião, um terço tem tarefa
            return {"records": [{"is_event": True, "record_type": "meeting", "title": f"Reunião projeto {number}",
                                 "date": tomorrow, "time": f"{8 + number % 9:02d}:00", "duration_minutes": 30,
                                 "description": "", "location": "", "preparation": "", "cancelled": False}]}
        if number % 3 == 1:
            return {"records": [{"is_event": True, "record_type": "deadline", "title": f"Entrega projeto {number}",
                                 "date": tomorrow, "time": "", "duration_minutes": 0, "description": "",
                                 "location": "", "preparation": "", "cancelled": False}]}
        return {"records": []}

    current = {}

    def credentials_for(account_email=None):
        current["account"] = account_email
        return MagicMock()

    def build(*args, **kwargs):
        gmail = gmails[current["account"]] if current.get("account") in gmails else next(iter(gmails.values()))
        wrapper = MagicMock()
        wrapper.users.return_value.messages.return_value = gmail
        wrapper.users.return_value.threads.return_value = gmail
        return wrapper

    lookup = MagicMock()
    lookup.return_value.matching.return_value = False
    with patch("app.google_integration.google_credentials", side_effect=credentials_for), \
            patch("app.google_integration.build", side_effect=build), \
            patch("app.google_integration.generate_structured_response", side_effect=extraction), \
            patch("app.google_integration.CalendarLookup", lookup):
        since = (datetime.now(TZ) - timedelta(days=1)).date()
        until = datetime.now(TZ).date()
        started = time.perf_counter()
        first = sync_google(since, until)
        first_time = time.perf_counter() - started
        first_calls = calls["gemini"]
        started = time.perf_counter()
        second = sync_google(since, until)
        second_time = time.perf_counter() - started
    with connect() as db:
        events = db.execute("SELECT COUNT(*), COUNT(DISTINCT source_ref) FROM events").fetchone()
        tasks = db.execute("SELECT COUNT(*), COUNT(DISTINCT source_ref) FROM tasks").fetchone()
    gmail_requests = sum(sum(g.counter.values()) for g in gmails.values())
    return {
        "emails": emails, "accounts": len(accounts), "threads": sum(len(g.threads) for g in gmails.values()),
        "first_scan_s": round(first_time, 3), "second_scan_s": round(second_time, 3),
        "gemini_calls_first": first_calls, "gemini_calls_second": calls["gemini"] - first_calls,
        "gmail_requests_total": gmail_requests,
        "pending_first": first["pending_items"], "pending_second": second["pending_items"],
        "events": events[0], "tasks": tasks[0], "duplicates": (events[0] - events[1]) + (tasks[0] - tasks[1]),
    }


def api_load():
    client = TestClient(app)
    tomorrow = datetime.now(TZ) + timedelta(days=1)
    with connect() as db:
        for index in range(2000):
            start = tomorrow + timedelta(minutes=30 * index)
            db.execute("""INSERT INTO events(id,user_id,title,description,starts_at,ends_at,status,source,updated_at)
                          VALUES (?,'demo',?,'',?,?,?,'manual','x')""",
                       (str(uuid4()), f"Evento {index}", start.isoformat(), (start + timedelta(minutes=30)).isoformat(),
                        "confirmed" if index % 2 else "pending"))
            db.execute("INSERT INTO tasks(id,user_id,title,due_at,status,source) VALUES (?,'demo',?,?,?,'manual')",
                       (str(uuid4()), f"Tarefa {index}", start.isoformat(), "pending"))
    timings = {}
    for path in ("/api/dashboard", "/api/events"):
        started = time.perf_counter()
        for _ in range(5):
            response = client.get(path)
        timings[path] = {"status": response.status_code, "avg_ms": round((time.perf_counter() - started) / 5 * 1000, 1),
                         "bytes": len(response.content)}

    def parsed(intent, **fields):
        base = {"intent": intent, "title": "", "description": "", "date": "", "time": "", "duration_minutes": 0,
                "participants": [], "participants_changed": False, "responsible": "", "deadline_reference": "",
                "range_start": "", "range_end": "", "event_refs": [], "selector": "", "status_filter": "",
                "record_type": "", "date_hint": "", "time_window": ""}
        return {**base, **fields}

    with patch("app.features.chat_engine.interpret", return_value=parsed("query_agenda", status_filter="pending")), \
            patch("app.features.chat_engine.busy_in_google", return_value=[]):
        started = time.perf_counter()
        reply = client.post("/api/chat", json={"message": "o que está aguardando aprovação?"})
        timings["chat_pending_query"] = {"status": reply.status_code, "ms": round((time.perf_counter() - started) * 1000, 1),
                                         "cards": len(reply.json().get("events") or [])}

        def one(_):
            started = time.perf_counter()
            response = client.post("/api/chat", json={"message": "o que está aguardando aprovação?"})
            return response.status_code, time.perf_counter() - started

        started = time.perf_counter()
        with ThreadPoolExecutor(20) as pool:
            results = list(pool.map(one, range(40)))
        timings["chat_40_requests_20_parallel"] = {
            "errors": sum(code != 200 for code, _ in results), "total_s": round(time.perf_counter() - started, 2),
            "max_ms": round(max(t for _, t in results) * 1000, 1)}
    return timings


def main():
    report = {"machine": os.uname().machine, "cpus": os.cpu_count(), "scan": [], "api": None}
    for emails, accounts in ((10, ("ana",)), (50, ("ana",)), (100, ("ana",)), (500, ("ana",)), (200, ("ana", "trabalho"))):
        result = run_scan(emails, accounts)
        report["scan"].append(result)
        print(json.dumps(result, ensure_ascii=False))
    report["api"] = api_load()
    report["peak_rss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    print(json.dumps(report["api"], ensure_ascii=False))
    print("peak_rss_mb", report["peak_rss_mb"])
    out = os.environ.get("PERF_OUT")
    if out:
        Path(out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
