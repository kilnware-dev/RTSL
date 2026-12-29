"""Integration checks. Pass the built rtslc executable as the only argument."""
import pathlib
from native_object import read_object
import re
import subprocess
import sys
import tempfile

exe = pathlib.Path(sys.argv[1]).resolve()
fixtures = pathlib.Path(__file__).parent / "fixtures"

version = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=15)
assert version.returncode == 0 and version.stdout.strip() == "RTSLC 2026.12B4", version

def run(source, output, success=True):
    result = subprocess.run([str(exe), str(source), "-o", str(output)],
                            capture_output=True, text=True, timeout=15)
    assert (result.returncode == 0) == success, result.stdout + result.stderr
    if not success:
        assert not output.exists(), "failed compilation created an artifact"
        return []
    rows = [line.split() for line in output.read_text().splitlines()]
    assert rows[0] == ["RTSL-IR", "3"] and rows[-1] == ["end"]
    return rows

with tempfile.TemporaryDirectory() as path:
    path = pathlib.Path(path)
    out = path / "test.rtslir"
    rows = run(fixtures / "triangle.rtsl", out)
    assert [r[3] for r in rows if r[0] == "function"] == ["1", "2"]
    assert ["uniform", "0", "scene", "7", "0", "0"] in rows
    fields = {r[1]: r[2] for r in rows if r[0] == "field"}
    vertex_inputs = [(fields[r[3]], int(r[5])) for r in rows
                     if r[:3] == ["interface", "0", "0"]]
    assert vertex_inputs == [("position", 0), ("color", 1), ("normal", 2)]
    assert any(r[:3] == ["interface", "0", "1"] and fields[r[3]] == "position"
               and r[5:] == ["-1", "0"] for r in rows)
    first = out.read_bytes()
    run(fixtures / "triangle.rtsl", out)
    assert first == out.read_bytes(), "IR not deterministic"
    declarations = path / "generated.cb"
    payload = path / "shader.o"
    identity = "generated_shader_test"
    generator = ["--generate-interface", "--input", str(fixtures / "triangle.rtsl"),
                 "--source", str(path / "original shader.rtsl"),
                 "--target", "x86_64-pc-linux-gnu", "--identity", identity,
                 "--declarations", str(declarations), "--object", str(payload)]
    result = subprocess.run([str(exe), *generator], capture_output=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    native_symbol = "rtsl_" + identity + "_bytes"
    assert read_object(payload.read_bytes(), native_symbol, "elf") == first
    declaration_text = declarations.read_text()
    assert declaration_text.startswith(
        f"module {identity} {{\n"
        f'    extern "C" const u08[{len(first)}] {native_symbol};\n'
        f"    export const u08[{len(first)}]& bytes = {native_symbol};\n")
    for expected in ["export class Point", "Point::position = 0", "Point::color = 1",
                     "Point::normal = 2", "Point::attribute_count = 3",
                     "scalar_f32 = 1", "Point::layout() -> rtsl::layout<Point>",
                     "uniforms::scene = 0", "uniform_sets::scene = 0",
                     "namespace uniform_types {", "export using scene = f32[16];",
                     "class layout<Point>", "namespace rtsl {", "class vertex_attribute"]:
        assert expected in declaration_text, expected
    assert "export class uniforms {}" in declaration_text
    assert "__rtsl_" not in declaration_text
    # Reserved generated names and unsupported vertex formats are explicit errors;
    # ordinary shader compilation is still allowed.
    for source_text, diagnostic in [
        ((fixtures / "triangle.rtsl").read_text().replace("Point", "rtsl"),
         b"shader name collides with generated interface metadata"),
        ((fixtures / "triangle.rtsl").read_text().replace("position;", "layout;", 1)
             .replace("point.position", "point.layout"),
         b"shader name collides with generated interface metadata"),
        ((fixtures / "triangle.rtsl").read_text().replace("vec3 position;", "i32 position;", 1)
             .replace("vec4(point.position, 1.0)", "vec4(0.0, 0.0, 0.0, 1.0)"),
         b"unsupported or inconsistent host vertex layout"),
    ]:
        bad_interface = path / "bad-interface.rtsl"
        bad_interface.write_text(source_text)
        regular = path / "regular.rtslir"
        run(bad_interface, regular)
        regular.unlink()
        for generated_path in (declarations, payload):
            if generated_path.exists(): generated_path.unlink()
        bad_generator = generator.copy()
        bad_generator[bad_generator.index("--input") + 1] = str(bad_interface)
        result = subprocess.run([str(exe), *bad_generator], capture_output=True, timeout=15)
        assert result.returncode == 1 and diagnostic in result.stdout, result.stdout + result.stderr
        assert not declarations.exists() and not payload.exists()
    result = subprocess.run([str(exe), *generator], capture_output=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    # Native formats differ while their read-only IR bytes and declarations agree.
    generated = (declarations.read_bytes(), payload.read_bytes())
    result = subprocess.run([str(exe), *generator], capture_output=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert generated == (declarations.read_bytes(), payload.read_bytes())
    other = generator.copy()
    other[other.index("--target") + 1] = "x86_64-pc-windows-msvc"
    result = subprocess.run([str(exe), *other], capture_output=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert declarations.read_bytes() == generated[0]
    coff = payload.read_bytes()
    assert coff != generated[1]
    assert read_object(coff, native_symbol, "coff") == first
    result = subprocess.run([str(exe), *other], capture_output=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert coff == payload.read_bytes()
    alias = generator.copy()
    alias[alias.index("--target") + 1] = "x86_64-unknown-linux-gnu"
    result = subprocess.run([str(exe), *alias], capture_output=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert generated == (declarations.read_bytes(), payload.read_bytes())
    declarations.unlink()
    payload.unlink()
    unsupported = generator.copy()
    unsupported[unsupported.index("--target") + 1] = "aarch64-unknown-linux-gnu"
    result = subprocess.run([str(exe), *unsupported], capture_output=True, timeout=15)
    assert result.returncode == 1 and b"unsupported native object target" in result.stdout
    assert not declarations.exists() and not payload.exists()
    obsolete = generator.copy()
    obsolete[obsolete.index("--object")] = "--payload"
    result = subprocess.run([str(exe), *obsolete], capture_output=True, timeout=15)
    assert result.returncode == 2
    assert not declarations.exists() and not payload.exists()
    invalid_identity = generator.copy()
    invalid_identity[invalid_identity.index("--identity") + 1] = "bad-name;"
    result = subprocess.run([str(exe), *invalid_identity], capture_output=True, timeout=15)
    assert result.returncode == 2, result.stdout + result.stderr
    assert not declarations.exists() and not payload.exists()
    bad = path / "bad-generator-input.rtsl"
    bad.write_text("fn invalid() -> f32 { return unknown; }")
    rejected = generator.copy()
    rejected[rejected.index("--input") + 1] = str(bad)
    result = subprocess.run([str(exe), *rejected], capture_output=True, timeout=15)
    assert result.returncode == 1, result.stdout + result.stderr
    assert b"original shader.rtsl" in result.stdout, result.stdout + result.stderr
    assert not declarations.exists() and not payload.exists()
    rows = run(fixtures / "helpers.rtsl", out)
    assert any(r[0] == "inst" and r[2] == "26" for r in rows), "missing helper call"
    assert any(r[0] == "inst" and r[2] == "23" for r in rows), "missing loop branch"
    def decoded(field):
        return b"" if field == "-" else bytes.fromhex(field)
    attributes = {(r[1], r[2], decoded(r[3])): (int(r[4]), decoded(r[5]))
                  for r in rows if r[0] == "attribute"}
    assert attributes[("3", "0", b"enabled")] == (0, b"")
    assert attributes[("3", "0", b"custom")] == (1, b"arbitrary")
    assert attributes[("3", "0", b"with spaces")] == (1, b"a\0b")
    assert attributes[("3", "0", b"")] == (1, b"")
    assert attributes[("3", "0", b"signed")] == (2, b"-42")
    assert attributes[("3", "0", b"number")] == (3, b"+1.25e-2")
    assert attributes[("3", "0", b"bool")] == (4, b"true")
    assert attributes[("3", "0", b"stage note")] == (1, "line\n☃".encode())
    assert any(k[0] == "1" and k[2] == b"custom" and v == (2, b"42")
               for k, v in attributes.items())
    assert any(k[2] == b"label" and v == (1, b"input record") for k, v in attributes.items())
    out.unlink()
    large = path / "large.rtsl"
    large.write_text("// " + "x" * 100_000 + "\n" + (fixtures / "triangle.rtsl").read_text())
    run(large, out)
    assert first == out.read_bytes(), "source size or spelling changed IR"
    out.unlink()

    for args in [
        ["--help"],
        ["-h"],
        ["--output", str(out), str(fixtures / "triangle.rtsl")],
    ]:
        result = subprocess.run([str(exe), *args], capture_output=True, timeout=15)
        assert result.returncode == 0, result.stdout + result.stderr
    assert out.exists()
    out.unlink()
    for args in [
        [],
        ["--unknown"],
        [str(fixtures / "triangle.rtsl"), "-o"],
        [str(fixtures / "triangle.rtsl"), "-o", str(out), "-o", str(out)],
        [str(fixtures / "triangle.rtsl"), "-o", str(fixtures / "triangle.rtsl")],
    ]:
        result = subprocess.run([str(exe), *args], capture_output=True, timeout=15)
        assert result.returncode == 2, result.stdout + result.stderr
        assert not out.exists()

    # The parser bounds recursive syntax depth, not the source length.
    # A moderately nested, otherwise valid expression must still compile.
    nested = path / "nested.rtsl"
    nested.write_text("fn nested() -> f32 { return " + "(" * 100 + "1.0" + ")" * 100 + "; }")
    run(nested, out)
    out.unlink()

    literals = path / "literals.rtsl"
    literals.write_text(
        "fn even() -> f32 { return 1.000000059604644775390625; }\n"
        "fn above() -> f32 { return 1.000000059604644775390626; }\n"
        "fn min_subnormal() -> f32 { return 1e-45; }\n"
        "fn below_subnormal() -> f32 { return 1e-46; }\n"
        "fn max_finite() -> f32 { return 3.40282346638528859811704183484516925440e38; }\n"
        "fn negative_zero() -> f32 { return -0.0; }\n"
        "fn integer_unchanged() -> i32 { return 42; }\n"
        "fn bool_unchanged() -> bool { return true; }\n"
    )
    rows = run(literals, out)
    assert [r[4] for r in rows if r[0] == "inst" and r[2:4] == ["1", "4"]] == [
        "3f800000", "3f800001", "00000001", "00000000", "7f7fffff", "00000000"
    ], rows
    assert any(r[0] == "inst" and r[2:5] == ["1", "2", "42"] for r in rows)
    assert any(r[0] == "inst" and r[2:5] == ["1", "1", "true"] for r in rows)
    assert any(r[0] == "inst" and r[2:4] == ["11", "4"] for r in rows)
    out.unlink()
    invalid = [
        "fn broken() -> f32 { return 3.40282356779733661637539395458142568448e38; }",
        "fn broken() -> f32 { return 1e999999999999999999999; }",
        "fn broken() -> f32 { return 1; }",
        "fn broken() -> f32 { f32 x; }",
        "fn broken() -> f32 { return unknown; }",
        "fn broken() -> vec3 { return vec3(1.0, 2.0); }",
        "fn broken() -> f32 { f32 v; if (1) { v = 0.0; } return v; }",
        "uniform f32 x; fn broken() -> f32 { x = 1.0; return x; }",
        '#["stage": "geometry"] fn main() {}',
        '#[stage: vertex] fn main() {}',
        '#["stage": vertex] fn main() {}',
        '#["stage": 1] fn main() {}',
        '#["stage": -"vertex"] fn main() {}',
        r'#["bad\q"] fn main() {}',
        "struct A { vec3 x; vec4 x; }",
        "/* unterminated",
        "fn broken() -> f32 { return 1.0e; }",
        "fn broken() -> f32 { return " + "(" * 160 + "1.0" + ")" * 160 + "; }",
        "struct Base { vec3 color; }; struct V : Position { vec3 color; }; "
        '#["stage": "vertex"] fn main(Base x) -> V { V v; return v; } '
        '#["stage": "fragment"] fn main(Base x) -> vec4 { return vec4(x.color, 1.0); }' ,
    ]
    for source in invalid:
        bad = path / "bad.rtsl"
        bad.write_text(source)
        run(bad, out, success=False)
print("RTSL integration tests passed")
