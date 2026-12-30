# Testing RTSLC

Run `crucible` from the RTSL root, select the `debug` profile and the platform
appropriate for your machine, and use:

- `check rtslc`: static validation only.
- `test rtslc`: build if necessary and execute the tests in the RTSLC target.
- `run rtslc`: launch the already-built program as usual.

For automation, use `crucible --batch test cinnabar.yaml rtslc`. The release
profile omits the test sources and their test module dependency.

Tests use `import <test>` and `assert_failure`. The quoted attribute and
record constructor harnesses each parse and lower their actual shader once.
Tests inspect the resulting IR through const harness references; each
negative-input test instead owns and mutates its own local compiler state.

The CLI, debug-map, LSP and native bridge/reference parity Python checks
remain process-level integration checks. They deliberately exercise external
artifact files, standard I/O or independently built reference/native tools;
see `docs/ir/native-proof.txt` for the LLVM bridge prerequisites. They are
not required to run the ordinary embedded RTSLC tests.
