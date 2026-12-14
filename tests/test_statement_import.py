import pandas as pd
import pytest
import io
import shutil
import categoriser
import statement_parser

#run with: python -m pytest tests
#every statement here is made up, in the same layout hdfc uses.

ROWS = [
    #date, narration, ref, withdrawal, deposit, balance.
    ("01/11/26", "UPI-SWIGGY-********PAYU@HDFCBANK-HDFC0MERUPI-132230597255-UPIINTENT", "0000132230597255", 450.00, 0, 99550.00),
    ("02/11/26", "UPI-UBER INDIA-*****RZP@HDFCBANK-HDFC0MERUPI-132232205918-UPI", "0000132232205918", 312.50, 0, 99237.50),
    ("03/11/26", "NEFT CR-ICIC0000104-ACME CORP-SALARY NOV", "CITIN26110300123", 0, 150000.00, 249237.50),
    ("04/11/26", "UPI-BHARTI AIRTEL LIMITE-********AYTM@HDFCBANK-HDFC0MERUPI-132232205918-AIRTEL BROADBAND", "0000132232205999", 1178.82, 0, 248058.68),
    ("05/11/26", "TVZGBT2VE1BAUM/RAZPZERODHABROKINGLI", "0002655230800061", 50000.00, 0, 198058.68),
    ("06/11/26", "POS 4598XXXXXXXX1234 AMAZON PAY INDIA", "0000000012345678", 2499.00, 0, 195559.68),
]
HEADER = ["Date", "Narration", "Chq./Ref.No.", "Value Dt", "Withdrawal Amt.", "Deposit Amt.", "Closing Balance"]

def check(df):
    assert len(df) == len(ROWS)
    assert list(df["Withdrawal"]) == [row[3] for row in ROWS]
    assert list(df["Deposit"]) == [row[4] for row in ROWS]
    assert df["Date"].iloc[0].isoformat() == "2026-11-01"
    assert df["Narration"].iloc[3].startswith("UPI-BHARTI AIRTEL")

def hdfc_sheet():
    #bank details on top, then the table between rows of *s, like hdfc's xls.
    lines = [["HDFC BANK Ltd.", "", "", "", "", "", ""],
             ["Account Branch : SOMEWHERE", "", "", "", "", "", ""],
             ["Statement From : 01/11/2026  To : 30/11/2026", "", "", "", "", "", ""],
             HEADER,
             ["*" * 8] * 7]
    for (d, n, ref, w, dep, b) in ROWS:
        lines.append([d, n, ref, d, f"{w:.2f}" if w else "", f"{dep:.2f}" if dep else "", f"{b:.2f}"])
    lines.append(["*" * 8] * 7)
    lines.append(["STATEMENT SUMMARY :-", "", "", "", "", "", ""])
    return pd.DataFrame(lines)

def test_xlsx():
    buffer = io.BytesIO()
    hdfc_sheet().to_excel(buffer, header = False, index = False)
    check(statement_parser.parse_statement(buffer.getvalue(), "statement.xlsx"))

def test_delimited_txt():
    text = " Date     ,Narration                     ,Value Dat,Debit Amount ,Credit Amount ,Chq/Ref Number   ,Closing Balance\n"
    for (d, n, ref, w, dep, b) in ROWS:
        text += f" {d}  ,{n}  ,{d} ,{w:.2f} ,{dep:.2f} ,{ref} ,{b:.2f}\n"
    check(statement_parser.parse_statement(text.encode(), "statement.txt"))

def make_pdf():
    pytest.importorskip("reportlab")
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    c = canvas.Canvas(buffer, pagesize = A4)
    height = A4[1]
    lines_x = [30, 80, 300, 380, 425, 485, 545, 590] #where the column lines go.
    c.setFont("Helvetica", 8)
    c.drawString(30, height - 40, "HDFC BANK  Statement of account")
    y = height - 90
    for i in range(len(HEADER)):
        c.drawString(lines_x[i] + 3, y, HEADER[i])
    y -= 18
    for (d, n, ref, w, dep, b) in ROWS:
        top = y + 10
        c.drawString(lines_x[0] + 3, y, d)
        c.drawString(lines_x[1] + 3, y, n[:40])
        if len(n) > 40:
            c.drawString(lines_x[1] + 3, y - 10, n[40:80]) #long narrations go on to a second line, like hdfc's.
        c.drawString(lines_x[2] + 3, y, ref)
        c.drawString(lines_x[3] + 3, y, d)
        if w:
            c.drawRightString(lines_x[5] - 3, y, f"{w:,.2f}")
        if dep:
            c.drawRightString(lines_x[6] - 3, y, f"{dep:,.2f}")
        c.drawRightString(lines_x[7] - 3, y, f"{b:,.2f}")
        y -= 26
        for x in lines_x[1:-1]:
            c.line(x, top, x, y + 10)
    c.drawString(30, y - 20, "HDFC BANK LIMITED")
    c.save()
    return buffer.getvalue()

def test_pdf_with_text():
    check(statement_parser.parse_statement(make_pdf(), "statement.pdf"))

@pytest.mark.skipif(shutil.which("tesseract") is None, reason = "tesseract not installed")
def test_pdf_with_ocr():
    import pypdfium2
    pdf = pypdfium2.PdfDocument(make_pdf())
    image = pdf[0].render(scale = 300 / 72).to_pil() #turn it into a picture, so there is no text left to read.
    buffer = io.BytesIO()
    image.save(buffer, format = "PDF", resolution = 300)
    df = statement_parser.parse_statement(buffer.getvalue(), "scanned.pdf")
    assert len(df) == len(ROWS)
    assert df["Withdrawal"].sum() == pytest.approx(sum(row[3] for row in ROWS))
    assert df["Deposit"].sum() == pytest.approx(sum(row[4] for row in ROWS))

def test_bad_files():
    with pytest.raises(statement_parser.StatementError):
        statement_parser.parse_statement(b"%PDF-1.7\n truncated", "broken.pdf")
    with pytest.raises(statement_parser.StatementError):
        statement_parser.parse_statement(b"a,b,c\n1,2,3\n", "random.csv")

def test_merchant_and_channel():
    assert categoriser.extract_merchant(ROWS[0][1]) == "Swiggy"
    assert categoriser.extract_merchant(ROWS[2][1]) == "Acme Corp"
    assert categoriser.extract_merchant("ACH D- BAJAJ FINANCE LTD-481847153") == "Bajaj Finance Ltd"
    assert categoriser.extract_merchant(ROWS[4][1]) == "Zerodhabrokingli"
    assert categoriser.channel(ROWS[5][1]) == "CARD"

def test_model_guesses():
    model = categoriser.train(categoriser.DEFAULT_CATEGORIES)
    narrations = ["UPI-ZOMATO LTD-****PAYU@HDFCBANK-HDFC0MERUPI-1234567890-UPIINTENT",
                  "UPI-RAPIDO-*****RZP@HDFCBANK-HDFC0MERUPI-1234567890-UPI",
                  "UPI-RELIANCE JIO INFOCOMM-****@PTYBL-YESB0PTMUPI-1234567890-UPI",
                  "TXZRNDS29DRPDB/RAZPZERODHABROKINGLI",
                  "UPI-RAMESH SO SURESH-******1234@YBL-SBIN0001234-1234567890-UPI"]
    guesses = categoriser.predict(model, narrations, [400, 120, 299, 500000, 200])
    assert list(guesses["Category"]) == ["Food", "Transport", "Utilities", categoriser.NOT_EXPENSE, "Other"]

def test_model_learns(tmp_path, monkeypatch):
    monkeypatch.setattr(categoriser, "TRAINING_DIR", str(tmp_path)) #tmp_path, so the test doesn't touch the real training files.
    categories = categoriser.DEFAULT_CATEGORIES + ["Pets"]
    narration = "UPI-HAPPY PAWS CLINIC-*****RZP@HDFCBANK-HDFC0MERUPI-1234567890-UPI"
    before = categoriser.predict(categoriser.train_for_user("u", categories), [narration], [1500])
    assert before["Category"][0] != "Pets" #it can't know yet.

    categoriser.save_user_examples("u", pd.DataFrame({"narration": [narration], "amount": [1500], "category": ["Pets"]}))
    model = categoriser.train_for_user("u", categories)
    after = categoriser.predict(model, ["UPI-HAPPY PAWS CLINIC-****PAYU@HDFCBANK-HDFC0MERUPI-999-UPI"], [800]) #same shop, different ref number.
    assert after["Category"][0] == "Pets"
    assert after["Source"][0] == "your history"
