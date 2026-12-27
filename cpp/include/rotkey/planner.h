#ifndef ROTKEY_PLANNER_H
#define ROTKEY_PLANNER_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define ROTKEY_PLANNER_ABI_VERSION 1u

#if defined(_WIN32)
#  if defined(ROTKEY_PLANNER_BUILDING)
#    define ROTKEY_PLANNER_API __declspec(dllexport)
#  else
#    define ROTKEY_PLANNER_API __declspec(dllimport)
#  endif
#else
#  define ROTKEY_PLANNER_API __attribute__((visibility("default")))
#endif

enum rotkey_planner_status {
    ROTKEY_PLANNER_OK = 0,
    ROTKEY_PLANNER_NOT_FOUND = 1,
    ROTKEY_PLANNER_INVALID_ARG = 2,
    ROTKEY_PLANNER_OUT_OF_MEMORY = 3,
    ROTKEY_PLANNER_OVERFLOW = 4,
};

typedef struct rotkey_connect_step {
    uint64_t child;
    uint64_t parent;
    int64_t key;
} rotkey_connect_step;

typedef struct rotkey_connect_result {
    int status;
    uint64_t tree_edges;
    uint64_t tree_visits;
    size_t step_count;
    rotkey_connect_step* steps;
} rotkey_connect_result;

typedef struct rotkey_shortest_result {
    int status;
    uint64_t bfs_edges;
    size_t target_count;
    size_t* path_offsets;
    size_t total_steps;
    int64_t* path_steps;
} rotkey_shortest_result;

ROTKEY_PLANNER_API uint32_t rotkey_planner_abi_version(void);

ROTKEY_PLANNER_API int rotkey_planner_connect(
    uint64_t slots,
    const uint64_t* offsets, size_t offset_count,
    const int64_t* keys, size_t key_count,
    uint64_t spare, uint64_t max_edges,
    rotkey_connect_result* out);
ROTKEY_PLANNER_API void rotkey_planner_connect_free(rotkey_connect_result* out);

ROTKEY_PLANNER_API int rotkey_planner_shortest(
    uint64_t slots,
    const uint64_t* targets, const uint64_t* weights, size_t target_count,
    const int64_t* keys, size_t key_count,
    int has_limit, uint64_t limit,
    uint64_t max_edges, uint64_t max_steps,
    rotkey_shortest_result* out);
ROTKEY_PLANNER_API void rotkey_planner_shortest_free(rotkey_shortest_result* out);

#ifdef __cplusplus
}
#endif

#endif
