#pragma once

#include <rotkey/plan.hpp>

#include <seal/seal.h>

#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <vector>

namespace rotkey::seal {

using RotationCallback =
    std::function<void(std::uint64_t offset, const ::seal::Ciphertext& value)>;

std::vector<int> rotation_steps(const Plan& plan);

void for_each_rotation(
    const ::seal::SEALContext& context,
    const ::seal::Evaluator& evaluator,
    const ::seal::GaloisKeys& galois_keys,
    const Plan& plan,
    std::size_t stage_index,
    const ::seal::Ciphertext& input,
    const RotationCallback& callback);

std::map<std::uint64_t, ::seal::Ciphertext> execute_stage(
    const ::seal::SEALContext& context,
    const ::seal::Evaluator& evaluator,
    const ::seal::GaloisKeys& galois_keys,
    const Plan& plan,
    std::size_t stage_index,
    const ::seal::Ciphertext& input);

std::map<std::uint64_t, ::seal::Plaintext> encode_stage_masks(
    const ::seal::SEALContext& context,
    ::seal::CKKSEncoder& encoder,
    const Plan& plan,
    std::size_t stage_index,
    const std::vector<WeightedEdge>& terms,
    ::seal::parms_id_type parms_id,
    double scale);

::seal::Ciphertext apply_linear_stage(
    const ::seal::SEALContext& context,
    const ::seal::Evaluator& evaluator,
    const ::seal::GaloisKeys& galois_keys,
    const Plan& plan,
    std::size_t stage_index,
    const ::seal::Ciphertext& input,
    const std::map<std::uint64_t, ::seal::Plaintext>& masks);

}
