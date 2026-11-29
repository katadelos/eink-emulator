"""Size of an inline U-Boot FIT within its containing image."""

import struct


def fit_size(header: bytes, available: int, name: str) -> int:
    if len(header) < 40:
        raise ValueError(f"{name}: missing FIT header")
    magic, size = struct.unpack_from(">II", header)
    if magic != 0xD00DFEED or not 40 <= size <= available:
        raise ValueError(f"{name}: invalid FIT extent")
    return size
