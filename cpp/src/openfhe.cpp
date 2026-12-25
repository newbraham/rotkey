#include <rotkey/openfhe.hpp>

#include <limits>
#include <memory>
#include <set>
#include <stdexcept>
#include <string>
#include <utility>

namespace rotkey::openfhe {
namespace {

void check_slot_count(const Plan& plan) {
    if (plan.slots < 2 || (plan.slots & (plan.slots - 1)) ||
        plan.slots > std::numeric_limits<std::uint32_t>::max())
        throw std::invalid_argument(
            "rotation period must be a power of two within the OpenFHE slot count range");
}

std::int32_t rotation_index(std::int64_t key) {
    if (key < std::numeric_limits<std::int32_t>::min() ||
        key > std::numeric_limits<std::int32_t>::max())
        throw std::invalid_argument("rotation index exceeds the OpenFHE int32 range");
    return static_cast<std::int32_t>(key);
}

lbcrypto::CryptoContext<lbcrypto::DCRTPoly> validated_input_context(const Plan& plan,
                                                                    const Ciphertext& input) {
    if (!input)
        throw std::invalid_argument("stage input ciphertext is null");
    const auto context = input->GetCryptoContext();
    if (!context || !lbcrypto::isCKKS(context->getSchemeId()) ||
        input->GetEncodingType() != lbcrypto::CKKS_PACKED_ENCODING)
        throw std::invalid_argument("stage input must be a packed CKKS ciphertext");
    if (input->GetSlots() != plan.slots)
        throw std::invalid_argument("ciphertext slot count differs from the plan period");
    return context;
}

}

std::vector<std::int32_t> rotation_indices(const Plan& plan) {
    check_slot_count(plan);
    std::vector<std::int32_t> indices;
    indices.reserve(plan.keys.size());
    for (auto key : plan.keys)
        indices.push_back(rotation_index(key));
    return indices;
}

void for_each_rotation(const Plan& plan, std::size_t stage_index, const Ciphertext& input,
                       const RotationCallback& callback) {
    check_slot_count(plan);
    const auto& stage = plan.stages.at(stage_index);
    if (!callback)
        throw std::invalid_argument("rotation callback is empty");
    const auto context = validated_input_context(plan, input);
    if (stage.offsets.empty())
        throw std::invalid_argument("stage offsets must be nonempty");

    std::set<std::uint64_t> requested;
    for (auto offset : stage.offsets)
        if (offset >= plan.slots || !requested.insert(offset).second)
            throw std::invalid_argument("missing or duplicate output offset " +
                                        std::to_string(offset));

    const auto half = static_cast<std::int64_t>(plan.slots / 2);
    std::set<std::uint64_t> available{0};
    struct Use {
        std::size_t remaining = 0;
        std::shared_ptr<std::vector<lbcrypto::DCRTPoly>> digits;
    };
    std::map<std::uint64_t, Use> uses;
    for (const auto& step : stage.steps) {
        if (!available.count(step.parent))
            throw std::invalid_argument("stage step parent is unavailable");
        static_cast<void>(rotation_index(step.key));
        if (step.key == 0 || step.key <= -half || step.key > half)
            throw std::invalid_argument("stage step key is outside the valid rotation range");
        const auto delta = step.key < 0 ? plan.slots - static_cast<std::uint64_t>(-step.key)
                                        : static_cast<std::uint64_t>(step.key);
        if (step.child != (step.parent + delta) % plan.slots)
            throw std::invalid_argument("stage step child does not match (parent + key) mod slots");
        if (!available.insert(step.child).second)
            throw std::invalid_argument("stage step child already exists");
        ++uses[step.parent].remaining;
    }
    for (auto offset : requested)
        if (!available.count(offset))
            throw std::invalid_argument("missing or duplicate output offset " +
                                        std::to_string(offset));
    if (plan.hoisting && uses.count(0) && uses.at(0).remaining > 1 &&
        input->NumberCiphertextElements() != 2)
        throw std::invalid_argument("fast rotation requires a two-component ciphertext");

    if (requested.count(0))
        callback(0, input);

    std::map<std::uint64_t, Ciphertext> values;
    if (uses.count(0))
        values.emplace(0, input);

    for (const auto& step : stage.steps) {
        const auto& parent = values.at(step.parent);
        auto& use = uses.at(step.parent);
        const auto key = rotation_index(step.key);
        if (plan.hoisting && use.remaining > 1 && !use.digits) {
            if (parent->NumberCiphertextElements() != 2)
                throw std::invalid_argument("fast rotation requires a two-component ciphertext");
            use.digits = context->EvalFastRotationPrecompute(parent);
        }

        Ciphertext child;
        if (use.digits) {
            const std::int64_t period = context->GetRingDimension() / 2;
            const auto index = static_cast<std::uint32_t>((key % period + period) % period);
            child = context->EvalFastRotation(parent, index, use.digits);
        } else {
            child = context->EvalRotate(parent, key);
        }

        if (--use.remaining == 0) {
            values.erase(step.parent);
            uses.erase(step.parent);
        }
        if (requested.count(step.child))
            callback(step.child, child);
        if (uses.count(step.child))
            values.emplace(step.child, std::move(child));
    }
}

std::map<std::uint64_t, Ciphertext> execute_stage(const Plan& plan, std::size_t stage_index,
                                                  const Ciphertext& input) {
    std::map<std::uint64_t, Ciphertext> outputs;
    for_each_rotation(plan, stage_index, input,
                      [&](std::uint64_t offset, const Ciphertext& value) {
                          outputs.emplace(offset, value);
                      });
    return outputs;
}

std::map<std::uint64_t, Plaintext> encode_stage_masks(
    const lbcrypto::CryptoContext<lbcrypto::DCRTPoly>& context, const Plan& plan,
    std::size_t stage_index, const std::vector<WeightedEdge>& terms) {
    if (!context || !lbcrypto::isCKKS(context->getSchemeId()))
        throw std::invalid_argument("mask encoding requires a CKKS crypto context");
    check_slot_count(plan);
    const auto raw_masks = stage_masks(plan, stage_index, terms);
    const auto slots = static_cast<std::uint32_t>(plan.slots);
    std::map<std::uint64_t, Plaintext> encoded;
    for (const auto& [offset, mask] : raw_masks)
        encoded.emplace(offset, context->MakeCKKSPackedPlaintext(mask, 1, 0, nullptr, slots));
    return encoded;
}

Ciphertext apply_linear_stage(const Plan& plan, std::size_t stage_index, const Ciphertext& input,
                              const std::map<std::uint64_t, Plaintext>& masks) {
    check_slot_count(plan);
    const auto& stage = plan.stages.at(stage_index);
    const auto context = validated_input_context(plan, input);
    if (stage.offsets.empty())
        throw std::invalid_argument("stage offsets must be nonempty");

    std::set<std::uint64_t> expected;
    for (auto offset : stage.offsets) {
        if (!expected.insert(offset).second)
            throw std::invalid_argument("stage contains duplicate offsets");
        const auto it = masks.find(offset);
        if (it == masks.end() || !it->second)
            throw std::invalid_argument("missing or null mask for offset " +
                                        std::to_string(offset));
    }
    if (masks.size() != expected.size())
        throw std::invalid_argument("mask count does not match stage offset count");

    Ciphertext accumulator;
    for_each_rotation(plan, stage_index, input,
                      [&](std::uint64_t offset, const Ciphertext& rotated) {
                          const auto product = context->EvalMult(rotated, masks.at(offset));
                          accumulator =
                              accumulator ? context->EvalAdd(accumulator, product) : product;
                      });
    return accumulator;
}

}
