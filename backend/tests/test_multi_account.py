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

    def confirm(self, task, created, **body):
        with patch("app.google_integration.google_credentials", side_effect=self.credentials), \
                patch("app.google_integration.build", side_effect=self.fake_tasks_api(created)):
            return self.client.patch(f"/api/tasks/{task}", json={"status": "confirmed", **body})

    def state(self, task):
        with connect() as db:
            return dict(db.execute("SELECT status, provider_id, provider_account, inbox_email FROM tasks WHERE id=?",
                                   (task,)).fetchone())

    def add_manual_task(self):
        task_id = str(uuid4())
        with connect() as db:
            db.execute("""INSERT INTO tasks(id,user_id,title,description,status,source)
                          VALUES (?,'demo','Renovar seguro','','pending','manual')""", (task_id,))
        return task_id

    def test_origin_without_tasks_permission_is_never_replaced_silently(self):
        """Prazo profissional (conta a) não vai para a conta pessoal (b) só porque b tem permissão."""
        connect_accounts(("a@exemplo.test", [s for s in SCOPES if s != TASKS_SCOPE]), ("b@exemplo.test", SCOPES))
        task = self.add_email_task("a@exemplo.test")
        created = []
        response = self.confirm(task, created)
        self.assertEqual(response.status_code, 409, response.text)
        detail = response.json()["detail"]
        self.assertEqual(detail["code"], "tasks_account_unauthorized")
        self.assertEqual(detail["origin_accounts"], ["a@exemplo.test"])
        self.assertEqual(detail["origin_connected"], ["a@exemplo.test"])
        self.assertEqual(detail["options"], ["b@exemplo.test"])
        self.assertEqual(created, [])
        self.assertEqual(self.state(task)["status"], "pending")

    def test_disconnected_origin_is_reported_and_nothing_is_created(self):
        connect_accounts(("b@exemplo.test", SCOPES))
        task = self.add_email_task("trabalho@exemplo.test")
        created = []
        response = self.confirm(task, created)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["origin_connected"], [])
        self.assertIn("não está conectada", response.json()["detail"]["message"])
        self.assertEqual(created, [])

    def test_other_account_requires_explicit_confirmation(self):
        connect_accounts(("a@exemplo.test", [s for s in SCOPES if s != TASKS_SCOPE]), ("b@exemplo.test", SCOPES))
        task = self.add_email_task("a@exemplo.test")
        created = []
        response = self.confirm(task, created, target_account="b@exemplo.test")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["code"], "tasks_account_confirmation")
        self.assertEqual(created, [])

    def test_confirmed_choice_keeps_the_original_reference(self):
        connect_accounts(("a@exemplo.test", [s for s in SCOPES if s != TASKS_SCOPE]), ("b@exemplo.test", SCOPES))
        task = self.add_email_task("a@exemplo.test")
        created = []
        response = self.confirm(task, created, target_account="b@exemplo.test", confirm_other_account=True)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual((body["account"], body["origin_accounts"], body["cross_account"]),
                         ("b@exemplo.test", ["a@exemplo.test"], True))
        self.assertEqual(created, [("b@exemplo.test", "Enviar indicadores")])
        state = self.state(task)
        self.assertEqual((state["provider_account"], state["inbox_email"]), ("b@exemplo.test", "a@exemplo.test"))
        with connect() as db:
            audit = json.loads(db.execute("SELECT details_json FROM decision_history WHERE record_id=? AND action='confirmed'",
                                          (task,)).fetchone()[0])
        self.assertEqual(audit, {"account": "b@exemplo.test", "origin_accounts": ["a@exemplo.test"], "cross_account": True})

    def test_authorized_origin_is_not_overridden_without_confirmation(self):
        connect_accounts(("a@exemplo.test", SCOPES), ("b@exemplo.test", SCOPES))
        task = self.add_email_task("a@exemplo.test")
        created = []
        self.assertEqual(self.confirm(task, created, target_account="b@exemplo.test").status_code, 409)
        self.assertEqual(created, [])

    def test_chosen_account_without_permission_is_refused(self):
        connect_accounts(("a@exemplo.test", [s for s in SCOPES if s != TASKS_SCOPE]), ("b@exemplo.test", SCOPES))
        task = self.add_manual_task()
        created = []
        response = self.confirm(task, created, target_account="a@exemplo.test", confirm_other_account=True)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["code"], "tasks_account_unauthorized")
        self.assertEqual(created, [])

    def test_manual_task_asks_when_several_accounts_are_possible(self):
        connect_accounts(("a@exemplo.test", SCOPES), ("b@exemplo.test", SCOPES))
        task = self.add_manual_task()
        created = []
        response = self.confirm(task, created)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["code"], "tasks_account_required")
        self.assertEqual(response.json()["detail"]["options"], ["a@exemplo.test", "b@exemplo.test"])
        response = self.confirm(task, created, target_account="b@exemplo.test", remember_account=True)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(created, [("b@exemplo.test", "Renovar seguro")])
        self.assertEqual(self.client.get("/api/settings").json(), {"tasks_default_account": "b@exemplo.test"})

    def test_preference_applies_only_to_tasks_without_origin(self):
        connect_accounts(("a@exemplo.test", [s for s in SCOPES if s != TASKS_SCOPE]), ("b@exemplo.test", SCOPES),
                         ("c@exemplo.test", SCOPES))
        self.assertEqual(self.client.put("/api/settings", json={"tasks_default_account": "c@exemplo.test"}).status_code, 200)
        created = []
        manual = self.add_manual_task()
        self.assertEqual(self.confirm(manual, created).status_code, 200)
        self.assertEqual(created, [("c@exemplo.test", "Renovar seguro")])
        professional = self.add_email_task("a@exemplo.test")
        self.assertEqual(self.confirm(professional, created).status_code, 409)
        self.assertEqual(len(created), 1)

    def test_manual_task_with_a_single_authorized_account(self):
        connect_accounts(("a@exemplo.test", [s for s in SCOPES if s != TASKS_SCOPE]), ("b@exemplo.test", SCOPES))
        created = []
        self.assertEqual(self.confirm(self.add_manual_task(), created).status_code, 200)
        self.assertEqual(created, [("b@exemplo.test", "Renovar seguro")])

    def test_preference_must_be_an_authorized_account(self):
        connect_accounts(("a@exemplo.test", [s for s in SCOPES if s != TASKS_SCOPE]))
        self.assertEqual(self.client.put("/api/settings", json={"tasks_default_account": "a@exemplo.test"}).status_code, 422)
        self.assertEqual(self.client.put("/api/settings", json={"tasks_default_account": "x@exemplo.test"}).status_code, 422)

    def test_reconnect_link_suggests_the_original_account(self):
        flow = MagicMock()
        flow.authorization_url.return_value = ("https://accounts.google.com/o/oauth2/auth?x=1", "state-1")
        flow.code_verifier = "v"
        with patch("app.google_integration.Flow.from_client_config", return_value=flow), \
                patch("app.google_integration._client_config", return_value={}):
            response = self.client.get("/api/integrations/google/auth?account=a@exemplo.test", follow_redirects=False)
        self.assertEqual(response.status_code, 307)
        self.assertEqual(flow.authorization_url.call_args.kwargs["login_hint"], "a@exemplo.test")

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


def http_error(status):
    from googleapiclient.errors import HttpError
    from httplib2 import Response
    return HttpError(Response({"status": status}), b"{}")


class LegacyTaskAccountTests(TempDatabase):
    """Tarefas criadas antes do registro da conta (provider_account vazio)."""

    def setUp(self):
        super().setUp()
        self.remote = {}  # conta -> {id da tarefa: resposta ou código de erro}
        self.asked = []

        def credentials(email=None):
            mock = MagicMock()
            mock.email = email
            mock.has_scopes.return_value = True
            return mock

        def build(*args, credentials):
            service = MagicMock()

            def get(tasklist, task):
                self.asked.append((credentials.email, task))
                answer = self.remote.get(credentials.email, {}).get(task, 404)
                request = MagicMock()
                if isinstance(answer, int):
                    request.execute.side_effect = http_error(answer)
                else:
                    request.execute.return_value = dict(answer)
                return request

            service.tasks.return_value.get.side_effect = get
            return service

        for item in (patch("app.calendar_sync.google_credentials", side_effect=credentials),
                     patch("app.calendar_sync.build", side_effect=build)):
            item.start()
            self.addCleanup(item.stop)
        self.task = str(uuid4())
        with connect() as db:
            db.execute("""INSERT INTO tasks(id,user_id,title,description,status,source,provider_id)
                          VALUES (?,'demo','Enviar indicadores','','confirmed','email','gt-1')""", (self.task,))

    def row(self):
        with connect() as db:
            return dict(db.execute("SELECT status, title, provider_account, provider_link FROM tasks WHERE id=?",
                                   (self.task,)).fetchone())

    def test_task_found_in_one_account_is_linked_to_it(self):
        connect_accounts(("a@exemplo.test", SCOPES), ("z@exemplo.test", SCOPES))
        self.remote["z@exemplo.test"] = {"gt-1": {"id": "gt-1", "title": "Enviar indicadores", "status": "completed"}}
        summary = reconcile_tasks()
        self.assertEqual((summary["identified"], summary["completed"]), (1, 1))
        self.assertEqual(self.row(), {"status": "done", "title": "Enviar indicadores",
                                      "provider_account": "z@exemplo.test", "provider_link": ""})
        self.asked.clear()
        reconcile_tasks()
        self.assertEqual(self.asked, [("z@exemplo.test", "gt-1")])

    def test_changing_the_default_account_does_not_redirect_the_task(self):
        """A conta "a" vira a primeira em ordem alfabética; a tarefa continua lida apenas onde existe."""
        connect_accounts(("z@exemplo.test", SCOPES))
        self.remote["z@exemplo.test"] = {"gt-1": {"id": "gt-1", "title": "Enviar indicadores", "status": "needsAction"}}
        reconcile_tasks()
        connect_accounts(("a@exemplo.test", SCOPES))
        self.remote["a@exemplo.test"] = {"gt-1": 404}
        self.asked.clear()
        reconcile_tasks()
        self.assertEqual(self.asked, [("z@exemplo.test", "gt-1")])
        self.assertEqual(self.row()["status"], "confirmed")

    def test_task_missing_everywhere_is_unverified_not_deleted(self):
        connect_accounts(("a@exemplo.test", SCOPES), ("b@exemplo.test", SCOPES))
        summary = reconcile_tasks()
        self.assertEqual((summary["unverified"], summary["deleted"]), (1, 0))
        self.assertEqual(self.row()["status"], "confirmed")
        self.assertEqual(self.row()["provider_link"], "unverified")
        history = self.client.get("/api/tasks/history").json()["tasks"]
        self.assertTrue(history[0]["google_link_unverified"])

    def test_disconnected_original_account_then_reconnection(self):
        connect_accounts(("a@exemplo.test", SCOPES))
        self.remote["c@exemplo.test"] = {"gt-1": {"id": "gt-1", "title": "Enviar indicadores (revisado)", "status": "needsAction"}}
        reconcile_tasks()
        self.assertEqual(self.row()["provider_link"], "unverified")
        self.assertEqual(self.row()["title"], "Enviar indicadores")
        connect_accounts(("c@exemplo.test", SCOPES))
        reconcile_tasks()
        self.assertEqual(self.row(), {"status": "confirmed", "title": "Enviar indicadores (revisado)",
                                      "provider_account": "c@exemplo.test", "provider_link": ""})

    def test_recorded_account_disconnected_is_not_queried_elsewhere(self):
        connect_accounts(("a@exemplo.test", SCOPES))
        with connect() as db:
            db.execute("UPDATE tasks SET provider_account='c@exemplo.test' WHERE id=?", (self.task,))
        with patch("app.calendar_sync.google_credentials", return_value=None):
            reconcile_tasks()
        self.assertEqual(self.asked, [])
        self.assertEqual(self.row()["status"], "confirmed")

    def test_same_identifier_in_two_accounts_stays_unverified(self):
        connect_accounts(("a@exemplo.test", SCOPES), ("b@exemplo.test", SCOPES))
        self.remote["a@exemplo.test"] = {"gt-1": {"id": "gt-1", "title": "Outra tarefa", "status": "completed"}}
        self.remote["b@exemplo.test"] = {"gt-1": {"id": "gt-1", "title": "Enviar indicadores", "status": "needsAction"}}
        summary = reconcile_tasks()
        self.assertEqual((summary["unverified"], summary["completed"]), (1, 0))
        self.assertEqual(self.row()["status"], "confirmed")
        self.assertEqual(self.row()["provider_account"], "")

    def test_an_account_that_cannot_answer_keeps_the_task_unverified(self):
        connect_accounts(("a@exemplo.test", SCOPES), ("b@exemplo.test", SCOPES))
        self.remote["a@exemplo.test"] = {"gt-1": 500}
        self.remote["b@exemplo.test"] = {"gt-1": {"id": "gt-1", "title": "Enviar indicadores", "status": "completed"}}
        reconcile_tasks()
        self.assertEqual(self.row()["status"], "confirmed")
        self.assertEqual(self.row()["provider_link"], "unverified")

    def test_task_without_recoverable_origin_and_no_accounts(self):
        reconcile_tasks()
        self.assertEqual(self.asked, [])
        self.assertEqual(self.row()["status"], "confirmed")

    def test_migration_is_idempotent_and_keeps_existing_tasks(self):
        from app.db import initialize_database
        initialize_database()
        initialize_database()
        self.assertEqual(self.row()["provider_account"], "")
        self.assertEqual(self.row()["status"], "confirmed")
