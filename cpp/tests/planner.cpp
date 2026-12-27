#include <rotkey/planner.h>

#include <cstdint>
#include <cstdlib>
#include <iostream>
#include <limits>
#include <string>

namespace {

void check(bool condition, const char* message) {
    if (!condition) {
        std::cerr << "FAIL: " << message << '\n';
        std::exit(1);
    }
}

void test_abi_and_invalid_args() {
    check(rotkey_planner_abi_version() == ROTKEY_PLANNER_ABI_VERSION, "ABI version mismatch");

    check(rotkey_planner_connect(8, nullptr, 0, nullptr, 0, 0, 100, nullptr) ==
              ROTKEY_PLANNER_INVALID_ARG,
          "connect null out");
    check(rotkey_planner_shortest(8, nullptr, nullptr, 0, nullptr, 0, 0, 0, 100, 100, nullptr) ==
              ROTKEY_PLANNER_INVALID_ARG,
          "shortest null out");

    rotkey_connect_result cres{};
    check(rotkey_planner_connect(1, nullptr, 0, nullptr, 0, 0, 100, &cres) ==
              ROTKEY_PLANNER_INVALID_ARG,
          "connect slots=1");
    check(rotkey_planner_connect(6, nullptr, 0, nullptr, 0, 0, 100, &cres) ==
              ROTKEY_PLANNER_INVALID_ARG,
          "connect non-power-of-two slots");
    check(rotkey_planner_connect(8, nullptr, 1, nullptr, 0, 0, 100, &cres) ==
              ROTKEY_PLANNER_INVALID_ARG,
          "connect null offsets with nonzero count");
    check(rotkey_planner_connect(8, nullptr, 0, nullptr, 1, 0, 100, &cres) ==
              ROTKEY_PLANNER_INVALID_ARG,
          "connect null keys with nonzero count");
    const uint64_t bad_offset = 8;
    check(rotkey_planner_connect(8, &bad_offset, 1, nullptr, 0, 0, 100, &cres) ==
              ROTKEY_PLANNER_INVALID_ARG,
          "connect offset >= slots");

    rotkey_shortest_result sres{};
    check(rotkey_planner_shortest(3, nullptr, nullptr, 0, nullptr, 0, 0, 0, 100, 100, &sres) ==
              ROTKEY_PLANNER_INVALID_ARG,
          "shortest non-power-of-two slots");
    check(rotkey_planner_shortest(8, nullptr, nullptr, 1, nullptr, 0, 0, 0, 100, 100, &sres) ==
              ROTKEY_PLANNER_INVALID_ARG,
          "shortest null targets");
    const uint64_t dup_targets[2] = {3, 3};
    const uint64_t weights[2] = {1, 2};
    const int64_t key = 1;
    check(rotkey_planner_shortest(8, dup_targets, weights, 2, &key, 1, 0, 0, 100, 100, &sres) ==
              ROTKEY_PLANNER_INVALID_ARG,
          "shortest duplicate targets");
    const uint64_t bad_target = 8;
    check(rotkey_planner_shortest(8, &bad_target, weights, 1, &key, 1, 0, 0, 100, 100, &sres) ==
              ROTKEY_PLANNER_INVALID_ARG,
          "shortest target >= slots");
    const uint64_t big_weights[2] = {std::numeric_limits<uint64_t>::max(), 1};
    const uint64_t two_targets[2] = {1, 2};
    check(rotkey_planner_shortest(8, two_targets, big_weights, 2, &key, 1, 0, 0, 100, 100, &sres) ==
              ROTKEY_PLANNER_OVERFLOW,
          "shortest weight sum overflow");
}

void test_identity_and_empty() {
    rotkey_connect_result cres{};
    const uint64_t zero = 0;
    const int64_t keys[1] = {1};
    check(rotkey_planner_connect(8, &zero, 1, keys, 1, 0, 100, &cres) == ROTKEY_PLANNER_OK,
          "connect identity");
    check(cres.step_count == 0 && cres.steps == nullptr, "connect identity empty steps");
    check(cres.tree_edges == 0 && cres.tree_visits == 1, "connect identity work counters");
    rotkey_planner_connect_free(&cres);

    rotkey_shortest_result sres{};
    check(rotkey_planner_shortest(8, nullptr, nullptr, 0, keys, 1, 0, 0, 100, 100, &sres) ==
              ROTKEY_PLANNER_OK,
          "shortest empty targets");
    check(sres.target_count == 0 && sres.total_steps == 0 && sres.bfs_edges == 0,
          "shortest empty counts");
    check(sres.path_offsets != nullptr && sres.path_offsets[0] == 0, "shortest empty offset");
    rotkey_planner_shortest_free(&sres);
}

void test_negative_keys_and_int64_min() {
    const uint64_t offsets[1] = {7};
    const int64_t keys[2] = {std::numeric_limits<int64_t>::min(), -1};
    rotkey_connect_result cres{};
    check(rotkey_planner_connect(8, offsets, 1, keys, 2, 0, 100, &cres) == ROTKEY_PLANNER_OK,
          "connect negative and INT64_MIN");
    check(cres.step_count == 1, "connect negative step count");
    check(cres.steps[0].child == 7 && cres.steps[0].parent == 0 && cres.steps[0].key == -1,
          "connect step 0");
    rotkey_planner_connect_free(&cres);

    const uint64_t target = 7;
    const uint64_t weight = 3;
    const int64_t skeys[2] = {std::numeric_limits<int64_t>::min(), -1};
    rotkey_shortest_result sres{};
    check(rotkey_planner_shortest(8, &target, &weight, 1, skeys, 2, 0, 0, 100, 100, &sres) ==
              ROTKEY_PLANNER_OK,
          "shortest negative and INT64_MIN");
    check(sres.total_steps == 1 && sres.path_steps[0] == -1, "shortest step uses -1");
    check(sres.bfs_edges == 2, "shortest bfs edges");
    rotkey_planner_shortest_free(&sres);
}

void test_tie_breaking_and_caps() {
    // Both keys 1 and -7 map to +1 mod 8; earliest key wins in BFS.
    const uint64_t target = 1;
    const uint64_t weight = 1;
    const int64_t dup_keys[3] = {1, -7, 2};
    rotkey_shortest_result sres{};
    check(rotkey_planner_shortest(8, &target, &weight, 1, dup_keys, 3, 0, 0, 100, 100, &sres) ==
              ROTKEY_PLANNER_OK,
          "shortest tie break");
    check(sres.total_steps == 1 && sres.path_steps[0] == 1, "shortest first key wins");
    rotkey_planner_shortest_free(&sres);

    // max_steps triggers early return with first_index(key) + 1.
    const uint64_t targets2[2] = {2, 3};
    const uint64_t weights2[2] = {1, 1};
    const int64_t keys2[3] = {1, 2, 1};
    check(rotkey_planner_shortest(8, targets2, weights2, 2, keys2, 3, 0, 0, 100, 0, &sres) ==
              ROTKEY_PLANNER_NOT_FOUND,
          "shortest max_steps hit");
    check(sres.bfs_edges == 2, "shortest bfs_edges on max_steps uses first_index");
    rotkey_planner_shortest_free(&sres);

    // edge cap in connect.
    const uint64_t far_offset = 4;
    const int64_t step1 = 1;
    rotkey_connect_result cres{};
    check(rotkey_planner_connect(8, &far_offset, 1, &step1, 1, 10, 2, &cres) ==
              ROTKEY_PLANNER_NOT_FOUND,
          "connect edge cap");
    check(cres.tree_edges == 2 && cres.tree_visits == 3, "connect edge cap counters");
    rotkey_planner_connect_free(&cres);
}

void test_sparse_large_period() {
    const uint64_t slots = 1ULL << 20;
    const uint64_t offsets[2] = {13, 13 + (1ULL << 19)};
    const int64_t keys[2] = {13, static_cast<int64_t>(1ULL << 19)};
    rotkey_connect_result cres{};
    check(rotkey_planner_connect(slots, offsets, 2, keys, 2, 0, 1000, &cres) ==
              ROTKEY_PLANNER_OK,
          "sparse connect");
    check(cres.step_count == 2, "sparse connect step count");
    rotkey_planner_connect_free(&cres);

    const uint64_t weights[2] = {1, 1};
    rotkey_shortest_result sres{};
    check(rotkey_planner_shortest(slots, offsets, weights, 2, keys, 2, 0, 0, 1000, 1000, &sres) ==
              ROTKEY_PLANNER_OK,
          "sparse shortest");
    check(sres.total_steps == 3, "sparse shortest total steps");
    check(sres.path_offsets[0] == 0 && sres.path_offsets[1] == 1 && sres.path_offsets[2] == 3,
          "sparse shortest path offsets");
    rotkey_planner_shortest_free(&sres);
}

}  // namespace

int main() {
    test_abi_and_invalid_args();
    test_identity_and_empty();
    test_negative_keys_and_int64_min();
    test_tie_breaking_and_caps();
    test_sparse_large_period();
    return 0;
}
