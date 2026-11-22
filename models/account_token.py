from extensions import db


class AccountToken(db.Model):
    token_hash = db.Column(db.String(64), primary_key=True)
    purpose = db.Column(db.String(16), nullable=False)
    expires_at = db.Column(db.Float, nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), index=True)
    email = db.Column(db.String(254), nullable=False)
    name = db.Column(db.String(100))
    password_hash = db.Column(db.String(200))
    save_recipe = db.Column(db.String(10), nullable=False, default="")
    next_url = db.Column(db.String(1200), nullable=False, default="")


class AuthQuota(db.Model):
    key = db.Column(db.String(255), primary_key=True)
    window = db.Column(db.Integer, primary_key=True)
    count = db.Column(db.Integer, nullable=False, default=0)
