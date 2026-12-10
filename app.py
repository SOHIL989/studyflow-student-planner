import os
import sqlite3
from datetime import date, datetime, timedelta
from functools import wraps
from io import BytesIO

from flask import (
    Flask, render_template, request, redirect, url_for, session,
    flash, abort, send_file
)
from werkzeug.security import generate_password_hash, check_password_hash
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "studyflow-development-key-change-this")
DATABASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "planner.db")


def get_db():
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    conn = get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)

    # Keep the original tables and their existing columns.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            subject TEXT NOT NULL,
            due_date TEXT NOT NULL,
            priority TEXT NOT NULL,
            completed INTEGER DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS exams (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subject TEXT NOT NULL,
            exam_date TEXT NOT NULL,
            notes TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subject TEXT NOT NULL,
            duration INTEGER NOT NULL,
            study_date TEXT NOT NULL
        )
    """)

    # Add account ownership columns without deleting or rebuilding old data.
    for table in ("tasks", "exams", "sessions"):
        columns = [row["name"] for row in conn.execute(f"PRAGMA table_info({table})")]
        if "user_id" not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN user_id INTEGER REFERENCES users(id)")

    conn.commit()
    conn.close()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def current_user_id():
    return session["user_id"]


@app.route("/register", methods=["GET", "POST"])
def register():
    if "user_id" in session:
        return redirect(url_for("index"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if len(username) < 3 or len(password) < 6:
            flash("Use a username with at least 3 characters and a password with at least 6 characters.")
            return render_template("register.html")
        conn = get_db()
        try:
            conn.execute(
                "INSERT INTO users (username, password_hash, created_at) VALUES (?, ?, ?)",
                (username, generate_password_hash(password), date.today().isoformat())
            )
            user_id = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()["id"]
            # The first registered account receives existing records from the original single-user app.
            user_count = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
            if user_count == 1:
                for table in ("tasks", "exams", "sessions"):
                    conn.execute(f"UPDATE {table} SET user_id = ? WHERE user_id IS NULL", (user_id,))
            conn.commit()
            session.clear()
            session["user_id"] = user_id
            session["username"] = username
            return redirect(url_for("index"))
        except sqlite3.IntegrityError:
            conn.rollback()
            flash("That username is already taken. Please choose another.")
        finally:
            conn.close()
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if "user_id" in session:
        return redirect(url_for("index"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        conn = get_db()
        user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        conn.close()
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            return redirect(url_for("index"))
        flash("Incorrect username or password.")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_required
def index():
    conn = get_db()
    uid = current_user_id()
    search_query = request.args.get("search", "").strip()
    priority_filter = request.args.get("priority", "")
    status_filter = request.args.get("status", "")
    if priority_filter not in ("High", "Medium", "Low"):
        priority_filter = ""
    if status_filter not in ("completed", "pending"):
        status_filter = ""

    query = "SELECT * FROM tasks WHERE user_id = ?"
    values = [uid]
    if search_query:
        query += " AND (title LIKE ? OR subject LIKE ?)"
        values.extend([f"%{search_query}%", f"%{search_query}%"])
    if priority_filter:
        query += " AND priority = ?"
        values.append(priority_filter)
    if status_filter == "completed":
        query += " AND completed = 1"
    elif status_filter == "pending":
        query += " AND completed = 0"
    query += " ORDER BY due_date ASC"
    tasks = conn.execute(query, values).fetchall()

    total = conn.execute("SELECT COUNT(*) FROM tasks WHERE user_id = ?", (uid,)).fetchone()[0]
    completed = conn.execute("SELECT COUNT(*) FROM tasks WHERE user_id = ? AND completed = 1", (uid,)).fetchone()[0]
    pending = total - completed
    progress = round(completed * 100 / total) if total else 0
    exams = conn.execute("SELECT * FROM exams WHERE user_id = ? ORDER BY exam_date ASC", (uid,)).fetchall()
    sessions = conn.execute("""
        SELECT id, subject, duration, study_date AS session_date
        FROM sessions WHERE user_id = ? ORDER BY study_date DESC, id DESC LIMIT 8
    """, (uid,)).fetchall()

    subject_rows = conn.execute("""
        SELECT subject, COUNT(*) AS total,
               SUM(CASE WHEN completed = 1 THEN 1 ELSE 0 END) AS completed
        FROM tasks WHERE user_id = ? GROUP BY subject ORDER BY subject
    """, (uid,)).fetchall()

    conn.close()
    quotes = [
        "Small progress is still progress.",
        "Focus on the step in front of you, not the whole staircase.",
        "A little study every day adds up to a lot.",
        "Consistency turns goals into achievements.",
        "You do not have to be perfect. Just keep learning."
    ]
    quote = quotes[date.today().toordinal() % len(quotes)]
    return render_template(
        "index.html", tasks=tasks, exams=exams, sessions=sessions,
        total=total, completed=completed, pending=pending, progress=progress,
        search_query=search_query, priority_filter=priority_filter,
        status_filter=status_filter, subject_rows=subject_rows, quote=quote,
        today=date.today().isoformat(), username=session.get("username", "Student")
    )


@app.route("/analytics")
@login_required
def analytics():
    conn = get_db()
    uid = current_user_id()
    total_tasks = conn.execute("SELECT COUNT(*) FROM tasks WHERE user_id = ?", (uid,)).fetchone()[0]
    completed_tasks = conn.execute("SELECT COUNT(*) FROM tasks WHERE user_id = ? AND completed = 1", (uid,)).fetchone()[0]
    pending_tasks = total_tasks - completed_tasks
    completion_rate = round(completed_tasks * 100 / total_tasks) if total_tasks else 0
    total_minutes = conn.execute("SELECT COALESCE(SUM(duration), 0) FROM sessions WHERE user_id = ?", (uid,)).fetchone()[0]
    total_hours = round(total_minutes / 60, 1)
    total_sessions = conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id = ?", (uid,)).fetchone()[0]
    subject_rows = conn.execute("""
        SELECT subject, SUM(duration) AS total_duration
        FROM sessions WHERE user_id = ? GROUP BY subject ORDER BY total_duration DESC
    """, (uid,)).fetchall()
    subjects = [r["subject"] for r in subject_rows]
    subject_minutes = [r["total_duration"] for r in subject_rows]

    week_start = (date.today() - timedelta(days=6)).isoformat()
    activity_rows = conn.execute("""
        SELECT study_date, SUM(duration) AS total_duration
        FROM sessions WHERE user_id = ? AND study_date >= ?
        GROUP BY study_date ORDER BY study_date
    """, (uid, week_start)).fetchall()
    activity_map = {r["study_date"]: r["total_duration"] for r in activity_rows}
    activity_dates = [(date.today() - timedelta(days=i)).isoformat() for i in range(6, -1, -1)]
    activity_minutes = [activity_map.get(day, 0) for day in activity_dates]

    subject_task_rows = conn.execute("""
        SELECT subject, COUNT(*) AS total,
               SUM(CASE WHEN completed = 1 THEN 1 ELSE 0 END) AS completed
        FROM tasks WHERE user_id = ? GROUP BY subject ORDER BY subject
    """, (uid,)).fetchall()
    conn.close()
    weekly_total = sum(activity_minutes)
    return render_template(
        "analytics.html", total_tasks=total_tasks, completed_tasks=completed_tasks,
        pending_tasks=pending_tasks, completion_rate=completion_rate,
        total_minutes=total_minutes, total_hours=total_hours, total_sessions=total_sessions,
        subjects=subjects, subject_minutes=subject_minutes,
        activity_dates=activity_dates, activity_minutes=activity_minutes,
        subject_task_rows=subject_task_rows, weekly_total=weekly_total
    )


@app.route("/calendar")
@login_required
def calendar_page():
    conn = get_db()
    uid = current_user_id()
    tasks = conn.execute("SELECT id, title, subject, due_date, completed FROM tasks WHERE user_id = ?", (uid,)).fetchall()
    exams = conn.execute("SELECT id, subject, exam_date, notes FROM exams WHERE user_id = ?", (uid,)).fetchall()
    conn.close()
    events = []
    for task in tasks:
        events.append({"date": task["due_date"], "title": task["title"], "kind": "Task", "detail": task["subject"], "done": bool(task["completed"])})
    for exam in exams:
        events.append({"date": exam["exam_date"], "title": exam["subject"] + " exam", "kind": "Exam", "detail": exam["notes"] or "Exam date", "done": False})
    return render_template("calendar.html", events=events)


@app.route("/add-task", methods=["POST"])
@login_required
def add_task():
    title = request.form.get("title", "").strip()
    subject = request.form.get("subject", "").strip()
    due_date = request.form.get("due_date", "")
    priority = request.form.get("priority", "Medium")
    if title and subject and due_date:
        if priority not in ("High", "Medium", "Low"):
            priority = "Medium"
        conn = get_db()
        conn.execute(
            "INSERT INTO tasks (title, subject, due_date, priority, user_id) VALUES (?, ?, ?, ?, ?)",
            (title, subject, due_date, priority, current_user_id())
        )
        conn.commit()
        conn.close()
    return redirect(url_for("index"))


@app.route("/complete-task/<int:task_id>")
@login_required
def complete_task(task_id):
    conn = get_db()
    task = conn.execute("SELECT completed FROM tasks WHERE id = ? AND user_id = ?", (task_id, current_user_id())).fetchone()
    if task:
        conn.execute("UPDATE tasks SET completed = ? WHERE id = ? AND user_id = ?", (0 if task["completed"] else 1, task_id, current_user_id()))
        conn.commit()
    conn.close()
    return redirect(url_for("index"))


@app.route("/delete-task/<int:task_id>")
@login_required
def delete_task(task_id):
    conn = get_db()
    conn.execute("DELETE FROM tasks WHERE id = ? AND user_id = ?", (task_id, current_user_id()))
    conn.commit()
    conn.close()
    return redirect(url_for("index"))


@app.route("/edit-task/<int:task_id>", methods=["GET", "POST"])
@login_required
def edit_task(task_id):
    conn = get_db()
    task = conn.execute("SELECT * FROM tasks WHERE id = ? AND user_id = ?", (task_id, current_user_id())).fetchone()
    if task is None:
        conn.close()
        abort(404)
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        subject = request.form.get("subject", "").strip()
        due_date = request.form.get("due_date", "")
        priority = request.form.get("priority", "Medium")
        if not title or not subject or not due_date:
            flash("Please fill in all task fields.")
        else:
            if priority not in ("High", "Medium", "Low"):
                priority = "Medium"
            conn.execute("""
                UPDATE tasks SET title = ?, subject = ?, due_date = ?, priority = ?
                WHERE id = ? AND user_id = ?
            """, (title, subject, due_date, priority, task_id, current_user_id()))
            conn.commit()
            conn.close()
            return redirect(url_for("index"))
    conn.close()
    return render_template("edit_task.html", task=task)


@app.route("/add-exam", methods=["POST"])
@login_required
def add_exam():
    subject = request.form.get("subject", "").strip()
    exam_date = request.form.get("exam_date", "")
    notes = request.form.get("notes", "").strip()
    if subject and exam_date:
        conn = get_db()
        conn.execute("INSERT INTO exams (subject, exam_date, notes, user_id) VALUES (?, ?, ?, ?)",
                     (subject, exam_date, notes, current_user_id()))
        conn.commit()
        conn.close()
    return redirect(url_for("index"))


@app.route("/delete-exam/<int:exam_id>")
@login_required
def delete_exam(exam_id):
    conn = get_db()
    conn.execute("DELETE FROM exams WHERE id = ? AND user_id = ?", (exam_id, current_user_id()))
    conn.commit()
    conn.close()
    return redirect(url_for("index"))


@app.route("/add-session", methods=["POST"])
@login_required
def add_session():
    subject = request.form.get("subject", "").strip()
    duration = request.form.get("duration", "0")
    study_date = request.form.get("session_date", date.today().isoformat())
    try:
        duration = int(duration)
    except (TypeError, ValueError):
        duration = 0
    if subject and duration > 0 and study_date:
        conn = get_db()
        conn.execute("INSERT INTO sessions (subject, duration, study_date, user_id) VALUES (?, ?, ?, ?)",
                     (subject, duration, study_date, current_user_id()))
        conn.commit()
        conn.close()
    return redirect(url_for("index"))


@app.route("/timer-session", methods=["POST"])
@login_required
def timer_session():
    data = request.get_json(silent=True) or {}
    subject = str(data.get("subject", "")).strip()
    try:
        duration = int(data.get("duration", 25))
    except (TypeError, ValueError):
        duration = 25
    if not subject:
        subject = "General Study"
    if duration < 1 or duration > 240:
        return {"ok": False, "message": "Invalid study duration."}, 400
    conn = get_db()
    conn.execute("INSERT INTO sessions (subject, duration, study_date, user_id) VALUES (?, ?, ?, ?)",
                 (subject, duration, date.today().isoformat(), current_user_id()))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.route("/delete-session/<int:session_id>")
@login_required
def delete_session(session_id):
    conn = get_db()
    conn.execute("DELETE FROM sessions WHERE id = ? AND user_id = ?", (session_id, current_user_id()))
    conn.commit()
    conn.close()
    return redirect(url_for("index"))


@app.route("/export-pdf")
@login_required
def export_pdf():
    uid = current_user_id()
    conn = get_db()
    tasks = conn.execute("SELECT title, subject, due_date, priority, completed FROM tasks WHERE user_id = ? ORDER BY due_date", (uid,)).fetchall()
    sessions = conn.execute("SELECT subject, duration, study_date FROM sessions WHERE user_id = ? ORDER BY study_date DESC", (uid,)).fetchall()
    exams = conn.execute("SELECT subject, exam_date, notes FROM exams WHERE user_id = ? ORDER BY exam_date", (uid,)).fetchall()
    conn.close()

    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    y = height - 48

    def line(text, size=10, gap=17):
        nonlocal y
        if y < 55:
            pdf.showPage()
            y = height - 48
        pdf.setFont("Helvetica", size)
        pdf.drawString(42, y, str(text)[:105])
        y -= gap

    pdf.setTitle("StudyFlow Study Report")
    line("StudyFlow - Study Report", 18, 28)
    line("Student: " + session.get("username", "Student"), 10, 22)
    line("Generated: " + date.today().strftime("%d %B %Y"), 9, 25)
    line("TASKS", 13, 20)
    if tasks:
        for t in tasks:
            line(f"[{'Done' if t['completed'] else 'Pending'}] {t['title']} | {t['subject']} | Due: {t['due_date']} | {t['priority']}")
    else:
        line("No tasks recorded.")
    y -= 8
    line("EXAMS", 13, 20)
    if exams:
        for e in exams:
            line(f"{e['subject']} | {e['exam_date']} | {e['notes'] or ''}")
    else:
        line("No exams recorded.")
    y -= 8
    line("STUDY SESSIONS", 13, 20)
    if sessions:
        for s in sessions:
            line(f"{s['study_date']} | {s['subject']} | {s['duration']} minutes")
    else:
        line("No study sessions recorded.")
    pdf.save()
    buffer.seek(0)
    return send_file(buffer, as_attachment=True, download_name="studyflow_report.pdf", mimetype="application/pdf")


@app.errorhandler(404)
def not_found(_error):
    return render_template("error.html", message="The page or item could not be found."), 404


if __name__ == "__main__":
    init_db()
    app.run(debug=True)
