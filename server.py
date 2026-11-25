from flask import Flask, request, jsonify, url_for
from flask_cors import CORS
import os
import base64
from werkzeug.security import generate_password_hash, check_password_hash
import sqlite3
import secrets
import time

app = Flask(__name__)
CORS(app)

DB = "millgram.db"

def db():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    return con

def now():
    return int(time.time() * 1000)

with db() as con:
    con.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            password TEXT NOT NULL,
            token TEXT,
avatar TEXT
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS chats (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user1 INTEGER NOT NULL,
            user2 INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            UNIQUE(user1, user2)
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            from_id INTEGER NOT NULL,
            text TEXT DEFAULT '',
            reply_id INTEGER,
            ts INTEGER NOT NULL,
            edited INTEGER DEFAULT 0,
            read INTEGER DEFAULT 0
        )
    """)

with db() as con:
    cols = [r["name"] for r in con.execute("PRAGMA table_info(users)").fetchall()]
    if "avatar" not in cols:
        con.execute("ALTER TABLE users ADD COLUMN avatar TEXT")
def get_user():
    token = request.headers.get("Authorization", "").replace("Bearer ", "", 1).strip()
    with db() as con:
        return con.execute(
            "SELECT id, username, name, avatar FROM users WHERE token=?",
            (token,)
        ).fetchone()            
        

def user_info(u):
    return {
        "id": u["id"],
        "username": u["username"],
        "name": u["name"],
        "avatar":  u["avatar"]
    }

def get_chat(con, a, b):
    x, y = sorted([int(a), int(b)])
    return con.execute(
        "SELECT * FROM chats WHERE user1=? AND user2=?",
        (x, y)
    ).fetchone()

@app.route("/")
def home():
    return jsonify(name="MillGram", status="online")

@app.route("/api/me", methods=["GET", "POST"])
def me():
    u = get_user()
    if not u:
        return jsonify(error="Не авторизован"), 401

    if request.method == "POST":
        data = request.get_json() or {}

        name = data.get("name", u["name"])
        avatar = data.get("avatar", u["avatar"])

        if not isinstance(name, str) or not isinstance(avatar, (str, type(None))):
            return jsonify(error="Некорректные данные"), 400

        if avatar and (not avatar.startswith("data:image/") or len(avatar) > 2000000):
            return jsonify(error="Некорректная фотография"), 400

        with db() as con:
            con.execute(
                "UPDATE users SET name=?, avatar=? WHERE id=?",
                (name, avatar, u["id"])
            )
            updated = con.execute(
                "SELECT id, username, name, avatar FROM users WHERE id=?",
                (u["id"],)
            ).fetchone()

        return jsonify(user_info(updated))

    return jsonify(user_info(u))

@app.route("/api/register", methods=["POST"])
def register():
    data = request.get_json() or {}
    username = data.get("username", "").strip()
    password = data.get("password", "")
    name = data.get("name", username).strip()

    if len(username) < 3 or len(password) < 6:
        return jsonify(error="Ник: от 3 символов, пароль: от 6"), 400

    token = secrets.token_urlsafe(32)

    try:
        with db() as con:
            cur = con.execute(
                "INSERT INTO users (username,name,password,token) VALUES (?,?,?,?)",
                (username, name, generate_password_hash(password), token)
            )
            uid = cur.lastrowid
    except sqlite3.IntegrityError:
        return jsonify(error="Такой ник уже занят"), 409

    return jsonify(
        token=token,
        user={"id": uid, "username": username, "name": name}
    )

@app.route("/api/login", methods=["POST"])
def login():
    data = request.get_json() or {}
    username = data.get("username", "").strip()
    password = data.get("password", "")

    with db() as con:
        u = con.execute(
            "SELECT * FROM users WHERE username=?", (username,)
        ).fetchone()

        if not u or not check_password_hash(u["password"], password):
            return jsonify(error="Неверный ник или пароль"), 401

        token = secrets.token_urlsafe(32)
        con.execute("UPDATE users SET token=? WHERE id=?", (token, u["id"]))

    return jsonify(token=token, user=user_info(u))

@app.route("/api/logout", methods=["POST"])
def logout():
    token = request.headers.get("Authorization", "").replace("Bearer ", "")
    with db() as con:
        con.execute("UPDATE users SET token=NULL WHERE token=?", (token,))
    return jsonify(success=True)

@app.route("/api/users/search")
def search_users():
    me = get_user()
    if not me:
        return jsonify(error="Не авторизован"), 401

    q = request.args.get("q", "").strip().lstrip("@")
    if len(q) < 1:
        return jsonify([])

    with db() as con:
        rows = con.execute("""
            SELECT id, username, name FROM users
            WHERE id != ? AND (username LIKE ? OR name LIKE ?)
            LIMIT 30
        """, (me["id"], "%" + q + "%", "%" + q + "%")).fetchall()

    return jsonify([user_info(u) for u in rows])

@app.route("/api/chats", methods=["GET"])
def chats_list():
    me = get_user()
    if not me:
        return jsonify(error="Не авторизован"), 401

    with db() as con:
        rows = con.execute("""
            SELECT u.id, u.username, u.name,
                   m.text, m.from_id, m.ts, m.read
            FROM chats c
            JOIN users u ON u.id =
                CASE WHEN c.user1=? THEN c.user2 ELSE c.user1 END
            LEFT JOIN messages m ON m.id = (
                SELECT id FROM messages
                WHERE chat_id=c.id ORDER BY id DESC LIMIT 1
            )
            WHERE c.user1=? OR c.user2=?
            ORDER BY COALESCE(m.ts, c.created_at) DESC
        """, (me["id"], me["id"], me["id"])).fetchall()

        result = []
        for r in rows:
            chat = dict(r)
            chat["unread"] = 0
            chat["pin"] = 0
            chat["bot"] = False
            result.append(chat)

    return jsonify(result)

@app.route("/api/chats", methods=["POST"])
def create_chat():
    me = get_user()
    if not me:
        return jsonify(error="Не авторизован"), 401

    data = request.get_json() or {}
    other = data.get("user_id")

    if not other:
        return jsonify(error="Не указан пользователь"), 400

    with db() as con:
        u = con.execute(
            "SELECT id FROM users WHERE id=?", (other,)
        ).fetchone()

        if not u:
            return jsonify(error="Пользователь не найден"), 404

        x, y = sorted([me["id"], int(other)])
        con.execute(
            "INSERT OR IGNORE INTO chats (user1,user2,created_at) VALUES (?,?,?)",
            (x, y, now())
        )
        c = get_chat(con, x, y)

    return jsonify(success=True, chat_id=c["id"])

@app.route("/api/messages/<int:other_id>")
def get_messages(other_id):
    me = get_user()
    if not me:
        return jsonify(error="Не авторизован"), 401

    with db() as con:
        c = get_chat(con, me["id"], other_id)
        if not c:
            return jsonify([])

        rows = con.execute("""
            SELECT * FROM messages
            WHERE chat_id=? ORDER BY id
        """, (c["id"],)).fetchall()

        result = []
        for m in rows:
            item = dict(m)
            item["x"] = []
            item["files"] = []
            result.append(item)

        con.execute("""
            UPDATE messages SET read=1
            WHERE chat_id=? AND from_id!=?
        """, (c["id"], me["id"]))

    return jsonify(result)

@app.route("/api/messages", methods=["POST"])
def send_message():
    me = get_user()
    if not me:
        return jsonify(error="Не авторизован"), 401

    data = request.get_json() or {}
    other = data.get("to")
    text = data.get("text", "")

    if not other or not str(text).strip():
        return jsonify(error="Пустое сообщение"), 400

    with db() as con:
        u = con.execute(
            "SELECT id FROM users WHERE id=?", (other,)
        ).fetchone()

        if not u:
            return jsonify(error="Пользователь не найден"), 404

        x, y = sorted([me["id"], int(other)])
        con.execute(
            "INSERT OR IGNORE INTO chats (user1,user2,created_at) VALUES (?,?,?)",
            (x, y, now())
        )
        c = get_chat(con, x, y)

        cur = con.execute("""
            INSERT INTO messages (chat_id,from_id,text,reply_id,ts)
            VALUES (?,?,?,?,?)
        """, (c["id"], me["id"], text, data.get("reply"), now()))

    return jsonify(success=True, id=cur.lastrowid)

@app.route("/api/messages/<int:message_id>/edit", methods=["POST"])
def edit_message(message_id):
    me = get_user()
    if not me:
        return jsonify(error="Не авторизован"), 401

    data = request.get_json() or {}
    text = data.get("text", "").strip()

    if not text:
        return jsonify(error="Пустое сообщение"), 400

    with db() as con:
        m = con.execute(
            "SELECT * FROM messages WHERE id=?", (message_id,)
        ).fetchone()

        if not m:
            return jsonify(error="Сообщение не найдено"), 404

        if m["from_id"] != me["id"]:
            return jsonify(error="Можно редактировать только свои сообщения"), 403

        con.execute(
            "UPDATE messages SET text=?, edited=1 WHERE id=?",
            (text, message_id)
        )

    return jsonify(success=True)

@app.route("/api/messages/<int:message_id>", methods=["DELETE"])
def delete_message(message_id):
    me = get_user()
    if not me:
        return jsonify(error="Не авторизован"), 401

    with db() as con:
        m = con.execute(
            "SELECT * FROM messages WHERE id=?", (message_id,)
        ).fetchone()

        if not m:
            return jsonify(error="Сообщение не найдено"), 404

        if m["from_id"] != me["id"]:
            return jsonify(error="Можно удалить только своё сообщение"), 403

        con.execute("DELETE FROM messages WHERE id=?", (message_id,))

    return jsonify(success=True)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=3000)


