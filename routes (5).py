from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re
from flask import current_app, jsonify, render_template, request, session, redirect, url_for, flash
from app.admin import admin
from app.models import User, MetroCard, Transaction, Notification, SecurityEvent, ReplacementRequest, MetroTicket
from app import db
from app.utils import admin_required
from sqlalchemy import update


@admin.route("/dashboard")
@admin_required
def dashboard():
    users = User.query.filter_by(role="user").all()
    cards = MetroCard.query.all()
    txns = Transaction.query.order_by(Transaction.created_at.desc()).limit(20).all()
    events = SecurityEvent.query.order_by(SecurityEvent.created_at.desc()).limit(20).all()
    replacements = ReplacementRequest.query.order_by(ReplacementRequest.created_at.desc()).all()

    total_users = len(users)
    total_cards = len(cards)
    active_cards = sum(1 for c in cards if c.is_active)
    blocked_cards = sum(1 for c in cards if c.is_blocked)
    lost_cards = sum(1 for c in cards if c.is_lost)

    # transaction type distribution for chart
    type_counts = {}
    for t in Transaction.query.all():
        type_counts[t.type] = type_counts.get(t.type, 0) + 1

    # last 7 days transaction counts
    days = []
    counts = []
    for i in range(6, -1, -1):
        day = datetime.now(timezone.utc).date() - timedelta(days=i)
        label = day.strftime("%a")
        c = Transaction.query.filter(
            Transaction.created_at >= datetime(day.year, day.month, day.day),
            Transaction.created_at < datetime(day.year, day.month, day.day) + timedelta(days=1),
        ).count()
        days.append(label)
        counts.append(c)

    admin_user = db.session.get(User, session["user_id"])
    return render_template(
        "admin_dashboard.html",
        admin=admin_user,
        user=admin_user,
        users=users,
        cards=cards,
        txns=txns,
        events=events,
        replacements=replacements,
        total_users=total_users,
        total_cards=total_cards,
        active_cards=active_cards,
        blocked_cards=blocked_cards,
        lost_cards=lost_cards,
        type_counts=type_counts,
        days=days,
        counts=counts,
    )


@admin.route("/users")
@admin_required
def users():
    users = User.query.filter_by(role="user").all()
    admin_user = db.session.get(User, session["user_id"])
    return render_template("admin_users.html", admin=admin_user, user=admin_user, users=users)


@admin.route("/cards")
@admin_required
def all_cards():
    cards = MetroCard.query.all()
    admin_user = db.session.get(User, session["user_id"])
    return render_template("admin_cards.html", admin=admin_user, user=admin_user, cards=cards)


@admin.route("/transactions")
@admin_required
def all_transactions():
    txns = Transaction.query.order_by(Transaction.created_at.desc()).all()
    admin_user = db.session.get(User, session["user_id"])
    return render_template("admin_transactions.html", admin=admin_user, user=admin_user, txns=txns)


@admin.route("/security")
@admin_required
def all_security():
    events = SecurityEvent.query.order_by(SecurityEvent.created_at.desc()).all()
    admin_user = db.session.get(User, session["user_id"])
    return render_template("admin_security.html", admin=admin_user, user=admin_user, events=events)


@admin.route("/tickets/scanner")
@admin_required
def ticket_scanner():
    admin_user = db.session.get(User, session["user_id"])
    return render_template("admin_ticket_scanner.html", admin=admin_user, user=admin_user)


@admin.route("/tickets/validate", methods=["POST"])
@admin_required
def validate_ticket():
    payload = (request.get_json(silent=True) or {}).get("qr_payload", "")
    if not isinstance(payload, str):
        return jsonify(valid=False, status="INVALID", message="Invalid QR ticket."), 400
    parts = payload.split("|")
    if len(parts) != 3 or parts[0] != "METRONIQ":
        return jsonify(valid=False, status="INVALID", message="Invalid QR ticket."), 400

    ticket_code, supplied_signature = parts[1], parts[2]
    if (
        len(payload) > 160
        or not re.fullmatch(r"[0-9a-f]{32}", ticket_code)
        or not re.fullmatch(r"[0-9a-f]{64}", supplied_signature)
    ):
        return jsonify(valid=False, status="INVALID", message="Invalid QR ticket."), 400
    secret = current_app.config["SECRET_KEY"].encode("utf-8")
    expected_signature = hmac.new(secret, ticket_code.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(supplied_signature, expected_signature):
        return jsonify(valid=False, status="INVALID", message="Ticket QR signature is invalid."), 400

    ticket = MetroTicket.query.filter_by(ticket_code=ticket_code).first()
    if not ticket:
        return jsonify(valid=False, status="INVALID", message="Ticket was not found."), 404

    now = datetime.now(timezone.utc)
    expiry = ticket.expires_at
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    if expiry <= now:
        db.session.execute(
            update(MetroTicket)
            .where(MetroTicket.id == ticket.id, MetroTicket.status == "VALID")
            .values(status="EXPIRED")
        )
        db.session.commit()
        return jsonify(valid=False, status="EXPIRED", ticket_id=f"MTQ-{ticket_code.upper()}",
                       message="This ticket has expired.")
    if ticket.status != "VALID":
        label = "already been used" if ticket.status == "USED" else "is not valid"
        return jsonify(valid=False, status=ticket.status,
                       ticket_id=f"MTQ-{ticket_code.upper()}",
                       message=f"This ticket {label}.")

    claimed = db.session.execute(
        update(MetroTicket)
        .where(
            MetroTicket.id == ticket.id,
            MetroTicket.status == "VALID",
            MetroTicket.expires_at > now,
        )
        .values(status="USED", validated_at=now, validated_by_id=session["user_id"])
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:
        db.session.rollback()
        ticket = db.session.get(MetroTicket, ticket.id)
        if ticket and ticket.status == "VALID":
            db.session.execute(
                update(MetroTicket)
                .where(MetroTicket.id == ticket.id, MetroTicket.status == "VALID")
                .values(status="EXPIRED")
            )
            db.session.commit()
            return jsonify(valid=False, status="EXPIRED",
                           ticket_id=f"MTQ-{ticket_code.upper()}",
                           message="This ticket has expired.")
        status = ticket.status if ticket else "INVALID"
        message = "This ticket has already been validated." if status == "USED" else "This ticket is not valid."
        return jsonify(valid=False, status=ticket.status if ticket else "INVALID",
                       ticket_id=f"MTQ-{ticket_code.upper()}",
                       message=message)
    db.session.commit()
    return jsonify(
        valid=True,
        status="USED",
        ticket_id=f"MTQ-{ticket_code.upper()}",
        source=ticket.source_station,
        destination=ticket.destination_station,
        fare=f"{ticket.fare:.2f}",
        message="Ticket validated successfully.",
    )
