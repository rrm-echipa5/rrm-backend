"""Parolele prea ușor de ghicit pentru un cont nou (OWASP ASVS V2.1, NIST SP 800-63B; KAN-251).

Nu se impun clase de caractere (NIST le descurajează): se refuză doar parolele triviale.
"""

from itertools import pairwise

# Parole foarte des folosite, de cel puțin 8 caractere (comparate fără majuscule).
COMMON_PASSWORDS = frozenset(
    {
        "password",
        "password1",
        "password123",
        "parola123",
        "parolaparola",
        "qwertyui",
        "qwerty123",
        "qwertyuiop",
        "azertyui",
        "iloveyou",
        "admin123",
        "administrator",
        "welcome1",
        "letmein1",
        "student1",
        "student123",
        "usv12345",
        "usvsuceava",
        "suceava1",
        "romania1",
        "11111111",
        "00000000",
        "12341234",
        "87654321",
    }
)

# O parolă cu mai puține caractere diferite e o repetiție ("aaaaaaaa", "abababab").
MIN_DISTINCT_CHARACTERS = 5

# Partea din fața lui @ trebuie să aibă măcar atâtea caractere ca să conteze în parolă.
MIN_EMAIL_PART = 4


def _is_sequence(password: str) -> bool:
    """Caractere consecutive, crescător sau descrescător: `12345678`, `abcdefgh`, `98765432`."""
    steps = {ord(second) - ord(first) for first, second in pairwise(password)}
    return steps in ({1}, {-1})


def weak_password_reason(password: str, email: str | None = None) -> str | None:
    """De ce parola e prea ușor de ghicit, sau `None` dacă e acceptată."""
    lowered = password.lower()
    if lowered in COMMON_PASSWORDS or _is_sequence(lowered):
        return "Parola este prea des folosită sau prea ușor de ghicit."
    if len(set(lowered)) < MIN_DISTINCT_CHARACTERS:
        return f"Parola trebuie să aibă cel puțin {MIN_DISTINCT_CHARACTERS} caractere diferite."
    local_part = (email or "").split("@")[0].strip().lower()
    if len(local_part) >= MIN_EMAIL_PART and local_part in lowered:
        return "Parola nu poate conține adresa de e-mail."
    return None
