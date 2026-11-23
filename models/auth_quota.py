from extensions import db


class AuthQuota(db.Model):
    key = db.Column(db.String(255), primary_key=True)
    window = db.Column(db.Integer, primary_key=True)
    count = db.Column(db.Integer, nullable=False, default=0)
