import streamlit as st
import pandas as pd
import os
import login

DEFAULT_CATEGORIES = ["Food", "Shopping", "Utilities", "Transport", "Other"]

def get_categories(username): #the built in ones plus the user's own. the add expense and import pages both use this.
    categories = list(DEFAULT_CATEGORIES)
    category_file = f"customisation/categories/{username}.csv"
    if os.path.exists(category_file) and os.path.getsize(category_file) > 1:
        for category in pd.read_csv(category_file)["category"].dropna().astype(str).str.strip():
            if category and category not in categories:
                categories.append(category)
    return categories

def customise():
    if login.st.session_state.logged_in:
        category_file = f"customisation/categories/{login.st.session_state.username}.csv"
        os.makedirs("customisation/categories", exist_ok = True) #exist_ok, so it doesn't crash when the folder is already there.

        if not os.path.exists(category_file) or os.path.getsize(category_file) <= 1: #an empty file can't be read, so start it again.
            pd.DataFrame(columns = ["category"]).to_csv(category_file, index = False)

        def load_categories():
            return pd.read_csv(category_file, dtype = str)

        def add_category(category):
            df = load_categories()
            if category in df["category"].values or category in DEFAULT_CATEGORIES:
                return False
            df.loc[len(df)] = [category]
            df.to_csv(category_file, index = False)
            return True

        def delete_category(category):
            df = load_categories()
            if category not in df["category"].values:
                return False
            df = df.drop(index = df["category"].tolist().index(category))
            df.to_csv(category_file, index = False)
            return True

        st.subheader("Personalise 🎯")

        with st.form("category", clear_on_submit = True):
            col1, col2 = st.columns(2)
            with col1:
                action = st.selectbox("Action", ["Add New Category", "Delete Category"])
            with col2:
                new_category = st.text_input("Category Name:")
            if st.form_submit_button("Update"):
                new_category = new_category.strip()
                if new_category == "":
                    st.toast("Enter a category name!", icon = "❌")
                elif action == "Add New Category":
                    if not add_category(new_category):
                        st.toast("Category already exists!", icon = "❌")
                    else:
                        st.toast("Category added!", icon = "✅")
                elif new_category in DEFAULT_CATEGORIES:
                    st.toast("Built-in categories can't be deleted!", icon = "❌")
                else:
                    if not delete_category(new_category):
                        st.toast("Category does not exist!", icon = "❌")
                    else:
                        st.toast("Category deleted!", icon = "✅")

        st.write("Your categories: " + ", ".join(get_categories(login.st.session_state.username))) #so you can see what is there before adding or deleting.
