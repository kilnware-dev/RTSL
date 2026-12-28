"""Private bridge regression: generated grammar, bounds and symbol isolation."""
import ctypes
import pathlib
import sys

bridge = ctypes.CDLL(str(pathlib.Path(sys.argv[1]).resolve()))
compile_ = bridge.rtsl_llvm_compile
compile_.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_size_t,
                     ctypes.c_size_t, ctypes.POINTER(ctypes.c_int32)]
compile_.restype = ctypes.c_void_p
invoke = bridge.rtsl_llvm_invoke
invoke.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_size_t,
                   ctypes.POINTER(ctypes.c_uint32), ctypes.c_size_t]
invoke.restype = ctypes.c_int
destroy = bridge.rtsl_llvm_destroy
destroy.argtypes = [ctypes.c_void_p]
destroy.restype = None

body = b"""define void @rtsl_entry(ptr %input, ptr %output) {
entry:
  %storage = alloca i32, i64 4096, align 4
  %p = getelementptr i32, ptr %input, i64 0
  %v = load i32, ptr %p, align 4
  %q = getelementptr i32, ptr %output, i64 0
  store i32 %v, ptr %q, align 4
  ret void
}
"""


def create(text):
    status = ctypes.c_int32(99)
    handle = compile_(text, len(text), 1, 1, ctypes.byref(status))
    return handle, status.value


handle, status = create(body)
assert handle and status == 0
try:
    source = (ctypes.c_uint32 * 1)(0x80000000)
    target = (ctypes.c_uint32 * 1)(0)
    assert invoke(handle, source, 1, target, 1) == 0 and target[0] == source[0]
    assert invoke(handle, source, 0, target, 1) != 0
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
