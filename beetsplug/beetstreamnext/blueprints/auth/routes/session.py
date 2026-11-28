from __future__ import annotations

import time
import flask

from .. import auth_bp

from beetsplug.beetstreamnext.blueprints.auth import can_login, home_for, session_roles
from beetsplug.beetstreamnext.utils.text import safe_str
from beetsplug.beetstreamnext.core.accounts.credentials import start_session
from beetsplug.beetstreamnext.core.accounts.sessions import current_session_id, revoke_session
from beetsplug.beetstreamnext.core.accounts.security import rate_limiter
from beetsplug.beetstreamnext.core.accounts.credentials import webui_login
from beetsplug.beetstreamnext.core.accounts.users_crud import get_user_roles
from beetsplug.beetstreamnext.core.accounts.totp import totp_enabled, verify_second_factor
from beetsplug.beetstreamnext.blueprints.forms import LoginForm, SecondFactorForm
from beetsplug.beetstreamnext.constants import TOTP_LOGIN_TIMEOUT


@auth_bp.route('/login', methods=['GET', 'POST'])
def route_login() -> flask.Response:

    roles = session_roles()
    if roles:
        return flask.redirect(home_for(roles))

    form = LoginForm()
    if form.validate_on_submit():
        client_ip = flask.request.remote_addr or 'unknown'
        attempted_user = safe_str(form.username.data)

        ok, username = webui_login(attempted_user, form.password.data)

        # Users without the settings role are blocked here
        roles = get_user_roles(username) if ok else {}

        if ok and can_login(roles):

            # Clear failures once code step passes (so a known password doesn't give unlimited code attempts)
            if totp_enabled(username):
                flask.session.clear()
                flask.session['2fa'] = {'user': username, 'at': time.time()}
                return flask.redirect(flask.url_for('auth.route_login_2fa'))

            rate_limiter.reset(client_ip, attempted_user)

            start_session(username)
            return flask.redirect(home_for(roles))

        rate_limiter.record(client_ip, attempted_user)
        flask.flash('Invalid credentials.', 'error')

    return flask.make_response(flask.render_template('login.html', form=form))


@auth_bp.route('/login/2fa', methods=['GET', 'POST'])
def route_login_2fa() -> flask.Response:

    pending = flask.session.get('2fa')
    if not pending or time.time() - pending['at'] > TOTP_LOGIN_TIMEOUT:
        flask.session.pop('2fa', None)
        return flask.redirect(flask.url_for('auth.route_login'))

    username = pending['user']
    client_ip = flask.request.remote_addr or 'unknown'

    form = SecondFactorForm()
    if form.validate_on_submit():

        # No username field, middleware only checked the IP
        if rate_limiter.is_blocked(client_ip, username):
            flask.abort(429)

        roles = get_user_roles(username)
        if can_login(roles) and verify_second_factor(username, form.code.data):
            rate_limiter.reset(client_ip, username)
            start_session(username)
            return flask.redirect(home_for(roles))

        rate_limiter.record(client_ip, username)
        flask.flash('Invalid code.', 'error')

    return flask.make_response(flask.render_template('login_2fa.html', form=form))


@auth_bp.route('/logout', methods=['POST'])
def route_logout() -> flask.Response:
    revoke_session(current_session_id())
    flask.session.clear()
    return flask.redirect(flask.url_for('public.home'))
