import os
from datetime import datetime, timezone

import pymysql
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DIST_DIR = os.path.normpath(os.path.join(BASE_DIR, "..", "react-sai", "dist"))

ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "admin@example.com")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin")

DB_CONFIG = {
    "host": os.environ.get("DB_HOST", "127.0.0.1"),
    "port": int(os.environ.get("DB_PORT", "3306")),
    "user": os.environ.get("DB_USER", "sai"),
    "password": os.environ.get("DB_PASSWORD", "sai_dev_pass"),
    "database": os.environ.get("DB_NAME", "sai"),
    "charset": "utf8mb4",
    "cursorclass": pymysql.cursors.DictCursor,
}

app = Flask(__name__, static_folder=None)
CORS(app)

token_serializer = URLSafeTimedSerializer(
    os.environ.get("SECRET_KEY", "sai-dev-secret"), salt="admin-token"
)


def get_db():
    conn = pymysql.connect(**DB_CONFIG)
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS submissions (
                id INT AUTO_INCREMENT PRIMARY KEY,
                text TEXT NOT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'pending',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        try:
            cur.execute("ALTER TABLE submissions ADD COLUMN visitor_id VARCHAR(64) NULL")
        except pymysql.err.MySQLError as e:
            if e.args[0] != 1060:
                raise
    conn.commit()
    return conn


def serialize(row):
    created_at = row["created_at"]
    return {
        "id": row["id"],
        "text": row["text"],
        "status": row["status"],
        "created_at": created_at.isoformat() if isinstance(created_at, datetime) else created_at,
        "visitor_id": row.get("visitor_id"),
    }


def require_admin():
    auth = request.headers.get("Authorization", "")
    token = auth.removeprefix("Bearer ").strip()
    try:
        token_serializer.loads(token, max_age=86400 * 7)
    except (BadSignature, SignatureExpired):
        return jsonify({"error": "unauthorized"}), 401
    return None


@app.route("/api/health")
def health():
    return jsonify({"status": "ok"})


@app.route("/api/submissions", methods=["POST"])
def create_submission():
    data = request.get_json(silent=True) or {}
    text = data.get("text", "").strip()
    if not text:
        return jsonify({"error": "text is required"}), 400
    visitor_id = str(data.get("visitor_id") or "")[:64] or None
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO submissions (text, visitor_id) VALUES (%s, %s)",
                (text, visitor_id),
            )
            submission_id = cur.lastrowid
        conn.commit()
    finally:
        conn.close()
    print(f"[db:{DB_CONFIG['database']}] [submission #{submission_id}] {text}", flush=True)
    return jsonify({"id": submission_id, "text": text, "status": "pending"}), 201


@app.route("/api/submissions", methods=["GET"])
def list_public_submissions():
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM submissions WHERE status = 'approved' ORDER BY id DESC LIMIT 50"
            )
            rows = cur.fetchall()
    finally:
        conn.close()
    return jsonify({"submissions": [serialize(r) for r in rows]})


@app.route("/api/submissions/mine", methods=["GET"])
def my_submissions():
    visitor_id = request.args.get("visitor_id", "")
    if not visitor_id:
        return jsonify({"error": "visitor_id is required"}), 400
    query = request.args.get("q", "").strip()
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT * FROM submissions
                WHERE visitor_id = %s AND text LIKE %s
                ORDER BY id DESC LIMIT 50
                """,
                (visitor_id, f"%{query}%"),
            )
            rows = cur.fetchall()
    finally:
        conn.close()
    return jsonify({"submissions": [serialize(r) for r in rows]})


@app.route("/api/admin/login", methods=["POST"])
def admin_login():
    data = request.get_json(silent=True) or {}
    if data.get("email") != ADMIN_EMAIL or data.get("password") != ADMIN_PASSWORD:
        return jsonify({"error": "invalid credentials"}), 401
    token = token_serializer.dumps({"email": data["email"]})
    return jsonify({"access_token": token})


@app.route("/api/admin/submissions", methods=["GET"])
def list_submissions():
    if error := require_admin():
        return error
    status = request.args.get("status")
    conn = get_db()
    try:
        with conn.cursor() as cur:
            if status:
                cur.execute(
                    "SELECT * FROM submissions WHERE status = %s ORDER BY id DESC",
                    (status,),
                )
            else:
                cur.execute("SELECT * FROM submissions ORDER BY id DESC")
            rows = cur.fetchall()
    finally:
        conn.close()
    return jsonify({"submissions": [serialize(r) for r in rows]})


@app.route("/api/admin/submissions/<int:submission_id>", methods=["PATCH"])
def update_submission(submission_id):
    if error := require_admin():
        return error
    data = request.get_json(silent=True) or {}
    status = data.get("status")
    if status not in ("pending", "approved", "rejected"):
        return jsonify({"error": "invalid status"}), 400
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE submissions SET status = %s WHERE id = %s", (status, submission_id)
            )
            if cur.rowcount == 0:
                conn.rollback()
                return jsonify({"error": "not found"}), 404
            cur.execute("SELECT * FROM submissions WHERE id = %s", (submission_id,))
            row = cur.fetchone()
        conn.commit()
    finally:
        conn.close()
    print(f"[submission #{submission_id}] status -> {status}", flush=True)
    return jsonify(serialize(row))


@app.route("/", defaults={"path": ""})
@app.route("/<path:path>")
def serve_react(path):
    if path and os.path.isfile(os.path.join(DIST_DIR, path)):
        return send_from_directory(DIST_DIR, path)
    return send_from_directory(DIST_DIR, "index.html")


if __name__ == "__main__":
    print(f"[db] connected to '{DB_CONFIG['database']}' at {DB_CONFIG['host']}:{DB_CONFIG['port']}", flush=True)
    app.run(debug=True, port=5000)
