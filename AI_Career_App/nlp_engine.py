# nlp_engine.py
import re
import docx
import nltk

from nltk.corpus import stopwords
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from PyPDF2 import PdfReader
from docx import Document


def ensure_stopwords_available():
    try:
        stopwords.words("english")
    except LookupError:
        # Keep startup resilient even when internet is unavailable.
        nltk.download("stopwords", quiet=True)


ensure_stopwords_available()

CATEGORY_WEIGHTS = {
    "degree": 1.0,
    "courses": 1.2,
    "certifications": 1.5,
    "skills": 2.0,
    "tools": 1.3,
    "internship": 2.5,
    "soft skills": 0.8
}


def read_docx_paragraphs(path):

    doc = docx.Document(path)

    return [p.text.strip() for p in doc.paragraphs if p.text.strip()]


def read_resume(upload_file):

    if upload_file.filename.endswith(".pdf"):

        reader = PdfReader(upload_file.file)

        text = ""

        for page in reader.pages:

            if page.extract_text():

                text += page.extract_text() + " "

        return text

    elif upload_file.filename.endswith(".docx"):

        doc = Document(upload_file.file)

        return " ".join([p.text for p in doc.paragraphs])

    return ""


def preprocess_text(text):

    text = text.lower()

    text = re.sub(r"[^a-zA-Z ]", " ", text)

    stop_words = set(stopwords.words("english")) - {
        "management",
        "analysis",
        "experience",
        "system",
        "skills"
    }

    return " ".join(w for w in text.split() if w not in stop_words)


def extract_roles_for_matching(path):

    paras = read_docx_paragraphs(path)

    roles = {}

    current = None

    for p in paras:

        if re.match(r"^\d+\s*\.\s+.+", p):

            current = p

            roles[current] = ""

        elif current:

            roles[current] += " " + p

    return roles


def extract_role_knowledge(path):

    paras = read_docx_paragraphs(path)

    kb = {}

    current_title = None

    for p in paras:

        p = p.strip()

        if re.match(r"^[A-Za-z\s\-\/]+$", p) and len(p.split()) <= 6:

            current_title = p

            kb[current_title] = ""

        elif current_title:

            kb[current_title] += "\n" + p

    return kb


def apply_category_weights(text):

    boosted = ""

    for cat, weight in CATEGORY_WEIGHTS.items():

        pattern = rf"{cat}.*?(?=(degree|courses|certifications|skills|tools|internship|soft skills|$))"

        match = re.search(pattern, text, re.I | re.S)

        if match:

            boosted += (" " + match.group()) * max(1, int(weight * 2))

    return boosted


def match_resume(resume, roles):

    docs = [resume] + list(roles.values())

    names = list(roles.keys())

    vectorizer = TfidfVectorizer(ngram_range=(1, 2))

    tfidf = vectorizer.fit_transform(docs)

    sims = cosine_similarity(tfidf[0:1], tfidf[1:])[0]

    return list(zip(names, sims))


def find_best_role_match(output_role, role_kb):

    titles = list(role_kb.keys())

    docs = [preprocess_text(output_role)] + [preprocess_text(t) for t in titles]

    vectorizer = TfidfVectorizer(ngram_range=(1, 2))

    tfidf = vectorizer.fit_transform(docs)

    sims = cosine_similarity(tfidf[0:1], tfidf[1:])[0]

    best_index = sims.argmax()

    return titles[best_index], role_kb[titles[best_index]]
