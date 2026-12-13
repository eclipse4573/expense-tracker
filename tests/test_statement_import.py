"""Tests for statement parsing and the ML categoriser.

All statements here are synthetic, generated in HDFC's layouts at test time.
Run with:  python -m pytest tests
"""
import io
import shutil

import pandas as pd
import pytest

import categoriser
from statement_parser import StatementParseError, parse_statement

ROWS = [
    # date, narration, ref, withdrawal, deposit, balance
    ("01/11/26", "UPI-SWIGGY-********PAYU@HDFCBANK-HDFC0MERUPI-132230597255-UPIINTENT", "0000132230597255", 450.00, 0, 99550.00),
    ("02/11/26", "UPI-UBER INDIA-*****RZP@HDFCBANK-HDFC0MERUPI-132232205918-UPI", "0000132232205918", 312.50, 0, 99237.50),
    ("03/11/26", "NEFT CR-ICIC0000104-ACME CORP-SALARY NOV", "CITIN26110300123", 0, 150000.00, 249237.50),
    ("04/11/26", "UPI-BHARTI AIRTEL LIMITE-********AYTM@HDFCBANK-HDFC0MERUPI-132232205918-AIRTEL BROADBAND", "0000132232205999", 1178.82, 0, 248058.68),
    ("05/11/26", "TVZGBT2VE1BAUM/RAZPZERODHABROKINGLI", "0002655230800061", 50000.00, 0, 198058.68),
    ("06/11/26", "POS 4598XXXXXXXX1234 AMAZON PAY INDIA", "0000000012345678", 2499.00, 0, 195559.68),
]
HEADER = ["Date", "Narration", "Chq./Ref.No.", "Value Dt", "Withdrawal Amt.", "Deposit Amt.", "Closing Balance"]


def _check(df):
    assert len(df) == len(ROWS)
    assert list(df["Withdrawal"]) == [r[3] for r in ROWS]
    assert list(df["Deposit"]) == [r[4] for r in ROWS]
    assert df["Date"].iloc[0].isoformat() == "2026-11-01"
    assert df["Narration"].iloc[3].startswith("UPI-BHARTI AIRTEL")


def _hdfc_like_sheet():
    """Bank header block, then the table between rows of asterisks, like HDFC's XLS."""
    lines = [["HDFC BANK Ltd.", "", "", "", "", "", ""],
             ["Account Branch : SOMEWHERE", "", "", "", "", "", ""],
             ["Statement From : 01/11/2026  To : 30/11/2026", "", "", "", "", "", ""],
             HEADER,
             ["*" * 8] * 7]
    lines += [[d, n, ref, d, f"{w:.2f}" if w else "", f"{dep:.2f}" if dep else "", f"{b:.2f}"]
              for d, n, ref, w, dep, b in ROWS]
    lines += [["*" * 8] * 7, ["STATEMENT SUMMARY :-", "", "", "", "", "", ""]]
    return pd.DataFrame(lines)


def test_parse_xlsx():
    buf = io.BytesIO()
    _hdfc_like_sheet().to_excel(buf, header=False, index=False)
    _check(parse_statement(buf.getvalue(), "statement.xlsx"))


def test_parse_hdfc_delimited_txt():
    text = " Date     ,Narration                     ,Value Dat,Debit Amount ,Credit Amount ,Chq/Ref Number   ,Closing Balance\n"
    for d, n, ref, w, dep, b in ROWS:
        text += f" {d}  ,{n}  ,{d} ,{w:.2f} ,{dep:.2f} ,{ref} ,{b:.2f}\n"
    _check(parse_statement(text.encode(), "statement.txt"))


def _make_pdf():
    reportlab = pytest.importorskip("reportlab")  # noqa: F841
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    _, h = A4
    cols = [30, 80, 300, 380, 425, 485, 545, 590]  # column rules
    c.setFont("Helvetica", 8)
    c.drawString(30, h - 40, "HDFC BANK  Statement of account")
    y = h - 90
    for i, label in enumerate(HEADER):
        c.drawString(cols[i] + 3, y, label)
    y -= 18
    for d, n, ref, w, dep, b in ROWS:
        top = y + 10
        c.drawString(cols[0] + 3, y, d)
        # wrap long narrations onto a second line like HDFC does
        c.drawString(cols[1] + 3, y, n[:40])
        if len(n) > 40:
            c.drawString(cols[1] + 3, y - 10, n[40:80])
        c.drawString(cols[2] + 3, y, ref)
        c.drawString(cols[3] + 3, y, d)
        if w:
            c.drawRightString(cols[5] - 3, y, f"{w:,.2f}")
        if dep:
            c.drawRightString(cols[6] - 3, y, f"{dep:,.2f}")
        c.drawRightString(cols[7] - 3, y, f"{b:,.2f}")
        y -= 26
        for x in cols[1:-1]:
            c.line(x, top, x, y + 10)
    c.drawString(30, y - 20, "HDFC BANK LIMITED")
    c.save()
    return buf.getvalue()


def test_parse_pdf_with_text_layer():
    _check(parse_statement(_make_pdf(), "statement.pdf"))


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract not installed")
def test_parse_image_only_pdf_with_ocr():
    import pypdfium2
    pdf = pypdfium2.PdfDocument(_make_pdf())
    image = pdf[0].render(scale=300 / 72).to_pil()
    buf = io.BytesIO()
    image.save(buf, format="PDF", resolution=300)
    df = parse_statement(buf.getvalue(), "scanned.pdf")
    assert len(df) == len(ROWS)
    assert df["Withdrawal"].sum() == pytest.approx(sum(r[3] for r in ROWS))
    assert df["Deposit"].sum() == pytest.approx(sum(r[4] for r in ROWS))


def test_unreadable_files_raise_friendly_error():
    with pytest.raises(StatementParseError):
        parse_statement(b"%PDF-1.7\n truncated", "broken.pdf")
    with pytest.raises(StatementParseError):
        parse_statement(b"a,b,c\n1,2,3\n", "random.csv")


def test_merchant_and_channel_extraction():
    assert categoriser.extract_merchant(ROWS[0][1]) == "Swiggy"
    assert categoriser.extract_merchant(ROWS[2][1]) == "Acme Corp"
    assert categoriser.extract_merchant("ACH D- BAJAJ FINANCE LTD-481847153") == "Bajaj Finance Ltd"
    assert categoriser.extract_merchant(ROWS[4][1]) == "Zerodhabrokingli"
    assert categoriser.channel(ROWS[5][1]) == "CARD"


def test_model_predicts_sensible_categories():
    model = categoriser.TransactionCategoriser(categoriser.DEFAULT_CATEGORIES).fit()
    narrations = ["UPI-ZOMATO LTD-****PAYU@HDFCBANK-HDFC0MERUPI-1234567890-UPIINTENT",
                  "UPI-RAPIDO-*****RZP@HDFCBANK-HDFC0MERUPI-1234567890-UPI",
                  "UPI-RELIANCE JIO INFOCOMM-****@PTYBL-YESB0PTMUPI-1234567890-UPI",
                  "TXZRNDS29DRPDB/RAZPZERODHABROKINGLI",
                  "UPI-RAMESH SO SURESH-******1234@YBL-SBIN0001234-1234567890-UPI"]
    preds = model.predict(narrations, [400, 120, 299, 500000, 200])
    assert list(preds["Category"]) == ["Food", "Transport", "Utilities", categoriser.NOT_EXPENSE, "Other"]


def test_model_learns_from_user(tmp_path, monkeypatch):
    monkeypatch.setattr(categoriser, "TRAINING_DIR", str(tmp_path))
    categories = categoriser.DEFAULT_CATEGORIES + ["Pets"]
    narration = "UPI-HAPPY PAWS CLINIC-*****RZP@HDFCBANK-HDFC0MERUPI-1234567890-UPI"
    before = categoriser.train_for_user("u", categories).predict([narration], [1500])
    assert before["Category"][0] != "Pets"  # no way to know yet

    categoriser.save_user_examples("u", pd.DataFrame(
        {"narration": [narration], "amount": [1500], "category": ["Pets"]}))
    model = categoriser.train_for_user("u", categories)
    # same merchant, different reference number -> remembered
    again = model.predict(["UPI-HAPPY PAWS CLINIC-****PAYU@HDFCBANK-HDFC0MERUPI-999-UPI"], [800])
    assert again["Category"][0] == "Pets"
    assert again["Source"][0] == "your history"
