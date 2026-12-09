"""Decode local base-color textures for the offline viewer."""

from io import BytesIO
from pathlib import Path

from geometry import read_asset


MAX_TEXTURE_BYTES = 64 * 1024 * 1024
MAX_TEXTURE_PIXELS = 4096 * 4096
TEXTURE_FORMATS = {'.dds': 'DDS', '.png': 'PNG'}


def load_texture(root: Path, source: str, *, versions=None):
    """Read one bounded DDS or PNG, using its first image as the base-color map."""
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError as error:
        raise ValueError('Install the optional viewer requirements to decode textures.') from error

    if not isinstance(source, str) or (expected := TEXTURE_FORMATS.get(Path(source).suffix.lower())) is None:
        raise ValueError('Select a local DDS or PNG base-color texture.')
    contents = read_asset(root, source, TEXTURE_FORMATS, MAX_TEXTURE_BYTES, versions)
    try:
        with Image.open(BytesIO(contents), formats=[expected]) as texture:
            if not 0 < texture.width * texture.height <= MAX_TEXTURE_PIXELS:
                raise ValueError('The texture exceeds the 16-megapixel preview limit.')
            return texture.convert('RGBA')
    except (UnidentifiedImageError, Image.DecompressionBombError, NotImplementedError, OSError) as error:
        raise ValueError(f'Could not decode the {expected} base-color texture: {error}') from error
