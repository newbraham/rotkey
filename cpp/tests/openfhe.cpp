#include <rotkey/openfhe.hpp>

#include <cmath>
#include <cstddef>
#include <cstdint>
#include <map>
#include <set>
#include <stdexcept>
#include <vector>

namespace {

using rotkey::openfhe::apply_linear_stage;
using rotkey::openfhe::encode_stage_masks;
using rotkey::openfhe::execute_stage;
using rotkey::openfhe::for_each_rotation;
using rotkey::openfhe::rotation_indices;

void require(bool condition) {
    if (!condition)
        throw std::runtime_error("unexpected OpenFHE stage result");
}

template<class Error, class F>
void rejects(F run) {
    try {
        run();
    } catch (const Error&) {
        return;
    }
    throw std::runtime_error("accepted invalid OpenFHE input");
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
    const auto plan = rotkey::parse_plan(R"({
        "format":"rotkey.plan","version":1,"slots":8,"layout":[0,1,2,7],
        "keys":[-1,2],"hoisting":false,"stages":[
            {"offsets":[0,1,2],"steps":[[7,0,-1],[1,7,2],[2,0,2]]},
            {"offsets":[7],"steps":[[7,0,-1]]}
        ]
    })");
    rotkey::check_workload(plan, {8, 4, {{{0, 0}, {0, 1}, {0, 2}}, {{0, 3}}}});

    lbcrypto::CCParams<lbcrypto::CryptoContextCKKSRNS> params;
    params.SetMultiplicativeDepth(2);
    params.SetScalingModSize(50);
    params.SetBatchSize(16);
    const auto cc = lbcrypto::GenCryptoContext(params);
    cc->Enable(lbcrypto::PKE);
    cc->Enable(lbcrypto::KEYSWITCH);
    cc->Enable(lbcrypto::LEVELEDSHE);
    const auto keys = cc->KeyGen();
    const std::vector<double> values{0.5, 1, -2, 3, 0, -1, 4, 2};
    const auto packed = cc->MakeCKKSPackedPlaintext(values, 1, 0, nullptr, 8);
    const auto input = cc->Encrypt(keys.publicKey, packed);

    const auto identity = rotkey::parse_plan(R"({
        "format":"rotkey.plan","version":1,"slots":8,"layout":[0],
        "keys":[],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]
    })");
    require(rotation_indices(identity).empty());
    const auto unchanged = execute_stage(identity, 0, input);
    require(unchanged.size() == 1 && unchanged.at(0) == input);

    const rotkey::Plan missing{8, {0, 1}, {}, false, {{{0, 1}, {}}}};
    const rotkey::Plan duplicate{8, {0}, {}, false, {{{0, 0}, {}}}};
    rejects<std::invalid_argument>([&] { execute_stage(missing, 0, input); });
    rejects<std::invalid_argument>([&] { execute_stage(duplicate, 0, input); });

    const auto indices = rotation_indices(plan);
    require(indices == std::vector<std::int32_t>{-1, 2});
    cc->EvalRotateKeyGen(keys.secretKey, indices);
    const auto first = execute_stage(plan, 0, input);
    require(first.size() == 3 && first.at(0) == input);
    const auto second = execute_stage(plan, 1, first.at(2));
    require(second.size() == 1);

    auto decrypt_slots = [&](const rotkey::openfhe::Ciphertext& ct, std::size_t length) {
        lbcrypto::Plaintext plain;
        cc->Decrypt(keys.secretKey, ct, &plain);
        plain->SetLength(length);
        return plain->GetRealPackedValue();
    };

    auto check = [&](const auto& result, std::size_t offset) {
        const auto decoded = decrypt_slots(result, values.size());
        for (std::size_t i = 0; i < values.size(); ++i)
            require(std::abs(decoded.at(i) - values[(i + offset) % values.size()]) < 1e-5);
    };
    check(first.at(1), 1);
    check(first.at(2), 2);
    check(second.at(7), 1);

    const auto other = cc->Encrypt(keys.publicKey, cc->MakeCKKSPackedPlaintext(values));
    rejects<std::invalid_argument>([&] { execute_stage(plan, 0, other); });
    rejects<std::invalid_argument>([&] { execute_stage(plan, 0, nullptr); });
    rejects<std::out_of_range>([&] { execute_stage(plan, 2, input); });

    const auto hoisted = rotkey::parse_plan(R"({
        "format":"rotkey.plan","version":1,"slots":8,"layout":[0,1,2,4,6],
        "keys":[-1,2],"hoisting":true,"stages":[
            {"offsets":[0,1,2,4,6],"steps":[[7,0,-1],[6,7,-1],[2,0,2],[1,7,2],[4,2,2]]}
        ]
    })");
    rotkey::check_workload(hoisted, {8, 5, {{{0, 0}, {0, 1}, {0, 2}, {0, 3}, {0, 4}}}});
    require(rotation_indices(hoisted) == indices);
    const auto outputs = execute_stage(hoisted, 0, input);
    require(outputs.size() == 5 && outputs.at(0) == input);
    for (auto offset : hoisted.stages.front().offsets)
        check(outputs.at(offset), offset);

    const auto repeated = execute_stage(hoisted, 0, outputs.at(2));
    for (auto offset : hoisted.stages.front().offsets)
        check(repeated.at(offset), offset + 2);

    const auto product = cc->EvalMultNoRelin(input, input);
    rejects<std::invalid_argument>([&] { execute_stage(hoisted, 0, product); });

    const auto large = rotkey::parse_plan(R"({
        "format":"rotkey.plan","version":1,"slots":4294967296,"layout":[0],
        "keys":[2147483648],"hoisting":false,
        "stages":[{"offsets":[2147483648],"steps":[[2147483648,0,2147483648]]}]
    })");
    rejects<std::invalid_argument>([&] { rotation_indices(large); });

    {
        std::vector<std::uint64_t> seen_order;
        std::set<std::uint64_t> seen_set;
        for_each_rotation(plan, 0, input,
                          [&](std::uint64_t offset, const rotkey::openfhe::Ciphertext& value) {
                              seen_order.push_back(offset);
                              require(seen_set.insert(offset).second);
                              if (offset == 0)
                                  require(value == input);
                              check(value, offset);
                          });
        require(seen_order == std::vector<std::uint64_t>{0, 1, 2});

        std::vector<std::uint64_t> hoisted_order;
        std::set<std::uint64_t> hoisted_set;
        for_each_rotation(hoisted, 0, input,
                          [&](std::uint64_t offset, const rotkey::openfhe::Ciphertext& value) {
                              hoisted_order.push_back(offset);
                              require(hoisted_set.insert(offset).second);
                              if (offset == 0)
                                  require(value == input);
                              check(value, offset);
                          });
        require(hoisted_order == std::vector<std::uint64_t>{0, 6, 2, 1, 4});

        rejects<std::invalid_argument>(
            [&] { for_each_rotation(plan, 0, input, rotkey::openfhe::RotationCallback{}); });

        std::size_t calls = 0;
        auto count_calls = [&](std::uint64_t, const rotkey::openfhe::Ciphertext&) { ++calls; };
        const rotkey::Plan bad_parent{8, {0}, {}, false, {{{2}, {{2, 1, 1}}}}};
        const rotkey::Plan bad_child{8, {0}, {}, false, {{{3}, {{3, 0, 2}}}}};
        const rotkey::Plan bad_key{8, {0}, {}, false, {{{0}, {{0, 0, 0}}}}};
        const rotkey::Plan empty_offsets{8, {0}, {}, false, {{{}, {}}}};
        for (const auto& bad : std::vector<rotkey::Plan>{missing, duplicate, bad_parent, bad_child,
                                                         bad_key, empty_offsets}) {
            rejects<std::invalid_argument>([&] { for_each_rotation(bad, 0, input, count_calls); });
        }
        rejects<std::invalid_argument>([&] { for_each_rotation(hoisted, 0, product, count_calls); });
        rejects<std::invalid_argument>([&] { for_each_rotation(plan, 0, other, count_calls); });
        rejects<std::invalid_argument>([&] { for_each_rotation(plan, 0, nullptr, count_calls); });
        rejects<std::out_of_range>([&] { for_each_rotation(plan, 2, input, count_calls); });
        require(calls == 0);
    }

    auto encrypt_items = [&](const rotkey::Plan& p, const std::vector<double>& items) {
        const auto slots = rotkey::pack(p, items);
        const auto pt = cc->MakeCKKSPackedPlaintext(
            slots, 1, 0, nullptr, static_cast<std::uint32_t>(p.slots));
        return cc->Encrypt(keys.publicKey, pt);
    };

    auto check_items = [&](const rotkey::Plan& p, const rotkey::openfhe::Ciphertext& ct,
                           const std::vector<double>& expected) {
        const auto got = rotkey::unpack(p, decrypt_slots(ct, static_cast<std::size_t>(p.slots)));
        require(got.size() == expected.size());
        for (std::size_t i = 0; i < expected.size(); ++i)
            require(std::abs(got.at(i) - expected.at(i)) < 1e-4);
    };

    {
        const std::vector<rotkey::WeightedEdge> id_terms{{0, 0, -1.5}};
        const auto id_masks = encode_stage_masks(cc, identity, 0, id_terms);
        const auto id_in = encrypt_items(identity, {2.5});
        const auto id_out = apply_linear_stage(identity, 0, id_in, id_masks);
        check_items(identity, id_out, {-3.75});

        const std::vector<double> x{1.0, 2.0, -3.0, 4.0};
        const std::vector<rotkey::WeightedEdge> stage0_terms{
            {0, 0, 0.5}, {0, 1, -1.25}, {0, 2, 2.0}, {1, 2, 0.75}, {3, 0, -0.5}, {3, 1, 1.5}};
        const std::vector<rotkey::WeightedEdge> stage1_terms{
            {0, 3, 0.5}, {1, 0, -2.0}, {2, 1, 1.0}};
        const auto stage0_masks = encode_stage_masks(cc, plan, 0, stage0_terms);
        const auto stage1_masks = encode_stage_masks(cc, plan, 1, stage1_terms);

        const auto ct0 = encrypt_items(plan, x);
        const auto ct1 = apply_linear_stage(plan, 0, ct0, stage0_masks);
        const auto expected1 = cleartext_linear(4, x, stage0_terms);
        check_items(plan, ct1, expected1);

        const auto ct2 = apply_linear_stage(plan, 1, ct1, stage1_masks);
        const auto expected2 = cleartext_linear(4, expected1, stage1_terms);
        check_items(plan, ct2, expected2);

        const std::vector<double> hx{2.0, -4.0, 6.0, -8.0, 10.0};
        const std::vector<rotkey::WeightedEdge> hoisted_terms{
            {0, 0, 1.0}, {0, 1, 0.5}, {0, 1, 0.25}, {0, 2, -0.5}, {0, 3, 0.25},
            {0, 4, -1.0}, {2, 3, 2.0}, {3, 4, -0.5}, {4, 0, 1.5}};
        const auto hoisted_masks = encode_stage_masks(cc, hoisted, 0, hoisted_terms);
        const auto h_in = encrypt_items(hoisted, hx);
        const auto h_out = apply_linear_stage(hoisted, 0, h_in, hoisted_masks);
        check_items(hoisted, h_out, cleartext_linear(5, hx, hoisted_terms));

        lbcrypto::CryptoContext<lbcrypto::DCRTPoly> null_cc;
        rejects<std::invalid_argument>([&] { encode_stage_masks(null_cc, plan, 0, stage0_terms); });
        rejects<std::invalid_argument>([&] { encode_stage_masks(cc, large, 0, {{0, 0, 1.0}}); });
        rejects<std::out_of_range>([&] { encode_stage_masks(cc, plan, 2, stage0_terms); });

        rejects<std::out_of_range>([&] { apply_linear_stage(plan, 2, ct0, stage0_masks); });
        rejects<std::invalid_argument>([&] { apply_linear_stage(plan, 0, nullptr, stage0_masks); });
        rejects<std::invalid_argument>([&] { apply_linear_stage(plan, 0, other, stage0_masks); });
        rejects<std::invalid_argument>(
            [&] { apply_linear_stage(hoisted, 0, product, hoisted_masks); });

        auto missing_mask = stage0_masks;
        missing_mask.erase(2);
        rejects<std::invalid_argument>([&] { apply_linear_stage(plan, 0, ct0, missing_mask); });

        auto extra_mask = stage0_masks;
        extra_mask.emplace(5, stage0_masks.at(0));
        rejects<std::invalid_argument>([&] { apply_linear_stage(plan, 0, ct0, extra_mask); });

        auto null_mask = stage0_masks;
        null_mask.at(1) = rotkey::openfhe::Plaintext{};
        rejects<std::invalid_argument>([&] { apply_linear_stage(plan, 0, ct0, null_mask); });

        rejects<std::invalid_argument>(
            [&] { apply_linear_stage(duplicate, 0, input, {{0, id_masks.at(0)}}); });
    }
}

}

int main() {
    test_stages();
}
