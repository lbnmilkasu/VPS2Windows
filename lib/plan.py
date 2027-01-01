"""Make an offline layout for the current immutable, sparse, file-backed disk.

All offsets in the plan are byte offsets on the WHOLE disk. No live disk
writes. A stale source mapping must fail verification before the first write.
"""
import fcntl
import hashlib
import os
import struct
from pathlib import Path

MIB = 1024 * 1024
CHUNK = 4 * MIB
LIMIT = 250000
HEADER = struct.Struct("<QQIIII")
EXTENT = struct.Struct("<QQQQQIIII")
FIEMAP = 0xC020660B  # FS_IOC_FIEMAP on x86-64 Linux


def file_ranges(fd, root_start, root_end):
    """Return (source, destination, length) for ext4's written extents."""
    size = os.fstat(fd).st_size
    start = 0
    while start < size:
        buf = bytearray(HEADER.size + 512 * EXTENT.size)
        HEADER.pack_into(buf, 0, start, size - start, 1, 0, 512, 0)  # SYNC
        fcntl.ioctl(fd, FIEMAP, buf, True)
        count = HEADER.unpack_from(buf)[3]
        if not count:
            return
        for idx in range(count):
            logical, physical, length, _, _, flags, *_ = EXTENT.unpack_from(
                buf, HEADER.size + idx * EXTENT.size)
            if flags & ~0x801:  # accept LAST or UNWRITTEN only
                raise ValueError("Unsupported ext4 mapping flags: %#x" % flags)
            if logical < start or not length or physical + root_start + length > root_end:
                raise ValueError("Bad file mapping")
            start = logical + length
            if not flags & 0x800:
                yield physical + root_start, logical, min(length, size - logical)
            if flags & 1:
                return


def layout(extents, disk_size):
    """Allocate scratch disjoint from every input and output, even on tiny RAM."""
    occupied = [(0, MIB), (disk_size - MIB, disk_size)]
    prev = 0
    for src, dst, length in extents:
        if (min(src, dst) < 0 or length <= 0 or dst < prev or
                max(src, dst) + length > disk_size or (src | dst | length) % 512):
            raise ValueError("Invalid extent or sector alignment")
        prev = dst + length
        occupied.extend(((src, src + length), (dst, prev)))
    free = []
    end = 0
    for start, stop in sorted(occupied):
        if start - end >= 4096:
            free.append((end, start))
        end = max(end, stop)
    free.sort(key=lambda pair: pair[1] - pair[0])
    pos = limit = 0
    for src, dst, length in extents:
        while length:
            if pos == limit:
                if not free:
                    raise ValueError("Not enough scratch space disjoint from the image")
                pos, limit = free.pop()
            n = min(length, limit - pos, CHUNK)
            yield src, dst, pos, n
            pos, src, dst, length = pos + n, src + n, dst + n, length - n


def build(work, host):
    root = Path("/sys/class/block") / Path(host["root"]).name
    root_start = int((root / "start").read_text()) * 512
    root_len = int((root / "size").read_text()) * 512
    size = host["disk_bytes"]
    raw = work / "windows.raw"
    if os.stat(raw).st_dev != os.stat(host["root"]).st_rdev or raw.stat().st_size != size:
        raise RuntimeError("Image must be on the physical root partition and match the disk")
    os.sync()
    with raw.open("rb") as stream, (work / "plan").open("x") as out:
        fd = stream.fileno()
        ranges = list(file_ranges(fd, root_start, root_start + root_len))
        if not ranges or len(ranges) > LIMIT or sum(item[2] for item in ranges) < 5 * 1024**3:
            raise ValueError("Image appears incomplete or too fragmented")
        rows = list(layout(ranges, size))
        if not rows or len(rows) > LIMIT or rows[0][1] != 0:
            raise ValueError("No boot sector or too many file fragments")
        out.write(f"VPS2W1 {size} {root_start} {root_len} {len(rows)}\n")
        for src, dst, scratch, n in rows:
            data = os.pread(fd, n, dst)
            if len(data) != n:
                raise OSError("Short image read")
            sha = hashlib.sha256(data).hexdigest()
            out.write(f"{src} {dst} {scratch} {n} {sha}\n")
    return root_start, root_len
