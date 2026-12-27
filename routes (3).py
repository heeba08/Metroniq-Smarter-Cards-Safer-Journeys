from flask import jsonify, session
from app.api import api
from app.models import Notification
from app.utils import login_required


@api.route("/notifications/unread-count")
@login_required
def unread_count():
    count = Notification.query.filter_by(user_id=session["user_id"], is_read=False).count()
    return jsonify({"count": count})
