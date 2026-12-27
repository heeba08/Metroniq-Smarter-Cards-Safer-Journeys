import re
import unittest
import uuid
from datetime import timedelta
from html.parser import HTMLParser
from xml.etree import ElementTree

from app import create_app, db
from app.models import (
    ActiveLoginSession, MetroCard, MetroTicket, Notification, PaymentTransaction, SecurityEvent,
    Transaction, TransactionRequest, User, UserPreference, Wallet,
)
from app.stations import STATIONS, STATIONS_BY_LINE, STATION_ORDER, calculate_simulated_fare
from config import Config


class JourneyStationOptionParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.current_select = None
        self.options = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "select" and attrs.get("name") in {"from_station", "to_station"}:
            self.current_select = attrs["name"]
            self.options[self.current_select] = []
        elif tag == "option" and self.current_select:
            self.options[self.current_select].append(attrs.get("value"))

    def handle_endtag(self, tag):
        if tag == "select":
            self.current_select = None


class TestConfig(Config):
    TESTING = True
    SECRET_KEY = "test-secret"
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    CSRF_ENABLED = False

class MetroSecureWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app(TestConfig)
        self.client = self.app.test_client()
        self.register_and_login()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def register_and_login(self, email="rider@example.com"):
        self.client.post("/register", data={
            "name": "Metro Rider",
            "email": email,
            "password": "secure-pass",
            "confirm_password": "secure-pass",
            "pin": "1234",
        })
        self.client.post("/login", data={"email": email, "password": "secure-pass"})

    def add_card(self, holder_name="Metro Rider"):
        response = self.client.post("/cards/add", data={"holder_name": holder_name, "color": "blue"})
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            return MetroCard.query.filter_by(holder_name=holder_name).order_by(MetroCard.id.desc()).first().id

    def transfer_token(self, card_id):
        response = self.client.get(f"/cards/{card_id}/transfer-to-wallet")
        self.assertEqual(response.status_code, 200)
        match = re.search(rb'name="request_token" value="([^"]+)"', response.data)
        self.assertIsNotNone(match)
        return match.group(1).decode()

    def create_demo_payment(self, card_id, amount, selected_upi_app="google_pay", idempotency_key=None):
        idempotency_key = idempotency_key or uuid.uuid4().hex
        response = self.client.post(
            f"/cards/{card_id}/recharge",
            json={
                "amount": str(amount),
                "selected_upi_app": selected_upi_app,
                "idempotency_key": idempotency_key,
            },
        )
        self.assertEqual(response.status_code, 302, response.get_data(as_text=True))
        match = re.search(r"/payments/demo/(\d+)$", response.headers["Location"])
        self.assertIsNotNone(match)
        payment_id = int(match.group(1))
        detail = self.client.get(response.headers["Location"])
        self.assertEqual(detail.status_code, 200)
        return {"payment_id": payment_id, "url": response.headers["Location"]}, idempotency_key

    def complete_recharge(self, card_id, amount, selected_upi_app="google_pay"):
        payment, _ = self.create_demo_payment(card_id, amount, selected_upi_app)
        response = self.client.post(
            f"/payments/demo/{payment['payment_id']}/authenticate",
            data={"demo_pin": "123456"},
        )
        self.assertEqual(response.status_code, 302)
        result = self.client.get(response.headers["Location"])
        self.assertEqual(result.status_code, 200)
        self.assertIn(b"Payment Successful", result.data)
        return payment

    def test_recharge_and_partial_transfer_update_balances_and_wallet_history(self):
        card_id = self.add_card()
        cards_page = self.client.get("/cards")
        self.assertIn(b"Recharge / Add Balance", cards_page.data)
        self.assertIn(b"Pay (Demo)", cards_page.data)
        self.assertNotIn(b"Razorpay", cards_page.data)
        self.complete_recharge(card_id, "100.00")

        transfer_data = {
            "amount": "35.25",
            "pin": "1234",
            "request_token": self.transfer_token(card_id),
        }
        response = self.client.post(f"/cards/{card_id}/transfer-to-wallet", data=transfer_data)
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            card = db.session.get(MetroCard, card_id)
            wallet = Wallet.query.filter_by(user_id=card.user_id).one()
            self.assertEqual(card.balance, 64.75)
            self.assertEqual(wallet.balance, 35.25)
            transfer = Transaction.query.filter_by(type="transfer_to_wallet").one()
            self.assertEqual(transfer.amount, -35.25)
            self.assertEqual(transfer.card_id, card_id)
            self.assertEqual(TransactionRequest.query.count(), 1)

        wallet_page = self.client.get("/wallet")
        self.assertEqual(wallet_page.status_code, 200)
        self.assertIn(b"Current Balance", wallet_page.data)
        self.assertIn(b"Received from card", wallet_page.data)
        self.assertIn(b"35.25", wallet_page.data)

        duplicate = self.client.post(f"/cards/{card_id}/transfer-to-wallet", data=transfer_data)
        self.assertEqual(duplicate.status_code, 302)
        with self.app.app_context():
            card = db.session.get(MetroCard, card_id)
            wallet = Wallet.query.filter_by(user_id=card.user_id).one()
            self.assertEqual(card.balance, 64.75)
            self.assertEqual(wallet.balance, 35.25)
            self.assertEqual(Transaction.query.filter_by(type="transfer_to_wallet").count(), 1)

    def test_demo_payment_credits_once_and_is_visible_in_history(self):
        card_id = self.add_card()
        payment, _ = self.create_demo_payment(card_id, "50.00", idempotency_key="a" * 32)
        duplicate, _ = self.create_demo_payment(card_id, "50.00", idempotency_key="a" * 32)
        self.assertEqual(payment["payment_id"], duplicate["payment_id"])

        with self.app.app_context():
            self.assertEqual(db.session.get(MetroCard, card_id).balance, 0.0)
            self.assertEqual(PaymentTransaction.query.one().status, "pending")
            self.assertEqual(Transaction.query.filter_by(type="recharge").count(), 0)

        detail = self.client.get(payment["url"])
        self.assertIn(b"DEMO PAYMENT / SIMULATION", detail.data)
        self.assertIn(b"Google Pay", detail.data)
        self.assertIn(b"50.00", detail.data)
        self.assertIn(b"123456", detail.data)
        self.assertIn(b'data-demo-key="9"', detail.data)
        self.assertIn(b"Confirm Payment", detail.data)

        verified = self.client.post(
            f"/payments/demo/{payment['payment_id']}/authenticate",
            data={"demo_pin": "123456"},
        )
        self.assertEqual(verified.status_code, 302)
        self.assertIn(b"Payment Processing", self.client.get(verified.headers["Location"]).data)
        duplicate_auth = self.client.post(
            f"/payments/demo/{payment['payment_id']}/authenticate",
            data={"demo_pin": "123456"},
        )
        self.assertEqual(duplicate_auth.status_code, 302)
        with self.app.app_context():
            self.assertEqual(db.session.get(MetroCard, card_id).balance, 50.0)
            self.assertEqual(PaymentTransaction.query.one().status, "paid")
            self.assertEqual(Transaction.query.filter_by(type="recharge").count(), 1)
            self.assertIn(PaymentTransaction.query.one().transaction_id, Transaction.query.filter_by(type="recharge").one().description)
            self.assertNotIn("123456", str(PaymentTransaction.query.one().__dict__))

        history = self.client.get("/transactions")
        self.assertIn(b"Demo UPI Payment Attempts", history.data)
        self.assertIn(b"MTQ-DEMO-00000001", history.data)
        self.assertIn(b"Payment Successful", self.client.get(payment["url"]).data)

    def test_incorrect_demo_pin_and_cancelled_payment_do_not_credit(self):
        card_id = self.add_card()
        failed, _ = self.create_demo_payment(card_id, "25.00", "phonepe")
        response = self.client.post(
            f"/payments/demo/{failed['payment_id']}/authenticate",
            data={"demo_pin": "123455"},
        )
        self.assertEqual(response.status_code, 302)
        failed_page = self.client.get(response.headers["Location"])
        self.assertIn(b"Payment Failed", failed_page.data)
        self.assertIn(b"balance has not changed", failed_page.data)

        cancelled, _ = self.create_demo_payment(card_id, "25.00", "paytm")
        response = self.client.post(f"/payments/demo/{cancelled['payment_id']}/cancel")
        self.assertEqual(response.status_code, 302)
        cancelled_page = self.client.get(response.headers["Location"])
        self.assertIn(b"Payment Cancelled", cancelled_page.data)

        with self.app.app_context():
            self.assertEqual(db.session.get(MetroCard, card_id).balance, 0.0)
            self.assertEqual(Transaction.query.filter_by(type="recharge").count(), 0)
            self.assertEqual(
                sorted(payment.status for payment in PaymentTransaction.query.all()),
                ["cancelled", "failed"],
            )
        history = self.client.get("/transactions")
        self.assertIn(b"Failed", history.data)
        self.assertIn(b"Cancelled", history.data)

    def test_card_blocked_after_demo_attempt_cannot_be_credited(self):
        card_id = self.add_card()
        payment, _ = self.create_demo_payment(card_id, "40.00")
        self.client.post(f"/cards/{card_id}/report-lost")
        self.client.post(f"/cards/{card_id}/verify-pin", data={"pin": "1234"})
        self.client.post(f"/cards/{card_id}/block")

        response = self.client.post(
            f"/payments/demo/{payment['payment_id']}/authenticate",
            data={"demo_pin": "123456"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(b"Payment Failed", self.client.get(response.headers["Location"]).data)
        with self.app.app_context():
            self.assertEqual(db.session.get(MetroCard, card_id).balance, 0.0)
            self.assertEqual(PaymentTransaction.query.one().status, "failed")
            self.assertEqual(Transaction.query.filter_by(type="recharge").count(), 0)

    def test_invalid_insufficient_and_wrong_pin_transfers_do_not_change_balances(self):
        card_id = self.add_card()
        self.complete_recharge(card_id, "50.00")

        for amount in ("0", "-1", "NaN", "1.001"):
            with self.subTest(amount=amount):
                self.client.post(f"/cards/{card_id}/transfer-to-wallet", data={
                    "amount": amount,
                    "pin": "1234",
                    "request_token": self.transfer_token(card_id),
                })

        self.client.post(f"/cards/{card_id}/transfer-to-wallet", data={
            "amount": "50.01",
            "pin": "1234",
            "request_token": self.transfer_token(card_id),
        })
        self.client.post(f"/cards/{card_id}/transfer-to-wallet", data={
            "amount": "20",
            "pin": "9999",
            "request_token": self.transfer_token(card_id),
        })
        with self.app.app_context():
            card = db.session.get(MetroCard, card_id)
            wallet = Wallet.query.filter_by(user_id=card.user_id).one()
            self.assertEqual(card.balance, 50.0)
            self.assertEqual(wallet.balance, 0.0)
            self.assertEqual(Transaction.query.filter_by(type="transfer_to_wallet").count(), 0)
            self.assertTrue(SecurityEvent.query.filter_by(event_type="BALANCE_TRANSFER_PIN_FAILED").first())

    def test_transfer_rejects_lost_and_inactive_cards(self):
        card_id = self.add_card()
        self.complete_recharge(card_id, "25.00")
        for status in ("lost", "inactive"):
            with self.subTest(status=status):
                with self.app.app_context():
                    card = db.session.get(MetroCard, card_id)
                    card.status = status
                    db.session.commit()
                self.client.post(f"/cards/{card_id}/transfer-to-wallet", data={
                    "amount": "10",
                    "pin": "1234",
                })
                with self.app.app_context():
                    card = db.session.get(MetroCard, card_id)
                    wallet = Wallet.query.filter_by(user_id=card.user_id).one()
                    self.assertEqual(card.balance, 25.0)
                    self.assertEqual(wallet.balance, 0.0)
                    self.assertEqual(Transaction.query.filter_by(type="transfer_to_wallet").count(), 0)

    def test_blocked_card_balance_can_be_transferred_once_and_cannot_travel(self):
        card_id = self.add_card()
        self.complete_recharge(card_id, "50.00")
        self.client.post(f"/cards/{card_id}/report-lost")

        self.client.post(f"/cards/{card_id}/verify-pin", data={"pin": "9999"})
        with self.client.session_transaction() as session:
            self.assertNotIn("pin_verified_card_id", session)
        self.client.post(f"/cards/{card_id}/verify-pin", data={"pin": "1234"})
        block_response = self.client.post(f"/cards/{card_id}/block")
        self.assertTrue(block_response.headers["Location"].endswith(f"/cards/{card_id}"))
        card_detail = self.client.get(f"/cards/{card_id}")
        self.assertIn(b"Transfer Remaining Balance to Wallet", card_detail.data)

        blocked_transfer_page = self.client.get(f"/cards/{card_id}/transfer-to-wallet")
        self.assertEqual(blocked_transfer_page.status_code, 200)
        self.assertIn(b"blocked card remains blocked", blocked_transfer_page.data)
        token = self.transfer_token(card_id)
        transfer_data = {"amount": "50.00", "pin": "9999", "request_token": token}
        self.client.post(f"/cards/{card_id}/transfer-to-wallet", data=transfer_data)
        with self.app.app_context():
            card = db.session.get(MetroCard, card_id)
            wallet = Wallet.query.filter_by(user_id=card.user_id).one()
            self.assertEqual(card.balance, 50.0)
            self.assertEqual(wallet.balance, 0.0)

        transfer_data["pin"] = "1234"
        first_transfer = self.client.post(f"/cards/{card_id}/transfer-to-wallet", data=transfer_data)
        self.assertEqual(first_transfer.status_code, 302)
        duplicate = self.client.post(f"/cards/{card_id}/transfer-to-wallet", data=transfer_data)
        self.assertEqual(duplicate.status_code, 302)
        with self.app.app_context():
            card = db.session.get(MetroCard, card_id)
            wallet = Wallet.query.filter_by(user_id=card.user_id).one()
            transfer = Transaction.query.filter_by(type="transfer_to_wallet", card_id=card_id).one()
            self.assertEqual(card.status, "blocked")
            self.assertEqual(card.balance, 0.0)
            self.assertEqual(wallet.balance, 50.0)
            self.assertEqual(transfer.amount, -50.0)
            self.assertEqual(transfer.status, "completed")
            self.assertIsNotNone(transfer.created_at)
            self.assertEqual(Transaction.query.filter_by(type="transfer_to_wallet", card_id=card_id).count(), 1)

        wallet_history = self.client.get("/wallet")
        self.assertIn(b"50.00", wallet_history.data)
        self.assertIn(b"Completed", wallet_history.data)
        with self.app.app_context():
            transfer = Transaction.query.filter_by(type="transfer_to_wallet", card_id=card_id).one()
            self.assertIn(transfer.created_at.strftime("%b %d, %Y").encode(), wallet_history.data)

        already_transferred = self.client.get(f"/cards/{card_id}/transfer-to-wallet")
        self.assertIn(b"already been transferred", already_transferred.data)
        journey_response = self.client.post("/journey", data={
            "card_id": card_id,
            "from_station": "Whitefield (Kadugodi)",
            "to_station": "Kengeri",
        })
        self.assertEqual(journey_response.status_code, 302)
        blocked_recharge = self.client.post(
            f"/cards/{card_id}/recharge",
            json={
                "amount": "1.00",
                "selected_upi_app": "google_pay",
                "idempotency_key": uuid.uuid4().hex,
            },
        )
        self.assertEqual(blocked_recharge.status_code, 302)
        with self.app.app_context():
            card = db.session.get(MetroCard, card_id)
            self.assertEqual(card.status, "blocked")
            self.assertEqual(card.balance, 0.0)
            self.assertEqual(Transaction.query.filter_by(type="journey", card_id=card_id).count(), 0)

    def test_my_cards_shows_confirmed_blocked_balance_transfer_and_updates_status(self):
        card_id = self.add_card()
        self.complete_recharge(card_id, "990.00")
        self.client.post(f"/cards/{card_id}/report-lost")
        self.client.post(f"/cards/{card_id}/verify-pin", data={"pin": "1234"})
        self.client.post(f"/cards/{card_id}/block")

        cards_page = self.client.get("/cards")
        self.assertEqual(cards_page.status_code, 200)
        self.assertIn(b"BLOCKED", cards_page.data)
        self.assertIn(b"990.00", cards_page.data)
        self.assertIn(b"Transfer Balance to Wallet", cards_page.data)
        self.assertIn(b'data-transfer-balance="990.00"', cards_page.data)
        self.assertIn(b'data-confirm-wallet-transfer', cards_page.data)
        self.assertIn(b"Replace", cards_page.data)

        transfer_page = self.client.get(f"/cards/{card_id}/transfer-to-wallet")
        token_match = re.search(rb'name="request_token" value="([^"]+)"', transfer_page.data)
        self.assertIsNotNone(token_match)
        response = self.client.post(f"/cards/{card_id}/transfer-to-wallet", data={
            "amount": "990.00",
            "pin": "1234",
            "request_token": token_match.group(1).decode(),
        })
        self.assertEqual(response.status_code, 302)

        updated_cards_page = self.client.get("/cards")
        self.assertIn(b"BLOCKED", updated_cards_page.data)
        self.assertIn(b"0.00", updated_cards_page.data)
        self.assertNotIn(b"Transfer Balance to Wallet", updated_cards_page.data)
        self.assertIn(b"Remaining balance already transferred to your wallet.", updated_cards_page.data)

        with self.app.app_context():
            card = db.session.get(MetroCard, card_id)
            wallet = Wallet.query.filter_by(user_id=card.user_id).one()
            self.assertEqual(card.balance, 0.0)
            self.assertEqual(card.status, "blocked")
            self.assertEqual(wallet.balance, 990.0)
            self.assertEqual(Transaction.query.filter_by(
                card_id=card_id, type="transfer_to_wallet"
            ).count(), 1)

    def test_transfer_requires_authentication_and_card_ownership(self):
        card_id = self.add_card()
        self.client.post("/logout")
        response = self.client.post(f"/cards/{card_id}/transfer-to-wallet", data={
            "amount": "1",
            "pin": "1234",
        })
        self.assertEqual(response.status_code, 302)
        self.register_and_login()
        with self.app.app_context():
            card = db.session.get(MetroCard, card_id)
            owner = User(name="Other Rider", email="other@example.com", role="user")
            owner.set_password("secure-pass")
            owner.set_pin("5678")
            db.session.add(owner)
            db.session.flush()
            db.session.add(Wallet(user_id=owner.id, balance=0.0))
            foreign_card = MetroCard(
                user_id=owner.id,
                card_number="5MS9999999999999",
                holder_name="Other Rider",
                balance=20.0,
                status="blocked",
            )
            db.session.add(foreign_card)
            db.session.commit()
            foreign_card_id = foreign_card.id

        response = self.client.post(f"/cards/{foreign_card_id}/transfer-to-wallet", data={
            "amount": "10",
            "pin": "1234",
            "request_token": "not-a-valid-owner-token",
        })
        self.assertEqual(response.status_code, 403)
        with self.app.app_context():
            self.assertEqual(db.session.get(MetroCard, foreign_card_id).balance, 20.0)
            self.assertEqual(Wallet.query.filter_by(user_id=db.session.get(MetroCard, foreign_card_id).user_id).one().balance, 0.0)
            self.assertEqual(db.session.get(MetroCard, card_id).balance, 0.0)

    def test_lost_card_recovery_and_replacement_preserve_balances(self):
        old_card_id = self.add_card()
        self.complete_recharge(old_card_id, "100.00")
        invalid_recharge = self.client.post(
            f"/cards/{old_card_id}/recharge",
            json={"amount": "NaN"},
        )
        self.assertEqual(invalid_recharge.status_code, 400)
        self.client.post(f"/cards/{old_card_id}/transfer-to-wallet", data={
            "amount": "25",
            "pin": "1234",
            "request_token": self.transfer_token(old_card_id),
        })

        self.client.post(f"/cards/{old_card_id}/report-lost")
        response = self.client.post(f"/cards/{old_card_id}/block")
        self.assertTrue(response.headers["Location"].endswith(f"/cards/{old_card_id}/verify-pin"))
        with self.app.app_context():
            self.assertEqual(db.session.get(MetroCard, old_card_id).status, "lost")
            self.assertEqual(db.session.get(MetroCard, old_card_id).balance, 75.0)

        self.client.post(f"/cards/{old_card_id}/verify-pin", data={"pin": "9999"})
        with self.client.session_transaction() as session:
            self.assertNotIn("pin_verified_card_id", session)
        self.client.post(f"/cards/{old_card_id}/verify-pin", data={"pin": "1234"})
        self.client.post(f"/cards/{old_card_id}/block")
        self.client.post(
            f"/cards/{old_card_id}/recharge",
            json={"amount": "1.00", "selected_upi_app": "google_pay", "idempotency_key": uuid.uuid4().hex},
        )
        self.client.post("/journey", data={
            "card_id": old_card_id,
            "from_station": "Whitefield (Kadugodi)",
            "to_station": "Kengeri",
        })

        with self.app.app_context():
            old_card = db.session.get(MetroCard, old_card_id)
            self.assertEqual(old_card.status, "blocked")
            self.assertEqual(old_card.balance, 75.0)

        blocked_transfer = self.client.post(f"/cards/{old_card_id}/transfer-to-wallet", data={
            "amount": "75",
            "pin": "1234",
            "request_token": self.transfer_token(old_card_id),
        })
        self.assertEqual(blocked_transfer.status_code, 302)
        replacement_response = self.client.post(
            f"/cards/{old_card_id}/replacement",
            data={"holder_name": "Metro Rider", "color": "green"},
        )
        self.assertIn("transfer-from-wallet", replacement_response.headers["Location"])

        with self.app.app_context():
            replacement = MetroCard.query.filter(MetroCard.id != old_card_id).one()
            new_card_id = replacement.id
            owner_id = replacement.user_id
            self.assertEqual(Wallet.query.filter_by(user_id=owner_id).one().balance, 100.0)
            card_count = MetroCard.query.count()

        self.client.post(
            f"/cards/{old_card_id}/replacement",
            data={"holder_name": "Second Card", "color": "red"},
        )
        self.client.post(f"/cards/{new_card_id}/transfer-from-wallet", data={"amount": "100.00"})

        with self.app.app_context():
            old_card = db.session.get(MetroCard, old_card_id)
            new_card = db.session.get(MetroCard, new_card_id)
            wallet = Wallet.query.filter_by(user_id=old_card.user_id).one()
            transactions = Transaction.query.filter_by(user_id=old_card.user_id).all()
            self.assertEqual(MetroCard.query.count(), card_count)
            self.assertEqual(old_card.balance, 0.0)
            self.assertEqual(old_card.status, "blocked")
            self.assertEqual(new_card.balance, 100.0)
            self.assertEqual(new_card.status, "active")
            self.assertEqual(wallet.balance, 0.0)
            self.assertTrue(any(t.type == "transfer_to_wallet" and t.amount == -25.0 for t in transactions))
            self.assertTrue(any(t.type == "transfer_to_wallet" and t.amount == -75.0 for t in transactions))
            self.assertTrue(any(t.type == "transfer_to_card" and t.amount == 100.0 for t in transactions))
            self.assertTrue(any(t.type == "card_issued" and t.card_id == new_card_id for t in transactions))
            self.assertTrue(SecurityEvent.query.filter_by(event_type="BALANCE_TRANSFER_CARD").first())
            self.assertTrue(Notification.query.filter_by(title="Replacement Card Ready").first())

    def test_users_cannot_view_other_users_cards_or_transactions(self):
        own_card_id = self.add_card()
        with self.app.app_context():
            other = User(name="Other Rider", email="other@example.com", role="user")
            other.set_password("secure-pass")
            db.session.add(other)
            db.session.flush()
            db.session.add(Wallet(user_id=other.id, balance=75.0))
            foreign_card = MetroCard(
                user_id=other.id,
                card_number="5MS9999999999999",
                holder_name="Other Rider",
                balance=75.0,
            )
            db.session.add(foreign_card)
            db.session.flush()
            foreign_card_id = foreign_card.id
            db.session.add(Transaction(
                user_id=other.id,
                card_id=foreign_card.id,
                type="recharge",
                amount=75.0,
                description="FOREIGN TRANSACTION",
            ))
            db.session.commit()

        response = self.client.get(f"/cards/{foreign_card_id}")
        self.assertEqual(response.status_code, 403)
        response = self.client.post(f"/cards/{foreign_card_id}/recharge", data={"amount": "10.00"})
        self.assertEqual(response.status_code, 403)
        response = self.client.post(f"/cards/{foreign_card_id}/transfer-to-wallet", data={
            "amount": "10.00",
            "pin": "1234",
            "request_token": "foreign-card-token",
        })
        self.assertEqual(response.status_code, 403)
        response = self.client.get("/transactions")
        self.assertNotIn(b"FOREIGN TRANSACTION", response.data)
        with self.app.app_context():
            self.assertEqual(db.session.get(MetroCard, foreign_card_id).balance, 75.0)
            self.assertTrue(db.session.get(MetroCard, own_card_id))

    def test_user_pages_render(self):
        card_id = self.add_card()
        paths = (
            "/dashboard",
            "/cards",
            "/wallet",
            f"/cards/{card_id}",
            "/journey",
            "/transactions",
            "/notifications",
            "/security",
            "/profile",
            "/change-pin",
        )
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)
        card_detail = self.client.get(f"/cards/{card_id}")
        self.assertIn(b"Google Pay", card_detail.data)
        self.assertIn(b"PhonePe", card_detail.data)
        self.assertIn(b"Paytm", card_detail.data)
        self.assertIn(b"Other UPI apps", card_detail.data)
        self.assertIn(b"DEMO PAYMENT / SIMULATION only", card_detail.data)

    def test_bengaluru_station_options_and_journey_validation_and_fares(self):
        card_id = self.add_card()
        self.complete_recharge(card_id, "1000.00")

        journey_page = self.client.get("/journey")
        self.assertEqual(journey_page.status_code, 200)
        parser = JourneyStationOptionParser()
        parser.feed(journey_page.get_data(as_text=True))
        self.assertEqual(len(STATIONS_BY_LINE["Purple Line"]), 24)
        self.assertEqual(len(STATIONS_BY_LINE["Green Line"]), 32)
        self.assertEqual(len(STATIONS), 55)
        self.assertEqual(parser.options["from_station"][1:], list(STATIONS))
        self.assertEqual(parser.options["to_station"][1:], list(STATIONS))
        self.assertEqual(len(parser.options["from_station"]), len(set(parser.options["from_station"])))
        self.assertEqual(len(parser.options["to_station"]), len(set(parser.options["to_station"])))
        self.assertEqual(parser.options["from_station"].count("Majestic"), 1)
        self.assertEqual(parser.options["to_station"].count("Majestic"), 1)
        self.assertIn(b'id="journeySummaryFrom"', journey_page.data)
        self.assertIn(b'id="journeySummaryTo"', journey_page.data)
        self.assertIn(b'id="journeySummaryFare"', journey_page.data)
        for line, stations in STATIONS_BY_LINE.items():
            for station in stations:
                with self.subTest(station=station):
                    self.assertIn(station.encode(), journey_page.data)
        self.assertEqual(STATIONS_BY_LINE["Purple Line"][15:18], ("Vidhana Soudha", "Central College", "Majestic"))
        self.assertEqual(STATIONS_BY_LINE["Green Line"][16], "Majestic")

        same_station = self.client.post("/journey", data={
            "card_id": card_id,
            "from_station": "Whitefield (Kadugodi)",
            "to_station": "Whitefield (Kadugodi)",
        })
        self.assertEqual(same_station.status_code, 302)
        with self.app.app_context():
            self.assertEqual(Transaction.query.filter_by(type="journey").count(), 0)

        trips = (
            ("Whitefield (Kadugodi)", "Kengeri"),
            ("Madavara", "Silk Institute"),
        )
        for source, destination in trips:
            fare = calculate_simulated_fare(source, destination)
            response = self.client.post("/journey", data={
                "card_id": card_id,
                "from_station": source,
                "to_station": destination,
            }, follow_redirects=True)
            self.assertEqual(response.status_code, 200)
            self.assertIn(f"{source} → {destination}".encode(), response.data)
            self.assertIn(f"Simulated fare ₹{fare}".encode(), response.data)
            with self.app.app_context():
                transaction = Transaction.query.filter_by(type="journey").order_by(Transaction.id.desc()).first()
                self.assertEqual(transaction.amount, -fare)
                self.assertEqual(transaction.description, f"Metro journey: {source} → {destination}")
                self.assertTrue(0 <= STATION_ORDER[source] < len(STATION_ORDER))

    def test_qr_ticket_creation_charges_card_and_admin_validation_is_one_time(self):
        card_id = self.add_card()
        self.complete_recharge(card_id, "100.00")
        page = self.client.get("/tickets")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Select source", page.data)
        self.assertIn(b"Generate QR Ticket", page.data)

        response = self.client.post("/tickets", data={
            "card_id": str(card_id),
            "from_station": "Whitefield (Kadugodi)",
            "to_station": "Kengeri",
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"data:image/png;base64,", response.data)
        self.assertIn(b"Whitefield (Kadugodi)", response.data)
        self.assertIn(b'class="ticket-qr-trigger"', response.data)
        self.assertIn(b'id="qrCodePreviewModal"', response.data)
        self.assertIn(b'data-bs-backdrop="true"', response.data)
        self.assertIn(b'aria-label="Close QR code preview"', response.data)
        self.assertIn(b'class="qr-preview-image"', response.data)

        with self.app.app_context():
            ticket = MetroTicket.query.one()
            ticket_code = ticket.ticket_code
            fare = float(ticket.fare)
            self.assertEqual(ticket.status, "VALID")
            self.assertEqual(ticket.source_station, "Whitefield (Kadugodi)")
            self.assertEqual(ticket.destination_station, "Kengeri")
            self.assertGreater(ticket.expires_at, ticket.created_at)
            self.assertEqual(db.session.get(MetroCard, card_id).balance, 100.0 - fare)
            self.assertEqual(Transaction.query.filter_by(type="ticket").one().amount, -fare)
        dashboard = self.client.get("/dashboard")
        self.assertNotIn(b"Latest Metro Ticket", dashboard.data)
        self.assertNotIn(b"ticket-qr-image", dashboard.data)
        self.assertIn(b"Your Metro Cards", dashboard.data)

        from app.main.routes import _ticket_qr_payload
        with self.app.app_context():
            payload = _ticket_qr_payload(ticket_code)

        self.client.post("/logout")
        self.client.post("/login", data={"email": "admin@metrosecure.in", "password": "admin123"})
        self.assertEqual(self.client.get("/admin/tickets/scanner").status_code, 200)
        validated = self.client.post("/admin/tickets/validate", json={"qr_payload": payload})
        self.assertEqual(validated.status_code, 200)
        self.assertTrue(validated.json["valid"])
        self.assertEqual(validated.json["status"], "USED")

        duplicate = self.client.post("/admin/tickets/validate", json={"qr_payload": payload})
        self.assertEqual(duplicate.status_code, 200)
        self.assertFalse(duplicate.json["valid"])
        self.assertEqual(duplicate.json["status"], "USED")
        altered = self.client.post(
            "/admin/tickets/validate",
            json={"qr_payload": payload.rsplit("|", 1)[0] + "|invalid"},
        )
        self.assertEqual(altered.status_code, 400)
        with self.app.app_context():
            ticket = MetroTicket.query.one()
            self.assertEqual(ticket.status, "USED")
            self.assertIsNotNone(ticket.validated_at)

    def test_ticket_detail_download_and_ownership(self):
        card_id = self.add_card()
        self.complete_recharge(card_id, "100.00")
        self.client.post("/tickets", data={
            "card_id": str(card_id),
            "from_station": "Whitefield (Kadugodi)",
            "to_station": "Kengeri",
        })
        with self.app.app_context():
            ticket = MetroTicket.query.one()
            ticket_code = ticket.ticket_code
            fare = f"₹{ticket.fare:.2f}"
            created_at = ticket.created_at.strftime("%b %d, %Y")
            expires_at = ticket.expires_at.strftime("%b %d, %Y")

        history = self.client.get("/tickets")
        self.assertIn(b'data-bs-target="#qrCodePreviewModal"', history.data)
        self.assertIn(b'class="ticket-qr-trigger"', history.data)
        self.assertIn(f'alt="QR code for MTQ-{ticket_code.upper()}"'.encode(), history.data)

        detail = self.client.get(f"/tickets/{ticket_code}")
        self.assertEqual(detail.status_code, 200)
        for expected in (
            b"Metroniq",
            b"Your ticket has been booked successfully!",
            b"Metro Rider",
            b"Whitefield (Kadugodi)",
            b"Kengeri",
            fare.encode(),
            created_at.encode(),
            expires_at.encode(),
            b"VALID",
            b"Download Ticket",
            b"data:image/png;base64,",
        ):
            self.assertIn(expected, detail.data)

        download = self.client.get(f"/tickets/{ticket_code}/download")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.mimetype, "image/svg+xml")
        self.assertIn("attachment;", download.headers["Content-Disposition"])
        self.assertIn(b"<svg", download.data)
        ElementTree.fromstring(download.data)
        self.assertIn(f"MTQ-{ticket_code.upper()}".encode(), download.data)
        self.assertIn(b"data:image/png;base64,", download.data)

        other_client = self.app.test_client()
        other_client.post("/register", data={
            "name": "Other Rider",
            "email": "other-rider@example.com",
            "password": "secure-pass",
            "confirm_password": "secure-pass",
            "pin": "5678",
        })
        other_client.post("/login", data={
            "email": "other-rider@example.com",
            "password": "secure-pass",
        })
        self.assertEqual(other_client.get(f"/tickets/{ticket_code}").status_code, 404)
        self.assertEqual(other_client.get(f"/tickets/{ticket_code}/download").status_code, 404)

    def test_second_login_invalidates_previous_client_and_logout_revokes_token(self):
        second_client = self.app.test_client()
        login = second_client.post("/login", data={
            "email": "rider@example.com",
            "password": "secure-pass",
        })
        self.assertEqual(login.status_code, 302)

        invalidated = self.client.get("/dashboard", follow_redirects=True)
        self.assertIn(b"session expired because this account was accessed elsewhere", invalidated.data)
        self.assertIn(b"Sign In", invalidated.data)
        self.assertEqual(second_client.get("/dashboard").status_code, 200)

        second_client.post("/logout")
        with self.app.app_context():
            self.assertEqual(ActiveLoginSession.query.count(), 0)
        self.assertEqual(second_client.get("/dashboard").status_code, 302)

    def test_theme_and_language_preferences_persist_for_the_account(self):
        response = self.client.post("/preferences", json={"theme": "light", "language": "kn"})
        self.assertEqual(response.status_code, 200)
        with self.app.app_context():
            rider = User.query.filter_by(email="rider@example.com").one()
            preference = db.session.get(UserPreference, rider.id)
            self.assertEqual(preference.theme, "light")
            self.assertEqual(preference.language, "kn")

        page = self.client.get("/dashboard")
        self.assertIn(b'data-theme="light"', page.data)
        self.assertIn(b'data-language="kn"', page.data)
        self.assertIn(b'id="themeToggle"', page.data)
        self.assertIn(b'id="languageSelect"', page.data)
        self.assertIn(b"translations.js", page.data)

        self.client.post("/logout")
        self.client.post("/login", data={"email": "rider@example.com", "password": "secure-pass"})
        page = self.client.get("/dashboard")
        self.assertIn(b'data-theme="light"', page.data)
        self.assertIn(b'data-language="kn"', page.data)

    def test_invalid_theme_and_language_preferences_are_rejected(self):
        response = self.client.post("/preferences", json={"theme": "neon", "language": "fr"})
        self.assertEqual(response.status_code, 400)
        with self.app.app_context():
            self.assertIsNone(UserPreference.query.first())

    def test_expired_ticket_cannot_be_validated_and_ticket_booking_rejects_bad_routes(self):
        card_id = self.add_card()
        self.complete_recharge(card_id, "100.00")
        invalid_route = self.client.post("/tickets", data={
            "card_id": str(card_id),
            "from_station": "Majestic",
            "to_station": "Majestic",
        })
        self.assertEqual(invalid_route.status_code, 302)
        with self.app.app_context():
            self.assertEqual(MetroTicket.query.count(), 0)

        self.client.post("/tickets", data={
            "card_id": str(card_id),
            "from_station": "Whitefield (Kadugodi)",
            "to_station": "Kengeri",
        })
        with self.app.app_context():
            ticket = MetroTicket.query.one()
            ticket_code = ticket.ticket_code
            ticket.expires_at = ticket.created_at - timedelta(seconds=1)
            db.session.commit()
        from app.main.routes import _ticket_qr_payload
        with self.app.app_context():
            payload = _ticket_qr_payload(ticket_code)
        self.client.post("/logout")
        self.client.post("/login", data={"email": "admin@metrosecure.in", "password": "admin123"})
        response = self.client.post("/admin/tickets/validate", json={"qr_payload": payload})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json["valid"])
        self.assertEqual(response.json["status"], "EXPIRED")
        with self.app.app_context():
            self.assertEqual(MetroTicket.query.one().status, "EXPIRED")

    def test_pin_change_and_admin_pages_render(self):
        response = self.client.get("/change-pin")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Change Security PIN", response.data)
        response = self.client.post("/change-pin", data={
            "current_pin": "9999", "new_pin": "4321", "confirm_pin": "4321",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Current PIN", response.data)

        self.client.post("/logout")
        self.client.post("/login", data={"email": "admin@metrosecure.in", "password": "admin123"})
        for path in ("/admin/dashboard", "/admin/users", "/admin/cards", "/admin/transactions", "/admin/security"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertIn(b"All Cards", response.data)
            self.assertNotIn(b"Take a Journey", response.data)


class CsrfProtectionTests(unittest.TestCase):
    def test_state_changes_require_session_token(self):
        csrf_config = type("CsrfTestConfig", (TestConfig,), {"CSRF_ENABLED": True})
        app = create_app(csrf_config)
        client = app.test_client()
        page = client.get("/register")
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()

        rejected = client.post("/register", data={
            "name": "No Token", "email": "missing@example.com",
            "password": "secure-pass", "confirm_password": "secure-pass", "pin": "1234",
        })
        self.assertEqual(rejected.status_code, 400)
        accepted = client.post("/register", data={
            "csrf_token": token,
            "name": "With Token", "email": "valid@example.com",
            "password": "secure-pass", "confirm_password": "secure-pass", "pin": "1234",
        })
        self.assertEqual(accepted.status_code, 302)


if __name__ == "__main__":
    unittest.main()