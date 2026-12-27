#include <rotkey/seal.hpp>

#include <cmath>
#include <cstddef>
#include <filesystem>
#include <iostream>
#include <stdexcept>
#include <vector>

int main(int argc, char** argv) {
    const std::filesystem::path plan_path = argc > 1 ? argv[1] : "plan.json";
    const auto plan = rotkey::load(plan_path);
    const rotkey::Workload workload{4096, 4, {{{0, 1}, {0, 3}}}, {{0, 1, 2, 3}}};
    rotkey::check_workload(plan, workload);

    constexpr std::size_t poly_modulus_degree = 8192;
    const double scale = std::pow(2.0, 40);

    ::seal::EncryptionParameters parms(::seal::scheme_type::ckks);
    parms.set_poly_modulus_degree(poly_modulus_degree);
    parms.set_coeff_modulus(::seal::CoeffModulus::Create(poly_modulus_degree, {60, 40, 40, 60}));

    const ::seal::SEALContext context(parms);
    ::seal::KeyGenerator keygen(context);
    const auto secret_key = keygen.secret_key();
    ::seal::PublicKey public_key;
    keygen.create_public_key(public_key);
    ::seal::GaloisKeys galois_keys;
    const auto steps = rotkey::seal::rotation_steps(plan);
    if (!steps.empty())
        keygen.create_galois_keys(steps, galois_keys);

    ::seal::Encryptor encryptor(context, public_key);
    ::seal::Evaluator evaluator(context);
    ::seal::Decryptor decryptor(context, secret_key);
    ::seal::CKKSEncoder encoder(context);

    const std::vector<rotkey::WeightedEdge> terms{{0, 1, 0.75}, {0, 3, -0.25}};
    const auto masks = rotkey::seal::encode_stage_masks(
        context, encoder, plan, 0, terms, context.first_parms_id(), scale);

    const std::vector<double> values{1.0, 2.0, -3.0, 4.0};
    const auto packed = rotkey::pack(plan, values);
    ::seal::Plaintext plaintext;
    encoder.encode(packed, scale, plaintext);
    ::seal::Ciphertext encrypted;
    encryptor.encrypt(plaintext, encrypted);

    const auto output =
        rotkey::seal::apply_linear_stage(context, evaluator, galois_keys, plan, 0, encrypted, masks);

    ::seal::Plaintext decrypted;
    decryptor.decrypt(output, decrypted);
    std::vector<double> decoded;
    encoder.decode(decrypted, decoded);
    const auto result = rotkey::unpack(plan, decoded);

    const std::vector<double> expected{0.5, 0.0, 0.0, 0.0};
    for (std::size_t i = 0; i < expected.size(); ++i) {
        if (std::abs(result.at(i) - expected.at(i)) >= 1e-5)
            throw std::runtime_error("linear stage result differs from expected values");
    }

    std::cout << "Verified output: [" << result[0] << ", " << result[1] << ", " << result[2]
              << ", " << result[3] << "]\n";
    return 0;
}
