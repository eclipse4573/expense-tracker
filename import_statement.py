"""'Import Statement' page: upload a bank statement, review the
auto-categorised transactions, and add them to your expenses."""

import hashlib
import os

import pandas as pd
import streamlit as st

import categoriser
from statement_parser import StatementParseError, parse_statement


_CHANNEL_LABELS = {"UPI": "UPI", "NEFT": "NEFT", "RTGS": "RTGS", "IMPS": "IMPS", "ACH": "Auto-debit",
                   "CARD": "Debit Card", "ATM": "ATM", "NETBANKING": "NetBanking",
                   "CHEQUE": "Cheque", "OTHER": "Bank"}


def get_categories(username):
    """Built-in categories + the user's own ones from the Personalise page."""
    categories = list(categoriser.DEFAULT_CATEGORIES)
    custom_file = f"customisation/categories/{username}.csv"
    if os.path.exists(custom_file):
        custom = pd.read_csv(custom_file)["category"].dropna().astype(str).str.strip()
        categories += [c for c in custom if c and c not in categories]
    return categories


@st.cache_resource(show_spinner=False)
def _trained_model(username, categories, history_version):
    # history_version (the training file's mtime) busts the cache after each import
    return categoriser.train_for_user(username, list(categories))


@st.cache_data(show_spinner=False)
def _parse(file_bytes, filename):
    return parse_statement(file_bytes, filename)


def _history_version(username):
    path = os.path.join(categoriser.TRAINING_DIR, f"{username}.csv")
    return os.path.getmtime(path) if os.path.exists(path) else 0


def _build_review_table(txns, existing, model, include_credits):
    df = txns.copy()
    if not include_credits:
        df = df[df["Withdrawal"] > 0]
    df = df.reset_index(drop=True)
    if df.empty:
        return df

    is_debit = df["Withdrawal"] > 0
    amount = df["Withdrawal"].where(is_debit, df["Deposit"])
    predictions = model.predict(df["Narration"], amount)
    # Money coming in (salary, refunds) isn't spending, whatever the merchant
    predictions.loc[~is_debit, ["Category", "Confidence", "Source"]] = [categoriser.NOT_EXPENSE, 1.0, "credit"]

    review = pd.DataFrame({
        "Import": False,
        "Date": pd.to_datetime(df["Date"]),
        "Notes": df["Narration"].map(categoriser.extract_merchant),
        "Amount": amount.round(2),
        "Type": is_debit.map({True: "Debit", False: "Credit"}),
        "Category": predictions["Category"],
        "Confidence": predictions["Confidence"].round(2),
        "Source": predictions["Source"],
        "Payment Method": "HDFC " + df["Narration"].map(categoriser.channel).map(_CHANNEL_LABELS),
        "Narration": df["Narration"],
    })

    # Flag rows that look like they're already in the expenses file
    if not existing.empty:
        seen = set(zip(existing["Date"].astype(str), existing["Amount"].round(2),
                       existing["Notes"].fillna("").astype(str).str.lower()))
        review["Duplicate"] = [
            (d.strftime("%d-%m-%Y"), a, n.lower()) in seen
            for d, a, n in zip(review["Date"], review["Amount"], review["Notes"])]
    else:
        review["Duplicate"] = False

    review["Import"] = (review["Category"] != categoriser.NOT_EXPENSE) & ~review["Duplicate"]
    return review


def show(username, load_expenses, expenses_file):
    st.subheader("Import Bank Statement 🏦")
    st.caption(
        "Upload an HDFC statement (PDF, Excel or CSV download). Each transaction is "
        "categorised by a machine-learning model that learns from the categories you "
        "confirm here, so it gets better every time you import.")

    uploaded = st.file_uploader("Statement file", type=["pdf", "xls", "xlsx", "csv", "txt"])
    if uploaded is None:
        st.info("Tip: in HDFC NetBanking go to *Accounts → Account Statement*, pick the "
                "period and download as **XLS** for the most accurate import. Scanned or "
                "image-only PDFs are read with OCR, which is slower and can misread characters.")
        return

    data = uploaded.getvalue()
    with st.spinner("Reading statement… (image-only PDFs are OCR'd, roughly 5 s per page)"):
        try:
            txns = _parse(data, uploaded.name)
        except StatementParseError as exc:
            st.error(str(exc))
            return

    categories = get_categories(username)
    with st.spinner("Categorising transactions…"):
        model = _trained_model(username, tuple(categories), _history_version(username))

    debits, credits = txns["Withdrawal"].sum(), txns["Deposit"].sum()
    c1, c2, c3 = st.columns(3)
    c1.metric("Transactions", len(txns))
    c2.metric("Money out", f"₹{debits:,.2f}")
    c3.metric("Money in", f"₹{credits:,.2f}")
    st.caption(f"{txns['Date'].min():%d %b %Y} → {txns['Date'].max():%d %b %Y}")

    include_credits = st.toggle("Show credits (money in) too", value=False)
    review = _build_review_table(txns, load_expenses(), model, include_credits)
    if review.empty:
        st.info("No transactions to review.")
        return

    low = int((review["Confidence"] < 0.5).sum())
    if low:
        st.warning(f"{low} transaction(s) have low confidence (below 0.50). Please check their categories.")
    if review["Duplicate"].any():
        st.info(f"{int(review['Duplicate'].sum())} transaction(s) look already imported and are unticked.")

    edit_key = "review_" + hashlib.md5(data).hexdigest() + str(include_credits)
    edited = st.data_editor(
        review,
        key=edit_key,
        hide_index=True,
        use_container_width=True,
        disabled=["Date", "Type", "Confidence", "Source", "Narration", "Duplicate"],
        column_config={
            "Import": st.column_config.CheckboxColumn(help="Add this row to your expenses"),
            "Date": st.column_config.DateColumn(format="DD/MM/YYYY"),
            "Amount": st.column_config.NumberColumn(format="₹%.2f"),
            "Category": st.column_config.SelectboxColumn(
                options=categories + [categoriser.NOT_EXPENSE], required=True),
            "Confidence": st.column_config.ProgressColumn(min_value=0, max_value=1, format="%.2f"),
            "Source": st.column_config.TextColumn(
                help="'model' = ML prediction, 'your history' = you categorised this merchant before"),
            "Narration": st.column_config.TextColumn(width="large"),
        },
    )
    st.caption(f"Set the category to **{categoriser.NOT_EXPENSE}** for investments, transfers "
               "to your own accounts, card bill payments etc. The model learns that too.")

    to_import = edited[edited["Import"]]
    if st.button(f"Import {len(to_import)} expense(s)", type="primary"):
        if not to_import.empty:
            new_rows = pd.DataFrame({
                "Date": to_import["Date"].dt.strftime("%d-%m-%Y"),
                "Category": to_import["Category"],
                "Amount": to_import["Amount"],
                "Notes": to_import["Notes"],
                "Payment Method": to_import["Payment Method"],
            })
            pd.concat([load_expenses(), new_rows], ignore_index=True).to_csv(expenses_file, index=False)

        # Teach the model: every reviewed (non-duplicate) row's final category
        labelled = edited[~edited["Duplicate"]]
        categoriser.save_user_examples(username, pd.DataFrame({
            "narration": labelled["Narration"],
            "amount": labelled["Amount"],
            "category": labelled["Category"],
        }))
        st.toast(f"Imported {len(to_import)} expense(s). The categoriser has learned from your choices.", icon="✅")
        st.session_state.pop(edit_key, None)
        st.rerun()
