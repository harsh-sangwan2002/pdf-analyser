"""Email and password accounts with server-side sessions."""
import hashlib
import hmac
import re
import secrets
import threading
import time

from fastapi import HTTPException, Request, Response

from . import config, db, mail

COOKIE = "session"
RESET_S = 3600  # how long a reset link works
_N, _R, _P = 2**14, 8, 1
_gate = threading.BoundedSemaphore(4)  # scrypt is deliberately slow; keep it from starving other requests


def hash_pw(pw: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    with _gate:
        h = hashlib.scrypt(pw.encode(), salt=salt, n=_N, r=_R, p=_P)
    return f"{salt.hex()}${h.hex()}"


_DUMMY = hash_pw("not a real password")


def check_pw(pw: str, stored: str) -> bool:
    return hmac.compare_digest(hash_pw(pw, bytes.fromhex(stored.split("$")[0])), stored)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(resp: Response, user_id: int) -> None:
    token = secrets.token_urlsafe(32)
    life = config.SESSION_DAYS * 86400
    with db.write() as c:
        c.execute("INSERT INTO sessions VALUES(?,?,?)", (_digest(token), user_id, time.time() + life))
    resp.set_cookie(COOKIE, token, max_age=life, httponly=True, samesite="lax", secure=config.COOKIE_SECURE, path="/")


def end_session(req: Request, resp: Response) -> None:
    if token := req.cookies.get(COOKIE):
        with db.write() as c:
            c.execute("DELETE FROM sessions WHERE token=?", (_digest(token),))
    resp.delete_cookie(COOKIE, path="/")


def current_user(req: Request) -> dict:
    token = req.cookies.get(COOKIE)
    r = token and db.conn().execute("SELECT u.id, u.email FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=? AND s.expires>?",
                                    (_digest(token), time.time())).fetchone()
    if not r:
        raise HTTPException(401, "Please sign in.")
    return dict(r)


def new_pw(pw: str) -> str:
    if not 8 <= len(pw) <= 200:
        raise HTTPException(422, "Use a password of at least 8 characters.")
    return hash_pw(pw)


def register(email: str, pw: str) -> int:
    email = email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 254:
        raise HTTPException(422, "Enter a valid email address.")
    h = new_pw(pw)
    with db.write() as c:
        if c.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            raise HTTPException(409, "There is already an account with this email. Sign in instead.")
        return c.execute("INSERT INTO users(email,pw,created) VALUES(?,?,?)", (email, h, time.time())).lastrowid


def address(req: Request) -> str:
    """Where a request came from. Online the platform sets this header itself, so it cannot be faked."""
    seen = req.headers.get("x-real-ip") if config.CLOUD else None
    return seen or (req.client.host if req.client else "")


def login(email: str, pw: str, addr: str = "") -> int:
    email = email.strip().lower()
    # counted per address as well, so a stranger guessing cannot lock the owner out as easily
    key, every = f"login:{email}:{addr}", "login:" + email
    if not db.hit_rate(key, 10, 600, add=0) or not db.hit_rate(every, 60, 600, add=0):
        raise HTTPException(429, "Too many attempts. Wait ten minutes and try again.")
    r = db.conn().execute("SELECT id, pw FROM users WHERE email=?", (email,)).fetchone()
    if not check_pw(pw[:200], r["pw"] if r else _DUMMY) or not r:
        db.hit_rate(key, 10, 600)
        db.hit_rate(every, 60, 600)
        raise HTTPException(401, "That email and password do not match.")
    return r["id"]


def forgot(email: str, addr: str = "") -> None:
    """Emails a reset link if there is such an account. The caller is told the same thing either way."""
    email = email.strip().lower()
    if not db.hit_rate("forgot-from:" + addr, 10, 3600) or not db.hit_rate("forgot:" + email, 3, 3600):
        raise HTTPException(429, "Several reset links were just requested. Check your inbox and spam folder, or try again in an hour.")
    r = db.conn().execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
    if not r:
        return
    token = secrets.token_urlsafe(32)
    with db.write() as c:
        c.execute("DELETE FROM resets WHERE expires<?", (time.time(),))
        c.execute("INSERT INTO resets VALUES(?,?,?)", (_digest(token), r["id"], time.time() + RESET_S))
    try:
        # the token follows a "#", which browsers never send to a server, so it stays out of logs
        mail.send(email, "Reset your PDF Analyser password",
                  f"Someone asked to reset the password for your PDF Analyser account. To choose a new one, open this link within an hour:\n\n"
                  f"{config.SITE_URL}/reset#{token}\n\nIf this was not you, ignore this email. Your password stays the same.\n")
    except Exception as e:
        print(f"Reset email not sent: {type(e).__name__}", flush=True)
        raise HTTPException(502, "The email could not be sent. Try again in a few minutes.") from None


def reset(token: str, pw: str) -> int:
    """Sets a new password, once per link, and signs out every device."""
    h, key = new_pw(pw), _digest(token)
    with db.write() as c:
        r = c.execute("SELECT r.user_id, u.email FROM resets r JOIN users u ON u.id=r.user_id WHERE r.token=? AND r.expires>?", (key, time.time())).fetchone()
        if not r:
            raise HTTPException(400, "This link has expired or was already used. Ask for a new one.")
        c.execute("UPDATE users SET pw=? WHERE id=?", (h, r["user_id"]))
        for table in ("resets", "sessions"):
            c.execute(f"DELETE FROM {table} WHERE user_id=?", (r["user_id"],))
        c.execute("DELETE FROM rates WHERE key=? OR substr(key,1,?)=?", ("login:" + r["email"], len(r["email"]) + 7, f"login:{r['email']}:"))  # wrong guesses no longer count
    return r["user_id"]
