from functools import wraps
from decimal import Decimal, InvalidOperation
from flask import session, redirect, url_for, flash
from app import db


def parse_money(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount <= 0:
            return None
        rounded = amount.quantize(Decimal("0.01"))
        if amount != rounded:
            return None
        return rounded
    except (InvalidOperation, TypeError, ValueError):
        return None


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user_id" not in session:
            flash("Please sign in to continue.", "warning")
            return redirect(url_for("auth.login"))
        return f(*args, **kwargs)
    return decorated


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user_id" not in session:
            flash("Please sign in to continue.", "warning")
            return redirect(url_for("auth.login"))
        from app.models import User
        user = db.session.get(User, session["user_id"])
        if not user or not user.is_admin:
            flash("Administrator access required.", "danger")
            return redirect(url_for("main.dashboard"))
        return f(*args, **kwargs)
    return decorated
