"""Encrypt shop payment secrets before they go into the database.

The key is derived from SECRET_KEY, so a stolen database file alone does not
reveal the Razorpay secrets. If you ever change SECRET_KEY, owners must enter
their payment keys again (old ones can no longer be read).
"""
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def _fernet():
    digest = hashlib.sha256(("chayakada-payment-secrets|" + settings.SECRET_KEY).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def seal(plain):
    return _fernet().encrypt(plain.encode()).decode() if plain else ""


def unseal(token):
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        return ""
