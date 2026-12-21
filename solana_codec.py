"""Small, dependency-free base58 codec for Solana public data."""

_ALPHABET = b"123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_INDEX = {c: i for i, c in enumerate(_ALPHABET)}


def b58encode(data):
    raw = bytes(data)
    leading = len(raw) - len(raw.lstrip(b"\0"))
    number = int.from_bytes(raw, "big")
    out = bytearray()
    while number:
        number, digit = divmod(number, 58)
        out.append(_ALPHABET[digit])
    return b"1" * leading + bytes(reversed(out))


def b58decode(data):
    if isinstance(data, str):
        data = data.encode("ascii")
    elif not isinstance(data, bytes):
        raise TypeError("Expected base58 text or bytes")
    number = 0
    for char in data:
        if char not in _INDEX:
            raise ValueError("Invalid base58 character")
        number = number * 58 + _INDEX[char]
    leading = len(data) - len(data.lstrip(b"1"))
    return b"\0" * leading + number.to_bytes((number.bit_length() + 7) // 8, "big")


def is_pubkey(value):
    if not isinstance(value, str) or not 32 <= len(value) <= 44:
        return False
    try:
        raw = b58decode(value)
        return len(raw) == 32 and b58encode(raw).decode("ascii") == value
    except (TypeError, ValueError):
        return False
