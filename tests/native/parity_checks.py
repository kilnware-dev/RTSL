"""Compare native entry results against the actual independent Rutile reference."""
import pathlib
import re
import subprocess
import sys

native, reference, cube, voxel, branchless = sys.argv[1:]
arguments = [str(pathlib.Path(path).resolve()) for path in (cube, voxel, branchless)]


def words(executable):
    proc = subprocess.run([str(pathlib.Path(executable).resolve()), *arguments],
                          check=True, stdout=subprocess.PIPE, text=True)
    records = proc.stdout.splitlines()
    assert len(records) == 32 * (10 + 4 + 4), (executable, len(records))
    assert all(re.fullmatch(r"[0-9a-f]{8}", row) for row in records)
    return [int(row, 16) for row in records]


def nan(bits):
    return bits & 0x7fffffff > 0x7f800000


actual = words(native)
expected = words(reference)
for index, (left, right) in enumerate(zip(actual, expected)):
    # The first branchless lane selects one original operand in max, including
    # NaN payload and signed zero. Other arithmetic lanes may produce NaN with
    # implementation-dependent payload, but never accept differing finite bits.
    arithmetic_nan = index >= 32 * (10 + 4) and (index - 32 * (10 + 4)) % 4 != 0
    assert left == right or (arithmetic_nan and nan(left) and nan(right)), (
        index, hex(left), hex(right))
print(f"Native/Rutile parity passed: {len(actual)} words, "
      f"{sum(a == b for a, b in zip(actual, expected))} bit-identical")
