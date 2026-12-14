import pandas as pd
import os
import re
import math

#the machine learning bit. it guesses a category for every transaction in a statement.
#1. the narration gets cleaned down to the merchant, how it was paid, the upi handle and roughly how much.
#   ref numbers and the ***** bits change every time so they only confuse it.
#2. tf-idf turns that into numbers, on whole words and on 3-5 letter pieces. the pieces help when ocr misreads
#   a letter or hdfc cuts a name short ("BHARTI AIRTEL LIMITE").
#3. logistic regression picks the category and says how sure it is.
#it starts from the examples below and then learns from whatever the user picks on the import page.

NOT_EXPENSE = "Not an expense"
DEFAULT_CATEGORIES = ["Food", "Shopping", "Utilities", "Transport", "Other"] #same as personalise.DEFAULT_CATEGORIES.
TRAINING_DIR = "customisation/training"
USER_WEIGHT = 5.0 #one of the user's own picks counts as much as 5 built in examples.

#how the money was paid, from the start of the narration.
CHANNELS = [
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

def tidy(narration):
    text = str(narration or "").upper()
    text = re.sub(r"^[\[\]|!(]+", "", text) #ocr junk before the first word.
    text = re.sub(r"[*#%]+[\s*#%A-Z0-9]*?(?=@)", "*", text) #the masked part of the upi id, ocr turns the *s into all sorts.
    text = re.sub(r"\s+", " ", text).strip()
    return text

def channel(narration):
    text = tidy(narration)
    for (name, pattern) in CHANNELS:
        if re.search(pattern, text):
            return name
    return "OTHER"

def title(name):
    name = re.sub(r"[^A-Z0-9&.' ]", " ", name.upper())
    name = re.sub(r"\s+", " ", name).strip()
    return name.title()[:40]

def extract_merchant(narration):
    #who the money went to, pulled out of the narration. used for the notes column too.
    text = tidy(narration)
    if not text:
        return ""

    found = re.match(r"^(?:REV-)?UPI\W*L?(?:AUTOPAY-)?(.+)", text) #UPI-BLINKIT-****PAYU@HDFCBANK-...
    if found:
        name = re.split(r"-|@|\*", found.group(1).strip())[0]
        return title(name)

    found = re.match(r"^(?:NEFT|RTGS)\s*(?:CR|DR)?-?[A-Z]{4}[0O][A-Z0-9]{6}-(.+?)(?:-|$)", text) #RTGS CR-CITI0100000-NAME-... ([0O] because ocr reads the 0 as O.)
    if found:
        return title(found.group(1))

    found = re.match(r"^IMPS-\d+-(.+?)(?:-|$)", text)
    if found:
        return title(found.group(1))

    found = re.match(r"^ACH\s*[DC]?-\s*(.+?)(?:-|$)", text) #ACH D- NAME-...
    if found:
        return title(found.group(1))

    found = re.match(r"^(?:POS|ME DC SI|CRV POS)\s+[0-9X*]+\s+(.+)", text) #POS 4598XXXXXXXX1234 SHOP NAME
    if found:
        return title(re.sub(r"\b(POS DEBIT|POS)\b.*$", "", found.group(1)))

    if re.match(r"^(ATW|NWD|EAW|ATM)", text):
        return "ATM Withdrawal"

    found = re.search(r"/(?:RAZP|PAYU|BILLDESK)\s*([A-Z0-9]+)", text) #XXXXX/RAZPZERODHABROKINGLI
    if found:
        return title(found.group(1))

    return title(re.split(r"\s*-\s*|/", text)[0])

def amount_size(amount):
    if amount is None or pd.isna(amount) or amount <= 0:
        return "amt0"
    return f"amt{min(int(math.log10(amount)), 7)}" #amt2 is 100-999, amt5 is 1 lakh+ etc.

def upi_handle(narration):
    #the bit after @ in the upi id. people pay from their own app (ybl, ibl, okaxis...), shops collect through payu, razorpay etc.
    found = re.search(r"@\s*([A-Z]+)", tidy(narration))
    if found:
        return found.group(1).lower()
    return "none"

def features_text(narration, amount):
    #what the model actually reads.
    text = tidy(narration)
    words = re.sub(r"[A-Z]{4}[0O][A-Z0-9]{6}", " ", text) #ifsc codes.
    words = re.sub(r"\S*@\S*", " ", words) #upi ids.
    words = re.sub(r"\d{4,}", " ", words) #ref numbers, phone numbers.
    words = re.sub(r"[^A-Z ]", " ", words)
    words = re.sub(r"\b(UPI|UPIINTENT|HDFCBANK|HDFC|MERUPI|PAYTM|SENT|USING|PAY|VIA|TO)\b", " ", words) #in almost every narration, so they say nothing.
    words = re.sub(r"\s+", " ", words).strip().lower()
    return (f"{words} {extract_merchant(narration).lower()} chan_{channel(narration).lower()} "
            f"vpa_{upi_handle(narration)} {amount_size(amount)}")

#built in examples, so it works before the user has taught it anything.
#shops usually collect through a payment gateway, people use their own app's handle (ybl - phonepe, okaxis/oksbi - google pay).
SHOP_TEMPLATES = [
    ("UPI-{m}-********PAYU@HDFCBANK-HDFC0MERUPI-132230597255-UPIINTENT", [150, 600, 2400]),
    ("UPI-{m}-*******RZP@HDFCBANK-HDFC0MERUPI-132542449184-PAY VIA RAZORPAY", [300, 1200]),
    ("UPI-{m}-**********6783@PTYBL-YESB0PTMUPI-132428679648-UPI", [450]),
    ("POS 4598XXXXXXXX1234 {m}", [800, 3500]),
    ("ACH D- {m}-481847153", [5000]),
]
PERSON_TEMPLATES = [
    ("UPI-{m}-******7702@YBL-SBIN0001234-132404422556-UPI", [50, 200, 1500]),
    ("UPI-{m}-*****7473@IBL-PUNB0197410-132368255415-UPI", [100, 500]),
    ("UPI-{m}-*****9921@OKAXIS-UTIB0000123-132368255415-UPI", [80, 2000]),
    ("UPI-{m}-*****9921@OKSBI-SBIN0006430-132368255415-UPI", [300]),
]
PEOPLE = ["RAJU", "RAMESH KUMAR", "PRIYA SHARMA", "ANIL SO MOHAN", "SURESH", "LAKSHMI DEVI",
          "MOHAMMED IRFAN", "VIKRAM SINGH", "POOJA", "KAVITA SO RAM", "SANJAY YADAV"] #made up names, so person to person payments have examples.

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
    "Other": sorted(PEOPLE) + ["ATM", "CASH", "DONATION", "TEMPLE", "CHARITY",
                               "LIC OF INDIA", "INSURANCE PREMIUM", "BAJAJ FINANCE", "HOME LOAN EMI"],
}

def seed_examples():
    rows = []
    for category in SEED_MERCHANTS:
        for merchant in SEED_MERCHANTS[category]:
            if merchant in PEOPLE:
                templates = PERSON_TEMPLATES
            else:
                templates = SHOP_TEMPLATES
            for (template, amounts) in templates:
                for amount in amounts:
                    rows.append({"narration": template.format(m = merchant), "amount": amount, "category": category})
    #big transfers to brokers or your own account are not spending.
    for narration in ["TVZGBT2VE1BAUM/RAZPZERODHABROKINGLI", "TVZMPXPQNAKGCR/RAZPBSEINDIACOM",
                      "NEFT DR-ICIC0000001-OWN ACCOUNT-NETBANK", "IB FUNDS TRANSFER DR-SELF"]:
        for amount in [100000, 600000, 1000000]:
            rows.append({"narration": narration, "amount": amount, "category": NOT_EXPENSE})
    return pd.DataFrame(rows)

#what the user picked last time, one file per user like expenses/ and customisation/categories/.

def training_file(username):
    return f"{TRAINING_DIR}/{username}.csv"

def load_user_examples(username):
    if os.path.exists(training_file(username)):
        return pd.read_csv(training_file(username), dtype = {"narration": str, "category": str})
    return pd.DataFrame(columns = ["narration", "amount", "category", "merchant"])

def save_user_examples(username, examples):
    os.makedirs(TRAINING_DIR, exist_ok = True) #exist_ok, so it doesn't crash after the first import.
    examples = examples[["narration", "amount", "category"]].copy()
    examples["merchant"] = examples["narration"].map(extract_merchant)
    df = pd.concat([load_user_examples(username), examples], ignore_index = True)
    df = df.drop_duplicates(subset = ["narration"], keep = "last") #same narration twice, keep the newest pick.
    df.to_csv(training_file(username), index = False)

def train(categories, user_examples = None):
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import FeatureUnion, Pipeline

    categories = list(categories) + [NOT_EXPENSE]
    seeds = seed_examples()
    seeds = seeds[seeds["category"].isin(categories)].copy()
    seeds["weight"] = 1.0
    data = [seeds]
    memory = {} #merchant -> the category the user last gave it.
    if user_examples is not None and not user_examples.empty:
        user = user_examples[user_examples["category"].isin(categories)].copy() #a category deleted on the personalise page is dropped.
        user["weight"] = USER_WEIGHT
        data.append(user)
        for i in user.index:
            merchant = extract_merchant(user.at[i, "narration"])
            if merchant:
                memory[merchant] = user.at[i, "category"]
    data = pd.concat(data, ignore_index = True)

    x = [features_text(data.at[i, "narration"], data.at[i, "amount"]) for i in data.index]
    pipeline = Pipeline([
        ("features", FeatureUnion([
            ("words", TfidfVectorizer(ngram_range = (1, 2), sublinear_tf = True)),
            ("chars", TfidfVectorizer(analyzer = "char_wb", ngram_range = (3, 5), sublinear_tf = True)), #the 3-5 letter pieces.
        ])),
        ("clf", LogisticRegression(max_iter = 2000, class_weight = "balanced")), #balanced, so the categories with fewer examples still get picked.
    ])
    pipeline.fit(x, data["category"], clf__sample_weight = data["weight"].to_numpy())
    return (pipeline, memory)

def train_for_user(username, categories):
    return train(categories, load_user_examples(username))

def predict(model, narrations, amounts):
    #gives back category, confidence (0-1) and where the guess came from.
    (pipeline, memory) = model
    narrations = list(narrations)
    amounts = list(amounts)
    x = [features_text(narrations[i], amounts[i]) for i in range(len(narrations))]
    probabilities = pipeline.predict_proba(x)
    results = []
    for i in range(len(narrations)):
        merchant = extract_merchant(narrations[i])
        if merchant in memory: #the user has categorised this merchant before, so just use that.
            results.append((memory[merchant], 1.0, "your history"))
        else:
            best = probabilities[i].argmax()
            results.append((pipeline.classes_[best], float(probabilities[i][best]), "model"))
    return pd.DataFrame(results, columns = ["Category", "Confidence", "Source"])
