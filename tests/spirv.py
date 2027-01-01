"""Vulkan target integration with SPIRV-Tools validation of real compiler output."""
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

compiler = Path(sys.argv[1]).resolve()
validator = Path(sys.argv[2]).resolve()
fixtures = Path(__file__).parent / "fixtures"
with tempfile.TemporaryDirectory() as directory:
    work = Path(directory)
    for stage in ("vertex", "fragment"):
        output = work / (stage + ".spv")
        args = [compiler, "--spirv", stage, fixtures / "spirv_triangle.rtsl", "-o", output]
        subprocess.run(args, check=True, timeout=15)
        words = output.read_bytes()
        assert len(words) % 4 == 0
        assert struct.unpack_from("<II", words) == (0x07230203, 0x00010000)
        subprocess.run([validator, "--target-env", "vulkan1.0", output], check=True, timeout=15)
        subprocess.run(args, check=True, timeout=15)
        assert words == output.read_bytes()
    # Existing lit fixture needs uniforms and control flow, which the first
    # target must diagnose before creating an output.
    output = work / "unsupported.spv"
    result = subprocess.run([compiler, "--spirv", "vertex", fixtures / "triangle.rtsl", "-o", output], timeout=15)
    assert result.returncode == 1 and not output.exists()
    source = fixtures / "spirv_triangle.rtsl"
    # Invalid target arguments must not silently fall back to IR.
    for flags in (["--spirv", "compute"], ["--spirv", "vertex", "--spirv", "fragment"],
                  ["--spirv", "vertex", "--debug-map", str(work / "debug.map")]):
        result = subprocess.run([compiler, *flags, source, "-o", output], timeout=15)
        assert result.returncode == 2 and not output.exists()
    # Ordinary compilation still produces IR3 rather than SPIR-V.
    ir = work / "triangle.rtslir"
    subprocess.run([compiler, source, "-o", ir], check=True, timeout=15)
    assert ir.read_text().startswith("RTSL-IR 3\n")
print("PASS Vulkan vertex and fragment SPIR-V, deterministic output, unsupported rejection")
