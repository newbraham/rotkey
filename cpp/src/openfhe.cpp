#include <rotkey/openfhe.hpp>

#include <limits>
#include <stdexcept>
#include <string>
#include <utility>

namespace rotkey::openfhe {
namespace {

void check_supported(const Plan& plan) {
    if (plan.hoisting)
        throw std::invalid_argument("the OpenFHE adapter does not support hoisted plans");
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
    check_supported(plan);
    std::vector<std::int32_t> indices;
    indices.reserve(plan.keys.size());
    for (auto key : plan.keys)
        indices.push_back(rotation_index(key));
    return indices;
}

std::map<std::uint64_t, Ciphertext> execute_stage(const Plan& plan, std::size_t stage_index,
                                                  const Ciphertext& input) {
    check_supported(plan);
    const auto& stage = plan.stages.at(stage_index);
    if (!input)
        throw std::invalid_argument("stage input ciphertext is null");
    const auto context = input->GetCryptoContext();
    if (!context || !lbcrypto::isCKKS(context->getSchemeId()) ||
        input->GetEncodingType() != lbcrypto::CKKS_PACKED_ENCODING)
        throw std::invalid_argument("stage input must be a packed CKKS ciphertext");
    if (input->GetSlots() != plan.slots)
        throw std::invalid_argument("ciphertext slot count differs from the plan period");

    std::map<std::uint64_t, Ciphertext> values{{0, input}};
    for (const auto& step : stage.steps) {
        const auto& parent = values.at(step.parent);
        values.emplace(step.child, context->EvalRotate(parent, rotation_index(step.key)));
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
