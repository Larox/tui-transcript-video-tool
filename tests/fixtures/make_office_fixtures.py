"""Generate the committed Office fixtures. Re-run only if fixtures need changing:

    uv run --with python-pptx --with python-docx --with openpyxl \
        python tests/fixtures/make_office_fixtures.py
"""

from pathlib import Path

HERE = Path(__file__).parent


def make_pptx() -> None:
    from pptx import Presentation

    prs = Presentation()
    layout = prs.slide_layouts[1]  # title + content
    s1 = prs.slides.add_slide(layout)
    s1.shapes.title.text = "Neural networks"
    s1.placeholders[1].text = "Perceptrons and activation functions."
    s2 = prs.slides.add_slide(layout)
    s2.shapes.title.text = "Backpropagation"
    s2.placeholders[1].text = "Chain rule applied to the loss."
    prs.save(HERE / "slides.pptx")


def make_docx() -> None:
    from docx import Document

    doc = Document()
    doc.add_heading("Regularización", level=1)
    doc.add_paragraph("L1 and L2 penalties shrink the weights.")
    doc.add_heading("Dropout", level=1)
    doc.add_paragraph("Randomly zeroing activations during training.")
    doc.save(HERE / "report.docx")


def make_xlsx() -> None:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Notas"
    ws.append(["Alumno", "Nota"])
    ws.append(["Ada", 95])
    ws.append(["Alan", 88])
    wb.save(HERE / "grades.xlsx")


if __name__ == "__main__":
    make_pptx()
    make_docx()
    make_xlsx()
    print("fixtures written to", HERE)
