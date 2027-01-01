"""Check a wheel's claim to a manylinux tag (PEP 600) against the ELF files in it.

    manylinux_check.py WHEEL STAMP

A wheel tagged `manylinux_<X>_<Y>_<arch>` claims that its extension modules run on every Linux
with glibc X.Y or later: each ELF file in it must be for that architecture, need no glibc symbol
version newer than X.Y, and load only the libraries every such system has. A wheel with another
platform tag claims nothing of the kind and passes. The platform's Linux targets link against
glibc 2.28 (zig), so a wheel built for one passes; a wheel built for the host on a newer Linux
does not, and says which symbol versions it needs.
"""

import re
import struct
import sys
import zipfile

# PEP 600 refers to the libraries of PEP 599 (manylinux2014) for what a wheel may load
ALLOWED = {
    "libc.so.6",
    "libm.so.6",
    "libdl.so.2",
    "librt.so.1",
    "libpthread.so.0",
    "libutil.so.1",
    "libnsl.so.1",
    "libresolv.so.2",
    "libgcc_s.so.1",
    "libstdc++.so.6",
    "libX11.so.6",
    "libXext.so.6",
    "libXrender.so.1",
    "libICE.so.6",
    "libSM.so.6",
    "libGL.so.1",
    "libgobject-2.0.so.0",
    "libgthread-2.0.so.0",
    "libglib-2.0.so.0",
    "libz.so.1",
    "libexpat.so.1",
    "libatomic.so.1",
}
LOADERS = re.compile(r"ld-linux[-\w.]*\.so\.\d+|ld64\.so\.\d+")
MACHINES = {"x86_64": 62, "aarch64": 183}
DT_NEEDED, DT_STRTAB, DT_VERNEED, DT_VERNEEDNUM = 1, 5, 0x6FFFFFFE, 0x6FFFFFFF
PT_LOAD, PT_DYNAMIC = 1, 2


def elf_facts(data):
    """(machine, needed libraries, {library: [symbol versions]}) of a little-endian ELF64 file."""
    if data[4] != 2 or data[5] != 1:
        raise ValueError("not a little-endian ELF64 file")
    machine = struct.unpack_from("<H", data, 18)[0]
    (phoff,) = struct.unpack_from("<Q", data, 32)
    phentsize, phnum = struct.unpack_from("<HH", data, 54)
    loads, dynamic = [], None
    for i in range(phnum):
        p_type, _flags, p_offset, p_vaddr, _paddr, p_filesz = struct.unpack_from(
            "<IIQQQQ", data, phoff + i * phentsize
        )
        if p_type == PT_LOAD:
            loads.append((p_vaddr, p_offset, p_filesz))
        elif p_type == PT_DYNAMIC:
            dynamic = (p_offset, p_filesz)

    def at(vaddr):
        for v, off, size in loads:
            if v <= vaddr < v + size:
                return off + (vaddr - v)
        raise ValueError("an address of the dynamic section is outside the file")

    def text(off):
        return data[off : data.index(b"\0", off)].decode()

    if dynamic is None:
        return machine, [], {}
    tags = {}
    needed = []
    for off in range(dynamic[0], dynamic[0] + dynamic[1], 16):
        tag, val = struct.unpack_from("<qQ", data, off)
        if tag == 0:
            break
        if tag == DT_NEEDED:
            needed.append(val)
        else:
            tags[tag] = val
    strtab = at(tags[DT_STRTAB]) if DT_STRTAB in tags else None
    libs = [text(strtab + n) for n in needed]
    versions = {}
    if DT_VERNEED in tags:
        off = at(tags[DT_VERNEED])
        for _ in range(tags.get(DT_VERNEEDNUM, 0)):
            _ver, cnt, file_, aux, nxt = struct.unpack_from("<HHIII", data, off)
            a = off + aux
            names = []
            for _ in range(cnt):
                _hash, _flags, _other, name, anext = struct.unpack_from("<IHHII", data, a)
                names.append(text(strtab + name))
                if not anext:
                    break
                a += anext
            versions[text(strtab + file_)] = names
            if not nxt:
                break
            off += nxt
    return machine, libs, versions


def check(wheel):
    """Problems with the wheel's manylinux claim ([] when it holds or the wheel makes none)."""
    m = re.search(r"-manylinux_(\d+)_(\d+)_(\w+)\.whl$", wheel)
    if not m:
        return []
    limit, arch = (int(m[1]), int(m[2])), m[3]
    if arch not in MACHINES:
        return [f"manylinux for {arch} is not a platform this check knows"]
    problems, seen = [], 0
    with zipfile.ZipFile(wheel) as z:
        for name in z.namelist():
            data = z.read(name)
            if data[:4] != b"\x7fELF":
                continue
            seen += 1
            try:
                machine, libs, versions = elf_facts(data)
            except (ValueError, struct.error, IndexError) as e:
                problems.append(f"{name}: unreadable ELF file ({e})")
                continue
            if machine != MACHINES[arch]:
                problems.append(f"{name}: ELF machine {machine}, not {arch}")
            for lib in libs:
                if lib not in ALLOWED and not LOADERS.fullmatch(lib):
                    problems.append(f"{name}: loads {lib}, which a manylinux system need not have")
            for lib, names in versions.items():
                for v in names:
                    g = re.fullmatch(r"GLIBC_(\d+)\.(\d+)(?:\.\d+)?", v)
                    if g and (int(g[1]), int(g[2])) > limit:
                        problems.append(
                            f"{name}: needs {v} of {lib}, newer than glibc {limit[0]}.{limit[1]}"
                        )
    if not seen:
        problems.append(
            "no ELF file in a wheel tagged manylinux: tag it for any platform (native = False)"
        )
    return problems


def main(argv):
    wheel, stamp = argv[1], argv[2]
    problems = check(wheel)
    for p in problems:
        print(f"dev-platform: {wheel.rsplit('/', 1)[-1]}: {p}", file=sys.stderr)
    if problems:
        print(
            "dev-platform: build the wheel for a platform Linux target (--config=dp-linux-x86_64 "
            "or --config=dp-linux-aarch64), which links against glibc 2.28",
            file=sys.stderr,
        )
        return 1
    with open(stamp, "w") as f:
        f.write("ok\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
