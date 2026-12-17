"""Local-only settings; construction does not create/open files."""
from dataclasses import dataclass, field
import os
import re
from pathlib import Path
from urllib.parse import urlsplit


def _web_url(value):
    parsed = urlsplit(value)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or
            parsed.username is not None or parsed.password is not None or parsed.fragment or
            not re.fullmatch(r'[A-Za-z0-9.:\-]+', parsed.hostname) or
            any(c.isspace() or ord(c) < 32 for c in value)):
        raise ValueError('Tile/attribution URLs must be credential-free HTTP(S) URLs')
    if parsed.scheme == 'http' and parsed.hostname not in ('localhost', '127.0.0.1', '::1'):
        raise ValueError('Nonlocal tile/attribution URLs must use HTTPS')
    _ = parsed.port
    return parsed

PACKAGE = Path(__file__).resolve().parent
STATIC = PACKAGE / 'static'


@dataclass(frozen=True)
class Settings:
    database_path: Path = Path('wardriving.sqlite3')
    storage_root: Path | None = None
    max_upload_bytes: int = 25 * 1024 * 1024
    max_issues: int = 1000
    tile_url: str = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png'
    tile_attribution: str = '© OpenStreetMap contributors'
    tile_attribution_url: str = 'https://www.openstreetmap.org/copyright'
    max_map_features: int = 5000
    tile_origin: str | None = field(init=False, default=None)

    def __post_init__(self):
        database = Path(self.database_path).resolve()
        storage = Path(self.storage_root).absolute() if self.storage_root else database.with_name(database.name + '.sources')
        if database.is_relative_to(STATIC) or storage.resolve().is_relative_to(STATIC):
            raise ValueError('Database and originals must be outside the static directory')
        if self.max_upload_bytes < 1 or self.max_issues < 0:
            raise ValueError('Invalid upload or diagnostic limit')
        if not 1 <= self.max_map_features <= 5000:
            raise ValueError('Map feature limit must be 1..5000')
        if len(self.tile_attribution) > 300 or not self.tile_attribution.strip():
            raise ValueError('A short plain-text tile attribution is required')
        if self.tile_url:
            replaced = self.tile_url
            for token in ('{z}', '{x}', '{y}'):
                if replaced.count(token) != 1:
                    raise ValueError('Tile URL must contain each of {z}, {x}, {y} exactly once')
                replaced = replaced.replace(token, '0')
            if '{' in replaced or '}' in replaced:
                raise ValueError('Unsupported tile template token')
            parsed = _web_url(replaced)
            if '{' in urlsplit(self.tile_url).netloc or '}' in urlsplit(self.tile_url).netloc:
                raise ValueError('Tile origin cannot be templated')
            object.__setattr__(self, 'tile_origin', f'{parsed.scheme}://{parsed.netloc}')
        else:
            object.__setattr__(self, 'tile_origin', None)
        _web_url(self.tile_attribution_url)
        object.__setattr__(self, 'database_path', database)
        object.__setattr__(self, 'storage_root', storage)

    @property
    def max_body_bytes(self):
        # Multipart framing/option overhead is bounded separately from file bytes.
        return self.max_upload_bytes + 65536

    @classmethod
    def from_env(cls):
        return cls(database_path=Path(os.environ.get('WARD_DATABASE', 'wardriving.sqlite3')),
                   storage_root=Path(os.environ['WARD_STORAGE']) if os.environ.get('WARD_STORAGE') else None,
                   max_upload_bytes=int(os.environ.get('WARD_MAX_UPLOAD_BYTES', 25 * 1024 * 1024)),
                   max_issues=int(os.environ.get('WARD_MAX_ISSUES', 1000)),
                   tile_url=os.environ.get('WARD_TILE_URL', cls.tile_url),
                   tile_attribution=os.environ.get('WARD_TILE_ATTRIBUTION', cls.tile_attribution),
                   tile_attribution_url=os.environ.get('WARD_TILE_ATTRIBUTION_URL', cls.tile_attribution_url),
                   max_map_features=int(os.environ.get('WARD_MAX_MAP_FEATURES', 5000)))
