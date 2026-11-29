"""Pack the HWTCON lookup table mounted by Kobo and Tolino firmware."""

import gzip
import subprocess
import tempfile
from pathlib import Path

from . import rootfs
from .common import find_tool


def write_partition(output: Path, waveform: bytes, size: int) -> None:
    with output.open("wb") as disk:
        disk.truncate(size)
    with tempfile.TemporaryDirectory(prefix="ntx-waveform-", dir=output.parent) as temporary:
        seed = Path(temporary)
        (seed / "wf_lut.gz").write_bytes(gzip.compress(waveform, mtime=0))
        subprocess.run(
            [
                find_tool("mke2fs"),
                "-q",
                "-F",
                "-t",
                "ext4",
                "-O",
                "^metadata_csum,^orphan_file",
                "-d",
                str(seed),
                str(output),
            ],
            check=True,
        )
    rootfs.run_many(
        output,
        [
            "set_inode_field /wf_lut.gz uid 0",
            "set_inode_field /wf_lut.gz gid 0",
            "set_inode_field /wf_lut.gz mode 0100644",
        ],
        writable=True,
    )
