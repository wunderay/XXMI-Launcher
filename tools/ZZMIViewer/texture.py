"""Decode local base-color textures for the offline viewer."""

from io import BytesIO
from pathlib import Path

from geometry import read_asset


MAX_TEXTURE_BYTES = 64 * 1024 * 1024
MAX_TEXTURE_PIXELS = 4096 * 4096
TEXTURE_FORMATS = {'.dds': 'DDS', '.png': 'PNG', '.jpg': 'JPEG', '.jpeg': 'JPEG'}


def load_texture(root: Path, source: str, *, versions=None):
    """Read one bounded DDS or PNG, using its first image as the base-color map."""
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError as error:
        raise ValueError('Install the optional viewer requirements to decode textures.') from error

    if not isinstance(source, str) or (expected := TEXTURE_FORMATS.get(Path(source).suffix.lower())) is None:
        raise ValueError('Select a local DDS, PNG or JPEG texture.')
    # High-resolution character packs include 8K block-compressed DDS maps.
    dds = expected == 'DDS'
    limit = 128 * 1024 * 1024 if dds else MAX_TEXTURE_BYTES
    contents = read_asset(root, source, TEXTURE_FORMATS, limit, versions)
    try:
        with Image.open(BytesIO(contents), formats=[expected]) as texture:
            pixels = texture.width * texture.height
            if not 0 < pixels <= (8192 ** 2 if dds else MAX_TEXTURE_PIXELS):
                raise ValueError('The texture exceeds the preview pixel limit.')
            if pixels > MAX_TEXTURE_PIXELS:
                texture.thumbnail((4096, 4096), Image.Resampling.BOX)
            return texture.convert('RGBA')
    except (UnidentifiedImageError, Image.DecompressionBombError, NotImplementedError, OSError) as error:
        raise ValueError(f'Could not decode the {expected} texture: {error}') from error
