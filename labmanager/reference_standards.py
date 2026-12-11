from decimal import Decimal


def _s(identification, name, serial, certificate, range_bar=None):
    return {
        "identification": identification,
        "name": name,
        "serial": serial,
        "certificate": certificate,
        "range_bar": None if range_bar is None else str(range_bar),
    }


REFERENCE_STANDARDS = [
    _s("-1 to 30 bar Pressure Controller", "Pressure Controller", "41000CSQ/41000B98", "142069", 30),
    _s("-1 to 210 bar Pressure Controller", "Pressure Controller", "41000CSQ/41000BCQ", "142403", 210),
    _s("PRT", "PRT with Digital Indicator", "005676/02 &1107PRCZ", "0401632"),
    _s("Onsite Master Thermometer", "Hand Held Thermometer", "021469/02", "AAF-22038"),

    _s("-1 txr - Process Calibrator", "Process Calibrator with Transmitter CPT 6400", "5835195 + 6000.899", "AAF-102001", 1),
    _s("1 txr - Process Calibrator", "Process Calibrator with Transmitter CPT 6400", "5833176 + 6000.899", "AAF-102002", 1),
    _s("2.5 txr - Process Calibrator", "Process Calibrator with Transmitter CPT 6400", "5599253 + 6000.899", "AAF-102003", 2.5),
    _s("6 txr - Process Calibrator", "Process Calibrator with Transmitter CPT 6400", "5890381 + 6000.899", "AAF-102004", 6),
    _s("10 txr - Process Calibrator", "Process Calibrator with Transmitter CPT 6400", "5871295 + 6000.899", "AAF-102005", 10),
    _s("25 txr - Process Calibrator", "Process Calibrator with Transmitter CPT 6400", "5890379 + 6000.899", "AAF-102006", 25),
    _s("60 txr - Process Calibrator", "Process Calibrator with Transmitter CPT 6400", "5945590 + 6000.899", "AAF-102007", 60),
    _s("100 txr - Process Calibrator", "Process Calibrator with Transmitter CPT 6400", "5890371 + 6001.528", "AAF-102008", 100),
    _s("250 txr - Process Calibrator", "Process Calibrator with Transmitter CPT 6400", "5918898 + 6001.528", "AAF-102009", 250),
    _s("600 txr - Process Calibrator", "Process Calibrator with Transmitter CPT 6400", "5945597 + 6001.528", "AAF-102010", 600),
    _s("1000 txr - Process Calibrator", "Process Calibrator with Transmitter CPT 6400", "5946532 + 6001.528", "AAF-102011", 1000),

    _s("SRV- CPT 2500 - upto 40 bar", "Pressure Transmitter CPT 2500", "11077BNE", "AAF-47630", 40),
    _s("Process Calibrator", "Process Calibrator", "6001.528", "1605002.01"),
    _s("Oil operated DWT 2800 bar", "Oil operated Dead Weight Tester", "32567,261N", "12825", 2800),
    _s("6 channel Eurotherm Datalogger", "6-Channel Temperature Datalogger with Sensor", "EX58057-1-1-1907-D5", "AAF-10967"),
    _s("12 channel Extech Datalogger", "12-Channel Temperature Datalogger with Sensor", "H 284305", "AAF-10968"),
    _s("4 channel Extech Datalogger", "4-Channel Temperature Datalogger with Sensor", "H 277001", "AAF-10969"),
    _s("Reference weights -1 mg to 1 Kg", "Reference Weights", "ABD21302853/1", "G1-275"),
    _s("Scandura", "Multiprocess Calibrator", "12025", "AAF-47629"),
    _s("Hygrometer", "Digital Thermo-Hygrometer", "245.1111.0802.011", "2015084546"),
    _s("Ultrasonic Flow Meter", "Ultrasonic Flow Meter", "98135, 98137, 86463, 98136", "AFPL/C/2016/003, 004A, 005A,006A"),
]

_BY_IDENTIFICATION = {s["identification"]: s for s in REFERENCE_STANDARDS}

REFERENCE_STANDARD_CHOICES = [
    (s["identification"], s["identification"]) for s in REFERENCE_STANDARDS
]


def get_standard(identification):
    return _BY_IDENTIFICATION.get((identification or "").strip())


def find_standard_by_values(serial, certificate_no):
    """Matches older, hand-entered certificates to a master entry."""
    serial = (serial or "").strip()
    certificate_no = (certificate_no or "").strip()
    if not serial or not certificate_no:
        return None
    for s in REFERENCE_STANDARDS:
        if s["serial"] == serial and s["certificate"] == certificate_no:
            return s
    return None


def range_decimal(standard):
    if not standard or standard["range_bar"] is None:
        return None
    return Decimal(standard["range_bar"])