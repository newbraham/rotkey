#include <rotkey/plan.hpp>

#include <nlohmann/json.hpp>

#include <limits>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace {

using Json = nlohmann::json;

void require(bool condition) {
    if (!condition) {
        throw std::runtime_error("unexpected plan contents");
    }
}

template<class Error, class F>
void rejects_with(F run, const std::string& input) {
    try {
        run();
    } catch (const Error&) {
        return;
    }
    throw std::runtime_error("accepted invalid input: " + input);
}

template<class F>
void rejects(F run, const std::string& input) {
    rejects_with<std::invalid_argument>(std::move(run), input);
}

void test_pack_and_masks() {
    const auto plan = rotkey::parse_plan(R"({
        "format":"rotkey.plan", "version":1, "slots":8, "layout":[0,7,3],
        "keys":[-1,4], "hoisting":true,
        "stages":[
            {"offsets":[0,3],"steps":[[7,0,-1],[3,7,4]]},
            {"offsets":[0],"steps":[]}
        ]
    })");

    const auto packed = rotkey::pack(plan, {1.5, -2.25, 4.0});
    require(packed == std::vector<double>{1.5, 0.0, 0.0, 4.0, 0.0, 0.0, 0.0, -2.25});

    auto noisy = packed;
    noisy[1] = 99.0;
    noisy[5] = -42.0;
    require(rotkey::unpack(plan, noisy) == std::vector<double>{1.5, -2.25, 4.0});

    rejects([&] { rotkey::pack(plan, {1.0, 2.0}); }, "wrong pack length");
    rejects([&] { rotkey::pack(plan, {1.0, 2.0, 3.0, 4.0}); }, "excess pack length");
    rejects([&] { rotkey::unpack(plan, {1.0, 2.0, 3.0}); }, "wrong unpack length");

    const std::vector<rotkey::Plan> invalid_plans{
        {0, {0}, {}, false, {{{0}, {}}}},
        {1, {0}, {}, false, {{{0}, {}}}},
        {6, {0, 1}, {}, false, {{{0}, {}}}},
        {1ULL << 63, {0}, {}, false, {{{0}, {}}}},
        {8, {}, {}, false, {{{0}, {}}}},
        {8, {0, 0}, {}, false, {{{0}, {}}}},
        {8, {0, 8}, {}, false, {{{0}, {}}}},
    };
    for (const auto& bad : invalid_plans) {
        rejects([&] { rotkey::pack(bad, std::vector<double>(bad.layout.size(), 1.0)); },
                "invalid plan in pack");
        rejects([&] { rotkey::unpack(bad, std::vector<double>(8, 0.0)); },
                "invalid plan in unpack");
        rejects([&] { rotkey::stage_masks(bad, 0, {{0, 0, 1.0}}); },
                "invalid plan in stage_masks");
    }

    const auto masks = rotkey::stage_masks(
        plan, 0,
        {{0, 0, 1.5}, {1, 1, -2.0}, {0, 2, 0.75}, {0, 2, -0.25}});
    require(masks.size() == 2);
    require(masks.at(0) == std::vector<double>{1.5, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, -2.0});
    require(masks.at(3) == std::vector<double>{0.5, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0});

    const auto identity_masks = rotkey::stage_masks(plan, 1, {{1, 1, 3.25}});
    require(identity_masks.size() == 1);
    require(identity_masks.at(0) == std::vector<double>{0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 3.25});

    rejects_with<std::out_of_range>(
        [&] { rotkey::stage_masks(plan, 2, {{0, 0, 1.0}}); }, "stage index out of range");
    rejects([&] { rotkey::stage_masks(plan, 0, {}); }, "empty terms");
    rejects([&] { rotkey::stage_masks(plan, 0, {{3, 0, 1.0}, {0, 2, 1.0}}); },
            "destination out of range");
    rejects([&] { rotkey::stage_masks(plan, 0, {{0, 3, 1.0}, {0, 2, 1.0}}); },
            "source out of range");
    rejects([&] { rotkey::stage_masks(plan, 0, {{0, 0, 1.0}}); }, "missing shift");
    rejects([&] { rotkey::stage_masks(plan, 0, {{0, 0, 1.0}, {0, 2, 1.0}, {0, 1, 1.0}}); },
            "extra shift");
    rejects([&] {
        rotkey::stage_masks(
            plan, 0, {{0, 0, std::numeric_limits<double>::quiet_NaN()}, {0, 2, 1.0}});
    }, "NaN weight");
    rejects([&] {
        rotkey::stage_masks(
            plan, 0, {{0, 0, std::numeric_limits<double>::infinity()}, {0, 2, 1.0}});
    }, "positive infinity weight");
    rejects([&] {
        rotkey::stage_masks(
            plan, 0, {{0, 0, -std::numeric_limits<double>::infinity()}, {0, 2, 1.0}});
    }, "negative infinity weight");

    const rotkey::Plan duplicate_offsets{8, {0, 1}, {}, false, {{{0, 0}, {}}}};
    rejects([&] { rotkey::stage_masks(duplicate_offsets, 0, {{0, 0, 1.0}}); },
            "duplicate stage offsets");
}

void test_reader() {
    const std::string text = R"({
        "format":"rotkey.plan", "version":1, "slots":8, "layout":[0,7,3],
        "keys":[-1,4], "hoisting":true,
        "stages":[
            {"offsets":[0,3],"steps":[[7,0,-1],[3,7,4]]},
            {"offsets":[0],"steps":[]}
        ]
    })";
    const auto plan = rotkey::parse_plan(text);
    require(plan.hoisting && plan.slots == 8 && plan.stages.size() == 2);
    require(plan.layout.at(1) == 7 && plan.keys.at(0) == -1);
    const auto& steps = plan.stages.at(0).steps;
    require(steps.at(1).child == 3 && steps.at(1).parent == 7 && steps.at(1).key == 4);
    require(plan.stages.at(1).steps.empty() && plan.stages.at(1).offsets.at(0) == 0);

    const rotkey::Workload workload{8, 3, {{{0, 0}, {0, 2}, {0, 2}}, {{1, 1}}}, {{0, 7, 3}}};
    rotkey::check_workload(plan, workload);
    for (const auto& bad : std::vector<rotkey::Workload>{
             {4, 3, workload.stages}, {8, 2, workload.stages}, {8, 3, {{{0, 0}}}},
             {8, 3, workload.stages, {{0, 1, 2}}},
             {8, 3, {{{0, 0}, {2, 0}}, {{1, 1}}}},
             {8, 3, {{{0, 0}, {0, 3}}, {{1, 1}}}}}) {
        rejects([&] { rotkey::check_workload(plan, bad); }, "mismatched workload");
    }

    const auto identity = rotkey::parse_plan(R"({
        "format":"rotkey.plan","version":1,"slots":2,"layout":[0],
        "keys":[],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]
    })");
    require(identity.keys.empty() && !identity.hoisting);
    rotkey::check_workload(identity, {2, 1, {{{0, 0}}}});

    const auto valid = Json::parse(text);
    auto invalid = [](const std::string& data) {
        rejects([&] { rotkey::parse_plan(data); }, data);
    };
    invalid("");
    invalid(text + "{}");
    invalid(text + '\0' + "junk");
    invalid("[[[[[[]]]]]]");
    invalid(R"({"stages":[{"steps":[],"steps":[]}]})");
    invalid(text.substr(0, text.rfind('}')) + R"(,"version":1})");
    for (const auto& field : valid.items()) {
        auto copy = valid;
        copy.erase(field.key());
        invalid(copy.dump());
    }
    for (const auto& [path, value] : std::vector<std::pair<std::string, Json>>{
             {"/format", "other"}, {"/version", 2}, {"/version", 1.0}, {"/version", true}, {"/extra", 1},
             {"/slots", 6}, {"/slots", -8}, {"/slots", 8.5}, {"/hoisting", 1},
             {"/layout", Json::array()}, {"/layout/1", 8}, {"/layout/1", 3}, {"/layout/1", -1},
             {"/keys", {-1}}, {"/keys", {-1, 4, 1}}, {"/keys", {-1, 4, 4}},
             {"/keys/0", 0}, {"/keys/0", 18446744073709551615ULL},
             {"/stages", Json::array()}, {"/stages/0/other", 1},
             {"/stages/0/offsets", {0, 3, 3}}, {"/stages/0/offsets", {0, 1}},
             {"/stages/0/steps/0", {7, 0}}, {"/stages/0/steps/0", {7, 0, -1, 1}},
             {"/stages/0/steps/0/0", 6}, {"/stages/0/steps/0/2", 18446744073709551615ULL},
             {"/stages/0/steps", {{3, 7, 4}, {7, 0, -1}}},
             {"/stages/0/steps/2", {7, 0, -1}}, {"/stages/1/steps", {{7, 0, -1}}},
             {"/stages/0/steps/1/1", 8}, {"/stages/0/steps/1/0", 0}}) {
        auto copy = valid;
        copy[Json::json_pointer(path)] = value;
        invalid(copy.dump());
    }

    auto negative_half = valid;
    negative_half["keys"][1] = -4;
    negative_half["stages"][0]["steps"][1][2] = -4;
    invalid(negative_half.dump());

    const auto sparse = rotkey::parse_plan(R"({
        "format":"rotkey.plan","version":1,"slots":9223372036854775808,
        "layout":[0,9223372036854775807],"keys":[-1],"hoisting":false,
        "stages":[{"offsets":[9223372036854775807],"steps":[[9223372036854775807,0,-1]]}]
    })");
    rotkey::check_workload(sparse, {1ULL << 63, 2, {{{0, 1}}}});
}

}

int main(int argc, char** argv) {
    if (argc == 2) {
        const auto plan = rotkey::load(argv[1]);
        rotkey::check_workload(plan, {8, 4, {{{0, 1}, {0, 3}}}, {{0, 1, 2, 3}}});
    } else {
        test_reader();
        test_pack_and_masks();
    }
}
