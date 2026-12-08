"""All intake limits and thresholds. Every value is PROVISIONAL until real PDF/txt samples arrive."""

MAX_FILES = 60  # PROVISIONAL
MAX_ZIP_ENTRIES = 10 * MAX_FILES  # PROVISIONAL: entries in one zip (folders and junk included)
MAX_TOTAL_BYTES = 50 * 1024 * 1024  # PROVISIONAL
MAX_ZIP_RATIO = 100  # PROVISIONAL
MAX_OCR_PAGES = 200  # PROVISIONAL
SCAN_TEXT_MIN_CHARS = 20  # PROVISIONAL
OCR_DPI = 300  # PROVISIONAL
OCR_ARGS = ("--oem", "1", "--psm", "6", "-l", "eng")  # PROVISIONAL
OCR_MIN_MEAN_CONF = 80  # PROVISIONAL
OCR_MIN_CELL_CONF = 60  # PROVISIONAL
LINE_TOP_TOL = 3.0  # PROVISIONAL: text-PDF words more than this below a line's first word start a new line
PREVIEW_HEAD = 60  # PROVISIONAL
PREVIEW_TAIL = 20  # PROVISIONAL
PREVIEW_MANY_SHEETS = 3  # PROVISIONAL: a workbook with more sheets than this gets the short window
PREVIEW_HEAD_MANY = 15  # PROVISIONAL
PREVIEW_TAIL_MANY = 5  # PROVISIONAL
ARITH_TOL = 1.0  # PROVISIONAL
SPEND_TAX_INCL_MAX = 0.90  # PROVISIONAL
OMITTED_SHEET_SCAN_ROWS = 20  # PROVISIONAL: rows of a sheet with no recipe searched for PR headers
