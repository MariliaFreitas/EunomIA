"""Funcionalidades de produtividade (entrega complementar).

Gmail, Calendar, Tasks e Gemini são simulados; o relógio é fixo em segunda-feira, 12/05/2031, 8h (São Paulo).
O que se verifica é o comportamento da EunomIA; a qualidade do texto gerado pelo Gemini não é medida aqui.
"""

import json
from datetime import date, datetime, time, timedelta
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

from app.db import connect
from app.features import productivity
from app.google_integration import SCOPES, sync_google
from tests.test_reliability import DAY, TZ, ChatScenarioBase, TempDatabase, at, parsed

NOW = at(8, day=DAY - timedelta(days=2))  # segunda-feira, 12/05/2031, 8h
OWNER = "ana@empresa.test"


class FrozenClock(TempDatabase):
    def setUp(self):
        super().setUp()
        for target in ("app.features.productivity._now", "app.features.chat_engine._now"):
            clock = patch(target, return_value=NOW)
            clock.start()
            self.addCleanup(clock.stop)

    def connect_owner(self, email=OWNER, scopes=SCOPES):
        with connect() as db:
            db.execute("INSERT INTO integrations(name,credentials_json,account_email,account_name,connection_id) VALUES (?,?,?,?,?)",
                       (f"google:{email}", json.dumps({"token": "t", "scopes": scopes}), email, email, "conn-" + email))


def thread(*messages):
    return [{"id": message_id, "thread_id": "t1", "subject": "Indicadores do trimestre", "sender": sender,
             "received_at": received, "snippet": text[:40], "body": text}
            for message_id, sender, received, text in messages]


REQUEST = ("m1", f"Ana <{OWNER}>", "2031-05-05T09:00:00-03:00", "Bruno, pode me enviar os indicadores até quinta (08/05)?")


# --------------------------------------------------------------------------- 1. pedidos a terceiros

class DelegationHelpers:
    def store(self, items, ordered=None):
        with connect() as connection:
            return productivity.store_delegations(connection, "t1", ordered or thread(REQUEST), items, OWNER)

    def item(self, **extra):
        return {"title": "Enviar os indicadores", "assignee_name": "Bruno", "assignee_email": "bruno@cliente.test",
                "requested_message_id": "m1", "due_date": "2031-05-08", "status": "open", "last_update": "", **extra}


class DelegationTests(DelegationHelpers, FrozenClock):
    def test_open_request_is_listed_with_waiting_days_and_overdue_flag(self):
        self.assertEqual(self.store([self.item()]), 1)
        [followup] = productivity.list_followups()
        self.assertEqual((followup["title"], followup["status"], followup["waiting_days"], followup["overdue"]),
                         ("Enviar os indicadores", "open", 7, True))
        self.assertIn("authuser=ana%40empresa.test", followup["gmail_url"])

    def test_request_not_sent_by_the_mailbox_owner_is_rejected(self):
        other = ("m1", "Bruno <bruno@cliente.test>", "2031-05-05T09:00:00-03:00", "Ana, pode revisar?")
        self.assertEqual(self.store([self.item()], thread(other)), 0)
        self.assertEqual(self.store([self.item(requested_message_id="inventado")]), 0)
        self.assertEqual(self.store([self.item(assignee_email=OWNER)]), 0)
        self.assertEqual(productivity.list_followups(), [])

    def test_answer_without_delivery_is_different_from_resolution(self):
        self.store([self.item()])
        self.store([self.item(status="acknowledged", last_update="Bruno disse que envia na semana que vem.")])
        [followup] = productivity.list_followups()
        self.assertEqual((followup["status"], followup["last_update"]), ("acknowledged", "Bruno disse que envia na semana que vem."))
        self.store([self.item(status="resolved", last_update="Planilha enviada.")])
        self.assertEqual(productivity.list_followups(), [])
        self.assertEqual(productivity.list_followups(include_closed=True)[0]["status"], "resolved")

    def test_user_decision_is_kept_when_the_thread_is_read_again(self):
        self.store([self.item()])
        followup_id = productivity.list_followups()[0]["id"]
        productivity.set_followup_status(followup_id, "dismissed")
        self.store([self.item(status="open")])
        self.assertEqual(productivity.list_followups(), [])

    def test_overdue_requests_come_first(self):
        self.store([self.item(), self.item(title="Aprovar o orçamento", due_date="")])
        self.assertEqual([item["title"] for item in productivity.list_followups()],
                         ["Enviar os indicadores", "Aprovar o orçamento"])

    def test_scan_stores_requests_found_by_the_extraction(self):
        self.connect_owner()

        def load(gmail, since, until, attachment_index=None, since_at=None):
            return {"t1": thread(REQUEST)}

        import hashlib
        namespace = "google-" + hashlib.sha256(OWNER.encode()).hexdigest()[:16] + ":"
        # O modelo recebe e devolve os IDs com o prefixo da conta, como na varredura real.
        response = {"records": [], "delegations": [self.item(requested_message_id=namespace + "m1")]}
        prompts = []
        lookup = MagicMock()
        lookup.return_value.matching.return_value = False
        with patch("app.google_integration.google_credentials", return_value=MagicMock()), \
                patch("app.google_integration.build", return_value=MagicMock()), \
                patch("app.google_integration.load_threads", side_effect=load), \
                patch("app.google_integration.generate_structured_response",
                      side_effect=lambda prompt, schema, **kw: prompts.append((prompt, schema)) or response), \
                patch("app.google_integration.CalendarLookup", lookup):
            sync_google(date(2031, 5, 5), date(2031, 5, 12), OWNER)
        self.assertIn("delegations", prompts[0][1]["properties"])
        self.assertIn(f"dono da caixa ({OWNER})", prompts[0][0])
        [followup] = productivity.list_followups()
        self.assertEqual(followup["assignee_email"], "bruno@cliente.test")

    def test_followup_api(self):
        self.store([self.item()])
        followup_id = productivity.list_followups()[0]["id"]
        self.assertEqual(len(self.client.get("/api/followups").json()["followups"]), 1)
        response = self.client.patch(f"/api/followups/{followup_id}", json={"status": "resolved_by_user"})
        self.assertEqual(response.json()["status"], "resolved_by_user")
        self.assertEqual(self.client.get("/api/followups").json()["followups"], [])
        self.assertEqual(self.client.patch(f"/api/followups/{uuid4()}", json={"status": "open"}).status_code, 404)


# --------------------------------------------------------------------------- 4. cobrança fundamentada

class FollowupDraftTests(DelegationHelpers, FrozenClock):
    def setUp(self):
        super().setUp()
        self.store([self.item()])
        self.followup_id = productivity.list_followups()[0]["id"]
        with connect() as db:
            db.execute("""INSERT INTO emails(id,user_id,provider_id,conversation_id,subject,sender,received_at,snippet)
                          VALUES ('e1','demo','m1','t1','Indicadores do trimestre',?, '2031-05-05T09:00:00-03:00','Bruno, pode me enviar')""",
                       (f"Ana <{OWNER}>",))

    def test_draft_uses_the_recorded_facts_and_never_sends(self):
        with patch("app.features.productivity.generate_natural_response", return_value="Olá, Bruno! Texto do modelo.") as model:
            draft = productivity.followup_draft(self.followup_id)
        prompt = model.call_args.args[0]
        self.assertIn("Feito em 05/05/2031", prompt)
        self.assertIn("Prazo combinado: 08/05/2031 (vencido)", prompt)
        self.assertIn("Bruno, pode me enviar", prompt)
        self.assertEqual((draft["body"], draft["generated_by"], draft["subject"]),
                         ("Olá, Bruno! Texto do modelo.", "model", "Re: Indicadores do trimestre"))
        query = parse_qs(urlparse(draft["gmail_compose_url"]).query)
        self.assertEqual((query["to"], query["view"], query["authuser"]), (["bruno@cliente.test"], ["cm"], [OWNER]))

    def test_template_when_the_model_is_unavailable(self):
        with patch("app.features.productivity.generate_natural_response", side_effect=RuntimeError("indisponível")):
            draft = productivity.followup_draft(self.followup_id)
        self.assertEqual(draft["generated_by"], "template")
        self.assertIn("Retomando o pedido de 05/05/2031: enviar os indicadores.", draft["body"])
        self.assertIn("O prazo combinado era 08/05/2031.", draft["body"])

    def test_draft_api(self):
        with patch("app.features.productivity.generate_natural_response", return_value="Texto."):
            response = self.client.post(f"/api/followups/{self.followup_id}/draft")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["to"], "bruno@cliente.test")


# --------------------------------------------------------------------------- 5. adiamento e lembretes

class SnoozeTests(FrozenClock):
    def test_snooze_hides_until_the_date_without_changing_the_deadline(self):
        task = self.add_task("Revisar contrato", at(18, day=DAY))
        until = NOW + timedelta(days=1)
        response = self.client.post("/api/snooze", json={"kind": "deadline", "id": task, "until": until.isoformat()})
        self.assertEqual(response.status_code, 200, response.text)
        row = next(item for item in self.client.get("/api/dashboard").json()["tasks"] if item["id"] == task)
        self.assertEqual(row["snoozed_until"], until.isoformat())
        self.assertEqual(row["due_at"], at(18, day=DAY).isoformat())
        self.assertTrue(productivity.is_snoozed(row["snoozed_until"]))
        self.assertEqual(self.client.delete(f"/api/snooze/deadline/{task}").json()["snoozed_until"], None)

    def test_meeting_snooze_is_exposed_in_the_events_list(self):
        event = self.add_event("Alinhamento", at(10), at(11), status="pending")
        self.client.post("/api/snooze", json={"kind": "meeting", "id": event, "until": (NOW + timedelta(hours=2)).isoformat()})
        row = next(item for item in self.client.get("/api/events").json()["events"] if item["id"] == event)
        self.assertTrue(row["snoozed_until"])

    def test_invalid_snoozes(self):
        task = self.add_task("Revisar contrato", at(18, day=DAY))
        past = self.client.post("/api/snooze", json={"kind": "deadline", "id": task, "until": (NOW - timedelta(hours=1)).isoformat()})
        self.assertEqual(past.status_code, 422)
        far = self.client.post("/api/snooze", json={"kind": "deadline", "id": task, "until": (NOW + timedelta(days=91)).isoformat()})
        self.assertEqual(far.status_code, 422)
        missing = self.client.post("/api/snooze", json={"kind": "deadline", "id": "x", "until": (NOW + timedelta(hours=1)).isoformat()})
        self.assertEqual(missing.status_code, 404)

    def test_quick_options(self):
        labels = [(item["label"], item["until"][:16]) for item in productivity.snooze_options()]
        self.assertEqual(labels, [("Daqui a 1 hora", "2031-05-12T09:00"), ("Amanhã às 9h", "2031-05-13T09:00"),
                                  ("Segunda às 9h", "2031-05-19T09:00"), ("Em uma semana", "2031-05-19T09:00")])


class ReminderTests(FrozenClock):
    def test_next_occurrence_rules(self):
        after = NOW  # segunda 8h
        nine = time(9, 0)
        self.assertEqual(productivity.next_occurrence("daily", nine, after), at(9, day=date(2031, 5, 12)))
        self.assertEqual(productivity.next_occurrence("daily", time(7, 0), after), at(7, day=date(2031, 5, 13)))
        friday = at(18, day=date(2031, 5, 16))
        self.assertEqual(productivity.next_occurrence("weekdays", nine, friday), at(9, day=date(2031, 5, 19)))
        self.assertEqual(productivity.next_occurrence("weekly", nine, after, weekday=3), at(9, day=date(2031, 5, 15)))
        self.assertEqual(productivity.next_occurrence("monthly", nine, at(10, day=date(2031, 1, 31)), monthday=31),
                         at(9, day=date(2031, 2, 28)))
        self.assertEqual(productivity.next_occurrence("once", nine, after, start=date(2031, 5, 20)), at(9, day=date(2031, 5, 20)))

    def test_create_list_complete_and_delete(self):
        created = self.client.post("/api/reminders", json={"title": "Enviar relatório", "rule": "weekly", "at": "09:00", "weekday": 0})
        self.assertEqual(created.status_code, 200, created.text)
        reminder = created.json()
        self.assertEqual((reminder["next_at"][:16], reminder["rule_label"], reminder["due"]),
                         ("2031-05-12T09:00", "toda segunda", False))
        with patch("app.features.productivity._now", return_value=NOW + timedelta(hours=2)):
            self.assertTrue(self.client.get("/api/reminders").json()["reminders"][0]["due"])
            self.assertEqual(self.client.get("/api/productivity/summary").json()["reminders_due"], 1)
            done = self.client.post(f"/api/reminders/{reminder['id']}/done").json()
        self.assertEqual(done["next_at"][:16], "2031-05-19T09:00")
        self.client.delete(f"/api/reminders/{reminder['id']}")
        self.assertEqual(self.client.get("/api/reminders").json()["reminders"], [])

    def test_one_time_reminder_ends_after_done(self):
        reminder = productivity.create_reminder("Ligar para o contador", "once", "10:00")
        self.assertEqual(reminder["next_at"][:16], "2031-05-12T10:00")
        productivity.complete_reminder(reminder["id"], now=NOW + timedelta(hours=3))
        self.assertEqual(productivity.list_reminders(), [])

    def test_snoozed_reminder_is_not_due(self):
        reminder = productivity.create_reminder("Pagar boleto", "daily", "08:30")
        productivity.snooze("reminder", reminder["id"], NOW + timedelta(hours=3))
        with patch("app.features.productivity._now", return_value=NOW + timedelta(hours=1)):
            self.assertFalse(productivity.list_reminders()[0]["due"])
        with patch("app.features.productivity._now", return_value=NOW + timedelta(hours=4)):
            self.assertTrue(productivity.list_reminders()[0]["due"])

    def test_invalid_reminders(self):
        self.assertEqual(self.client.post("/api/reminders", json={"title": "x", "rule": "hourly", "at": "09:00"}).status_code, 422)
        self.assertEqual(self.client.post("/api/reminders", json={"title": "x", "rule": "daily", "at": "9h"}).status_code, 422)
        self.assertEqual(self.client.post("/api/reminders", json={"title": "  ", "rule": "daily", "at": "09:00"}).status_code, 422)
        with self.assertRaises(ValueError):
            productivity.create_reminder("x", "once", "09:00", start=date(2031, 5, 1))


# --------------------------------------------------------------------------- 2 e 7. preparação de reuniões

class PreparationTests(FrozenClock):
    def setUp(self):
        super().setUp()
        self.meeting = self.add_event("Apresentação Atlas", at(14), at(15), status="pending")

    def due(self, task_id):
        with connect() as db:
            return db.execute("SELECT due_at, status FROM tasks WHERE id=?", (task_id,)).fetchone()

    def test_preparation_is_due_the_evening_before(self):
        task = productivity.add_preparation_task(self.meeting, "Revisar a proposta")
        self.assertEqual(task["due_at"], at(18, day=DAY - timedelta(days=1)).isoformat())
        self.assertEqual(task["event_id"], self.meeting)

    def test_preparation_must_end_before_the_meeting(self):
        with self.assertRaises(ValueError):
            productivity.add_preparation_task(self.meeting, "Revisar", due_at=at(16))
        response = self.client.post(f"/api/events/{self.meeting}/preparation", json={"title": "Revisar", "due_at": at(16).isoformat()})
        self.assertEqual(response.status_code, 422)

    def test_rescheduling_moves_open_preparation(self):
        task = productivity.add_preparation_task(self.meeting, "Revisar a proposta")["id"]
        response = self.client.patch(f"/api/events/{self.meeting}", json={
            "title": "Apresentação Atlas", "description": "", "starts_at": at(14, day=DAY + timedelta(days=1)).isoformat(),
            "ends_at": at(15, day=DAY + timedelta(days=1)).isoformat(), "location": ""})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.due(task)["due_at"], at(18, day=DAY).isoformat())

    def test_cancelling_cancels_pending_and_flags_sent_preparation(self):
        pending = productivity.add_preparation_task(self.meeting, "Revisar a proposta")["id"]
        sent = productivity.add_preparation_task(self.meeting, "Enviar a pauta")["id"]
        with connect() as db:
            db.execute("UPDATE tasks SET status='confirmed', provider_id='gt-1' WHERE id=?", (sent,))
        self.client.patch(f"/api/events/{self.meeting}", json={"status": "cancelled"})
        self.assertEqual(self.due(pending)["status"], "cancelled")
        self.assertEqual(self.due(sent)["status"], "confirmed")
        with connect() as db:
            notes = db.execute("SELECT inferred_fields FROM tasks WHERE id=?", (sent,)).fetchone()[0]
        self.assertIn("foi cancelada", notes)

    def test_extracted_preparation_tasks_are_linked_to_the_meeting(self):
        with connect() as db:
            created = productivity.store_preparation(db, self.meeting, ["Revisar a proposta", "Enviar a pauta", "x"])
        self.assertEqual(created, 2)
        self.assertEqual([item["title"] for item in productivity.preparation_tasks(self.meeting)],
                         ["Revisar a proposta", "Enviar a pauta"])
        with connect() as db:
            self.assertEqual(productivity.store_preparation(db, self.meeting, ["Revisar a proposta"]), 1)
        self.assertEqual(len(productivity.preparation_tasks(self.meeting)), 2)

    def test_briefing_gathers_context(self):
        productivity.add_preparation_task(self.meeting, "Revisar a proposta")
        with connect() as db:
            db.execute("UPDATE events SET attendees_json=?, description='Apresentar a proposta comercial' WHERE id=?",
                       (json.dumps(["bruno@cliente.test"]), self.meeting))
            productivity.store_delegations(db, "t1", thread(REQUEST), [{
                "title": "Enviar os indicadores", "assignee_name": "Bruno", "assignee_email": "bruno@cliente.test",
                "requested_message_id": "m1", "status": "open"}], OWNER)
            db.execute("""INSERT INTO emails(id,user_id,provider_id,conversation_id,subject,sender,received_at,snippet)
                          VALUES ('e9','demo','x9','t9','Dúvida sobre a proposta','Bruno <bruno@cliente.test>',?, '')""",
                       ((NOW - timedelta(days=1)).isoformat(),))
        conflict = self.add_event("Cliente", at(14, 30), at(15, 30))
        with patch("app.features.productivity.generate_natural_response", return_value="- Objetivo: apresentar a proposta"):
            response = self.client.get(f"/api/events/{self.meeting}/briefing?summary=true")
        self.assertEqual(response.status_code, 200, response.text)
        briefing = response.json()
        self.assertEqual(briefing["summary"], "- Objetivo: apresentar a proposta")
        self.assertEqual([item["title"] for item in briefing["preparation"]], ["Revisar a proposta"])
        self.assertEqual([item["title"] for item in briefing["followups"]], ["Enviar os indicadores"])
        self.assertEqual([item["subject"] for item in briefing["recent_emails"]], ["Dúvida sobre a proposta"])
        self.assertEqual([item["ref"] for item in briefing["conflicts"]], [conflict])

    def test_briefing_without_model(self):
        with patch("app.features.productivity.generate_natural_response", side_effect=RuntimeError("x")):
            briefing = productivity.meeting_briefing(self.meeting, with_summary=True)
        self.assertIsNone(briefing["summary"])
        self.assertEqual(self.client.get(f"/api/events/{uuid4()}/briefing").status_code, 404)


# --------------------------------------------------------------------------- 8. planejamento

class PlanningTests(FrozenClock):
    def plan(self, lookup=lambda start, end: [], days=5):
        return productivity.plan_tasks(days, lookup)

    def test_earliest_deadline_first_in_free_working_hours(self):
        later = self.add_task("Relatório anual", at(18, day=DAY + timedelta(days=2)))
        sooner = self.add_task("Revisar contrato", at(18, day=DAY))
        self.add_event("Daily", at(9, day=NOW.date()), at(10, day=NOW.date()))
        plan = self.plan()
        self.assertEqual([entry["task_id"] for entry in plan["plan"]], [sooner, later])
        self.assertEqual(plan["plan"][0]["slot_start"], at(10, day=NOW.date()).isoformat())
        self.assertEqual(plan["plan"][1]["slot_start"], at(11, day=NOW.date()).isoformat())

    def test_google_busy_time_and_estimates_are_respected(self):
        task = self.add_task("Preparar apresentação", at(18, day=DAY))
        with connect() as db:
            db.execute("UPDATE tasks SET estimate_minutes=120 WHERE id=?", (task,))
        busy = [{"title": "Cliente", "starts_at": at(9, day=NOW.date()).isoformat(), "ends_at": at(12, day=NOW.date()).isoformat(),
                 "certainty": "confirmed", "reason": "", "account_email": OWNER, "provider_id": "g1"}]
        entry = self.plan(lambda start, end: busy)["plan"][0]
        self.assertEqual((entry["slot_start"], entry["slot_end"]),
                         (at(12, day=NOW.date()).isoformat(), at(14, day=NOW.date()).isoformat()))

    def test_deadline_without_room_is_reported(self):
        task = self.add_task("Tarefa de 8 horas", at(10, day=NOW.date()))
        with connect() as db:
            db.execute("UPDATE tasks SET estimate_minutes=480 WHERE id=?", (task,))
        self.assertEqual(self.plan()["plan"][0]["result"], "no_slot")

    def test_weekend_is_skipped(self):
        friday = at(17, 30, day=date(2031, 5, 16))
        with patch("app.features.productivity._now", return_value=friday):
            self.add_task("Revisão", at(18, day=date(2031, 5, 20)))
            entry = next(item for item in productivity.plan_tasks(5, lambda s, e: [])["plan"] if item["title"] == "Revisão")
        self.assertEqual(entry["slot_start"], at(9, day=date(2031, 5, 19)).isoformat())

    def test_overdue_task_gets_the_first_free_slot(self):
        self.add_task("Atrasada", NOW - timedelta(days=2))
        entry = self.plan()["plan"][0]
        self.assertEqual((entry["result"], entry["slot_start"]), ("overdue", at(9, day=NOW.date()).isoformat()))

    def test_unverified_google_agenda_is_reported(self):
        self.add_task("Revisar contrato", at(18, day=DAY))

        def failing(start, end):
            raise OSError("rede")

        plan = self.plan(failing)
        self.assertFalse(plan["verified"])
        self.assertTrue(plan["warning"])

    def test_reserve_creates_a_pending_meeting_and_refuses_taken_slots(self):
        task = self.add_task("Revisar contrato", at(18, day=DAY))
        start, end = at(10, day=NOW.date()), at(11, day=NOW.date())
        with patch("app.productivity_api.busy_in_google", return_value=[]):
            response = self.client.post("/api/planning/reserve", json={"task_id": task, "starts_at": start.isoformat(),
                                                                      "ends_at": end.isoformat()})
            self.assertEqual(response.status_code, 200, response.text)
            again = self.client.post("/api/planning/reserve", json={"task_id": task, "starts_at": start.isoformat(),
                                                                   "ends_at": end.isoformat()})
        self.assertEqual(again.status_code, 409)
        with connect() as db:
            event = db.execute("SELECT title, status, source_ref FROM events WHERE id=?", (response.json()["event_id"],)).fetchone()
        self.assertEqual(tuple(event), ("Foco: Revisar contrato", "pending", f"plan:{task}"))

    def test_planning_and_estimate_api(self):
        task = self.add_task("Revisar contrato", at(18, day=DAY))
        self.assertEqual(self.client.post(f"/api/tasks/{task}/estimate", json={"estimate_minutes": 90}).status_code, 200)
        self.assertEqual(self.client.post(f"/api/tasks/{task}/estimate", json={"estimate_minutes": 5}).status_code, 422)
        with patch("app.productivity_api.busy_in_google", return_value=[]):
            plan = self.client.get("/api/planning?days=3").json()
        self.assertEqual(plan["plan"][0]["estimate_minutes"], 90)


# --------------------------------------------------------------------------- 3. pesquisa nos e-mails

def gmail_with(messages):
    service = MagicMock()
    service.users.return_value.messages.return_value.list.return_value.execute.return_value = {
        "messages": [{"id": message["id"]} for message in messages]}
    by_id = {message["id"]: message for message in messages}
    service.users.return_value.messages.return_value.get.side_effect = lambda userId, id, format: MagicMock(
        execute=MagicMock(return_value=by_id[id]))
    return service


def gmail_message(message_id, subject, sender, day, body, labels=()):
    stamp = int(datetime.combine(day, time(10, 0), TZ).timestamp() * 1000)
    return {"id": message_id, "threadId": "th-" + message_id, "internalDate": str(stamp), "labelIds": list(labels),
            "payload": {"headers": [{"name": "Subject", "value": subject}, {"name": "From", "value": sender}]}, "body": body}


class EmailSearchTests(FrozenClock):
    def run_search(self, messages, answer, question="Qual foi o último valor negociado com o cliente Atlas?"):
        service = gmail_with(messages)
        with patch("app.features.productivity.generate_structured_response", return_value=answer) as model:
            result = productivity.search_emails(question, [(OWNER, service)], lambda gmail, message: message["body"])
        return result, model, service

    def test_query_uses_names_and_relevant_words(self):
        self.assertEqual(productivity.gmail_queries("Qual foi o último valor negociado com o cliente Atlas?")[0], "Atlas")
        proper, other = productivity.search_terms("O que a Carla disse sobre o prazo do contrato?")
        self.assertEqual((proper, other), (["Carla"], ["prazo", "contrato"]))

    def test_answer_comes_only_with_sources_from_the_fetched_messages(self):
        messages = [gmail_message("a1", "Proposta Atlas", "Carlos <carlos@atlas.test>", date(2031, 5, 2), "Fechamos em R$ 48.000."),
                    gmail_message("a2", "Re: Proposta Atlas", "Carlos <carlos@atlas.test>", date(2031, 5, 9), "Ajustamos para R$ 45.500.")]
        result, model, service = self.run_search(messages, {
            "found": True, "answer": "O último valor foi R$ 45.500, em 09/05/2031.", "source_ids": ["a2", "inventado"]})
        self.assertTrue(result["found"])
        self.assertEqual([item["id"] for item in result["sources"]], ["a2"])
        self.assertIn("authuser=ana%40empresa.test", result["sources"][0]["gmail_url"])
        prompt = model.call_args.args[0]
        self.assertIn("SOMENTE", prompt)
        self.assertLess(prompt.index('"a2"'), prompt.index('"a1"'))
        service.users.return_value.messages.return_value.list.assert_called_with(userId="me", q="Atlas", maxResults=8)

    def test_answer_without_valid_source_is_not_presented_as_found(self):
        messages = [gmail_message("a1", "Proposta Atlas", "Carlos <carlos@atlas.test>", date(2031, 5, 2), "Texto.")]
        result, _, _ = self.run_search(messages, {"found": True, "answer": "R$ 99.000", "source_ids": ["x"]})
        self.assertFalse(result["found"])
        self.assertTrue(result["answer"].startswith("Encontrei e-mails relacionados, mas nenhum responde com segurança"))
        self.assertNotIn("99.000", result["answer"])

    def test_nothing_found_and_spam_is_ignored(self):
        spam = [gmail_message("s1", "Atlas promoção", "x@spam.test", date(2031, 5, 2), "Compre", labels=["SPAM"])]
        result, model, _ = self.run_search(spam, {"found": False, "answer": "", "source_ids": []})
        self.assertFalse(result["found"])
        model.assert_not_called()
        with self.assertRaises(LookupError):
            productivity.search_emails("valor da Atlas", [], lambda gmail, message: "")

    def test_api_maps_errors(self):
        with patch("app.productivity_api.gmail_services", return_value=[]):
            self.assertEqual(self.client.post("/api/search/emails", json={"question": "valor da Atlas"}).status_code, 400)
        self.assertEqual(self.client.post("/api/search/emails", json={"question": "a"}).status_code, 422)


# --------------------------------------------------------------------------- 6. varredura incremental

class IncrementalScanTests(TempDatabase):
    def setUp(self):
        super().setUp()
        with connect() as db:
            db.execute("INSERT INTO integrations(name,credentials_json,account_email,account_name,connection_id) VALUES (?,?,?,?,?)",
                       (f"google:{OWNER}", json.dumps({"token": "t", "scopes": SCOPES}), OWNER, OWNER, "c"))
        self.windows = []

    def scan(self, moment, fail=False, **kwargs):
        def load(gmail, since, until, attachment_index=None, since_at=None):
            if fail:
                raise OSError("rede")
            self.windows.append(since_at)
            return {}

        lookup = MagicMock()
        lookup.return_value.matching.return_value = False
        with patch("app.google_integration.google_credentials", return_value=MagicMock()), \
                patch("app.google_integration.build", return_value=MagicMock()), \
                patch("app.google_integration.load_threads", side_effect=load), \
                patch("app.google_integration.CalendarLookup", lookup), \
                patch("app.google_integration.datetime", wraps=datetime) as clock:
            clock.now.side_effect = lambda tz=None: moment.astimezone(tz) if tz else moment
            return sync_google(**kwargs)

    def test_first_incremental_scan_covers_24_hours_then_only_what_is_new(self):
        first = datetime(2031, 5, 12, 8, 0, tzinfo=TZ)
        self.scan(first, incremental=True)
        self.assertEqual(self.windows[-1], first - timedelta(hours=24))
        second = first + timedelta(minutes=30)
        result = self.scan(second, incremental=True)
        self.assertEqual(self.windows[-1], first - timedelta(minutes=10))
        self.assertEqual(result["account_ranges"][0]["since"], (first - timedelta(minutes=10)).isoformat())

    def test_failed_scan_does_not_advance_the_cursor(self):
        first = datetime(2031, 5, 12, 8, 0, tzinfo=TZ)
        self.scan(first, incremental=True)
        with self.assertRaises(OSError):
            self.scan(first + timedelta(hours=1), fail=True, incremental=True)
        self.scan(first + timedelta(hours=2), incremental=True)
        self.assertEqual(self.windows[-1], first - timedelta(minutes=10))

    def test_old_period_scan_does_not_move_the_cursor(self):
        moment = datetime(2031, 5, 12, 8, 0, tzinfo=TZ)
        self.scan(moment, email_since=date(2031, 4, 1), email_until=date(2031, 4, 10))
        self.scan(moment + timedelta(hours=1), incremental=True)
        self.assertEqual(self.windows[-1], moment + timedelta(hours=1) - timedelta(hours=24))

    def test_api_incremental_mode(self):
        result = {"emails": 0, "threads": 0, "email_threads_with_events": 0, "pending_items": 0, "skipped": {},
                  "accounts_scanned": 1, "account_errors": [], "account_ranges": [{"account_email": OWNER, "since": "2031-05-11T08:00:00-03:00"}]}
        with patch("app.main.sync_google", return_value=result) as sync:
            response = self.client.post("/api/integrations/google/sync", json={"incremental": True})
        self.assertEqual(sync.call_args.kwargs, {"incremental": True})
        self.assertEqual(response.json()["result"]["range"]["since"], "2031-05-11T08:00:00-03:00")
        self.assertTrue(response.json()["result"]["range"]["incremental"])


# --------------------------------------------------------------------------- 10 e intenções do chat

class ChatProductivityTests(ChatScenarioBase):
    def setUp(self):
        super().setUp()
        clock = patch("app.features.productivity._now", return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def add_followup(self):
        with connect() as db:
            productivity.store_delegations(db, "t1", thread(REQUEST), [{
                "title": "Enviar os indicadores", "assignee_name": "Bruno Lima", "assignee_email": "bruno@cliente.test",
                "requested_message_id": "m1", "due_date": "2031-05-08", "status": "open"}], OWNER)

    def test_queue_is_offered_while_the_first_request_is_completed(self):
        first = self.say("marque reunião de orçamento dia 14 às 10h por 1h e me lembre de pagar o boleto amanhã às 9h", {
            **parsed("create_meeting", title="Orçamento", date=DAY.isoformat(), time="10:00", duration_minutes=60),
            "other_requests": ["me lembre de pagar o boleto amanhã às 9h"]})
        self.assertEqual(first["queued_requests"], ["me lembre de pagar o boleto amanhã às 9h"])
        self.assertIn("Também identifiquei outro pedido", first["reply"])
        added = self.say("sim", parsed("confirm"))
        self.assertEqual(added["action"], "record_added")
        self.assertEqual(added["queued_requests"], ["me lembre de pagar o boleto amanhã às 9h"])
        self.assertIn("Ainda falta", added["reply"])

    def test_affirmation_after_finishing_runs_the_queued_request(self):
        self.say("crie a tarefa de revisar o contrato até sexta e me lembre de ligar para o contador às 10h", {
            **parsed("create_deadline", title="Revisar o contrato", date=(DAY + timedelta(days=2)).isoformat()),
            "other_requests": ["me lembre de ligar para o contador às 10h"]})
        added = self.say("pode registrar", parsed("confirm"))
        self.assertEqual(added["action"], "record_added")
        self.assertIn("Ainda falta: “me lembre de ligar para o contador às 10h”", added["reply"])
        calls = [parsed("confirm"), parsed("create_reminder", title="Ligar para o contador", time="10:00")]
        with patch("app.features.chat_engine.interpret", side_effect=calls):
            body = self.client.post("/api/chat", json={"message": "sim", "session_id": self.session}).json()
        self.assertEqual(body["action"], "reminder_created")
        self.assertTrue(body["reply"].startswith("Seguindo com o próximo pedido: “me lembre de ligar para o contador às 10h”"))
        self.assertNotIn("queued_requests", body)

    def test_numbered_list_is_split_into_requests(self):
        message = "1. me lembre de pagar o boleto às 9h\n2. o que tenho amanhã?\n3. prepare uma cobrança para o Bruno"
        body = self.say(message, parsed("create_reminder", title="Pagar o boleto", time="09:00"))
        self.assertEqual(self.interpret.call_args.args[0], "me lembre de pagar o boleto às 9h")
        self.assertEqual(body["queued_requests"], ["o que tenho amanhã?", "prepare uma cobrança para o Bruno"])

    def test_tapping_a_queued_request_removes_it_from_the_queue(self):
        self.say("1. me lembre de pagar o boleto às 9h\n2. o que tenho amanhã?",
                 parsed("create_reminder", title="Pagar o boleto", time="09:00"))
        body = self.say("o que tenho amanhã?", parsed("query_agenda", range_start=DAY.isoformat(), range_end=DAY.isoformat()))
        self.assertNotIn("queued_requests", body)

    def test_followups_and_draft_through_the_chat(self):
        self.add_followup()
        listed = self.say("o que estou aguardando?", parsed("query_followups"))
        self.assertEqual(listed["action"], "followups")
        self.assertIn("Enviar os indicadores — Bruno Lima, sem resposta, há 7 dias · prazo vencido", listed["reply"])
        with patch("app.features.productivity.generate_natural_response", side_effect=RuntimeError("x")):
            draft = self.say("prepare uma cobrança para o Bruno", parsed("prepare_followup", person="Bruno"))
        self.assertEqual(draft["action"], "followup_draft")
        self.assertIn("Nada foi enviado", draft["reply"])
        none = self.say("o que a Carla me deve?", parsed("query_followups", person="Carla"))
        self.assertIn("Não há pedidos de Carla", none["reply"])

    def test_search_through_the_chat_lists_sources(self):
        result = {"found": True, "answer": "O último valor foi R$ 45.500.", "uncertainty": "", "queries": ["Atlas"],
                  "sources": [{"id": "a2", "subject": "Re: Proposta Atlas", "sender": "Carlos <carlos@atlas.test>",
                               "received_at": "2031-05-09T10:00:00-03:00", "account": OWNER, "gmail_url": "https://mail.google.com/x"}]}
        with patch("app.features.productivity.search_emails", return_value=result), \
                patch("app.productivity_api.gmail_services", return_value=[]):
            body = self.say("qual foi o último valor negociado com a Atlas?",
                            parsed("search_emails", query="último valor negociado com a Atlas"))
        self.assertEqual(body["action"], "email_answer")
        self.assertIn("Fontes: “Re: Proposta Atlas” (Carlos, 09/05/2031)", body["reply"])

    def test_briefing_plan_reminder_and_snooze_through_the_chat(self):
        meeting = self.add_event("Apresentação Atlas", at(14), at(15), status="pending")
        self.say("o que tenho dia 14?", parsed("query_agenda", range_start=DAY.isoformat(), range_end=DAY.isoformat()))
        with patch("app.features.productivity.generate_natural_response", return_value="- Levar a proposta"):
            briefing = self.say("me prepare para essa reunião", parsed("meeting_briefing", selector="first"))
        self.assertEqual((briefing["action"], briefing["event_id"]), ("briefing", meeting))
        self.assertIn("- Levar a proposta", briefing["reply"])

        self.add_task("Revisar contrato", at(18, day=DAY))
        plan = self.say("organize minhas tarefas", parsed("plan_tasks"))
        self.assertEqual(plan["action"], "plan")
        self.assertIn("Nada foi reservado", plan["reply"])

        ask = self.say("me lembre toda segunda de enviar o relatório", parsed("create_reminder", title="Enviar o relatório",
                                                                              recurrence="weekly", weekday=0))
        self.assertIn("Em que horário", ask["reply"])
        created = self.say("às 9h", parsed("provide_details", time="09:00"))
        self.assertEqual(created["action"], "reminder_created")
        self.assertIn("(toda segunda)", created["reply"])

        snoozed = self.say("adie essa para amanhã às 9h", parsed("snooze_item", selector="active",
                                                                 snooze_until="2031-05-13T09:00"))
        self.assertEqual(snoozed["action"], "snoozed")
        with connect() as db:
            row = db.execute("SELECT snoozed_until, starts_at FROM events WHERE id=?", (meeting,)).fetchone()
        self.assertEqual((row["snoozed_until"][:16], row["starts_at"]), ("2031-05-13T09:00", at(14).isoformat()))
