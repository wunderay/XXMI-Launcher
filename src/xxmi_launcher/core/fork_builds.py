"""XXMI DLL builds made by this fork that the launcher accepts.

Upstream's publisher key stays the authority for everything else. A fork build
has no publisher signature, so its exact bytes are pinned here instead. The pins
ship inside the launcher, never in user-editable config: any other DLL, and any
altered copy of a listed one, is still refused.
"""
import hashlib
from dataclasses import dataclass

PIN_PREFIX = 'sha256:'


@dataclass(frozen=True)
class ForkBuild:
    version: str            # package_version inside PreparationCapabilities.json
    dll_sha256: str
    capability_sha256: str


# Add a build only after its native fixtures passed on Windows.
FORK_BUILDS: tuple[ForkBuild, ...] = (
    # XXMI Libs v1.4.6 with prepared loading; development-builds/prepared-loading/73df9d35cc4d
    ForkBuild('1.4.6-prepared.1',
              '73df9d35cc4d600fbd4dbf187be2e525770f0621a1ec195d587fc1ad1e542b72',
              '02dc95ddf6f953911339bcfe922d965dc83330c26b5e1b7d2678656cc7bdfcea'),
)


def digest(data) -> str:
    return hashlib.sha256(data).hexdigest()


def find_fork_build(dll: bytes, capability: bytes) -> ForkBuild | None:
    key = (digest(dll), digest(capability))
    return next((build for build in FORK_BUILDS if (build.dll_sha256, build.capability_sha256) == key), None)


class ForkSecurity:
    """Publisher signatures, plus `sha256:<digest>` entries for pinned fork files."""

    def __init__(self, publisher):
        self.publisher = publisher

    def verify(self, base64_signature, data):
        if isinstance(base64_signature, str) and base64_signature.startswith(PIN_PREFIX):
            pins = {pin for build in FORK_BUILDS for pin in (build.dll_sha256, build.capability_sha256)}
            actual = digest(data)
            return actual in pins and base64_signature == PIN_PREFIX + actual
        return self.publisher.verify(base64_signature, data)
