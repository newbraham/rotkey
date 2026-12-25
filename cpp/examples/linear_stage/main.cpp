#include <rotkey/openfhe.hpp>

#include <cmath>
#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <iostream>
#include <stdexcept>
#include <vector>

int main(int argc, char** argv) {
    const std::filesystem::path plan_path = argc > 1 ? argv[1] : "plan.json";
    const auto plan = rotkey::load(plan_path);
    const rotkey::Workload workload{8, 4, {{{0, 1}, {0, 3}}}, {{0, 1, 2, 3}}};
    rotkey::check_workload(plan, workload);

    lbcrypto::CCParams<lbcrypto::CryptoContextCKKSRNS> params;
    params.SetMultiplicativeDepth(2);
    params.SetScalingModSize(50);
    params.SetBatchSize(static_cast<std::uint32_t>(plan.slots));
    const auto context = lbcrypto::GenCryptoContext(params);
    context->Enable(lbcrypto::PKE);
    context->Enable(lbcrypto::KEYSWITCH);
    context->Enable(lbcrypto::LEVELEDSHE);

    const auto key_pair = context->KeyGen();
    const auto indices = rotkey::openfhe::rotation_indices(plan);
    if (!indices.empty())
        context->EvalRotateKeyGen(key_pair.secretKey, indices);

    const std::vector<rotkey::WeightedEdge> terms{{0, 1, 0.75}, {0, 3, -0.25}};
    const auto masks = rotkey::openfhe::encode_stage_masks(context, plan, 0, terms);

    const std::vector<double> values{1.0, 2.0, -3.0, 4.0};
    const auto packed = rotkey::pack(plan, values);
    const auto plaintext = context->MakeCKKSPackedPlaintext(
        packed, 1, 0, nullptr, static_cast<std::uint32_t>(plan.slots));
    const auto encrypted = context->Encrypt(key_pair.publicKey, plaintext);

    const auto output = rotkey::openfhe::apply_linear_stage(plan, 0, encrypted, masks);

    lbcrypto::Plaintext decrypted;
    context->Decrypt(key_pair.secretKey, output, &decrypted);
    decrypted->SetLength(static_cast<std::size_t>(plan.slots));
    const auto result = rotkey::unpack(plan, decrypted->GetRealPackedValue());

    const std::vector<double> expected{0.5, 0.0, 0.0, 0.0};
    for (std::size_t i = 0; i < expected.size(); ++i) {
        if (std::abs(result.at(i) - expected.at(i)) >= 1e-5)
            throw std::runtime_error("linear stage result differs from expected values");
    }

    std::cout << "Verified output: [" << result[0] << ", " << result[1] << ", " << result[2]
              << ", " << result[3] << "]\n";
    return 0;
}
