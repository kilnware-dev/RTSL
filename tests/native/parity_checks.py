"""Compare native entry results against the actual independent Rutile reference."""
import pathlib
import re
import subprocess
import sys

native, reference, cube, voxel, branchless, non_dominating, loop, conditional = sys.argv[1:]
arguments = [str(pathlib.Path(path).resolve()) for path in (cube, voxel, branchless, non_dominating, loop, conditional)]


def words(executable):
    proc = subprocess.run([str(pathlib.Path(executable).resolve()), *arguments],
                          check=True, stdout=subprocess.PIPE, text=True)
    records = proc.stdout.splitlines()
    assert len(records) == 32 * (10 + 4 + 4 + 4) + 13 * 8, (executable, len(records))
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
    arithmetic_nan = (32 * (10 + 4 + 4) <= index < 32 * (10 + 4 + 4 + 4)
                      and (index - 32 * (10 + 4 + 4)) % 4 != 0)
    assert left == right or (arithmetic_nan and nan(left) and nan(right)), (
        index, hex(left), hex(right))
# Independently assert the paths exercised, not merely agreement between
# both evaluators on an unexpected status. Status, function, PC, steps.
expected_reports = [
    (4, 0, 0, 0), (4, 0, 3, 2), (5, 0, 3, 3), (5, 0, 3, 3),
    (4, 0, 0, 0), (4, 0, 2, 2), (4, 0, 2, 3), (4, 0, 2, 64),
    (4, 0, 0, 0), (4, 0, 2, 2), (4, 0, 3, 3), (6, 0, 7, 8),
    (0, 0, 0, 0),
]
reports_start = 32 * (10 + 4 + 4 + 4)
for index, report in enumerate(expected_reports):
    base = reports_start + 8 * index
    assert tuple(actual[base:base + 4]) == report
    expected_output = [0x55aa55aa] * 4 if report[0] != 0 else [0] * 4
    assert actual[base + 4:base + 8] == expected_output
print(f"Native/Rutile parity passed: {len(actual)} words, "
      f"{sum(a == b for a, b in zip(actual, expected))} bit-identical")
