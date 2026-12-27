#include <rotkey/seal.hpp>

#include <cmath>
#include <limits>
#include <set>
#include <stdexcept>
#include <string>
#include <utility>

namespace rotkey::seal {
namespace {

void check_slot_count(const Plan& plan) {
    if (plan.slots < 2 || (plan.slots & (plan.slots - 1)))
        throw std::invalid_argument("rotation period must be a power of two of at least 2");
}

int rotation_step(std::int64_t key, std::int64_t half) {
    if (key < std::numeric_limits<int>::min() || key > std::numeric_limits<int>::max())
        throw std::invalid_argument("rotation step exceeds the SEAL int range");
    if (key == 0 || key <= -half || key > half)
        throw std::invalid_argument("rotation step is outside the valid rotation range");
    return static_cast<int>(key);
}

void validate_ckks_context(const ::seal::SEALContext& context, const Plan& plan) {
    check_slot_count(plan);
    if (!context.parameters_set())
        throw std::invalid_argument("SEAL context parameters are not set");
    const auto& parms = context.first_context_data()->parms();
    if (parms.scheme() != ::seal::scheme_type::ckks)
        throw std::invalid_argument("SEAL context must use the CKKS scheme");
    if (parms.poly_modulus_degree() / 2 != plan.slots)
        throw std::invalid_argument("SEAL CKKS slot count differs from the plan period");
}

void validate_input(const ::seal::SEALContext& context, const ::seal::Ciphertext& input) {
    if (!context.get_context_data(input.parms_id()))
        throw std::invalid_argument("input ciphertext parms_id is not in the SEAL context");
    if (input.size() != 2)
        throw std::invalid_argument("input ciphertext must have two components");
    if (input.is_transparent())
        throw std::invalid_argument("input ciphertext is transparent");
}

}

std::vector<int> rotation_steps(const Plan& plan) {
    check_slot_count(plan);
    const auto half = static_cast<std::int64_t>(plan.slots / 2);
    std::vector<int> steps;
    steps.reserve(plan.keys.size());
    for (auto key : plan.keys)
        steps.push_back(rotation_step(key, half));
    return steps;
}

void for_each_rotation(
    const ::seal::SEALContext& context,
    const ::seal::Evaluator& evaluator,
    const ::seal::GaloisKeys& galois_keys,
    const Plan& plan,
    std::size_t stage_index,
    const ::seal::Ciphertext& input,
    const RotationCallback& callback) {
    validate_ckks_context(context, plan);
    const auto& stage = plan.stages.at(stage_index);
    if (!callback)
        throw std::invalid_argument("rotation callback is empty");
    validate_input(context, input);
    if (!stage.steps.empty() && !::seal::is_metadata_valid_for(galois_keys, context))
        throw std::invalid_argument("galois keys are invalid for the SEAL context");
    if (stage.offsets.empty())
        throw std::invalid_argument("stage offsets must be nonempty");

    std::set<std::uint64_t> requested;
    for (auto offset : stage.offsets)
        if (offset >= plan.slots || !requested.insert(offset).second)
            throw std::invalid_argument("missing or duplicate output offset " +
                                        std::to_string(offset));

    struct ChildEdge {
        std::uint64_t child;
        int key;
    };

    const auto half = static_cast<std::int64_t>(plan.slots / 2);
    std::set<std::uint64_t> available{0};
    std::map<std::uint64_t, std::vector<ChildEdge>> children_of;
    std::map<std::uint64_t, std::size_t> remaining_uses;
    for (const auto& step : stage.steps) {
        if (!available.count(step.parent))
            throw std::invalid_argument("stage step parent is unavailable");
        const auto int_key = rotation_step(step.key, half);
        const auto delta = step.key < 0 ? plan.slots - static_cast<std::uint64_t>(-step.key)
                                        : static_cast<std::uint64_t>(step.key);
        if (step.child != (step.parent + delta) % plan.slots)
            throw std::invalid_argument("stage step child does not match (parent + key) mod slots");
        if (!available.insert(step.child).second)
            throw std::invalid_argument("stage step child already exists");
        children_of[step.parent].push_back({step.child, int_key});
        ++remaining_uses[step.parent];
    }
    for (auto offset : requested)
        if (!available.count(offset))
            throw std::invalid_argument("missing or duplicate output offset " +
                                        std::to_string(offset));

    if (requested.count(0))
        callback(0, input);

    std::map<std::uint64_t, ::seal::Ciphertext> values;
    std::map<std::uint64_t, ::seal::Ciphertext> ready;
    if (remaining_uses.count(0))
        values.emplace(0, input);

    for (const auto& step : stage.steps) {
        ::seal::Ciphertext child;
        const auto ready_it = ready.find(step.child);
        if (ready_it != ready.end()) {
            child = std::move(ready_it->second);
            ready.erase(ready_it);
        } else {
            const auto& siblings = children_of.at(step.parent);
            if (plan.hoisting && siblings.size() > 1) {
                std::vector<int> sibling_steps;
                sibling_steps.reserve(siblings.size());
                for (const auto& sibling : siblings)
                    sibling_steps.push_back(sibling.key);

                std::vector<::seal::Ciphertext> hoisted_outputs;
                evaluator.rotate_vector(values.at(step.parent), sibling_steps, galois_keys,
                                        hoisted_outputs);
                if (hoisted_outputs.size() != sibling_steps.size())
                    throw std::runtime_error("SEAL hoisted rotation returned an unexpected count");

                values.erase(step.parent);
                remaining_uses.erase(step.parent);
                child = std::move(hoisted_outputs[0]);
                for (std::size_t i = 1; i < siblings.size(); ++i)
                    ready.emplace(siblings[i].child, std::move(hoisted_outputs[i]));
            } else {
                const auto int_key = rotation_step(step.key, half);
                evaluator.rotate_vector(values.at(step.parent), int_key, galois_keys, child);
                auto& remaining = remaining_uses.at(step.parent);
                if (--remaining == 0) {
                    values.erase(step.parent);
                    remaining_uses.erase(step.parent);
                }
            }
        }

        if (requested.count(step.child))
            callback(step.child, child);
        if (children_of.count(step.child))
            values.emplace(step.child, std::move(child));
    }
}

std::map<std::uint64_t, ::seal::Ciphertext> execute_stage(
    const ::seal::SEALContext& context,
    const ::seal::Evaluator& evaluator,
    const ::seal::GaloisKeys& galois_keys,
    const Plan& plan,
    std::size_t stage_index,
    const ::seal::Ciphertext& input) {
    std::map<std::uint64_t, ::seal::Ciphertext> outputs;
    for_each_rotation(context, evaluator, galois_keys, plan, stage_index, input,
                      [&](std::uint64_t offset, const ::seal::Ciphertext& value) {
                          outputs.emplace(offset, value);
                      });
    return outputs;
}

std::map<std::uint64_t, ::seal::Plaintext> encode_stage_masks(
    const ::seal::SEALContext& context,
    ::seal::CKKSEncoder& encoder,
    const Plan& plan,
    std::size_t stage_index,
    const std::vector<WeightedEdge>& terms,
    ::seal::parms_id_type parms_id,
    double scale) {
    validate_ckks_context(context, plan);
    if (encoder.slot_count() != plan.slots)
        throw std::invalid_argument("SEAL CKKS encoder slot count differs from the plan period");
    if (!context.get_context_data(parms_id))
        throw std::invalid_argument("mask parms_id is not in the SEAL context");
    if (!std::isfinite(scale) || scale <= 0.0)
        throw std::invalid_argument("mask scale must be finite and positive");

    const auto raw_masks = stage_masks(plan, stage_index, terms);
    std::map<std::uint64_t, ::seal::Plaintext> encoded;
    for (const auto& [offset, mask] : raw_masks) {
        ::seal::Plaintext encoded_pt;
        encoder.encode(mask, parms_id, scale, encoded_pt);
        encoded.emplace(offset, std::move(encoded_pt));
    }
    return encoded;
}

::seal::Ciphertext apply_linear_stage(
    const ::seal::SEALContext& context,
    const ::seal::Evaluator& evaluator,
    const ::seal::GaloisKeys& galois_keys,
    const Plan& plan,
    std::size_t stage_index,
    const ::seal::Ciphertext& input,
    const std::map<std::uint64_t, ::seal::Plaintext>& masks) {
    validate_ckks_context(context, plan);
    const auto& stage = plan.stages.at(stage_index);
    validate_input(context, input);
    if (stage.offsets.empty())
        throw std::invalid_argument("stage offsets must be nonempty");

    std::set<std::uint64_t> expected;
    for (auto offset : stage.offsets) {
        if (!expected.insert(offset).second)
            throw std::invalid_argument("stage contains duplicate offsets");
        const auto it = masks.find(offset);
        if (it == masks.end())
            throw std::invalid_argument("missing mask for offset " + std::to_string(offset));
        if (it->second.parms_id() != input.parms_id())
            throw std::invalid_argument("mask parms_id does not match input ciphertext parms_id");
    }
    if (masks.size() != expected.size())
        throw std::invalid_argument("mask count does not match stage offset count");

    ::seal::Ciphertext accumulator;
    bool has_accumulator = false;
    for_each_rotation(context, evaluator, galois_keys, plan, stage_index, input,
                      [&](std::uint64_t offset, const ::seal::Ciphertext& rotated) {
                          const auto& mask = masks.at(offset);
                          if (mask.is_zero())
                              return;
                          ::seal::Ciphertext product;
                          evaluator.multiply_plain(rotated, mask, product);
                          if (has_accumulator) {
                              evaluator.add_inplace(accumulator, product);
                          } else {
                              accumulator = std::move(product);
                              has_accumulator = true;
                          }
                      });
    if (!has_accumulator)
        throw std::invalid_argument("linear stage produced an all-zero transparent result");
    return accumulator;
}

}
