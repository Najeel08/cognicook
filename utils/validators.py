import re
from pathlib import Path
from unicodedata import category
from urllib.parse import unquote

EMAIL_PATTERN = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"[A-Za-z]{2,63}$"
)
KNOWN_EMAIL_DOMAIN_TYPOS = {"gmail.co"}
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{3,30}$")
CONTROL_CHARACTER_PATTERN = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
TRAVERSAL_SEGMENT_PATTERN = re.compile(r"(^|[\\/,&;=\s])\.\.($|[\\/,&;=\s])")

# SecLists common-password corpus. See common_passwords.LICENSE.
COMMON_WEAK_PASSWORDS = frozenset(
    line.casefold() for line in Path(__file__).with_name("common_passwords.txt").read_text(encoding="utf-8").splitlines()
) | {"cognicook", "cognicook123", "password123", "welcome123", "letmein123", "qwerty123"}


def get_positive_int(value, default, minimum=1, maximum=None):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default

    if parsed < minimum:
        return default

    if maximum is not None and parsed > maximum:
        return maximum

    return parsed


def decode_repeatedly(value, max_rounds=3):
    decoded = str(value or "")
    for _ in range(max_rounds):
        next_value = unquote(decoded)
        if next_value == decoded:
            break
        decoded = next_value
    return decoded


def contains_control_characters(value):
    return bool(CONTROL_CHARACTER_PATTERN.search(str(value or "")))


def contains_path_traversal(value):
    normalized = decode_repeatedly(value).replace("\\", "/")
    parts = [part for part in normalized.split("/") if part]
    return "\x00" in normalized or any(part == ".." for part in parts) or bool(TRAVERSAL_SEGMENT_PATTERN.search(normalized))


def is_safe_input(value, max_length=1000, allow_path_separators=True):
    text = str(value or "")
    if len(text) > max_length or contains_control_characters(text):
        return False
    if not allow_path_separators and ("/" in text or "\\" in text):
        return False
    return not contains_path_traversal(text)


def sanitize_choice(value, allowed_values):
    if not value:
        return ""

    normalized = value.strip().lower()
    return normalized if normalized in allowed_values else ""


def is_valid_email(value):
    email = (value or "").strip()
    if len(email) > 254 or ".." in email:
        return False
    local_part = email.split("@", 1)[0]
    if local_part.startswith(".") or local_part.endswith("."):
        return False
    if not EMAIL_PATTERN.fullmatch(email):
        return False
    domain = email.rsplit("@", 1)[1].lower()
    return domain not in KNOWN_EMAIL_DOMAIN_TYPOS


def is_valid_username(value):
    return bool(USERNAME_PATTERN.match((value or "").strip()))


def validate_password(password):
    value = password or ""
    errors = []
    if len(value) < 8:
        errors.append("Password must be at least 8 characters long.")
    if len(value) > 256:
        return ["Password is too long."]
    categories = {category(character) for character in value}
    if "Lu" not in categories:
        errors.append("Password must include at least one uppercase letter.")
    if "Nd" not in categories:
        errors.append("Password must include at least one number.")
    if not any(kind.startswith(("P", "S")) for kind in categories):
        errors.append("Password must include at least one special symbol.")
    if value.casefold() in COMMON_WEAK_PASSWORDS:
        errors.append("Password is too common. Please choose a stronger password.")
    return errors
