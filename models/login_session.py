from hashlib import sha256
from time import time

from extensions import db


class LoginSession(db.Model):
    token_hash = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    expires_at = db.Column(db.Float, nullable=False, index=True)
    credential_digest = db.Column(db.String(64), nullable=False)


def session_digest(token):
    if not isinstance(token, str) or len(token) != 43 or not token.isascii():
        return None
    return sha256(token.encode("ascii")).hexdigest()


def revoke_user_sessions(user_id):
    LoginSession.query.filter_by(user_id=user_id).delete(synchronize_session=False)


def valid_session(token, user_id, password_hash):
    digest = session_digest(token)
    record = db.session.get(LoginSession, digest) if digest else None
    return (record is not None and record.user_id == user_id and record.expires_at > time()
        and record.credential_digest == sha256(password_hash.encode()).hexdigest())
