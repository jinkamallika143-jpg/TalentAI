import os, re, sqlite3, json, threading, queue, uuid
from datetime import datetime
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

# Optional AWS SDK. The app works locally without AWS credentials.
try:
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError
except ImportError:
    boto3 = None
    BotoCoreError = ClientError = Exception

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)
ALLOWED_EXTENSIONS = {"txt", "pdf", "docx"}
SECRET_KEY = os.environ.get("FLASK_SECRET_KEY")
if not SECRET_KEY:
    # Set FLASK_SECRET_KEY in production. This fallback is for local development only.
    SECRET_KEY = "local-dev-only-change-this-secret"

app = Flask(__name__)
app.secret_key = SECRET_KEY
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
app.config["UPLOAD_FOLDER"] = UPLOAD_DIR

DB_PATH = os.environ.get("DATABASE_PATH", os.path.join(BASE_DIR, "talentai.db"))
EVENT_QUEUE = queue.Queue()
_worker_started = False
_worker_lock = threading.Lock()

PRODUCTS = [
    {"id": 1, "name": "Starter Talent Scan", "description": "Extract candidate skills and experience from up to 25 resumes.", "price": 499},
    {"id": 2, "name": "Smart Matching Pack", "description": "Match candidate profiles against job descriptions.", "price": 999},
    {"id": 3, "name": "Recruiter Pro", "description": "Advanced pipeline insights and priority processing.", "price": 1999},
]

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users(
          id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
          email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS candidates(
          id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, filename TEXT NOT NULL,
          extracted_text TEXT, skills TEXT, status TEXT NOT NULL,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS orders(
          id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, items TEXT NOT NULL,
          total INTEGER NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL
        );
        """)

def publish_sns(subject, message):
    topic_arn = os.environ.get("AWS_SNS_TOPIC_ARN")
    region = os.environ.get("AWS_REGION", "ap-south-1")
    if not (boto3 and topic_arn):
        return
    try:
        boto3.client("sns", region_name=region).publish(
            TopicArn=topic_arn, Subject=subject[:100], Message=message
        )
    except Exception as exc:
        app.logger.warning("SNS publish failed: %s", exc)

def persist_event(event):
    """Persist event payload to DynamoDB when configured; otherwise log it."""
    table_name = os.environ.get("DYNAMODB_EVENTS_TABLE")
    region = os.environ.get("AWS_REGION", "ap-south-1")
    if boto3 and table_name:
        try:
            table = boto3.resource("dynamodb", region_name=region).Table(table_name)
            table.put_item(Item={
                "event_id": str(uuid.uuid4()),
                "event_type": event["type"],
                "created_at": datetime.utcnow().isoformat(),
                "payload": json.dumps(event["data"])
            })
        except Exception as exc:
            app.logger.warning("DynamoDB event write failed: %s", exc)
    app.logger.info("EVENT %s", json.dumps(event))

def event_worker():
    while True:
        event = EVENT_QUEUE.get()
        try:
            persist_event(event)
            publish_sns(event["type"], json.dumps(event["data"]))
            if event["type"] == "candidate.uploaded":
                process_candidate(event["data"]["candidate_id"])
        except Exception:
            app.logger.exception("Event processing failed")
        finally:
            EVENT_QUEUE.task_done()

def emit_event(event_type, data):
    EVENT_QUEUE.put({"type": event_type, "data": data})

def extract_text(path, ext):
    if ext == "txt":
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    if ext == "pdf":
        try:
            from pypdf import PdfReader
            return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
        except Exception:
            return ""
    if ext == "docx":
        try:
            from docx import Document
            return "\n".join(p.text for p in Document(path).paragraphs)
        except Exception:
            return ""
    return ""

SKILL_TERMS = ["python", "java", "javascript", "typescript", "sql", "mysql", "aws",
               "docker", "kubernetes", "flask", "django", "react", "node.js",
               "machine learning", "deep learning", "nlp", "llm", "generative ai",
               "data analysis", "excel", "communication", "leadership", "html", "css"]

def process_candidate(candidate_id):
    with db() as con:
        row = con.execute("SELECT filename FROM candidates WHERE id=?", (candidate_id,)).fetchone()
    if not row:
        return
    path = os.path.join(UPLOAD_DIR, row["filename"])
    ext = row["filename"].rsplit(".", 1)[-1].lower()
    content = extract_text(path, ext)
    lower = content.lower()
    skills = sorted({term for term in SKILL_TERMS if term in lower})
    with db() as con:
        con.execute("UPDATE candidates SET extracted_text=?, skills=?, status=? WHERE id=?",
                    (content[:30000], json.dumps(skills), "Processed" if content else "Uploaded - text extraction unavailable", candidate_id))
    emit_event("candidate.extracted", {"candidate_id": candidate_id, "skills": skills})

def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in to continue.", "warning")
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper

@app.before_request
def ensure_runtime_started():
    global _worker_started
    init_db()
    if not _worker_started:
        with _worker_lock:
            if not _worker_started:
                threading.Thread(target=event_worker, daemon=True).start()
                _worker_started = True

@app.context_processor
def common_context():
    return {"cart_count": sum(session.get("cart", {}).values())}

@app.template_filter("from_json")
def from_json_filter(value):
    try:
        return json.loads(value or "[]")
    except (TypeError, ValueError):
        return []

@app.route("/")
def home():
    return render_template("home.html", products=PRODUCTS)

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not name or not email or len(password) < 8:
            flash("Enter your name, a valid email and a password of at least 8 characters.", "danger")
        else:
            try:
                with db() as con:
                    con.execute("INSERT INTO users(name,email,password_hash,created_at) VALUES(?,?,?,?)",
                                (name, email, generate_password_hash(password), datetime.utcnow().isoformat()))
                flash("Account created. Please log in.", "success")
                return redirect(url_for("login"))
            except sqlite3.IntegrityError:
                flash("An account with that email already exists.", "danger")
    return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        with db() as con:
            user = con.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            session["user_name"] = user["name"]
            session["cart"] = {}
            return redirect(url_for("dashboard"))
        flash("Incorrect email or password.", "danger")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("home"))

@app.route("/dashboard")
@login_required
def dashboard():
    with db() as con:
        candidates = con.execute("SELECT * FROM candidates WHERE user_id=? ORDER BY created_at DESC", (session["user_id"],)).fetchall()
        orders = con.execute("SELECT * FROM orders WHERE user_id=? ORDER BY created_at DESC LIMIT 5", (session["user_id"],)).fetchall()
    return render_template("dashboard.html", candidates=candidates, orders=orders)

@app.route("/upload", methods=["GET", "POST"])
@login_required
def upload():
    if request.method == "POST":
        file = request.files.get("resume")
        if not file or not file.filename:
            flash("Choose a resume file first.", "danger")
            return redirect(url_for("upload"))
        safe = secure_filename(file.filename)
        ext = safe.rsplit(".", 1)[-1].lower() if "." in safe else ""
        if ext not in ALLOWED_EXTENSIONS:
            flash("Allowed formats: TXT, PDF and DOCX.", "danger")
            return redirect(url_for("upload"))
        candidate_id = str(uuid.uuid4())
        stored = candidate_id + "." + ext
        file.save(os.path.join(UPLOAD_DIR, stored))
        with db() as con:
            con.execute("INSERT INTO candidates(id,user_id,filename,extracted_text,skills,status,created_at) VALUES(?,?,?,?,?,?,?)",
                        (candidate_id, session["user_id"], stored, "", "[]", "Queued", datetime.utcnow().isoformat()))
        emit_event("candidate.uploaded", {"candidate_id": candidate_id, "user_id": session["user_id"]})
        flash("Resume uploaded. Extraction is running in the background.", "success")
        return redirect(url_for("dashboard"))
    return render_template("upload.html")

@app.route("/candidates")
@login_required
def candidates():
    with db() as con:
        rows = con.execute("SELECT * FROM candidates WHERE user_id=? ORDER BY created_at DESC", (session["user_id"],)).fetchall()
    return render_template("candidates.html", candidates=rows)

@app.route("/products")
def products():
    return render_template("products.html", products=PRODUCTS)

@app.route("/cart/add/<int:product_id>", methods=["POST"])
@login_required
def add_to_cart(product_id):
    if product_id not in [p["id"] for p in PRODUCTS]:
        flash("Product not found.", "danger")
    else:
        cart = session.get("cart", {})
        key = str(product_id)
        cart[key] = cart.get(key, 0) + 1
        session["cart"] = cart
        flash("Added to cart.", "success")
    return redirect(request.referrer or url_for("products"))

@app.route("/cart")
@login_required
def cart():
    cart_data = session.get("cart", {})
    items = [{"product": next(p for p in PRODUCTS if p["id"] == int(pid)), "qty": qty}
             for pid, qty in cart_data.items() if int(pid) in [p["id"] for p in PRODUCTS]]
    total = sum(x["product"]["price"] * x["qty"] for x in items)
    return render_template("cart.html", items=items, total=total)

@app.route("/cart/update", methods=["POST"])
@login_required
def update_cart():
    new_cart = {}
    for key, value in request.form.items():
        if key.startswith("qty_"):
            try:
                pid, qty = int(key[4:]), max(0, min(20, int(value)))
                if pid in [p["id"] for p in PRODUCTS] and qty:
                    new_cart[str(pid)] = qty
            except ValueError:
                pass
    session["cart"] = new_cart
    return redirect(url_for("cart"))

@app.route("/checkout", methods=["GET", "POST"])
@login_required
def checkout():
    cart_data = session.get("cart", {})
    items = [{"product": next(p for p in PRODUCTS if p["id"] == int(pid)), "qty": qty}
             for pid, qty in cart_data.items() if int(pid) in [p["id"] for p in PRODUCTS]]
    total = sum(x["product"]["price"] * x["qty"] for x in items)
    if not items:
        flash("Your cart is empty.", "warning")
        return redirect(url_for("products"))
    if request.method == "POST":
        order_id = str(uuid.uuid4())[:8].upper()
        snapshot = [{"id": x["product"]["id"], "name": x["product"]["name"], "qty": x["qty"], "price": x["product"]["price"]} for x in items]
        with db() as con:
            con.execute("INSERT INTO orders(id,user_id,items,total,status,created_at) VALUES(?,?,?,?,?,?)",
                        (order_id, session["user_id"], json.dumps(snapshot), total, "Confirmed (demo)", datetime.utcnow().isoformat()))
        session["cart"] = {}
        emit_event("order.created", {"order_id": order_id, "user_id": session["user_id"], "total": total})
        return redirect(url_for("order_detail", order_id=order_id))
    return render_template("checkout.html", items=items, total=total)

@app.route("/orders")
@login_required
def orders():
    with db() as con:
        rows = con.execute("SELECT * FROM orders WHERE user_id=? ORDER BY created_at DESC", (session["user_id"],)).fetchall()
    return render_template("orders.html", orders=rows)

@app.route("/orders/<order_id>")
@login_required
def order_detail(order_id):
    with db() as con:
        order = con.execute("SELECT * FROM orders WHERE id=? AND user_id=?", (order_id, session["user_id"])).fetchone()
    if not order:
        flash("Order not found.", "danger")
        return redirect(url_for("orders"))
    return render_template("order_detail.html", order=order, items=json.loads(order["items"]))

@app.route("/health")
def health():
    return jsonify({"status": "ok", "service": "Talent AI"})

if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
