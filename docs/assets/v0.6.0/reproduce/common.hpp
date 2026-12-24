#pragma once

#include <openfhe.h>
#include <ciphertext-ser.h>
#include <cryptocontext-ser.h>
#include <key/key-ser.h>
#include <scheme/ckksrns/ckksrns-ser.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <map>
#include <sstream>
#include <stdexcept>
#include <string>
#include <sys/resource.h>
#include <unistd.h>
#include <utility>
#include <vector>

namespace bench {

using Clock = std::chrono::steady_clock;
using U = std::uint64_t;
using Ciphertext = lbcrypto::Ciphertext<lbcrypto::DCRTPoly>;

struct SparseEdge {
    U dst;
    U src;
};

struct StageTerms {
    std::vector<SparseEdge> edges;
    std::vector<double> coeffs;
};

struct WorkloadData {
    U slots = 0;
    U items = 0;
    U depth = 0;
    U batches = 0;
    U stages = 0;
    std::vector<StageTerms> terms;
    std::vector<std::vector<double>> inputs;
    std::vector<std::vector<double>> refs;
    std::vector<double> y_wh;
    double y_mean = 0.0;
    double y_std = 0.0;
};

struct QueryRecord {
    std::int64_t enc_ns = 0;
    std::int64_t eval_ns = 0;
    std::int64_t dec_ns = 0;
    U ordinary = 0;
    U shared = 0;
    U branches = 0;
    double error = 0.0;
};

inline std::int64_t ns_between(Clock::time_point a, Clock::time_point b) {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(b - a).count();
}

inline WorkloadData load_workload_bin(const std::string& path) {
    std::ifstream in(path, std::ios::binary);
    if (!in) throw std::runtime_error("cannot open workload file: " + path);
    in.exceptions(std::ios::badbit | std::ios::failbit);
    auto read_raw = [&](auto* dest, std::size_t count) {
        in.read(reinterpret_cast<char*>(dest), static_cast<std::streamsize>(sizeof(*dest) * count));
    };

    U header[5]{};
    read_raw(header, 5);
    WorkloadData data;
    data.slots = header[0];
    data.items = header[1];
    data.depth = header[2];
    data.batches = header[3];
    data.stages = header[4];

    data.terms.resize(data.stages);
    for (U j = 0; j < data.stages; ++j) {
        U count = 0;
        read_raw(&count, 1);
        data.terms[j].edges.resize(count);
        for (U k = 0; k < count; ++k) {
            U pair[2]{};
            read_raw(pair, 2);
            data.terms[j].edges[k] = SparseEdge{pair[0], pair[1]};
        }
        data.terms[j].coeffs.resize(count);
        read_raw(data.terms[j].coeffs.data(), count);
    }

    data.inputs.assign(data.batches, std::vector<double>(data.items));
    for (U b = 0; b < data.batches; ++b) {
        read_raw(data.inputs[b].data(), data.items);
    }
    data.refs.assign(data.batches, std::vector<double>(data.items));
    for (U b = 0; b < data.batches; ++b) {
        read_raw(data.refs[b].data(), data.items);
    }

    U y_len = 0;
    read_raw(&y_len, 1);
    read_raw(&data.y_mean, 1);
    read_raw(&data.y_std, 1);
    if (y_len > 0) {
        data.y_wh.resize(y_len);
        read_raw(data.y_wh.data(), y_len);
    }
    return data;
}

inline std::vector<std::map<U, lbcrypto::Plaintext>> build_masks(
    const lbcrypto::CryptoContext<lbcrypto::DCRTPoly>& cc,
    const WorkloadData& data,
    const std::vector<U>& layout) {
    std::vector<std::map<U, lbcrypto::Plaintext>> tables(data.stages);
    for (U j = 0; j < data.stages; ++j) {
        std::map<U, std::vector<double>> accum;
        const auto& st = data.terms[j];
        for (std::size_t k = 0; k < st.edges.size(); ++k) {
            const U dst_slot = layout[st.edges[k].dst];
            const U src_slot = layout[st.edges[k].src];
            const U shift = (src_slot + data.slots - dst_slot) % data.slots;
            auto it = accum.find(shift);
            if (it == accum.end()) {
                it = accum.emplace(shift, std::vector<double>(data.slots, 0.0)).first;
            }
            it->second[dst_slot] += st.coeffs[k];
        }
        for (const auto& [shift, vec] : accum) {
            tables[j].emplace(shift, cc->MakeCKKSPackedPlaintext(vec));
        }
    }
    return tables;
}

inline std::vector<std::uint8_t> moon_peaks(const std::vector<std::vector<double>>& tiles) {
    constexpr std::size_t rows = 480;
    constexpr std::size_t cols = 124;
    std::vector<double> img(rows * cols, 0.0);
    for (std::size_t b = 0; b < 8; ++b) {
        for (std::size_t r = 0; r < 60; ++r) {
            for (std::size_t c = 0; c < 124; ++c) {
                img[(b * 60 + r) * cols + c] = tiles[b][(r + 2) * 128 + (c + 2)];
            }
        }
    }
    std::vector<std::uint8_t> out((rows - 2) * (cols - 2), 0);
    for (std::size_t r = 1; r + 1 < rows; ++r) {
        for (std::size_t c = 1; c + 1 < cols; ++c) {
            const double center = img[r * cols + c];
            double best = -1e300;
            for (int dr = -1; dr <= 1; ++dr) {
                for (int dc = -1; dc <= 1; ++dc) {
                    if (dr == 0 && dc == 0) continue;
                    best = std::max(best, img[(r + dr) * cols + (c + dc)]);
                }
            }
            if (center > 0.02 && center > best + 1e-6) {
                out[(r - 1) * (cols - 2) + (c - 1)] = 1;
            }
        }
    }
    return out;
}

inline double current_load() {
    double avg[1]{0.0};
    if (getloadavg(avg, 1) < 1) return 0.0;
    return avg[0];
}

inline long peak_rss_kib() {
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("getrusage failed");
    return usage.ru_maxrss;
}

inline void print_json_record(
    const std::string& app,
    const std::string& budget,
    const std::string& variant,
    const std::string& engine,
    const std::string& plan_mode,
    int block,
    U cap,
    const WorkloadData& data,
    double load,
    std::size_t keys,
    std::size_t rotations,
    bool hoisting,
    const std::string& plan_hash,
    const std::string& input_hash,
    const std::string& ref_hash,
    std::int64_t read_ns,
    std::int64_t context_ns,
    std::int64_t keygen_ns,
    std::int64_t masks_ns,
    std::int64_t post_ns,
    const std::vector<QueryRecord>& queries,
    long peak_kib,
    std::size_t key_bytes,
    int peak_count,
    double mae_log,
    double mae_wh) {
    std::cout << std::setprecision(17);
    std::cout << "{"
              << "\"app\":\"" << app << "\","
              << "\"budget\":\"" << budget << "\","
              << "\"variant\":\"" << variant << "\","
              << "\"engine\":\"" << engine << "\","
              << "\"plan_mode\":\"" << plan_mode << "\","
              << "\"block\":" << block << ","
              << "\"cap\":" << cap << ","
              << "\"slots\":" << data.slots << ","
              << "\"depth\":" << data.depth << ","
              << "\"load\":" << load << ","
              << "\"keys\":" << keys << ","
              << "\"rotations\":" << rotations << ","
              << "\"hoisting\":" << (hoisting ? "true" : "false") << ","
              << "\"plan_hash\":\"" << plan_hash << "\","
              << "\"input_hash\":\"" << input_hash << "\","
              << "\"ref_hash\":\"" << ref_hash << "\","
              << "\"read_ns\":" << read_ns << ","
              << "\"context_ns\":" << context_ns << ","
              << "\"keygen_ns\":" << keygen_ns << ","
              << "\"masks_ns\":" << masks_ns << ","
              << "\"post_ns\":" << post_ns << ","
              << "\"queries\":[";
    for (std::size_t i = 0; i < queries.size(); ++i) {
        if (i) std::cout << ",";
        const auto& q = queries[i];
        std::cout << "{"
                  << "\"enc_ns\":" << q.enc_ns << ","
                  << "\"eval_ns\":" << q.eval_ns << ","
                  << "\"dec_ns\":" << q.dec_ns << ","
                  << "\"ordinary\":" << q.ordinary << ","
                  << "\"shared\":" << q.shared << ","
                  << "\"branches\":" << q.branches << ","
                  << "\"error\":" << q.error
                  << "}";
    }
    std::cout << "],"
              << "\"peak_kib\":" << peak_kib << ","
              << "\"key_bytes\":" << key_bytes;
    if (app == "moon") {
        std::cout << ",\"peaks\":" << peak_count;
    } else {
        std::cout << ",\"mae_log\":" << mae_log << ",\"mae_wh\":" << mae_wh;
    }
    std::cout << "}\n";
}

}
