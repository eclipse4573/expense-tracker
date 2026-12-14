import streamlit as st
import pandas as pd
import os
import hashlib
import login
import categoriser
import statement_parser

PAYMENT_NAMES = {"UPI": "UPI", "NEFT": "NEFT", "RTGS": "RTGS", "IMPS": "IMPS", "ACH": "Auto-debit",
                 "CARD": "Debit Card", "ATM": "ATM", "NETBANKING": "NetBanking", "CHEQUE": "Cheque", "OTHER": "Bank"}

@st.cache_data(show_spinner = False) #cache, so the pdf isn't ocr'd again every time a checkbox is clicked.
def read_statement(data, filename):
    return statement_parser.parse_statement(data, filename)

@st.cache_resource(show_spinner = False)
def get_model(username, categories, history_time):
    #history_time is when the user's training file last changed, so after an import it trains again with the new picks.
    return categoriser.train_for_user(username, list(categories))

def upload():
    if login.st.session_state.logged_in:
        username = login.st.session_state.username
        expense_file = f"expenses/{username}.csv"
        category_file = f"customisation/categories/{username}.csv"
        training_file = categoriser.training_file(username)

        def load_expenses():
            return pd.read_csv(expense_file)

        def get_categories():
            categories = list(categoriser.DEFAULT_CATEGORIES)
            if os.path.exists(category_file): #the ones added on the personalise page.
                for category in pd.read_csv(category_file)["category"].dropna().astype(str).str.strip():
                    if category and category not in categories:
                        categories.append(category)
            return categories

        def history_time():
            if os.path.exists(training_file):
                return os.path.getmtime(training_file)
            return 0

        def make_review_table(txns, model, show_credits):
            df = txns.copy()
            if not show_credits:
                df = df[df["Withdrawal"] > 0]
            df = df.reset_index(drop = True)
            if df.empty:
                return df

            is_debit = df["Withdrawal"] > 0
            amount = df["Withdrawal"].where(is_debit, df["Deposit"])
            guesses = categoriser.predict(model, df["Narration"], amount)
            guesses.loc[~is_debit, ["Category", "Confidence", "Source"]] = [categoriser.NOT_EXPENSE, 1.0, "credit"] #money coming in is never spending.

            review = pd.DataFrame({
                "Import": False,
                "Date": pd.to_datetime(df["Date"]),
                "Notes": df["Narration"].map(categoriser.extract_merchant),
                "Amount": amount.round(2),
                "Type": is_debit.map({True: "Debit", False: "Credit"}),
                "Category": guesses["Category"],
                "Confidence": guesses["Confidence"].round(2),
                "Source": guesses["Source"],
                "Payment Method": "HDFC " + df["Narration"].map(categoriser.channel).map(PAYMENT_NAMES),
                "Narration": df["Narration"],
            })

            existing = load_expenses()
            review["Duplicate"] = False
            if not existing.empty: #same date, amount and notes as something already saved means it was imported before.
                saved = set(zip(existing["Date"].astype(str), existing["Amount"].round(2), existing["Notes"].fillna("").astype(str).str.lower()))
                for i in review.index:
                    key = (review.at[i, "Date"].strftime("%d-%m-%Y"), review.at[i, "Amount"], review.at[i, "Notes"].lower())
                    review.at[i, "Duplicate"] = key in saved

            review["Import"] = (review["Category"] != categoriser.NOT_EXPENSE) & ~review["Duplicate"]
            return review

        st.subheader("Import Bank Statement 🏦")
        st.caption("Upload an HDFC statement (PDF, Excel or CSV download). Each transaction is categorised by a machine-learning "
                   "model that learns from the categories you confirm here, so it gets better every time you import.")

        uploaded = st.file_uploader("Statement file", type = ["pdf", "xls", "xlsx", "csv", "txt"])
        if uploaded is None:
            st.info("Tip: in HDFC NetBanking go to *Accounts → Account Statement*, pick the period and download as **XLS** for "
                    "the most accurate import. Scanned or image-only PDFs are read with OCR, which is slower and can misread characters.")
            return

        data = uploaded.getvalue()
        with st.spinner("Reading statement… (image-only PDFs are OCR'd, roughly 5 s per page)"):
            try:
                txns = read_statement(data, uploaded.name)
            except statement_parser.StatementError as e:
                st.toast(str(e), icon = "❌")
                st.info("This statement could not be read.")
                return

        categories = get_categories()
        with st.spinner("Categorising transactions…"):
            model = get_model(username, tuple(categories), history_time()) #tuple, because the cache can't use a list as a key.

        column1, column2, column3 = st.columns(3)
        with column1:
            st.metric("Transactions", len(txns))
        with column2:
            st.metric("Money out", f"₹{txns['Withdrawal'].sum():,.2f}")
        with column3:
            st.metric("Money in", f"₹{txns['Deposit'].sum():,.2f}")
        st.caption(f"{txns['Date'].min():%d %b %Y} → {txns['Date'].max():%d %b %Y}")

        show_credits = st.toggle("Show credits (money in) too", value = False)
        review = make_review_table(txns, model, show_credits)
        if review.empty:
            st.info("No transactions to review.")
            return

        unsure = int((review["Confidence"] < 0.5).sum())
        if unsure:
            st.warning(f"{unsure} transaction(s) have low confidence (below 0.50). Please check their categories.")
        if review["Duplicate"].any():
            st.info(f"{int(review['Duplicate'].sum())} transaction(s) look already imported and are unticked.")

        table_key = "review_" + hashlib.md5(data).hexdigest() + str(show_credits) #a new key per file, so edits from another file don't carry over.
        edited = st.data_editor(
            review,
            key = table_key,
            hide_index = True,
            use_container_width = True,
            disabled = ["Date", "Type", "Confidence", "Source", "Narration", "Duplicate"],
            column_config = {
                "Import": st.column_config.CheckboxColumn(help = "Add this row to your expenses"),
                "Date": st.column_config.DateColumn(format = "DD/MM/YYYY"),
                "Amount": st.column_config.NumberColumn(format = "₹%.2f"),
                "Category": st.column_config.SelectboxColumn(options = categories + [categoriser.NOT_EXPENSE], required = True),
                "Confidence": st.column_config.ProgressColumn(min_value = 0, max_value = 1, format = "%.2f"),
                "Source": st.column_config.TextColumn(help = "'model' = ML prediction, 'your history' = you categorised this merchant before"),
                "Narration": st.column_config.TextColumn(width = "large"),
            },
        )
        st.caption(f"Set the category to **{categoriser.NOT_EXPENSE}** for investments, transfers to your own accounts, "
                   "card bill payments etc. The model learns that too.")

        to_import = edited[edited["Import"]]
        if st.button(f"Import {len(to_import)} expense(s)", type = "primary"):
            if not to_import.empty:
                new_rows = pd.DataFrame({
                    "Date": to_import["Date"].dt.strftime("%d-%m-%Y"), #same format as the add expense page.
                    "Category": to_import["Category"],
                    "Amount": to_import["Amount"],
                    "Notes": to_import["Notes"],
                    "Payment Method": to_import["Payment Method"],
                })
                df = pd.concat([load_expenses(), new_rows], ignore_index = True)
                df.to_csv(expense_file, index = False)

            labelled = edited[~edited["Duplicate"]] #every row the user looked at teaches the model, ticked or not.
            categoriser.save_user_examples(username, pd.DataFrame({
                "narration": labelled["Narration"],
                "amount": labelled["Amount"],
                "category": labelled["Category"],
            }))
            st.toast(f"Imported {len(to_import)} expense(s). The categoriser has learned from your choices.", icon = "✅")
            st.session_state.pop(table_key, None)
            st.rerun()
