
from fastapi import FastAPI, UploadFile, File, Request, Form, HTTPException
from fastapi.responses import HTMLResponse, FileResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

import os
import uuid
import io
import sqlite3
import json
import datetime
import zipfile
import random
import smtplib
from email.message import EmailMessage

from groq import Groq
from nlp_engine import *

app = FastAPI()

templates = Jinja2Templates(directory="templates")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

ROLES_MATCH_FILE = os.path.join(BASE_DIR, "Roles_9.docx")
ROLES_KB_FILE = os.path.join(BASE_DIR, "Exact_110_Roles.docx")

UPLOAD_DIR = "stored_resumes"
os.makedirs(UPLOAD_DIR, exist_ok=True)

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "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").strip()
client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None

DB_PATH = "career_app.db"

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
SMTP_USER = "waseemakram44541@gmail.com"
SMTP_PASS = "qcoopcyhlvhkrpoi"
SMTP_FROM = "waseemakram44541@gmail.com"
SMTP_USE_SSL = False


# ---------------- DATABASE ---------------- #

def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    cur = conn.cursor()

    cur.execute("""
    CREATE TABLE IF NOT EXISTS users(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT UNIQUE,
        password TEXT,
        is_admin INTEGER
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS sessions (
        session_id TEXT PRIMARY KEY,
        user_id INTEGER,
        title TEXT,
        created_at TEXT,
        last_updated TEXT
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT,
        role TEXT,
        content TEXT
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS resumes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT,
        filename TEXT,
        filepath TEXT,
        roles_json TEXT,
        uploaded_at TEXT
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS otps (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT,
        purpose TEXT,
        otp_code TEXT,
        data_json TEXT,
        created_at TEXT,
        expires_at TEXT,
        verified INTEGER DEFAULT 0
    )
    """)

    conn.commit()

    table_columns = {}
    for table in ("users", "sessions", "messages", "resumes"):
        cur.execute(f"PRAGMA table_info({table})")
        table_columns[table] = {row["name"] for row in cur.fetchall()}

    if "is_admin" not in table_columns["users"]:
        cur.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER DEFAULT 0")
    if "password_change_count" not in table_columns["users"]:
        cur.execute("ALTER TABLE users ADD COLUMN password_change_count INTEGER DEFAULT 0")
    if "email_verified" not in table_columns["users"]:
        cur.execute("ALTER TABLE users ADD COLUMN email_verified INTEGER DEFAULT 0")

    if "title" not in table_columns["sessions"]:
        cur.execute("ALTER TABLE sessions ADD COLUMN title TEXT DEFAULT 'New Chat'")
    if "created_at" not in table_columns["sessions"]:
        cur.execute("ALTER TABLE sessions ADD COLUMN created_at TEXT")
    if "last_updated" not in table_columns["sessions"]:
        cur.execute("ALTER TABLE sessions ADD COLUMN last_updated TEXT")

    if "filepath" not in table_columns["resumes"]:
        cur.execute("ALTER TABLE resumes ADD COLUMN filepath TEXT")
    if "uploaded_at" not in table_columns["resumes"]:
        cur.execute("ALTER TABLE resumes ADD COLUMN uploaded_at TEXT")

    conn.commit()

    cur.execute("SELECT * FROM users WHERE email=?", ("admin@careerai.com",))
    admin = cur.fetchone()

    if not admin:
        cur.execute(
            "INSERT INTO users(email,password,is_admin,password_change_count,email_verified) VALUES(?,?,?,?,?)",
            ("admin@careerai.com", "admin123", 1, 0, 1)
        )
        conn.commit()

    conn.close()


init_db()


# ---------------- UTILS ---------------- #

def now_str():
    return str(datetime.datetime.now())


def make_otp_code():
    return str(random.randint(100000, 999999))


def add_minutes(dt: datetime.datetime, minutes: int):
    return dt + datetime.timedelta(minutes=minutes)


def send_email_otp(email: str, otp_code: str, purpose: str):
    if not (SMTP_HOST and SMTP_USER and SMTP_PASS and SMTP_FROM):
        return False, "SMTP not configured."

    subject = "CareerGPT OTP Verification"
    body = f"Your OTP for {purpose} is: {otp_code}. It expires in 10 minutes."

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = SMTP_FROM
    msg["To"] = email
    msg.set_content(body)

    try:
        smtp_cls = smtplib.SMTP_SSL if SMTP_USE_SSL else smtplib.SMTP
        with smtp_cls(SMTP_HOST, SMTP_PORT, timeout=20) as server:
            if not SMTP_USE_SSL:
                server.ehlo()
                server.starttls()
                server.ehlo()
            server.login(SMTP_USER, SMTP_PASS)
            server.send_message(msg)
        return True, "OTP sent"
    except smtplib.SMTPAuthenticationError:
        return False, "SMTP login failed. Check SMTP_USER, SMTP_PASS, and whether Gmail App Password is correct."
    except Exception as ex:
        return False, f"Failed to send OTP email: {str(ex)}"


def save_otp(email: str, purpose: str, otp_code: str, data_json: str = ""):
    conn = get_db()
    cur = conn.cursor()
    created = datetime.datetime.now()
    expires = add_minutes(created, 10)

    cur.execute("DELETE FROM otps WHERE email=? AND purpose=?", (email, purpose))
    cur.execute(
        """
        INSERT INTO otps (email, purpose, otp_code, data_json, created_at, expires_at, verified)
        VALUES (?, ?, ?, ?, ?, ?, 0)
        """,
        (email, purpose, otp_code, data_json, str(created), str(expires))
    )
    conn.commit()
    conn.close()


def verify_otp(email: str, purpose: str, otp_code: str):
    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        """
        SELECT * FROM otps
        WHERE email=? AND purpose=? AND otp_code=?
        ORDER BY id DESC LIMIT 1
        """,
        (email, purpose, otp_code)
    )

    row = cur.fetchone()
    if not row:
        conn.close()
        return False, None, "Invalid OTP"

    expires_at = datetime.datetime.fromisoformat(row["expires_at"])
    if datetime.datetime.now() > expires_at:
        conn.close()
        return False, None, "OTP expired"

    cur.execute("UPDATE otps SET verified=1 WHERE id=?", (row["id"],))
    conn.commit()
    conn.close()

    return True, row, "OTP verified"


# ---------------- AUTH HELPERS ---------------- #

def get_current_user(request: Request):
    user_id = request.cookies.get("user_id")
    if not user_id:
        return None

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id, email, is_admin FROM users WHERE id=?", (user_id,))
    user = cur.fetchone()
    conn.close()
    return user


def require_admin(request: Request):
    user = get_current_user(request)
    if not user or user["is_admin"] != 1:
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


# ---------------- LOGIN ---------------- #

@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return templates.TemplateResponse("login.html", {"request": request})


@app.post("/login")
def login(email: str = Form(...), password: str = Form(...)):
    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        "SELECT * FROM users WHERE email=? AND password=?",
        (email, password)
    )

    user = cur.fetchone()
    conn.close()

    if not user:
        return RedirectResponse("/login", status_code=303)

    if user["is_admin"] == 1:
        response = RedirectResponse("/admin", status_code=303)
        response.set_cookie("user_id", str(user["id"]))
        return response

    response = RedirectResponse("/", status_code=303)
    response.set_cookie("user_id", str(user["id"]))
    return response


@app.get("/logout")
def logout():
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie("user_id")
    return response


# ---------------- REGISTER (EMAIL OTP VERIFIED) ---------------- #

@app.get("/register", response_class=HTMLResponse)
def register_page(request: Request):
    return templates.TemplateResponse("register.html", {"request": request})


@app.post("/register/send_otp", response_class=HTMLResponse)
def register_send_otp(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    confirm_password: str = Form(...)
):
    if password != confirm_password:
        return templates.TemplateResponse("register.html", {"request": request, "error": "Passwords do not match."})

    if len(password.strip()) < 6:
        return templates.TemplateResponse("register.html", {"request": request, "error": "Password must be at least 6 characters."})

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id FROM users WHERE email=?", (email,))
    exists = cur.fetchone()
    conn.close()

    if exists:
        return templates.TemplateResponse("register.html", {"request": request, "error": "Email already registered."})

    otp = make_otp_code()
    ok, msg = send_email_otp(email, otp, "account registration")
    if not ok:
        return templates.TemplateResponse("register.html", {"request": request, "error": msg})

    save_otp(email, "register", otp, json.dumps({"password": password}))

    return templates.TemplateResponse(
        "register_verify.html",
        {"request": request, "email": email, "message": "OTP sent to your email."}
    )


@app.post("/register/verify_otp", response_class=HTMLResponse)
def register_verify_otp(request: Request, email: str = Form(...), otp: str = Form(...)):
    valid, row, msg = verify_otp(email, "register", otp)
    if not valid:
        return templates.TemplateResponse("register_verify.html", {"request": request, "email": email, "error": msg})

    payload = json.loads(row["data_json"]) if row and row["data_json"] else {}
    password = payload.get("password", "")

    if not password:
        return templates.TemplateResponse("register.html", {"request": request, "error": "Registration session missing. Try again."})

    conn = get_db()
    cur = conn.cursor()

    try:
        cur.execute(
            "INSERT INTO users(email,password,is_admin,password_change_count,email_verified) VALUES(?,?,?,?,?)",
            (email, password, 0, 0, 1)
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        return templates.TemplateResponse("register.html", {"request": request, "error": "Email already registered."})

    conn.close()
    return RedirectResponse("/login", status_code=303)


# ---------------- FORGOT PASSWORD (EMAIL OTP VERIFIED) ---------------- #

@app.get("/forgot_password", response_class=HTMLResponse)
def forgot_password_page(request: Request):
    return templates.TemplateResponse("forgot_password.html", {"request": request})


@app.post("/forgot_password/send_otp", response_class=HTMLResponse)
def forgot_password_send_otp(request: Request, email: str = Form(...)):
    conn = get_db()
    cur = conn.cursor()

    cur.execute("SELECT id FROM users WHERE email=?", (email,))
    user = cur.fetchone()
    conn.close()

    if not user:
        return templates.TemplateResponse("forgot_password.html", {"request": request, "error": "Email not found."})

    otp = make_otp_code()
    ok, msg = send_email_otp(email, otp, "password reset")
    if not ok:
        return templates.TemplateResponse("forgot_password.html", {"request": request, "error": msg})

    save_otp(email, "reset", otp)

    return templates.TemplateResponse(
        "forgot_password_verify.html",
        {"request": request, "email": email, "message": "OTP sent to your email."}
    )


@app.post("/forgot_password/verify_otp", response_class=HTMLResponse)
def forgot_password_verify_otp(
    request: Request,
    email: str = Form(...),
    otp: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...)
):
    if new_password != confirm_password:
        return templates.TemplateResponse("forgot_password_verify.html", {"request": request, "email": email, "error": "Passwords do not match."})

    if len(new_password.strip()) < 6:
        return templates.TemplateResponse("forgot_password_verify.html", {"request": request, "email": email, "error": "Password must be at least 6 characters."})

    valid, _, msg = verify_otp(email, "reset", otp)
    if not valid:
        return templates.TemplateResponse("forgot_password_verify.html", {"request": request, "email": email, "error": msg})

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "UPDATE users SET password=?, password_change_count=COALESCE(password_change_count,0)+1, email_verified=1 WHERE email=?",
        (new_password, email)
    )
    conn.commit()
    conn.close()

    return RedirectResponse("/login", status_code=303)


# ---------------- ADMIN PANEL ---------------- #

@app.get("/admin", response_class=HTMLResponse)
def admin_dashboard(request: Request):
    admin_user = require_admin(request)

    conn = get_db()
    cur = conn.cursor()

    cur.execute("""
    SELECT id, email, password,
           COALESCE(password_change_count,0) AS password_change_count
    FROM users
    WHERE is_admin=0
    ORDER BY id DESC
    """)
    users = cur.fetchall()

    cur.execute("""
    SELECT
        s.session_id,
        s.title,
        s.created_at,
        s.last_updated,
        u.email,
        COUNT(m.id) AS message_count
    FROM sessions s
    JOIN users u ON s.user_id = u.id
    LEFT JOIN messages m ON s.session_id = m.session_id
    GROUP BY s.session_id, s.title, s.created_at, s.last_updated, u.email
    ORDER BY s.last_updated DESC
    """)
    chats = cur.fetchall()

    conn.close()

    return templates.TemplateResponse(
        "admin.html",
        {
            "request": request,
            "users": users,
            "chats": chats,
            "admin_email": admin_user["email"]
        }
    )


@app.post("/admin_delete_user/{user_id}")
def admin_delete_user(request: Request, user_id: int):
    require_admin(request)

    conn = get_db()
    cur = conn.cursor()

    cur.execute("SELECT is_admin FROM users WHERE id=?", (user_id,))
    row = cur.fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="User not found")
    if row["is_admin"] == 1:
        conn.close()
        raise HTTPException(status_code=400, detail="Admin account cannot be deleted")

    cur.execute("SELECT session_id FROM sessions WHERE user_id=?", (user_id,))
    session_ids = [r["session_id"] for r in cur.fetchall()]

    for sid in session_ids:
        cur.execute("SELECT filepath FROM resumes WHERE session_id=?", (sid,))
        for f in cur.fetchall():
            path = f["filepath"]
            if path and os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass

        cur.execute("DELETE FROM messages WHERE session_id=?", (sid,))
        cur.execute("DELETE FROM resumes WHERE session_id=?", (sid,))

    cur.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    cur.execute("DELETE FROM otps WHERE email IN (SELECT email FROM users WHERE id=?)", (user_id,))
    cur.execute("DELETE FROM users WHERE id=?", (user_id,))

    conn.commit()
    conn.close()

    return RedirectResponse("/admin", status_code=303)


@app.get("/admin_chat_history/{session_id}")
def admin_chat_history(request: Request, session_id: str):
    require_admin(request)

    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        "SELECT role, content FROM messages WHERE session_id=? ORDER BY id",
        (session_id,)
    )
    history = [{"role": r["role"], "content": r["content"]} for r in cur.fetchall()]

    cur.execute(
        "SELECT id, filename, roles_json FROM resumes WHERE session_id=? ORDER BY uploaded_at",
        (session_id,)
    )
    resumes = []
    for r in cur.fetchall():
        resumes.append({
            "id": r["id"],
            "filename": r["filename"],
            "roles": json.loads(r["roles_json"]) if r["roles_json"] else []
        })

    conn.close()

    return {
        "history": history,
        "resumes": resumes
    }


@app.get("/admin_login_user/{user_id}")
def admin_login_user(request: Request, user_id: int):
    require_admin(request)

    response = RedirectResponse("/", status_code=303)
    response.set_cookie("user_id", str(user_id))
    return response


# ---------------- HOME ---------------- #

@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    user_id = request.cookies.get("user_id")

    if not user_id:
        return RedirectResponse("/login", status_code=303)

    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        "SELECT session_id FROM sessions WHERE user_id=? ORDER BY last_updated DESC LIMIT 1",
        (user_id,)
    )
    row = cur.fetchone()

    if row:
        session_id = row["session_id"]
    else:
        session_id = str(uuid.uuid4())
        now = now_str()
        cur.execute(
            "INSERT INTO sessions (session_id, user_id, title, created_at, last_updated) VALUES (?, ?, ?, ?, ?)",
            (session_id, user_id, "New Chat", now, now)
        )
        conn.commit()

    conn.close()

    return templates.TemplateResponse(
        "index.html",
        {"request": request, "session_id": session_id}
    )


@app.get("/new_chat")
def new_chat(request: Request):
    user_id = request.cookies.get("user_id")
    if not user_id:
        raise HTTPException(status_code=401, detail="Please login first.")

    session_id = str(uuid.uuid4())
    now = now_str()

    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        "INSERT INTO sessions (session_id, user_id, title, created_at, last_updated) VALUES (?, ?, ?, ?, ?)",
        (session_id, user_id, "New Chat", now, now)
    )

    conn.commit()
    conn.close()

    return {"session_id": session_id}


@app.delete("/chat/{session_id}")
def delete_chat(session_id: str, request: Request):
    user_id = request.cookies.get("user_id")
    if not user_id:
        raise HTTPException(status_code=401, detail="Please login first.")

    conn = get_db()
    cur = conn.cursor()

    cur.execute("SELECT user_id FROM sessions WHERE session_id=?", (session_id,))
    row = cur.fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Chat not found")

    if str(row["user_id"]) != str(user_id):
        conn.close()
        raise HTTPException(status_code=403, detail="Not allowed")

    cur.execute("SELECT filepath FROM resumes WHERE session_id=?", (session_id,))
    for f in cur.fetchall():
        path = f["filepath"]
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass

    cur.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
    cur.execute("DELETE FROM resumes WHERE session_id=?", (session_id,))
    cur.execute("DELETE FROM sessions WHERE session_id=?", (session_id,))

    conn.commit()
    conn.close()

    return {"ok": True}


# ---------------- RESUME PROCESSING ---------------- #

def process_resume(file):
    resume_text = read_resume(file)

    if not resume_text:
        return []

    resume_text = resume_text * 2
    resume_clean = preprocess_text(resume_text)

    roles_for_match = extract_roles_for_matching(ROLES_MATCH_FILE)
    role_kb = extract_role_knowledge(ROLES_KB_FILE)

    for r in roles_for_match:
        roles_for_match[r] = preprocess_text(
            apply_category_weights(roles_for_match[r])
        )

    results = match_resume(resume_clean, roles_for_match)
    results = sorted(results, key=lambda x: x[1], reverse=True)

    top_roles = results[:5]
    if not top_roles:
        return []

    max_score = top_roles[0][1]
    if max_score <= 0:
        max_score = 1.0

    output_data = []
    rank = 1

    for role, score in top_roles:
        best_title, best_details = find_best_role_match(role, role_kb)

        output_data.append({
            "rank": rank,
            "title": best_title,
            "score": round((score / max_score) * 100, 2),
            "description": best_details
        })

        rank += 1

    return output_data


# ---------------- UPLOAD RESUME ---------------- #

@app.post("/upload")
async def upload_resume(request: Request, file: UploadFile = File(...)):
    session_id = request.query_params.get("session_id")

    conn = get_db()
    cur = conn.cursor()

    filename = file.filename
    contents = await file.read()

    if filename.endswith(".zip"):
        batch_results = []

        with zipfile.ZipFile(io.BytesIO(contents)) as z:
            for name in z.namelist():
                if name.endswith(".pdf") or name.endswith(".docx"):
                    file_data = z.read(name)

                    temp_file = UploadFile(
                        filename=name,
                        file=io.BytesIO(file_data)
                    )

                    roles = process_resume(temp_file)

                    batch_results.append({
                        "resume_name": name,
                        "roles": roles
                    })

        cur.execute(
            "UPDATE sessions SET title=?, last_updated=? WHERE session_id=?",
            ("Batch Upload", now_str(), session_id)
        )

        conn.commit()
        conn.close()
        return {"batch_results": batch_results}

    file_id = str(uuid.uuid4())
    save_path = os.path.join(UPLOAD_DIR, file_id + "_" + filename)

    with open(save_path, "wb") as f:
        f.write(contents)

    temp_file = UploadFile(filename=filename, file=io.BytesIO(contents))
    roles = process_resume(temp_file)

    cur.execute(
        "INSERT INTO resumes (session_id, filename, filepath, roles_json, uploaded_at) VALUES (?, ?, ?, ?, ?)",
        (session_id, filename, save_path, json.dumps(roles), now_str())
    )

    clean_title = os.path.splitext(filename)[0]
    clean_title = clean_title.replace("_", " ").replace("-", " ")

    cur.execute(
        "UPDATE sessions SET title=?, last_updated=? WHERE session_id=?",
        (clean_title, now_str(), session_id)
    )

    conn.commit()
    conn.close()

    return {"results": roles}


# ---------------- RESUME DOWNLOAD ---------------- #

@app.get("/download_resume/{resume_id}")
def download_resume(resume_id: int):
    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        "SELECT filepath, filename FROM resumes WHERE id=?",
        (resume_id,)
    )

    row = cur.fetchone()
    conn.close()

    if not row:
        raise HTTPException(status_code=404, detail="Resume not found.")
    if not os.path.exists(row["filepath"]):
        raise HTTPException(status_code=404, detail="Resume file missing.")

    return FileResponse(path=row["filepath"], filename=row["filename"])


@app.get("/view_resume/{resume_id}")
def view_resume(resume_id: int):
    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        "SELECT filepath FROM resumes WHERE id=?",
        (resume_id,)
    )

    row = cur.fetchone()
    conn.close()

    if not row:
        raise HTTPException(status_code=404, detail="Resume not found.")
    if not os.path.exists(row["filepath"]):
        raise HTTPException(status_code=404, detail="Resume file missing.")

    return FileResponse(path=row["filepath"], media_type="application/pdf")


# ---------------- CHAT ---------------- #

@app.post("/chat")
async def chat_ai(data: dict):
    if client is None:
        return {"reply": "Groq API key is missing. Set GROQ_API_KEY in your environment."}

    session_id = data.get("session_id")
    user_message = data.get("message")

    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        "SELECT roles_json FROM resumes WHERE session_id=? ORDER BY id DESC LIMIT 1",
        (session_id,)
    )

    row = cur.fetchone()

    if not row:
        conn.close()
        return {"reply": "Please upload a resume first."}

    roles = json.loads(row["roles_json"])

    role_context = ""
    for r in roles:
        role_context += f"""
Role Title: {r['title']}
Suitability Score: {r['score']}%
Role Description: {r['description']}
"""

    system_prompt = f"""
You are a professional AI Career Advisor.

Use the role suggestions below to answer the user's question.

{role_context}
"""

    response = client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        temperature=0.6,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message}
        ]
    )

    reply = response.choices[0].message.content

    cur.execute(
        "INSERT INTO messages (session_id, role, content) VALUES (?, ?, ?)",
        (session_id, "user", user_message)
    )

    cur.execute(
        "INSERT INTO messages (session_id, role, content) VALUES (?, ?, ?)",
        (session_id, "assistant", reply)
    )

    cur.execute(
        "UPDATE sessions SET last_updated=? WHERE session_id=?",
        (now_str(), session_id)
    )

    conn.commit()
    conn.close()

    return {"reply": reply}


# ---------------- CHAT HISTORY ---------------- #

@app.get("/chat_list")
def chat_list(request: Request):
    user_id = request.cookies.get("user_id")

    conn = get_db()
    cur = conn.cursor()

    cur.execute("""
    SELECT session_id, COALESCE(NULLIF(title,''),'New Chat') AS title
    FROM sessions
    WHERE user_id=?
    ORDER BY last_updated DESC
    """, (user_id,))

    rows = cur.fetchall()
    conn.close()

    return {r["session_id"]: r["title"] for r in rows}


@app.get("/chat_history/{session_id}")
def get_chat_history(session_id: str):
    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        "SELECT role, content FROM messages WHERE session_id=? ORDER BY id",
        (session_id,)
    )

    history = [{"role": r["role"], "content": r["content"]} for r in cur.fetchall()]

    cur.execute(
        "SELECT id, filename, roles_json FROM resumes WHERE session_id=? ORDER BY uploaded_at",
        (session_id,)
    )

    resumes = []

    for r in cur.fetchall():
        resumes.append({
            "id": r["id"],
            "filename": r["filename"],
            "roles": json.loads(r["roles_json"])
        })

    conn.close()

    return {
        "history": history,
        "resumes": resumes
    }
