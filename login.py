import streamlit as st
import pandas as pd
import hashlib
import os

def first_page():

    st.title("Expense Tracker 📈")

    users_file = "users.csv"

    def load_users():
        return pd.read_csv(users_file, dtype = str) #dtype = str, otherwise a password like 123 comes back as the number 123 and never matches.

    def hash_password(password):
        return hashlib.sha256(password.encode()).hexdigest() #only the hash gets saved, never the password itself.

    if not os.path.exists(users_file) or os.path.getsize(users_file) <= 1: #an empty users.csv used to crash the login page.
        pd.DataFrame({"username": ["test"],
                    "password": [hash_password("123")]}).to_csv(users_file, index = False)

    def save_user(username, password):
        df = load_users()
        if username in df["username"].values:
            return False
        df.loc[len(df)] = [username, hash_password(password)]
        df.to_csv(users_file, index = False)
        return True

    if "logged_in" not in st.session_state:
        st.session_state.logged_in = False
        st.session_state.username = None

    if not st.session_state.logged_in:
        tab1, tab2 = st.tabs(["Login", "Sign Up"])
        with tab1:
            with st.form("login"):
                user = st.text_input("Username:")
                pwd = st.text_input("Password:", type = "password")
                if st.form_submit_button("Login"):
                    df = load_users()
                    if user in df["username"].values:
                        stored_pwd = df[df["username"] == user]["password"].values[0]
                        if len(stored_pwd) != 64 and pwd == stored_pwd: #an account saved before passwords were hashed. hash it now so it still works.
                            df.loc[df["username"] == user, "password"] = hash_password(pwd)
                            df.to_csv(users_file, index = False)
                            stored_pwd = hash_password(pwd)
                        if hash_password(pwd) == stored_pwd:
                            st.session_state.logged_in = True
                            st.session_state.username = user
                            st.rerun()
                        else:
                            st.toast("Incorrect Password!", icon = "❌")
                    else:
                        st.toast("User not found!", icon = "❌")
        with tab2:
            with st.form("sign up"):
                user = st.text_input("New Username:")
                pwd = st.text_input("New Password:", type = "password")
                if st.form_submit_button("Sign Up"):
                    if user.strip() == "" or pwd == "":
                        st.toast("Enter a username and a password!", icon = "❌")
                    elif save_user(user.strip(), pwd):
                        st.toast("User created! You can now log in.", icon = "✅")
                    else:
                        st.toast("Username already exists!", icon = "❌")
