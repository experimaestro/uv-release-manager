"""Released versions on the package index (PyPI JSON API)"""

import json
import os
import urllib.error
import urllib.request
from functools import cache

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

#: Base URL of the JSON API (``UV_RELEASE_MANAGER_PYPI`` overrides it, e.g. for
#: a test index)
PYPI = os.environ.get("UV_RELEASE_MANAGER_PYPI", "https://pypi.org/pypi")


class PackageIndexError(RuntimeError):
    pass


@cache
def published_versions(name: str) -> frozenset[Version]:
    """Versions of ``name`` with at least one (non yanked) file on the index"""
    url = f"{PYPI}/{canonicalize_name(name)}/json"
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            data = json.load(response)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return frozenset()
        raise PackageIndexError(f"{url}: {e}") from None
    except urllib.error.URLError as e:
        raise PackageIndexError(f"{url}: {e.reason}") from None

    versions = set()
    for version, files in data.get("releases", {}).items():
        if files and not all(f.get("yanked") for f in files):
            try:
                versions.add(Version(version))
            except InvalidVersion:
                pass
    return frozenset(versions)


def is_published(name: str, version: Version) -> bool:
    return version in published_versions(name)
