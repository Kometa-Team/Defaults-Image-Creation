"""Compose a Genre icon inside the catalog's standard television frame."""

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


def frame_matches(recorded, *, legacy=False):
    current = frame_identity()
    previous = dict(current, recipe='78d1f10c94d78baaeea30df9299ffc80b7708a3604c04456f6c107d16ee77b13')
    return recorded == current or (legacy and recorded == previous)


def compose(source, target, poster_logo_width, *, keep_colors=False):
    with Image.open(FRAME) as reference, Image.open(source) as uploaded:
        frame = reference.convert('RGBA')
        icon = uploaded.convert('RGBA')
    alpha = icon.getchannel('A')
    # The reference has the standard bezel and stand. Clear its astronaut.
    frame.paste((0, 0, 0, 0), SCREEN)
    left, top, right, bottom = SCREEN
    padding = ceil(POSTER_PADDING * frame.width / poster_logo_width)
    bounds = alpha.getbbox()
    visible = (icon if keep_colors else alpha).crop(bounds)
    available_width = right - left - 2 * padding
    available_height = bottom - top - 2 * padding
    scale = min(available_width / visible.width, available_height / visible.height)
    size = (max(1, int(visible.width * scale)), max(1, int(visible.height * scale)))
    resized = visible.resize(size, Image.Resampling.LANCZOS)
    if keep_colors:
        shape = resized
    else:
        shape = Image.new('RGBA', size, 'white')
        shape.putalpha(resized)
    frame.alpha_composite(shape, ((left + right - size[0]) // 2, (top + bottom - size[1]) // 2))
    frame.save(target, 'PNG')
