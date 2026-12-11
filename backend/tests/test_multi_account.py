"""Várias contas Google: em que conta cada operação acontece e o que ocorre quando uma conta falha.

Gmail, Tasks e Gemini são simulados; verifica-se o código da EunomIA.
"""

import base64
import json
from datetime import date
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.calendar_sync import reconcile_tasks
from app.db import connect
from app.google_integration import GoogleReauthorizationRequired, SCOPES, sync_google
from tests.test_reliability import TempDatabase

TASKS_SCOPE = "https://www.googleapis.com/auth/tasks"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode()


def connect_accounts(*accounts):
    with connect() as db:
        for email, scopes in accounts:
            db.execute("INSERT INTO integrations(name,credentials_json,account_email,account_name,connection_id) VALUES (?,?,?,?,?)",
                       (f"google:{email}", json.dumps({"token": "t", "scopes": scopes}), email, email, "conn-" + email))


class MultiAccountScanTests(TempDatabase):
    def thread(self, account):
        return {f"t-{account}": [{"id": f"m-{account}", "thread_id": f"t-{account}", "subject": f"Assunto {account}",
                                   "sender": "x@exemplo.test", "received_at": "2031-05-10T10:00:00-03:00",
                                   "snippet": "", "body": "Reunião dia 14 às 10h",
                                   "attachments": [{"filename": "pauta.pdf", "mime_type": "application/pdf", "size": 20}]}]}

    def run_scan(self, failing=()):
        accounts = {"a@exemplo.test": "a", "b@exemplo.test": "b"}

        def credentials(email=None):
            if email in failing:
                raise GoogleReauthorizationRequired("A autorização do Google expirou ou foi revogada.")
            mock = MagicMock()
            mock.email = email
            return mock

        def load(gmail, since, until, attachment_index=None, since_at=None):
            account = gmail.account
            if attachment_index is not None:
                attachment_index[(f"m-{account}", "pauta.pdf")] = {"data": b64(b"%PDF reuniao")}
            return self.thread(account)

        def build(*args, credentials):
            service = MagicMock()
            service.account = accounts[credentials.email]
            return service

        lookup = MagicMock()
        lookup.return_value.matching.return_value = False
        with patch("app.google_integration.google_credentials", side_effect=credentials), \
                patch("app.google_integration.build", side_effect=build), \
                patch("app.google_integration.load_threads", side_effect=load), \
                patch("app.google_integration.generate_structured_response", return_value={"records": []}), \
                patch("app.google_integration.CalendarLookup", lookup):
            return sync_google(date(2031, 5, 10), date(2031, 5, 12))

    def test_attachment_status_is_saved_for_every_account(self):
        connect_accounts(("a@exemplo.test", SCOPES), ("b@exemplo.test", SCOPES))
        self.run_scan()
        with connect() as db:
            rows = db.execute("SELECT mailbox, attachments_json FROM emails WHERE mailbox != '' ORDER BY mailbox").fetchall()
        self.assertEqual([row["mailbox"] for row in rows], ["a@exemplo.test", "b@exemplo.test"])
        self.assertEqual([json.loads(row["attachments_json"])[0].get("analysis") for row in rows], ["analyzed", "analyzed"])

    def test_one_failing_account_does_not_stop_the_others(self):
        connect_accounts(("a@exemplo.test", SCOPES), ("b@exemplo.test", SCOPES))
        result = self.run_scan(failing={"a@exemplo.test"})
        self.assertEqual(result["accounts_scanned"], 1)
        self.assertEqual(result["account_errors"][0]["account_email"], "a@exemplo.test")
        self.assertIn("expirou", result["account_errors"][0]["message"])
        with connect() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT mailbox FROM emails WHERE mailbox != ''")], ["b@exemplo.test"])

    def test_every_account_failing_is_an_error(self):
        connect_accounts(("a@exemplo.test", SCOPES), ("b@exemplo.test", SCOPES))
        with self.assertRaises(GoogleReauthorizationRequired):
            self.run_scan(failing={"a@exemplo.test", "b@exemplo.test"})

    def test_partial_scan_is_reported_by_the_api(self):
        connect_accounts(("a@exemplo.test", SCOPES), ("b@exemplo.test", SCOPES))
        partial = {"emails": 1, "threads": 1, "email_threads_with_events": 0, "pending_items": 0, "skipped": {},
                   "accounts_scanned": 1, "account_errors": [{"account_email": "a@exemplo.test", "message": "Reconecte."}]}
        with patch("app.main.sync_google", return_value=partial):
            response = self.client.post("/api/integrations/google/sync", json={"last_hours": 24})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"]["account_errors"][0]["account_email"], "a@exemplo.test")


class TaskAccountTests(TempDatabase):
    def add_email_task(self, inbox):
        task_id = str(uuid4())
        with connect() as db:
            db.execute("""INSERT INTO tasks(id,user_id,title,description,status,source,inbox_email)
                          VALUES (?,'demo','Enviar indicadores','','pending','email',?)""", (task_id, inbox))
        return task_id

    def fake_tasks_api(self, created):
        def build(*args, credentials):
            service = MagicMock()

            def insert(tasklist, body):
                created.append((credentials.email, body["title"]))
                request = MagicMock()
                request.execute.return_value = {"id": f"gt-{len(created)}"}
                return request

            service.tasks.return_value.insert.side_effect = insert
            return service
        return build

    def credentials(self, email=None):
        mock = MagicMock()
        mock.email = email or "a@exemplo.test"
        mock.has_scopes.return_value = True
        return mock

    def test_task_goes_to_the_account_that_received_the_email(self):
        connect_accounts(("a@exemplo.test", SCOPES), ("b@exemplo.test", SCOPES))
        task = self.add_email_task("b@exemplo.test")
        created = []
        with patch("app.google_integration.google_credentials", side_effect=self.credentials), \
                patch("app.google_integration.build", side_effect=self.fake_tasks_api(created)):
            response = self.client.patch(f"/api/tasks/{task}", json={"status": "confirmed"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(created, [("b@exemplo.test", "Enviar indicadores")])
        with connect() as db:
            self.assertEqual(db.execute("SELECT provider_account FROM tasks WHERE id=?", (task,)).fetchone()[0], "b@exemplo.test")

    def test_account_without_tasks_permission_is_not_used(self):
        connect_accounts(("a@exemplo.test", [s for s in SCOPES if s != TASKS_SCOPE]), ("b@exemplo.test", SCOPES))
        task = self.add_email_task("a@exemplo.test")
        created = []
        with patch("app.google_integration.google_credentials", side_effect=self.credentials), \
                patch("app.google_integration.build", side_effect=self.fake_tasks_api(created)):
            response = self.client.patch(f"/api/tasks/{task}", json={"status": "confirmed"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(created[0][0], "b@exemplo.test")

    def test_reconciliation_reads_each_task_from_its_own_account(self):
        connect_accounts(("a@exemplo.test", SCOPES), ("b@exemplo.test", SCOPES))
        task = self.add_email_task("b@exemplo.test")
        with connect() as db:
            db.execute("UPDATE tasks SET status='confirmed', provider_id='gt-b', provider_account='b@exemplo.test' WHERE id=?", (task,))
        asked = []

        def build(*args, credentials):
            service = MagicMock()

            def get(tasklist, task):
                asked.append((credentials.email, task))
                request = MagicMock()
                request.execute.return_value = {"id": task, "title": "Enviar indicadores", "status": "completed"}
                return request

            service.tasks.return_value.get.side_effect = get
            return service

        with patch("app.calendar_sync.google_credentials", side_effect=self.credentials), \
                patch("app.calendar_sync.build", side_effect=build):
            self.assertEqual(reconcile_tasks()["completed"], 1)
        self.assertEqual(asked, [("b@exemplo.test", "gt-b")])
