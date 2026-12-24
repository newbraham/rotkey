#include <rotkey/openfhe.hpp>

#include <limits>
#include <memory>
#include <stdexcept>
#include <string>
#include <utility>

namespace rotkey::openfhe {
namespace {

void check_slot_count(const Plan& plan) {
    if (plan.slots > std::numeric_limits<std::uint32_t>::max())
        throw std::invalid_argument("rotation period exceeds the OpenFHE slot count range");
}

std::int32_t rotation_index(std::int64_t key) {
    if (key < std::numeric_limits<std::int32_t>::min() ||
        key > std::numeric_limits<std::int32_t>::max())
        throw std::invalid_argument("rotation index exceeds the OpenFHE int32 range");
    return static_cast<std::int32_t>(key);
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

std::map<std::uint64_t, Ciphertext> execute_stage(const Plan& plan, std::size_t stage_index,
                                                  const Ciphertext& input) {
    check_slot_count(plan);
    const auto& stage = plan.stages.at(stage_index);
    if (!input)
        throw std::invalid_argument("stage input ciphertext is null");
    const auto context = input->GetCryptoContext();
    if (!context || !lbcrypto::isCKKS(context->getSchemeId()) ||
        input->GetEncodingType() != lbcrypto::CKKS_PACKED_ENCODING)
        throw std::invalid_argument("stage input must be a packed CKKS ciphertext");
    if (input->GetSlots() != plan.slots)
        throw std::invalid_argument("ciphertext slot count differs from the plan period");

    struct Use {
        std::size_t remaining = 0;
        bool requested = false;
        std::shared_ptr<std::vector<lbcrypto::DCRTPoly>> digits;
    };
    std::map<std::uint64_t, Use> uses;
    for (const auto& step : stage.steps)
        ++uses[step.parent].remaining;
    for (auto offset : stage.offsets)
        uses[offset].requested = true;

    std::map<std::uint64_t, Ciphertext> values{{0, input}};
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
            if (!use.requested)
                values.erase(step.parent);
            uses.erase(step.parent);
        }
        if (uses.count(step.child))
            values.emplace(step.child, std::move(child));
    }

    std::map<std::uint64_t, Ciphertext> outputs;
    for (auto offset : stage.offsets) {
        auto node = values.extract(offset);
        if (!node)
            throw std::invalid_argument("missing or duplicate output offset " + std::to_string(offset));
        outputs.insert(std::move(node));
    }
    return outputs;
}

}
