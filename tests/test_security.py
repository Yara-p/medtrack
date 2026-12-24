from app.security import (SESSION_MAX_AGE, hash_password, make_session_token,
                          read_session_token, safe_next, verify_password)

SECRET = b"test-secret"


def test_password_roundtrip():
    h = hash_password("correct horse", iterations=1000)
    assert verify_password("correct horse", h)
    assert not verify_password("wrong", h)


def test_password_hash_is_salted():
    assert hash_password("same", iterations=1000) != hash_password("same", iterations=1000)


def test_bad_stored_hash():
    assert not verify_password("x", "garbage")


def test_session_token_roundtrip():
    t = make_session_token(7, now=1000, secret=SECRET)
    assert read_session_token(t, now=1001, secret=SECRET) == 7


def test_session_token_tampered():
    t = make_session_token(7, now=1000, secret=SECRET)
    forged = "8" + t[1:]
    assert read_session_token(forged, now=1001, secret=SECRET) is None


def test_session_token_wrong_secret():
    t = make_session_token(7, now=1000, secret=SECRET)
    assert read_session_token(t, now=1001, secret=b"other") is None


def test_session_token_expired():
    t = make_session_token(7, now=1000, secret=SECRET)
    assert read_session_token(t, now=1000 + SESSION_MAX_AGE + 1, secret=SECRET) is None


def test_safe_next():
    assert safe_next("/members") == "/members"
    assert safe_next("https://evil.com") == "/"
    assert safe_next("//evil.com") == "/"
    assert safe_next("") == "/"


def test_cookie_opts_secure_flag():
    from app.security import cookie_opts
    assert cookie_opts(secure=True) == {"httponly": True, "samesite": "lax", "secure": True}
    assert cookie_opts(secure=False, httponly=False)["httponly"] is False


def test_secret_key_problem():
    from app.security import secret_key_problem
    assert secret_key_problem("change-me")
    assert "太短" in secret_key_problem("a" * 10)
    assert secret_key_problem("a" * 32) is None


def test_security_headers():
    from app.security import security_headers
    h = security_headers(https=False)
    assert h["X-Frame-Options"] == "SAMEORIGIN" and h["X-Content-Type-Options"] == "nosniff"
    assert "Strict-Transport-Security" not in h
    assert "Strict-Transport-Security" in security_headers(https=True)
