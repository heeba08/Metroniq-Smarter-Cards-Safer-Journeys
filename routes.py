import hmac
import base64
import hashlib
import io
import random
import re
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import qrcode
from flask import current_app, Response, render_template, request, redirect, url_for, session, flash, jsonify, abort
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from app.main import main
from app.models import (
    User, MetroCard, Wallet, Transaction, PaymentTransaction, TransactionRequest, ReplacementRequest,
    Notification, SecurityEvent, MetroTicket,
)
from app import db
from app.services import add_notification, log_security_event
from app.stations import (
    MINIMUM_SIMULATED_FARE,
    STATIONS,
    STATIONS_BY_LINE,
    STATION_ORDER,
    calculate_simulated_fare,
)
from app.utils import login_required, parse_money


VALID_CARD_COLORS = {"blue", "green", "purple", "red", "teal"}
VALID_UPI_APPS = {"google_pay", "phonepe", "paytm", "other_upi"}
DEMO_UPI_PIN = "123456"
TICKET_VALIDITY = timedelta(hours=2)


def _ticket_qr_payload(ticket_code):
    secret = current_app.config["SECRET_KEY"].encode("utf-8")
    signature = hmac.new(secret, ticket_code.encode("ascii"), hashlib.sha256).hexdigest()
    return f"METRONIQ|{ticket_code}|{signature}"


def _ticket_qr_data(ticket_code):
    image = qrcode.make(_ticket_qr_payload(ticket_code))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _ticket_rows(tickets):
    now = datetime.now(timezone.utc)
    rows = []
    expired_ids = []
    for ticket in tickets:
        expiry = ticket.expires_at
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        if ticket.status == "VALID" and expiry <= now:
            expired_ids.append(ticket.id)
            ticket.status = "EXPIRED"
        qr_data = _ticket_qr_data(ticket.ticket_code) if ticket.status == "VALID" else None
        rows.append({
            "ticket": ticket,
            "display_id": f"MTQ-{ticket.ticket_code.upper()}",
            "qr_data": qr_data,
        })
    if expired_ids:
        db.session.commit()
    return rows


# ---- landing & static ----

@main.route("/")
def index():
    return render_template("landing.html")


@main.route("/dashboard")
@login_required
def dashboard():
    user = db.session.get(User, session["user_id"])
    cards = MetroCard.query.filter_by(user_id=user.id).all()
    wallet = user.wallet
    txns = Transaction.query.filter_by(user_id=user.id).order_by(Transaction.created_at.desc()).limit(6).all()
    notifs = Notification.query.filter_by(user_id=user.id).order_by(Notification.created_at.desc()).limit(4).all()

    total_balance = sum(c.balance for c in cards) + (wallet.balance if wallet else 0)
    active_cards = sum(1 for c in cards if c.is_active)
    blocked_cards = sum(1 for c in cards if c.is_blocked)
    lost_cards = sum(1 for c in cards if c.is_lost)

    return render_template(
        "dashboard.html",
        user=user,
        cards=cards,
        wallet=wallet,
        txns=txns,
        notifs=notifs,
        total_balance=total_balance,
        active_cards=active_cards,
        blocked_cards=blocked_cards,
        lost_cards=lost_cards,
    )


@main.route("/profile")
@login_required
def profile():
    user = db.session.get(User, session["user_id"])
    events = SecurityEvent.query.filter_by(user_id=user.id).order_by(SecurityEvent.created_at.desc()).limit(8).all()
    return render_template("profile.html", user=user, events=events)


@main.route("/preferences", methods=["POST"])
def save_preferences():
    data = request.get_json(silent=True) or {}
    theme = data.get("theme")
    language = data.get("language")
    if theme not in {"dark", "light"} or language not in {"en", "kn", "hi"}:
        return jsonify(ok=False, message="Choose a supported theme and language."), 400

    user_id = session.get("user_id")
    if user_id:
        from app.models import UserPreference

        preference = db.session.get(UserPreference, user_id)
        if preference is None:
            preference = UserPreference(user_id=user_id)
            db.session.add(preference)
        preference.theme = theme
        preference.language = language
        db.session.commit()
    return jsonify(ok=True)


# ---- metro cards ----

def _generate_card_number():
    while True:
        num = "5MS" + "".join(str(random.randint(0, 9)) for _ in range(13))
        if not MetroCard.query.filter_by(card_number=num).first():
            return num


@main.route("/cards")
@login_required
def cards():
    user = db.session.get(User, session["user_id"])
    cards = MetroCard.query.filter_by(user_id=user.id).order_by(MetroCard.created_at.desc()).all()
    transferred_card_ids = {
        card_id
        for (card_id,) in Transaction.query.with_entities(Transaction.card_id)
        .filter(
            Transaction.user_id == user.id,
            Transaction.type == "transfer_to_wallet",
            Transaction.card_id.in_([card.id for card in cards]),
        )
        .distinct()
        .all()
    } if cards else set()
    return render_template(
        "cards.html",
        user=user,
        cards=cards,
        transferred_card_ids=transferred_card_ids,
        recharge_keys={card.id: secrets.token_hex(16) for card in cards},
    )


@main.route("/cards/add", methods=["POST"])
@login_required
def add_card():
    user = db.session.get(User, session["user_id"])
    holder_name = request.form.get("holder_name", "").strip()
    color = request.form.get("color", "blue")

    if not 2 <= len(holder_name) <= 120:
        flash("Please enter a valid cardholder name.", "danger")
        return redirect(url_for("main.cards"))
    if color not in VALID_CARD_COLORS:
        flash("Please select a valid card color.", "danger")
        return redirect(url_for("main.cards"))

    card = MetroCard(
        card_number=_generate_card_number(),
        user_id=user.id,
        holder_name=holder_name,
        balance=0.0,
        status="active",
        color=color,
    )
    db.session.add(card)
    db.session.commit()

    t = Transaction(
        user_id=user.id, card_id=card.id, type="card_issued",
        amount=0.0, description=f"New metro card issued ({card.card_number})",
    )
    db.session.add(t)
    db.session.commit()

    log_security_event(user.id, "CARD_ISSUED", f"New card {card.card_number} issued.", "info")
    add_notification(user.id, "Card Issued", f"Your new metro card ending in {card.card_number[-4:]} is ready to use.", "success")
    flash("Metro card added successfully.", "success")
    return redirect(url_for("main.cards"))


@main.route("/cards/<int:card_id>")
@login_required
def card_detail(card_id):
    user = db.session.get(User, session["user_id"])
    card = db.get_or_404(MetroCard, card_id)
    if card.user_id != user.id:
        abort(403)
    txns = Transaction.query.filter_by(card_id=card.id).order_by(Transaction.created_at.desc()).limit(20).all()
    return render_template(
        "card_detail.html",
        user=user,
        card=card,
        txns=txns,
        recharge_key=secrets.token_hex(16),
    )


# ---- recharge ----

@main.route("/cards/<int:card_id>/recharge", methods=["POST"])
@login_required
def recharge_card(card_id):
    user = db.session.get(User, session["user_id"])
    card = db.get_or_404(MetroCard, card_id)
    if card.user_id != user.id:
        abort(403)

    if not card.is_active:
        flash("Only active cards can be recharged.", "danger")
        return redirect(url_for("main.card_detail", card_id=card.id))

    data = request.get_json(silent=True) if request.is_json else request.form
    if data is None or not hasattr(data, "get"):
        return jsonify(ok=False, message="Invalid payment request."), 400
    amount = parse_money(data.get("amount"))
    if amount is None:
        return jsonify(ok=False, message="Please enter a valid amount."), 400
    if amount > Decimal("10000.00"):
        return jsonify(ok=False, message="Maximum recharge amount is ₹10,000."), 400

    selected_app = data.get("selected_upi_app", "")
    if not isinstance(selected_app, str) or selected_app not in VALID_UPI_APPS:
        return jsonify(ok=False, message="Please select a valid UPI app."), 400
    idempotency_key = data.get("idempotency_key", "")
    if not idempotency_key:
        idempotency_key = secrets.token_hex(16)
    if not isinstance(idempotency_key, str) or not re.fullmatch(r"[a-fA-F0-9]{32}", idempotency_key):
        return jsonify(ok=False, message="Please start the payment again."), 400

    payment = PaymentTransaction.query.filter_by(idempotency_key=idempotency_key).first()
    if payment:
        if (
            payment.user_id != user.id
            or payment.card_id != card.id
            or payment.amount != amount
            or payment.selected_upi_app != selected_app
        ):
            abort(409)
        return redirect(url_for("main.demo_payment_detail", payment_id=payment.id))

    payment = PaymentTransaction(
        user_id=user.id,
        card_id=card.id,
        idempotency_key=idempotency_key,
        amount=amount,
        selected_upi_app=selected_app,
        status="pending",
    )
    db.session.add(payment)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        existing = PaymentTransaction.query.filter_by(idempotency_key=idempotency_key).first()
        if not existing:
            raise
        if (
            existing.user_id != user.id
            or existing.card_id != card.id
            or existing.amount != amount
            or existing.selected_upi_app != selected_app
        ):
            abort(409)
        return redirect(url_for("main.demo_payment_detail", payment_id=existing.id))

    return redirect(url_for("main.demo_payment_detail", payment_id=payment.id))


def _settle_demo_payment(payment):
    if payment.status == "paid":
        return True
    if payment.status != "pending":
        return False

    claimed = db.session.execute(
        update(PaymentTransaction)
        .where(
            PaymentTransaction.id == payment.id,
            PaymentTransaction.status == "pending",
        )
        .values(status="paid")
    )
    if claimed.rowcount != 1:
        db.session.expire(payment)
        return payment.status == "paid"

    card = db.session.execute(
        update(MetroCard)
        .where(
            MetroCard.id == payment.card_id,
            MetroCard.user_id == payment.user_id,
            MetroCard.status == "active",
        )
        .values(balance=MetroCard.balance + float(payment.amount))
    )
    if card.rowcount != 1:
        payment.status = "failed"
        db.session.commit()
        return False

    metro_card = db.session.get(MetroCard, payment.card_id)
    amount = Decimal(payment.amount)
    db.session.add(Transaction(
        user_id=payment.user_id,
        card_id=payment.card_id,
        type="recharge",
        amount=float(amount),
        description=(
            f"DEMO PAYMENT — Card recharged with ₹{amount:.2f} "
            f"(Txn ID: {payment.transaction_id})"
        ),
    ))
    db.session.commit()

    log_security_event(
        payment.user_id,
        "CARD_RECHARGED",
        f"Demo payment {payment.transaction_id} added ₹{amount:.2f} to a metro card.",
        "info",
    )
    add_notification(
        payment.user_id,
        "Demo Recharge Complete",
        f"₹{amount:.2f} added to card ending {metro_card.card_number[-4:]} via simulated UPI.",
        "success",
    )
    return True


@main.route("/payments/demo/<int:payment_id>")
@login_required
def demo_payment_detail(payment_id):
    user = db.session.get(User, session["user_id"])
    payment = db.get_or_404(PaymentTransaction, payment_id)
    if not payment.is_demo:
        abort(404)
    if payment.user_id != user.id:
        abort(403)
    card = db.get_or_404(MetroCard, payment.card_id)
    return render_template("demo_payment.html", user=user, payment=payment, card=card)


@main.route("/payments/demo/<int:payment_id>/authenticate", methods=["POST"])
@login_required
def authenticate_demo_payment(payment_id):
    payment = db.get_or_404(PaymentTransaction, payment_id)
    if not payment.is_demo:
        abort(404)
    if payment.user_id != session["user_id"]:
        abort(403)
    if payment.status != "pending":
        return redirect(url_for("main.demo_payment_detail", payment_id=payment.id))

    demo_pin = request.form.get("demo_pin", "")
    if not isinstance(demo_pin, str) or not re.fullmatch(r"[0-9]{6}", demo_pin) or not hmac.compare_digest(demo_pin, DEMO_UPI_PIN):
        db.session.execute(
            update(PaymentTransaction)
            .where(
                PaymentTransaction.id == payment.id,
                PaymentTransaction.status == "pending",
            )
            .values(status="failed")
        )
        db.session.commit()
        return redirect(url_for("main.demo_payment_detail", payment_id=payment.id))

    _settle_demo_payment(payment)
    return redirect(url_for("main.demo_payment_detail", payment_id=payment.id))


@main.route("/payments/demo/<int:payment_id>/cancel", methods=["POST"])
@login_required
def cancel_demo_payment(payment_id):
    payment = db.get_or_404(PaymentTransaction, payment_id)
    if not payment.is_demo:
        abort(404)
    if payment.user_id != session["user_id"]:
        abort(403)
    db.session.execute(
        update(PaymentTransaction)
        .where(
            PaymentTransaction.id == payment.id,
            PaymentTransaction.status == "pending",
        )
        .values(status="cancelled")
    )
    db.session.commit()
    return redirect(url_for("main.demo_payment_detail", payment_id=payment.id))


# ---- simulated journey ----

@main.route("/journey", methods=["GET", "POST"])
@login_required
def journey():
    user = db.session.get(User, session["user_id"])
    cards = MetroCard.query.filter_by(user_id=user.id, status="active").all()

    if request.method == "POST":
        card_id = request.form.get("card_id", type=int)
        from_station = request.form.get("from_station", "").strip()
        to_station = request.form.get("to_station", "").strip()

        card = db.get_or_404(MetroCard, card_id)
        if card.user_id != user.id:
            abort(403)
        if not card.is_active:
            flash("This card cannot be used for travel.", "danger")
            return redirect(url_for("main.journey"))
        if from_station == to_station:
            flash("Origin and destination cannot be the same.", "danger")
            return redirect(url_for("main.journey"))
        if from_station not in STATION_ORDER or to_station not in STATION_ORDER:
            flash("Please select valid stations.", "danger")
            return redirect(url_for("main.journey"))

        fare = calculate_simulated_fare(from_station, to_station)
        if card.balance < fare:
            flash(f"Insufficient balance. Fare is ₹{fare}. Please recharge.", "danger")
            return redirect(url_for("main.journey"))

        card.balance = float(Decimal(str(card.balance)) - Decimal(fare))
        t = Transaction(
            user_id=user.id, card_id=card.id, type="journey",
            amount=-fare,
            description=f"Metro journey: {from_station} → {to_station}",
        )
        db.session.add(t)
        db.session.commit()

        log_security_event(user.id, "JOURNEY_COMPLETED", f"Metro journey completed; ₹{fare} fare charged to card ending {card.card_number[-4:]}.", "info")
        flash(f"Journey completed: {from_station} → {to_station}. Simulated fare ₹{fare} deducted.", "success")
        return redirect(url_for("main.transactions"))

    return render_template(
        "journey.html",
        user=user,
        cards=cards,
        station_lines=STATIONS_BY_LINE.items(),
        stations=STATIONS,
        station_order=STATION_ORDER,
        minimum_fare=MINIMUM_SIMULATED_FARE,
    )


# ---- QR metro tickets ----

@main.route("/tickets", methods=["GET", "POST"])
@login_required
def tickets():
    user = db.session.get(User, session["user_id"])
    cards = MetroCard.query.filter_by(user_id=user.id, status="active").order_by(MetroCard.created_at.desc()).all()

    if request.method == "POST":
        card_id = request.form.get("card_id", type=int)
        from_station = request.form.get("from_station", "").strip()
        to_station = request.form.get("to_station", "").strip()
        card = db.session.get(MetroCard, card_id) if card_id else None
        if not card or card.user_id != user.id:
            abort(403 if card else 400)
        if not card.is_active:
            flash("Only active cards can be used to buy a ticket.", "danger")
            return redirect(url_for("main.tickets"))
        if from_station not in STATION_ORDER or to_station not in STATION_ORDER:
            flash("Please select valid stations.", "danger")
            return redirect(url_for("main.tickets"))
        if from_station == to_station:
            flash("Origin and destination cannot be the same.", "danger")
            return redirect(url_for("main.tickets"))

        fare = Decimal(calculate_simulated_fare(from_station, to_station)).quantize(Decimal("0.01"))
        charged = db.session.execute(
            update(MetroCard)
            .where(
                MetroCard.id == card.id,
                MetroCard.user_id == user.id,
                MetroCard.status == "active",
                MetroCard.balance >= float(fare),
            )
            .values(balance=MetroCard.balance - float(fare))
            .execution_options(synchronize_session=False)
        )
        if charged.rowcount != 1:
            db.session.rollback()
            flash(f"Insufficient card balance. Ticket fare is ₹{fare:.2f}. Please recharge.", "danger")
            return redirect(url_for("main.tickets"))

        now = datetime.now(timezone.utc)
        ticket = MetroTicket(
            ticket_code=secrets.token_hex(16),
            user_id=user.id,
            card_id=card.id,
            source_station=from_station,
            destination_station=to_station,
            fare=fare,
            status="VALID",
            created_at=now,
            expires_at=now + TICKET_VALIDITY,
        )
        db.session.add(ticket)
        db.session.add(Transaction(
            user_id=user.id,
            card_id=card.id,
            type="ticket",
            amount=-float(fare),
            description=f"QR metro ticket: {from_station} → {to_station}",
        ))
        db.session.commit()
        log_security_event(
            user.id,
            "TICKET_CREATED",
            f"QR ticket MTQ-{ticket.ticket_code.upper()} created for {from_station} to {to_station}.",
            "info",
        )
        add_notification(
            user.id,
            "Metro Ticket Ready",
            f"Your QR ticket from {from_station} to {to_station} is ready.",
            "success",
        )
        flash("Your metro ticket was created successfully.", "success")
        return redirect(url_for("main.tickets", ticket=ticket.ticket_code) + f"#ticket-{ticket.ticket_code}")

    ticket_list = MetroTicket.query.filter_by(user_id=user.id).order_by(MetroTicket.created_at.desc()).all()
    return render_template(
        "tickets.html",
        user=user,
        cards=cards,
        tickets=_ticket_rows(ticket_list),
        stations=STATIONS,
        station_order=STATION_ORDER,
        minimum_fare=MINIMUM_SIMULATED_FARE,
    )


@main.route("/tickets/<string:ticket_code>")
@login_required
def ticket_detail(ticket_code):
    user = db.session.get(User, session["user_id"])
    ticket = MetroTicket.query.filter_by(ticket_code=ticket_code, user_id=user.id).first_or_404()
    _ticket_rows([ticket])
    return render_template(
        "digital_ticket.html",
        user=user,
        ticket=ticket,
        display_id=f"MTQ-{ticket.ticket_code.upper()}",
        qr_data=_ticket_qr_data(ticket.ticket_code),
    )


@main.route("/tickets/<string:ticket_code>/download")
@login_required
def download_ticket(ticket_code):
    user = db.session.get(User, session["user_id"])
    ticket = MetroTicket.query.filter_by(ticket_code=ticket_code, user_id=user.id).first_or_404()
    _ticket_rows([ticket])
    display_id = f"MTQ-{ticket.ticket_code.upper()}"
    svg = render_template(
        "ticket_download.svg",
        user=user,
        ticket=ticket,
        display_id=display_id,
        qr_data=_ticket_qr_data(ticket.ticket_code),
    )
    return Response(
        svg,
        mimetype="image/svg+xml",
        headers={"Content-Disposition": f'attachment; filename="metroniq-{display_id}.svg"'},
    )


# ---- lost card workflow ----

@main.route("/cards/<int:card_id>/report-lost", methods=["POST"])
@login_required
def report_lost(card_id):
    user = db.session.get(User, session["user_id"])
    card = db.get_or_404(MetroCard, card_id)
    if card.user_id != user.id:
        abort(403)

    if card.is_blocked:
        flash("This card is already blocked.", "warning")
        return redirect(url_for("main.card_detail", card_id=card.id))
    if card.is_lost:
        flash("This card has already been reported lost.", "warning")
        return redirect(url_for("main.card_detail", card_id=card.id))

    card.status = "lost"
    db.session.commit()

    log_security_event(user.id, "CARD_REPORTED_LOST", f"Card {card.card_number} reported as lost.", "warning")
    add_notification(user.id, "Card Reported Lost", f"Card ending {card.card_number[-4:]} marked as lost. Verify your PIN to block it.", "warning")
    flash("Card reported as lost. Please verify your PIN to block it and protect your balance.", "warning")
    return redirect(url_for("main.verify_pin", card_id=card.id))


@main.route("/cards/<int:card_id>/verify-pin", methods=["GET", "POST"])
@login_required
def verify_pin(card_id):
    user = db.session.get(User, session["user_id"])
    card = db.get_or_404(MetroCard, card_id)
    if card.user_id != user.id:
        abort(403)
    if card.status != "lost":
        flash("This card has not been reported as lost.", "warning")
        return redirect(url_for("main.card_detail", card_id=card.id))

    if request.method == "POST":
        pin = request.form.get("pin", "").strip()
        if not user.check_pin(pin):
            session.pop("pin_verified_card_id", None)
            session.pop("pin_verified_at", None)
            log_security_event(user.id, "PIN_VERIFY_FAILED", "Incorrect PIN during card blocking.", "danger")
            flash("Incorrect PIN. Please try again.", "danger")
            return render_template("verify_pin.html", card=card, user=user)

        session["pin_verified_card_id"] = card.id
        session["pin_verified_at"] = datetime.now(timezone.utc).timestamp()
        log_security_event(user.id, "PIN_VERIFY_SUCCESS", "PIN verified for card blocking.", "info")
        flash("PIN verified. You can now block the card and transfer your balance.", "success")
        return redirect(url_for("main.block_card", card_id=card.id))

    return render_template("verify_pin.html", card=card, user=user)


@main.route("/cards/<int:card_id>/block", methods=["GET", "POST"])
@login_required
def block_card(card_id):
    user = db.session.get(User, session["user_id"])
    card = db.get_or_404(MetroCard, card_id)
    if card.user_id != user.id:
        abort(403)
    if card.status != "lost":
        flash("Report the card as lost and verify your PIN first.", "warning")
        return redirect(url_for("main.card_detail", card_id=card.id))

    verified_at = session.get("pin_verified_at")
    authorization_is_valid = (
        session.get("pin_verified_card_id") == card.id
        and isinstance(verified_at, (int, float))
        and 0 <= datetime.now(timezone.utc).timestamp() - verified_at <= 300
    )
    if not authorization_is_valid:
        session.pop("pin_verified_card_id", None)
        session.pop("pin_verified_at", None)
        flash("Verify your PIN before blocking this card.", "warning")
        return redirect(url_for("main.verify_pin", card_id=card.id))

    if request.method == "POST":
        card.status = "blocked"
        card.blocked_at = datetime.now(timezone.utc)
        db.session.commit()
        session.pop("pin_verified_card_id", None)
        session.pop("pin_verified_at", None)

        log_security_event(user.id, "CARD_BLOCKED", f"Card {card.card_number} blocked.", "danger")
        add_notification(user.id, "Card Blocked", f"Card ending {card.card_number[-4:]} is blocked for travel and recharges. Its remaining balance can still be transferred to your wallet.", "danger")
        flash("Card blocked successfully. It can no longer be used for travel. Transfer any remaining balance to your wallet or request a replacement.", "success")
        return redirect(url_for("main.card_detail", card_id=card.id))

    return render_template("block_card.html", card=card, user=user)


@main.route("/cards/<int:card_id>/transfer-to-wallet", methods=["GET", "POST"])
@login_required
def transfer_to_wallet(card_id):
    user = db.session.get(User, session["user_id"])
    card = db.get_or_404(MetroCard, card_id)
    if card.user_id != user.id:
        abort(403)
    if card.status not in {"active", "blocked"}:
        flash("Only active or blocked cards can transfer balance to your wallet. Report a lost card and block it first.", "warning")
        return redirect(url_for("main.card_detail", card_id=card.id))

    wallet = user.wallet
    has_previous_transfer = Transaction.query.filter_by(
        user_id=user.id, card_id=card.id, type="transfer_to_wallet"
    ).first() is not None
    latest_card_transaction = Transaction.query.filter_by(
        user_id=user.id, card_id=card.id
    ).order_by(Transaction.id.desc()).first()
    balance_already_transferred = (
        card.balance <= 0
        and latest_card_transaction is not None
        and latest_card_transaction.type == "transfer_to_wallet"
    )

    if request.method == "POST":
        amount = parse_money(request.form.get("amount"))
        if amount is None:
            flash("Please enter a positive amount with at most two decimal places.", "danger")
            return redirect(url_for("main.card_detail", card_id=card.id))

        token = request.form.get("request_token", "").strip()
        if not token or len(token) > 64:
            flash("This transfer form has expired. Please try again.", "warning")
            return redirect(url_for("main.transfer_to_wallet", card_id=card.id))
        if TransactionRequest.query.filter_by(token=token).first():
            flash("This transfer was already submitted.", "info")
            return redirect(url_for("main.card_detail", card_id=card.id))

        pin = request.form.get("pin", "").strip()
        if not user.check_pin(pin):
            log_security_event(user.id, "BALANCE_TRANSFER_PIN_FAILED", f"Incorrect PIN during transfer from card ending {card.card_number[-4:]}.", "warning")
            flash("Incorrect PIN. Your balances were not changed.", "danger")
            return redirect(url_for("main.transfer_to_wallet", card_id=card.id))

        if wallet is None:
            wallet = Wallet(user_id=user.id, balance=0.0)
            db.session.add(wallet)
            db.session.flush()

        updated_card = db.session.execute(
            update(MetroCard)
            .where(
                MetroCard.id == card.id,
                MetroCard.user_id == user.id,
                MetroCard.status.in_(("active", "blocked")),
                MetroCard.balance >= float(amount),
            )
            .values(balance=MetroCard.balance - float(amount))
            .execution_options(synchronize_session=False)
        )
        if updated_card.rowcount != 1:
            db.session.rollback()
            current_card = db.session.get(MetroCard, card.id)
            if current_card is None or current_card.user_id != user.id:
                abort(403)
            latest_card_transaction = Transaction.query.filter_by(
                user_id=user.id, card_id=current_card.id
            ).order_by(Transaction.id.desc()).first()
            if current_card.status not in {"active", "blocked"}:
                flash("Only active or blocked cards can transfer balance to your wallet.", "danger")
            elif (
                current_card.balance <= 0
                and latest_card_transaction is not None
                and latest_card_transaction.type == "transfer_to_wallet"
            ):
                flash("This card's remaining balance has already been transferred to your wallet.", "info")
            else:
                flash("Insufficient card balance for this transfer.", "danger")
            return redirect(url_for("main.card_detail", card_id=card.id))

        updated_wallet = db.session.execute(
            update(Wallet)
            .where(Wallet.user_id == user.id)
            .values(balance=Wallet.balance + float(amount))
            .execution_options(synchronize_session=False)
        )
        if updated_wallet.rowcount != 1:
            db.session.rollback()
            raise RuntimeError("Wallet balance could not be updated for a card transfer.")

        db.session.add(TransactionRequest(user_id=user.id, token=token))
        db.session.add(Transaction(
            user_id=user.id,
            card_id=card.id,
            type="transfer_to_wallet",
            amount=-float(amount),
            description=f"₹{amount:.2f} transferred from metro card to digital wallet.",
        ))
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("This transfer was already submitted.", "info")
            return redirect(url_for("main.card_detail", card_id=card.id))

        log_security_event(user.id, "BALANCE_TRANSFER_WALLET", f"₹{amount:.2f} moved to wallet from card ending {card.card_number[-4:]}.", "info")
        add_notification(user.id, "Balance Transferred", f"₹{amount:.2f} moved to your digital wallet.", "success")
        flash(f"₹{amount:.2f} transferred to your wallet successfully. Transfer status: completed.", "success")
        return redirect(url_for("main.card_detail", card_id=card.id))

    return render_template(
        "transfer_to_wallet.html",
        card=card,
        wallet=wallet,
        user=user,
        request_token=secrets.token_urlsafe(32),
        has_previous_transfer=has_previous_transfer,
        balance_already_transferred=balance_already_transferred,
    )


# ---- replacement card ----

@main.route("/cards/<int:card_id>/replacement", methods=["GET", "POST"])
@login_required
def replacement_card(card_id):
    user = db.session.get(User, session["user_id"])
    card = db.get_or_404(MetroCard, card_id)
    if card.user_id != user.id:
        abort(403)
    if not card.is_blocked:
        flash("Only blocked cards can be replaced.", "warning")
        return redirect(url_for("main.card_detail", card_id=card.id))

    existing = ReplacementRequest.query.filter_by(old_card_id=card.id).order_by(ReplacementRequest.id.desc()).first()
    if existing:
        if existing.new_card_id:
            flash("A replacement card has already been issued for this card.", "info")
            return redirect(url_for("main.transfer_to_card", card_id=existing.new_card_id))
        flash("A replacement request already exists for this card.", "info")
        return redirect(url_for("main.dashboard"))

    if request.method == "POST":
        holder_name = request.form.get("holder_name", "").strip()
        color = request.form.get("color", "green")
        if not 2 <= len(holder_name) <= 120:
            flash("Please enter a valid cardholder name.", "danger")
            return render_template("replacement.html", card=card, user=user)
        if color not in VALID_CARD_COLORS:
            flash("Please select a valid card color.", "danger")
            return render_template("replacement.html", card=card, user=user)

        new_card = MetroCard(
            card_number=_generate_card_number(),
            user_id=user.id,
            holder_name=holder_name,
            balance=0.0,
            status="active",
            color=color,
        )
        db.session.add(new_card)
        db.session.flush()

        req = ReplacementRequest(
            user_id=user.id, old_card_id=card.id, new_card_id=new_card.id, status="completed",
            completed_at=datetime.now(timezone.utc),
        )
        db.session.add(req)
        db.session.add(Transaction(
            user_id=user.id,
            card_id=new_card.id,
            type="card_issued",
            amount=0.0,
            description=f"Replacement metro card issued ({new_card.card_number})",
        ))
        db.session.commit()

        log_security_event(user.id, "REPLACEMENT_REQUESTED", f"Replacement card {new_card.card_number} created for blocked card {card.card_number}.", "info")
        add_notification(user.id, "Replacement Card Ready", f"Your replacement card ending {new_card.card_number[-4:]} is ready. Transfer your wallet balance to activate it.", "success")
        flash("Replacement card created. Transfer your wallet balance to it now.", "success")
        return redirect(url_for("main.transfer_to_card", card_id=new_card.id))

    return render_template("replacement.html", card=card, user=user)


@main.route("/cards/<int:card_id>/transfer-from-wallet", methods=["GET", "POST"])
@login_required
def transfer_to_card(card_id):
    user = db.session.get(User, session["user_id"])
    card = db.get_or_404(MetroCard, card_id)
    if card.user_id != user.id:
        abort(403)
    if not card.is_active:
        flash("Destination card must be active.", "warning")
        return redirect(url_for("main.card_detail", card_id=card.id))

    wallet = user.wallet

    if request.method == "POST":
        amount = parse_money(request.form.get("amount"))
        if amount is None:
            flash("Please enter a valid amount.", "danger")
            return redirect(url_for("main.transfer_to_card", card_id=card.id))

        wallet_balance = Decimal(str(wallet.balance)).quantize(Decimal("0.01"))
        if amount > wallet_balance:
            flash("Insufficient wallet balance.", "danger")
            return redirect(url_for("main.transfer_to_card", card_id=card.id))

        wallet.balance = float(wallet_balance - amount)
        card.balance = float(Decimal(str(card.balance)) + amount)
        t = Transaction(
            user_id=user.id, card_id=card.id, type="transfer_to_card",
            amount=float(amount), description=f"₹{amount:.2f} transferred from wallet to card.",
        )
        db.session.add(t)
        db.session.commit()

        log_security_event(user.id, "BALANCE_TRANSFER_CARD", f"₹{amount:.2f} moved from wallet to card ending {card.card_number[-4:]}.", "info")
        add_notification(user.id, "Wallet Transfer Complete", f"₹{amount:.2f} transferred to card ending {card.card_number[-4:]}.", "success")
        flash(f"₹{amount:.2f} transferred to your card. Your new card is ready to use.", "success")
        return redirect(url_for("main.card_detail", card_id=card.id))

    return render_template("transfer_to_card.html", card=card, wallet=wallet, user=user)


# ---- transactions ----

@main.route("/transactions")
@login_required
def transactions():
    user = db.session.get(User, session["user_id"])
    txns = Transaction.query.filter_by(user_id=user.id).order_by(Transaction.created_at.desc()).all()
    payments = PaymentTransaction.query.filter(
        PaymentTransaction.user_id == user.id,
        PaymentTransaction.gateway_order_id.is_(None),
        PaymentTransaction.gateway_payment_id.is_(None),
    ).order_by(PaymentTransaction.created_at.desc()).all()
    return render_template("transactions.html", user=user, txns=txns, payments=payments)


@main.route("/wallet")
@login_required
def wallet():
    user = db.session.get(User, session["user_id"])
    txns = Transaction.query.filter(
        Transaction.user_id == user.id,
        Transaction.type.in_(("transfer_to_wallet", "transfer_to_card")),
    ).order_by(Transaction.created_at.desc()).all()
    return render_template("wallet.html", user=user, wallet=user.wallet, txns=txns)


# ---- notifications ----

@main.route("/notifications")
@login_required
def notifications():
    user = db.session.get(User, session["user_id"])
    notifs = Notification.query.filter_by(user_id=user.id).order_by(Notification.created_at.desc()).all()
    return render_template("notifications.html", user=user, notifs=notifs)


@main.route("/notifications/<int:nid>/read", methods=["POST"])
@login_required
def mark_notification_read(nid):
    user = db.session.get(User, session["user_id"])
    n = db.get_or_404(Notification, nid)
    if n.user_id != user.id:
        abort(403)
    n.is_read = True
    db.session.commit()
    return jsonify({"ok": True})


@main.route("/notifications/read-all", methods=["POST"])
@login_required
def read_all_notifications():
    user = db.session.get(User, session["user_id"])
    Notification.query.filter_by(user_id=user.id, is_read=False).update({"is_read": True})
    db.session.commit()
    return jsonify({"ok": True})


# ---- security log ----

@main.route("/security")
@login_required
def security_log():
    user = db.session.get(User, session["user_id"])
    events = SecurityEvent.query.filter_by(user_id=user.id).order_by(SecurityEvent.created_at.desc()).all()
    return render_template("security.html", user=user, events=events)
