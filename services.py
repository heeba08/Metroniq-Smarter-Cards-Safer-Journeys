from app import db
from app.models import Notification, SecurityEvent


def add_notification(user_id, title, message, ntype="info"):
    n = Notification(user_id=user_id, title=title, message=message, type=ntype)
    db.session.add(n)
    db.session.commit()


def log_security_event(user_id, event_type, description, severity="info", ip=None):
    e = SecurityEvent(
        user_id=user_id,
        event_type=event_type,
        description=description,
        severity=severity,
        ip_address=ip,
    )
    db.session.add(e)
    db.session.commit()
