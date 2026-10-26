"""Shared validation for both administrative account update endpoints."""
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.contrib.auth.password_validation import validate_password


def validate_account_update(data: object, user) -> None:
    if not isinstance(data, dict):
        raise ValueError("Supply an account object.")
    for key in ("email_subscription", "is_active", "is_staff", "is_superuser"):
        if key in data and not isinstance(data[key], bool):
            raise ValueError(f"{key} must be true or false.")
    for key in ("name", "email", "mobile", "password", "role"):
        if key in data and not isinstance(data[key], str):
            raise ValueError(f"{key} must be text.")
    for key in ("name", "email", "mobile"):
        if key in data and not data[key].strip():
            raise ValueError(f"{key.capitalize()} is required.")
    if "name" in data and len(data["name"].strip()) > 150:
        raise ValueError("Name must be at most 150 characters.")
    try:
        if "email" in data:
            validate_email(data["email"].strip())
        if data.get("password"):
            validate_password(data["password"], user=user)
    except ValidationError as exc:
        raise ValueError(" ".join(exc.messages)) from exc
