# expense-tracker

A Streamlit expense tracker with per-user logins, categories and summaries.

## Run it

```bash
pip install -r requirements.txt
streamlit run app.py
```

PDF statements that have no selectable text (HDFC often draws the text as shapes)
are read with OCR, which needs the Tesseract program:

* Ubuntu/Debian: `sudo apt install tesseract-ocr`
* macOS: `brew install tesseract`
* Windows: install from https://github.com/UB-Mannheim/tesseract/wiki and add it to PATH
* Streamlit Community Cloud: already handled by `packages.txt`

Excel and CSV statements don't need Tesseract.

## Import Statement 🏦 (bank statement import + ML categorisation)

Upload a bank statement and the app turns it into expenses for you.

1. **Parsing** (`statement_parser.py`) reads HDFC statements in any of the download formats:
   * **XLS/XLSX**: NetBanking → Accounts → Account Statement → *XLS*. This is the most accurate.
   * **Delimited TXT/CSV**: the same page → *Delimited*.
   * **PDF e-statement**: it uses the PDF's text if there is any, and OCR otherwise. Columns come
     from the table's ruling lines. Wrapped narrations are joined back together. The running
     balance is used to fix amounts that landed in the wrong column.

   Other banks' Excel/CSV exports usually work too, if they have Date / Narration (or
   Description/Particulars) / Debit / Credit columns.

2. **Categorisation** (`categoriser.py`) is a scikit-learn model:
   * Each narration is cleaned into merchant + payment channel + UPI handle + amount size.
     Ref numbers and masked IDs are removed first.
   * The features are TF-IDF over words and character n-grams. The character n-grams make it
     tolerant of OCR errors and truncated names.
   * The classifier is logistic regression, so each prediction comes with a confidence score.
   * It starts from built-in examples of common Indian merchants. Every import saves the
     categories you confirmed or corrected to `customisation/training/<user>.csv`. Those count
     5× in training, and a merchant you've categorised before is matched directly from your
     history.
   * Your own categories from **Personalise** can be picked, and the model learns them once
     you use them.
   * **Not an expense** marks investments, self-transfers and card bill payments. Those rows
     are unticked by default, and the model learns these too.

3. **Review**: check the table, fix any category (low-confidence rows are flagged), untick
   anything you don't want, and press **Import**. Rows already in your expenses are detected
   and skipped.

## Tests

```bash
pip install pytest reportlab
python -m pytest tests
```
