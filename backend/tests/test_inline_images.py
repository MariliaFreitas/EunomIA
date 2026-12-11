"""Imagens embutidas no corpo do e-mail: o que é tratado como decorativo, o que é lido e o que fica disponível
para análise a pedido do usuário.

As imagens são geradas no teste (PNG, GIF, JPEG e WebP válidos no cabeçalho). Gmail e Gemini são simulados: o que
se verifica é a seleção feita pela EunomIA e o status mostrado ao usuário, não a interpretação do modelo.
"""

import base64
import json
import os
import struct
import zlib
from datetime import date
from unittest.mock import MagicMock, patch

from app import attachments
from app.db import connect
from app.google_integration import SCOPES, sync_google
from tests.test_reliability import TempDatabase


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode()


def png(width: int, height: int, noise: int = 0) -> bytes:
    """PNG válido de cor única; noise acrescenta bytes aleatórios num bloco auxiliar para controlar o tamanho."""
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\xff\xff\xff" * width for _ in range(height))
    extra = chunk(b"tEXt", b"pad\x00" + os.urandom(noise)) if noise else b""
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + extra + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def jpeg(width: int, height: int, padding: int) -> bytes:
    """Cabeçalho JPEG com SOF0 (dimensões) seguido de dados de preenchimento, como uma foto de celular."""
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 17, 8, height, width, 3) + b"\x01\x11\x00\x02\x11\x01\x03\x11\x01"
    return b"\xff\xd8" + b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + sof \
        + os.urandom(padding) + b"\xff\xd9"


def message(*items, message_id="m1"):
    return {"id": message_id, "attachments": [
        {"filename": name, "mime_type": mime, "size": len(data), **({"inline": True} if inline else {})}
        for name, mime, data, inline in items]}


def run(*messages_with_data, requested=None, limit=None):
    ordered, index = [], {}
    for msg, files in messages_with_data:
        ordered.append(msg)
        for name, data in files.items():
            index[(msg["id"], name)] = {"data": b64(data)}
    env = {"EUNOMIA_ATTACHMENT_MAX_PER_THREAD": str(limit)} if limit else {}
    with patch.dict(os.environ, env):
        parts, report = attachments.prepare_parts(MagicMock(), ordered, index, requested=requested)
    sent = [part["text"].split('"')[1] for part in parts if "text" in part and part["text"].startswith("[Anexo")]
    return {entry["filename"]: entry["status"] for entry in report}, sent


def case(name, mime, data, inline=True):
    return (name, mime, data, inline)


PDF = b"%PDF-1.4 Entrega do relatorio ate 20/05"


class InlineImageScenarios(TempDatabase):
    def test_signature_logo_is_decorative(self):
        logo = png(180, 60)
        statuses, sent = run((message(case("logo-empresa.png", "image/png", logo)), {"logo-empresa.png": logo}))
        self.assertEqual(statuses, {"logo-empresa.png": "embedded_image"})
        self.assertEqual(sent, [])

    def test_decorative_icon_without_name_hint(self):
        icon = png(32, 32)
        statuses, sent = run((message(case("image002.png", "image/png", icon)), {"image002.png": icon}))
        self.assertEqual(statuses, {"image002.png": "embedded_image"})
        self.assertEqual(sent, [])

    def test_screenshot_with_deadline_is_read(self):
        shot = png(1280, 720)
        statuses, sent = run((message(case("image001.png", "image/png", shot)), {"image001.png": shot}))
        self.assertEqual(statuses, {"image001.png": "analyzed"})
        self.assertEqual(sent, ["image001.png"])

    def test_schedule_pasted_as_image_is_read(self):
        schedule = png(1000, 420)
        statuses, _ = run((message(case("cronograma.png", "image/png", schedule)), {"cronograma.png": schedule}))
        self.assertEqual(statuses["cronograma.png"], "analyzed")

    def test_photo_of_a_document_is_read(self):
        photo = jpeg(3000, 4000, 60_000)
        self.assertEqual(attachments.image_size(photo), (3000, 4000))
        statuses, _ = run((message(case("IMG_2031.jpg", "image/jpeg", photo)), {"IMG_2031.jpg": photo}))
        self.assertEqual(statuses["IMG_2031.jpg"], "analyzed")

    def test_regular_image_attachment_is_always_read(self):
        small = png(40, 40)
        statuses, _ = run((message(case("logo.png", "image/png", small, inline=False)), {"logo.png": small}))
        self.assertEqual(statuses["logo.png"], "analyzed")

    def test_small_embedded_image_with_information_is_not_discarded(self):
        crop = png(360, 48, noise=6_000)
        self.assertEqual(attachments.inline_role("image003.png", crop), "uncertain")
        statuses, sent = run((message(case("image003.png", "image/png", crop)), {"image003.png": crop}))
        self.assertEqual(statuses["image003.png"], "analyzed")
        self.assertEqual(sent, ["image003.png"])

    def test_uncertain_image_over_the_limit_can_be_requested(self):
        crop = png(360, 48, noise=6_000)
        files = {f"doc{i}.pdf": PDF for i in range(3)} | {"image003.png": crop}
        msg = message(*[case(f"doc{i}.pdf", "application/pdf", PDF, inline=False) for i in range(3)],
                      case("image003.png", "image/png", crop))
        statuses, _ = run((msg, files))
        self.assertEqual(statuses["image003.png"], "skipped_limit")
        statuses, sent = run((msg, files), requested={("m1", "image003.png")})
        self.assertEqual(statuses["image003.png"], "analyzed")
        self.assertEqual(sent[0], "image003.png")
        self.assertEqual(len(sent), 4)

    def test_signature_and_important_document_together(self):
        logo = png(150, 50)
        msg = message(case("image001.png", "image/png", logo), case("contrato.pdf", "application/pdf", PDF, inline=False))
        statuses, sent = run((msg, {"image001.png": logo, "contrato.pdf": PDF}))
        self.assertEqual(statuses, {"image001.png": "embedded_image", "contrato.pdf": "analyzed"})
        self.assertEqual(sent, ["contrato.pdf"])

    def test_documents_and_content_images_come_before_uncertain_ones(self):
        crop = png(360, 48, noise=6_000)
        shot = png(1280, 720)
        msg = message(case("image003.png", "image/png", crop), case("image001.png", "image/png", shot),
                      case("ata.pdf", "application/pdf", PDF, inline=False))
        statuses, sent = run((msg, {"image003.png": crop, "image001.png": shot, "ata.pdf": PDF}), limit=2)
        self.assertEqual(sent, ["ata.pdf", "image001.png"])
        self.assertEqual(statuses["image003.png"], "skipped_limit")

    def test_requested_decorative_image_is_read(self):
        logo = png(180, 60)
        statuses, sent = run((message(case("logo-empresa.png", "image/png", logo)), {"logo-empresa.png": logo}),
                             requested={("m1", "logo-empresa.png")})
        self.assertEqual(statuses["logo-empresa.png"], "analyzed")
        self.assertEqual(sent, ["logo-empresa.png"])

    def test_ignored_image_is_never_reported_as_analyzed(self):
        icon = png(24, 24)
        unreadable = b"not an image"
        msg = message(case("icon.png", "image/png", icon), case("image009.png", "image/png", unreadable))
        statuses, sent = run((msg, {"icon.png": icon}))
        self.assertEqual(statuses, {"icon.png": "embedded_image", "image009.png": "unreadable"})
        self.assertEqual(sent, [])

    def test_image_size_is_read_from_common_headers(self):
        self.assertEqual(attachments.image_size(png(640, 480)), (640, 480))
        gif = b"GIF89a" + struct.pack("<HH", 120, 30) + b"\x00" * 10
        self.assertEqual(attachments.image_size(gif), (120, 30))
        webp = b"RIFF" + b"\x00" * 4 + b"WEBPVP8X" + b"\x00" * 8 + (799).to_bytes(3, "little") + (599).to_bytes(3, "little")
        self.assertEqual(attachments.image_size(webp), (800, 600))
        self.assertIsNone(attachments.image_size(b"not an image"))


class AttachmentStatusPersistence(TempDatabase):
    def setUp(self):
        super().setUp()
        with connect() as db:
            db.execute("INSERT INTO integrations(name,credentials_json,account_email,account_name,connection_id) VALUES (?,?,?,?,?)",
                       ("google:a@exemplo.test", json.dumps({"token": "t", "scopes": SCOPES}), "a@exemplo.test", "A", "conn-a"))
        self.logo = png(180, 60)
        self.extractions = 0

    def scan(self):
        thread = {"t1": [{"id": "m1", "thread_id": "t1", "subject": "Pauta", "sender": "x@exemplo.test",
                          "received_at": "2031-05-10T10:00:00-03:00", "snippet": "", "body": "Segue a pauta.",
                          "attachments": [{"filename": "pauta.pdf", "mime_type": "application/pdf", "size": len(PDF)},
                                          {"filename": "logo-empresa.png", "mime_type": "image/png",
                                           "size": len(self.logo), "inline": True}]}]}

        def load(gmail, since, until, attachment_index=None, since_at=None):
            attachment_index[("m1", "pauta.pdf")] = {"data": b64(PDF)}
            attachment_index[("m1", "logo-empresa.png")] = {"data": b64(self.logo)}
            return json.loads(json.dumps(thread))

        def extract(*args, **kwargs):
            self.extractions += 1
            return {"records": []}

        credentials = MagicMock()
        lookup = MagicMock()
        lookup.return_value.matching.return_value = False
        with patch("app.google_integration.google_credentials", return_value=credentials), \
                patch("app.google_integration.build", return_value=MagicMock()), \
                patch("app.google_integration.load_threads", side_effect=load), \
                patch("app.google_integration.generate_structured_response", side_effect=extract), \
                patch("app.google_integration.CalendarLookup", lookup):
            return sync_google(date(2031, 5, 10), date(2031, 5, 10), "a@exemplo.test")

    def statuses(self):
        with connect() as db:
            row = db.execute("SELECT provider_id, attachments_json FROM emails WHERE mailbox='a@exemplo.test'").fetchone()
        return row["provider_id"], {item["filename"]: item.get("analysis") for item in json.loads(row["attachments_json"])}

    def test_statuses_survive_a_rescan_without_changes(self):
        self.scan()
        _, first = self.statuses()
        self.assertEqual(first, {"pauta.pdf": "analyzed", "logo-empresa.png": "embedded_image"})
        self.scan()
        self.assertEqual(self.extractions, 1)
        self.assertEqual(self.statuses()[1], first)

    def test_request_reprocesses_only_the_affected_thread(self):
        self.scan()
        message_id, _ = self.statuses()

        def rescan(day, until, account):
            self.assertEqual((day, until, account), (date(2031, 5, 10), date(2031, 5, 10), "a@exemplo.test"))
            return self.scan()

        with patch("app.main.sync_google", side_effect=rescan):
            response = self.client.post("/api/attachments/analyze", json={"message_id": message_id, "filename": "logo-empresa.png"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["analysis"], "analyzed")
        self.assertEqual(self.extractions, 2)
        self.scan()
        self.assertEqual(self.extractions, 2)

    def test_request_for_unknown_attachment_is_refused(self):
        self.scan()
        message_id, _ = self.statuses()
        response = self.client.post("/api/attachments/analyze", json={"message_id": message_id, "filename": "outro.png"})
        self.assertEqual(response.status_code, 404)
        response = self.client.post("/api/attachments/analyze", json={"message_id": "x", "filename": "logo-empresa.png"})
        self.assertEqual(response.status_code, 404)

    def test_origin_exposes_the_message_for_on_demand_analysis(self):
        self.scan()
        message_id, _ = self.statuses()
        with connect() as db:
            thread = db.execute("SELECT conversation_id FROM emails WHERE provider_id=?", (message_id,)).fetchone()[0]
            db.execute("""INSERT INTO tasks(id,user_id,title,description,status,source,source_ref)
                          VALUES ('11111111-1111-4111-8111-111111111111','demo','Revisar pauta','','pending','email',?)""",
                       ("email-deadline:" + thread,))
        origin = self.client.get("/api/tasks/11111111-1111-4111-8111-111111111111/origin")
        self.assertEqual(origin.status_code, 200, origin.text)
        logo = next(item for item in origin.json()["attachments"] if item["filename"] == "logo-empresa.png")
        self.assertEqual((logo["message_id"], logo["analysis"]), (message_id, "embedded_image"))
