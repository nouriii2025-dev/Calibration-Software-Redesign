"""
Excel export of one certificate's calculations (Applied Pressure through
Expanded Uncertainty % FS), written as live Excel formulas.

The formulas mirror calculate_uncertainty_for_result() and get_cmc() in
views.py. If you change the calculation or the CMC table there, change it
here too.
"""
import re
from decimal import Decimal, InvalidOperation
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

# Factor from each unit to bar, as Excel formulas (same values as UNIT_TO_BAR)
UNIT_FACTORS = {
    "bar": "=1",
    "psi": "=1/14.5038",
    "kpa": "=1/100",
    "mpa": "=10",
    "kg/cm2": "=1/1.01972",
}

# (column header, how it is calculated, number format)
COLUMNS = [
    ("Applied Pressure (A)", "Entered", None),
    ("Upward (M1)", "Entered", None),
    ("Downward (M2)", "Entered", None),
    ("Mean Value (M)", "(M1 + M2) / 2", "0.0000"),
    ("Deviation (A-M)", "A - M", "0.0000"),
    ("Repeatability", "Sample std. dev. of M1, M2", "0.0000"),
    ("Hysteresis", "M2 - M1", "0.0000"),
    ("Std. Un. for Hysteresis", "Hysteresis / (2 x √3)", "0.0000"),
    ("Un. due to Resolution", "Assumed Resolution / √3", "0.0000"),
    ("Std. Un. for Press Tx", "Ref. Range (UUC unit) x CMC% / 2", "0.0000"),
    ("Combined Std. Uncertainty", "√(uHyst² + uRes² + uPTx²)", "0.0000"),
    ("Expanded Uncertainty", "Combined x 2 (k = 2)", "0.0000"),
    ("Expanded Un. (% of FSD)", "Expanded / Full Scale x 100", "0.0000"),
    ("Accutech CMC (% of FSD)", "By Applied Pressure in bar and Media", '0.000"%"'),
    ("Expanded Uncertainty (% FS)", "MAX(Expanded %, CMC), 2 decimals", "0.00"),
]


def _number(value):
    """Store numeric text as a number so Excel can calculate with it."""
    text = str(value if value is not None else "").strip()
    if not text:
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return text
    return float(number) if number.is_finite() else text


def build_calculation_workbook(certificate):
    """Return the workbook for one certificate as bytes."""
    # Same range/unit inheritance as the Uncertainty page (not saved here)
    line_item = certificate.line_item
    full_scale = certificate.uuc_full_scale
    unit = certificate.uuc_unit
    if line_item:
        if line_item.range_to is not None:
            full_scale = line_item.range_to
        if line_item.unit:
            unit = line_item.unit
    unit = (unit or "bar").strip()

    wb = Workbook()
    ws = wb.active
    ws.title = "Calculations"

    bold = Font(name="Arial", bold=True)
    normal = Font(name="Arial")
    fill = PatternFill("solid", fgColor="D9E1F2")
    side = Side(style="thin", color="A6A6A6")
    border = Border(left=side, right=side, top=side, bottom=side)
    wrap = Alignment(horizontal="center", vertical="center", wrap_text=True)

    def put(ref, value, font=normal, number_format=None):
        cell = ws[ref]
        cell.value = value
        cell.font = font
        cell.border = border
        cell.alignment = Alignment(horizontal="left", vertical="center")
        # Keep user-typed text from being read as a formula
        if ref[0] == "B" and ref != "B13" and isinstance(value, str):
            cell.data_type = "s"
        if number_format:
            cell.number_format = number_format
        return cell

    ws["A1"] = "Calibration Calculations"
    ws["A1"].font = Font(name="Arial", bold=True, size=14)

    setup = [
        (3, "Job No", certificate.job.job_number, None),
        (4, "Certificate No", certificate.number, None),
        (5, "Resolution", _number(certificate.device_resolution), None),
        (6, "Ratio", certificate.device_ratio or None, None),
        (7, "Assumed Resolution", _number(certificate.assumed_resolution), "0.0000"),
        (8, "Reference Instrument Range (bar)",
         _number(certificate.reference_instrument_range), None),
        (9, "UUC Full Scale", _number(full_scale), None),
        (10, "UUC Unit", unit, None),
        (11, "Pressure Media", (certificate.pressure_media or "").strip() or None, None),
    ]
    for row, label, value, number_format in setup:
        put(f"A{row}", label, bold)
        put(f"B{row}", value, number_format=number_format)

    put("A12", "Unit to bar factor", bold)
    factor = UNIT_FACTORS.get(unit.lower())
    ws["B12"] = factor
    ws["B12"].font = normal
    ws["B12"].border = border
    ws["B12"].alignment = Alignment(horizontal="left")
    ws["B12"].number_format = "0.000000"

    put("A13", "Reference Range (UUC unit)", bold)
    put("B13", '=IF(AND(ISNUMBER(B8),ISNUMBER(B12)),B8/B12,"")',
        number_format="0.0000")

    header_row, note_row, first = 15, 16, 17
    for index, (title, note, _) in enumerate(COLUMNS, start=1):
        head = ws.cell(header_row, index, title)
        head.font, head.fill, head.border, head.alignment = bold, fill, border, wrap
        sub = ws.cell(note_row, index, note)
        sub.font = Font(name="Arial", italic=True, size=8)
        sub.border, sub.alignment = border, wrap

    for offset, result in enumerate(certificate.results.all().order_by("id")):
        r = first + offset
        values = [
            _number(result.applied_value),
            _number(result.upward_reading),
            _number(result.downward_reading),
        ]
        ready = f"COUNT(A{r}:C{r})=3"
        bar = f"ROUND(A{r}*$B$12,10)"
        pneumatic = (
            f'IF(AND({bar}>=-0.95,{bar}<0),0.1,'
            f'IF(AND({bar}>=0,{bar}<=30),0.08,'
            f'IF(AND({bar}>30,{bar}<=100),0.02,"")))'
        )
        hydraulic = (
            f'IF(AND({bar}>=0,{bar}<=0.6),0.08,'
            f'IF(AND({bar}>6,{bar}<=60),0.02,'
            f'IF(AND({bar}>60,{bar}<=1000),0.025,"")))'
        )
        values += [
            f'=IF({ready},(B{r}+C{r})/2,"")',
            f'=IF({ready},A{r}-D{r},"")',
            f'=IF({ready},STDEV(B{r},C{r}),"")',
            f'=IF({ready},C{r}-B{r},"")',
            f'=IF(ISNUMBER(G{r}),G{r}/(2*SQRT(3)),"")',
            f'=IF(AND({ready},ISNUMBER($B$7)),$B$7/SQRT(3),"")',
            f'=IF(AND(ISNUMBER($B$13),ISNUMBER(N{r})),$B$13*(N{r}/100)/2,"")',
            f'=IF(COUNT(H{r},I{r},J{r})=3,SQRT(H{r}^2+I{r}^2+J{r}^2),"")',
            f'=IF(ISNUMBER(K{r}),K{r}*2,"")',
            f'=IF(ISNUMBER(L{r}),IF(N($B$9)<>0,L{r}/ABS($B$9)*100,""),"")',
            f'=IF(AND({ready},ISNUMBER($B$12)),'
            f'IF($B$11="Pneumatic",{pneumatic},'
            f'IF($B$11="Hydraulic",{hydraulic},"")),"")',
            f'=IF(COUNT(M{r},N{r})=2,ROUND(MAX(M{r},N{r}),2),"")',
        ]
        for index, value in enumerate(values, start=1):
            cell = ws.cell(r, index, value)
            if index <= 3 and isinstance(value, str):
                cell.data_type = "s"
            cell.font = bold if index == len(COLUMNS) else normal
            cell.border = border
            cell.alignment = Alignment(horizontal="right")
            number_format = COLUMNS[index - 1][2]
            if number_format:
                cell.number_format = number_format

    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 18
    for letter in "CDEFGHIJKLMNO":
        ws.column_dimensions[letter].width = 15
    ws.row_dimensions[header_row].height = 32
    ws.row_dimensions[note_row].height = 34
    ws.freeze_panes = f"B{first}"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True

    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def calculation_filename(certificate):
    name = f"Calculations_Job-{certificate.job.job_number}_Cert-{certificate.number}"
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name) + ".xlsx"
