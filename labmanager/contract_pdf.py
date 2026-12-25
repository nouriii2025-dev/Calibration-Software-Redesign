"""Builds the Contract Review (FRM/AAF/07) as a printable PDF."""
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from django.core.files.base import ContentFile
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table

from .models import JobDocument

DOC_NAME = "Contract Review"
LOGO = Path(__file__).parent / "static" / "img" / "accutech_company.png"


def build_pdf(review):
    data = review.data
    styles = getSampleStyleSheet()
    text = styles["BodyText"]

    def cell(value):
        return Paragraph(escape(str(value or "")), text)

    def first(key):
        return (data.get(key) or [""])[0]

    def table(rows, widths, header=True):
        style = [("GRID", (0, 0), (-1, -1), 0.5, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP")]
        if header:
            style.append(("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey))
        return Table([[cell(v) for v in row] for row in rows],
                     colWidths=[w * mm for w in widths], style=style, repeatRows=1 if header else 0)

    story = []
    if LOGO.exists():
        story.append(Image(str(LOGO), width=45 * mm, height=18 * mm, kind="proportional", hAlign="LEFT"))
    story += [
        Paragraph("ACCUTECH AUTOMATION FZCO<br/>CONTRACT REVIEW", styles["Title"]),
        Paragraph("Form No. FRM/AAF/07 | Rev No. 02 · 01/04/2025 | Amend No. 00", text),
        Spacer(1, 4 * mm),
    ]

    details = [
        ("Job Number", review.job.job_number if review.job else "Not created"),
        ("Decision", review.get_status_display()),
        ("Customer Name", first("cr_customer_name")),
        ("Customer", first("cr_customer_type")),
        ("Scope of Work", first("cr_scope_of_work")),
        ("Quantity", first("cr_quantity")),
        ("Quote Ref", first("cr_quote_ref")),
        ("Contract Matured Through PO", first("cr_contract_through_po")),
    ]
    story += [table(details, [60, 126], header=False), Spacer(1, 4 * mm)]

    def column_rows(keys):
        columns = [data.get(k, []) for k in keys]
        count = max(map(len, columns), default=0)
        return [[c[i] if i < len(c) else "" for c in columns] for i in range(count)]

    sections = column_rows(["cr_review_section", "cr_review_offer", "cr_review_status", "cr_review_remarks"])
    story.append(Paragraph("Sections Reviewed", styles["Heading3"]))
    story.append(table([["Section", "As per Offer & PO", "Status", "Remarks"]] + sections, [74, 32, 24, 56]))

    instruments = column_rows([f"cr_instrument_{k}" for k in ("name", "range", "make", "model", "quantity")])
    statuses = data.get("cr_instrument_status", [])
    instruments = [row + [statuses[i] if i < len(statuses) else "Accepted"] for i, row in enumerate(instruments)]
    story.append(Paragraph("Instruments", styles["Heading3"]))
    story.append(table([["Instrument", "Range", "Make", "Model", "Qty", "Status"]] + instruments,
                       [48, 40, 30, 32, 14, 22]))

    sign_off = [(label, first(key)) for label, key in (
        ("Review Closed By", "cr_review_closed_by"), ("Review Closed On", "cr_review_closed_on"),
        ("Job Logged By", "cr_job_logged_by"), ("Job Handed Over By", "cr_job_handed_over_by"),
        ("Job Handled On", "cr_job_handled_on"))]
    story += [Spacer(1, 4 * mm), table(sign_off, [60, 126], header=False)]

    buffer = BytesIO()
    SimpleDocTemplate(buffer, pagesize=A4, title=DOC_NAME, leftMargin=12 * mm, rightMargin=12 * mm,
                      topMargin=10 * mm, bottomMargin=10 * mm).build(story)
    return buffer.getvalue()


def save_to_documents(job, review):
    """Create or replace the job's Contract Review document."""
    document = job.documents.filter(name=DOC_NAME).first() or JobDocument(job=job, name=DOC_NAME)
    pdf = build_pdf(review)  # build first, so a failure never removes the existing file
    if document.file:
        document.file.delete(save=False)
    document.file.save(f"Contract_Review_{job.job_number}.pdf", ContentFile(pdf), save=True)