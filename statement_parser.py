"""Parse bank statements (HDFC format first, other banks best-effort) into a
standard transactions table.

Supported inputs
----------------
* Excel   (.xls / .xlsx)  - HDFC net-banking "XLS" download
* Text    (.csv / .txt)   - HDFC "Delimited" download, or any CSV with a header row
* PDF     (.pdf)          - HDFC e-statement. Uses the PDF's text layer when it has
                            one; HDFC PDFs often draw text as vector outlines
                            (no selectable text), so those are OCR'd with Tesseract.

Every parser returns a DataFrame with the columns in ``STANDARD_COLUMNS``:
Date (datetime.date), Narration, Ref, Withdrawal, Deposit, Balance (floats).
"""

from __future__ import annotations

import io
import re
from collections import Counter
from datetime import datetime

import pandas as pd

STANDARD_COLUMNS = ["Date", "Narration", "Ref", "Withdrawal", "Deposit", "Balance"]


class StatementParseError(Exception):
    """Raised when a file can't be turned into transactions."""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

DATE_FORMATS = ["%d/%m/%y", "%d/%m/%Y", "%d-%m-%y", "%d-%m-%Y", "%d %b %Y", "%d-%b-%Y",
                "%d-%b-%y", "%d %b %y", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d.%m.%Y", "%d.%m.%y"]

DATE_TOKEN = re.compile(r"^\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}$")
AMOUNT_TOKEN = re.compile(r"^-?[\d,]+\.\d{1,2}(\s*(Cr|Dr))?$", re.I)


def parse_date(value):
    """Return a datetime.date, or None if ``value`` isn't a date."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.date()
    text = str(value).strip()
    if not text:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_amount(value) -> float:
    """'1,23,456.78' -> 123456.78 ; blanks -> 0.0 ; returns NaN if not a number."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").replace("₹", "").replace("INR", "")
    text = re.sub(r"\s*(Cr|Dr)\.?$", "", text, flags=re.I).strip()
    if text in ("", "-", "nan", "None"):
        return 0.0
    try:
        return float(text)
    except ValueError:
        return float("nan")


# Header keywords -> standard field. Order matters: more specific first.
HEADER_ALIASES = [
    ("value_date", ["value dt", "value date", "value dat"]),
    ("ref", ["chq./ref.no.", "chq/ref", "chq./ref", "ref no", "reference", "cheque", "chq"]),
    ("withdrawal", ["withdrawal", "debit", "dr amount", "paid out"]),
    ("deposit", ["deposit", "credit", "cr amount", "paid in"]),
    ("balance", ["closing balance", "balance"]),
    ("narration", ["narration", "description", "particulars", "remarks", "details", "transaction details"]),
    ("date", ["txn date", "transaction date", "tran date", "date"]),
]


def classify_header(cell) -> str | None:
    text = re.sub(r"\s+", " ", str(cell).strip().lower())
    if not text or text == "nan":
        return None
    for field, aliases in HEADER_ALIASES:
        if any(text == a or text.startswith(a) for a in aliases):
            return field
    return None


def _finalise(rows: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=STANDARD_COLUMNS)
    if df.empty:
        raise StatementParseError("No transactions were found in this file.")
    df["Narration"] = df["Narration"].fillna("").astype(str).str.replace(r"\s+", " ", regex=True).str.strip()
    df["Ref"] = df["Ref"].fillna("").astype(str).str.strip()
    for col in ("Withdrawal", "Deposit", "Balance"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df[["Withdrawal", "Deposit"]] = df[["Withdrawal", "Deposit"]].fillna(0.0)
    return df.reset_index(drop=True)


# ---------------------------------------------------------------------------
# Tabular files (xls / xlsx / csv / txt)
# ---------------------------------------------------------------------------

def _read_raw_table(data: bytes, filename: str) -> pd.DataFrame:
    name = filename.lower()
    if name.endswith((".xls", ".xlsx")):
        try:
            return pd.read_excel(io.BytesIO(data), header=None, dtype=object)
        except Exception as exc:  # HDFC sometimes serves HTML/text with an .xls name
            try:
                return pd.read_html(io.BytesIO(data), header=None)[0].astype(object)
            except Exception:
                raise StatementParseError(f"Couldn't read the Excel file: {exc}") from exc
    text = data.decode("utf-8-sig", errors="replace")
    sep = "\t" if text.count("\t") > text.count(",") else ","
    return pd.read_csv(io.StringIO(text), header=None, dtype=str, sep=sep,
                       skipinitialspace=True, engine="python", on_bad_lines="skip")


def parse_tabular(data: bytes, filename: str) -> pd.DataFrame:
    raw = _read_raw_table(data, filename)

    header_idx, mapping = None, {}
    for idx, row in raw.iterrows():
        found = {}
        for col, cell in row.items():
            field = classify_header(cell)
            if field and field not in found:
                found[field] = col
        if "date" in found and "narration" in found and (
                {"withdrawal", "deposit"} & found.keys()):
            header_idx, mapping = idx, found
            break
    if header_idx is None:
        raise StatementParseError(
            "Couldn't find the header row (looking for Date, Narration and "
            "Withdrawal/Deposit columns).")

    rows = []
    for _, row in raw.loc[header_idx + 1:].iterrows():
        txn_date = parse_date(row[mapping["date"]])
        if txn_date is None:
            continue  # separator lines (*****), blank rows, summary footer
        get = lambda f: row[mapping[f]] if f in mapping else None  # noqa: E731
        rows.append({
            "Date": txn_date,
            "Narration": get("narration"),
            "Ref": "" if pd.isna(get("ref")) else get("ref"),
            "Withdrawal": parse_amount(get("withdrawal")),
            "Deposit": parse_amount(get("deposit")),
            "Balance": parse_amount(get("balance")) if "balance" in mapping else float("nan"),
        })
    return _finalise(rows)


# ---------------------------------------------------------------------------
# PDF statements
# ---------------------------------------------------------------------------

OCR_DPI = 300
FOOTER_MARKERS = ("HDFC BANK LIMITED", "STATEMENT SUMMARY", "*Closing balance",
                  "Contents of this statement", "Registered Office")
# Header label words -> field (matched against single lower-cased words)
PDF_HEADER_WORDS = {
    "date": "date", "narration": "narration", "description": "narration",
    "particulars": "narration", "chq./ref.no.": "ref", "chq./ref.no": "ref",
    "chq/ref": "ref", "ref.no.": "ref", "value": "value_date", "withdrawal": "withdrawal",
    "debit": "withdrawal", "deposit": "deposit", "credit": "deposit", "closing": "balance",
    "balance": "balance",
}
FIELD_ORDER = ["date", "narration", "ref", "value_date", "withdrawal", "deposit", "balance"]


def _ocr_words(page_pdfium, page_width: float):
    """OCR one page. Returns words in PDF points like pdfplumber.extract_words()."""
    try:
        import pytesseract
    except ImportError as exc:
        raise StatementParseError(
            "This PDF has no selectable text, so it needs OCR. Install Tesseract "
            "(apt: tesseract-ocr) and the 'pytesseract' Python package, or upload "
            "the Excel/CSV version of the statement instead.") from exc
    scale = OCR_DPI / 72
    # Grey-scale + threshold drops the tinted table background, which otherwise
    # hides the (bold) header row from Tesseract.
    image = page_pdfium.render(scale=scale).to_pil().convert("L")
    image = image.point(lambda v: 255 if v > 170 else 0)
    try:
        data = pytesseract.image_to_data(image, config="--psm 4",
                                         output_type=pytesseract.Output.DICT)
    except pytesseract.TesseractNotFoundError as exc:
        raise StatementParseError(
            "This PDF has no selectable text, so it needs OCR, but the Tesseract "
            "program isn't installed. Install 'tesseract-ocr', or upload the "
            "Excel/CSV version of the statement instead.") from exc
    words = []
    for i, text in enumerate(data["text"]):
        text = (text or "").strip()
        if not text.strip("|[]!") or float(data["conf"][i]) < 0:  # skip table rules read as "|"
            continue
        x0, top = data["left"][i] / scale, data["top"][i] / scale
        words.append({"text": text, "x0": x0, "x1": x0 + data["width"][i] / scale,
                      "top": top, "bottom": top + data["height"][i] / scale})
    return words


def _group_lines(words, tolerance=4.0):
    """Cluster words into visual lines by their vertical centre."""
    lines, centres = [], []
    for w in sorted(words, key=lambda w: (w["top"] + w["bottom"]) / 2):
        centre = (w["top"] + w["bottom"]) / 2
        if lines and abs(centres[-1] - centre) <= tolerance:
            lines[-1].append(w)
            centres[-1] = sum((x["top"] + x["bottom"]) / 2 for x in lines[-1]) / len(lines[-1])
        else:
            lines.append([w])
            centres.append(centre)
    return [sorted(line, key=lambda w: w["x0"]) for line in lines]


def _find_header(lines):
    """Return (line_index, {field: (x0, x1)}) for the table header, or None."""
    for i, line in enumerate(lines):
        labels = {}
        for w in line:
            word = w["text"].lower().strip(":")
            # substring match: OCR sometimes glues neighbouring labels ("Amt.Deposit")
            for key, field in PDF_HEADER_WORDS.items():
                if key in word and field not in labels:
                    labels[field] = (w["x0"], w["x1"])
        if {"narration", "date"} <= labels.keys() and (
                {"withdrawal", "deposit"} & labels.keys()):
            return i, labels
    return None


NUMERIC_FIELDS = {"withdrawal", "deposit", "balance"}


def _column_bounds(labels, separators, lines=()):
    """Turn header label positions (+ optional vertical rule x-positions) into
    [(field, left, right)] column ranges. Words are later assigned to the
    column containing their horizontal centre."""
    fields = [f for f in FIELD_ORDER if f in labels]
    bounds = []
    for a, b in zip(fields, fields[1:]):
        (a0, a1), (b0, b1) = labels[a], labels[b]
        between = [x for x in separators if (a0 + a1) / 2 < x < (b0 + b1) / 2]
        if between:
            # pick the rule closest to where the next header label starts
            bounds.append(min(between, key=lambda x: abs(x - b0)))
        elif a == "date":
            # dates are left-most and fixed width: end of the widest date value
            ends = [ln[0]["x1"] for ln in lines if ln and DATE_TOKEN.match(ln[0]["text"])
                    and ln[0]["x0"] < a1 + 20]
            bounds.append(max(ends) + 1 if ends else (a1 + b0) / 2)
        elif a in NUMERIC_FIELDS and b in NUMERIC_FIELDS:
            # amounts are right-aligned under their headings
            bounds.append((a1 + b1) / 2)
        elif b in NUMERIC_FIELDS:
            bounds.append((a1 + b0) / 2)
        else:
            # text columns: values start at (or just right of) the heading
            bounds.append(b0 - 2)
    edges = [float("-inf")] + bounds + [float("inf")]
    return [(f, edges[i], edges[i + 1]) for i, f in enumerate(fields)]


def _vertical_separators(page_plumber, min_count=1):
    """x-positions of thin vertical rules (table column borders). HDFC draws
    one short rule per row per column, so ``min_count`` > 1 keeps only the
    table's rules and drops one-off boxes like the address frame."""
    if page_plumber is None:
        return []
    xs = Counter()
    for r in page_plumber.rects + page_plumber.lines:
        if r["height"] > 8 and (r["x1"] - r["x0"]) < 2.5:
            xs[round((r["x0"] + r["x1"]) / 2)] += 1
    return sorted(x for x, n in xs.items() if n >= min_count)


def _table_bottom(page_plumber):
    if page_plumber is None:
        return None
    wide = [r["top"] for r in page_plumber.rects + page_plumber.lines
            if (r["x1"] - r["x0"]) > page_plumber.width * 0.5 and r["height"] < 2.5]
    return max(wide) if wide else None


def _assign(line, columns):
    cells = {f: [] for f, _, _ in columns}
    for w in line:
        centre = (w["x0"] + w["x1"]) / 2
        for field, left, right in columns:
            if left <= centre < right:
                cells[field].append(w["text"])
                break
    return {f: " ".join(v) for f, v in cells.items()}


def _clean_ocr_amount(text: str) -> float:
    """Amount cell -> float. Blank -> 0.0. Anything that isn't a well-formed
    amount (e.g. the HDFC PDF's Closing Balance column, which is clipped at the
    page edge) -> NaN so it's never mistaken for a real number."""
    text = text.replace(" ", "").replace("O", "0").replace("o", "0")
    if not text:
        return 0.0
    if not AMOUNT_TOKEN.match(text):
        return float("nan")
    return parse_amount(text)


def parse_pdf(data: bytes) -> pd.DataFrame:
    import pdfplumber
    import pypdfium2

    try:
        plumber_doc = pdfplumber.open(io.BytesIO(data))
        pdfium_doc = pypdfium2.PdfDocument(data)
    except Exception as exc:
        raise StatementParseError(
            "Couldn't open this PDF. It may be damaged, incomplete, or "
            "password-protected (remove the password and try again).") from exc

    txns: list[dict] = []
    columns = None
    with plumber_doc:
        for page_no, page in enumerate(plumber_doc.pages):
            words = page.extract_words(keep_blank_chars=False, use_text_flow=False)
            if len(words) < 20:  # no real text layer -> OCR
                words = _ocr_words(pdfium_doc[page_no], page.width)
            lines = _group_lines(words)

            header = _find_header(lines)
            separators = _vertical_separators(page)
            start = 0
            if header:
                start = header[0] + 1
                columns = _column_bounds(header[1], separators, lines[header[0] + 1:])
            elif columns is None and len(_vertical_separators(page, 3)) == 6:
                # Header unreadable, but the HDFC grid has 6 column rules
                edges = [float("-inf")] + _vertical_separators(page, 3) + [float("inf")]
                columns = [(f, edges[i], edges[i + 1]) for i, f in enumerate(FIELD_ORDER)]
            if columns is None:
                continue  # pages before the transaction table starts

            bottom = _table_bottom(page)
            current = None
            for line in lines[start:]:
                line_text = " ".join(w["text"] for w in line)
                if any(m.lower() in line_text.lower() for m in FOOTER_MARKERS):
                    break
                if bottom is not None and line[0]["top"] > bottom:
                    break
                cells = _assign(line, columns)
                first = cells.get("date", "").split(" ")[0]
                if DATE_TOKEN.match(first) and parse_date(first):
                    current = {
                        "Date": parse_date(first),
                        "Narration": cells.get("narration", ""),
                        "Ref": cells.get("ref", ""),
                        "Withdrawal": _clean_ocr_amount(cells.get("withdrawal", "")),
                        "Deposit": _clean_ocr_amount(cells.get("deposit", "")),
                        "Balance": _clean_ocr_amount(cells.get("balance", "")) if cells.get("balance") else float("nan"),
                    }
                    txns.append(current)
                elif current is not None:
                    # wrapped narration / ref number on the following line(s)
                    extra = " ".join(filter(None, [cells.get("date", ""), cells.get("narration", "")]))
                    if extra:
                        current["Narration"] = f"{current['Narration']} {extra}".strip()
                    if cells.get("ref"):
                        current["Ref"] = f"{current['Ref']}{cells['ref']}"
    pdfium_doc.close()

    if columns is None:
        raise StatementParseError(
            "Couldn't find the transaction table (Date / Narration / Withdrawal / "
            "Deposit header) in this PDF.")
    df = _finalise(txns)
    return _repair_with_balances(df)


def _repair_with_balances(df: pd.DataFrame) -> pd.DataFrame:
    """Use the running balance to fix rows where an amount landed in the wrong
    column (withdrawal vs deposit), which can happen with right-aligned numbers.
    Only swaps when the amount itself agrees with the balance change, so a
    misread balance never overwrites a correctly read amount."""
    prev = None
    for i in df.index:
        bal = df.at[i, "Balance"]
        if prev is not None and pd.notna(bal) and pd.notna(prev):
            delta = round(bal - prev, 2)
            wd, dep = df.at[i, "Withdrawal"], df.at[i, "Deposit"]
            amount = wd or dep
            if abs((dep - wd) - delta) > 0.01 and abs(amount - abs(delta)) <= 0.01:
                df.at[i, "Withdrawal"], df.at[i, "Deposit"] = (amount, 0.0) if delta < 0 else (0.0, amount)
        prev = bal
    return df


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def parse_statement(data: bytes, filename: str) -> pd.DataFrame:
    """Parse an uploaded statement file. Raises StatementParseError on failure."""
    name = filename.lower()
    if name.endswith(".pdf") or data[:5] == b"%PDF-":
        return parse_pdf(data)
    if name.endswith((".xls", ".xlsx", ".csv", ".txt")):
        return parse_tabular(data, filename)
    raise StatementParseError("Unsupported file type. Upload a PDF, Excel (.xls/.xlsx) or CSV/TXT statement.")
