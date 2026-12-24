#pragma once

#include <cstdint>
#include <filesystem>
#include <string_view>
#include <vector>

namespace rotkey {

struct Step {
    std::uint64_t child;
    std::uint64_t parent;
    std::int64_t key;
};

struct Stage {
    std::vector<std::uint64_t> offsets;
    std::vector<Step> steps;
};

struct Plan {
    std::uint64_t slots;
    std::vector<std::uint64_t> layout;
    std::vector<std::int64_t> keys;
    bool hoisting;
    std::vector<Stage> stages;
};

struct Edge {
    std::uint64_t destination;
    std::uint64_t source;
};

struct Workload {
    std::uint64_t slots;
    std::uint64_t items;
    std::vector<std::vector<Edge>> stages;
    std::vector<std::vector<std::uint64_t>> layouts = {};
};

Plan parse_plan(std::string_view json);
Plan load(const std::filesystem::path& path);
void check_workload(const Plan& plan, const Workload& workload);

}
