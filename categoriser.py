"""Machine-learning categoriser for bank-statement transactions.

How it works
------------
1. Each narration (e.g. "UPI-BLINKIT-****PAYU@HDFCBANK-HDFC0MERUPI-1323...-UPIINTENT")
   is cleaned into a short text: merchant name + payment channel + an amount bucket.
   Reference numbers, masked VPAs and IFSC codes are removed because they are
   different on every transaction and only add noise.
2. The text is turned into features with TF-IDF over words *and* character
   n-grams. Character n-grams make the model tolerant of OCR mistakes and of
   HDFC cutting names short ("BHARTI AIRTEL LIMITE").
3. A logistic-regression classifier predicts the category and gives a
   confidence score.

The model starts from a built-in set of example transactions (common Indian
merchants) and then learns from you: every time you import a statement, the
categories you confirmed or corrected are saved and given extra weight, so the
next statement gets categorised the way *you* categorise. A merchant you have
categorised before is matched directly from your history.
"""

from __future__ import annotations

import math
import os
import re

import pandas as pd

NOT_EXPENSE = "Not an expense"
DEFAULT_CATEGORIES = ["Food", "Shopping", "Utilities", "Transport", "Other"]
TRAINING_DIR = "customisation/training"
USER_WEIGHT = 5.0  # a confirmed label from the user counts 5x a built-in example

# ---------------------------------------------------------------------------
# Narration cleaning
# ---------------------------------------------------------------------------

_CHANNELS = [
    ("UPI", r"^(REV-)?UPI"),
    ("NEFT", r"^NEFT"),
    ("RTGS", r"^RTGS"),
    ("IMPS", r"^IMPS"),
    ("ACH", r"^ACH"),
    ("CARD", r"^(POS|ME DC|EMI|CRV POS)"),
    ("ATM", r"^(ATW|NWD|EAW|ATM)"),
    ("NETBANKING", r"(/RAZP|/PAYU|/BILLDESK|^BIL/|^IB BILLPAY)"),
    ("CHEQUE", r"^(CHQ|CLG)"),
]


def _tidy(narration: str) -> str:
    text = str(narration or "").upper()
    text = re.sub(r"^[\[\]|!(]+", "", text)            # OCR junk before the first word
    text = re.sub(r"[*#%]+[\s*#%A-Z0-9]*?(?=@)", "*", text)  # masked VPA / account no.
    text = re.sub(r"\s+", " ", text).strip()
    return text


def channel(narration: str) -> str:
    text = _tidy(narration)
    for name, pattern in _CHANNELS:
        if re.search(pattern, text):
            return name
    return "OTHER"


def extract_merchant(narration: str) -> str:
    """Best-effort counterparty name from an HDFC narration."""
    text = _tidy(narration)
    if not text:
        return ""

    m = re.match(r"^(?:REV-)?UPI\W*L?(?:AUTOPAY-)?(.+)", text)
    if m:
        name = re.split(r"-|@|\*", m.group(1).strip())[0]
        return _title(name)

    m = re.match(r"^(?:NEFT|RTGS)\s*(?:CR|DR)?-?[A-Z]{4}[0O][A-Z0-9]{6}-(.+?)(?:-|$)", text)
    if m:
        return _title(m.group(1))

    m = re.match(r"^IMPS-\d+-(.+?)(?:-|$)", text)
    if m:
        return _title(m.group(1))

    m = re.match(r"^ACH\s*[DC]?-\s*(.+?)(?:-|$)", text)
    if m:
        return _title(m.group(1))

    m = re.match(r"^(?:POS|ME DC SI|CRV POS)\s+[0-9X*]+\s+(.+)", text)
    if m:
        return _title(re.sub(r"\b(POS DEBIT|POS)\b.*$", "", m.group(1)))

    if re.match(r"^(ATW|NWD|EAW|ATM)", text):
        return "ATM Withdrawal"

    m = re.search(r"/(?:RAZP|PAYU|BILLDESK)\s*([A-Z0-9]+)", text)
    if m:
        return _title(m.group(1))

    return _title(re.split(r"\s*-\s*|/", text)[0])


def _title(name: str) -> str:
    name = re.sub(r"[^A-Z0-9&.' ]", " ", name.upper())
    name = re.sub(r"\s+", " ", name).strip()
    return name.title()[:40]


def _amount_bucket(amount: float) -> str:
    if amount is None or pd.isna(amount) or amount <= 0:
        return "amt0"
    return f"amt{min(int(math.log10(amount)), 7)}"


def vpa_handle(narration: str) -> str:
    """UPI handle after the '@' (ybl, ibl, okaxis, hdfcbank...). Personal UPI IDs
    and merchant collection IDs tend to use different handles."""
    m = re.search(r"@\s*([A-Z]+)", _tidy(narration))
    return m.group(1).lower() if m else "none"


def features_text(narration: str, amount: float) -> str:
    """The text the model actually sees."""
    text = _tidy(narration)
    # drop long digit runs (ref nos, phone nos), IFSC codes and VPA handles
    words = re.sub(r"[A-Z]{4}[0O][A-Z0-9]{6}", " ", text)
    words = re.sub(r"\S*@\S*", " ", words)
    words = re.sub(r"\d{4,}", " ", words)
    words = re.sub(r"[^A-Z ]", " ", words)
    words = re.sub(r"\b(UPI|UPIINTENT|HDFCBANK|HDFC|MERUPI|PAYTM|SENT|USING|PAY|VIA|TO)\b", " ", words)
    words = re.sub(r"\s+", " ", words).strip().lower()
    return (f"{words} {extract_merchant(narration).lower()} chan_{channel(narration).lower()} "
            f"vpa_{vpa_handle(narration)} {_amount_bucket(amount)}")


# ---------------------------------------------------------------------------
# Built-in starter examples (so the model works before you've taught it anything)
# ---------------------------------------------------------------------------

# Merchants usually collect through payment-gateway handles; people use
# their own app's handle (ybl = PhonePe, ibl/axl, okaxis/oksbi = Google Pay...).
_MERCHANT_TEMPLATES = [
    ("UPI-{m}-********PAYU@HDFCBANK-HDFC0MERUPI-132230597255-UPIINTENT", [150, 600, 2400]),
    ("UPI-{m}-*******RZP@HDFCBANK-HDFC0MERUPI-132542449184-PAY VIA RAZORPAY", [300, 1200]),
    ("UPI-{m}-**********6783@PTYBL-YESB0PTMUPI-132428679648-UPI", [450]),
    ("POS 4598XXXXXXXX1234 {m}", [800, 3500]),
    ("ACH D- {m}-481847153", [5000]),
]
_PERSON_TEMPLATES = [
    ("UPI-{m}-******7702@YBL-SBIN0001234-132404422556-UPI", [50, 200, 1500]),
    ("UPI-{m}-*****7473@IBL-PUNB0197410-132368255415-UPI", [100, 500]),
    ("UPI-{m}-*****9921@OKAXIS-UTIB0000123-132368255415-UPI", [80, 2000]),
    ("UPI-{m}-*****9921@OKSBI-SBIN0006430-132368255415-UPI", [300]),
]
_PEOPLE = {"RAJU", "RAMESH KUMAR", "PRIYA SHARMA", "ANIL SO MOHAN", "SURESH", "LAKSHMI DEVI",
           "MOHAMMED IRFAN", "VIKRAM SINGH", "POOJA", "KAVITA SO RAM", "SANJAY YADAV"}

SEED_MERCHANTS = {
    "Food": ["SWIGGY", "ZOMATO", "BLINKIT", "ZEPTO", "BIGBASKET", "MILKBASKET", "DOMINOS",
             "MCDONALDS", "STARBUCKS", "KFC", "DMART", "INSTAMART", "LICIOUS", "CHAAYOS",
             "HALDIRAMS", "BARBEQUE NATION", "COUNTRY DELIGHT", "JUBILANT FOODWORKS",
             "BURGER KING", "THIRD WAVE COFFEE", "RESTAURANT", "CAFE", "BAKERY", "SWEETS",
             "NATURES BASKET", "SPENCERS RETAIL", "MORE RETAIL"],
    "Shopping": ["AMAZON", "FLIPKART", "MYNTRA", "AJIO", "NYKAA", "HOMECENTRE", "IKEA",
                 "DECATHLON", "LIFESTYLE", "WESTSIDE", "SHOPPERS STOP", "CROMA",
                 "RELIANCE DIGITAL", "MEESHO", "TATA CLIQ", "PEPPERFRY", "URBAN LADDER",
                 "PANTALOONS", "ZARA", "H AND M", "UNIQLO", "TANISHQ", "FIRSTCRY", "LENSKART",
                 "APPLE INDIA", "SALON", "LOOKS SALON"],
    "Utilities": ["BHARTI AIRTEL", "AIRTEL", "JIO", "RELIANCE JIO", "VODAFONE IDEA", "BSNL",
                  "ACT FIBERNET", "TATA POWER", "BESCOM", "ADANI ELECTRICITY", "BSES",
                  "MAHANAGAR GAS", "INDRAPRASTHA GAS", "TATA PLAY", "DISH TV", "WATER BOARD",
                  "ELECTRICITY", "BROADBAND", "SPOTIFY", "NETFLIX", "HOTSTAR", "YOUTUBE PREMIUM",
                  "GOOGLE PLAY", "MAINTENANCE", "SOCIETY", "APARTMENT OWNERS ASSOCIATION"],
    "Transport": ["UBER", "OLA", "RAPIDO", "IRCTC", "INDIGO", "AIR INDIA", "VISTARA", "AKASA",
                  "MAKEMYTRIP", "REDBUS", "DELHI METRO", "NAMMA METRO", "FASTAG", "INDIAN OIL",
                  "BHARAT PETROLEUM", "HP PETROL", "SHELL", "PARKING", "YULU", "BLUSMART"],
    NOT_EXPENSE: ["ZERODHA BROKING", "ZERODHABROKINGLI", "GROWW", "UPSTOX", "BSEINDIACOM",
                  "NSE CLEARING", "INDIAN CLEARING CORP", "MUTUAL FUND", "CAMS", "KFINTECH",
                  "PPF", "SELF TRANSFER", "CREDIT CARD PAYMENT", "CC PAYMENT", "FIXED DEPOSIT",
                  "SWEEP"],
    "Other": sorted(_PEOPLE) + ["ATM", "CASH", "DONATION", "TEMPLE", "CHARITY",
                                "LIC OF INDIA", "INSURANCE PREMIUM", "BAJAJ FINANCE", "HOME LOAN EMI"],
}



def seed_examples() -> pd.DataFrame:
    rows = []
    for category, merchants in SEED_MERCHANTS.items():
        for merchant in merchants:
            templates = _PERSON_TEMPLATES if merchant in _PEOPLE else _MERCHANT_TEMPLATES
            for template, amounts in templates:
                for amount in amounts:
                    rows.append({"narration": template.format(m=merchant), "amount": amount,
                                 "category": category})
    # big round transfers to brokers / own accounts are almost never spending
    for ref in ("TVZGBT2VE1BAUM/RAZPZERODHABROKINGLI", "TVZMPXPQNAKGCR/RAZPBSEINDIACOM",
                "NEFT DR-ICIC0000001-OWN ACCOUNT-NETBANK", "IB FUNDS TRANSFER DR-SELF"):
        for amount in (100000, 600000, 1000000):
            rows.append({"narration": ref, "amount": amount, "category": NOT_EXPENSE})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Per-user training data
# ---------------------------------------------------------------------------

def _training_file(username: str) -> str:
    return os.path.join(TRAINING_DIR, f"{username}.csv")


def load_user_examples(username: str) -> pd.DataFrame:
    path = _training_file(username)
    if os.path.exists(path):
        return pd.read_csv(path, dtype={"narration": str, "category": str})
    return pd.DataFrame(columns=["narration", "amount", "category", "merchant"])


def save_user_examples(username: str, examples: pd.DataFrame) -> None:
    """Append confirmed (narration, amount, category) rows to the user's history."""
    os.makedirs(TRAINING_DIR, exist_ok=True)
    examples = examples[["narration", "amount", "category"]].copy()
    examples["merchant"] = examples["narration"].map(extract_merchant)
    combined = pd.concat([load_user_examples(username), examples], ignore_index=True)
    # keep the latest label for an identical narration
    combined = combined.drop_duplicates(subset=["narration"], keep="last")
    combined.to_csv(_training_file(username), index=False)


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------

class TransactionCategoriser:
    def __init__(self, categories: list[str]):
        self.categories = list(dict.fromkeys(list(categories) + [NOT_EXPENSE]))
        self.pipeline = None
        self.merchant_memory: dict[str, str] = {}

    def fit(self, user_examples: pd.DataFrame | None = None) -> "TransactionCategoriser":
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.linear_model import LogisticRegression
        from sklearn.pipeline import FeatureUnion, Pipeline

        seeds = seed_examples()
        seeds = seeds[seeds["category"].isin(self.categories)].copy()
        seeds["weight"] = 1.0
        frames = [seeds]
        if user_examples is not None and not user_examples.empty:
            user = user_examples[user_examples["category"].isin(self.categories)].copy()
            user["weight"] = USER_WEIGHT
            frames.append(user)
            # exact merchant -> category memory (latest label wins)
            for narration, category in zip(user["narration"], user["category"]):
                merchant = extract_merchant(narration)
                if merchant:
                    self.merchant_memory[merchant] = category
        data = pd.concat(frames, ignore_index=True)

        X = [features_text(n, a) for n, a in zip(data["narration"], data["amount"])]
        self.pipeline = Pipeline([
            ("features", FeatureUnion([
                ("words", TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True)),
                ("chars", TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5),
                                          sublinear_tf=True, min_df=1)),
            ])),
            ("clf", LogisticRegression(max_iter=2000, class_weight="balanced")),
        ])
        self.pipeline.fit(X, data["category"], clf__sample_weight=data["weight"].to_numpy())
        return self

    def predict(self, narrations, amounts) -> pd.DataFrame:
        """Returns a DataFrame with Category, Confidence (0-1) and Source."""
        narrations, amounts = list(narrations), list(amounts)
        X = [features_text(n, a) for n, a in zip(narrations, amounts)]
        probs = self.pipeline.predict_proba(X)
        classes = self.pipeline.classes_
        out = []
        for narration, row in zip(narrations, probs):
            merchant = extract_merchant(narration)
            if merchant in self.merchant_memory:
                out.append((self.merchant_memory[merchant], 1.0, "your history"))
            else:
                best = row.argmax()
                out.append((classes[best], float(row[best]), "model"))
        return pd.DataFrame(out, columns=["Category", "Confidence", "Source"])


def train_for_user(username: str, categories: list[str]) -> TransactionCategoriser:
    return TransactionCategoriser(categories).fit(load_user_examples(username))
