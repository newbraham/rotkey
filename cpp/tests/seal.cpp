#include <rotkey/seal.hpp>

#include <cmath>
#include <cstddef>
#include <cstdint>
#include <map>
#include <set>
#include <stdexcept>
#include <vector>

namespace {

using rotkey::seal::apply_linear_stage;
using rotkey::seal::encode_stage_masks;
using rotkey::seal::execute_stage;
using rotkey::seal::for_each_rotation;
using rotkey::seal::rotation_steps;

void require(bool condition) {
    if (!condition)
        throw std::runtime_error("unexpected SEAL stage result");
}

template<class Error, class F>
void rejects(F run) {
    try {
        run();
    } catch (const Error&) {
        return;
    }
    throw std::runtime_error("accepted invalid SEAL input");
}

std::vector<double> cleartext_linear(std::size_t items, const std::vector<double>& input,
                                     const std::vector<rotkey::WeightedEdge>& terms) {
    std::vector<double> out(items, 0.0);
    for (const auto& edge : terms)
        out.at(static_cast<std::size_t>(edge.destination)) +=
            edge.weight * input.at(static_cast<std::size_t>(edge.source));
    return out;
}

void test_stages() {
    constexpr std::size_t poly_modulus_degree = 8192;
    constexpr std::size_t slot_count = poly_modulus_degree / 2;
    const double scale = std::pow(2.0, 40);

    ::seal::EncryptionParameters parms(::seal::scheme_type::ckks);
    parms.set_poly_modulus_degree(poly_modulus_degree);
    parms.set_coeff_modulus(::seal::CoeffModulus::Create(poly_modulus_degree, {60, 40, 40, 60}));

    const ::seal::SEALContext context(parms);
    ::seal::KeyGenerator keygen(context);
    const auto secret_key = keygen.secret_key();
    ::seal::PublicKey public_key;
    keygen.create_public_key(public_key);
    ::seal::Encryptor encryptor(context, public_key);
    ::seal::Evaluator evaluator(context);
    ::seal::Decryptor decryptor(context, secret_key);
    ::seal::CKKSEncoder encoder(context);

    auto encrypt_slots = [&](const std::vector<double>& slots) {
        ::seal::Plaintext pt;
        encoder.encode(slots, scale, pt);
        ::seal::Ciphertext ct;
        encryptor.encrypt(pt, ct);
        return ct;
    };

    auto decrypt_slots = [&](const ::seal::Ciphertext& ct) {
        ::seal::Plaintext pt;
        decryptor.decrypt(ct, pt);
        std::vector<double> decoded;
        encoder.decode(pt, decoded);
        return decoded;
    };

    std::vector<double> values(slot_count, 0.0);
    for (std::size_t i = 0; i < 8; ++i)
        values[i] = static_cast<double>(static_cast<int>(i) - 3) * 0.5;
    values[slot_count - 1] = 2.25;
    values[slot_count - 2] = -1.75;
    const auto input = encrypt_slots(values);

    const auto identity = rotkey::parse_plan(R"({
        "format":"rotkey.plan","version":1,"slots":4096,"layout":[0],
        "keys":[],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]
    })");
    require(rotation_steps(identity).empty());
    ::seal::GaloisKeys empty_keys;
    const auto unchanged = execute_stage(context, evaluator, empty_keys, identity, 0, input);
    require(unchanged.size() == 1);
    const auto unchanged_decoded = decrypt_slots(unchanged.at(0));
    for (std::size_t i = 0; i < slot_count; ++i)
        require(std::abs(unchanged_decoded.at(i) - values.at(i)) < 1e-5);

    const auto plan = rotkey::parse_plan(R"({
        "format":"rotkey.plan","version":1,"slots":4096,"layout":[0,1,2,4095],
        "keys":[-1,2],"hoisting":false,"stages":[
            {"offsets":[0,1,2],"steps":[[4095,0,-1],[1,4095,2],[2,0,2]]},
            {"offsets":[4095],"steps":[[4095,0,-1]]}
        ]
    })");
    rotkey::check_workload(plan, {4096, 4, {{{0, 0}, {0, 1}, {0, 2}}, {{0, 3}}}});
    const auto steps = rotation_steps(plan);
    require(steps == std::vector<int>{-1, 2});

    ::seal::GaloisKeys galois_keys;
    keygen.create_galois_keys(steps, galois_keys);

    const auto first = execute_stage(context, evaluator, galois_keys, plan, 0, input);
    require(first.size() == 3);
    const auto second = execute_stage(context, evaluator, galois_keys, plan, 1, first.at(2));
    require(second.size() == 1);

    auto check_offset = [&](const ::seal::Ciphertext& result, std::size_t offset) {
        const auto decoded = decrypt_slots(result);
        for (std::size_t i = 0; i < slot_count; ++i)
            require(std::abs(decoded.at(i) - values[(i + offset) % slot_count]) < 1e-5);
    };
    check_offset(first.at(0), 0);
    check_offset(first.at(1), 1);
    check_offset(first.at(2), 2);
    check_offset(second.at(4095), 1);

    const auto hoisted = rotkey::parse_plan(R"({
        "format":"rotkey.plan","version":1,"slots":4096,"layout":[0,1,2,4,4094],
        "keys":[-1,2],"hoisting":true,"stages":[
            {"offsets":[0,1,2,4,4094],"steps":[[4095,0,-1],[4094,4095,-1],[2,0,2],[1,4095,2],[4,2,2]]}
        ]
    })");
    const auto ordinary = rotkey::parse_plan(R"({
        "format":"rotkey.plan","version":1,"slots":4096,"layout":[0,1,2,4,4094],
        "keys":[-1,2],"hoisting":false,"stages":[
            {"offsets":[0,1,2,4,4094],"steps":[[4095,0,-1],[4094,4095,-1],[2,0,2],[1,4095,2],[4,2,2]]}
        ]
    })");
    rotkey::check_workload(hoisted, {4096, 5, {{{0, 0}, {0, 1}, {0, 2}, {0, 3}, {0, 4}}}});
    require(rotation_steps(hoisted) == steps);

    const auto hoisted_outputs = execute_stage(context, evaluator, galois_keys, hoisted, 0, input);
    const auto ordinary_outputs =
        execute_stage(context, evaluator, galois_keys, ordinary, 0, input);
    require(hoisted_outputs.size() == 5 && ordinary_outputs.size() == 5);
    for (auto offset : hoisted.stages.front().offsets) {
        check_offset(hoisted_outputs.at(offset), offset);
        const auto h_dec = decrypt_slots(hoisted_outputs.at(offset));
        const auto o_dec = decrypt_slots(ordinary_outputs.at(offset));
        for (std::size_t i = 0; i < slot_count; ++i)
            require(std::abs(h_dec.at(i) - o_dec.at(i)) < 1e-5);
    }

    {
        std::vector<std::uint64_t> seen_order;
        std::set<std::uint64_t> seen_set;
        for_each_rotation(context, evaluator, galois_keys, plan, 0, input,
                          [&](std::uint64_t offset, const ::seal::Ciphertext& value) {
                              seen_order.push_back(offset);
                              require(seen_set.insert(offset).second);
                              check_offset(value, offset);
                          });
        require(seen_order == std::vector<std::uint64_t>{0, 1, 2});

        std::vector<std::uint64_t> hoisted_order;
        std::set<std::uint64_t> hoisted_set;
        for_each_rotation(context, evaluator, galois_keys, hoisted, 0, input,
                          [&](std::uint64_t offset, const ::seal::Ciphertext& value) {
                              hoisted_order.push_back(offset);
                              require(hoisted_set.insert(offset).second);
                              check_offset(value, offset);
                          });
        require(hoisted_order == std::vector<std::uint64_t>{0, 4094, 2, 1, 4});
    }

    auto encrypt_items = [&](const rotkey::Plan& p, const std::vector<double>& items) {
        return encrypt_slots(rotkey::pack(p, items));
    };

    auto check_items = [&](const rotkey::Plan& p, const ::seal::Ciphertext& ct,
                           const std::vector<double>& expected) {
        const auto got = rotkey::unpack(p, decrypt_slots(ct));
        require(got.size() == expected.size());
        for (std::size_t i = 0; i < expected.size(); ++i)
            require(std::abs(got.at(i) - expected.at(i)) < 1e-4);
    };

    const auto first_parms_id = input.parms_id();
    const std::vector<rotkey::WeightedEdge> id_terms{{0, 0, -1.5}};
    const auto id_masks =
        encode_stage_masks(context, encoder, identity, 0, id_terms, first_parms_id, scale);
    const auto id_in = encrypt_items(identity, {2.5});
    const auto id_out =
        apply_linear_stage(context, evaluator, empty_keys, identity, 0, id_in, id_masks);
    check_items(identity, id_out, {-3.75});

    const std::vector<double> x{1.0, 2.0, -3.0, 4.0};
    const std::vector<rotkey::WeightedEdge> stage0_terms{
        {0, 0, 0.5}, {0, 1, -1.25}, {0, 2, 2.0}, {1, 2, 0.75}, {3, 0, -0.5}, {3, 1, 1.5}};
    const std::vector<rotkey::WeightedEdge> stage1_terms{{0, 3, 0.5}, {1, 0, -2.0}, {2, 1, 1.0}};
    const auto stage0_masks =
        encode_stage_masks(context, encoder, plan, 0, stage0_terms, first_parms_id, scale);
    const auto stage1_masks =
        encode_stage_masks(context, encoder, plan, 1, stage1_terms, first_parms_id, scale);

    const auto ct0 = encrypt_items(plan, x);
    const auto ct1 =
        apply_linear_stage(context, evaluator, galois_keys, plan, 0, ct0, stage0_masks);
    const auto expected1 = cleartext_linear(4, x, stage0_terms);
    check_items(plan, ct1, expected1);

    const auto ct2 =
        apply_linear_stage(context, evaluator, galois_keys, plan, 1, ct1, stage1_masks);
    const auto expected2 = cleartext_linear(4, expected1, stage1_terms);
    check_items(plan, ct2, expected2);

    const std::vector<double> hx{2.0, -4.0, 6.0, -8.0, 10.0};
    const std::vector<rotkey::WeightedEdge> hoisted_terms{
        {0, 0, 1.0}, {0, 1, 0.5}, {0, 1, 0.25}, {0, 2, -0.5}, {0, 3, 0.25},
        {0, 4, -1.0}, {2, 3, 2.0}, {4, 2, 1.5}, {4, 0, -0.5}};
    const auto hoisted_masks =
        encode_stage_masks(context, encoder, hoisted, 0, hoisted_terms, first_parms_id, scale);
    const auto h_in = encrypt_items(hoisted, hx);
    const auto h_out =
        apply_linear_stage(context, evaluator, galois_keys, hoisted, 0, h_in, hoisted_masks);
    check_items(hoisted, h_out, cleartext_linear(5, hx, hoisted_terms));

    const auto cancelling_terms = std::vector<rotkey::WeightedEdge>{{0, 0, 1.0}, {0, 0, -1.0}};
    const auto zero_masks =
        encode_stage_masks(context, encoder, identity, 0, cancelling_terms, first_parms_id, scale);
    rejects<std::invalid_argument>([&] {
        apply_linear_stage(context, evaluator, empty_keys, identity, 0, id_in, zero_masks);
    });

    const auto partial_cancel_plan = rotkey::parse_plan(R"({
        "format":"rotkey.plan","version":1,"slots":4096,"layout":[0,1],
        "keys":[1],"hoisting":false,"stages":[{"offsets":[0,1],"steps":[[1,0,1]]}]
    })");
    const std::vector<rotkey::WeightedEdge> partial_cancel_terms{
        {0, 0, 1.0}, {0, 0, -1.0}, {0, 1, 2.0}};
    const auto partial_cancel_masks = encode_stage_masks(
        context, encoder, partial_cancel_plan, 0, partial_cancel_terms, first_parms_id, scale);
    ::seal::GaloisKeys unit_keys;
    keygen.create_galois_keys(std::vector<int>{1}, unit_keys);
    const auto pc_in = encrypt_items(partial_cancel_plan, {3.0, 5.0});
    const auto pc_out = apply_linear_stage(context, evaluator, unit_keys, partial_cancel_plan, 0,
                                           pc_in, partial_cancel_masks);
    check_items(partial_cancel_plan, pc_out, cleartext_linear(2, {3.0, 5.0}, partial_cancel_terms));

    ::seal::EncryptionParameters bfv_parms(::seal::scheme_type::bfv);
    bfv_parms.set_poly_modulus_degree(poly_modulus_degree);
    bfv_parms.set_coeff_modulus(::seal::CoeffModulus::BFVDefault(poly_modulus_degree));
    bfv_parms.set_plain_modulus(::seal::PlainModulus::Batching(poly_modulus_degree, 20));
    const ::seal::SEALContext bfv_context(bfv_parms);
    const ::seal::Evaluator bfv_evaluator(bfv_context);
    rejects<std::invalid_argument>([&] {
        execute_stage(bfv_context, bfv_evaluator, empty_keys, identity, 0, input);
    });

    const auto mismatched = rotkey::parse_plan(R"({
        "format":"rotkey.plan","version":1,"slots":8,"layout":[0],
        "keys":[],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]
    })");
    rejects<std::invalid_argument>([&] {
        execute_stage(context, evaluator, empty_keys, mismatched, 0, input);
    });

    rejects<std::out_of_range>([&] {
        execute_stage(context, evaluator, galois_keys, plan, 2, input);
    });

    rejects<std::invalid_argument>([&] {
        for_each_rotation(context, evaluator, galois_keys, plan, 0, input,
                          rotkey::seal::RotationCallback{});
    });

    std::size_t calls = 0;
    auto count_calls = [&](std::uint64_t, const ::seal::Ciphertext&) { ++calls; };
    const rotkey::Plan missing{4096, {0, 1}, {}, false, {{{0, 1}, {}}}};
    const rotkey::Plan duplicate{4096, {0}, {}, false, {{{0, 0}, {}}}};
    const rotkey::Plan bad_parent{4096, {0}, {}, false, {{{2}, {{2, 1, 1}}}}};
    const rotkey::Plan bad_child{4096, {0}, {}, false, {{{3}, {{3, 0, 2}}}}};
    const rotkey::Plan bad_key{4096, {0}, {}, false, {{{0}, {{0, 0, 0}}}}};
    const rotkey::Plan empty_offsets{4096, {0}, {}, false, {{{}, {}}}};
    for (const auto& bad : std::vector<rotkey::Plan>{missing, duplicate, bad_parent, bad_child,
                                                     bad_key, empty_offsets}) {
        rejects<std::invalid_argument>([&] {
            for_each_rotation(context, evaluator, galois_keys, bad, 0, input, count_calls);
        });
    }
    require(calls == 0);

    auto missing_mask = stage0_masks;
    missing_mask.erase(2);
    rejects<std::invalid_argument>([&] {
        apply_linear_stage(context, evaluator, galois_keys, plan, 0, ct0, missing_mask);
    });

    auto extra_mask = stage0_masks;
    extra_mask.emplace(5, stage0_masks.at(0));
    rejects<std::invalid_argument>([&] {
        apply_linear_stage(context, evaluator, galois_keys, plan, 0, ct0, extra_mask);
    });

    const auto next_parms_id = context.first_context_data()->next_context_data()->parms_id();
    const auto wrong_level_masks =
        encode_stage_masks(context, encoder, plan, 0, stage0_terms, next_parms_id, scale);
    rejects<std::invalid_argument>([&] {
        apply_linear_stage(context, evaluator, galois_keys, plan, 0, ct0, wrong_level_masks);
    });

    ::seal::Ciphertext unrelinearized;
    evaluator.multiply(input, input, unrelinearized);
    require(unrelinearized.size() == 3);
    rejects<std::invalid_argument>([&] {
        execute_stage(context, evaluator, galois_keys, hoisted, 0, unrelinearized);
    });

    rejects<std::invalid_argument>([&] {
        execute_stage(context, evaluator, empty_keys, plan, 0, input);
    });

    rejects<std::exception>([&] {
        execute_stage(context, evaluator, unit_keys, plan, 0, input);
    });

    const auto large = rotkey::parse_plan(R"({
        "format":"rotkey.plan","version":1,"slots":4294967296,"layout":[0],
        "keys":[2147483648],"hoisting":false,
        "stages":[{"offsets":[2147483648],"steps":[[2147483648,0,2147483648]]}]
    })");
    rejects<std::invalid_argument>([&] { rotation_steps(large); });
}

}

int main() {
    test_stages();
}
