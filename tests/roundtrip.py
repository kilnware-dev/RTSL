"""Decode and reserialize the compiler's own IR3."""
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, reader = [Path(arg).resolve() for arg in sys.argv[1:]]
fixtures = Path(__file__).parent / "fixtures"
with tempfile.TemporaryDirectory() as directory:
    work = Path(directory)
    source = work / "linked.rtslp"
    output = work / "roundtrip.rtslp"
    for fixture in ("triangle.rtsl", "helpers.rtsl", "linked_triangle.rtsl"):
        subprocess.run([compiler, fixtures / fixture, "-o", source], check=True)
        subprocess.run([reader, source, output], check=True)
        assert source.read_bytes() == output.read_bytes()
    text = source.read_text()
    for bad in (
        text.replace("RTSL-IR 3", "RTSL-IR 2"),
        text.replace("interface 0 0 1 8 0 1", "interface 0 0 999 8 0 1"),
        text.replace("interface 0 0 1 8 0 1", "interface 0 0 1 999 0 1"),
        text.replace("interface 0 0 1 8 0 1", "interface 0 0 1 8 9 1"),
        text.replace("attribute 3 0 7374616765", "attribute 3 999 7374616765"),
        text.replace("7374616765 1 766572746578", "7374616765 0 766572746578"),
        text.replace("7374616765 1 766572746578", "7374616765 2 766572746578"),
        text.replace("7374616765 1 766572746578", "7374616765 9 766572746578"),
        text.replace("7374616765 1 766572746578", "737461676q 1 766572746578"),
        text.replace("3f800000", "7f800000"),
        text.replace("3f800000", "3f80000q"),
        text.replace("end\n", "end\ntrailing\n"),
    ):
        assert bad != text
        source.write_text(bad)
        output.unlink(missing_ok=True)
        assert subprocess.run([reader, source, output]).returncode == 1
        assert not output.exists()
print("PASS IR3 source-neutral roundtrip, malformed artifact rejection")
