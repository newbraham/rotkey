#include <rotkey/plan.hpp>

#include <nlohmann/json.hpp>

#include <stdexcept>
#include <string>
#include <utility>

namespace {

using Json = nlohmann::json;

void require(bool condition) {
    if (!condition) {
        throw std::runtime_error("unexpected plan contents");
    }
}

template<class F>
void rejects(F run, const std::string& input) {
    try {
        run();
    } catch (const std::invalid_argument&) {
        return;
    }
    throw std::runtime_error("accepted invalid input: " + input);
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
    }
}
