"""Same actual voxel terrain stage, native compile-once vs reference stepping."""
import pathlib
import re
import statistics
import subprocess
import sys

native, reference, artifact = [str(pathlib.Path(path).resolve()) for path in sys.argv[1:]]
results = []
for executable in (native, reference):
    samples = []
    for _ in range(3):
        stdout = subprocess.check_output([executable, artifact], text=True)
        words = stdout.splitlines()
        assert len(words) == 5 and all(re.fullmatch(r"[0-9a-f]{8}", word) for word in words)
        digest, prep_hi, prep_lo, warm_hi, warm_lo = [int(word, 16) for word in words]
        prep = (prep_hi << 32) | prep_lo
        warm = (warm_hi << 32) | warm_lo
        assert prep > 0 and warm > 0
        samples.append((digest, prep, warm))
    assert len({sample[0] for sample in samples}) == 1
    results.append(samples)
    print(f"{pathlib.Path(executable).name}: preparation median "
          f"{statistics.median(s[1] for s in samples) / 1e6:.3f}ms; 4096 invocations median "
          f"{statistics.median(s[2] for s in samples) / 1e6:.3f}ms; digest {samples[0][0]:08x}")
assert results[0][0][0] == results[1][0][0]
