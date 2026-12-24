#pragma once

#include <rotkey/plan.hpp>

#include <openfhe.h>

#include <cstddef>
#include <cstdint>
#include <map>
#include <vector>

namespace rotkey::openfhe {

using Ciphertext = lbcrypto::Ciphertext<lbcrypto::DCRTPoly>;

std::vector<std::int32_t> rotation_indices(const Plan& plan);
std::map<std::uint64_t, Ciphertext> execute_stage(const Plan& plan, std::size_t stage_index,
                                                  const Ciphertext& input);

}
