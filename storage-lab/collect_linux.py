"""Read storage metadata in the current Linux mount namespace. No network probes."""

import argparse
import json
import os
from pathlib import Path
import re
import stat


ISCSI = re.compile(r"-iscsi-(iqn\.[a-z0-9][a-z0-9.:_-]*)-lun-([0-9]+)(?:-part[1-9][0-9]*)?$")
NFS = re.compile(r"(?:[a-zA-Z0-9_.-]+|\[[a-fA-F0-9:]+\]):/[^@?#\x00-\x1f]*")
SMB = re.compile(r"//[a-zA-Z0-9_.-]+/[^/:@?#\x00-\x1f]+")


def iscsi_devices(directory=Path("/dev/disk/by-path")):
    """Direct disks/partitions only. Never infer a LUN through LVM or multipath."""
    devices = {}
    if not directory.is_dir():
        return devices
    for link in directory.iterdir():
        match = ISCSI.search(link.name)
        if not match or not link.is_symlink():
            continue
        try:
            target = link.stat()
        except FileNotFoundError:
            continue  # Stale link or a device removed during collection.
        if stat.S_ISBLK(target.st_mode):
            number = f"{os.major(target.st_rdev)}:{os.minor(target.st_rdev)}"
            iqn, lun = match.groups()
            devices.setdefault(number, set()).add(f"{iqn}/lun/{int(lun)}")
    return {key: next(iter(ids)) for key, ids in devices.items() if len(ids) == 1}


def unescape(field):
    return re.sub(r"\\(040|011|012|134)", lambda m: chr(int(m[1], 8)), field)


def parse_mountinfo(lines, iscsi_sources):
    """Emit only root mounts and allowlisted identifiers. Never emit raw options."""
    mounts = []
    for line in lines:
        before, sep, after = line.partition(" - ")
        left, right = before.split(), after.split()
        if not sep or len(left) < 6 or len(right) < 3 or left[3] != "/":
            continue
        device, mount = left[2], unescape(left[4])
        if not mount.startswith("/") or not mount.isprintable():
            continue
        fs, source = right[0], unescape(right[1])
        if fs in ("nfs", "nfs4") and NFS.fullmatch(source):
            protocol = "nfs"
        elif fs in ("cifs", "smb3"):
            protocol = "smb"
            source = source.replace("\\", "/").rstrip("/")
            if not SMB.fullmatch(source):
                continue
        elif device in iscsi_sources:
            protocol, source = "iscsi", iscsi_sources[device]
        else:
            continue
        # A read-only filesystem also constrains an otherwise writable mount.
        modes = (left[5].split(",")[0], right[2].split(",")[0])
        mode = "ro" if "ro" in modes else "rw" if modes == ("rw", "rw") else "unknown"
        mounts.append(dict(protocol=protocol, source=source, mount=mount, mode=mode))
    return sorted(mounts, key=lambda row: row["mount"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("alias", help="A synthetic machine alias, e.g. lab-linux")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}", args.alias):
        parser.error("Use a short machine alias without spaces")
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as lines:
            mounts = parse_mountinfo(lines, iscsi_devices())
    except (OSError, UnicodeError):
        parser.error("Unable to read local Linux storage metadata")
    print(json.dumps(dict(host=args.alias, os="linux", mounts=mounts), indent=2))


if __name__ == "__main__":
    main()
