"""Compose a white Genre icon inside the catalog's standard television frame."""

from math import ceil
from pathlib import Path

from PIL import Image

from create_defaults.bulk.common import sha256
from .adapters import ROOT

FRAME = ROOT / 'create_defaults/logos_genre/Astronaut.png'
SCREEN = (50, 50, 1430, 833)
POSTER_PADDING = 50


def frame_identity():
    return {'artwork': sha256(FRAME), 'recipe': sha256(Path(__file__))}


def compose(source, target, poster_logo_width):
    with Image.open(FRAME) as reference, Image.open(source) as uploaded:
        frame = reference.convert('RGBA')
        alpha = uploaded.convert('RGBA').getchannel('A')
    # The reference has the standard bezel and stand. Clear its astronaut.
    frame.paste((0, 0, 0, 0), SCREEN)
    left, top, right, bottom = SCREEN
    padding = ceil(POSTER_PADDING * frame.width / poster_logo_width)
    visible = alpha.crop(alpha.getbbox())
    available_width = right - left - 2 * padding
    available_height = bottom - top - 2 * padding
    scale = min(available_width / visible.width, available_height / visible.height)
    size = (max(1, int(visible.width * scale)), max(1, int(visible.height * scale)))
    shape = Image.new('RGBA', size, 'white')
    shape.putalpha(visible.resize(size, Image.Resampling.LANCZOS))
    frame.alpha_composite(shape, ((left + right - size[0]) // 2, (top + bottom - size[1]) // 2))
    frame.save(target, 'PNG')
