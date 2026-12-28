#include "plan.hpp"
#include <llvm/IR/IRBuilder.h>
#include <llvm/IR/Module.h>
#include <llvm/IR/Operator.h>
#include <llvm/IR/Verifier.h>
#include <algorithm>
#include <array>
#include <limits>
#include <string>
#include <vector>

namespace rtsl_native {
namespace {
constexpr uint32_t none = UINT32_MAX;
constexpr uint32_t word_limit = 4096;
constexpr uint32_t boundary_limit = 64;
constexpr uint32_t arena_limit = 16384;
constexpr uint32_t depth_limit = 16;
enum Type : uint32_t {
    t_void = 100, t_bool = 101, t_i32 = 102, t_u32 = 103, t_f32 = 104,
    t_vector = 105, t_matrix = 106, t_record = 107
};
enum Op : uint32_t {
    literal = 201, zero = 202, local_address = 203, member_address = 204, uniform_value = 205,
    load = 206, store = 207, extract = 208, construct = 209, negate = 211, logical_not = 212,
    add = 213, subtract = 214, multiply = 215, divide = 216, equal = 217, not_equal = 218,
    less = 219, less_equal = 220, greater = 221, greater_equal = 222, branch = 223,
    branch_false = 224, ret = 225, call = 226, dot = 227, maximum = 228
};
struct TypeRow {
    uint32_t kind, width, element, first, fields;
    uint32_t words{};
    bool float_boundary{};
    bool input_boundary{};
    bool supported{};
};
struct Slot {
    uint32_t type{}, offset{}, words{};
    bool address{};
    bool value{};
};
struct Inst {
    uint32_t op, type, a, b, c, d, literal_word;
};
struct Frame {
    std::vector<Slot> locals, slots;
    std::vector<Inst> instructions;
    std::vector<size_t> calls;
    uint32_t function{}, stage{}, first_local{}, parameters{}, first_pc{}, result{};
    uint32_t storage{}, parameter_words{}, base{}, ready_base{}, result_base{}, depth{};
    bool earlier(uint32_t id, size_t pc, bool address) const {
        return id >= first_pc && id - first_pc < pc &&
            slots[id - first_pc].value && slots[id - first_pc].address == address;
    }
    const Slot& at(uint32_t id) const { return slots[id - first_pc]; }
    bool target(uint32_t id) const { return id >= first_pc && id - first_pc < instructions.size(); }
};
struct Plan {
    std::vector<TypeRow> types;
    std::vector<uint32_t> fields;
    std::vector<Frame> frames;
    uint32_t entry{}, uniform_type{none}, arena_words{};
    Layout layout{};
    size_t find(uint32_t id) const {
        auto it = std::lower_bound(frames.begin(), frames.end(), id,
            [](const Frame& frame, uint32_t target) { return frame.function < target; });
        if (it == frames.end() || it->function != id) { return frames.size(); }
        return size_t(it - frames.begin());
    }

    bool type_id(uint32_t type) const { return type < types.size(); }
    bool supported(uint32_t type) const { return type_id(type) && types[type].supported; }
    bool scalar(uint32_t type) const {
        return type_id(type) && types[type].kind >= t_bool && types[type].kind <= t_f32;
    }
    bool floats(uint32_t type) const {
        return type_id(type) && (types[type].kind == t_f32 ||
            (types[type].kind == t_vector && types[types[type].element].kind == t_f32));
    }
    uint32_t numeric_kind(uint32_t type) const {
        if (!type_id(type)) { return t_void; }
        const auto& t = types[type];
        return t.kind == t_vector ? types[t.element].kind : t.kind;
    }
    bool numeric(uint32_t type) const {
        auto kind = numeric_kind(type);
        return (kind == t_f32 || kind == t_i32 || kind == t_u32) &&
            (scalar(type) || types[type].kind == t_vector);
    }
    bool reserve(Frame& f, uint32_t type, Slot& slot) {
        if (!supported(type) || types[type].words == 0 || types[type].words > word_limit - f.storage) { return false; }
        slot = {type, f.storage, types[type].words, false, true};
        f.storage += slot.words;
        return true;
    }
    bool within(uint32_t first, uint32_t count, size_t total) const {
        return first <= total && count <= total - first;
    }
    bool member(uint32_t type, uint32_t member_index, uint32_t& result_type, uint32_t& offset) const {
        const auto& base = types[type];
        offset = 0;
        if (base.kind == t_vector && member_index < base.width) {
            result_type = base.element;
            offset = member_index;
            return true;
        }
        if (base.kind != t_record || member_index >= base.fields) { return false; }
        result_type = fields[base.first + member_index];
        for (uint32_t i = 0; i < member_index; ++i) { offset += types[fields[base.first + i]].words; }
        return true;
    }
    // Reject malformed counts and exact total sizes before allocating any table.
    bool read(const uint32_t* words, size_t count) {
        if (!words || count < 10 || count > 262144 || words[0] != 2 || words[1] != count ||
            words[2] >= 1024 || words[3] < 5 || words[3] > 1024 || words[4] > 4096 ||
            words[5] == 0 || words[5] > 64 || words[6] == 0 || words[6] > 4096 || words[7] > 1 ||
            words[8] == 0 || words[8] > 4096 || words[9] != 0) { return false; }
        const size_t total = 10 + size_t(words[3]) * 5 + words[4] + size_t(words[5]) * 8 + words[6] + words[7] + size_t(words[8]) * 7;
        if (total != count) { return false; }
        entry = words[2];
        size_t cursor = 10;
        types.resize(words[3]);
        fields.resize(words[4]);
        for (auto& type : types) {
            type = {words[cursor], words[cursor + 1], words[cursor + 2], words[cursor + 3], words[cursor + 4]};
            cursor += 5;
        }
        for (auto& field : fields) { field = words[cursor++]; }
        // All canonical type and field rows validated, even if not selected.
        for (size_t i = 0; i < types.size(); ++i) {
            auto& t = types[i];
            if (i < 5) {
                if (t.kind != t_void + i || t.width != 0 || t.element != none || t.fields != 0) { return false; }
                t.words = i == 0 ? 0 : 1;
                t.supported = t.kind != t_void;
                t.float_boundary = t.kind == t_f32;
                t.input_boundary = t.kind == t_f32 || t.kind == t_i32 || t.kind == t_u32;
            } else if (t.kind == t_vector || t.kind == t_matrix) {
                if (!scalar(t.element) || t.fields != 0 || t.width < 2 || t.width > 4) { return false; }
                if (t.kind == t_matrix && (types[t.element].kind != t_f32 || t.width != 4)) { return false; }
                t.words = t.kind == t_matrix ? 16 : t.width;
                uint32_t element_kind = types[t.element].kind;
                t.supported = element_kind == t_f32 || element_kind == t_i32 || element_kind == t_u32;
                t.float_boundary = t.kind == t_vector && element_kind == t_f32;
                t.input_boundary = t.kind == t_vector && t.supported;
            } else if (t.kind == t_record) {
                if (t.element != none || t.width != 0 || !within(t.first, t.fields, fields.size())) { return false; }
            } else { return false; }
        }
        for (auto field : fields) {
            if (!type_id(field) || types[field].kind == t_void || types[field].kind == t_record) { return false; }
        }
        for (auto& t : types) {
            if (t.kind != t_record) { continue; }
            t.supported = true;
            t.float_boundary = true;
            t.input_boundary = true;
            for (uint32_t i = 0; i < t.fields; ++i) {
                const auto& field = types[fields[t.first + i]];
                if (field.words > boundary_limit - t.words) { return false; }
                t.words += field.words;
                t.supported &= field.supported;
                t.float_boundary &= field.float_boundary;
                t.input_boundary &= field.input_boundary;
            }
        }
        frames.resize(words[5]);
        uint32_t local_total = 0, instruction_total = 0;
        uint32_t previous_id = 0, previous_local_end = 0, previous_pc_end = 0;
        for (size_t index = 0; index < frames.size(); ++index) {
            auto& f = frames[index];
            f.function = words[cursor++];
            f.stage = words[cursor++];
            f.first_local = words[cursor++];
            f.parameters = words[cursor++];
            uint32_t local_count = words[cursor++];
            f.first_pc = words[cursor++];
            uint32_t instruction_count = words[cursor++];
            f.result = words[cursor++];
            bool selected = index + 1 == frames.size();
            if ((index != 0 && f.function <= previous_id) || f.function >= 1024 ||
                (selected ? (f.function != entry || (f.stage != 301 && f.stage != 302) || f.parameters != 1)
                          : (f.stage != 300 || f.parameters > 3)) ||
                local_count < f.parameters || local_count > 1024 || local_count > words[6] - local_total ||
                instruction_count == 0 || instruction_count > 1024 || instruction_count > words[8] - instruction_total ||
                f.first_local < previous_local_end || f.first_pc < previous_pc_end ||
                f.first_local > INT32_MAX - local_count || f.first_pc > INT32_MAX - instruction_count ||
                !supported(f.result) || types[f.result].words == 0) { return false; }
            previous_id = f.function;
            previous_local_end = f.first_local + local_count;
            previous_pc_end = f.first_pc + instruction_count;
            local_total += local_count;
            instruction_total += instruction_count;
            f.locals.resize(local_count);
            f.instructions.resize(instruction_count);
            f.slots.resize(instruction_count);
        }
        if (local_total != words[6] || instruction_total != words[8]) { return false; }
        for (auto& f : frames) {
            for (size_t index = 0; index < f.locals.size(); ++index) {
                if (!reserve(f, words[cursor++], f.locals[index])) { return false; }
                if (index < f.parameters) { f.parameter_words += f.locals[index].words; }
            }
        }
        const auto& stage = frames.back();
        if (types[stage.locals.front().type].kind != t_record || !types[stage.locals.front().type].input_boundary ||
            !types[stage.result].float_boundary) { return false; }
        if ((stage.stage == 301 && types[stage.result].kind != t_record) ||
            (stage.stage == 302 && (types[stage.result].kind != t_vector || types[stage.result].width != 4))) { return false; }
        layout.inputs = stage.locals.front().words;
        layout.outputs = types[stage.result].words;
        if (words[7] != 0) {
            uniform_type = words[cursor++];
            if (!type_id(uniform_type) || types[uniform_type].kind != t_matrix) { return false; }
            layout.uniforms = 16;
        }
        for (auto& f : frames) {
            for (auto& i : f.instructions) {
                i = {words[cursor], words[cursor + 1], words[cursor + 2], words[cursor + 3],
                    words[cursor + 4], words[cursor + 5], words[cursor + 6]};
                cursor += 7;
            }
        }
        bool uniform_read = false;
        for (auto& f : frames) {
            if (!validate(f, uniform_read)) { return false; }
            uint32_t size = f.storage + static_cast<uint32_t>(f.instructions.size()) + types[f.result].words;
            if (size > arena_limit - arena_words) { return false; }
            f.base = arena_words;
            f.ready_base = f.base + f.storage;
            f.result_base = f.ready_base + static_cast<uint32_t>(f.instructions.size());
            arena_words += size;
            f.depth = 1;
            for (auto child : f.calls) { f.depth = std::max(f.depth, frames[child].depth + 1); }
            if (f.depth > depth_limit) { return false; }
        }
        // Every included helper must belong to the exact syntactic closure.
        std::vector<bool> reached(frames.size());
        reached.back() = true;
        for (size_t i = frames.size(); i-- > 0;) {
            if (!reached[i]) { return false; }
            for (auto child : frames[i].calls) { reached[child] = true; }
        }
        return uniform_read == (layout.uniforms != 0);
    }

    bool validate(Frame& f, bool& uniform_read) {
        auto& instructions = f.instructions;
        auto& slots = f.slots;
        auto& locals = f.locals;
        uint32_t first_local = f.first_local;
        uint32_t result = f.result;
        auto earlier = [&](uint32_t id, size_t pc, bool address) { return f.earlier(id, pc, address); };
        auto at = [&](uint32_t id) -> const Slot& { return f.at(id); };
        auto target = [&](uint32_t id) { return f.target(id); };
        if (instructions.back().op != ret) { return false; }
        for (size_t pc = 0; pc < instructions.size(); ++pc) {
            const auto& i = instructions[pc];
            auto& out = slots[pc];
            if (!type_id(i.type) || (i.op != literal && i.literal_word != 0)) { return false; }
            const auto& t = types[i.type];
            const bool a_value = earlier(i.a, pc, false), b_value = earlier(i.b, pc, false);
            const bool a_address = earlier(i.a, pc, true);
            auto no_tail = [&] { return i.c == none && i.d == none; };
            auto one = [&] { return i.b == none && no_tail(); };
            auto no_args = [&] { return i.a == none && one(); };
            switch (i.op) {
                case local_address:
                    if (!one() || i.a < first_local || i.a - first_local >= locals.size() ||
                        locals[i.a - first_local].type != i.type) { return false; }
                    out = locals[i.a - first_local];
                    out.address = true;
                    continue;
                case member_address: {
                    uint32_t type, offset;
                    if (!no_tail() || !a_address || !member(at(i.a).type, i.b, type, offset) ||
                        type != i.type || !supported(type)) { return false; }
                    out = {type, at(i.a).offset + offset, types[type].words, true, true};
                    continue;
                }
                case store:
                    if (!no_tail() || !a_address || !b_value || at(i.a).type != at(i.b).type || t.kind != t_void) { return false; }
                    continue;
                case branch:
                    if (!one() || t.kind != t_void || !target(i.a)) { return false; }
                    continue;
                case branch_false:
                    if (!no_tail() || t.kind != t_void || !a_value || types[at(i.a).type].kind != t_bool ||
                        !target(i.b) || pc + 1 >= instructions.size()) { return false; }
                    continue;
                case ret:
                    if (!one() || t.kind != t_void || !a_value || at(i.a).type != result) { return false; }
                    continue;
                default: break;
            }
            if (!reserve(f, i.type, out)) { return false; }
            switch (i.op) {
                case call: {
                    size_t child = find(i.a);
                    if (child >= frames.size() || i.a >= f.function || frames[child].stage != 300 ||
                        frames[child].result != i.type) { return false; }
                    const auto& target_frame = frames[child];
                    std::array<uint32_t, 3> arguments{i.b, i.c, i.d};
                    for (size_t index = 0; index < arguments.size(); ++index) {
                        if (index < target_frame.parameters) {
                            if (!earlier(arguments[index], pc, false) ||
                                at(arguments[index]).type != target_frame.locals[index].type) { return false; }
                        } else if (arguments[index] != none) { return false; }
                    }
                    f.calls.push_back(child);
                    break;
                }
                case literal:
                    if (!no_args() || !((t.kind == t_bool && i.literal_word <= 1) || t.kind == t_i32 ||
                        (t.kind == t_f32 && (i.literal_word & 0x7f800000) != 0x7f800000))) { return false; }
                    break;
                case zero:
                    if (!no_args()) { return false; }
                    break;
                case uniform_value:
                    if (!one() || i.a != 0 || i.type != uniform_type) { return false; }
                    uniform_read = true;
                    break;
                case load:
                    if (!one() || !a_address || at(i.a).type != i.type) { return false; }
                    break;
                case extract: {
                    uint32_t found, offset;
                    if (!no_tail() || !a_value || !member(at(i.a).type, i.b, found, offset) || found != i.type) { return false; }
                    break;
                }
                case construct: {
                    if (t.kind != t_vector || !numeric(i.type)) { return false; }
                    uint32_t filled = 0;
                    bool ended = false;
                    for (auto id : {i.a, i.b, i.c, i.d}) {
                        if (id == none) { ended = true; continue; }
                        if (ended || !earlier(id, pc, false)) { return false; }
                        const auto& s = types[at(id).type];
                        if (at(id).type != t.element && (s.kind != t_vector || s.element != t.element)) { return false; }
                        filled += s.words;
                    }
                    if (filled != t.words && !(filled == 1 && i.b == none)) { return false; }
                    break;
                }
                case negate:
                    if (!one() || !a_value || !numeric(i.type) || at(i.a).type != i.type) { return false; }
                    break;
                case logical_not:
                    if (!one() || !a_value || t.kind != t_bool || at(i.a).type != i.type) { return false; }
                    break;
                case equal: case not_equal: case less: case less_equal: case greater: case greater_equal:
                    if (!no_tail() || !a_value || !b_value || t.kind != t_bool || at(i.a).type != at(i.b).type ||
                        !(types[at(i.a).type].kind == t_f32 || types[at(i.a).type].kind == t_i32 ||
                        types[at(i.a).type].kind == t_u32 ||
                        (types[at(i.a).type].kind == t_bool && (i.op == equal || i.op == not_equal)))) { return false; }
                    break;
                case dot:
                    if (!no_tail() || !a_value || !b_value || t.kind != t_f32 || at(i.a).type != at(i.b).type ||
                        types[at(i.a).type].kind != t_vector || !floats(at(i.a).type)) { return false; }
                    break;
                case add: case subtract: case multiply: case divide: case maximum: {
                    if (!no_tail() || !a_value || !b_value || !numeric(i.type)) { return false; }
                    const auto& a = types[at(i.a).type];
                    const auto& b = types[at(i.b).type];
                    if (i.op == multiply && a.kind == t_matrix && b.kind == t_vector &&
                        b.width == 4 && b.element == a.element && at(i.b).type == i.type) { break; }
                    if (at(i.a).type == i.type && at(i.b).type == i.type) { break; }
                    if (t.kind == t_vector && at(i.b).type == i.type && at(i.a).type == t.element && i.op == multiply) { break; }
                    if (t.kind == t_vector && at(i.a).type == i.type && at(i.b).type == t.element &&
                        (i.op == multiply || i.op == divide)) { break; }
                    return false;
                }
                default: return false;
            }
        }
        return true;
    }
};

// All indices are derived from independently validated plan rows. No caller
// pointers, dynamic GEPs, host symbols or arbitrary LLVM IR are accepted.
class Generator {
    const Plan& p;
    const Frame& f;
    const std::vector<llvm::Function*>& functions;
    llvm::LLVMContext& c;
    llvm::IRBuilder<> b;
    llvm::Function* fn{};
    llvm::Value *arena{}, *uniform{}, *present{}, *budget{}, *report{}, *fuel{}, *memory{}, *ready{};
    std::vector<llvm::BasicBlock*> pcs;
    llvm::ConstantInt* word(uint32_t v) { return b.getInt32(v); }
    llvm::Value* address(llvm::Value* base, uint32_t offset) { return b.CreateGEP(b.getInt32Ty(), base, word(offset)); }
    llvm::Value* get(llvm::Value* base, uint32_t offset) { return b.CreateLoad(b.getInt32Ty(), address(base, offset)); }
    void put(llvm::Value* base, uint32_t offset, llvm::Value* v) { b.CreateStore(v, address(base, offset)); }
    llvm::Value* bits(uint32_t offset) { return get(memory, offset); }
    void bits(uint32_t offset, llvm::Value* value) { put(memory, offset, value); }
    llvm::Value* f32(uint32_t offset) { return b.CreateBitCast(bits(offset), b.getFloatTy()); }
    void f32(uint32_t offset, llvm::Value* value) { bits(offset, b.CreateBitCast(value, b.getInt32Ty())); }
    void copy(llvm::Value* from, uint32_t source, llvm::Value* to, uint32_t dest, uint32_t count) {
        for (uint32_t j = 0; j < count; ++j) { put(to, dest + j, get(from, source + j)); }
    }
    void finish(Status status, uint32_t pc) {
        if (status != Status::success || f.stage != 300) {
            put(report, 0, word(f.function));
            put(report, 1, word(f.first_pc + pc));
            put(report, 2, b.CreateSub(budget, b.CreateLoad(b.getInt32Ty(), fuel)));
        }
        b.CreateRet(word(static_cast<uint32_t>(status)));
    }
    // A guard creates a unique failure path. Only its success block continues.
    void guard(llvm::Value* ok, Status status, uint32_t pc) {
        auto* pass = llvm::BasicBlock::Create(c, "ok", fn);
        auto* fail = llvm::BasicBlock::Create(c, "fail", fn);
        b.CreateCondBr(ok, pass, fail);
        b.SetInsertPoint(fail);
        finish(status, pc);
        b.SetInsertPoint(pass);
    }
    void require(uint32_t id, uint32_t pc) {
        guard(b.CreateICmpNE(get(ready, id - f.first_pc), word(0)), Status::unavailable_value, pc);
    }
    llvm::Value* compare(uint32_t op, const Slot& a, const Slot& d) {
        if (p.types[a.type].kind == t_bool) {
            return op == equal ? b.CreateICmpEQ(bits(a.offset), bits(d.offset)) : b.CreateICmpNE(bits(a.offset), bits(d.offset));
        }
        uint32_t kind = p.types[a.type].kind;
        if (kind == t_i32 || kind == t_u32) {
            auto* left = bits(a.offset);
            auto* right = bits(d.offset);
            bool sign = kind == t_i32;
            switch (op) {
                case equal: return b.CreateICmpEQ(left, right);
                case not_equal: return b.CreateICmpNE(left, right);
                case less: return sign ? b.CreateICmpSLT(left, right) : b.CreateICmpULT(left, right);
                case less_equal: return sign ? b.CreateICmpSLE(left, right) : b.CreateICmpULE(left, right);
                case greater: return sign ? b.CreateICmpSGT(left, right) : b.CreateICmpUGT(left, right);
                default: return sign ? b.CreateICmpSGE(left, right) : b.CreateICmpUGE(left, right);
            }
        }
        auto* left = f32(a.offset);
        auto* right = f32(d.offset);
        switch (op) {
            case equal: return b.CreateFCmpOEQ(left, right);
            case not_equal: return b.CreateFCmpUNE(left, right);
            case less: return b.CreateFCmpOLT(left, right);
            case less_equal: return b.CreateFCmpOLE(left, right);
            case greater: return b.CreateFCmpOGT(left, right);
            default: return b.CreateFCmpOGE(left, right);
        }
    }
    llvm::Value* arithmetic(uint32_t op, uint32_t a, uint32_t d) {
        auto* left = f32(a);
        if (op == negate) { return b.CreateFNeg(left); }
        auto* right = f32(d);
        switch (op) {
            case add: return b.CreateFAdd(left, right);
            case subtract: return b.CreateFSub(left, right);
            case multiply: return b.CreateFMul(left, right);
            default: return b.CreateFDiv(left, right);
        }
    }
    // Signed arithmetic is widened to i64 before every potentially
    // overflowing operation. The entire i32×i32 product fits in i64;
    // min/-1 is representable in i64 and fails the final i32 range check.
    // Unsigned arithmetic is exactly modulo 2^32, with no poison flags.
    llvm::Value* integer_arithmetic(uint32_t op, uint32_t kind, uint32_t a, uint32_t d, uint32_t pc) {
        auto* left = bits(a);
        llvm::Value* right = op == negate ? word(0) : bits(d);
        if (op == divide) {
            guard(b.CreateICmpNE(right, word(0)), Status::integer_divide_by_zero, pc);
        }
        if (op == maximum) {
            auto* condition = kind == t_i32 ? b.CreateICmpSLT(left, right) : b.CreateICmpULT(left, right);
            return b.CreateSelect(condition, right, left);
        }
        if (kind == t_u32) {
            switch (op) {
                case add: return b.CreateAdd(left, right);
                case subtract: return b.CreateSub(left, right);
                case multiply: return b.CreateMul(left, right);
                case negate: return b.CreateSub(word(0), left);
                default: return b.CreateUDiv(left, right);
            }
        }
        auto* x = b.CreateSExt(left, b.getInt64Ty());
        auto* y = b.CreateSExt(right, b.getInt64Ty());
        llvm::Value* result;
        switch (op) {
            case add: result = b.CreateAdd(x, y); break;
            case subtract: result = b.CreateSub(x, y); break;
            case multiply: result = b.CreateMul(x, y); break;
            case negate: result = b.CreateSub(b.getInt64(0), x); break;
            default: result = b.CreateSDiv(x, y); break;
        }
        auto* above_min = b.CreateICmpSGE(result, b.getInt64(static_cast<uint64_t>(INT32_MIN)));
        auto* below_max = b.CreateICmpSLE(result, b.getInt64(INT32_MAX));
        guard(b.CreateAnd(above_min, below_max), Status::signed_overflow, pc);
        return b.CreateTrunc(result, b.getInt32Ty());
    }

    void instruction(uint32_t pc) {
        b.SetInsertPoint(pcs[pc]);
        auto* remaining = b.CreateLoad(b.getInt32Ty(), fuel);
        guard(b.CreateICmpNE(remaining, word(0)), Status::budget_exhausted, pc);
        b.CreateStore(b.CreateSub(remaining, word(1)), fuel);
        const auto& i = f.instructions[pc];
        const auto& out = f.slots[pc];
        auto a = [&]() -> const Slot& { require(i.a, pc); return f.at(i.a); };
        auto d = [&]() -> const Slot& { require(i.b, pc); return f.at(i.b); };
        switch (i.op) {
            case literal: bits(out.offset, word(i.literal_word)); break;
            case zero:
                for (uint32_t j = 0; j < out.words; ++j) { bits(out.offset + j, word(0)); }
                break;
            case local_address: break;
            case member_address: (void)a(); break;
            case uniform_value:
                guard(b.CreateICmpNE(present, word(0)), Status::unavailable_uniform, pc);
                copy(uniform, 0, memory, out.offset, out.words);
                break;
            case load: {
                const auto& source = a();
                copy(memory, source.offset, memory, out.offset, out.words);
                break;
            }
            case store: {
                const auto& dest = a();
                const auto& source = d();
                copy(memory, source.offset, memory, dest.offset, source.words);
                break;
            }
            case extract: {
                const auto& source = a();
                uint32_t type, offset;
                p.member(source.type, i.b, type, offset);
                copy(memory, source.offset + offset, memory, out.offset, out.words);
                break;
            }
            case construct: {
                uint32_t filled = 0;
                for (auto id : {i.a, i.b, i.c, i.d}) {
                    if (id == none) { break; }
                    require(id, pc);
                    const auto& source = f.at(id);
                    if (filled == 0 && source.words == 1 && i.b == none) {
                        for (uint32_t j = 0; j < out.words; ++j) { bits(out.offset + j, bits(source.offset)); }
                    } else {
                        copy(memory, source.offset, memory, out.offset + filled, source.words);
                    }
                    filled += source.words;
                }
                break;
            }
            case logical_not: {
                const auto& source = a();
                bits(out.offset, b.CreateZExt(b.CreateICmpEQ(bits(source.offset), word(0)), b.getInt32Ty()));
                break;
            }
            case equal: case not_equal: case less: case less_equal: case greater: case greater_equal: {
                const auto& left = a();
                const auto& right = d();
                bits(out.offset, b.CreateZExt(compare(i.op, left, right), b.getInt32Ty()));
                break;
            }
            case dot: {
                const auto& left = a();
                const auto& right = d();
                llvm::Value* sum = llvm::ConstantFP::get(b.getFloatTy(), 0.0);
                for (uint32_t j = 0; j < left.words; ++j) {
                    sum = b.CreateFAdd(sum, b.CreateFMul(f32(left.offset + j), f32(right.offset + j)));
                }
                f32(out.offset, sum);
                break;
            }
            case call: {
                size_t child = p.find(i.a);
                const auto& callee = p.frames[child];
                std::array<uint32_t, 3> arguments{i.b, i.c, i.d};
                // Validate every argument before touching any child's storage.
                for (uint32_t j = 0; j < callee.parameters; ++j) { require(arguments[j], pc); }
                for (uint32_t j = 0; j < callee.parameters; ++j) {
                    const auto& source = f.at(arguments[j]);
                    const auto& dest = callee.locals[j];
                    copy(memory, source.offset, arena, callee.base + dest.offset, source.words);
                }
                auto* status = b.CreateCall(functions[child], {arena, uniform, present, budget, fuel, report});
                auto* pass = llvm::BasicBlock::Create(c, "call_ok", fn);
                auto* fail = llvm::BasicBlock::Create(c, "call_fail", fn);
                b.CreateCondBr(b.CreateICmpEQ(status, word(0)), pass, fail);
                b.SetInsertPoint(fail);
                // The child already reported its original canonical failure.
                b.CreateRet(status);
                b.SetInsertPoint(pass);
                copy(arena, callee.result_base, memory, out.offset, out.words);
                break;
            }
            case branch: b.CreateBr(pcs[i.a - f.first_pc]); return;
            case branch_false: {
                const auto& cond = a();
                b.CreateCondBr(b.CreateICmpNE(bits(cond.offset), word(0)), pcs[pc + 1], pcs[i.b - f.first_pc]);
                return;
            }
            case ret: {
                const auto& result = a();
                copy(memory, result.offset, arena, f.result_base, result.words);
                finish(Status::success, pc);
                return;
            }
            case negate: {
                const auto& left = a();
                uint32_t kind = p.numeric_kind(i.type);
                for (uint32_t j = 0; j < out.words; ++j) {
                    if (kind == t_f32) { f32(out.offset + j, arithmetic(i.op, left.offset + j, 0)); }
                    else { bits(out.offset + j, integer_arithmetic(i.op, kind, left.offset + j, 0, pc)); }
                }
                break;
            }
            default: {
                const auto& left = a();
                const auto& right = d();
                if (i.op == multiply && p.types[left.type].kind == t_matrix) {
                    for (uint32_t row = 0; row < 4; ++row) {
                        llvm::Value* sum = llvm::ConstantFP::get(b.getFloatTy(), 0.0);
                        for (uint32_t column = 0; column < 4; ++column) {
                            sum = b.CreateFAdd(sum, b.CreateFMul(f32(left.offset + column * 4 + row), f32(right.offset + column)));
                        }
                        f32(out.offset + row, sum);
                    }
                } else {
                    for (uint32_t j = 0; j < out.words; ++j) {
                        uint32_t x = left.offset + (left.words == 1 ? 0 : j);
                        uint32_t y = right.offset + (right.words == 1 ? 0 : j);
                        uint32_t kind = p.numeric_kind(i.type);
                        if (kind != t_f32) {
                            bits(out.offset + j, integer_arithmetic(i.op, kind, x, y, pc));
                        } else if (i.op == maximum) {
                            bits(out.offset + j, b.CreateSelect(b.CreateFCmpOLT(f32(x), f32(y)), bits(y), bits(x)));
                        } else { f32(out.offset + j, arithmetic(i.op, x, y)); }
                    }
                }
                break;
            }
        }
        if (out.value) { put(ready, pc, word(1)); }
        b.CreateBr(pcs[pc + 1]);
    }

public:
    Generator(const Plan& plan, const Frame& frame, llvm::LLVMContext& context,
        const std::vector<llvm::Function*>& all, llvm::Function* target)
        : p(plan), f(frame), functions(all), c(context), b(context), fn(target) {}
    void generate() {
        arena = fn->getArg(0); uniform = fn->getArg(1); present = fn->getArg(2);
        budget = fn->getArg(3); fuel = fn->getArg(4); report = fn->getArg(5);
        auto* entry = llvm::BasicBlock::Create(c, "entry", fn);
        for (size_t j = 0; j < f.instructions.size(); ++j) { pcs.push_back(llvm::BasicBlock::Create(c, "pc", fn)); }
        b.SetInsertPoint(entry);
        memory = address(arena, f.base);
        ready = address(arena, f.ready_base);
        // Caller has copied checked parameters. Reset all remaining locals,
        // instruction values, readiness and return slot for every invocation.
        for (uint32_t j = f.parameter_words; j < f.storage; ++j) { bits(j, word(0)); }
        for (uint32_t j = 0; j < f.instructions.size(); ++j) { put(ready, j, word(0)); }
        for (uint32_t j = 0; j < p.types[f.result].words; ++j) { put(arena, f.result_base + j, word(0)); }
        b.CreateBr(pcs.front());
        for (uint32_t j = 0; j < pcs.size(); ++j) { instruction(j); }
    }
};

// One disjoint fixed arena per invocation. Strict earlier-ID calls guarantee
// that the same function cannot be live twice along a call path.
llvm::Function* generate_entry(const Plan& p, llvm::LLVMContext& c, llvm::Module& module,
    llvm::Function* stage) {
    llvm::IRBuilder<> b(c);
    auto* ptr = llvm::PointerType::get(c, 0);
    auto* i32 = b.getInt32Ty();
    auto* signature = llvm::FunctionType::get(i32, {ptr, ptr, ptr, i32, i32, ptr}, false);
    auto* fn = llvm::Function::Create(signature, llvm::Function::ExternalLinkage, "rtsl_entry", module);
    auto* entry = llvm::BasicBlock::Create(c, "entry", fn);
    auto* success = llvm::BasicBlock::Create(c, "success", fn);
    auto* failure = llvm::BasicBlock::Create(c, "failure", fn);
    b.SetInsertPoint(entry);
    auto* arena = b.CreateAlloca(i32, b.getInt32(p.arena_words));
    auto* fuel = b.CreateAlloca(i32);
    b.CreateStore(fn->getArg(4), fuel);
    const auto& frame = p.frames.back();
    auto copy = [&](llvm::Value* from, uint32_t first, llvm::Value* to, uint32_t dest, uint32_t count) {
        for (uint32_t j = 0; j < count; ++j) {
            auto* in = b.CreateGEP(i32, from, b.getInt32(first + j));
            auto* out = b.CreateGEP(i32, to, b.getInt32(dest + j));
            b.CreateStore(b.CreateLoad(i32, in), out);
        }
    };
    copy(fn->getArg(0), 0, arena, frame.base, p.layout.inputs);
    auto* status = b.CreateCall(stage, {arena, fn->getArg(2), fn->getArg(3), fn->getArg(4), fuel, fn->getArg(5)});
    b.CreateCondBr(b.CreateICmpEQ(status, b.getInt32(0)), success, failure);
    b.SetInsertPoint(failure);
    b.CreateRet(status);
    b.SetInsertPoint(success);
    copy(arena, frame.result_base, fn->getArg(1), 0, p.layout.outputs);
    b.CreateRet(b.getInt32(0));
    return fn;
}

// Only the wrapper and predeclared reachable bodies, all direct calls to
// validated internal targets and no ambient runtime declarations/globals.
bool audit(const Plan& p, const llvm::Module& module,
    const std::vector<llvm::Function*>& functions, const llvm::Function* entry) {
    if (module.size() != functions.size() + 1 || !module.global_empty() || !module.alias_empty() ||
        !module.ifunc_empty() || !module.getModuleInlineAsm().empty()) { return false; }
    for (size_t index = 0; index < functions.size(); ++index) {
        const auto* fn = functions[index];
        if (fn->isDeclaration() || !fn->hasInternalLinkage()) { return false; }
        std::vector<size_t> remaining(functions.size());
        for (size_t child : p.frames[index].calls) { ++remaining[child]; }
        for (const auto& block : *fn) {
            for (const auto& instruction : block) {
                if (const auto* arithmetic = llvm::dyn_cast<llvm::OverflowingBinaryOperator>(&instruction)) {
                    if (arithmetic->hasNoSignedWrap() || arithmetic->hasNoUnsignedWrap()) { return false; }
                }
                if (const auto* exact = llvm::dyn_cast<llvm::PossiblyExactOperator>(&instruction)) {
                    if (exact->isExact()) { return false; }
                }
                if (const auto* fp = llvm::dyn_cast<llvm::FPMathOperator>(&instruction)) {
                    if (fp->getFastMathFlags().any()) { return false; }
                }
                if (const auto* call_site = llvm::dyn_cast<llvm::CallBase>(&instruction)) {
                    const auto* target = call_site->getCalledFunction();
                    auto found = std::find(functions.begin(), functions.end(), target);
                    size_t child = size_t(found - functions.begin());
                    if (child >= index || remaining[child] == 0) { return false; }
                    --remaining[child];
                }
            }
        }
        if (std::any_of(remaining.begin(), remaining.end(), [](size_t count) { return count != 0; })) { return false; }
    }
    if (entry->isDeclaration() || !entry->hasExternalLinkage()) { return false; }
    size_t entry_calls = 0;
    for (const auto& block : *entry) {
        for (const auto& instruction : block) {
            if (const auto* call_site = llvm::dyn_cast<llvm::CallBase>(&instruction)) {
                if (call_site->getCalledFunction() != functions.back()) { return false; }
                ++entry_calls;
            }
        }
    }
    return entry_calls == 1;
}

}

std::unique_ptr<llvm::Module> build_plan(const uint32_t* words, size_t count,
    llvm::LLVMContext& context, Layout& layout, Status& status) {
    status = Status::invalid_argument;
    Plan plan;
    if (!plan.read(words, count)) { return {}; }
    auto module = std::make_unique<llvm::Module>("rtsl-native-plan-v2", context);
    llvm::IRBuilder<> b(context);
    auto* ptr = llvm::PointerType::get(context, 0);
    auto* i32 = b.getInt32Ty();
    auto* signature = llvm::FunctionType::get(i32, {ptr, ptr, i32, i32, ptr, ptr}, false);
    std::vector<llvm::Function*> functions;
    for (const auto& f : plan.frames) {
        functions.push_back(llvm::Function::Create(signature, llvm::Function::InternalLinkage,
            "rtsl_f_" + std::to_string(f.function), *module));
    }
    for (size_t index = 0; index < plan.frames.size(); ++index) {
        Generator generator(plan, plan.frames[index], context, functions, functions[index]);
        generator.generate();
    }
    auto* entry = generate_entry(plan, context, *module, functions.back());
    if (!audit(plan, *module, functions, entry) || llvm::verifyModule(*module, &llvm::errs())) {
        status = Status::compilation_failure;
        return {};
    }
    layout = plan.layout;
    status = Status::success;
    return module;
}
}
