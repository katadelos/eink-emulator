"""Paths shared by the checkout launcher, installed command and companion tools."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD_ROOT = ROOT / "build"
BASES_ROOT = BUILD_ROOT / "images"
MACHINES_ROOT = ROOT / "machines"
FIRMWARE_ROOT = ROOT / "firmware"
VERSIONS_ROOT = FIRMWARE_ROOT / "versions"
DOWNLOADS_ROOT = BUILD_ROOT / "downloads"
