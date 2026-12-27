import hmac
import hashlib
import secrets
from flask import Flask, abort, flash, redirect, render_template, request, session, url_for
from werkzeug.exceptions import HTTPException
from flask_sqlalchemy import SQLAlchemy
from config import Config

db = SQLAlchemy()


def create_app(config_class=Config):
    app = Flask(__name__, instance_relative_config=False)
    app.config.from_object(config_class)

    db.init_app(app)

    from app.main.routes import main
    from app.auth.routes import auth
    from app.admin.routes import admin
    from app.api.routes import api

    app.register_blueprint(main)
    app.register_blueprint(auth)
    app.register_blueprint(admin, url_prefix="/admin")
    app.register_blueprint(api, url_prefix="/api")

    @app.before_request
    def validate_active_login_session():
        user_id = session.get("user_id")
        if user_id is None:
            return

        from app.models import ActiveLoginSession

        token = session.get("active_session_token")
        active = ActiveLoginSession.query.filter_by(user_id=user_id).first()
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest() if isinstance(token, str) else ""
        if not active or not hmac.compare_digest(active.token_hash, token_hash):
            session.clear()
            flash(
                "Your session expired because this account was accessed elsewhere. Please sign in again.",
                "warning",
            )
            return redirect(url_for("auth.login"))

    @app.before_request
    def protect_state_changes():
        if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
            return
        if not app.config.get("CSRF_ENABLED", True):
            return
        expected = session.get("_csrf_token")
        provided = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
        if not expected or not provided or not hmac.compare_digest(expected, provided):
            abort(400)

    @app.context_processor
    def inject_csrf_token():
        def csrf_token():
            token = session.get("_csrf_token")
            if token is None:
                token = secrets.token_urlsafe(32)
                session["_csrf_token"] = token
            return token

        return {"csrf_token": csrf_token}

    @app.context_processor
    def inject_user_preferences():
        from app.models import UserPreference

        user_id = session.get("user_id")
        preference = db.session.get(UserPreference, user_id) if user_id else None
        return {
            "user_theme": preference.theme if preference else "dark",
            "user_language": preference.language if preference else "en",
        }

    @app.errorhandler(HTTPException)
    def handle_http_error(error):
        return render_template(
            "error.html",
            code=error.code,
            title=error.name,
            message="The requested page could not be completed.",
        ), error.code

    @app.errorhandler(500)
    def handle_server_error(error):
        db.session.rollback()
        app.logger.error("Unhandled application error: %s", error)
        return render_template(
            "error.html",
            code=500,
            title="Server error",
            message="Something went wrong. Please try again.",
        ), 500

    from app.models import (
        User, MetroCard, Wallet, Transaction, PaymentTransaction, TransactionRequest,
        ReplacementRequest, Notification, SecurityEvent, ActiveLoginSession,
        UserPreference, MetroTicket,
    )

    with app.app_context():
        db.create_all()
        _ensure_admin()

    return app


def _ensure_admin():
    """Create a default admin account if none exists (for demo purposes)."""
    from app.models import User
    from werkzeug.security import generate_password_hash

    admin = User.query.filter_by(role="admin").first()
    if not admin:
        admin = User(
            name="System Administrator",
            email="admin@metrosecure.in",
            password_hash=generate_password_hash("admin123"),
            role="admin",
            phone="0000000000",
        )
        db.session.add(admin)
        db.session.commit()
