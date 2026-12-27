from flask import render_template, request, redirect, url_for, session, flash
import hashlib
import hmac
import secrets
from datetime import datetime, timezone
from sqlalchemy.exc import IntegrityError
from app.auth import auth
from app.models import ActiveLoginSession, User, MetroCard, Wallet
from app import db
from app.services import add_notification, log_security_event
from app.utils import login_required
import re


def _validate_email(email):
    return re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email) is not None


@auth.route("/register", methods=["GET", "POST"])
def register():
    if "user_id" in session:
        return redirect(url_for("main.dashboard"))

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        pin = request.form.get("pin", "").strip()
        phone = request.form.get("phone", "").strip()

        errors = []
        if len(name) < 2:
            errors.append("Please enter your full name.")
        if not _validate_email(email):
            errors.append("Please enter a valid email address.")
        if len(password) < 6:
            errors.append("Password must be at least 6 characters.")
        if password != confirm:
            errors.append("Passwords do not match.")
        if not (pin.isdigit() and len(pin) == 4):
            errors.append("PIN must be exactly 4 digits.")
        if User.query.filter_by(email=email).first():
            errors.append("An account with this email already exists.")

        if errors:
            for e in errors:
                flash(e, "danger")
            return render_template("register.html", name=name, email=email, phone=phone)

        user = User(name=name, email=email, phone=phone)
        user.set_password(password)
        user.set_pin(pin)
        db.session.add(user)
        db.session.commit()

        wallet = Wallet(user_id=user.id, balance=0.0)
        db.session.add(wallet)
        db.session.commit()

        log_security_event(user.id, "ACCOUNT_CREATED", "New account registered.", "info")
        add_notification(user.id, "Welcome to Metroniq", "Your account has been created. Add a metro card to get started.", "success")

        flash("Account created successfully. Please sign in.", "success")
        return redirect(url_for("auth.login"))

    return render_template("register.html")


@auth.route("/login", methods=["GET", "POST"])
def login():
    if "user_id" in session:
        return redirect(url_for("main.dashboard"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        user = User.query.filter_by(email=email).first()
        if not user or not user.check_password(password):
            flash("Invalid email or password.", "danger")
            return render_template("login.html", email=email)

        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        active = ActiveLoginSession.query.filter_by(user_id=user.id).first()
        if active:
            active.token_hash = token_hash
            active.created_at = datetime.now(timezone.utc)
        else:
            db.session.add(ActiveLoginSession(user_id=user.id, token_hash=token_hash))
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            active = ActiveLoginSession.query.filter_by(user_id=user.id).first()
            if not active:
                raise
            active.token_hash = token_hash
            active.created_at = datetime.now(timezone.utc)
            db.session.commit()

        session.clear()
        session["user_id"] = user.id
        session["role"] = user.role
        session["active_session_token"] = token
        log_security_event(user.id, "LOGIN_SUCCESS", "User signed in successfully.", "info")
        flash(f"Welcome back, {user.name.split()[0]}!", "success")
        if user.is_admin:
            return redirect(url_for("admin.dashboard"))
        return redirect(url_for("main.dashboard"))

    return render_template("login.html")


@auth.route("/logout", methods=["POST"])
def logout():
    uid = session.get("user_id")
    if uid:
        token = session.get("active_session_token")
        active = ActiveLoginSession.query.filter_by(user_id=uid).first()
        if active and isinstance(token, str):
            token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
            if hmac.compare_digest(active.token_hash, token_hash):
                db.session.delete(active)
                db.session.commit()
        log_security_event(uid, "LOGOUT", "User signed out.", "info")
    session.clear()
    flash("You have been signed out.", "info")
    return redirect(url_for("main.index"))


@auth.route("/change-pin", methods=["GET", "POST"])
@login_required
def change_pin():
    from app.models import User
    user = db.session.get(User, session["user_id"])

    if request.method == "POST":
        current_pin = request.form.get("current_pin", "").strip()
        new_pin = request.form.get("new_pin", "").strip()
        confirm_pin = request.form.get("confirm_pin", "").strip()

        if not user.check_pin(current_pin):
            flash("Current PIN is incorrect.", "danger")
            return render_template("change_pin.html")
        if not (new_pin.isdigit() and len(new_pin) == 4):
            flash("New PIN must be exactly 4 digits.", "danger")
            return render_template("change_pin.html")
        if new_pin != confirm_pin:
            flash("New PIN and confirmation do not match.", "danger")
            return render_template("change_pin.html")
        if new_pin == current_pin:
            flash("New PIN must be different from the current PIN.", "danger")
            return render_template("change_pin.html")

        user.set_pin(new_pin)
        db.session.commit()
        log_security_event(user.id, "PIN_CHANGED", "Security PIN updated.", "warning")
        add_notification(user.id, "PIN Updated", "Your security PIN was changed successfully.", "warning")
        flash("Your security PIN has been updated.", "success")
        return redirect(url_for("main.profile"))

    return render_template("change_pin.html")
