#pragma once

#include <rotkey/plan.hpp>

#include <openfhe.h>

#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <vector>

namespace rotkey::openfhe {

using Ciphertext = lbcrypto::Ciphertext<lbcrypto::DCRTPoly>;
using Plaintext = lbcrypto::Plaintext;
using RotationCallback = std::function<void(std::uint64_t offset, const Ciphertext& value)>;

std::vector<std::int32_t> rotation_indices(const Plan& plan);
void for_each_rotation(const Plan& plan, std::size_t stage_index, const Ciphertext& input,
                       const RotationCallback& callback);
std::map<std::uint64_t, Ciphertext> execute_stage(const Plan& plan, std::size_t stage_index,
                                                  const Ciphertext& input);
std::map<std::uint64_t, Plaintext> encode_stage_masks(
    const lbcrypto::CryptoContext<lbcrypto::DCRTPoly>& context, const Plan& plan,
    std::size_t stage_index, const std::vector<WeightedEdge>& terms);
Ciphertext apply_linear_stage(const Plan& plan, std::size_t stage_index, const Ciphertext& input,
                              const std::map<std::uint64_t, Plaintext>& masks);

}
