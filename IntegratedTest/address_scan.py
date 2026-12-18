"""Extract editable text from a photo using the VM's local OCR executable."""

import base64
import binascii
import subprocess


class AddressScanError(ValueError):
    """The photo could not be converted into a search query."""


def extract_address(encoded_photo: str) -> str:
    if not isinstance(encoded_photo, str) or len(encoded_photo) > 4_000_000:
        raise AddressScanError("Photo is too large. Try scanning it again.")
    try:
        photo = base64.b64decode(encoded_photo, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise AddressScanError("Could not read the photo.") from exc
    if not photo.startswith(b"\xff\xd8\xff"):
        raise AddressScanError("Could not read the photo.")

    try:
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "6"],
            input=photo,
            capture_output=True,
            check=True,
            timeout=10,
        )
    except FileNotFoundError as exc:
        raise AddressScanError("Address scanning is unavailable on this server.") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise AddressScanError("Could not scan the photo. Try a closer, clearer photo.") from exc

    text = " ".join(result.stdout.decode("utf-8", errors="replace").split())
    if not any(character.isalpha() for character in text):
        raise AddressScanError("No address text found. Try a closer, clearer photo.")
    return text[:250]
