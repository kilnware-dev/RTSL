"""Private bridge regression: generated grammar, bounds and symbol isolation."""
import ctypes
import pathlib
import sys

bridge = ctypes.CDLL(str(pathlib.Path(sys.argv[1]).resolve()))
compile_ = bridge.rtsl_llvm_compile
compile_.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_size_t,
                     ctypes.c_size_t, ctypes.c_size_t, ctypes.POINTER(ctypes.c_int32)]
compile_.restype = ctypes.c_void_p
invoke = bridge.rtsl_llvm_invoke
invoke.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_size_t,
                   ctypes.POINTER(ctypes.c_uint32), ctypes.c_size_t,
                   ctypes.POINTER(ctypes.c_uint32), ctypes.c_size_t]
invoke.restype = ctypes.c_int
destroy = bridge.rtsl_llvm_destroy
destroy.argtypes = [ctypes.c_void_p]
destroy.restype = None

body = b"""define void @rtsl_entry(ptr %input, ptr %output, ptr %uniform) {
entry:
  %storage = alloca i32, i64 4096, align 4
  %p = getelementptr i32, ptr %input, i64 0
  %v = load i32, ptr %p, align 4
  %q = getelementptr i32, ptr %output, i64 0
  store i32 %v, ptr %q, align 4
  ret void
}
"""


def create(text, uniforms=0):
    status = ctypes.c_int32(99)
    handle = compile_(text, len(text), 1, 1, uniforms, ctypes.byref(status))
    return handle, status.value


handle, status = create(body)
assert handle and status == 0
try:
    source = (ctypes.c_uint32 * 1)(0x80000000)
    target = (ctypes.c_uint32 * 1)(0)
    assert invoke(handle, source, 1, target, 1, None, 0) == 0 and target[0] == source[0]
    assert invoke(handle, source, 0, target, 1, None, 0) != 0
finally:
    destroy(handle)

bad = [
    b"declare void @exposed()\n" + body,
    body.replace(b"%input, i64 0", b"%input, i64 1"),
    body.replace(b"%input, i64 0", b"%input, i64 -1"),
    body.replace(b"%output, i64 0", b"%input, i64 0"),
    body.replace(b"%input, i64 0", b"%storage, i64 0"),
    body.replace(b"i64 4096", b"i64 4097"),
    body.replace(b"store i32 %v", b"store i32 undef"),
    body.replace(b"store i32 %v", b"store i32 ptrtoint (ptr @rtsl_entry to i32)"),
    body.replace(b"store i32 %v, ptr %q, align 4\n", b""),
    body.replace(b"store i32 %v, ptr %q", b"store i32 %v, ptr %output"),
    body.replace(b"store i32 %v, ptr %q, align 4", b"store volatile i32 %v, ptr %q, align 4"),
    body.replace(b"  store i32 %v, ptr %q, align 4", b"  %f = bitcast i32 %v to float\n  %g = fadd fast float %f, %f\n  %x = bitcast float %g to i32\n  store i32 %x, ptr %q, align 4"),
]
for text in bad:
    handle, status = create(text)
    assert not handle and status == 1, (status, text)
print("RTSL private native bridge validation passed")

uniform_body = body.replace(b"%input, i64 0", b"%uniform, i64 0")
handle, status = create(uniform_body, 1)
assert handle and status == 0
try:
    uniform = (ctypes.c_uint32 * 1)(0x3f800000)
    assert invoke(handle, source, 1, target, 1, uniform, 1) == 0 and target[0] == uniform[0]
    assert invoke(handle, source, 1, target, 1, None, 1) != 0
    assert invoke(handle, source, 1, target, 1, uniform, 0) != 0
finally:
    destroy(handle)
for text, count in [
    (uniform_body, 0),
    (uniform_body.replace(b"%uniform, i64 0", b"%uniform, i64 1"), 1),
    (uniform_body.replace(b"%uniform, i64 0", b"%uniform, i64 -1"), 1),
    (body.replace(b"%output, i64 0", b"%uniform, i64 0"), 1),
    (uniform_body, 17),
]:
    handle, status = create(text, count)
    assert not handle and status == 1, (status, text)
print("RTSL private native uniform bounds passed")

# A predicate produces a canonical i1->i32 word. Check all six IEEE
# predicates on equal, ordered and unordered operands. This is intentionally
# a private bridge unit test: shader result ABI only exposes float words.
import struct

def f32(bits):
    return struct.unpack("<f", struct.pack("<I", bits))[0]

for predicate, relation in [
    ("oeq", lambda a, b: a == b),
    ("une", lambda a, b: a != b),
    ("olt", lambda a, b: a < b),
    ("ole", lambda a, b: a <= b),
    ("ogt", lambda a, b: a > b),
    ("oge", lambda a, b: a >= b),
]:
    candidate = body.replace(
        b"  store i32 %v, ptr %q, align 4",
        (f"  %f = bitcast i32 %v to float\n"
         f"  %predicate = fcmp {predicate} float %f, 0.000000e+00\n"
         "  %word = zext i1 %predicate to i32\n"
         "  store i32 %word, ptr %q, align 4").encode())
    handle, status = create(candidate)
    assert handle and status == 0
    try:
        for x in (0, 0x80000000, 0x3f800000, 0xbf800000, 0x7fc12345, 0x7f800000):
            source[0] = x
            assert invoke(handle, source, 1, target, 1, None, 0) == 0
            assert target[0] == int(relation(f32(x), 0.0))
    finally:
        destroy(handle)

for text in [
    body.replace(b"load i32, ptr %p, align 4", b"load i32, ptr %p, align 4, !range !0")
        + b"\n!0 = !{i32 0, i32 1}\n",
    body.replace(b"getelementptr i32", b"getelementptr inbounds i32"),
    body.replace(b"i64 4096, align 4", b"i64 4096, align 1"),
]:
    handle, status = create(text)
    assert not handle and status == 1, (status, text)
print("RTSL private native comparison and stricter grammar checks passed")
