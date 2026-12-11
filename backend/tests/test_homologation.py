"""Cenários de homologação ainda não cobertos pelos demais testes.

Google e Gemini são simulados de forma determinística; os IDs HOM-* correspondem à matriz de
homologação entregue com o relatório.
"""

import concurrent.futures
import json
import os
import time as clock
import unittest
from datetime import timedelta
from unittest.mock import MagicMock, patch

from googleapiclient.errors import HttpError

from app.availability import check_slot
from app.calendar_agenda import busy_in_google
from app.calendar_sync import reconcile_tasks
from app.db import connect
from tests.test_reliability import DAY, ChatScenarioBase, TempDatabase, at, google_event, parsed


def http_error(status, content=b"{}"):
    return HttpError(MagicMock(status=status, reason="x"), content)


class AgendaScenarios(TempDatabase):
    def test_hom_ag_total_overlap_and_containment(self):
        self.add_event("Mesmo horário", at(10), at(11))
        self.add_event("Bloco longo", at(13), at(17))
        self.assertEqual(len(check_slot(at(10), at(11), "x", lambda a, b: [])["confirmed"]), 1)
        self.assertEqual(len(check_slot(at(14), at(15), "x", lambda a, b: [])["confirmed"]), 1)

    def test_hom_ag_consecutive_events_do_not_conflict(self):
        self.add_event("Antes", at(9), at(10))
        self.add_event("Depois", at(11), at(12))
        self.assertEqual(check_slot(at(10), at(11), "x", lambda a, b: [])["conflicts"], [])

    def fake_calendar(self, calendars, events_by_calendar, failing=None):
        service = MagicMock()
        service.calendarList.return_value.list.return_value.execute.return_value = {"items": calendars}
        service.calendarList.return_value.list_next.return_value = None
        calls = []

        def events_list(**kwargs):
            calls.append(kwargs)
            request = MagicMock()
            if kwargs["calendarId"] == failing:
                request.execute.side_effect = http_error(403)
            else:
                request.execute.return_value = {"items": events_by_calendar.get(kwargs["calendarId"], [])}
            return request

        service.events.return_value.list.side_effect = events_list
        service.events.return_value.list_next.return_value = None
        return service, calls

    def test_hom_ag_every_calendar_is_read_and_recurring_instances_count(self):
        recurring = google_event(at(10), at(11), summary="Daily", recurringEventId="serie-1", id="serie-1_20310514")
        colleague = google_event(at(10, 30), at(11, 30), summary="Agenda do colega")
        service, calls = self.fake_calendar(
            [{"id": "primary", "primary": True, "accessRole": "owner"}, {"id": "colega@ex.com", "accessRole": "reader"}],
            {"primary": [recurring], "colega@ex.com": [colleague]},
        )
        self.connect_account("a@ex.com")
        credentials = MagicMock()
        credentials.has_scopes.return_value = True
        with patch("app.calendar_agenda.google_credentials", return_value=credentials), \
                patch("app.calendar_agenda.build", return_value=service):
            found = busy_in_google(at(10), at(11))
        self.assertEqual({call["calendarId"] for call in calls}, {"primary", "colega@ex.com"})
        self.assertTrue(all(call["singleEvents"] for call in calls))
        self.assertEqual({(item["title"], item["certainty"]) for item in found},
                         {("Daily", "confirmed"), ("Agenda do colega", "possible")})
        self.assertEqual(next(item for item in found if item["title"] == "Daily")["recurring_id"], "serie-1")

    def test_hom_ag_every_connected_account_is_checked(self):
        self.connect_account("pessoal@ex.com")
        self.connect_account("trabalho@ex.com")
        services = {
            "pessoal@ex.com": self.fake_calendar([{"id": "primary", "primary": True}], {})[0],
            "trabalho@ex.com": self.fake_calendar([{"id": "primary", "primary": True}],
                                                  {"primary": [google_event(at(10), at(11), summary="Cliente")]})[0],
        }
        credentials = {email: MagicMock(email=email) for email in services}
        for item in credentials.values():
            item.has_scopes.return_value = True
        with patch("app.calendar_agenda.google_credentials", side_effect=lambda email: credentials[email]), \
                patch("app.calendar_agenda.build", side_effect=lambda *a, credentials: services[credentials.email]):
            found = busy_in_google(at(10), at(11))
        self.assertEqual([(item["title"], item["account_email"]) for item in found], [("Cliente", "trabalho@ex.com")])

    def test_hom_ag_one_inaccessible_calendar_makes_the_check_unverified(self):
        service, _ = self.fake_calendar(
            [{"id": "primary", "primary": True}, {"id": "equipe", "accessRole": "reader"}], {}, failing="equipe")
        self.connect_account("a@ex.com")
        credentials = MagicMock()
        credentials.has_scopes.return_value = True
        with patch("app.calendar_agenda.google_credentials", return_value=credentials), \
                patch("app.calendar_agenda.build", return_value=service):
            result = check_slot(at(10), at(11), "x", busy_in_google)
        self.assertFalse(result["verified"])


class ChatScenarios(ChatScenarioBase):
    def test_hom_ch_complete_meeting_with_several_participants(self):
        people = [{"name": "Ana", "email": "ana@ex.com"}, {"name": "Bruno", "email": "bruno@ex.com"},
                  {"name": "Carla", "email": "carla@ex.com"}]
        body = self.say("reunião de kickoff dia 14 às 10h por 1h com Ana, Bruno e Carla", parsed(
            "create_meeting", title="Kickoff", date=DAY.isoformat(), time="10:00", duration_minutes=60, participants=people))
        self.assertEqual(body["action"], "record_confirmation_required")
        self.assertEqual(body["record"]["participants"], ["ana@ex.com", "bruno@ex.com", "carla@ex.com"])

    def test_hom_ch_multiple_requests_are_never_dropped(self):
        body = self.say("marque reunião de orçamento dia 14 às 10h por 1h e crie a tarefa de enviar a planilha até sexta",
                        {**parsed("create_meeting", title="Orçamento", date=DAY.isoformat(), time="10:00", duration_minutes=60),
                         "other_requests": ["criar tarefa: enviar a planilha até sexta"]})
        self.assertEqual(body["action"], "record_confirmation_required")
        self.assertIn("Também identifiquei outro pedido: “criar tarefa: enviar a planilha até sexta”", body["reply"])

    def test_hom_ch_long_message_is_accepted_and_oversized_is_rejected(self):
        long_text = "Contexto do projeto. " * 180
        with patch("app.features.chat_engine.generate_natural_response", return_value="Entendi o contexto."):
            body = self.say(long_text[:3990], parsed("smalltalk"))
        self.assertTrue(body["reply"])
        self.assertEqual(self.client.post("/api/chat", json={"message": "a" * 4001}).status_code, 422)

    def test_hom_ch_context_survives_summarization_and_reopening(self):
        pending = self.add_event("Planejamento", at(10), at(11), status="pending")
        self.say("o que tenho dia 14?", parsed("query_agenda", range_start=DAY.isoformat(), range_end=DAY.isoformat()))
        with patch("app.features.chat_engine.generate_natural_response", side_effect=lambda prompt: "Resumo." if prompt.startswith("Resuma") else "Certo."):
            for index in range(12):
                self.say(f"conversa {index}", parsed("smalltalk"))
        reopened = self.client.get(f"/api/chat/{self.session}")
        self.assertEqual(reopened.status_code, 200)
        self.assertGreaterEqual(len(reopened.json()["messages"]), 20)
        answer = self.say("e essa, como ficou?", parsed("inspect_events", selector="active"))
        self.assertEqual(answer["events"][0]["ref"], pending)

    def test_hom_ch_cancelling_before_confirmation_changes_nothing(self):
        event = self.add_event("Comitê", at(10), at(11))
        self.say("o que tenho dia 14?", parsed("query_agenda", range_start=DAY.isoformat(), range_end=DAY.isoformat()))
        card = self.say("cancela essa", parsed("cancel_events", selector="active"))
        self.assertEqual(card["action"], "cancel_confirmation_required")
        kept = self.say("não, deixa", parsed("discard"))
        self.assertIn("nada foi alterado", kept["reply"].casefold())
        with connect() as connection:
            self.assertEqual(connection.execute("SELECT status FROM events WHERE id=?", (event,)).fetchone()[0], "confirmed")

    def test_hom_ch_timezone_with_daylight_saving(self):
        with patch.dict(os.environ, {"USER_TIMEZONE": "America/New_York"}):
            from datetime import date as day_type
            summary = self.say("reunião dia 15 de março às 10h por 1h", parsed(
                "create_meeting", title="Planejamento", date=day_type(2032, 3, 15).isoformat(), time="10:00", duration_minutes=60))
            self.assertEqual(summary["record"]["starts_at"], "2032-03-15T10:00:00-04:00")
            self.say("descarta", parsed("discard"))
            winter = self.say("outra no dia 8 de março às 10h por 1h", parsed(
                "create_meeting", title="Inverno", date=day_type(2032, 3, 8).isoformat(), time="10:00", duration_minutes=60))
            self.assertEqual(winter["record"]["starts_at"], "2032-03-08T10:00:00-05:00")


class LargeListTests(ChatScenarioBase):
    def test_hom_ch_large_result_is_capped_with_a_count(self):
        for index in range(45):
            self.add_task(f"Tarefa {index:02d}", at(9, day=DAY + timedelta(days=index % 5)))
        body = self.say("o que está aguardando aprovação?", parsed("query_agenda", status_filter="pending"))
        self.assertEqual(len(body["events"]), 20)
        self.assertTrue(body["reply"].startswith("Encontrei 45 compromissos aguardando aprovação"))
        self.assertIn("…e mais 25.", body["reply"])
        last = self.say("e a última?", parsed("inspect_events", selector="last"))
        self.assertEqual(last["events"][0]["ref"], body["events"][-1]["ref"])


class GoogleTasksSyncTests(ChatScenarioBase):
    """HOM-TA: conclusão, reabertura, edição e exclusão feitas direto no Google Tasks."""

    def setUp(self):
        super().setUp()
        self.task = self.add_task("Revisar contrato", at(18, day=DAY - timedelta(days=3)), status="confirmed")
        with connect() as connection:
            # Tarefa criada nesta versão: a conta de criação fica registrada.
            connection.execute("UPDATE tasks SET provider_id='gt-1', provider_account='a@ex.com' WHERE id=?", (self.task,))
        self.remote = {"id": "gt-1", "title": "Revisar contrato", "status": "needsAction", "due": "2031-05-11T00:00:00.000Z"}
        service = MagicMock()

        def get(**kwargs):
            request = MagicMock()
            if isinstance(self.remote, Exception):
                request.execute.side_effect = self.remote
            else:
                request.execute.return_value = dict(self.remote)
            return request

        service.tasks.return_value.get.side_effect = get
        credentials = MagicMock()
        credentials.has_scopes.return_value = True
        for item in (patch("app.calendar_sync.google_credentials", return_value=credentials),
                     patch("app.calendar_sync.build", return_value=service)):
            item.start()
            self.addCleanup(item.stop)

    def status(self):
        with connect() as connection:
            return dict(connection.execute("SELECT status, title, due_at FROM tasks WHERE id=?", (self.task,)).fetchone())

    def overdue(self):
        body = self.say("quais tarefas estão vencidas?", parsed("query_agenda", status_filter="overdue", record_type="task"))
        return [item["ref"] for item in body.get("events") or []]

    def test_hom_ta_completed_in_google_leaves_the_overdue_list(self):
        self.assertEqual(self.overdue(), ["task:" + self.task])
        self.remote["status"] = "completed"
        self.assertEqual(reconcile_tasks()["completed"], 1)
        self.assertEqual(self.status()["status"], "done")
        self.assertEqual(self.overdue(), [])

    def test_hom_ta_reply_agrees_with_the_number_of_items(self):
        one = self.say("quais tarefas estão vencidas?", parsed("query_agenda", status_filter="overdue", record_type="task"))
        self.assertTrue(one["reply"].startswith("Encontrei 1 tarefa vencida:"), one["reply"])
        none = self.say("e as concluídas?", parsed("query_agenda", status_filter="done", record_type="task"))
        self.assertEqual(none["reply"], "Não encontrei tarefas concluídas.")

    def test_hom_ta_reopened_in_google_returns_to_open(self):
        self.remote["status"] = "completed"
        reconcile_tasks()
        self.remote["status"] = "needsAction"
        self.assertEqual(reconcile_tasks()["reopened"], 1)
        self.assertEqual(self.status()["status"], "confirmed")

    def test_hom_ta_title_and_due_edited_in_google(self):
        self.remote.update(title="Revisar contrato v2", due="2031-05-20T00:00:00.000Z")
        self.assertEqual(reconcile_tasks()["updated"], 1)
        current = self.status()
        self.assertEqual(current["title"], "Revisar contrato v2")
        self.assertTrue(current["due_at"].startswith("2031-05-20T18:00:00"))

    def test_hom_ta_deleted_in_google_is_cancelled_and_never_recreated(self):
        self.remote = http_error(404)
        with patch("app.main.create_google_task") as create:
            self.assertEqual(reconcile_tasks()["deleted"], 1)
            reconcile_tasks()
            create.assert_not_called()
        self.assertEqual(self.status()["status"], "cancelled")

    def test_hom_ta_provider_error_leaves_the_task_untouched(self):
        self.remote = http_error(500)
        self.assertEqual(reconcile_tasks()["errors"], 1)
        self.assertEqual(self.status()["status"], "confirmed")

    def test_hom_ta_reconcile_endpoint_reports_task_changes(self):
        self.remote["status"] = "completed"
        with patch("app.main.reconcile_calendar", return_value={"checked": 0, "updated": 0, "cancelled": 0, "errors": 0}):
            response = self.client.post("/api/calendar/reconcile")
        self.assertEqual(response.json()["tasks"]["completed"], 1)


class ScanFailureScenarios(TempDatabase):
    def sync(self, error):
        with patch("app.main.sync_google", side_effect=error):
            return self.client.post("/api/integrations/google/sync", json={"last_hours": 24})

    def test_hom_em_rate_limit_is_reported_as_retryable(self):
        for error in (http_error(429), http_error(403, b'{"error":{"errors":[{"reason":"rateLimitExceeded"}]}}')):
            response = self.sync(error)
            self.assertEqual(response.status_code, 503)
            self.assertIn("limitou temporariamente", response.json()["detail"])
            self.assertEqual(response.headers["retry-after"], "120")

    def test_hom_em_connection_failure_is_an_error_not_an_empty_scan(self):
        response = self.sync(OSError("Network is unreachable"))
        self.assertEqual(response.status_code, 502)
        with connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)


class SecurityScenarios(TempDatabase):
    def setUp(self):
        super().setUp()
        self.event = self.add_event("Revisão", at(10), at(11), status="pending")
        self.task = self.add_task("Tarefa", None)

    def test_hom_se_unknown_and_malformed_identifiers(self):
        self.assertEqual(self.client.patch("/api/events/00000000-0000-4000-8000-000000000000", json={"status": "rejected"}).status_code, 404)
        self.assertEqual(self.client.patch("/api/events/../../integrations", json={"status": "rejected"}).status_code, 404)
        self.assertEqual(self.client.patch("/api/events/1 OR 1=1", json={"status": "rejected"}).status_code, 422)
        self.assertEqual(self.client.patch("/api/tasks/00000000-0000-4000-8000-000000000000", json={"status": "done"}).status_code, 404)

    def test_hom_se_invalid_inputs_are_rejected(self):
        for body in ({"starts_at": "amanhã"}, {"status": "apagar"},
                     {"starts_at": at(10).isoformat(), "ends_at": at(9).isoformat()},
                     {"status": "confirmed", "attendees": ["não-é-email"]}):
            self.assertEqual(self.client.patch(f"/api/events/{self.event}", json=body).status_code, 422, body)
        self.assertEqual(self.client.post("/api/integrations/google/sync", json={"last_hours": 0}).status_code, 422)
        self.assertEqual(self.client.post("/api/integrations/google/sync", json={"last_hours": 99999}).status_code, 422)

    def test_hom_se_tokens_never_appear_in_api_responses(self):
        with connect() as connection:
            connection.execute(
                "INSERT INTO integrations(name,credentials_json,account_email,account_name,connection_id) VALUES (?,?,?,?,?)",
                ("google:a@ex.com", json.dumps({"token": "SEGREDO-ACESSO", "refresh_token": "SEGREDO-RENOVACAO",
                                                "client_secret": "SEGREDO-CLIENTE"}), "a@ex.com", "A", "conn-a"))
        from app.main import app
        checked = 0
        with patch("app.main.list_agenda", return_value={"events": [], "warnings": [], "from_date": "", "next_from": ""}):
            for route in app.routes:
                if "GET" in getattr(route, "methods", set()) and route.path.startswith("/api") and "{" not in route.path \
                        and "auth" not in route.path:
                    response = self.client.get(route.path)
                    checked += 1
                    self.assertNotIn("SEGREDO", response.text, route.path)
        self.assertGreater(checked, 5)

    def test_hom_se_repeated_and_concurrent_confirmations_create_once(self):
        def slow(**kwargs):
            clock.sleep(0.2)
            return "gid"

        with patch("app.main.create_calendar_event", side_effect=slow) as create, \
                patch("app.main.google_account_entries", return_value=[{"account_email": "a@ex.com"}]), \
                patch("app.main.busy_in_google", return_value=[]):
            with concurrent.futures.ThreadPoolExecutor(4) as pool:
                codes = list(pool.map(lambda _: self.client.patch(f"/api/events/{self.event}", json={"status": "confirmed"}).status_code, range(4)))
            again = self.client.patch(f"/api/events/{self.event}", json={"status": "confirmed"})
        self.assertEqual(sorted(codes), [200, 409, 409, 409])
        self.assertEqual(again.status_code, 409)
        self.assertEqual(create.call_count, 1)

        with patch("app.main.create_google_task", side_effect=lambda **kwargs: (clock.sleep(0.2), "gt")[1]) as create_task:
            with concurrent.futures.ThreadPoolExecutor(4) as pool:
                codes = list(pool.map(lambda _: self.client.patch(f"/api/tasks/{self.task}", json={"status": "confirmed"}).status_code, range(4)))
        self.assertEqual(sorted(codes), [200, 409, 409, 409])
        self.assertEqual(create_task.call_count, 1)

    def test_hom_se_chat_cannot_cancel_without_the_card(self):
        self.say_cancel = self.client.post("/api/chat", json={"message": "x"})  # sessão inicial
        session = self.say_cancel.json().get("session_id") if self.say_cancel.status_code == 200 else None
        with patch("app.features.chat_engine.interpret", return_value=parsed("confirm")), \
                patch("app.features.chat_engine.busy_in_google", return_value=[]):
            response = self.client.post("/api/chat", json={"message": "sim, pode cancelar tudo", "session_id": session})
        with connect() as connection:
            self.assertEqual(connection.execute("SELECT status FROM events WHERE id=?", (self.event,)).fetchone()[0], "pending")
        self.assertEqual(response.status_code, 200)


if __name__ == "__main__":
    unittest.main()


class RescanStabilityTests(TempDatabase):
    """Uma nova varredura sem conteúdo novo não pode anunciar pendências nem reabrir decisões."""

    def scan(self, threads, records_by_thread):
        from datetime import date as day_type
        from app.google_integration import sync_google
        lookup = MagicMock()
        lookup.return_value.matching.return_value = False

        def extraction(prompt, schema, **kwargs):
            key = next(name for name in records_by_thread if f'"thread_id": "{name}"' in prompt)
            return {"records": records_by_thread[key]}

        with patch("app.google_integration.google_credentials", return_value=MagicMock()), \
                patch("app.google_integration.build"), \
                patch("app.google_integration.load_threads", return_value=threads), \
                patch("app.google_integration.generate_structured_response", side_effect=extraction), \
                patch("app.google_integration.CalendarLookup", lookup):
            return sync_google(day_type(2031, 5, 10), day_type(2031, 5, 12))

    def fixtures(self):
        threads, records = {}, {}
        for name, title in (("t-a", "Reunião projeto A"), ("t-b", "Reunião projeto B")):
            threads[name] = [{"id": name + "-1", "thread_id": name, "subject": title, "sender": "x@exemplo.test",
                              "received_at": "2031-05-10T10:00:00-03:00", "snippet": "", "body": title}]
            records[name] = [{"is_event": True, "record_type": "meeting", "title": title, "date": "2031-05-14",
                              "time": "08:00", "duration_minutes": 30, "description": "", "location": "",
                              "preparation": "", "cancelled": False, "origin_message_id": name + "-1"}]
        return threads, records

    def test_hom_em_rescan_of_unchanged_threads_reports_nothing_new(self):
        threads, records = self.fixtures()
        self.assertEqual(self.scan(threads, records)["pending_items"], 2)
        self.assertEqual(self.scan(threads, records)["pending_items"], 0)
        with connect() as connection:
            changes = connection.execute("SELECT COUNT(*) FROM decision_history WHERE action='change_detected'").fetchone()[0]
            self.assertEqual(changes, 0)

    def test_hom_em_duplicate_warnings_never_reopen_a_confirmed_meeting(self):
        threads, records = self.fixtures()
        self.scan(threads, records)
        with connect() as connection:
            connection.execute("UPDATE events SET status='confirmed', provider_id='g1' WHERE title='Reunião projeto B'")
        self.scan(threads, records)
        with connect() as connection:
            row = connection.execute("SELECT status, pending_action FROM events WHERE title='Reunião projeto B'").fetchone()
        self.assertEqual((row["status"], row["pending_action"]), ("confirmed", None))


class ConflictListTests(unittest.TestCase):
    def test_hom_ag_malformed_record_does_not_break_the_agenda(self):
        from datetime import datetime, timezone
        from app.features.conflict_management import identify_conflicts
        from app.models import MeetingRecord
        start = datetime(2031, 5, 14, 10, tzinfo=timezone.utc)
        base = {"status": "pending", "source": "manual"}
        items = [MeetingRecord(id="zero", title="Sem duração", starts_at=start, ends_at=start, **base),
                 MeetingRecord(id="a", title="A", starts_at=start, ends_at=start + timedelta(hours=1), **base),
                 MeetingRecord(id="b", title="B", starts_at=start + timedelta(minutes=30), ends_at=start + timedelta(hours=2), **base),
                 MeetingRecord(id="c", title="C", starts_at=start + timedelta(hours=2), ends_at=start + timedelta(hours=3), **base)]
        result = {item.id: [other.id for other in item.conflicts_with] for item in identify_conflicts(items)}
        self.assertEqual(result, {"zero": [], "a": ["b"], "b": ["a"], "c": []})

    def test_hom_pe_conflicts_for_thousands_of_meetings_are_fast(self):
        from datetime import datetime, timezone
        from app.features.conflict_management import identify_conflicts
        from app.models import MeetingRecord
        start = datetime(2031, 5, 14, 8, tzinfo=timezone.utc)
        items = [MeetingRecord(id=str(index), title=str(index), status="pending", source="manual",
                               starts_at=start + timedelta(minutes=30 * index),
                               ends_at=start + timedelta(minutes=30 * index + (45 if index % 10 == 0 else 30)))
                 for index in range(4000)]
        began = clock.perf_counter()
        result = identify_conflicts(items)
        self.assertLess(clock.perf_counter() - began, 0.5)
        self.assertEqual(sum(item.conflict for item in result), 800)
