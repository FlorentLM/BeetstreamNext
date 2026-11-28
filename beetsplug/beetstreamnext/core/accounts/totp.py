from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

from beetsplug.beetstreamnext.constants import TOTP_DIGITS, TOTP_PERIOD, TOTP_DRIFT_STEPS, TOTP_RECOVERY_CODES
from beetsplug.beetstreamnext.core.storage.connection import database
from beetsplug.beetstreamnext.core.storage.encryption import decrypt_text, encrypt_text
from beetsplug.beetstreamnext.utils.text import sha256_hex


_RECOVERY_ALPHABET = 'abcdefghijkmnpqrstuvwxyz23456789'    # excluding 0/o and 1/l


def totp_code(secret: str, step: int) -> str:
    """
    RFC 6238 code (HMAC-SHA1) of a base32 `secret` for a time step.
    """
    key = base64.b32decode(secret.upper() + '=' * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack('>Q', step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = int.from_bytes(digest[offset:offset + 4], 'big') & 0x7FFFFFFF
    return str(value % 10 ** TOTP_DIGITS).zfill(TOTP_DIGITS)


def _matching_step(secret: str, code: str, last_step: int | None) -> int | None:
    """
    Time step the code is valid for.
    (within the drift window and after 'last_step')
    """

    if len(code) != TOTP_DIGITS or not code.isdigit():
        return None

    now_step = int(time.time()) // TOTP_PERIOD
    for step in range(now_step - TOTP_DRIFT_STEPS, now_step + TOTP_DRIFT_STEPS + 1):
        if last_step is not None and step <= last_step:
            continue

        if hmac.compare_digest(totp_code(secret, step), code):
            return step

    return None


def provisioning_uri(username: str, secret: str, issuer: str = 'BeetstreamNext') -> str:
    """
    URI for authenticator apps (= QR code).
    """
    params = urlencode({'secret': secret, 'issuer': issuer, 'digits': TOTP_DIGITS, 'period': TOTP_PERIOD})
    return f'otpauth://totp/{quote(issuer)}:{quote(username)}?{params}'


def totp_enabled(username: str) -> bool:
    with database() as db:
        row = db.execute(
            """
            SELECT 1 FROM user_totp
            WHERE username = ? AND enabled = 1
            """, (username,)
        ).fetchone()

    return row is not None


def begin_enrolment(username: str) -> str:
    """Store new pending secret (replace any unconfirmed one)."""

    secret = base64.b32encode(secrets.token_bytes(20)).decode().rstrip('=')

    with database(immediate=True) as db:
        if db.execute(
                """
                SELECT 1 FROM user_totp 
                WHERE username = ? AND enabled = 1
                """, (username,)
        ).fetchone():
            raise ValueError('Two-factor authentication is already enabled.')

        db.execute(
            """
            INSERT OR REPLACE INTO user_totp (username, secret_encrypted, enabled, last_step)
            VALUES (?, ?, 0, NULL)
            """, (username, encrypt_text(secret))
        )

    return secret


def confirm_enrolment(username: str, code: str) -> list[str] | None:
    """
    Enable 2FA if code matches the pending secret.
    Returns the recovery codes or None.
    """

    with database(immediate=True) as db:
        row = db.execute(
            """
            SELECT secret_encrypted
            FROM user_totp
            WHERE username = ? AND enabled = 0
            """, (username,)
        ).fetchone()

        if row is None:
            return None

        code = ''.join(code.split()).replace('-', '').lower()

        step = _matching_step(decrypt_text(row['secret_encrypted']), code, None)
        if step is None:
            return None

        db.execute(
            """
            UPDATE user_totp 
            SET enabled = 1, last_step = ? 
            WHERE username = ?
            """, (step, username)
        )
        return _replace_recovery_codes(db, username)


def _replace_recovery_codes(db, username: str) -> list[str]:
    """Replace the user's recovery codes with new ones (stored hashed), returned in clear."""

    db.execute(
        """
        DELETE FROM totp_recovery_codes
        WHERE username = ?
        """, (username,)
    )

    codes = []
    for _ in range(TOTP_RECOVERY_CODES):
        raw = ''.join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(10))
        codes.append(f'{raw[:5]}-{raw[5:]}')
        db.execute(
            """
            INSERT INTO totp_recovery_codes (username, code_hash) VALUES (?, ?)
            """, (username, sha256_hex(raw))
        )

    return codes


def regenerate_recovery_codes(username: str) -> list[str] | None:
    """New set of recovery codes."""

    with database(immediate=True) as db:
        if not db.execute(
                """
                SELECT 1 FROM user_totp
                WHERE username = ? AND enabled = 1
                """, (username,)
        ).fetchone():
            return None

        return _replace_recovery_codes(db, username)


def remaining_recovery_codes(username: str) -> int:
    with database() as db:
        row = db.execute(
            """
            SELECT COUNT(*)
            FROM totp_recovery_codes
            WHERE username = ?
            """, (username,)
        ).fetchone()

    return row[0]


def verify_second_factor(username: str, code: str) -> bool:
    """Check authenticator code (each step accepted once) or recovery code (consumed)."""

    code = ''.join(code.split()).replace('-', '').lower()

    with database(immediate=True) as db:
        row = db.execute(
            """
            SELECT secret_encrypted, last_step
            FROM user_totp
            WHERE username = ? AND enabled = 1
            """, (username,)
        ).fetchone()

        if row is None:
            return False

        if len(code) == TOTP_DIGITS:
            step = _matching_step(decrypt_text(row['secret_encrypted']), code, row['last_step'])
            if step is None:
                return False

            db.execute(
                """
                UPDATE user_totp 
                SET last_step = ? 
                WHERE username = ?
                """, (step, username)
            )
            return True

        cur = db.execute(
            """
            DELETE 
            FROM totp_recovery_codes 
            WHERE username = ? AND code_hash = ?
            """, (username, sha256_hex(code))
        )
        return cur.rowcount == 1


def disable_totp(username: str) -> bool:
    """Remove secret and recovery codes."""
    with database() as db:
        cur = db.execute("DELETE FROM user_totp WHERE username = ?", (username,))
    return cur.rowcount > 0
