"""Apply the local character-menu facial pose to precisely matching static face draws."""
from dataclasses import replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np

FILE = Path(__file__).with_name('menu_faces.npz')

@lru_cache(maxsize=1)
def poses():
    if not FILE.is_file():
        return {}
    with np.load(FILE, allow_pickle=False) as data:
        return {key: data[key] for key in data.files}

def apply(source, mesh):
    if not source.startswith('@stock/meshes/'):
        return mesh
    data = poses()
    key = sha256(mesh.positions.tobytes()).hexdigest()
    if key not in data:
        return mesh
    pos = data[key]
    if key + '_indices' in data:
        if len(mesh.indices) != 600:
            return mesh
        mesh = replace(mesh, indices=data[key+'_indices'], uv=data[key+'_uv'],
                       normals=data[key+'_normals'], tangents=None)
    elif pos.shape != mesh.positions.shape:
        return mesh
    return replace(mesh, positions=pos, minimum=pos.min(axis=0), maximum=pos.max(axis=0))
