#include <rotkey/openfhe.hpp>

#include <cmath>
#include <stdexcept>
#include <vector>

namespace {

using rotkey::openfhe::execute_stage;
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
    params.SetMultiplicativeDepth(1);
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

    auto check = [&](const auto& result, std::size_t offset) {
        lbcrypto::Plaintext plain;
        cc->Decrypt(keys.secretKey, result, &plain);
        plain->SetLength(values.size());
        const auto decoded = plain->GetRealPackedValue();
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
}

}

int main() {
    test_stages();
}
