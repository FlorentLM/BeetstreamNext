from __future__ import annotations

import flask
from flask_wtf import FlaskForm
from wtforms import PasswordField, BooleanField, DateField, HiddenField, IntegerField, SelectField, StringField
from wtforms.validators import DataRequired, EqualTo, Length, NumberRange, Optional, Email, ValidationError

from beetsplug.beetstreamnext.core.accounts.app_passwords import AppPasswordRole
from beetsplug.beetstreamnext.core.accounts.user_schema import USER_ROLES_SCHEMA
from beetsplug.beetstreamnext.constants import BITRATE_CHOICES_STR, USERNAME_MIN_LEN, USERNAME_MAX_LEN
from beetsplug.beetstreamnext.core.accounts.passwords import password_problems
from beetsplug.beetstreamnext.utils.text import safe_str


def password_complexity(form, field) -> None:
    if problems := password_problems(field.data or ''):
        raise ValidationError('Password is too weak. It needs: ' + '; '.join(p.lower() for p in problems) + '.')


def new_password_field(label: str = 'New password', *, required: bool = True) -> PasswordField:
    """New password field with a complexity check."""
    presence = DataRequired() if required else Optional()
    return PasswordField(label, validators=[presence, password_complexity], render_kw={'data-password-rules': ''})


class PasswordConfirmMixin:
    """Adds a `confirm_password` field that must match `password`."""
    confirm_password = PasswordField(
        'Confirm password',
        validators=[DataRequired(), EqualTo('password', message='Passwords must match.')]
    )


class LoginForm(FlaskForm):
    """
    Basic login form.
    """
    username = StringField('Username', validators=[DataRequired()])
    password = PasswordField('Password', validators=[DataRequired()])


class SecondFactorForm(FlaskForm):
    """
    Second login step: authenticator or recovery code.
    """
    code = StringField('Code', validators=[DataRequired(), Length(max=32)])


class TwoFactorPasswordForm(FlaskForm):
    """
    Disabling 2FA or regenerating recovery codes: requires the current password.
    """
    current_password = PasswordField('Current password', validators=[DataRequired()])


class OnboardingForm(PasswordConfirmMixin, FlaskForm):
    """
    Create the first admin account.
    """
    username = StringField('Username', validators=[DataRequired(), Length(min=USERNAME_MIN_LEN, max=USERNAME_MAX_LEN)])
    password = new_password_field('Password')
    setup_key = PasswordField('Server key', validators=[DataRequired()])


class UserForm(FlaskForm):
    """
    Form for creating a new user.
    """
    username = StringField('Username', validators=[DataRequired(), Length(min=USERNAME_MIN_LEN, max=USERNAME_MAX_LEN)])
    password = new_password_field('Password')
    email = StringField('Email', validators=[Optional(), Length(max=254), Email(message='Invalid email address.')])
    maxBitRate = SelectField('Max bitrate', choices=BITRATE_CHOICES_STR, coerce=int)


class EditUserForm(FlaskForm):
    """
    Form for editing an existing user.
    """
    password = new_password_field('New password (leave blank to keep current)', required=False)
    email = StringField('Email', validators=[Optional(), Length(max=254), Email(message='Invalid email address.')])
    maxBitRate = SelectField('Max bitrate', choices=BITRATE_CHOICES_STR, coerce=int)
    playHistoryEnabled = BooleanField('Keep play history')


class AccountProfileForm(FlaskForm):
    """
    Form for a user editing their own settings. Choices for bitRatePreference are set per request.
    """
    email = StringField('Email', validators=[Optional(), Length(max=254), Email(message='Invalid email address.')])
    bitRatePreference = SelectField('Max bitrate', choices=BITRATE_CHOICES_STR, coerce=int)
    playHistoryEnabled = BooleanField('Keep play history')


class ChangePasswordForm(PasswordConfirmMixin, FlaskForm):
    """
    Form for a user changing their own password.
    """
    current_password = PasswordField('Current password', validators=[DataRequired()])
    password = new_password_field()


class DeleteAccountForm(FlaskForm):
    """
    Form for a user deleting their own account: requires the current password.
    """
    current_password = PasswordField('Current password', validators=[DataRequired()])


class AppPasswordForm(FlaskForm):
    """
    Form for creating an app password.
    """
    name = StringField('Name', validators=[DataRequired(), Length(max=64)])
    role = SelectField('Access', choices=[(AppPasswordRole.FULL.value, 'Full access'), (AppPasswordRole.READONLY.value, 'Read only')])
    expires_days = SelectField('Expires', choices=[('', 'Never'), ('30', 'In 30 days'), ('90', 'In 90 days'), ('365', 'In a year')])
    as_password = BooleanField('Usable as password')


class ConnectionURLTokenForm(FlaskForm):
    """
    Form for connecting a service that uses a auth URL + a token.
    """
    url = StringField('URL', validators=[Optional(), Length(max=256)], render_kw={'autocomplete': 'off'})
    token = PasswordField('Token', validators=[DataRequired(), Length(max=128)], render_kw={'autocomplete': 'new-password'})


class RadioStationForm(FlaskForm):
    """
    Form for creating/editing a radio station.
    """
    name = StringField('Name', validators=[DataRequired(), Length(max=128)])
    streamUrl = StringField('Stream URL', validators=[DataRequired(), Length(max=1024)])
    homepageUrl = StringField('Homepage URL', validators=[Optional(), Length(max=1024)])


class ShareOptionsForm(FlaskForm):
    """
    Form for editing a public share meta.
    """
    description = StringField('Description', validators=[Optional(), Length(max=255)])
    expires = DateField('Expires', validators=[Optional()])
    max_downloads = IntegerField('Download limit', validators=[Optional(), NumberRange(min=1, max=1_000_000)])
    password = new_password_field('Password', required=False)
    remove_password = BooleanField('Remove password')


class ArtistImageForm(FlaskForm):
    """
    Form for uploading a manual artist image.
    """
    name = StringField('Artist', validators=[DataRequired(), Length(max=256)])
    artist_id = HiddenField(validators=[Length(max=256)]) # If opened from a row (to tell apart artists with same name)


# Attach the role checkboxes from the registry
# (WTForms rebuilds the unbound-field list on class attribute assignment, so this is safe)
for _name, _label, _default in USER_ROLES_SCHEMA:
    setattr(UserForm, _name, BooleanField(_label, default=_default))
    setattr(EditUserForm, _name, BooleanField(_label))


def form_error_messages(form: FlaskForm) -> list[str]:
    """Every WTForms validation error on form, as display strings."""
    return [
        error if field_name == 'confirm_password' else f'{field_name}: {error}'
        for field_name, errors in form.errors.items()
        for error in errors
    ]


def flash_form_errors(form: FlaskForm) -> None:
    """Flash every WTForms validation error on form (one flash message per error)."""
    for msg in form_error_messages(form):
        flask.flash(msg, 'error')


def collect_form_data(form: FlaskForm) -> dict:
    """
    Extract data from the form. Functions in `users_crud` do the filtering of non-db fields.
    """
    data = form.data.copy()

    if data.get('email'):
        data['email'] = safe_str(data['email'])

    # Remove password if it's an 'Edit' form and the field is empty
    if 'password' in data and not data['password']:
        data.pop('password')

    return data