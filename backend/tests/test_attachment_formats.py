"""Homologação da leitura de anexos por formato, com arquivos sintéticos gerados por ferramentas reais.

Os arquivos ficam em tests/fixtures/attachments (gerados por generate.py com reportlab, python-docx, openpyxl,
python-pptx, Pillow e LibreOffice). O que se verifica aqui é o que a EunomIA prepara e envia ao modelo e o status
mostrado ao usuário. Isso não comprova que o Gemini interpreta corretamente o conteúdo: essa parte está nos cenários
de anexos de evals/chat_cases.json, que exigem a chave do Gemini.
"""

import base64
import json
import os
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

from app import attachments
from app.db import connect
from app.google_integration import SCOPES, _attachment_note, sync_google
from tests.test_reliability import TempDatabase

FILES = Path(__file__).resolve().parent / "fixtures" / "attachments"
MIME = {
    "pdf": "application/pdf", "docx": attachments.DOCX, "xlsx": attachments.XLSX, "pptx": attachments.PPTX,
    "csv": "text/csv", "txt": "text/plain", "png": "image/png", "jpg": "image/jpeg", "ics": "application/ics",
    "doc": "application/msword", "xls": "application/vnd.ms-excel", "odt": "application/vnd.oasis.opendocument.text",
    "ods": "application/vnd.oasis.opendocument.spreadsheet", "zip": "application/zip",
}


def read(name: str, declared: str | None = None, data: bytes | None = None):
    """Prepara um único anexo como a varredura faria e devolve (status, conteúdo enviado ao modelo)."""
    data = (FILES / name).read_bytes() if data is None else data
    declared = declared or MIME[name.rsplit(".", 1)[1]]
    message = {"id": "m1", "attachments": [{"filename": name, "mime_type": declared, "size": len(data)}]}
    index = {("m1", name): {"data": base64.urlsafe_b64encode(data).decode()}}
    parts, report = attachments.prepare_parts(MagicMock(), [message], index)
    body = parts[1] if len(parts) > 1 else None
    return report[0]["status"], body


class SupportedFormats(TempDatabase):
    def test_pdf_is_sent_unchanged(self):
        status, body = read("relatorio.pdf")
        self.assertEqual(status, "analyzed")
        self.assertEqual(body["inline_data"]["mime_type"], "application/pdf")
        self.assertEqual(base64.b64decode(body["inline_data"]["data"]), (FILES / "relatorio.pdf").read_bytes())

    def test_docx_paragraphs_and_table(self):
        status, body = read("pauta.docx")
        self.assertEqual(status, "analyzed")
        self.assertIn("15/05/2031, às 14h", body["text"])
        self.assertIn("Cronograma", body["text"])
        self.assertIn("Bruno", body["text"])

    def test_docx_declared_as_generic_binary_uses_the_extension(self):
        status, body = read("pauta.docx", declared="application/octet-stream")
        self.assertEqual(status, "analyzed")
        self.assertIn("Kickoff do projeto Atlas", body["text"])

    def test_xlsx_from_openpyxl_keeps_rows_sheets_and_dates(self):
        status, body = read("cronograma.xlsx")
        self.assertEqual(status, "analyzed")
        text = body["text"]
        self.assertIn("[Aba Entregas]", text)
        self.assertIn("Relatório trimestral\t2031-05-20\tAna", text)
        self.assertIn("Revisão do contrato\t2031-05-22 17:30\tBruno", text)
        self.assertIn("[Aba Reuniões]", text)
        self.assertIn("Kickoff\t2031-05-15", text)

    def test_xlsx_saved_by_libreoffice(self):
        _, body = read("cronograma_libreoffice.xlsx")
        self.assertIn("Relatório trimestral\t2031-05-20\tAna", body["text"])
        self.assertIn("Kickoff\t2031-05-15", body["text"])

    def test_xlsx_with_1904_date_system(self):
        _, body = read("cronograma_1904.xlsx")
        self.assertIn("Relatório anual\t2031-06-30", body["text"])

    def test_pptx_text_by_slide(self):
        status, body = read("apresentacao.pptx")
        self.assertEqual(status, "analyzed")
        self.assertIn("[Slide 1]", body["text"])
        self.assertIn("Kickoff em 15/05/2031 às 14h", body["text"])
        self.assertIn("[Slide 2]", body["text"])
        self.assertIn("Entrega do protótipo até 30/05/2031", body["text"])

    def test_csv_in_utf8_and_windows_encoding(self):
        _, body = read("planilha.csv")
        self.assertIn("Relatório trimestral;20/05/2031;Ana", body["text"])
        _, body = read("planilha_windows.csv")
        self.assertIn("Revisão;22/05/2031;João", body["text"])

    def test_txt(self):
        status, body = read("notas.txt")
        self.assertEqual(status, "analyzed")
        self.assertIn("16/05/2031", body["text"])

    def test_png_and_jpg_are_sent_as_images(self):
        status, body = read("captura.png")
        self.assertEqual((status, body["inline_data"]["mime_type"]), ("analyzed", "image/png"))
        status, body = read("foto_documento.jpg")
        self.assertEqual((status, body["inline_data"]["mime_type"]), ("analyzed", "image/jpeg"))

    def test_ics_file_declared_as_attachment_is_read(self):
        status, body = read("convite.ics")
        self.assertEqual(status, "analyzed")
        self.assertIn("SUMMARY:Kickoff Atlas", body["text"])

    def test_ics_declared_as_generic_binary_is_read_not_assumed(self):
        status, body = read("convite.ics", declared="application/octet-stream")
        self.assertEqual(status, "analyzed")
        self.assertIn("SUMMARY:Kickoff Atlas", body["text"])

    def test_ics_part_already_in_the_message_body(self):
        status, body = read("convite.ics", declared="text/calendar; method=REQUEST")
        self.assertEqual(status, "analyzed")
        self.assertIsNone(body)
        from app.mail_scan import message_body
        raw = (FILES / "convite.ics").read_bytes()
        payload = {"parts": [{"mimeType": "text/calendar", "filename": "convite.ics",
                              "body": {"data": base64.urlsafe_b64encode(raw).decode()}}]}
        self.assertIn("SUMMARY:Kickoff Atlas", message_body(payload))


class InvalidFiles(TempDatabase):
    def test_empty_files_are_unreadable(self):
        self.assertEqual(read("vazio.txt")[0], "unreadable")
        self.assertEqual(read("vazio.pdf")[0], "unreadable")

    def test_document_without_text_is_unreadable(self):
        self.assertEqual(read("sem_texto.docx")[0], "unreadable")

    def test_corrupted_office_files_are_unreadable(self):
        self.assertEqual(read("corrompido.docx")[0], "unreadable")
        self.assertEqual(read("corrompido.xlsx")[0], "unreadable")
        self.assertEqual(read("sem_planilha.xlsx")[0], "unreadable")

    def test_image_saved_with_pdf_extension_is_sent_with_its_real_type(self):
        status, body = read("imagem_com_extensao_pdf.pdf")
        self.assertEqual((status, body["inline_data"]["mime_type"]), ("analyzed", "image/png"))

    def test_random_bytes_named_pdf_are_unreadable(self):
        self.assertEqual(read("falso.pdf", data=os.urandom(500))[0], "unreadable")

    def test_files_over_the_size_limit(self):
        with patch.dict(os.environ, {"EUNOMIA_ATTACHMENT_MAX_BYTES": "10000"}):
            self.assertEqual(read("pauta.docx")[0], "too_large")
            status, _ = read("pequeno.txt", data=b"x" * 20_000)
            self.assertEqual(status, "too_large")

    def test_size_checked_again_after_download(self):
        data = b"%PDF-1.4 " + b"0" * 20_000
        message = {"id": "m1", "attachments": [{"filename": "a.pdf", "mime_type": "application/pdf", "size": 100}]}
        index = {("m1", "a.pdf"): {"data": base64.urlsafe_b64encode(data).decode()}}
        with patch.dict(os.environ, {"EUNOMIA_ATTACHMENT_MAX_BYTES": "10000"}):
            _, report = attachments.prepare_parts(MagicMock(), [message], index)
        self.assertEqual(report[0]["status"], "too_large")

    def test_long_text_is_reported_as_partial(self):
        status, body = read("longo.txt", data=("linha com prazo 20/05\n" * 4000).encode())
        self.assertEqual(status, "analyzed_partial")
        self.assertEqual(len(body["text"]), attachments.MAX_TEXT_CHARS)


class UnsupportedFormats(TempDatabase):
    def test_legacy_and_open_formats_are_reported_as_unsupported(self):
        for name in ("pauta.doc", "cronograma.xls", "pauta.odt", "cronograma.ods", "documentos.zip"):
            with self.subTest(name=name):
                status, body = read(name)
                self.assertEqual(status, "unsupported")
                self.assertIsNone(body)

    def test_other_unsupported_extensions(self):
        for name, mime in (("slides.ppt", "application/vnd.ms-powerpoint"), ("animacao.gif", "image/gif"),
                           ("texto.rtf", "application/rtf"), ("mensagem.eml", "message/rfc822")):
            with self.subTest(name=name):
                self.assertEqual(read(name, declared=mime, data=b"conteudo")[0], "unsupported")


class BodyAndAttachmentDivergence(TempDatabase):
    def test_extraction_prompt_asks_to_report_divergence(self):
        prompts = []
        with connect() as db:
            db.execute("INSERT INTO integrations(name,credentials_json,account_email,account_name,connection_id) VALUES (?,?,?,?,?)",
                       ("google:a@exemplo.test", json.dumps({"token": "t", "scopes": SCOPES}), "a@exemplo.test", "A", "c"))
        csv = (FILES / "planilha.csv").read_bytes()
        thread = {"t1": [{"id": "m1", "thread_id": "t1", "subject": "Relatório", "sender": "b@exemplo.test",
                          "received_at": "2031-05-11T09:00:00-03:00", "snippet": "",
                          "body": "A entrega foi antecipada para 16/05.",
                          "attachments": [{"filename": "planilha.csv", "mime_type": "text/csv", "size": len(csv)}]}]}

        def load(gmail, since, until, attachment_index=None, since_at=None):
            attachment_index[("m1", "planilha.csv")] = {"data": base64.urlsafe_b64encode(csv).decode()}
            return thread

        def extract(prompt, schema, **kwargs):
            prompts.append((prompt, kwargs.get("attachments")))
            return {"records": [{"is_event": True, "record_type": "deadline", "title": "Entregar relatório trimestral",
                                 "date": "2031-05-16", "time": "", "attachment_conflict":
                                 "o corpo diz 16/05 e a planilha diz 20/05/2031.", "source_attachment": "",
                                 "origin_message_id": "m1", "timeline": []}]}

        lookup = MagicMock()
        lookup.return_value.matching.return_value = False
        with patch("app.google_integration.google_credentials", return_value=MagicMock()), \
                patch("app.google_integration.build", return_value=MagicMock()), \
                patch("app.google_integration.load_threads", side_effect=load), \
                patch("app.google_integration.generate_structured_response", side_effect=extract), \
                patch("app.google_integration.CalendarLookup", lookup):
            sync_google(date(2031, 5, 11), date(2031, 5, 11), "a@exemplo.test")
        prompt, sent = prompts[0]
        self.assertIn("attachment_conflict", prompt)
        self.assertIn("nao escolha em silencio", prompt)
        self.assertIn("Relatório trimestral;20/05/2031;Ana", sent[1]["text"])
        with connect() as db:
            notes = db.execute("SELECT inferred_fields FROM tasks").fetchone()[0]
        self.assertIn("divergem", notes)

    def test_divergence_note_text(self):
        notes = _attachment_note({"source_attachment": "cronograma.xlsx", "attachment_conflict": "o corpo diz 16/05."})
        self.assertEqual(notes[1], "O corpo do e-mail e o anexo divergem: o corpo diz 16/05. Confira antes de aprovar.")
        self.assertEqual(_attachment_note({}), [])

    def test_evaluation_runner_sends_case_attachments_to_the_model(self):
        from evals import run_chat_eval
        case = next(item for item in run_chat_eval.CASES["emails"] if item["id"] == "E07")
        sent = []

        def extract(prompt, schema, **kwargs):
            sent.append(kwargs.get("attachments"))
            return {"records": []}

        with patch("app.google_integration.generate_structured_response", side_effect=extract):
            problems = run_chat_eval.run_email(case)
        self.assertIn("Relatório trimestral;20/05/2031;Ana", sent[0][1]["text"])
        self.assertTrue(problems)
