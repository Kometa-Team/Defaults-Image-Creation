"""Construct the catalog's white television icon from a decimal aspect ratio."""

from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
from math import ceil
from pathlib import Path, PurePosixPath
import re

from PIL import Image, ImageDraw, ImageFont

FONT = Path(__file__).resolve().parents[1] / 'create_defaults/fonts/Comfortaa-Medium.ttf'
SCREEN_HEIGHT = 1000
MAX_WIDTH = 1800
MAX_POSTER_HEIGHT = 1510
BEZEL = 50
STEM_HEIGHT = 50
FOOT_HEIGHT = 65
FONT_SIZE = 425

# Common video, cinema, portrait and display ratios. Additional decimal
# ratios within the supported geometry can also be entered.
COMMON_RATIOS = (
    ('0.56', '9:16 portrait'), ('0.8', '4:5 portrait'), ('1.0', 'Square'),
    ('1.19', 'Early sound films'), ('1.33', 'Classic TV (4:3)'),
    ('1.37', 'Academy cinema'), ('1.43', 'Full-frame IMAX'),
    ('1.5', '3:2 film and photography'), ('1.56', '14:9 television'),
    ('1.6', '16:10 display'), ('1.66', 'European widescreen'),
    ('1.75', 'Historical widescreen'), ('1.78', 'HDTV (16:9)'),
    ('1.85', 'Theatrical widescreen'), ('1.9', 'Digital IMAX'),
    ('2.0', 'Univisium'), ('2.17', '19.5:9 display'), ('2.2', '70 mm cinema'),
    ('2.22', '20:9 display'), ('2.33', '21:9 display'),
    ('2.35', 'Classic CinemaScope'), ('2.37', '64:27 display'),
    ('2.39', 'Modern anamorphic'), ('2.4', 'Scope widescreen'),
    ('2.55', 'Early CinemaScope'), ('2.59', 'Original Cinerama'),
    ('2.76', 'Ultra Panavision'), ('2.89', 'Cinerama'),
    ('3.56', '32:9 display'), ('4.0', 'Experimental widescreen'),
)


def normalize_ratio(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]+(?:\.[0-9]{1,2})?', value):
        raise ValueError('Enter a decimal aspect ratio with at most two fractional digits.')
    ratio = Decimal(value)
    if not Decimal('0.5') <= ratio <= Decimal('4.0'):
        raise ValueError('Enter an aspect ratio from 0.50 to 4.00.')
    label = format(ratio.normalize(), 'f')
    return label if '.' in label else label + '.0'


def reserved_ratios(store, previous=None):
    from .guided import catalog_targets
    from create_defaults.bulk.poster_destinations import belongs

    paths = {path for _, path in catalog_targets('aspect').values()}
    paths.update(path for path in store.pending_destinations(previous) if belongs(path, 'aspect'))
    reserved = set()
    for path in paths:
        try:
            reserved.add(normalize_ratio(PurePosixPath(path).stem))
        except ValueError:
            # The existing Other poster has no numeric aspect.
            continue
    return reserved


def suggestions(store, previous=None):
    reserved = reserved_ratios(store, previous)
    return [(ratio, label) for ratio, label in COMMON_RATIOS if ratio not in reserved]


def text_mask(text, width, height):
    size = FONT_SIZE
    while True:
        font = ImageFont.truetype(str(FONT), size)
        left, top, right, bottom = font.getbbox(text)
        mask = Image.new('L', (right-left, bottom-top))
        ImageDraw.Draw(mask).text((-left, -top), text, font=font, fill=255)
        mask = mask.crop(mask.getbbox())
        if mask.width <= width and mask.height <= height:
            return mask
        size = max(1, min(size-1, int(size * min(width/mask.width, height/mask.height))))


def render(value):
    """Return a transparent PNG using the measured catalog geometry and Comfortaa."""
    label = normalize_ratio(value)
    ratio = Decimal(label)
    width = int((ratio * SCREEN_HEIGHT).to_integral_value(rounding=ROUND_HALF_UP))
    height = SCREEN_HEIGHT
    if width > MAX_WIDTH:
        width = MAX_WIDTH
        height = int((Decimal(width) / ratio).to_integral_value(rounding=ROUND_HALF_UP))
    total_height = height + STEM_HEIGHT + FOOT_HEIGHT
    # The existing poster renderer scales to 1800 px wide. Transparent side
    # padding keeps square and portrait icons within the same centered area.
    canvas_width = max(width, ceil(total_height * MAX_WIDTH / MAX_POSTER_HEIGHT))
    left = (canvas_width - width) // 2
    center = canvas_width // 2
    image = Image.new('RGBA', (canvas_width, total_height))
    draw = ImageDraw.Draw(image)
    draw.rectangle((left, 0, left+width-1, height-1), fill='white')
    draw.rectangle((left+BEZEL, BEZEL, left+width-BEZEL-1, height-BEZEL-1), fill=(0,0,0,0))
    foot_width = min(795, round(width * 0.75))
    stem_width = min(395, foot_width // 2)
    for stand_width, y, stand_height in ((stem_width, height, STEM_HEIGHT),
                                          (foot_width, height+STEM_HEIGHT, FOOT_HEIGHT)):
        x = center - stand_width//2
        draw.rectangle((x, y, x+stand_width-1, y+stand_height-1), fill='white')
    padding = 40
    mask = text_mask(label, width - 2*(BEZEL+padding), height - 2*(BEZEL+padding))
    lettering = Image.new('RGBA', mask.size, 'white')
    lettering.putalpha(mask)
    image.alpha_composite(lettering, (left+(width-mask.width)//2, (height-mask.height)//2))
    with BytesIO() as output:
        image.save(output, format='PNG')
        return output.getvalue()
