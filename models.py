from app import db
from datetime import datetime, timezone
from werkzeug.security import generate_password_hash, check_password_hash


def utcnow():
    return datetime.now(timezone.utc)


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    pin_hash = db.Column(db.String(255), nullable=True)
    phone = db.Column(db.String(20), nullable=True)
    role = db.Column(db.String(20), default="user", nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)

    cards = db.relationship("MetroCard", backref="owner", lazy=True, cascade="all, delete-orphan")
    wallet = db.relationship("Wallet", backref="owner", uselist=False, lazy=True, cascade="all, delete-orphan")
    transactions = db.relationship("Transaction", backref="user", lazy=True)
    notifications = db.relationship("Notification", backref="user", lazy=True, cascade="all, delete-orphan")
    security_events = db.relationship("SecurityEvent", backref="user", lazy=True)
    replacements = db.relationship("ReplacementRequest", backref="user", lazy=True)
    tickets = db.relationship(
        "MetroTicket",
        backref="owner",
        lazy=True,
        cascade="all, delete-orphan",
        foreign_keys="MetroTicket.user_id",
    )

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def set_pin(self, pin):
        self.pin_hash = generate_password_hash(pin)

    def check_pin(self, pin):
        if not self.pin_hash:
            return False
        return check_password_hash(self.pin_hash, pin)

    def has_pin(self):
        return self.pin_hash is not None

    @property
    def is_admin(self):
        return self.role == "admin"


class MetroCard(db.Model):
    __tablename__ = "metro_cards"

    id = db.Column(db.Integer, primary_key=True)
    card_number = db.Column(db.String(20), unique=True, nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    holder_name = db.Column(db.String(120), nullable=False)
    balance = db.Column(db.Float, default=0.0, nullable=False)
    status = db.Column(db.String(20), default="active", nullable=False)
    color = db.Column(db.String(20), default="blue")
    created_at = db.Column(db.DateTime, default=utcnow)
    blocked_at = db.Column(db.DateTime, nullable=True)

    transactions = db.relationship("Transaction", backref="card", lazy=True)
    replacements = db.relationship("ReplacementRequest", backref="old_card", lazy=True, foreign_keys="ReplacementRequest.old_card_id")

    @property
    def is_active(self):
        return self.status == "active"

    @property
    def is_blocked(self):
        return self.status == "blocked"

    @property
    def is_lost(self):
        return self.status == "lost"


class Wallet(db.Model):
    __tablename__ = "wallets"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), unique=True, nullable=False)
    balance = db.Column(db.Float, default=0.0, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)

    @property
    def formatted_balance(self):
        return f"₹{self.balance:.2f}"


class Transaction(db.Model):
    __tablename__ = "transactions"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    card_id = db.Column(db.Integer, db.ForeignKey("metro_cards.id"), nullable=True)
    type = db.Column(db.String(40), nullable=False)
    amount = db.Column(db.Float, nullable=False)
    description = db.Column(db.String(255), nullable=False)
    status = db.Column(db.String(20), default="completed", nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)

    @property
    def is_credit(self):
        return self.amount >= 0

    @property
    def formatted_amount(self):
        return f"₹{abs(self.amount):.2f}"


class PaymentTransaction(db.Model):
    __tablename__ = "payment_transactions"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    card_id = db.Column(db.Integer, db.ForeignKey("metro_cards.id"), nullable=False, index=True)
    idempotency_key = db.Column(db.String(64), unique=True, nullable=False)
    gateway_order_id = db.Column(db.String(80), unique=True, nullable=True)
    gateway_payment_id = db.Column(db.String(80), unique=True, nullable=True)
    amount = db.Column(db.Numeric(10, 2), nullable=False)
    currency = db.Column(db.String(3), default="INR", nullable=False)
    selected_upi_app = db.Column(db.String(24), nullable=False)
    status = db.Column(db.String(20), default="pending", nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)
    card = db.relationship("MetroCard")

    @property
    def transaction_id(self):
        return f"MTQ-DEMO-{self.id:08d}"

    @property
    def selected_upi_app_label(self):
        return {
            "google_pay": "Google Pay",
            "phonepe": "PhonePe",
            "paytm": "Paytm",
            "other_upi": "Other UPI apps",
        }.get(self.selected_upi_app, "UPI")

    @property
    def is_demo(self):
        return not self.gateway_order_id and not self.gateway_payment_id


class TransactionRequest(db.Model):
    __tablename__ = "transaction_requests"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    token = db.Column(db.String(64), unique=True, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)


class ReplacementRequest(db.Model):
    __tablename__ = "replacement_requests"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    old_card_id = db.Column(db.Integer, db.ForeignKey("metro_cards.id"), nullable=True)
    new_card_id = db.Column(db.Integer, db.ForeignKey("metro_cards.id"), nullable=True)
    status = db.Column(db.String(20), default="pending", nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)
    completed_at = db.Column(db.DateTime, nullable=True)


class Notification(db.Model):
    __tablename__ = "notifications"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    title = db.Column(db.String(150), nullable=False)
    message = db.Column(db.String(400), nullable=False)
    type = db.Column(db.String(30), default="info")
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=utcnow)


class SecurityEvent(db.Model):
    __tablename__ = "security_events"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    event_type = db.Column(db.String(60), nullable=False)
    description = db.Column(db.String(400), nullable=False)
    severity = db.Column(db.String(20), default="info")
    ip_address = db.Column(db.String(45), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow)


class ActiveLoginSession(db.Model):
    __tablename__ = "active_login_sessions"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), unique=True, nullable=False, index=True)
    token_hash = db.Column(db.String(64), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)


class UserPreference(db.Model):
    __tablename__ = "user_preferences"

    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    theme = db.Column(db.String(10), default="dark", nullable=False)
    language = db.Column(db.String(5), default="en", nullable=False)


class MetroTicket(db.Model):
    __tablename__ = "metro_tickets"

    id = db.Column(db.Integer, primary_key=True)
    ticket_code = db.Column(db.String(48), unique=True, nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    card_id = db.Column(db.Integer, db.ForeignKey("metro_cards.id"), nullable=False)
    source_station = db.Column(db.String(120), nullable=False)
    destination_station = db.Column(db.String(120), nullable=False)
    fare = db.Column(db.Numeric(10, 2), nullable=False)
    status = db.Column(db.String(10), default="VALID", nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False, index=True)
    validated_at = db.Column(db.DateTime, nullable=True)
    validated_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    card = db.relationship("MetroCard")
