"""Official GitHub release metadata and verified Windows update downloads."""

from dataclasses import dataclass
import base64
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import tempfile
import urllib.request
from urllib.parse import quote, urlsplit

from letters import resource_path
from settings import DIRECTORY

RELEASE_API = "https://api.github.com/repos/kartavyaxdd/notype/releases/latest"
RELEASES = "https://github.com/kartavyaxdd/notype/releases"


def current_version():
    candidates = (resource_path("Info.plist"), Path(__file__).resolve().parent.parent / "Info.plist")
    for path in candidates:
        try:
            with path.open("rb") as file:
                info = plistlib.load(file)
                return str(info.get("CFBundleShortVersionString", "0.0.0"))
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
    return "0.0.0"


def semantic_version(value):
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.+-]+)?", value.strip())
    if not match:
        return None
    return tuple(map(int, match.groups()))


@dataclass(frozen=True)
class Release:
    tag: str
    page: str
    available: bool
    download: str = ""
    digest: str = ""
    size: int = 0


def parse_release(payload, installed):
    tag = payload.get("tag_name", "")
    latest = semantic_version(tag)
    current = semantic_version(installed)
    if not latest or not current:
        raise ValueError("Could not interpret the release version.")
    release = Release(tag, RELEASES + "/tag/" + quote(tag, safe=""), latest > current)
    for asset in payload.get("assets", []):
        if not isinstance(asset, dict):
            continue
        name = asset.get("name", "")
        digest = asset.get("digest", "") or ""
        url = asset.get("browser_download_url", "")
        size = asset.get("size", 0)
        if (isinstance(name, str) and re.fullmatch(r"Notype[-_ ]Arch(?:[-_ ][\w.-]+)?\.pkg\.tar\.zst", name, re.I)
                and isinstance(digest, str) and re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest)
                and isinstance(url, str) and url.startswith("https://github.com/kartavyaxdd/notype/releases/download/")
                and isinstance(size, int) and 0 < size <= 350 * 1024 * 1024):
            return Release(tag, release.page, release.available, url, digest[7:].lower(), size)
    return Release(tag, release.page, False)


def check_release():
    request = urllib.request.Request(RELEASE_API, headers={"User-Agent": "Notype-Arch", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=15) as response:
        payload = json.load(response)
    return parse_release(payload, current_version())


def trusted_download(release):
    raise ValueError("Install Arch updates through the package manager; unsigned auto-install is disabled.")

def install_download(path,release):
    raise ValueError("Install Arch updates through the package manager.")
