from __future__ import annotations

from functools import wraps
from collections.abc import Callable
import flask
from flask import Blueprint

from beetsplug.beetstreamnext.blueprints.auth import session_roles, admin_here
from beetsplug.beetstreamnext.blueprints.shared.radio import register_radio_routes
from beetsplug.beetstreamnext.blueprints.shared.shares import register_share_routes
from beetsplug.beetstreamnext.blueprints.shared.app_passwords import register_app_password_routes
from beetsplug.beetstreamnext.blueprints.shared.sessions import register_session_routes
from beetsplug.beetstreamnext.blueprints.shared.totp import register_totp_routes
from beetsplug.beetstreamnext.blueprints.shared.scrobbling import register_scrobbling_routes
from beetsplug.beetstreamnext.blueprints.shared.chat import register_chat_routes
from beetsplug.beetstreamnext.blueprints.shared.playback import register_playback_routes
from beetsplug.beetstreamnext.blueprints.shared.userprefs import register_userprefs_routes


account_bp = Blueprint('account', __name__, url_prefix='/account')


def account_required(f) -> Callable:
    """
    Decorator: redirect to login unless session belongs to a user allowed to manage their account.
    """

    @wraps(f)
    def decorated(*args, **kwargs) -> flask.Response:
        roles = session_roles()
        if roles is None:
            return flask.redirect(flask.url_for('auth.route_login'))

        if admin_here(roles):
            return flask.redirect(flask.url_for('admin.route_settings'))

        flask.g.account_user = flask.session['username']
        return f(*args, **kwargs)

    decorated.requires_auth = True
    return decorated


from .routes import (
    profile,
    lists,
)

# Admin panel and account page expose the same routes, only the auth decorator differs
register_radio_routes(account_bp, account_required)
register_share_routes(account_bp, account_required, owner_only=True)
register_app_password_routes(account_bp, account_required)
register_session_routes(account_bp, account_required)
register_totp_routes(account_bp, account_required)
register_scrobbling_routes(account_bp, account_required)
register_chat_routes(account_bp, account_required)
register_playback_routes(account_bp, account_required)
register_userprefs_routes(account_bp, account_required)
