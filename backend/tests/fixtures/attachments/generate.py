"""Gera os arquivos sintéticos usados em test_attachment_formats.py.

Os arquivos são produzidos por ferramentas reais (reportlab, python-docx, openpyxl, python-pptx, Pillow e
LibreOffice), para que o teste leia o formato como ele chega de fato num e-mail. Nenhum dado é real.
Os arquivos gerados ficam versionados; este script só precisa rodar de novo se um caso mudar.

Uso: python3 backend/tests/fixtures/attachments/generate.py   (requer as bibliotecas acima e o LibreOffice)
"""

import datetime as dt
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def pdf():
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    page = canvas.Canvas(str(HERE / "relatorio.pdf"), pagesize=A4)
    page.drawString(72, 760, "Relatorio trimestral - entrega ate 20/05/2031 (responsavel: Ana Souza)")
    page.save()


def docx():
    from docx import Document
    document = Document()
    document.add_heading("Pauta do kickoff", level=1)
    document.add_paragraph("Kickoff do projeto Atlas na quinta-feira, 15/05/2031, às 14h, sala 3.")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Item", "Responsável"
    table.cell(1, 0).text, table.cell(1, 1).text = "Cronograma", "Bruno"
    document.save(HERE / "pauta.docx")
    Document().save(HERE / "sem_texto.docx")


def xlsx():
    from openpyxl import Workbook
    from openpyxl.utils.datetime import CALENDAR_MAC_1904
    book = Workbook()
    sheet = book.active
    sheet.title = "Entregas"
    sheet.append(["Entrega", "Prazo", "Responsável"])
    sheet.append(["Relatório trimestral", dt.date(2031, 5, 20), "Ana"])
    sheet.append(["Revisão do contrato", dt.datetime(2031, 5, 22, 17, 30), "Bruno"])
    sheet["B2"].number_format = "dd/mm/yyyy"
    sheet["B3"].number_format = "dd/mm/yyyy hh:mm"
    other = book.create_sheet("Reuniões")
    other.append(["Reunião", "Data"])
    other.append(["Kickoff", dt.date(2031, 5, 15)])
    other["B2"].number_format = "d-mmm-yy"
    book.save(HERE / "cronograma.xlsx")

    mac = Workbook()
    mac.epoch = CALENDAR_MAC_1904
    mac.active.append(["Entrega", "Prazo"])
    mac.active.append(["Relatório anual", dt.date(2031, 6, 30)])
    mac.active["B2"].number_format = "dd/mm/yyyy"
    mac.save(HERE / "cronograma_1904.xlsx")


def pptx():
    from pptx import Presentation
    deck = Presentation()
    first = deck.slides.add_slide(deck.slide_layouts[1])
    first.shapes.title.text = "Projeto Atlas"
    first.placeholders[1].text = "Kickoff em 15/05/2031 às 14h"
    second = deck.slides.add_slide(deck.slide_layouts[1])
    second.shapes.title.text = "Próximos passos"
    second.placeholders[1].text = "Entrega do protótipo até 30/05/2031"
    # O modelo padrão do python-pptx traz um nome de autor; os arquivos de teste não carregam nomes de pessoas.
    deck.core_properties.author = ""
    deck.core_properties.last_modified_by = ""
    deck.save(HERE / "apresentacao.pptx")


def text_files():
    (HERE / "planilha.csv").write_text("Entrega;Prazo;Responsável\nRelatório trimestral;20/05/2031;Ana\n", encoding="utf-8")
    (HERE / "planilha_windows.csv").write_bytes("Entrega;Prazo;Responsável\nRevisão;22/05/2031;João\n".encode("cp1252"))
    (HERE / "notas.txt").write_text("Lembrete: enviar a proposta revisada até sexta, 16/05/2031.\n", encoding="utf-8")
    (HERE / "vazio.txt").write_bytes(b"")
    (HERE / "convite.ics").write_text(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:kickoff-atlas@exemplo.test\r\n"
        "DTSTART:20310515T170000Z\r\nDTEND:20310515T180000Z\r\nSUMMARY:Kickoff Atlas\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n",
        encoding="utf-8")


def images():
    from PIL import Image, ImageDraw
    shot = Image.new("RGB", (900, 300), "white")
    ImageDraw.Draw(shot).text((40, 130), "Prazo final: 20/05/2031", fill="black")
    shot.save(HERE / "captura.png")
    photo = Image.new("RGB", (1200, 1600), (235, 230, 220))
    ImageDraw.Draw(photo).text((100, 200), "Contrato - assinatura ate 25/05/2031", fill="black")
    photo.save(HERE / "foto_documento.jpg", quality=85)


def broken_files():
    (HERE / "corrompido.docx").write_bytes(b"PK\x03\x04" + b"\x00" * 40)
    original = (HERE / "cronograma.xlsx").read_bytes()
    (HERE / "corrompido.xlsx").write_bytes(original[: len(original) // 3])
    (HERE / "vazio.pdf").write_bytes(b"")
    (HERE / "imagem_com_extensao_pdf.pdf").write_bytes((HERE / "captura.png").read_bytes())
    with zipfile.ZipFile(HERE / "sem_planilha.xlsx", "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")


def legacy_and_other_formats():
    """Formatos não suportados, gerados pelo LibreOffice a partir dos arquivos acima."""
    soffice = shutil.which("soffice")
    if not soffice:
        raise SystemExit("LibreOffice (soffice) não encontrado")
    with tempfile.TemporaryDirectory() as out:
        for source, target in (("pauta.docx", "doc"), ("cronograma.xlsx", "xls"), ("pauta.docx", "odt"),
                               ("cronograma.xlsx", "ods")):
            subprocess.run([soffice, "--headless", "--convert-to", target, "--outdir", out, str(HERE / source)],
                           check=True, capture_output=True, timeout=120)
        for produced in Path(out).iterdir():
            shutil.copy(produced, HERE / produced.name)
        # Planilha regravada pelo LibreOffice: outro produtor de XLSX, com estilos e textos próprios.
        subprocess.run([soffice, "--headless", "--convert-to", "xlsx:Calc MS Excel 2007 XML", "--outdir", out,
                        str(HERE / "cronograma.ods")], check=True, capture_output=True, timeout=120)
        shutil.copy(Path(out) / "cronograma.xlsx", HERE / "cronograma_libreoffice.xlsx")
    with zipfile.ZipFile(HERE / "documentos.zip", "w") as archive:
        archive.write(HERE / "pauta.docx", "pauta.docx")


if __name__ == "__main__":
    pdf()
    docx()
    xlsx()
    pptx()
    text_files()
    images()
    broken_files()
    legacy_and_other_formats()
    print("\n".join(sorted(path.name for path in HERE.iterdir() if path.name != "generate.py")))
