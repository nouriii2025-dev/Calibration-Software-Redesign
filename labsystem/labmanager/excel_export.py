from pathlib import Path
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
from django.conf import settings
from django.http import FileResponse
from decimal import Decimal
import os
import tempfile
import threading
from datetime import date, datetime


EXCEL_HEADERS = [
    "Scope of Work",
    "Datasheet",
    "Job No",
    "Cert. No",
    "Customer name",
    "Address",
    "Tel",
    "FAX",
    "PO",
    "Instrument",
    "Range",
    "Model",
    "Make",
    "Serial",
    "Cal by",
    "Cal. Date",
    "Due Date",
    "Resolution",
    "Accuracy",
    "Tag",
    "Location",
    "Temp",
    "Rel. Humidity",
    "Atm. Press",
    "Ratio",
    "Issue Date",
    "Remarks Status",
]


EXCEL_FILE = Path(os.environ.get("CALIBRATION_EXCEL_PATH", r"\\192.168.1.31\aa fzco-1\lablink\calibration_register.xlsx"))
EXCEL_DIR = EXCEL_FILE.parent


def get_excel_file():
    """
    Create the master Excel file if it does not already exist.
    """

    if not EXCEL_FILE.exists():

        EXCEL_DIR.mkdir(parents=True, exist_ok=True)

        workbook = Workbook()
        worksheet = workbook.active
        worksheet.title = "Calibration Register"

        for column, header in enumerate(EXCEL_HEADERS, start=1):

            cell = worksheet.cell(
                row=1,
                column=column,
                value=header
            )

            cell.font = Font(
                bold=True,
                name="Arial"
            )

            cell.alignment = Alignment(
                horizontal="center",
                vertical="center"
            )

            cell.fill = PatternFill(
                fill_type="solid",
                fgColor="9DC3E6"
            )

        worksheet.freeze_panes = "A2"

        # Give the columns reasonable widths.
        widths = [
            20, 18, 14, 14, 25, 30, 15, 15,
            15, 25, 20, 20, 20, 20, 20, 15,
            15, 15, 15, 18, 18, 15, 18, 18,
            15, 15, 20
        ]

        for index, width in enumerate(widths, start=1):
            worksheet.column_dimensions[
                worksheet.cell(row=1, column=index).column_letter
            ].width = width

        workbook.save(EXCEL_FILE)

    return EXCEL_FILE


def get_certificate_status(certificate):
    """
    Determine the overall certificate status from its result rows.
    """

    results = certificate.results.all()

    if not results.exists():
        return ""

    remarks = []

    for result in results:

        value = (result.remarks or "").strip().upper()

        if value:
            remarks.append(value)

    if not remarks:
        return ""

    if "FAIL" in remarks:
        return "FAIL"

    if all(value == "PASS" for value in remarks):
        return "PASS"

    return ", ".join(sorted(set(remarks)))

def excel_serial_date(value):
    """
    Convert a date/datetime into an Excel serial day number.

    Excel stores a date as the number of days since 1899-12-30, so the
    certificate date is written exactly as entered, with no timezone shift.
    """
    if isinstance(value, datetime):
        value = value.date()

    return (value - date(1899, 12, 30)).days


def certificate_to_excel_row(certificate):
    """
    Convert one Django Certificate into one Excel row.
    """

    job = certificate.job
    line_item = certificate.line_item

    instrument = ""
    assigned_technician = ""

    if line_item:

        if line_item.instrument:
            instrument = str(line_item.instrument)

        if line_item.assigned_to:
            assigned_technician = str(
                line_item.assigned_to
            )

    # ---------------------------------------------------------
    # Range
    # ---------------------------------------------------------

    range_value = ""

    if line_item:

        if (
            line_item.range_from is not None
            and line_item.range_to is not None
        ):
            range_value = (
                f"{line_item.range_from:g} "
                f"to "
                f"{line_item.range_to:g}"
            )

        elif line_item.range_to is not None:
            range_value = str(line_item.range_to)

        elif line_item.range_from is not None:
            range_value = str(line_item.range_from)

    # ---------------------------------------------------------
    # Accuracy
    # ---------------------------------------------------------

    accuracy = ""

    if certificate.device_accuracy:

        accuracy = str(
            certificate.device_accuracy
        )

        if certificate.device_accuracy_unit:
            accuracy += f" {certificate.device_accuracy_unit}"

    status = get_certificate_status(certificate)

    return [
        job.scope_of_work,                      # Scope of Work
        certificate.datasheet_number,           # Datasheet
        job.job_number,                         # Job No
        certificate.number,                     # Cert. No
        job.customer_name,                      # Customer name
        job.customer_address,                   # Address
        job.telephone_number,                   # Tel
        job.fax_number,                         # FAX
        job.po_number,                          # PO
        instrument,                             # Instrument
        range_value,                            # Range
        line_item.model if line_item else "",   # Model
        certificate.device_manufacturer,        # Make
        certificate.device_serial,              # Serial
        certificate.calibrated_by,              # Cal by
        certificate.calibration_date,           # Cal. Date
        certificate.re_calibration_date,        # Due Date
        certificate.device_resolution,          # Resolution
        accuracy,                               # Accuracy
        certificate.device_tag_number,          # Tag
        job.location,                           # Location
        certificate.lab_temperature,            # Temp
        certificate.lab_humidity,               # Rel. Humidity
        certificate.ambient_pressure,           # Atm. Press
        round(certificate.device_ratio_value, 3) if certificate.device_ratio_value is not None else None,  # Ratio
        certificate.issue_date,                 # Issue Date
        status,                                 # Remarks Status
    ]



_REGISTER_LOCK = threading.Lock()


def export_certificate_to_excel(certificate):
    """
    Add or update one certificate in the master register (matched on Cert. No).

    Uses openpyxl, so Microsoft Excel is not needed on the server.
    Raises PermissionError if someone has the register open for editing.
    """
    with _REGISTER_LOCK:
        excel_file = get_excel_file()
        workbook = load_workbook(excel_file)

        if "Calibration Register" in workbook.sheetnames:
            worksheet = workbook["Calibration Register"]
        else:
            worksheet = workbook.create_sheet("Calibration Register")
            worksheet.freeze_panes = "A2"

        for column, header in enumerate(EXCEL_HEADERS, start=1):
            if worksheet.cell(1, column).value is None:
                worksheet.cell(1, column, header).font = Font(bold=True, name="Arial")

        cert_column = EXCEL_HEADERS.index("Cert. No") + 1
        number = str(certificate.number).strip()
        row_number = None
        last_row = 1

        for row in range(2, worksheet.max_row + 1):
            value = worksheet.cell(row, cert_column).value
            if value is None:
                continue
            last_row = row
            if str(value).strip() == number:
                row_number = row
                break

        if row_number is None:
            row_number = last_row + 1

        side = Side(style="thin")

        for column, value in enumerate(certificate_to_excel_row(certificate), start=1):
            if isinstance(value, Decimal):
                value = float(value)
            elif isinstance(value, datetime):
                value = value.date()

            cell = worksheet.cell(row_number, column)
            cell.value = value
            cell.font = Font(name="Arial")
            cell.alignment = Alignment(vertical="center")
            cell.border = Border(left=side, right=side, top=side, bottom=side)

            if isinstance(value, date):
                cell.number_format = "dd/mm/yyyy"

        # Save to a temporary file first, so a failed save cannot
        # leave the register half written.
        handle, temp_path = tempfile.mkstemp(suffix=".xlsx", dir=excel_file.parent)
        os.close(handle)
        try:
            workbook.save(temp_path)
            os.replace(temp_path, excel_file)
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)

        return excel_file
