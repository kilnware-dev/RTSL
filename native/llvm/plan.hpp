#pragma once
#include <cstddef>
#include <cstdint>
#include <memory>

namespace llvm { class LLVMContext; class Module; }

namespace rtsl_native {
struct Layout {
    uint32_t inputs{};
    uint32_t outputs{};
    uint32_t uniforms{};
};
enum class Status : uint32_t {
    success,
    invalid_argument,
    compilation_failure,
    unsupported,
    budget_exhausted,
    unavailable_value,
    unavailable_uniform,
    signed_overflow,
    integer_divide_by_zero
};
// build_plan independently validates all transient plan rows before codegen.
std::unique_ptr<llvm::Module> build_plan(const uint32_t* words, size_t count,
    llvm::LLVMContext& context, Layout& layout, Status& status);
}
