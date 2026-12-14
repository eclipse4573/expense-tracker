import pandas as pd
import io
import re
from collections import Counter
from datetime import datetime

#reads an hdfc statement (xls, xlsx, csv/txt delimited, or pdf) and gives back one table with these columns.
COLUMNS = ["Date", "Narration", "Ref", "Withdrawal", "Deposit", "Balance"]

class StatementError(Exception): #so the import page can show the reason in a toast instead of crashing.
    pass

DATE_FORMATS = ["%d/%m/%y", "%d/%m/%Y", "%d-%m-%y", "%d-%m-%Y", "%d %b %Y", "%d-%b-%Y",
                "%d-%b-%y", "%d %b %y", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d.%m.%Y", "%d.%m.%y"]

DATE_TOKEN = re.compile(r"^\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}$") #01/11/26 and the like.
AMOUNT_TOKEN = re.compile(r"^-?[\d,]+\.\d{1,2}(\s*(Cr|Dr))?$", re.I) #1,621,696.19 and the like.

def parse_date(value):
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, (pd.Timestamp, datetime)): #excel sometimes gives a real date already.
        return value.date()
    text = str(value).strip()
    if not text:
        return None
    for date_format in DATE_FORMATS:
        try:
            return datetime.strptime(text, date_format).date()
        except ValueError:
            continue
    return None #not a date, e.g. the ***** lines or the summary at the bottom.

def parse_amount(value):
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return 0.0 #blank means nothing was taken out / put in.
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").replace("₹", "").replace("INR", "")
    text = re.sub(r"\s*(Cr|Dr)\.?$", "", text, flags = re.I).strip()
    if text in ("", "-", "nan", "None"):
        return 0.0
    try:
        return float(text)
    except ValueError:
        return float("nan") #nan, so a broken number shows up instead of turning into 0.

#header text -> which column it is. the more specific ones go first, otherwise "value date" would be taken as "date".
HEADER_NAMES = [
    ("value_date", ["value dt", "value date", "value dat"]),
    ("ref", ["chq./ref.no.", "chq/ref", "chq./ref", "ref no", "reference", "cheque", "chq"]),
    ("withdrawal", ["withdrawal", "debit", "dr amount", "paid out"]),
    ("deposit", ["deposit", "credit", "cr amount", "paid in"]),
    ("balance", ["closing balance", "balance"]),
    ("narration", ["narration", "description", "particulars", "remarks", "details", "transaction details"]),
    ("date", ["txn date", "transaction date", "tran date", "date"]),
]

def header_type(cell):
    text = re.sub(r"\s+", " ", str(cell).strip().lower())
    if not text or text == "nan":
        return None
    for field, names in HEADER_NAMES:
        for name in names:
            if text == name or text.startswith(name):
                return field
    return None

def make_table(rows):
    df = pd.DataFrame(rows, columns = COLUMNS)
    if df.empty:
        raise StatementError("No transactions were found in this file.")
    df["Narration"] = df["Narration"].fillna("").astype(str).str.replace(r"\s+", " ", regex = True).str.strip()
    df["Ref"] = df["Ref"].fillna("").astype(str).str.strip()
    for column in ["Withdrawal", "Deposit", "Balance"]:
        df[column] = pd.to_numeric(df[column], errors = "coerce")
    df[["Withdrawal", "Deposit"]] = df[["Withdrawal", "Deposit"]].fillna(0.0)
    return df.reset_index(drop = True)

#excel and csv/txt.

def read_raw_table(data, filename):
    name = filename.lower()
    if name.endswith((".xls", ".xlsx")):
        try:
            return pd.read_excel(io.BytesIO(data), header = None, dtype = object) #header = None, the real header is a few rows down.
        except Exception as e:
            try:
                return pd.read_html(io.BytesIO(data), header = None)[0].astype(object) #hdfc sometimes sends a web page with an .xls name.
            except Exception:
                raise StatementError(f"Couldn't read the Excel file: {e}") from e
    text = data.decode("utf-8-sig", errors = "replace")
    separator = "\t" if text.count("\t") > text.count(",") else ","
    return pd.read_csv(io.StringIO(text), header = None, dtype = str, sep = separator,
                       skipinitialspace = True, engine = "python", on_bad_lines = "skip")

def parse_tabular(data, filename):
    raw = read_raw_table(data, filename)

    header_row = None
    columns = {}
    for index, row in raw.iterrows(): #look for the row that has date, narration and withdrawal/deposit in it.
        found = {}
        for column, cell in row.items():
            field = header_type(cell)
            if field and field not in found:
                found[field] = column
        if "date" in found and "narration" in found and ("withdrawal" in found or "deposit" in found):
            header_row = index
            columns = found
            break
    if header_row is None:
        raise StatementError("Couldn't find the header row (looking for Date, Narration and Withdrawal/Deposit columns).")

    def get(row, field):
        if field in columns:
            return row[columns[field]]
        return None

    rows = []
    for index, row in raw.loc[header_row + 1:].iterrows():
        txn_date = parse_date(row[columns["date"]])
        if txn_date is None:
            continue #the ***** lines, blank rows and the summary at the bottom.
        ref = get(row, "ref")
        rows.append({
            "Date": txn_date,
            "Narration": get(row, "narration"),
            "Ref": "" if pd.isna(ref) else ref,
            "Withdrawal": parse_amount(get(row, "withdrawal")),
            "Deposit": parse_amount(get(row, "deposit")),
            "Balance": parse_amount(get(row, "balance")) if "balance" in columns else float("nan"),
        })
    return make_table(rows)

#pdf.

OCR_DPI = 300
FOOTER = ["HDFC BANK LIMITED", "STATEMENT SUMMARY", "*Closing balance", "Contents of this statement", "Registered Office"]
#one header word -> which column it is.
PDF_HEADER_WORDS = {
    "date": "date", "narration": "narration", "description": "narration",
    "particulars": "narration", "chq./ref.no.": "ref", "chq./ref.no": "ref",
    "chq/ref": "ref", "ref.no.": "ref", "value": "value_date", "withdrawal": "withdrawal",
    "debit": "withdrawal", "deposit": "deposit", "credit": "deposit", "closing": "balance",
    "balance": "balance",
}
FIELD_ORDER = ["date", "narration", "ref", "value_date", "withdrawal", "deposit", "balance"]
NUMBER_FIELDS = ["withdrawal", "deposit", "balance"]

def ocr_words(page):
    #the hdfc pdf draws its letters as shapes, so there is no text to copy. tesseract reads the picture instead.
    try:
        import pytesseract
    except ImportError as e:
        raise StatementError("This PDF has no selectable text, so it needs OCR. Install Tesseract (apt: tesseract-ocr) "
                             "and the 'pytesseract' Python package, or upload the Excel/CSV version of the statement instead.") from e
    scale = OCR_DPI / 72 #pdf sizes are in points, 72 to an inch.
    image = page.render(scale = scale).to_pil().convert("L")
    image = image.point(lambda v: 255 if v > 170 else 0) #black and white, otherwise the blue table background hides the header.
    try:
        data = pytesseract.image_to_data(image, config = "--psm 4", output_type = pytesseract.Output.DICT) #psm 4 - one column of text lines. it found the header, 6 did not.
    except pytesseract.TesseractNotFoundError as e:
        raise StatementError("This PDF has no selectable text, so it needs OCR, but the Tesseract program isn't installed. "
                             "Install 'tesseract-ocr', or upload the Excel/CSV version of the statement instead.") from e
    words = []
    for i in range(len(data["text"])):
        text = (data["text"][i] or "").strip()
        if not text.strip("|[]!") or float(data["conf"][i]) < 0: #the table lines get read as "|", skip them.
            continue
        x0 = data["left"][i] / scale
        top = data["top"][i] / scale
        words.append({"text": text, "x0": x0, "x1": x0 + data["width"][i] / scale,
                      "top": top, "bottom": top + data["height"][i] / scale}) #same keys pdfplumber uses, so the rest works for both.
    return words

def middle(word):
    return (word["top"] + word["bottom"]) / 2

def group_lines(words, tolerance = 4.0):
    #words whose middles are within 4 points of each other are on the same line.
    lines = []
    line_middles = []
    for word in sorted(words, key = middle):
        if lines and abs(line_middles[-1] - middle(word)) <= tolerance:
            lines[-1].append(word)
            line_middles[-1] = sum(middle(w) for w in lines[-1]) / len(lines[-1])
        else:
            lines.append([word])
            line_middles.append(middle(word))
    return [sorted(line, key = lambda w: w["x0"]) for line in lines] #left to right.

def find_header(lines):
    for i in range(len(lines)):
        labels = {}
        for word in lines[i]:
            text = word["text"].lower().strip(":")
            for key, field in PDF_HEADER_WORDS.items():
                if key in text and field not in labels: #"in", not "==", because ocr sometimes glues two labels together, e.g. "Amt.Deposit".
                    labels[field] = (word["x0"], word["x1"])
        if "narration" in labels and "date" in labels and ("withdrawal" in labels or "deposit" in labels):
            return (i, labels)
    return None

def column_bounds(labels, separators, lines = []):
    #works out where each column starts and ends. a word goes in whichever column its middle falls in.
    fields = [f for f in FIELD_ORDER if f in labels]
    bounds = []
    for i in range(len(fields) - 1):
        a = fields[i]
        b = fields[i + 1]
        (a0, a1) = labels[a]
        (b0, b1) = labels[b]
        between = [x for x in separators if (a0 + a1) / 2 < x < (b0 + b1) / 2]
        if between:
            bounds.append(min(between, key = lambda x: abs(x - b0))) #the table has a line between the columns, use that.
        elif a == "date":
            ends = [line[0]["x1"] for line in lines if line and DATE_TOKEN.match(line[0]["text"]) and line[0]["x0"] < a1 + 20]
            bounds.append(max(ends) + 1 if ends else (a1 + b0) / 2) #the date column ends where the longest date ends.
        elif a in NUMBER_FIELDS and b in NUMBER_FIELDS:
            bounds.append((a1 + b1) / 2) #amounts line up on the right, so go by the right edges.
        elif b in NUMBER_FIELDS:
            bounds.append((a1 + b0) / 2)
        else:
            bounds.append(b0 - 2) #text columns start just before their heading.
    edges = [float("-inf")] + bounds + [float("inf")]
    return [(fields[i], edges[i], edges[i + 1]) for i in range(len(fields))]

def vertical_lines(page, min_count = 1):
    #x positions of the thin lines between the columns. hdfc draws a short one on every row,
    #so min_count = 3 keeps the table's lines and drops one-offs like the box around the address.
    if page is None:
        return []
    counts = Counter()
    for r in page.rects + page.lines:
        if r["height"] > 8 and (r["x1"] - r["x0"]) < 2.5:
            counts[round((r["x0"] + r["x1"]) / 2)] += 1
    return sorted(x for x in counts if counts[x] >= min_count)

def table_bottom(page):
    if page is None:
        return None
    wide = [r["top"] for r in page.rects + page.lines if (r["x1"] - r["x0"]) > page.width * 0.5 and r["height"] < 2.5]
    if wide:
        return max(wide)
    return None

def split_line(line, columns):
    cells = {}
    for (field, left, right) in columns:
        cells[field] = []
    for word in line:
        word_middle = (word["x0"] + word["x1"]) / 2
        for (field, left, right) in columns:
            if left <= word_middle < right:
                cells[field].append(word["text"])
                break
    return {field: " ".join(cells[field]) for field in cells}

def read_amount(text):
    #blank -> 0. anything that is not a proper amount -> nan, e.g. hdfc's closing balance column, which is cut off at the edge of the page.
    text = text.replace(" ", "").replace("O", "0").replace("o", "0") #ocr mixes up O and 0.
    if not text:
        return 0.0
    if not AMOUNT_TOKEN.match(text):
        return float("nan")
    return parse_amount(text)

def parse_pdf(data):
    import pdfplumber
    import pypdfium2

    try:
        plumber_pdf = pdfplumber.open(io.BytesIO(data)) #pdfplumber for the text and the table lines.
        pdfium_pdf = pypdfium2.PdfDocument(data) #pypdfium2 to turn a page into a picture for ocr.
    except Exception as e:
        raise StatementError("Couldn't open this PDF. It may be damaged, incomplete, or password-protected "
                             "(remove the password and try again).") from e

    txns = []
    columns = None
    with plumber_pdf:
        for page_number in range(len(plumber_pdf.pages)):
            page = plumber_pdf.pages[page_number]
            words = page.extract_words(keep_blank_chars = False, use_text_flow = False)
            if len(words) < 20: #no real text on the page, so ocr it.
                words = ocr_words(pdfium_pdf[page_number])
            lines = group_lines(words)

            header = find_header(lines)
            start = 0
            if header:
                start = header[0] + 1
                columns = column_bounds(header[1], vertical_lines(page), lines[start:])
            elif columns is None and len(vertical_lines(page, 3)) == 6:
                edges = [float("-inf")] + vertical_lines(page, 3) + [float("inf")] #header could not be read, but the hdfc table has 6 column lines.
                columns = [(FIELD_ORDER[i], edges[i], edges[i + 1]) for i in range(len(FIELD_ORDER))]
            if columns is None:
                continue #pages before the table starts.

            bottom = table_bottom(page)
            current = None
            for line in lines[start:]:
                line_text = " ".join(w["text"] for w in line).lower()
                if any(marker.lower() in line_text for marker in FOOTER):
                    break
                if bottom is not None and line[0]["top"] > bottom:
                    break
                cells = split_line(line, columns)
                first = cells.get("date", "").split(" ")[0]
                if DATE_TOKEN.match(first) and parse_date(first): #a date on the left means a new transaction.
                    current = {
                        "Date": parse_date(first),
                        "Narration": cells.get("narration", ""),
                        "Ref": cells.get("ref", ""),
                        "Withdrawal": read_amount(cells.get("withdrawal", "")),
                        "Deposit": read_amount(cells.get("deposit", "")),
                        "Balance": read_amount(cells.get("balance", "")) if cells.get("balance") else float("nan"),
                    }
                    txns.append(current)
                elif current is not None: #no date means the narration of the last one carried on to this line.
                    extra = " ".join(filter(None, [cells.get("date", ""), cells.get("narration", "")]))
                    if extra:
                        current["Narration"] = (current["Narration"] + " " + extra).strip()
                    if cells.get("ref"):
                        current["Ref"] = current["Ref"] + cells["ref"]
    pdfium_pdf.close()

    if columns is None:
        raise StatementError("Couldn't find the transaction table (Date / Narration / Withdrawal / Deposit header) in this PDF.")
    df = make_table(txns)
    return fix_with_balance(df)

def fix_with_balance(df):
    #if an amount landed in the wrong column, the balance change says which one it should be.
    #only swaps when the amount matches the change, so a badly read balance can't spoil a good amount.
    previous = None
    for i in df.index:
        balance = df.at[i, "Balance"]
        if previous is not None and pd.notna(balance) and pd.notna(previous):
            change = round(balance - previous, 2)
            withdrawal = df.at[i, "Withdrawal"]
            deposit = df.at[i, "Deposit"]
            amount = withdrawal or deposit
            if abs((deposit - withdrawal) - change) > 0.01 and abs(amount - abs(change)) <= 0.01:
                if change < 0:
                    df.at[i, "Withdrawal"] = amount
                    df.at[i, "Deposit"] = 0.0
                else:
                    df.at[i, "Withdrawal"] = 0.0
                    df.at[i, "Deposit"] = amount
        previous = balance
    return df

def parse_statement(data, filename):
    name = filename.lower()
    if name.endswith(".pdf") or data[:5] == b"%PDF-":
        return parse_pdf(data)
    if name.endswith((".xls", ".xlsx", ".csv", ".txt")):
        return parse_tabular(data, filename)
    raise StatementError("Unsupported file type. Upload a PDF, Excel (.xls/.xlsx) or CSV/TXT statement.")
