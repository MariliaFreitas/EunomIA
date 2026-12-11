"""Leitura dos anexos dos e-mails: o que o modelo efetivamente recebe de cada formato.

Gmail e Gemini são simulados; verifica-se a extração e a seleção feitas pela EunomIA.
"""

import base64
import io
import zipfile
from datetime import date
from unittest.mock import MagicMock

from app import attachments
from tests.test_reliability import TempDatabase

def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode()


def xlsx(rows, dates=()):
    """Planilha mínima com strings compartilhadas e células de data com estilo de data."""
    strings = []
    sheet_rows = []
    for r_index, row in enumerate(rows, 1):
        cells = []
        for c_index, value in enumerate(row):
            ref = f"{'ABCDEFGH'[c_index]}{r_index}"
            if isinstance(value, str):
                strings.append(value)
                cells.append(f'<c r="{ref}" t="s"><v>{len(strings) - 1}</v></c>')
            else:
                style = ' s="1"' if (r_index, c_index) in dates else ""
                cells.append(f'<c r="{ref}"{style}><v>{value}</v></c>')
        sheet_rows.append(f'<row r="{r_index}">{"".join(cells)}</row>')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("xl/sharedStrings.xml", '<sst>' + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>")
        archive.writestr("xl/worksheets/sheet1.xml", f'<worksheet><sheetData>{"".join(sheet_rows)}</sheetData></worksheet>')
        archive.writestr("xl/styles.xml", '<styleSheet><cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>')
    return buffer.getvalue()


class AttachmentReadingTests(TempDatabase):
    def test_spreadsheet_keeps_rows_and_converts_date_serials(self):
        data = xlsx([["Entrega", "Prazo", "Responsável"], ["Relatório trimestral", 47258, "Bruno"]], dates={(2, 1)})
        text = attachments.office_text(data, attachments.XLSX)
        self.assertIn("Relatório trimestral\t2029-05-20\tBruno", text)
        self.assertIn("Entrega\tPrazo\tResponsável", text)
        self.assertNotIn("47258", text)

    def test_presentation_text_is_read(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("ppt/slides/slide1.xml", "<p:sld><a:p><a:r><a:t>Kickoff dia 14/05 às 10h</a:t></a:r></a:p></p:sld>")
        pptx = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        self.assertTrue(attachments.supported("pauta.pptx", "application/octet-stream"))
        self.assertIn("Kickoff dia 14/05 às 10h", attachments.office_text(buffer.getvalue(), pptx))

    def test_embedded_logos_do_not_use_the_attachment_budget(self):
        pdf = b"%PDF-1.4 reuniao 14/05"
        message = {"id": "m1", "attachments": (
            [{"filename": f"logo{i}.png", "mime_type": "image/png", "size": 3000, "inline": True} for i in range(3)]
            + [{"filename": "pauta.pdf", "mime_type": "application/pdf", "size": len(pdf)}])}
        index = {("m1", f"logo{i}.png"): {"data": b64(b"png")} for i in range(3)}
        index[("m1", "pauta.pdf")] = {"data": b64(pdf)}
        parts, report = attachments.prepare_parts(MagicMock(), [message], index)
        statuses = {entry["filename"]: entry["status"] for entry in report}
        self.assertEqual(statuses["pauta.pdf"], "analyzed")
        self.assertEqual({statuses[f"logo{i}.png"] for i in range(3)}, {"embedded_image"})
        self.assertEqual(sum("inline_data" in part for part in parts), 1)

    def test_documents_are_read_before_images_when_over_the_limit(self):
        message = {"id": "m1", "attachments": [
            {"filename": f"foto{i}.jpg", "mime_type": "image/jpeg", "size": 50000} for i in range(3)
        ] + [{"filename": "contrato.docx", "mime_type": attachments.DOCX, "size": 900}]}
        docx = io.BytesIO()
        with zipfile.ZipFile(docx, "w") as archive:
            archive.writestr("word/document.xml", "<w:document><w:p><w:t>Assinatura até 20/05</w:t></w:p></w:document>")
        index = {("m1", f"foto{i}.jpg"): {"data": b64(b"\xff\xd8\xff\xe0 foto")} for i in range(3)}
        index[("m1", "contrato.docx")] = {"data": b64(docx.getvalue())}
        _, report = attachments.prepare_parts(MagicMock(), [message], index)
        statuses = {entry["filename"]: entry["status"] for entry in report}
        self.assertEqual(statuses["contrato.docx"], "analyzed")
        self.assertEqual(sorted(statuses.values()).count("skipped_limit"), 1)

    def test_inline_flag_comes_from_content_id(self):
        from app.mail_scan import message_attachments
        payload = {"parts": [
            {"filename": "logo.png", "mimeType": "image/png", "headers": [{"name": "Content-ID", "value": "<logo@x>"}],
             "body": {"attachmentId": "a1", "size": 2000}},
            {"filename": "pauta.pdf", "mimeType": "application/pdf",
             "headers": [{"name": "Content-Disposition", "value": "attachment; filename=pauta.pdf"}],
             "body": {"attachmentId": "a2", "size": 9000}},
        ]}
        found = {item["filename"]: item.get("inline", False) for item in message_attachments(payload)}
        self.assertEqual(found, {"logo.png": True, "pauta.pdf": False})

    def test_same_name_attachments_are_read_separately(self):
        from app.mail_scan import load_threads
        part = lambda attachment_id: {"filename": "documento.pdf", "mimeType": "application/pdf",
                                      "headers": [], "body": {"attachmentId": attachment_id, "size": 100}}
        gmail = MagicMock()
        gmail.users.return_value.messages.return_value.list.return_value.execute.return_value = {
            "messages": [{"id": "m1", "threadId": "t1"}]}
        gmail.users.return_value.threads.return_value.get.return_value.execute.return_value = {"messages": [{
            "id": "m1", "threadId": "t1", "internalDate": "1905000000000", "snippet": "",
            "payload": {"headers": [{"name": "Subject", "value": "Documentos"}], "parts": [part("a1"), part("a2")]}}]}
        index = {}
        threads = load_threads(gmail, date(2030, 5, 1), date(2030, 5, 30), attachment_index=index)
        names = [item["filename"] for item in threads["t1"][0]["attachments"]]
        self.assertEqual(names, ["documento.pdf", "documento (2).pdf"])
        self.assertEqual({index[("m1", name)]["attachment_id"] for name in names}, {"a1", "a2"})
