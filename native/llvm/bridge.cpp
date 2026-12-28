// Private RTSL implementation bridge. Only the provider's generated straight-line
// LLVM module crosses this boundary; no process-symbol resolver is installed.
#include <llvm/AsmParser/Parser.h>
#include <llvm/ExecutionEngine/Orc/LLJIT.h>
#include <llvm/IR/Instructions.h>
#include <llvm/IR/Operator.h>
#include <llvm/IR/Verifier.h>
#include <llvm/Support/SourceMgr.h>
#include <llvm/Support/TargetSelect.h>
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
using Entry = void (*)(const uint32_t*, uint32_t*, const uint32_t*);
struct Program {
    std::unique_ptr<llvm::orc::LLJIT> jit;
    Entry entry;
    size_t input_words;
    size_t output_words;
    size_t uniform_words;
};
std::once_flag initialize_flag;
bool initialization_failed = false;
std::atomic<uint64_t> compiled_count{0};
std::atomic<uint64_t> destroyed_count{0};
constexpr size_t max_words = 64;
constexpr size_t max_module_bytes = 4 * 1024 * 1024;

// The bridge accepts only the provider's deliberately tiny, bounded memory
// grammar. This also catches lowering bugs before executing native code.
enum class Memory { invalid, input, output, uniform, storage };
struct Address { Memory memory; uint64_t index; };

Address address(const llvm::Value* value,
                const llvm::Function& function,
                size_t input_words,
                size_t output_words, size_t uniform_words) {
    const auto* gep = llvm::dyn_cast<llvm::GetElementPtrInst>(value);
    if (!gep || !gep->getSourceElementType()->isIntegerTy(32) || gep->getNumIndices() != 1 ||
        gep->getPointerAddressSpace() != 0 || gep->getNoWrapFlags() != llvm::GEPNoWrapFlags::none()) {
        return {Memory::invalid, 0};
    }
    const auto* index = llvm::dyn_cast<llvm::ConstantInt>(gep->idx_begin()->get());
    if (!index || index->isNegative() || index->getValue().getActiveBits() > 32) {
        return {Memory::invalid, 0};
    }
    uint64_t offset = index->getZExtValue();
    const auto* base = gep->getPointerOperand();
    if (base == function.getArg(0) && offset < input_words) { return {Memory::input, offset}; }
    if (base == function.getArg(2) && offset < uniform_words) { return {Memory::uniform, offset}; }
    if (base == function.getArg(1) && offset < output_words) { return {Memory::output, offset}; }
    const auto* storage = llvm::dyn_cast<llvm::AllocaInst>(base);
    if (storage && storage->getAllocatedType()->isIntegerTy(32)) {
        const auto* count = llvm::dyn_cast<llvm::ConstantInt>(storage->getArraySize());
        if (count && !count->isNegative() && count->getValue().getActiveBits() <= 32 &&
            count->getZExtValue() <= 4096 && offset < count->getZExtValue()) {
            return {Memory::storage, offset};
        }
    }
    return {Memory::invalid, 0};
}

bool valid_module(const llvm::Module& module, size_t input_words, size_t output_words, size_t uniform_words) {
    if (!module.global_empty() || !module.alias_empty() || !module.ifunc_empty() ||
        !module.getModuleInlineAsm().empty() || !module.named_metadata_empty() || module.size() != 1 || llvm::verifyModule(module, nullptr)) {
        return false;
    }
    const auto& function = *module.begin();
    if (function.getName() != "rtsl_entry" || function.isDeclaration() || function.isVarArg() ||
        function.arg_size() != 3 || !function.getReturnType()->isVoidTy() || function.size() != 1 ||
        function.getCallingConv() != llvm::CallingConv::C || !function.getAttributes().isEmpty() ||
        function.hasMetadata()) {
        return false;
    }
    for (const auto& arg : function.args()) {
        if (!arg.getType()->isPointerTy() || arg.getType()->getPointerAddressSpace() != 0) { return false; }
    }
    size_t allocas = 0;
    bool initialized[4096] = {};
    bool written[max_words] = {};
    for (const auto& instruction : function.front()) {
        if (instruction.hasMetadata()) { return false; }
        for (const auto& operand : instruction.operands()) {
            if (llvm::isa<llvm::UndefValue>(operand.get()) || llvm::isa<llvm::PoisonValue>(operand.get()) ||
                llvm::isa<llvm::ConstantExpr>(operand.get()) || llvm::isa<llvm::GlobalValue>(operand.get())) {
                return false;
            }
        }
        switch (instruction.getOpcode()) {
            case llvm::Instruction::Alloca: {
                auto& storage = llvm::cast<llvm::AllocaInst>(instruction);
                auto* count = llvm::dyn_cast<llvm::ConstantInt>(storage.getArraySize());
                if (++allocas != 1 || !storage.getAllocatedType()->isIntegerTy(32) || !count ||
                    storage.getAddressSpace() != 0 || storage.getAlign().value() != 4 ||
                    count->isNegative() || count->getValue().getActiveBits() > 32 || count->getZExtValue() > 4096) {
                    return false;
                }
                break;
            }
            case llvm::Instruction::Load: {
                auto& load = llvm::cast<llvm::LoadInst>(instruction);
                auto location = address(load.getPointerOperand(), function, input_words, output_words, uniform_words);
                if (!load.getType()->isIntegerTy(32) || load.isVolatile() || load.isAtomic() || load.getAlign().value() > 4 ||
                    location.memory == Memory::invalid || location.memory == Memory::output ||
                    (location.memory == Memory::storage && !initialized[location.index])) {
                    return false;
                }
                break;
            }
            case llvm::Instruction::Store: {
                auto& store = llvm::cast<llvm::StoreInst>(instruction);
                auto location = address(store.getPointerOperand(), function, input_words, output_words, uniform_words);
                if (!store.getValueOperand()->getType()->isIntegerTy(32) || store.isVolatile() || store.isAtomic() ||
                    store.getAlign().value() > 4 || location.memory == Memory::invalid || (location.memory == Memory::input || location.memory == Memory::uniform)) {
                    return false;
                }
                if (location.memory == Memory::storage) { initialized[location.index] = true; }
                else { written[location.index] = true; }
                break;
            }
            case llvm::Instruction::GetElementPtr:
                if (address(&instruction, function, input_words, output_words, uniform_words).memory == Memory::invalid) { return false; }
                break;
            case llvm::Instruction::BitCast: {
                const auto* from = instruction.getOperand(0)->getType();
                const auto* to = instruction.getType();
                if (!((from->isIntegerTy(32) && to->isFloatTy()) || (from->isFloatTy() && to->isIntegerTy(32)))) {
                    return false;
                }
                break;
            }
            case llvm::Instruction::FAdd:
            case llvm::Instruction::FSub:
            case llvm::Instruction::FMul:
            case llvm::Instruction::FDiv:
            case llvm::Instruction::FNeg:
                if (!instruction.getType()->isFloatTy()) { return false; }
                break;
            case llvm::Instruction::FCmp:
                if (!instruction.getOperand(0)->getType()->isFloatTy()) { return false; }
                break;
            case llvm::Instruction::ICmp: {
                const auto& comparison = llvm::cast<llvm::ICmpInst>(instruction);
                if (!comparison.getOperand(0)->getType()->isIntegerTy(32) || comparison.hasSameSign() ||
                    (comparison.getPredicate() != llvm::CmpInst::ICMP_EQ &&
                     comparison.getPredicate() != llvm::CmpInst::ICMP_NE)) { return false; }
                break;
            }
            case llvm::Instruction::ZExt:
                if (!instruction.getOperand(0)->getType()->isIntegerTy(1) ||
                    !instruction.getType()->isIntegerTy(32) ||
                    llvm::cast<llvm::ZExtInst>(instruction).hasNonNeg()) { return false; }
                break;
            case llvm::Instruction::Select:
                if (!instruction.getType()->isIntegerTy(32) ||
                    !instruction.getOperand(0)->getType()->isIntegerTy(1)) { return false; }
                break;
            case llvm::Instruction::Ret:
                break;
            default:
                return false;
        }
        if (const auto* op = llvm::dyn_cast<llvm::FPMathOperator>(&instruction)) {
            if (op->getFastMathFlags().any()) { return false; }
        }
    }
    for (size_t index = 0; index < output_words; ++index) {
        if (!written[index]) { return false; }
    }
    return allocas == 1;
}
}

// Internal statuses: 0 success, 1 invalid argument/module, 2 LLVM failure.
RTSL_EXPORT void* rtsl_llvm_compile(const char* text,
                                   size_t length,
                                   size_t input_words,
                                   size_t output_words,
                                   size_t uniform_words,
                                   int32_t* status) {
    if (!status) { return nullptr; }
    *status = 1;
    if (!text || length == 0 || length > max_module_bytes || input_words == 0 ||
        input_words > max_words || output_words == 0 || output_words > max_words || uniform_words > 16) {
        return nullptr;
    }
    try {
        std::call_once(initialize_flag, [] {
            initialization_failed = llvm::InitializeNativeTarget() || llvm::InitializeNativeTargetAsmPrinter();
        });
        if (initialization_failed) { *status = 2; return nullptr; }
        auto context = std::make_unique<llvm::LLVMContext>();
        llvm::SMDiagnostic diagnostic;
        auto module = llvm::parseAssemblyString(llvm::StringRef(text, length), diagnostic, *context);
        if (!module || !valid_module(*module, input_words, output_words, uniform_words)) { return nullptr; }
        auto result = llvm::orc::LLJITBuilder().create();
        if (!result) { llvm::consumeError(result.takeError()); *status = 2; return nullptr; }
        auto jit = std::move(*result);
        module->setDataLayout(jit->getDataLayout());
        module->setTargetTriple(jit->getTargetTriple());
        if (auto error = jit->addIRModule(llvm::orc::ThreadSafeModule(std::move(module), std::move(context)))) {
            llvm::consumeError(std::move(error));
            *status = 2;
            return nullptr;
        }
        auto address = jit->lookup("rtsl_entry");
        if (!address) { llvm::consumeError(address.takeError()); *status = 2; return nullptr; }
        auto owner = std::make_unique<Program>();
        owner->jit = std::move(jit);
        owner->entry = address->toPtr<Entry>();
        owner->input_words = input_words;
        owner->output_words = output_words;
        owner->uniform_words = uniform_words;
        *status = 0;
        ++compiled_count;
        return owner.release();
    } catch (const std::exception&) {
        *status = 2;
        return nullptr;
    }
}

RTSL_EXPORT int rtsl_llvm_invoke(void* handle,
                                const uint32_t* input,
                                size_t input_words,
                                uint32_t* output,
                                size_t output_words,
                                const uint32_t* uniform,
                                size_t uniform_words) {
    auto* program = static_cast<Program*>(handle);
    if (!program || !input || !output || input_words != program->input_words ||
        output_words != program->output_words || uniform_words != program->uniform_words ||
        (uniform_words != 0 && !uniform)) { return 1; }
    program->entry(input, output, uniform);
    return 0;
}

RTSL_EXPORT void rtsl_llvm_destroy(void* handle) {
    if (handle) { ++destroyed_count; }
    delete static_cast<Program*>(handle);
}

RTSL_EXPORT uint64_t rtsl_llvm_test_compilations() { return compiled_count.load(); }
RTSL_EXPORT uint64_t rtsl_llvm_test_destructions() { return destroyed_count.load(); }
