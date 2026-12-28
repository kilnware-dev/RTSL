// Private RTSL implementation bridge. Only validated bounded word plans
// reach IRBuilder. No arbitrary LLVM text or process-symbol resolver.
#include "plan.hpp"
#include <llvm/ExecutionEngine/Orc/LLJIT.h>
#include <llvm/IR/Module.h>
#include <llvm/Support/TargetSelect.h>
#include <algorithm>
#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <exception>
#include <memory>
#include <mutex>

#if defined(_WIN32)
#define RTSL_EXPORT extern "C" __declspec(dllexport)
#else
#define RTSL_EXPORT extern "C" __attribute__((visibility("default")))
#endif

namespace {
using rtsl_native::Status;
using Entry = uint32_t (*)(const uint32_t*, uint32_t*, const uint32_t*, uint32_t, uint32_t, uint32_t*);
struct Program {
    std::unique_ptr<llvm::orc::LLJIT> jit;
    Entry entry;
    rtsl_native::Layout layout;
};
std::once_flag initialize_flag;
bool initialization_failed = false;
std::atomic<uint64_t> compiled_count{0};
std::atomic<uint64_t> destroyed_count{0};
constexpr uint32_t code(Status status) { return static_cast<uint32_t>(status); }
}

// metadata is exactly three caller-owned words: input/output/uniform counts.
RTSL_EXPORT void* rtsl_llvm_compile_plan(const uint32_t* words,
    size_t count,
    uint32_t* metadata,
    uint32_t* status) {
    if (!status || !metadata) { return nullptr; }
    *status = code(Status::invalid_argument);
    try {
        auto context = std::make_unique<llvm::LLVMContext>();
        rtsl_native::Layout layout;
        Status result;
        auto module = rtsl_native::build_plan(words, count, *context, layout, result);
        *status = code(result);
        if (!module) { return nullptr; }
        *status = code(Status::compilation_failure);
        std::call_once(initialize_flag, [] {
            initialization_failed = llvm::InitializeNativeTarget() || llvm::InitializeNativeTargetAsmPrinter();
        });
        if (initialization_failed) { return nullptr; }
        auto jit_result = llvm::orc::LLJITBuilder().setLinkProcessSymbolsByDefault(false).setPlatformSetUp(llvm::orc::setUpInactivePlatform).create();
        if (!jit_result) { llvm::logAllUnhandledErrors(jit_result.takeError(), llvm::errs(), "native JIT create: "); return nullptr; }
        auto jit = std::move(*jit_result);
        module->setDataLayout(jit->getDataLayout());
        module->setTargetTriple(jit->getTargetTriple());
        if (auto error = jit->addIRModule(llvm::orc::ThreadSafeModule(std::move(module), std::move(context)))) {
            llvm::logAllUnhandledErrors(std::move(error), llvm::errs(), "native JIT add: ");
            return nullptr;
        }
        auto address = jit->lookup("rtsl_entry");
        if (!address) { llvm::logAllUnhandledErrors(address.takeError(), llvm::errs(), "native JIT lookup: "); return nullptr; }
        auto owner = std::make_unique<Program>();
        owner->jit = std::move(jit);
        owner->entry = address->toPtr<Entry>();
        owner->layout = layout;
        metadata[0] = layout.inputs;
        metadata[1] = layout.outputs;
        metadata[2] = layout.uniforms;
        *status = code(Status::success);
        ++compiled_count;
        return owner.release();
    } catch (const std::exception&) {
        *status = code(Status::compilation_failure);
        return nullptr;
    }
}

// Report contains function ID, PC and consumed steps. A zero uniform count
// denotes absence; a read of absent uniform is a runtime failure, not a bad
// binding. Nonzero count must exactly match the selected plan.
RTSL_EXPORT uint32_t rtsl_llvm_invoke(void* handle,
    const uint32_t* input,
    size_t input_words,
    uint32_t* output,
    size_t output_words,
    const uint32_t* uniform,
    size_t uniform_words,
    uint32_t budget,
    uint32_t* report) {
    auto* program = static_cast<Program*>(handle);
    if (!program || !input || !output || !report || input_words != program->layout.inputs ||
        output_words != program->layout.outputs ||
        (uniform_words != 0 && (uniform_words != program->layout.uniforms || !uniform))) {
        return code(Status::invalid_argument);
    }
    std::array<uint32_t, 64> scratch{};
    // No caller output changes on any failed execution. Unbound uniform
    // passes a null pointer but the generated read is guarded by presence.
    const auto status = program->entry(input, scratch.data(), uniform, uniform_words != 0, budget, report);
    if (status == code(Status::success)) {
        std::copy_n(scratch.begin(), output_words, output);
    }
    return status;
}

RTSL_EXPORT void rtsl_llvm_destroy(void* handle) {
    if (handle) { ++destroyed_count; }
    delete static_cast<Program*>(handle);
}
RTSL_EXPORT uint64_t rtsl_llvm_test_compilations() { return compiled_count.load(); }
RTSL_EXPORT uint64_t rtsl_llvm_test_destructions() { return destroyed_count.load(); }

// Test-only probe: known process function must not be visible to this JIT.
RTSL_EXPORT uint32_t rtsl_llvm_test_process_isolated(void* handle) {
    auto* program = static_cast<Program*>(handle);
    if (!program) { return 0; }
    auto symbol = program->jit->lookup("puts");
    if (symbol) { return 0; }
    llvm::consumeError(symbol.takeError());
    return 1;
}
