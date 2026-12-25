#include <rotkey/plan.hpp>

#include <nlohmann/json.hpp>

#include <cmath>
#include <fstream>
#include <initializer_list>
#include <map>
#include <set>
#include <stdexcept>
#include <string>

namespace rotkey {
namespace {

using Json = nlohmann::json;
using std::invalid_argument;
using std::int64_t;
using std::uint64_t;

Json document(std::string_view text) {
    if (text.find('\0') != text.npos)
        throw invalid_argument("unexpected NUL byte in plan JSON");

    std::vector<std::set<std::string>> fields;
    auto check = [&](int depth, Json::parse_event_t event, Json& value) {
        using Event = Json::parse_event_t;
        if (depth >= 5 && (event == Event::object_start || event == Event::array_start))
            throw invalid_argument("JSON exceeds the nesting depth of a v1 plan");
        if (event == Event::object_start)
            fields.emplace_back();
        if (event == Event::object_end)
            fields.pop_back();
        if (event == Event::key && !fields.back().insert(value.get<std::string>()).second)
            throw invalid_argument("duplicate field " + value.dump());
        return true;
    };
    try {
        return Json::parse(text.begin(), text.end(), check);
    } catch (const Json::exception& e) {
        throw invalid_argument(std::string("invalid plan JSON: ") + e.what());
    }
}

void object(const Json& value, const std::string& where, std::initializer_list<const char*> fields) {
    if (!value.is_object())
        throw invalid_argument(where + " must be an object");
    for (auto field : fields)
        if (!value.contains(field))
            throw invalid_argument(where + " is missing " + field);
    if (value.size() != fields.size())
        throw invalid_argument(where + " contains an unknown field");
}

uint64_t natural(const Json& value, const std::string& where) {
    if (!value.is_number_integer() || (!value.is_number_unsigned() && value.get<int64_t>() < 0))
        throw invalid_argument(where + " must be a nonnegative integer");
    return value.get<uint64_t>();
}

int64_t rotation(const Json& value, uint64_t slots, const std::string& where) {
    const auto half = static_cast<int64_t>(slots / 2);
    if (!value.is_number_integer())
        throw invalid_argument(where + " must be an integer");
    if (value.is_number_unsigned() && value.get<uint64_t>() > slots / 2)
        throw invalid_argument(where + " exceeds slots/2");
    const auto key = value.get<int64_t>();
    if (key == 0 || key <= -half)
        throw invalid_argument(where + " must be nonzero and greater than -slots/2");
    return key;
}

std::vector<uint64_t> indices(const Json& values, uint64_t slots, const std::string& where) {
    if (!values.is_array() || values.empty())
        throw invalid_argument(where + " must be a nonempty array");
    std::vector<uint64_t> result;
    std::set<uint64_t> seen;
    for (const auto& value : values) {
        const auto index = natural(value, where);
        if (index >= slots || !seen.insert(index).second)
            throw invalid_argument(where + " must contain distinct indices below slots");
        result.push_back(index);
    }
    return result;
}

Stage read_stage(const Json& value, uint64_t slots, std::map<int64_t, bool>& keys,
                 const std::string& where) {
    object(value, where, {"offsets", "steps"});
    Stage stage{indices(value.at("offsets"), slots, where + ".offsets"), {}};
    const auto& steps = value.at("steps");
    if (!steps.is_array())
        throw invalid_argument(where + ".steps must be an array");
    if (stage.offsets.size() == 1 && stage.offsets.front() == 0 && !steps.empty())
        throw invalid_argument(where + " is an identity stage and must have no steps");

    std::set<uint64_t> available{0};
    for (const auto& triple : steps) {
        const auto path = where + ".steps[" + std::to_string(stage.steps.size()) + "]";
        if (!triple.is_array() || triple.size() != 3)
            throw invalid_argument(path + " must be [child, parent, key]");
        Step step{natural(triple[0], path + " child"), natural(triple[1], path + " parent"),
                  rotation(triple[2], slots, path + " key")};
        if (!available.count(step.parent))
            throw invalid_argument(path + " parent is unavailable");
        auto key = keys.find(step.key);
        if (key == keys.end())
            throw invalid_argument(path + " uses an undeclared key");
        const auto delta = step.key < 0 ? slots - static_cast<uint64_t>(-step.key)
                                        : static_cast<uint64_t>(step.key);
        if (step.child != (step.parent + delta) % slots)
            throw invalid_argument(path + " child must equal (parent + key) mod slots");
        if (!available.insert(step.child).second)
            throw invalid_argument(path + " child already exists");
        key->second = true;
        stage.steps.push_back(step);
    }
    for (auto offset : stage.offsets)
        if (!available.count(offset))
            throw invalid_argument(where + " cannot produce offset " + std::to_string(offset));
    return stage;
}

std::size_t validated_slot_count(const Plan& plan) {
    if (plan.slots < 2 || (plan.slots & (plan.slots - 1)))
        throw invalid_argument("slots must be a power of two of at least 2");
    if (plan.slots > std::vector<double>().max_size())
        throw invalid_argument("slots exceeds the maximum slot vector length");
    if (plan.layout.empty())
        throw invalid_argument("plan layout must be nonempty");
    std::set<uint64_t> seen;
    for (auto slot : plan.layout)
        if (slot >= plan.slots || !seen.insert(slot).second)
            throw invalid_argument("plan layout must use distinct slots below slots");
    return static_cast<std::size_t>(plan.slots);
}

}

Plan parse_plan(std::string_view json) {
    const auto root = document(json);
    object(root, "plan", {"format", "version", "slots", "layout", "keys", "hoisting", "stages"});
    if (root.at("format") != "rotkey.plan")
        throw invalid_argument("expected format rotkey.plan");
    if (natural(root.at("version"), "version") != 1)
        throw invalid_argument("expected plan version 1");

    Plan plan{};
    plan.slots = natural(root.at("slots"), "slots");
    if (plan.slots < 2 || (plan.slots & (plan.slots - 1)))
        throw invalid_argument("slots must be a power of two of at least 2");
    plan.layout = indices(root.at("layout"), plan.slots, "layout");
    if (!root.at("hoisting").is_boolean())
        throw invalid_argument("hoisting must be a boolean");
    plan.hoisting = root.at("hoisting").get<bool>();

    std::map<int64_t, bool> used;
    if (!root.at("keys").is_array())
        throw invalid_argument("keys must be an array");
    for (const auto& value : root.at("keys")) {
        const auto where = "keys[" + std::to_string(plan.keys.size()) + "]";
        const auto key = rotation(value, plan.slots, where);
        if (!used.emplace(key, false).second)
            throw invalid_argument("duplicate rotation key " + std::to_string(key));
        plan.keys.push_back(key);
    }
    const auto& stages = root.at("stages");
    if (!stages.is_array() || stages.empty())
        throw invalid_argument("stages must be a nonempty array");
    for (const auto& value : stages) {
        const auto where = "stages[" + std::to_string(plan.stages.size()) + "]";
        plan.stages.push_back(read_stage(value, plan.slots, used, where));
    }
    for (auto [key, seen] : used)
        if (!seen)
            throw invalid_argument("unused rotation key " + std::to_string(key));
    return plan;
}

Plan load(const std::filesystem::path& path) {
    std::ifstream input(path, std::ios::binary);
    if (!input)
        throw std::runtime_error("cannot open plan " + path.string());
    std::string text;
    char buffer[8192];
    while (input.read(buffer, sizeof buffer))
        text.append(buffer, sizeof buffer);
    if (input.bad() || !input.eof())
        throw std::runtime_error("cannot read plan " + path.string());
    text.append(buffer, static_cast<std::size_t>(input.gcount()));
    return parse_plan(text);
}

void check_workload(const Plan& plan, const Workload& workload) {
    if (plan.slots < 2 || plan.slots != workload.slots)
        throw invalid_argument("plan slots do not match workload slots");
    if (plan.layout.size() != workload.items)
        throw invalid_argument("plan layout length does not match workload item count");
    if (plan.stages.size() != workload.stages.size())
        throw invalid_argument("plan stage count does not match workload stage count");

    bool allowed = workload.layouts.empty();
    for (const auto& layout : workload.layouts) {
        if (layout.size() != workload.items)
            throw invalid_argument("workload layout length does not match item count");
        std::set<uint64_t> seen;
        for (auto slot : layout)
            if (slot >= plan.slots || !seen.insert(slot).second)
                throw invalid_argument("workload layout must use distinct slots below the period");
        if (plan.layout == layout)
            allowed = true;
    }
    if (!allowed)
        throw invalid_argument("plan layout is not permitted by the workload");

    for (std::size_t i = 0; i < plan.stages.size(); ++i) {
        const auto where = "workload stage " + std::to_string(i);
        std::set<uint64_t> required;
        for (auto [destination, source] : workload.stages[i]) {
            if (destination >= workload.items || source >= workload.items)
                throw invalid_argument(where + " contains an out-of-range item index");
            required.insert((plan.layout[source] + plan.slots - plan.layout[destination]) % plan.slots);
        }
        const auto& offsets = plan.stages[i].offsets;
        if (required != std::set<uint64_t>(offsets.begin(), offsets.end()))
            throw invalid_argument(where + " requires different offsets than the plan");
    }
}

std::vector<double> pack(const Plan& plan, const std::vector<double>& values) {
    const auto count = validated_slot_count(plan);
    if (values.size() != plan.layout.size())
        throw invalid_argument("value count does not match plan layout length");
    std::vector<double> out(count, 0.0);
    for (std::size_t i = 0; i < values.size(); ++i)
        out[static_cast<std::size_t>(plan.layout[i])] = values[i];
    return out;
}

std::vector<double> unpack(const Plan& plan, const std::vector<double>& slots) {
    const auto count = validated_slot_count(plan);
    if (slots.size() != count)
        throw invalid_argument("slot vector length does not match plan slots");
    std::vector<double> out;
    out.reserve(plan.layout.size());
    for (auto slot : plan.layout)
        out.push_back(slots[static_cast<std::size_t>(slot)]);
    return out;
}

std::map<std::uint64_t, std::vector<double>> stage_masks(
    const Plan& plan, std::size_t stage_index, const std::vector<WeightedEdge>& terms) {
    const auto& stage = plan.stages.at(stage_index);
    const auto count = validated_slot_count(plan);
    if (terms.empty())
        throw invalid_argument("stage terms must be nonempty");

    std::set<uint64_t> expected;
    for (auto offset : stage.offsets)
        if (!expected.insert(offset).second)
            throw invalid_argument("stage contains duplicate offsets");

    std::set<uint64_t> required;
    for (const auto& edge : terms) {
        if (edge.destination >= plan.layout.size() || edge.source >= plan.layout.size())
            throw invalid_argument("stage term contains an out-of-range item index");
        if (!std::isfinite(edge.weight))
            throw invalid_argument("stage term weight must be finite");
        required.insert((plan.layout[edge.source] + plan.slots - plan.layout[edge.destination]) %
                        plan.slots);
    }
    if (required != expected)
        throw invalid_argument("stage terms require different offsets than the plan");

    std::map<uint64_t, std::vector<double>> masks;
    for (auto offset : expected)
        masks.emplace(offset, std::vector<double>(count, 0.0));
    for (const auto& edge : terms) {
        const auto shift =
            (plan.layout[edge.source] + plan.slots - plan.layout[edge.destination]) % plan.slots;
        masks.at(shift)[static_cast<std::size_t>(plan.layout[edge.destination])] += edge.weight;
    }
    return masks;
}

}
