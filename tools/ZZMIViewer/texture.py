"""Decode local base-color textures for the offline viewer."""

from io import BytesIO
from dataclasses import dataclass
from pathlib import Path
import struct

from geometry import read_asset


MAX_TEXTURE_BYTES = 64 * 1024 * 1024
MAX_TEXTURE_PIXELS = 4096 * 4096
TEXTURE_FORMATS = {'.dds': 'DDS', '.png': 'PNG', '.jpg': 'JPEG', '.jpeg': 'JPEG'}


@dataclass(frozen=True)
class BC7Texture:
    size: tuple
    srgb: bool
    data: bytes
    levels: tuple

    @classmethod
    def from_dds(cls, data):
        if len(data) < 148 or data[:4] != b'DDS ' or data[84:88] != b'DX10':
            return None
        fmt, dimension, flags, layers = struct.unpack_from('<4I', data, 128)
        if fmt not in (98, 99) or dimension != 3 or flags or layers != 1:
            return None
        height, width = struct.unpack_from('<II', data, 12)
        mips = max(1, struct.unpack_from('<I', data, 28)[0])
        if not (0 < width <= 8192 and 0 < height <= 8192 and mips <= max(width, height).bit_length()):
            raise ValueError('Invalid BC7 texture dimensions or mip count.')
        levels = []
        offset = 148
        for i in range(mips):
            w, h = max(1, width >> i), max(1, height >> i)
            end = offset + ((w+3)//4) * ((h+3)//4) * 16
            levels.append((w, h, offset, end - offset))
            offset = end
        if offset != len(data):
            raise ValueError('BC7 payload length does not match its declared mip chain.')
        return cls((width, height), fmt == 99, data, tuple(levels))


def load_texture(root: Path, source: str, *, versions=None, native_bc7=False):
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
    if dds and native_bc7:
        compressed = BC7Texture.from_dds(contents)
        if compressed is not None:
            return compressed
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
