import hashlib
import io

import pytest
from logscan_publication_artifacts import ArtifactError, verify_approved_pair
from PIL import Image


def encoded_image(fmt, mode, size=(1000, 1500), opaque=False):
    color = (100, 150, 200) if mode == "RGB" else (100, 150, 200, 255)
    image = Image.new(mode, size, color)
    if mode == "RGBA" and not opaque:
        image.putpixel((0, 0), (0, 0, 0, 0))
        # The contract requires more than a single transparent pixel.
        image.paste((0, 0, 0, 0), (0, 0, 100, 100))
    out = io.BytesIO()
    image.save(out, format=fmt)
    return out.getvalue()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def test_pair_is_verified_without_changing_approved_bytes():
    original = encoded_image("JPEG", "RGB")
    transparent = encoded_image("PNG", "RGBA")
    verified = verify_approved_pair(
        original, transparent, digest(original), digest(transparent)
    )
    assert verified[0] is original
    assert verified[1] is transparent


@pytest.mark.parametrize(
    "invalid", ["changed", "wrong_hash", "wrong_size", "opaque", "missing"]
)
def test_either_invalid_artifact_blocks_the_pair(invalid):
    original = encoded_image("JPEG", "RGB")
    transparent = encoded_image("PNG", "RGBA")
    original_sha, transparent_sha = digest(original), digest(transparent)
    if invalid == "changed":
        original += b"tampered"
    elif invalid == "wrong_hash":
        transparent_sha = "not a sha"
    elif invalid == "wrong_size":
        transparent = encoded_image("PNG", "RGBA", (10, 15))
        transparent_sha = digest(transparent)
    elif invalid == "opaque":
        transparent = encoded_image("PNG", "RGBA", opaque=True)
        transparent_sha = digest(transparent)
    else:
        transparent = b""
    with pytest.raises(ArtifactError):
        verify_approved_pair(original, transparent, original_sha, transparent_sha)
