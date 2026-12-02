import base64
import hashlib
import secrets
import time

ISSUER = "https://auth.example.test"

# code -> {"client_id", "redirect_uri", "expires", "challenge"}
_codes = {}


def _s256(verifier):
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def authorize(client_id, redirect_uri, code_challenge=None, code_challenge_method=None):
    if code_challenge is not None and code_challenge_method != "S256":
        raise ValueError("invalid_request: only S256 is supported")
    code = secrets.token_urlsafe(32)
    _codes[code] = {"client_id": client_id, "redirect_uri": redirect_uri,
                    "expires": time.time() + 60,
                    "challenge": code_challenge}
    return code


def token(client_id, code, redirect_uri, code_verifier=None):
    grant = _codes.pop(code, None)
    if grant is None or grant["expires"] < time.time():
        raise PermissionError("invalid_grant")
    if grant["client_id"] != client_id or grant["redirect_uri"] != redirect_uri:
        raise PermissionError("invalid_grant")
    if grant["challenge"] is not None:
        if not code_verifier or not secrets.compare_digest(_s256(code_verifier), grant["challenge"]):
            raise PermissionError("invalid_grant")
    return {"access_token": secrets.token_urlsafe(32), "token_type": "Bearer"}
