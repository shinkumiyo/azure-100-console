"""File handling for VPS transfers and offline-only legacy snapshot recovery."""
import getpass
import io
import os
import re
import struct
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path
from threading import Lock

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b"AZ100BK1"
NAME = re.compile(r"az100-\d{8}-\d{6}-[a-f0-9]{8}\.(?:rar|azbk)")
LOCK = Lock()
RAR = b"Rar!\x1a\x07\x00"
MEMBER = b"azure-100.azm"


def _block(kind, flags, body=b""):
    head = struct.pack("<BHH", kind, flags, len(body) + 7) + body
    return struct.pack("<H", zlib.crc32(head) & 0xffff) + head


def _header(payload):
    size = len(payload)
    info = struct.pack("<IIBIIBBHI", size, size, 2, zlib.crc32(payload),
                       0x58210000, 20, 0x30, len(MEMBER), 0x20)
    return RAR + _block(0x73, 0, bytes(6)) + _block(0x74, 0x8000, info + MEMBER)


END = _block(0x7b, 0x4000)


def migration_archive(payload):
    """One uncompressed RAR member holds the compressed, encrypted transfer."""
    return b"".join((_header(payload), payload, END))


def unwrap(raw):
    # Only accept our exact one-member format. Never extract user-supplied paths.
    offset = len(_header(b""))
    payload = memoryview(raw)[offset:-len(END)]
    if not raw.endswith(END) or not raw.startswith(_header(payload)):
        raise ValueError("Invalid migration package")
    return payload


def save(folder, filename, data):
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or not NAME.fullmatch(filename):
        raise ValueError("Invalid backup path")
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        staged = Path(tmp) / "file"
        staged.write_bytes(data)
        staged.chmod(0o600)
        staged.rename(folder / filename)


def cipher(password, salt):
    return AESGCM(Scrypt(salt=salt, length=32, n=2**16, r=8, p=1).derive(password.encode()))


def files(folder):
    if folder.is_symlink():
        raise ValueError("Invalid backup path")
    return sorted((p for p in folder.glob("az100-*") if NAME.fullmatch(p.name)
                   and not p.is_symlink() and p.is_file()), reverse=True)


def restore(source, destination, password):
    raw = source.read_bytes()
    if not raw.startswith(MAGIC):
        raise ValueError("Invalid backup")
    plain = cipher(password, raw[8:24]).decrypt(raw[24:36], raw[36:], MAGIC)
    with zipfile.ZipFile(io.BytesIO(plain)) as archive:
        if sorted(archive.namelist()) != [".master-key", "database.db"]:
            raise ValueError("Invalid snapshot contents")
        destination.mkdir(mode=0o700, exist_ok=False)
        for name in ("database.db", ".master-key"):
            path = destination / name
            with path.open("xb") as output:
                path.chmod(0o600)
                with archive.open(name) as member:
                    while chunk := member.read(1024 * 1024):
                        output.write(chunk)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("Usage: panel_backup.py BACKUP.azbk NEW_DIRECTORY")
    restore(Path(sys.argv[1]), Path(sys.argv[2]), getpass.getpass("Backup password: "))
    print("Restored to a new directory. The running database was not modified.")
