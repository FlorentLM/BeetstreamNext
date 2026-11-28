from __future__ import annotations

from collections.abc import Callable
import flask
import segno
from markupsafe import Markup

from beetsplug.beetstreamnext.blueprints.forms import SecondFactorForm, TwoFactorPasswordForm, form_error_messages
from beetsplug.beetstreamnext.blueprints.shared import route_registrar
from beetsplug.beetstreamnext.core.accounts import totp
from beetsplug.beetstreamnext.core.accounts.credentials import webui_login
from beetsplug.beetstreamnext.core.accounts.security import rate_limiter
from beetsplug.beetstreamnext.core.accounts.sessions import current_session_id, revoke_user_sessions
from beetsplug.beetstreamnext.core.runtime.logging import bsn_logger


def register_totp_routes(bp: flask.Blueprint, login_required: Callable) -> None:
    """
    Admin panel and account page expose the same 2FA routes,
    only the auth decorator differs.
    """

    route = route_registrar(bp, login_required)

    def panel(message: str | None = None, ok: bool = True, secret: str | None = None, confirm: str | None = None) -> str:
        username = flask.session['username']
        qr = None
        if secret:
            uri = totp.provisioning_uri(username, secret)
            qr = Markup(segno.make(uri, error='m').svg_inline(scale=5, dark='#000', light='#fff'))  # noqa: S704 (generated SVG)  # nosec B704

        return flask.render_template(
            'partials/totp_panel.html',
            bp_name=bp.name,
            enabled=totp.totp_enabled(username),
            remaining_codes=totp.remaining_recovery_codes(username),
            secret=secret,
            qr=qr,
            confirm=confirm,
            code_form=SecondFactorForm(formdata=None),
            password_form=TwoFactorPasswordForm(formdata=None),
            message=message,
            ok=ok,
        )

    def with_codes_modal(panel_html: str, codes: list[str]) -> str:
        modal = flask.render_template('partials/totp_codes_modal.html', codes=codes)
        return f'{panel_html}<div id="totpSlot" hx-swap-oob="innerHTML">{modal}</div>'

    def check_password() -> str | None:

        username = flask.session['username']
        client_ip = flask.request.remote_addr or 'unknown'

        # Middleware only knows (ip, username) pair for Subsonic params so check it here
        if rate_limiter.is_blocked(client_ip, username):
            return 'Too many failed attempts. Try again later.'

        form = TwoFactorPasswordForm()
        if not form.validate_on_submit():
            return ' '.join(form_error_messages(form))

        ok, _ = webui_login(username, form.current_password.data)
        if not ok:
            rate_limiter.record(client_ip, username)
            return 'Current password is incorrect.'

        rate_limiter.reset(client_ip, username)
        return None

    @route('/2fa', ['GET'])
    def totp_panel() -> str:
        confirm = flask.request.args.get('confirm')
        return panel(confirm=confirm if confirm in ('codes', 'disable') else None)

    @route('/2fa/begin', ['POST'])
    def begin_totp() -> str:
        try:
            secret = totp.begin_enrolment(flask.session['username'])
        except ValueError as e:
            return panel(str(e), ok=False)

        return panel(secret=secret)

    @route('/2fa/confirm', ['POST'])
    def confirm_totp() -> str:

        username = flask.session['username']
        form = SecondFactorForm()

        codes = totp.confirm_enrolment(username, form.code.data or '') if form.validate_on_submit() else None
        if codes is None:
            return panel('Invalid code.', ok=False)

        # Sessions opened with just the password shouldn't be accepted anymore
        revoke_user_sessions(username, keep=current_session_id())
        bsn_logger.info(f"User '{username}' enabled two-factor authentication.")

        return with_codes_modal(panel('Two-factor authentication enabled.'), codes)

    @route('/2fa/recovery-codes', ['POST'])
    def regenerate_totp_codes() -> str:

        error = check_password()
        if error:
            return panel(error, ok=False, confirm='codes')

        codes = totp.regenerate_recovery_codes(flask.session['username'])
        if codes is None:
            return panel()

        return with_codes_modal(panel('New recovery codes created.'), codes)

    @route('/2fa/disable', ['POST'])
    def disable_totp() -> str:

        error = check_password()
        if error:
            return panel(error, ok=False, confirm='disable')

        username = flask.session['username']
        totp.disable_totp(username)
        bsn_logger.info(f"User '{username}' disabled two-factor authentication.")

        return panel('Two-factor authentication disabled.')
