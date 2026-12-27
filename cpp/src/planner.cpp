#include <rotkey/planner.h>

#include <algorithm>
#include <cstdlib>
#include <functional>
#include <limits>
#include <new>
#include <queue>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace {

constexpr uint64_t kDenseSlotLimit = 131072u;

bool valid_slots(uint64_t slots) {
    return slots >= 2u && (slots & (slots - 1u)) == 0u;
}

uint64_t key_delta(int64_t key, uint64_t mask) {
    return static_cast<uint64_t>(key) & mask;
}

bool mul_overflow_u64(uint64_t a, uint64_t b, uint64_t& out) {
    if (a != 0u && b > std::numeric_limits<uint64_t>::max() / a) {
        return true;
    }
    out = a * b;
    return false;
}

struct HeapEntry {
    uint64_t cost;
    uint64_t depth;
    uint64_t offset;

    bool operator>(const HeapEntry& other) const {
        if (cost != other.cost) return cost > other.cost;
        if (depth != other.depth) return depth > other.depth;
        return offset > other.offset;
    }
};

struct Dist {
    uint64_t cost;
    uint64_t depth;
};

struct Prev {
    uint64_t parent;
    int64_t key;
};

struct DenseConnectTable {
    std::vector<uint8_t> seen;
    std::vector<uint8_t> is_missing;
    std::vector<Dist> dist;
    std::vector<Prev> prev;
    uint64_t visits = 0;

    explicit DenseConnectTable(uint64_t slots)
        : seen(static_cast<size_t>(slots), 0u),
          is_missing(static_cast<size_t>(slots), 0u),
          dist(static_cast<size_t>(slots)),
          prev(static_cast<size_t>(slots)) {}

    bool has_dist(uint64_t node) const { return seen[static_cast<size_t>(node)] != 0u; }
    Dist get_dist(uint64_t node) const { return dist[static_cast<size_t>(node)]; }
    void set_dist(uint64_t node, Dist d) {
        const auto idx = static_cast<size_t>(node);
        if (!seen[idx]) {
            seen[idx] = 1u;
            ++visits;
        }
        dist[idx] = d;
    }
    Prev get_prev(uint64_t node) const { return prev[static_cast<size_t>(node)]; }
    void set_prev(uint64_t node, Prev p) { prev[static_cast<size_t>(node)] = p; }
    bool missing(uint64_t node) const { return is_missing[static_cast<size_t>(node)] != 0u; }
    void mark_missing(uint64_t node) { is_missing[static_cast<size_t>(node)] = 1u; }
    void clear_missing(uint64_t node) { is_missing[static_cast<size_t>(node)] = 0u; }
};

struct SparseConnectTable {
    std::unordered_map<uint64_t, Dist> dist;
    std::unordered_map<uint64_t, Prev> prev;
    std::unordered_set<uint64_t> missing_set;
    uint64_t visits = 0;

    explicit SparseConnectTable(uint64_t /*slots*/) {}

    bool has_dist(uint64_t node) const { return dist.find(node) != dist.end(); }
    Dist get_dist(uint64_t node) const { return dist.find(node)->second; }
    void set_dist(uint64_t node, Dist d) {
        auto [it, inserted] = dist.insert_or_assign(node, d);
        if (inserted) {
            ++visits;
        }
    }
    Prev get_prev(uint64_t node) const { return prev.find(node)->second; }
    void set_prev(uint64_t node, Prev p) { prev.insert_or_assign(node, p); }
    bool missing(uint64_t node) const { return missing_set.find(node) != missing_set.end(); }
    void mark_missing(uint64_t node) { missing_set.insert(node); }
    void clear_missing(uint64_t node) { missing_set.erase(node); }
};

template <typename Table>
int run_connect(
    uint64_t slots,
    const uint64_t* offsets, size_t offset_count,
    const int64_t* keys, size_t key_count,
    uint64_t spare, uint64_t max_edges,
    rotkey_connect_result* out) {
    const uint64_t mask = slots - 1u;
    Table table(slots);
    size_t missing_count = 0;
    for (size_t i = 0; i < offset_count; ++i) {
        const uint64_t off = offsets[i];
        if (off != 0u && !table.missing(off)) {
            table.mark_missing(off);
            ++missing_count;
        }
    }

    std::vector<uint64_t> key_deltas(key_count);
    for (size_t i = 0; i < key_count; ++i) {
        key_deltas[i] = key_delta(keys[i], mask);
    }

    std::priority_queue<HeapEntry, std::vector<HeapEntry>, std::greater<HeapEntry>> pq;
    table.set_dist(0u, Dist{0u, 0u});
    pq.push(HeapEntry{0u, 0u, 0u});

    std::vector<rotkey_connect_step> steps;
    std::vector<rotkey_connect_step> path;
    uint64_t edges = 0;
    const uint64_t width = static_cast<uint64_t>(key_count);

    while (missing_count > 0 && !pq.empty()) {
        const HeapEntry cur = pq.top();
        pq.pop();
        const Dist recorded = table.get_dist(cur.offset);
        if (recorded.cost != cur.cost || recorded.depth != cur.depth) {
            continue;
        }
        if (cur.cost > 0u && cur.cost - 1u > spare) {
            break;
        }
        if (table.missing(cur.offset)) {
            spare -= cur.cost - 1u;
            table.clear_missing(cur.offset);
            --missing_count;

            path.clear();
            uint64_t node = cur.offset;
            while (table.get_dist(node).cost != 0u) {
                const Prev p = table.get_prev(node);
                path.push_back(rotkey_connect_step{node, p.parent, p.key});
                node = p.parent;
            }
            for (auto it = path.rbegin(); it != path.rend(); ++it) {
                steps.push_back(*it);
            }
            for (const auto& step : path) {
                const uint64_t child_depth = table.get_dist(step.child).depth;
                table.set_dist(step.child, Dist{0u, child_depth});
                pq.push(HeapEntry{0u, child_depth, step.child});
            }
            continue;
        }

        if (edges > max_edges || width > max_edges - edges) {
            break;
        }
        edges += width;

        const uint64_t cand_cost = cur.cost + 1u;
        const uint64_t cand_depth = cur.depth + 1u;
        for (size_t i = 0; i < key_count; ++i) {
            const uint64_t child = (cur.offset + key_deltas[i]) & mask;
            bool update = !table.has_dist(child);
            if (!update) {
                const Dist existing = table.get_dist(child);
                update = (cand_cost < existing.cost) ||
                         (cand_cost == existing.cost && cand_depth < existing.depth);
            }
            if (update) {
                table.set_dist(child, Dist{cand_cost, cand_depth});
                table.set_prev(child, Prev{cur.offset, keys[i]});
                pq.push(HeapEntry{cand_cost, cand_depth, child});
            }
        }
    }

    out->tree_edges = edges;
    out->tree_visits = table.visits;
    if (missing_count > 0) {
        out->status = ROTKEY_PLANNER_NOT_FOUND;
        return ROTKEY_PLANNER_NOT_FOUND;
    }

    if (!steps.empty()) {
        const size_t bytes = steps.size() * sizeof(rotkey_connect_step);
        auto* buf = static_cast<rotkey_connect_step*>(std::malloc(bytes));
        if (!buf) {
            out->status = ROTKEY_PLANNER_OUT_OF_MEMORY;
            return ROTKEY_PLANNER_OUT_OF_MEMORY;
        }
        std::copy(steps.begin(), steps.end(), buf);
        out->steps = buf;
        out->step_count = steps.size();
    }
    out->status = ROTKEY_PLANNER_OK;
    return ROTKEY_PLANNER_OK;
}

struct DenseShortestTable {
    std::vector<uint8_t> visited;
    std::vector<int64_t> prev_key;
    std::vector<uint8_t> is_missing;
    std::vector<uint64_t> weight;

    explicit DenseShortestTable(uint64_t slots)
        : visited(static_cast<size_t>(slots), 0u),
          prev_key(static_cast<size_t>(slots), 0),
          is_missing(static_cast<size_t>(slots), 0u),
          weight(static_cast<size_t>(slots), 0u) {}

    bool is_visited(uint64_t node) const { return visited[static_cast<size_t>(node)] != 0u; }
    void mark_visited(uint64_t node, int64_t key) {
        const auto idx = static_cast<size_t>(node);
        visited[idx] = 1u;
        prev_key[idx] = key;
    }
    int64_t get_prev_key(uint64_t node) const { return prev_key[static_cast<size_t>(node)]; }
    bool has_missing(uint64_t node) const { return is_missing[static_cast<size_t>(node)] != 0u; }
    void set_missing(uint64_t node, uint64_t w) {
        const auto idx = static_cast<size_t>(node);
        is_missing[idx] = 1u;
        weight[idx] = w;
    }
    uint64_t pop_missing(uint64_t node) {
        const auto idx = static_cast<size_t>(node);
        is_missing[idx] = 0u;
        return weight[idx];
    }
};

struct SparseShortestTable {
    std::unordered_map<uint64_t, int64_t> prev_key;
    std::unordered_map<uint64_t, uint64_t> missing_map;

    explicit SparseShortestTable(uint64_t /*slots*/) {}

    bool is_visited(uint64_t node) const { return prev_key.find(node) != prev_key.end(); }
    void mark_visited(uint64_t node, int64_t key) { prev_key.emplace(node, key); }
    int64_t get_prev_key(uint64_t node) const { return prev_key.find(node)->second; }
    bool has_missing(uint64_t node) const { return missing_map.find(node) != missing_map.end(); }
    void set_missing(uint64_t node, uint64_t w) { missing_map.emplace(node, w); }
    uint64_t pop_missing(uint64_t node) {
        auto it = missing_map.find(node);
        const uint64_t w = it->second;
        missing_map.erase(it);
        return w;
    }
};

template <typename Table>
int run_shortest(
    uint64_t slots,
    const uint64_t* targets, const uint64_t* weights, size_t target_count,
    const int64_t* keys, size_t key_count,
    int has_limit, uint64_t limit,
    uint64_t max_edges, uint64_t max_steps,
    rotkey_shortest_result* out) {
    const uint64_t mask = slots - 1u;
    Table table(slots);
    uint64_t remaining = 0;

    for (size_t i = 0; i < target_count; ++i) {
        const uint64_t target = targets[i];
        if (table.has_missing(target)) {
            out->status = ROTKEY_PLANNER_INVALID_ARG;
            return ROTKEY_PLANNER_INVALID_ARG;
        }
        const uint64_t w = weights[i];
        if (w > std::numeric_limits<uint64_t>::max() - remaining) {
            out->status = ROTKEY_PLANNER_OVERFLOW;
            return ROTKEY_PLANNER_OVERFLOW;
        }
        remaining += w;
        table.set_missing(target, w);
    }

    std::vector<uint64_t> key_deltas(key_count);
    std::vector<size_t> first_index(key_count);
    std::unordered_map<int64_t, size_t> seen_key_idx;
    seen_key_idx.reserve(key_count);
    for (size_t i = 0; i < key_count; ++i) {
        key_deltas[i] = key_delta(keys[i], mask);
        auto [it, inserted] = seen_key_idx.emplace(keys[i], i);
        first_index[i] = it->second;
    }

    std::vector<std::pair<uint64_t, uint64_t>> queue;
    queue.emplace_back(0u, 0u);
    table.mark_visited(0u, 0);

    size_t head = 0;
    size_t missing_count = target_count;
    uint64_t edges = 0;
    uint64_t cost = 0;
    uint64_t calls = 0;
    const uint64_t width = static_cast<uint64_t>(key_count);

    while (head < queue.size() && missing_count > 0) {
        const auto [start, depth] = queue[head++];
        if (edges > max_edges || width > max_edges - edges) {
            break;
        }
        if (depth == std::numeric_limits<uint64_t>::max()) {
            out->bfs_edges = edges;
            out->status = ROTKEY_PLANNER_OVERFLOW;
            return ROTKEY_PLANNER_OVERFLOW;
        }
        const uint64_t next_depth = depth + 1u;
        if (has_limit) {
            uint64_t lower = 0;
            if (mul_overflow_u64(next_depth, remaining, lower) ||
                lower > std::numeric_limits<uint64_t>::max() - cost ||
                cost + lower > limit) {
                break;
            }
        }

        for (size_t i = 0; i < key_count; ++i) {
            const uint64_t end = (start + key_deltas[i]) & mask;
            if (!table.is_visited(end)) {
                table.mark_visited(end, keys[i]);
                if (table.has_missing(end)) {
                    if (next_depth > std::numeric_limits<uint64_t>::max() - calls) {
                        out->bfs_edges = edges + static_cast<uint64_t>(first_index[i]) + 1u;
                        out->status = ROTKEY_PLANNER_OVERFLOW;
                        return ROTKEY_PLANNER_OVERFLOW;
                    }
                    calls += next_depth;
                    const uint64_t w = table.pop_missing(end);
                    --missing_count;
                    remaining -= w;

                    uint64_t term = 0;
                    const bool term_overflow =
                        mul_overflow_u64(w, next_depth, term) ||
                        term > std::numeric_limits<uint64_t>::max() - cost;
                    if (term_overflow) {
                        out->bfs_edges = edges + static_cast<uint64_t>(first_index[i]) + 1u;
                        const int rc = has_limit ? ROTKEY_PLANNER_NOT_FOUND : ROTKEY_PLANNER_OVERFLOW;
                        out->status = rc;
                        return rc;
                    }
                    cost += term;

                    if ((has_limit && cost > limit) || calls > max_steps) {
                        out->bfs_edges = edges + static_cast<uint64_t>(first_index[i]) + 1u;
                        out->status = ROTKEY_PLANNER_NOT_FOUND;
                        return ROTKEY_PLANNER_NOT_FOUND;
                    }
                }
                queue.emplace_back(end, next_depth);
            }
        }
        edges += width;
    }

    out->bfs_edges = edges;
    if (missing_count > 0) {
        out->status = ROTKEY_PLANNER_NOT_FOUND;
        return ROTKEY_PLANNER_NOT_FOUND;
    }

    std::vector<size_t> offsets(target_count + 1u, 0u);
    std::vector<int64_t> path_steps;
    for (size_t i = 0; i < target_count; ++i) {
        offsets[i] = path_steps.size();
        uint64_t pos = targets[i];
        while (pos != 0u) {
            const int64_t key = table.get_prev_key(pos);
            path_steps.push_back(key);
            pos = (pos - key_delta(key, mask)) & mask;
        }
    }
    offsets[target_count] = path_steps.size();

    auto* out_offsets = static_cast<size_t*>(std::malloc(offsets.size() * sizeof(size_t)));
    if (!out_offsets) {
        out->status = ROTKEY_PLANNER_OUT_OF_MEMORY;
        return ROTKEY_PLANNER_OUT_OF_MEMORY;
    }
    int64_t* out_steps = nullptr;
    if (!path_steps.empty()) {
        out_steps = static_cast<int64_t*>(std::malloc(path_steps.size() * sizeof(int64_t)));
        if (!out_steps) {
            std::free(out_offsets);
            out->status = ROTKEY_PLANNER_OUT_OF_MEMORY;
            return ROTKEY_PLANNER_OUT_OF_MEMORY;
        }
        std::copy(path_steps.begin(), path_steps.end(), out_steps);
    }
    std::copy(offsets.begin(), offsets.end(), out_offsets);

    out->target_count = target_count;
    out->path_offsets = out_offsets;
    out->total_steps = path_steps.size();
    out->path_steps = out_steps;
    out->status = ROTKEY_PLANNER_OK;
    return ROTKEY_PLANNER_OK;
}

}  // namespace

extern "C" {

uint32_t rotkey_planner_abi_version(void) {
    return ROTKEY_PLANNER_ABI_VERSION;
}

int rotkey_planner_connect(
    uint64_t slots,
    const uint64_t* offsets, size_t offset_count,
    const int64_t* keys, size_t key_count,
    uint64_t spare, uint64_t max_edges,
    rotkey_connect_result* out) {
    if (!out) {
        return ROTKEY_PLANNER_INVALID_ARG;
    }
    *out = rotkey_connect_result{};

    if (!valid_slots(slots) ||
        (offset_count > 0 && !offsets) ||
        (key_count > 0 && !keys)) {
        out->status = ROTKEY_PLANNER_INVALID_ARG;
        return ROTKEY_PLANNER_INVALID_ARG;
    }
    for (size_t i = 0; i < offset_count; ++i) {
        if (offsets[i] >= slots) {
            out->status = ROTKEY_PLANNER_INVALID_ARG;
            return ROTKEY_PLANNER_INVALID_ARG;
        }
    }

    try {
        if (slots <= kDenseSlotLimit) {
            return run_connect<DenseConnectTable>(
                slots, offsets, offset_count, keys, key_count, spare, max_edges, out);
        }
        return run_connect<SparseConnectTable>(
            slots, offsets, offset_count, keys, key_count, spare, max_edges, out);
    } catch (const std::bad_alloc&) {
        rotkey_planner_connect_free(out);
        out->status = ROTKEY_PLANNER_OUT_OF_MEMORY;
        return ROTKEY_PLANNER_OUT_OF_MEMORY;
    }
}

void rotkey_planner_connect_free(rotkey_connect_result* out) {
    if (!out) {
        return;
    }
    std::free(out->steps);
    out->steps = nullptr;
    out->step_count = 0;
}

int rotkey_planner_shortest(
    uint64_t slots,
    const uint64_t* targets, const uint64_t* weights, size_t target_count,
    const int64_t* keys, size_t key_count,
    int has_limit, uint64_t limit,
    uint64_t max_edges, uint64_t max_steps,
    rotkey_shortest_result* out) {
    if (!out) {
        return ROTKEY_PLANNER_INVALID_ARG;
    }
    *out = rotkey_shortest_result{};

    if (!valid_slots(slots) ||
        (target_count > 0 && (!targets || !weights)) ||
        (key_count > 0 && !keys)) {
        out->status = ROTKEY_PLANNER_INVALID_ARG;
        return ROTKEY_PLANNER_INVALID_ARG;
    }
    for (size_t i = 0; i < target_count; ++i) {
        if (targets[i] >= slots) {
            out->status = ROTKEY_PLANNER_INVALID_ARG;
            return ROTKEY_PLANNER_INVALID_ARG;
        }
    }

    try {
        if (slots <= kDenseSlotLimit) {
            return run_shortest<DenseShortestTable>(
                slots, targets, weights, target_count, keys, key_count,
                has_limit, limit, max_edges, max_steps, out);
        }
        return run_shortest<SparseShortestTable>(
            slots, targets, weights, target_count, keys, key_count,
            has_limit, limit, max_edges, max_steps, out);
    } catch (const std::bad_alloc&) {
        rotkey_planner_shortest_free(out);
        out->status = ROTKEY_PLANNER_OUT_OF_MEMORY;
        return ROTKEY_PLANNER_OUT_OF_MEMORY;
    }
}

void rotkey_planner_shortest_free(rotkey_shortest_result* out) {
    if (!out) {
        return;
    }
    std::free(out->path_offsets);
    std::free(out->path_steps);
    out->path_offsets = nullptr;
    out->path_steps = nullptr;
    out->target_count = 0;
    out->total_steps = 0;
}

}  // extern "C"
