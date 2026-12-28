"""Exact native/reference canonical integer values, failure identity and fuel."""
import pathlib
import re
import struct
import subprocess
import sys
import tempfile

native, reference, artifact, boundaries, unsigned_literal = [
    str(pathlib.Path(path).resolve()) for path in sys.argv[1:]
]

STAGES = ["signed_arithmetic", "unsigned_arithmetic", "signed_vector", "unsigned_vector",
          "signed_order", "unsigned_order", "signed_sum"]
cases = [[] for _ in STAGES]
ONE = 0x3f800000
MIN, MAX, UMAX = -0x80000000, 0x7fffffff, 0xffffffff


def add(stage, mode, a=0, b=0, expected=0, left=(0, 0), right=(0, 0), pair=(0, 0),
        status=0, op=None, output=(1, 1, 1, 1), budget=1024, func=None):
    words = [mode, a, b, expected, *left, *right, *pair]
    assert len(words) == 10
    cases[stage].append((budget, words, status, op, output, func))


# Signed scalar checks, including precisely the i32-min/-1 quotient that
# must fail range check without ever executing undefined i32 sdiv.
add(0, 0, MAX, -1, MAX - 1)
add(0, 0, MAX, 1, status=7, op=13)
add(0, 0, MIN, -1, status=7, op=13)
add(0, 1, MIN, -1, MIN + 1)
add(0, 1, MIN, 1, status=7, op=14)
add(0, 1, MAX, -1, status=7, op=14)
add(0, 2, -3, 5, -15)
add(0, 2, MAX, 2, status=7, op=15)
add(0, 2, MIN, -1, status=7, op=15)
add(0, 3, -7, 3, -2)
add(0, 3, MIN, 1, MIN)
add(0, 3, MIN, -1, status=7, op=16)
add(0, 3, 3, 0, status=8, op=16)
add(0, 4, -7, expected=7)
add(0, 4, MIN, status=7, op=11)
add(0, 5, MIN, 1, 1)
add(0, 5, -3, -7, -3)
add(0, 6, 3, -2, -6)
add(0, 6, MAX, 2, status=7, op=15, func="signed_product")

# Unsigned scalar arithmetic is modulo 2^32, not signed overflow.
add(1, 0, UMAX, 1, 0)
add(1, 1, 0, 1, UMAX)
add(1, 2, 0x80000000, 2, 0)
add(1, 2, UMAX, UMAX, 1)
add(1, 3, UMAX, 2, UMAX // 2)
add(1, 3, UMAX, 0, status=8, op=16)
add(1, 4, 1, expected=UMAX)
add(1, 4, 0x80000000, expected=0x80000000)
add(1, 5, 0x80000000, 1, 0x80000000)

# Signed vector operations, constructor, both scalar splats and exact lane
# failure order: lane 0 div-zero vs lane 1 overflow, then vice versa.
add(2, 0, left=(1, -3), right=(2, -4), pair=(3, -7))
add(2, 0, left=(1, MAX), right=(1, 1), status=7, op=13)
add(2, 1, left=(7, -3), right=(3, -1), pair=(4, -2))
add(2, 1, left=(1, MIN), right=(1, 1), status=7, op=14)
add(2, 2, left=(1, -3), right=(2, 4), pair=(2, -12))
add(2, 2, left=(1, MAX), right=(1, 2), status=7, op=15)
add(2, 3, left=(-7, 9), right=(3, 2), pair=(-2, 4))
add(2, 3, left=(1, MIN), right=(0, -1), status=8, op=16)
add(2, 3, left=(MIN, 1), right=(-1, 0), status=7, op=16)
add(2, 3, left=(1, MIN), right=(1, -1), status=7, op=16)
add(2, 3, left=(1, 8), right=(1, 0), status=8, op=16)
add(2, 4, left=(-5, 4), pair=(5, -4))
add(2, 4, left=(1, MIN), status=7, op=11)
add(2, 5, left=(MIN, 2), right=(1, -7), pair=(1, 2))
add(2, 6, a=3, left=(2, -4), pair=(6, -12))
add(2, 6, a=2, left=(1, MAX), status=7, op=15)
add(2, 7, b=-1, left=(7, MIN), status=7, op=16)
add(2, 7, b=2, left=(-7, 9), pair=(-3, 4))
add(2, 7, b=0, left=(7, 8), status=8, op=16)
add(2, 8, a=-123, pair=(-123, -123))
add(2, 9, a=MIN, b=MAX, pair=(MIN, MAX))

# Unsigned vector operations and splats, with two distinct lanes.
add(3, 0, left=(UMAX, 8), right=(1, UMAX), pair=(0, 7))
add(3, 1, left=(0, 8), right=(1, 10), pair=(UMAX, UMAX - 1))
add(3, 2, left=(UMAX, 0x80000000), right=(UMAX, 2), pair=(1, 0))
add(3, 3, left=(UMAX, 8), right=(2, 3), pair=(UMAX // 2, 2))
add(3, 3, left=(UMAX, 8), right=(2, 0), status=8, op=16)
add(3, 4, left=(1, 0), pair=(UMAX, 0))
add(3, 5, left=(UMAX, 0), right=(1, 0x80000000), pair=(UMAX, 0x80000000))
add(3, 6, a=2, left=(UMAX, 0x80000000), pair=(UMAX - 1, 0))
add(3, 7, b=2, left=(UMAX, 9), pair=(UMAX // 2, 4))
add(3, 7, b=0, left=(1, 2), status=8, op=16)
add(3, 8, a=UMAX, pair=(UMAX, UMAX))
add(3, 9, a=0x80000000, b=1, pair=(0x80000000, 1))

# Distinguish signed vs unsigned comparisons on the same bit patterns.
for stage, left, right in [(4, MIN, 1), (4, MAX, -1), (4, -3, -3),
                           (5, 0x80000000, 1), (5, 0x7fffffff, UMAX), (5, UMAX, UMAX)]:
    add(stage, 0, left, right, output=(left < right, left <= right, left > right, left >= right))
    add(stage, 1, left, right, output=(left == right, left != right, 1, 1))

# Existing signed loop, literals, checked addition and exact fuel boundary.
add(6, 0, 0, expected=0)
add(6, 0, 4, expected=10)
add(6, 0, 10, expected=55)
add(6, 0, 4, expected=10, status=4, budget=0)
add(6, 0, 4, expected=10, status=4, budget=1)
add(6, 0, 4, expected=10, status=4, budget=16)

# Look up independent expected type/function/op for each arithmetic failure
# from the actual canonical artifact (not generated LLVM or native plan).
functions, operations = {}, {}
for row in pathlib.Path(artifact).read_text().splitlines():
    fields = row.split()
    if fields[0] == "function":
        fid = int(fields[1])
        functions[fid] = (fields[2], int(fields[8]), int(fields[9]))
    elif fields[0] == "inst":
        operations[int(fields[1])] = (int(fields[2]), int(fields[3]))

with tempfile.TemporaryDirectory() as directory:
    fixture = pathlib.Path(directory) / "integer-cases.bin"
    packed = [len(stage) for stage in cases]
    for stage in cases:
        for budget, words, *_ in stage:
            packed.extend([budget, *[word & UMAX for word in words]])
    fixture.write_bytes(struct.pack(f"<{len(packed)}I", *packed))

    def run(executable, extra):
        text = subprocess.check_output([executable, artifact, str(fixture), *extra], text=True)
        words = text.splitlines()
        assert len(words) == sum(map(len, cases)) * 8
        assert all(re.fullmatch(r"[0-9a-f]{8}", word) for word in words)
        return [int(word, 16) for word in words]

    actual = run(native, [boundaries, unsigned_literal])
    expected = run(reference, [])

assert actual == expected, next((i, a, b) for i, (a, b) in enumerate(zip(actual, expected)) if a != b)
cursor = 0
for stage_index, stage in enumerate(cases):
    for budget, words, status, op, output, func in stage:
        row = actual[cursor:cursor + 8]
        cursor += 8
        assert row[0] == status, (STAGES[stage_index], words, row, status)
        if status == 0:
            assert row[1:4] == [0, 0, 0] and row[4:] == [ONE if lane else 0 for lane in output]
            continue
        assert row[4:] == [0x55aa55aa] * 4
        name, first, count = functions[row[1]]
        assert first <= row[2] < first + count
        if status == 4:
            assert row[3] == budget
            if budget == 0:
                assert name == STAGES[stage_index] and row[2] == first
        else:
            assert row[3] > 0 and row[3] <= budget
            assert name == (func or STAGES[stage_index])
            assert operations[row[2]][0] == op
print(f"Native/Rutile integer parity passed: {sum(map(len, cases))} typed cases, {len(actual)} exact words")
