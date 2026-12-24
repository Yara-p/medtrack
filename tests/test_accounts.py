from datetime import date

from app.enums import Gender
from app.services.accounts import parse_member_form, validate_registration

TODAY = date(2026, 11, 14)


def test_registration_ok():
    assert validate_registration("yang", "12345678", "12345678") == {}


def test_registration_errors():
    assert "username" in validate_registration("", "123456", "123456")
    assert "username" in validate_registration("a b", "123456", "123456")
    assert "password" in validate_registration("yang", "12345", "12345")
    assert "confirm" in validate_registration("yang", "123456", "654321")


def test_registration_short_and_simple_allowed():
    assert validate_registration("杨", "111111", "111111") == {}


def test_member_form_ok():
    form, errors = parse_member_form(" 王丽 ", "female", "1965-03-02", "母亲", today=TODAY)
    assert errors == {}
    assert form.name == "王丽" and form.gender is Gender.female and form.birth_date == date(1965, 3, 2)


def test_member_birth_date_optional():
    _, errors = parse_member_form("王丽", "female", "", "", today=TODAY)
    assert errors == {}


def test_member_form_errors():
    _, errors = parse_member_form("", "x", "2030-01-01", "", today=TODAY)
    assert set(errors) == {"name", "gender", "birth_date"}


def test_member_bad_date():
    _, errors = parse_member_form("王丽", "female", "1965/13/40", "", today=TODAY)
    assert "birth_date" in errors
