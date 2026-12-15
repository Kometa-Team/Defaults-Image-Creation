"""Verify Logscan-approved output bytes before a publisher may use them.

This module has no transport or publication capability. The caller must obtain
the expected digests from a trusted, authenticated publication authorization.
"""

import hashlib
import io
import re
import warnings

from PIL import Image, UnidentifiedImageError
from publisher_http import MAX_IMAGE_BYTES

SHA256 = re.compile(r"[0-9a-f]{64}\Z")


class ArtifactError(ValueError):
    """The bytes do not match the authorized output contract."""


def _verify_image(data, expected_sha, image_format, mode):
    if not isinstance(data, bytes) or not data or len(data) > MAX_IMAGE_BYTES:
        raise ArtifactError("Invalid artifact size")
    if not isinstance(expected_sha, str) or not SHA256.fullmatch(expected_sha):
        raise ArtifactError("Invalid authorized SHA-256")
    if hashlib.sha256(data).hexdigest() != expected_sha:
        raise ArtifactError("Artifact does not match authorized SHA-256")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=[image_format]) as image:
                if image.size != (1000, 1500) or getattr(image, "n_frames", 1) != 1:
                    raise ValueError("Invalid output dimensions")
                image.verify()
            with Image.open(io.BytesIO(data), formats=[image_format]) as image:
                image.load()
                if image.format != image_format or image.mode != mode:
                    raise ValueError("Invalid output format or mode")
                if image_format == "PNG":
                    alpha = image.getchannel("A")
                    low, high = alpha.getextrema()
                    histogram = alpha.histogram()
                    pixels = image.width * image.height
                    if (
                        low == high
                        or sum(histogram[9:]) / pixels < 0.005
                        or sum(histogram[:247]) / pixels < 0.0001
                    ):
                        raise ValueError(
                            "Output lacks usable transparency or foreground"
                        )
    except (
        OSError,
        ValueError,
        UnidentifiedImageError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        raise ArtifactError("Invalid image or Logscan output contract") from None


def verify_approved_pair(original, transparent, original_sha, transparent_sha):
    """Fail closed unless both exact authorized artifacts pass Logscan's contract.

    Returns the original byte objects unchanged. Success alone does not grant
    publication authority or assert the current state of either repository.
    """
    _verify_image(original, original_sha, "JPEG", "RGB")
    _verify_image(transparent, transparent_sha, "PNG", "RGBA")
    return original, transparent
