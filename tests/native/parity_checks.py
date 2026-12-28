"""Compare native entry results against the actual independent Rutile reference."""
import pathlib
import re
import subprocess
import sys
import struct
import time

native, reference, *artifacts = sys.argv[1:]
assert len(artifacts) == 11
arguments = [str(pathlib.Path(path).resolve()) for path in artifacts]
word_count = 808 + 32 * 15 * 2 + 576 * 4 + 32 * 4 * 2 + (129 + 4 + 4 + 5) * 8


def words(executable):
    start = time.perf_counter()
    proc = subprocess.run([str(pathlib.Path(executable).resolve()), *arguments],
                          check=True, stdout=subprocess.PIPE, text=True)
    records = proc.stdout.splitlines()
    elapsed = time.perf_counter() - start
    print(f"{pathlib.Path(executable).name} total differential wall time {elapsed:.3f}s")
    assert len(records) == word_count, (executable, len(records))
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
# Actual voxel terrain shade output follows the independent mask/UV
# expectations taken from Rutile's existing voxel_shader check.
terrain_start = 808 + 32 * 15 * 2
for i in range(576):
    test = i % 12
    mask = (i // 12) % 16
    dark = test < 8 and bool(mask & (1 << (test % 4)))
    factor = 0.98 * 0.7 * (0.82 if dark else 1.0)
    expected_rgb = [0.2 * factor, 0.4 * factor, 0.6 * factor, 1.0]
    words_ = actual[terrain_start + i * 4:terrain_start + i * 4 + 4]
    floats_ = [struct.unpack("<f", struct.pack("<I", word))[0] for word in words_]
    assert all(abs(a - b) < 0.0001 for a, b in zip(floats_, expected_rgb)), (i, floats_, expected_rgb)

# Explicit independent expected canonical failure identities, and shared
# budget sweep exercises child frames rather than merely the stage.
new_reports_start = terrain_start + 576 * 4 + 32 * 4 * 2
new_reports = [actual[i:i + 8] for i in range(new_reports_start, len(actual), 8)]
assert len(new_reports) == 142
assert any(row[0] == 4 and row[1] != new_reports[0][1] for row in new_reports[:129])
assert new_reports[128][0] == 0
for row in new_reports:
    if row[0] != 0:
        assert row[4:] == [0x55aa55aa] * 4
helper_reports = [(4, 1, 7, 0), (4, 1, 9, 2), (4, 1, 10, 3), (5, 0, 6, 19)]
caller_reports = [(4, 1, 3, 0), (4, 1, 6, 2), (5, 1, 6, 3), (5, 1, 6, 3)]
assert [tuple(row[:4]) for row in new_reports[129:133]] == helper_reports
assert [tuple(row[:4]) for row in new_reports[133:137]] == caller_reports
assert new_reports[140][0] == 6 and new_reports[140][1] == 0  # helper uniform failure
assert new_reports[141] == [0] * 8  # opposite path skips helper and binding
print(f"Native/Rutile parity passed: {len(actual)} words, "
      f"{sum(a == b for a, b in zip(actual, expected))} bit-identical")
