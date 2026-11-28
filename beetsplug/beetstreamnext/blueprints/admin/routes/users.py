from __future__ import annotations

import flask

from beetsplug.beetstreamnext.blueprints.views import modal_error
from .. import admin_bp, admin_required

from beetsplug.beetstreamnext.core.runtime.logging import bsn_logger
from beetsplug.beetstreamnext.utils.general import filter_dict
from beetsplug.beetstreamnext.core.accounts.users_crud import create_user, delete_user, update_user, get_userdata, list_users, set_user_avatar, session_stamp
from beetsplug.beetstreamnext.core.accounts.sessions import current_session_id, revoke_user_sessions
from beetsplug.beetstreamnext.core.accounts.app_passwords import list_app_passwords, revoke_app_password
from beetsplug.beetstreamnext.core.accounts.totp import disable_totp, totp_enabled
from beetsplug.beetstreamnext.core.media.images import read_uploaded_image
from beetsplug.beetstreamnext.core.media.avatars import avatar_response
from beetsplug.beetstreamnext.blueprints.forms import UserForm, EditUserForm, collect_form_data, form_error_messages
from beetsplug.beetstreamnext.core.accounts.user_schema import PUBLIC_USER_FIELDS


def _user_app_passwords(username: str) -> str:
    """
    Compact list of a user's app passwords for the edit-user modal.
    """

    return flask.render_template(
        'partials/app_passwords.html',
        app_passwords=list_app_passwords(username),
        revoke_endpoint='admin.route_revoke_user_app_password',
        url_args={'username': username},
        target='#editUserAppPasswords',
        title='App passwords',
        compact=True,
    )


@admin_bp.route('/users/create', methods=['POST'])
@admin_required
def route_create_user() -> str | flask.Response:
    form = UserForm()

    if not form.validate_on_submit():
        return modal_error(' '.join(form_error_messages(form)), 'createUserResult')

    try:
        data = collect_form_data(form)
        is_admin = data.pop('adminRole', False)
        # username/password are passed positionally and csrf_token isn't a user field
        data = filter_dict(data, drop=('username', 'password', 'csrf_token'))
        create_user(
            form.username.data,
            form.password.data,
            admin=is_admin,
            **data
        )
    except ValueError as e:
        return modal_error(str(e), 'createUserResult')

    except Exception as e:
        bsn_logger.error(f'Unexpected error creating user: {e}')
        return modal_error('An unexpected error occurred while creating the user.', 'createUserResult')

    return _users_partial(f"User '{form.username.data}' created successfully.")


@admin_bp.route('/users/edit/<username>', methods=['GET'])
@admin_required
def route_edit_user(username) -> str:
    """Pre-filled edit form for user edit, lazy-loaded."""

    user = get_userdata(username, fields=list(PUBLIC_USER_FIELDS) + ['avatarLastChanged'])
    if not user:
        flask.abort(404)

    return flask.render_template(
        'partials/edit_user_form.html',
        user=user,
        edit_form=EditUserForm(formdata=None, data=user),
        current_username=flask.session.get('username'),
        app_passwords_html=_user_app_passwords(username) if username != flask.session.get('username') else '',
        totp_on=totp_enabled(username),
    )


@admin_bp.route('/users/<username>/app-passwords/<app_pwd_id>/revoke', methods=['POST'])
@admin_required
def route_revoke_user_app_password(username: str, app_pwd_id: str) -> str:

    if app_pwd_id != 'all':  # noqa: S105 not a password (database id)  # nosec B105 (database id)
        if not app_pwd_id.isdigit():
            flask.abort(404)
        app_pwd_id = int(app_pwd_id)

    revoke_app_password(username, app_pwd_id)
    return _user_app_passwords(username)


@admin_bp.route('/users/update/<username>', methods=['POST'])
@admin_required
def route_update_user(username) -> str | flask.Response:
    form = EditUserForm()

    if not form.validate_on_submit():
        return modal_error(' '.join(form_error_messages(form)), 'editUserResult')

    try:
        updates = collect_form_data(form)

        if username == flask.session.get('username') and not updates.get('adminRole'):
            return modal_error("You can't remove your own admin role.", 'editUserResult')

        if form.password.data:
            updates['password'] = form.password.data

        if username == flask.session.get('username'):
            updates['playHistoryEnabled'] = int(updates['playHistoryEnabled'])
        else:
            updates.pop('playHistoryEnabled', None)

        avatar = read_uploaded_image()

        update_user(username, **updates)

        if 'password' in updates and username == flask.session.get('username'):
            flask.session['pv'] = session_stamp(username)   # Keep session alive

        if avatar is not None:
            set_user_avatar(username, avatar)

        elif flask.request.form.get('remove_avatar'):
            set_user_avatar(username, None)

    except ValueError as e:
        return modal_error(str(e), 'editUserResult')

    except Exception as e:
        bsn_logger.error(f"Unexpected error updating user '{username}': {e}")
        return modal_error('An unexpected error occurred while updating the user.', 'editUserResult')

    return _users_partial(f"User '{username}' updated successfully.")


def _users_partial(message: str | None = None, ok: bool = True) -> str:

    return flask.render_template(
        'partials/users_table.html',
        users=list_users(fields=list(PUBLIC_USER_FIELDS) + ['avatarLastChanged']),
        current_username=flask.session.get('username'),
        message=message,
        ok=ok,
    )


@admin_bp.route('/users', methods=['GET'])
@admin_required
def route_users() -> str:
    return _users_partial()


@admin_bp.route('/users/delete/<username>', methods=['POST'])
@admin_required
def route_delete_user(username) -> str:

    if username == flask.session.get('username'):
        return _users_partial("You can't delete your own account.", ok=False)

    if delete_user(username):
        return _users_partial(f"User '{username}' deleted.")

    return _users_partial(f"User '{username}' not found.", ok=False)


@admin_bp.route('/users/<username>/sessions/revoke', methods=['POST'])
@admin_required
def route_revoke_user_sessions(username: str) -> str:
    """Sign out user's sessions."""

    if not get_userdata(username, fields=['username']):
        return _users_partial(f"User '{username}' not found.", ok=False)

    keep = current_session_id() if username == flask.session.get('username') else None
    count = revoke_user_sessions(username, keep=keep)
    return _users_partial(f"Signed '{username}' out of {count} web session{'s' if count != 1 else ''}.")


@admin_bp.route('/users/<username>/2fa/reset', methods=['POST'])
@admin_required
def route_reset_user_totp(username: str) -> str:
    """Turn off 2FA for a locked-out user."""

    if username == flask.session.get('username'):
        flask.abort(403)

    if not disable_totp(username):
        return _users_partial(f"'{username}' has no two-factor authentication.", ok=False)

    bsn_logger.info(f"Admin '{flask.session.get('username')}' reset two-factor authentication of '{username}'.")
    return _users_partial(f"Two-factor authentication of '{username}' reset.")


@admin_bp.route('/users/<username>/avatar', methods=['GET'])
@admin_required
def route_serve_avatar(username: str) -> flask.Response:
    return avatar_response(username)
