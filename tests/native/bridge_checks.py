"""Private structured plan tests: validation, exact fuel, readiness and output commit."""
import ctypes
import pathlib
import struct
import sys

bridge = ctypes.CDLL(str(pathlib.Path(sys.argv[1]).resolve()))
U32 = ctypes.c_uint32
P32 = ctypes.POINTER(U32)
compile_ = bridge.rtsl_llvm_compile_plan
compile_.argtypes = [P32, ctypes.c_size_t, P32, P32]
compile_.restype = ctypes.c_void_p
invoke = bridge.rtsl_llvm_invoke
invoke.argtypes = [ctypes.c_void_p, P32, ctypes.c_size_t, P32, ctypes.c_size_t,
                   P32, ctypes.c_size_t, U32, P32]
invoke.restype = U32
destroy = bridge.rtsl_llvm_destroy
destroy.argtypes = [ctypes.c_void_p]
destroy.restype = None
isolated = bridge.rtsl_llvm_test_process_isolated
isolated.argtypes = [ctypes.c_void_p]
isolated.restype = U32
try:
    bridge.rtsl_llvm_compile
    raise AssertionError("obsolete arbitrary LLVM text entry still exported")
except AttributeError:
    pass

NONE = 0xffffffff
F = 9
L = 5
P = 100
types = [[kind, 0, NONE, 0, 0] for kind in range(100, 105)] + [
    [105, 4, 4, 0, 0],   # vec4
    [107, 0, NONE, 0, 1],  # input record { f32 x }
    [106, 4, 4, 0, 0],   # mat4
]


def inst(op, type_, a=NONE, b=NONE, c=NONE, d=NONE, bits=0):
    return [op, type_, a, b, c, d, bits]


def closure(frames, uniform=False, type_rows=None, field_types=None):
    # row: canonical id, stage, first local, parameter count, local types,
    # first instruction, result type, instruction rows
    if type_rows is None:
        type_rows = types
    if field_types is None:
        field_types = [4]
    data = [2, 0, frames[-1][0], len(type_rows), len(field_types), len(frames),
            sum(len(f[4]) for f in frames), int(uniform),
            sum(len(f[7]) for f in frames), 0]
    for row in type_rows:
        data.extend(row)
    data.extend(field_types)
    for fid, stage, first_local, params, locals_, first_pc, result, code in frames:
        data += [fid, stage, first_local, params, len(locals_), first_pc, len(code), result]
    for f in frames:
        data.extend(f[4])
    if uniform:
        data.append(7)
    for f in frames:
        for row in f[7]:
            data.extend(row)
    data[1] = len(data)
    return data


def plan(code, uniform=False):
    return closure([(F, 302, L, 1, [6], P, 5, code)], uniform)


def create(data):
    raw = (U32 * len(data))(*data)
    metadata = (U32 * 3)()
    status = U32(99)
    handle = compile_(raw, len(data), metadata, ctypes.byref(status))
    return handle, status.value, list(metadata)


def run(handle, x, budget, uniform=None, output_count=4, uniform_count=None, input_count=1):
    source = (U32 * 1)(x)
    target = (U32 * 4)(*[0x55aa55aa] * 4)
    report = (U32 * 3)()
    binding = (U32 * len(uniform))(*uniform) if uniform is not None else None
    count = len(uniform) if uniform is not None else 0
    if uniform_count is not None:
        count = uniform_count
    status = invoke(handle, source, input_count, target, output_count, binding, count, budget, report)
    return status, list(target), list(report)


basic = [
    inst(203, 6, L),
    inst(204, 4, P, 0),
    inst(206, 4, P + 1),
    inst(209, 5, P + 2),
    inst(225, 0, P + 3),
]
valid = plan(basic)
handle, status, layout = create(valid)
assert handle and status == 0 and layout == [1, 4, 0], (status, layout)
try:
    assert isolated(handle) == 1
    assert run(handle, 0x80000000, 5) == (0, [0x80000000] * 4, [F, P + 4, 5])
    for budget in range(5):
        assert run(handle, 0, budget) == (4, [0x55aa55aa] * 4, [F, P + budget, budget])
    assert run(handle, 0, 5, output_count=3)[0] == 1
    assert run(handle, 0, 5, input_count=0)[0] == 1
    assert run(handle, 0, 5, uniform=[0])[0] == 1
finally:
    destroy(handle)

# Canonical verifier's earlier() is textual, not dominance. A jump skips
# a textual producer; the generated consumer must fail at the exact PC.
non_dominating = [
    inst(201, 1, bits=0),
    inst(224, 0, P, P + 3),
    inst(201, 4, bits=0x3f800000),
    inst(209, 5, P + 2),
    inst(225, 0, P + 3),
]
handle, status, _ = create(plan(non_dominating))
assert handle and status == 0
try:
    assert run(handle, 0, 10) == (5, [0x55aa55aa] * 4, [F, P + 3, 3])
finally:
    destroy(handle)

# An address is independently ready only after its address instruction ran.
skipped_address = [
    inst(201, 1, bits=0),
    inst(224, 0, P, P + 3),
    inst(203, 6, L),
    inst(204, 4, P + 2, 0),
    inst(206, 4, P + 3),
    inst(209, 5, P + 4),
    inst(225, 0, P + 5),
]
handle, status, _ = create(plan(skipped_address))
assert handle and status == 0
try:
    assert run(handle, 0, 10) == (5, [0x55aa55aa] * 4, [F, P + 3, 3])
finally:
    destroy(handle)

# Self loop: no branch can bypass fuel guard.
loop = basic[:4] + [inst(223, 0, P + 4), inst(225, 0, P + 3)]
handle, status, _ = create(plan(loop))
assert handle and status == 0
try:
    assert run(handle, 0, 64) == (4, [0x55aa55aa] * 4, [F, P + 4, 64])
finally:
    destroy(handle)

# Conditional uniform read; skipped read succeeds without binding.
conditional_uniform = basic[:3] + [
    inst(201, 4, bits=0),
    inst(221, 1, P + 2, P + 3),
    inst(224, 0, P + 4, P + 7),
    inst(205, 7, 0),
    inst(209, 5, P + 2),
    inst(225, 0, P + 7),
]
handle, status, layout = create(plan(conditional_uniform, True))
assert handle and status == 0 and layout == [1, 4, 16]
try:
    assert run(handle, 0, 20) == (0, [0] * 4, [F, P + 8, 8])
    assert run(handle, 0x3f800000, 20) == (6, [0x55aa55aa] * 4, [F, P + 6, 7])
    assert run(handle, 0x3f800000, 20, [0] * 16) == (0, [0x3f800000] * 4, [F, P + 8, 9])
    assert run(handle, 0, 20, uniform_count=16)[0] == 1
    assert run(handle, 0, 20, [0] * 15)[0] == 1
finally:
    destroy(handle)

# Exact predicate output observed via branch, including unordered != and
# signed-zero equality; no need to expose boolean words at public stage ABI.
def f32(bits):
    return struct.unpack("<f", struct.pack("<I", bits))[0]


for op, relation in [
    (217, lambda a, b: a == b), (218, lambda a, b: a != b),
    (219, lambda a, b: a < b), (220, lambda a, b: a <= b),
    (221, lambda a, b: a > b), (222, lambda a, b: a >= b),
]:
    candidate = basic[:3] + [
        inst(201, 4, bits=0),
        inst(op, 1, P + 2, P + 3),
        inst(224, 0, P + 4, P + 8),
        inst(201, 4, bits=0x3f800000),
        inst(223, 0, P + 9),
        inst(201, 4, bits=0),
        # use separate ret paths to avoid textual non-dominance
    ]
    candidate[5] = inst(224, 0, P + 4, P + 9)
    candidate[7] = inst(209, 5, P + 6)
    candidate[8] = inst(225, 0, P + 7)
    candidate += [inst(201, 4, bits=0), inst(209, 5, P + 9), inst(225, 0, P + 10)]
    handle, status, _ = create(plan(candidate))
    assert handle and status == 0, (op, status)
    try:
        for x in (0, 0x80000000, 0x3f800000, 0xbf800000, 0x7fc12345, 0x7f800000):
            expected = 0x3f800000 if relation(f32(x), 0.0) else 0
            status, result, _ = run(handle, x, 20)
            assert status == 0 and result == [expected] * 4, (op, x, status, result)
    finally:
        destroy(handle)

def changed(data, index, value):
    out = data.copy()
    out[index] = value
    return out


instruction_start = 10 + len(types) * 5 + 1 + 8 + 1
bad = [
    [], valid[:-1], valid + [0], changed(valid, 0, 1),
    changed(valid, 3, 0xffffffff), changed(valid, 4, 0xffffffff),
    changed(valid, 5, 2), changed(valid, 6, 0xffffffff),
    changed(valid, 8, 0xffffffff), changed(valid, 9, 1),
    changed(valid, 10 + 5 * 5 + 1, 5), # vector width
    changed(valid, 10 + 6 * 5 + 3, 0xffffffff), # record field range
    changed(valid, 10 + len(types) * 5, 0xffffffff), # field type
    changed(valid, instruction_start, 999), # unknown opcode
    changed(valid, instruction_start + 2, L - 1), # local ownership
    changed(valid, instruction_start + 7 + 3, 1), # member out of range
    changed(valid, instruction_start + 14 + 2, P + 3), # forward use
    changed(valid, instruction_start + 14 + 2, P + 2), # self use
    changed(valid, instruction_start + 21 + 2, P + 1), # address as value
    changed(valid, instruction_start + 28 + 2, P + 2), # result mismatch
    plan(basic[:4] + [inst(223, 0, P - 1), inst(225, 0, P + 3)]),
    plan(basic[:3] + [inst(205, 7, 0), inst(207, 0, P + 3, P + 3),
                      inst(209, 5, P + 2), inst(225, 0, P + 5)], True), # uniform as write address
    plan(basic, True), # unused extra uniform row
    plan(basic[:3] + [inst(226, 4, 0), inst(209, 5, P + 3), inst(225, 0, P + 4)]), # missing helper target
]
for candidate in bad:
    handle, status, _ = create(candidate)
    assert not handle and status == 1, (status, candidate)
print("RTSL private structured plan validation, predicate, fuel, readiness and uniform tests passed")

# Direct helper call (canonical IDs have gaps). Shared fuel is charged at
# caller call, child first PC, child ret, and resumed caller PC exactly.
H = 2
HP = 10
helper = (H, 300, 0, 1, [4], HP, 4, [
    inst(203, 4, 0),
    inst(206, 4, HP),
    inst(225, 0, HP + 1),
])
caller_code = basic[:3] + [inst(226, 4, H, P + 2), inst(209, 5, P + 3), inst(225, 0, P + 4)]
caller = (F, 302, L, 1, [6], P, 5, caller_code)
handle, status, layout = create(closure([helper, caller]))
assert handle and status == 0 and layout == [1, 4, 0], (status, layout)
try:
    expected = [(F, P), (F, P + 1), (F, P + 2), (F, P + 3),
                (H, HP), (H, HP + 1), (H, HP + 2), (F, P + 4), (F, P + 5)]
    for budget, (fid, pc) in enumerate(expected):
        assert run(handle, 0x3f800000, budget) == (4, [0x55aa55aa] * 4, [fid, pc, budget])
    assert run(handle, 0x80000000, 9) == (0, [0x80000000] * 4, [F, P + 5, 9])
finally:
    destroy(handle)

# Second invocation of the same helper must reset readiness, not return
# a stale slot from its first call that executed the skipped producer.
conditional_child = (H, 300, 0, 1, [4], HP, 4, [
    inst(203, 4, 0), inst(206, 4, HP), inst(201, 4, bits=0),
    inst(221, 1, HP + 1, HP + 2), inst(224, 0, HP + 3, HP + 6),
    inst(201, 4, bits=0x3f800000), inst(225, 0, HP + 5),
])
repeat_code = basic[:3] + [
    inst(226, 4, H, P + 2), inst(201, 4, bits=0xbf800000),
    inst(226, 4, H, P + 4), inst(209, 5, P + 5), inst(225, 0, P + 6),
]
repeat_caller = (F, 302, L, 1, [6], P, 5, repeat_code)
handle, status, _ = create(closure([conditional_child, repeat_caller]))
assert handle and status == 0
try:
    assert run(handle, 0x3f800000, 64) == (5, [0x55aa55aa] * 4, [H, HP + 6, 19])
finally:
    destroy(handle)

# A helper can access the same optional binding; report child, not caller.
uniform_child = (H, 300, 0, 0, [], HP, 4, [
    inst(205, 7, 0), inst(201, 4, bits=0x3f800000), inst(225, 0, HP + 1),
])
uniform_caller = (F, 302, L, 1, [6], P, 5, [
    inst(226, 4, H), inst(209, 5, P), inst(225, 0, P + 1),
])
handle, status, layout = create(closure([uniform_child, uniform_caller], True))
assert handle and status == 0 and layout == [1, 4, 16]
try:
    assert run(handle, 0, 1) == (4, [0x55aa55aa] * 4, [H, HP, 1])
    assert run(handle, 0, 64) == (6, [0x55aa55aa] * 4, [H, HP, 2])
    assert run(handle, 0, 6, [0] * 16) == (0, [0x3f800000] * 4, [F, P + 2, 6])
finally:
    destroy(handle)


def replace_code(frame, code):
    return (*frame[:7], code)


def chain(n, locals_per_helper=0):
    frames = []
    for fid in range(n - 1):
        pc = fid * 4
        code = [inst(201, 4, bits=0x3f800000)] if fid == 0 else [inst(226, 4, fid - 1)]
        code.append(inst(225, 0, pc))
        frames.append((fid, 300, fid * locals_per_helper, 0,
                       [7] * locals_per_helper, pc, 4, code))
    pc = (n - 1) * 4
    frames.append((n - 1, 302, (n - 1) * locals_per_helper, 1, [6], pc, 5, [
        inst(226, 4, n - 2), inst(209, 5, pc), inst(225, 0, pc + 1),
    ]))
    return frames


# Max direct depth is accepted, exact shared fuel includes every call/ret.
handle, status, _ = create(closure(chain(16)))
assert handle and status == 0
try:
    assert run(handle, 0, 33) == (0, [0x3f800000] * 4, [15, 62, 33])
finally:
    destroy(handle)

bad_helpers = [
    closure([helper, replace_code(caller, basic[:3] + [
        inst(226, 4, F, P + 2), inst(209, 5, P + 3), inst(225, 0, P + 4)])]),  # self
    closure([helper, replace_code(caller, basic[:3] + [
        inst(226, 4, H + 1, P + 2), inst(209, 5, P + 3), inst(225, 0, P + 4)])]),  # missing
    closure([helper, replace_code(caller, basic[:3] + [
        inst(226, 4, H, P + 2, P + 2), inst(209, 5, P + 3), inst(225, 0, P + 4)])]),  # excess arg
    closure([helper, replace_code(caller, basic[:3] + [
        inst(226, 4, H, P + 1), inst(209, 5, P + 3), inst(225, 0, P + 4)])]),  # address argument
    closure([helper, replace_code(caller, basic[:3] + [
        inst(226, 4, H, HP + 1), inst(209, 5, P + 3), inst(225, 0, P + 4)])]),  # cross-owner
    closure([helper, replace_code(caller, basic[:3] + [
        inst(226, 4, H), inst(209, 5, P + 3), inst(225, 0, P + 4)])]),  # missing arg
    closure([helper, replace_code(caller, basic[:4] + [
        inst(226, 4, H, P + 3), inst(209, 5, P + 4), inst(225, 0, P + 5)])]),  # wrong value type
    closure([helper, replace_code(caller, basic[:3] + [
        inst(226, 5, H, P + 2), inst(225, 0, P + 3)])]),  # wrong result type
    closure([(F, *helper[1:]), caller]),  # duplicate canonical function ID
    closure([(H, 301, *helper[2:]), caller]),  # stage is not helper
    closure([helper, (F, 302, 0, *caller[3:])]),  # overlapping locals
    closure([helper, (F, 302, L, 1, [6], HP + 1, 5, caller_code)]),  # overlapping PCs
    closure([helper, (F, 302, L, 1, [6], P, 5, basic)]),  # extra unreachable helper
    closure([replace_code(helper, [inst(226, 4, F), inst(225, 0, HP)]), caller]),  # later target
    closure(chain(17)),  # depth cap
    closure(chain(6, 220)),  # aggregate arena cap (individually bounded frames)
]
for candidate in bad_helpers:
    handle, status, _ = create(candidate)
    assert not handle and status == 1, (status, len(candidate))
print("RTSL private v2 helper DAG, shared fuel, frame reset, uniform and hostile closure tests passed")

# Integer inputs are raw words at the proof boundary. Signed literal -1
# stays exact and min/-1 must report i32 overflow, never execute unsafe i32
# division. The successful integer result is used only internally.
def integer_plan(code, field=2):
    return closure([(F, 302, L, 1, [6], P, 5, code)], field_types=[field])


signed_load = [
    inst(203, 6, L),
    inst(204, 2, P, 0),
    inst(206, 2, P + 1),
]
signed_division = signed_load + [
    inst(201, 2, bits=0xffffffff),
    inst(216, 2, P + 2, P + 3),
    inst(201, 4, bits=0x3f800000),
    inst(209, 5, P + 5),
    inst(225, 0, P + 6),
]
handle, status, layout = create(integer_plan(signed_division))
assert handle and status == 0 and layout == [1, 4, 0]
try:
    assert run(handle, 0x80000000, 64) == (7, [0x55aa55aa] * 4, [F, P + 4, 5])
    assert run(handle, 0x80000000, 4) == (4, [0x55aa55aa] * 4, [F, P + 4, 4])
    assert run(handle, 3, 64) == (0, [0x3f800000] * 4, [F, P + 7, 8])
finally:
    destroy(handle)

unsigned_load = [
    inst(203, 6, L),
    inst(204, 3, P, 0),
    inst(206, 3, P + 1),
]
unsigned_division = unsigned_load + [
    inst(202, 3),
    inst(216, 3, P + 2, P + 3),
    inst(201, 4, bits=0x3f800000),
    inst(209, 5, P + 5),
    inst(225, 0, P + 6),
]
handle, status, _ = create(integer_plan(unsigned_division, 3))
assert handle and status == 0
try:
    assert run(handle, 0xffffffff, 64) == (8, [0x55aa55aa] * 4, [F, P + 4, 5])
finally:
    destroy(handle)

# No unsigned literal extension, bool boundary, integer stage output,
# mixed signedness arithmetic, or integer dot through private plan.
integer_types = types + [[105, 2, 2, 0, 0], [105, 4, 2, 0, 0]]
mixed_types = [row.copy() for row in types]
mixed_types[6][4] = 2
mixed = [
    inst(203, 6, L), inst(204, 2, P, 0), inst(206, 2, P + 1),
    inst(204, 3, P, 1), inst(206, 3, P + 3), inst(213, 2, P + 2, P + 4),
    inst(201, 4, bits=0), inst(209, 5, P + 6), inst(225, 0, P + 7),
]
bad_integer = [
    integer_plan([
        inst(201, 3, bits=1), inst(201, 4, bits=0), inst(209, 5, P + 1),
        inst(225, 0, P + 2)], 3),
    integer_plan([
        inst(201, 4, bits=0), inst(209, 5, P), inst(225, 0, P + 1)], 1),
    closure([(F, 302, L, 1, [6], P, 9, signed_load + [
        inst(209, 9, P + 2), inst(225, 0, P + 3)])], type_rows=integer_types, field_types=[2]),
    closure([(F, 302, L, 1, [6], P, 5, mixed)], type_rows=mixed_types, field_types=[2, 3]),
    closure([(F, 302, L, 1, [6], P, 5, [
        inst(203, 6, L), inst(204, 8, P, 0), inst(206, 8, P + 1),
        inst(227, 4, P + 2, P + 2), inst(209, 5, P + 3), inst(225, 0, P + 4),
    ])], type_rows=integer_types, field_types=[8]),
]
for candidate in bad_integer:
    handle, status, _ = create(candidate)
    assert not handle and status == 1, (status, candidate)
print("RTSL private native integer guards, raw typed words and hostile boundary tests passed")
