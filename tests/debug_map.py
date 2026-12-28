"""Exercise RTSD1 generation and exact independent validation over the native CLI."""
import os
import pathlib
import re
import struct
import subprocess
import sys
import tempfile

exe = pathlib.Path(sys.argv[1]).resolve()
fixtures = pathlib.Path(__file__).parent / "fixtures"


def run(*args, expected=0):
    p = subprocess.run([str(exe), *map(str, args)], capture_output=True, timeout=30)
    assert p.returncode == expected, (args, p.returncode, p.stdout, p.stderr)
    return p


def decode(blob):
    magic, version, ns, ni, nf, np, nl = struct.unpack_from("<8s6I", blob)
    assert magic == b"RTSD\r\n\x1a\n" and version == 1
    source = blob[32:32 + ns]
    ir = blob[32 + ns:32 + ns + ni]
    pos = 32 + ns + ni
    functions = [struct.unpack_from("<3I", blob, pos + i * 12) for i in range(nf)]
    pc_start = pos + nf * 12
    pcs = [struct.unpack_from("<5I", blob, pc_start + i * 20) for i in range(np)]
    local_start = pc_start + np * 20
    locals_ = [struct.unpack_from("<5I", blob, local_start + i * 20) for i in range(nl)]
    assert local_start + nl * 20 == len(blob)
    assert [f[0] for f in functions] == list(range(nf))
    assert [p[1] for p in pcs] == list(range(np))
    assert [l[1] for l in locals_] == list(range(nl))
    for _, offset, length in functions:
        assert source[offset:offset + length] == b"fn"
    ir_rows = [line.split() for line in ir.splitlines()]
    for row in (r for r in ir_rows if r[0] == b"function"):
        function = int(row[1]); first_local, local_count = int(row[5]), int(row[7])
        first_pc, pc_count = int(row[8]), int(row[9])
        assert all(p[0] == function for p in pcs[first_pc:first_pc + pc_count])
        assert all(l[0] == function for l in locals_[first_local:first_local + local_count])
    for row in (r for r in ir_rows if r[0] == b"local"):
        local = int(row[1])
        assert locals_[local][-1] == int(row[-1])
        if row[2] == b"-":
            assert locals_[local][2:4] == (0, 0)
    for function, _, kind, offset, length in pcs:
        assert function < nf and kind in (0, 1)
        if kind == 0:
            assert (offset, length) == (0, 0)
        else:
            assert 0 < length <= ns - offset
            assert not any(c in source[offset:offset + length] for c in b"\r\n\t ")
    for function, _, offset, length, parameter in locals_:
        assert function < nf and parameter in (0, 1)
        if length:
            assert offset < ns and length <= ns - offset
        else:
            assert offset == 0 and not parameter
    return source, ir, functions, pcs, locals_, pc_start, local_start


with tempfile.TemporaryDirectory() as path:
    path = pathlib.Path(path)
    source = path / "shader.rtsl"
    # Unicode in comment, CRLF, multiple named stages, helper, branches and loops.
    raw = b"// " + "ö雪🙂".encode() + b"\r\n" + (fixtures / "helpers.rtsl").read_bytes().replace(b"\n", b"\r\n")
    source.write_bytes(raw)
    ordinary = path / "ordinary.ir"
    artifact = path / "debug.ir"
    debug = path / "debug.rtsd"
    run(source, "-o", ordinary)
    run(source, "-o", artifact, "--debug-map", debug)
    assert ordinary.read_bytes() == artifact.read_bytes()
    blob = debug.read_bytes()
    snap, ir, functions, pcs, locals_, pc_start, local_start = decode(blob)
    assert snap == raw and ir == artifact.read_bytes()
    assert len(functions) > 1 and len(pcs) > 1 and len(locals_) > 1
    assert any(p[2] == 0 for p in pcs) and any(p[2] == 1 for p in pcs)
    run("--verify-debug-map", debug, "--input", source, "--artifact", artifact)
    # Multi-stage identity, actual nested expression anchors, and synthetic logical slots.
    multi = path / "multi.rtsl"
    multi.write_bytes(b"fn logical(bool a, bool b) -> bool { return a && b; }\n" +
                      (fixtures / "triangle.rtsl").read_bytes())
    run(multi, "-o", path / "multi.ir", "--debug-map", path / "multi.rtsd")
    ms, mi, mf, mp, ml, _, _ = decode((path / "multi.rtsd").read_bytes())
    assert len(mf) == 3 and any(l[2:4] == (0, 0) for l in ml)
    assert any(p[2] == 1 and ms[p[3]:p[3] + p[4]] == b"return" for p in mp)
    run("--verify-debug-map", path / "multi.rtsd", "--input", multi, "--artifact", path / "multi.ir")
    run(source, "-o", path / "again.ir", "--debug-map", path / "again.rtsd")
    assert (path / "again.rtsd").read_bytes() == blob
    # The normal CBI generator still emits exactly the canonical IR bytes.
    declarations, payload = path / "generated.cb", path / "payload.c"
    run("--generate-interface", "--input", source, "--source", source,
        "--target", "x86_64-pc-linux-gnu", "--identity", "debug_test",
        "--declarations", declarations, "--payload", payload)
    encoded = payload.read_text().partition("{")[2].rpartition("}")[0]
    assert bytes(map(int, re.findall(r"\d+", encoded))) == ir
    # Output files are exclusive; preserve existing IR, map, input and aliases.
    run(source, "-o", artifact, "--debug-map", debug, expected=1)
    assert artifact.read_bytes() == ir and debug.read_bytes() == blob
    existing = path / "existing.rtsd"; existing.write_bytes(b"sentinel")
    new_ir = path / "new.ir"
    run(source, "-o", new_ir, "--debug-map", existing, expected=1)
    assert existing.read_bytes() == b"sentinel" and not new_ir.exists()
    # C11 exclusive mode prevents aliases from overwriting an existing source.
    for label, create in [("hard", os.link), ("sym", os.symlink)]:
        alias = path / (label + ".ir")
        try:
            create(source, alias)
        except (OSError, NotImplementedError):
            continue  # OS may not allow symlinks on Windows.
        run(source, "-o", alias, "--debug-map", path / (label + ".rtsd"), expected=1)
        assert source.read_bytes() == raw
        run(source, "-o", path / (label + "-map.ir"), "--debug-map", alias, expected=1)
        assert source.read_bytes() == raw
    for args in [("--debug-map",), ("--debug-map", path / "x", "--debug-map", path / "y")]:
        run(source, "-o", path / "invalid.ir", *args, expected=2)
    # A semantic failure never publishes staged paths.
    bad = path / "bad.rtsl"; bad.write_text("fn invalid() -> f32 { return unknown; }")
    run(bad, "-o", path / "bad.ir", "--debug-map", path / "bad.rtsd", expected=1)
    assert not (path / "bad.ir").exists() and not (path / "bad.rtsd").exists()
    oversized = path / "oversized.rtsl"
    oversized.write_bytes(b"//" + b"x" * (16 * 1024 * 1024))
    result = run(oversized, "-o", path / "oversized.ir", "--debug-map", path / "oversized.rtsd", expected=1)
    assert b"size limit" in result.stdout
    assert not (path / "oversized.ir").exists() and not (path / "oversized.rtsd").exists()
    # Every malformed or inconsistent input is rejected without following its counts.
    malformed = path / "malformed.rtsd"
    for mutated in [b"", blob[:-1], blob + b"\0", b"X" + blob[1:],
                    blob[:8] + struct.pack("<I", 2) + blob[12:],
                    blob[:12] + struct.pack("<I", 0xffffffff) + blob[16:],
                    blob[:pc_start] + struct.pack("<I", 0xffffffff) + blob[pc_start + 4:],
                    blob[:pc_start + 4] + struct.pack("<I", 0xffffffff) + blob[pc_start + 8:],
                    blob[:pc_start + 8] + struct.pack("<I", 2) + blob[pc_start + 12:],
                    blob[:pc_start + 12] + struct.pack("<I", 0xffffffff) + blob[pc_start + 16:],
                    blob[:local_start + 4] + struct.pack("<I", 0xffffffff) + blob[local_start + 8:]]:
        malformed.write_bytes(mutated)
        run("--verify-debug-map", malformed, "--input", source, "--artifact", artifact, expected=1)
    source.write_bytes(raw + b"// changed\r\n")
    run("--verify-debug-map", debug, "--input", source, "--artifact", artifact, expected=1)
    source.write_bytes(raw)
    artifact.write_bytes(ir + b"\n")
    run("--verify-debug-map", debug, "--input", source, "--artifact", artifact, expected=1)
    artifact.write_bytes(ir)
    run("--verify-debug-map", debug, "--input", source, "--artifact", artifact)

print("RTSL debug map integration tests passed")
