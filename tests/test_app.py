import pandas as pd
import os
from streamlit.testing.v1 import AppTest

#clicks through the whole app the way a person would, in an empty folder, so it also checks a fresh download works.
#run with: python -m pytest tests

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app.py")

def start(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path) #tmp_path, so the test makes its own users.csv and expenses/ instead of touching the real ones.
    return AppTest.from_file(APP, default_timeout = 60).run()

def sign_up_and_log_in(at, username, password):
    at.text_input[2].input(username) #0 and 1 are the login tab, 2 and 3 the sign up tab.
    at.text_input[3].input(password)
    at.button[1].click().run()
    at.text_input[0].input(username)
    at.text_input[1].input(password)
    at.button[0].click().run()
    return at

def go_to(at, page):
    at.sidebar.radio[0].set_value(page).run()
    return at

def test_fresh_download_logs_in(tmp_path, monkeypatch):
    at = start(tmp_path, monkeypatch)
    assert not at.exception
    assert not os.path.exists("expenses/None.csv") #nothing gets made before someone logs in.
    at.text_input[0].input("test")
    at.text_input[1].input("123")
    at.button[0].click().run()
    assert at.session_state.logged_in #the built in demo account.
    assert "123" not in open("users.csv").read() #only the hash is saved.

def test_whole_app(tmp_path, monkeypatch):
    at = sign_up_and_log_in(start(tmp_path, monkeypatch), "neha", "2468") #a password that is only digits used to never match.
    assert at.session_state.logged_in

    go_to(at, "Personalise 🎯")
    at.text_input[0].input("Pets")
    at.button[0].click().run()
    assert not at.exception

    go_to(at, "Add/Delete Expense ➕")
    assert "Pets" in at.selectbox[0].options #the new category shows up on the add expense page.
    at.selectbox[0].set_value("Pets")
    at.number_input[0].set_value(450.0)
    at.text_input[0].input("vet")
    at.button[0].click().run()
    df = pd.read_csv("expenses/neha.csv")
    assert list(df["Category"]) == ["Pets"]
    assert list(df["Amount"]) == [450.0]

    df.loc[len(df)] = ["13-11-2026", "Food", 120.0, "lunch", "UPI"] #a day after the 12th used to crash the summary page.
    df.to_csv("expenses/neha.csv", index = False)
    for page in ["Expense History 📜", "Summary 📊", "Import Statement 🏦", "Personalise 🎯"]:
        go_to(at, page)
        assert not at.exception, page
