#pragma once

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <map>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <sys/resource.h>
#include <vector>

namespace bench {

using Clock = std::chrono::steady_clock;
using U = std::uint64_t;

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

struct CliArgs {
    std::string app;
    std::string plan;
    std::string data;
    int block = -1;
    std::string budget;
    std::string mode;
    std::string out;
};

struct SessionRecord {
    std::string backend;
    std::string app;
    std::string budget;
    std::string mode;
    int block = 0;
    std::string plan_hash;
    U slots = 0;
    std::size_t keys = 0;
    std::size_t rotations = 0;
    std::int64_t read_ns = 0;
    std::int64_t context_ns = 0;
    std::int64_t keygen_ns = 0;
    std::int64_t mask_ns = 0;
    std::int64_t enc_ns = 0;
    std::int64_t eval_ns = 0;
    std::int64_t dec_ns = 0;
    std::int64_t q1_ns = 0;
    std::int64_t total_ns = 0;
    std::int64_t peak_kib = 0;
    std::int64_t key_bytes = 0;
    double max_abs_error = 0.0;
    int queries = 0;
};

inline std::int64_t ns_between(Clock::time_point a, Clock::time_point b) {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(b - a).count();
}

inline CliArgs parse_cli(int argc, char** argv) {
    CliArgs args;
    for (int i = 1; i < argc; ++i) {
        const std::string_view flag(argv[i]);
        if (i + 1 >= argc) {
            throw std::invalid_argument("missing value for flag: " + std::string(flag));
        }
        const std::string val(argv[++i]);
        if (flag == "--app") {
            args.app = val;
        } else if (flag == "--plan") {
            args.plan = val;
        } else if (flag == "--data") {
            args.data = val;
        } else if (flag == "--block") {
            args.block = std::stoi(val);
        } else if (flag == "--budget") {
            args.budget = val;
        } else if (flag == "--mode") {
            args.mode = val;
        } else if (flag == "--out") {
            args.out = val;
        } else {
            throw std::invalid_argument("unknown flag: " + std::string(flag));
        }
    }
    if (args.app != "moon" && args.app != "energy") {
        throw std::invalid_argument("--app must be moon or energy");
    }
    if (args.budget != "wide" && args.budget != "tight") {
        throw std::invalid_argument("--budget must be wide or tight");
    }
    if (args.mode != "hoisted" && args.mode != "fast") {
        throw std::invalid_argument("--mode must be hoisted or fast");
    }
    if (args.plan.empty() || args.data.empty() || args.out.empty() || args.block < 0) {
        throw std::invalid_argument(
            "required: --app --plan --data --block --budget --mode --out");
    }
    return args;
}

inline std::string read_file_bytes(const std::string& path) {
    std::ifstream in(path, std::ios::binary);
    if (!in) throw std::runtime_error("cannot open file: " + path);
    std::ostringstream oss;
    oss << in.rdbuf();
    return oss.str();
}

inline std::string sha256_hex(std::string_view input) {
    static constexpr std::array<std::uint32_t, 64> K{
        0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u, 0x3956c25bu, 0x59f111f1u, 0x923f82a4u, 0xab1c5ed5u,
        0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u, 0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u,
        0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu, 0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau,
        0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u, 0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u,
        0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u, 0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u,
        0xa2bfe8a1u, 0xa81a664bu, 0xc24b8b70u, 0xc76c51a3u, 0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
        0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u, 0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u,
        0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u, 0x90befffau, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u,
    };
    auto rotr = [](std::uint32_t x, unsigned n) { return (x >> n) | (x << (32 - n)); };

    std::vector<std::uint8_t> buf(input.begin(), input.end());
    const std::uint64_t bit_len = static_cast<std::uint64_t>(buf.size()) * 8u;
    buf.push_back(0x80u);
    while ((buf.size() % 64u) != 56u) {
        buf.push_back(0x00u);
    }
    for (int i = 7; i >= 0; --i) {
        buf.push_back(static_cast<std::uint8_t>((bit_len >> (i * 8)) & 0xffu));
    }

    std::array<std::uint32_t, 8> h{
        0x6a09e667u, 0xbb67ae85u, 0x3c6ef372u, 0xa54ff53au,
        0x510e527fu, 0x9b05688cu, 0x1f83d9abu, 0x5be0cd19u,
    };

    for (std::size_t off = 0; off < buf.size(); off += 64u) {
        std::array<std::uint32_t, 64> w{};
        for (int i = 0; i < 16; ++i) {
            const std::size_t p = off + static_cast<std::size_t>(i) * 4u;
            w[i] = (std::uint32_t(buf[p]) << 24) | (std::uint32_t(buf[p + 1]) << 16) |
                   (std::uint32_t(buf[p + 2]) << 8) | std::uint32_t(buf[p + 3]);
        }
        for (int i = 16; i < 64; ++i) {
            const std::uint32_t s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >> 3);
            const std::uint32_t s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16] + s0 + w[i - 7] + s1;
        }
        std::uint32_t a = h[0], b = h[1], c = h[2], d = h[3];
        std::uint32_t e = h[4], f = h[5], g = h[6], hh = h[7];
        for (int i = 0; i < 64; ++i) {
            const std::uint32_t S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
            const std::uint32_t ch = (e & f) ^ ((~e) & g);
            const std::uint32_t t1 = hh + S1 + ch + K[i] + w[i];
            const std::uint32_t S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
            const std::uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
            const std::uint32_t t2 = S0 + maj;
            hh = g;
            g = f;
            f = e;
            e = d + t1;
            d = c;
            c = b;
            b = a;
            a = t1 + t2;
        }
        h[0] += a;
        h[1] += b;
        h[2] += c;
        h[3] += d;
        h[4] += e;
        h[5] += f;
        h[6] += g;
        h[7] += hh;
    }

    static constexpr char hex[] = "0123456789abcdef";
    std::string out(64, '0');
    for (int i = 0; i < 8; ++i) {
        for (int j = 0; j < 8; ++j) {
            out[i * 8 + j] = hex[(h[i] >> ((7 - j) * 4)) & 0xfu];
        }
    }
    return out;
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

inline std::int64_t peak_rss_kib() {
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) != 0) {
        throw std::runtime_error("getrusage failed");
    }
    return static_cast<std::int64_t>(usage.ru_maxrss);
}

inline double max_abs_error(
    const std::vector<double>& decoded,
    const std::vector<double>& ref_items,
    const std::vector<U>& layout,
    U slots,
    U items) {
    if (decoded.size() != slots) {
        throw std::runtime_error("decoded slot count mismatch");
    }
    std::vector<double> truth(slots, 0.0);
    for (U i = 0; i < items; ++i) {
        truth[layout[i]] = ref_items[i];
    }
    double worst = 0.0;
    for (U s = 0; s < slots; ++s) {
        worst = std::max(worst, std::abs(decoded[s] - truth[s]));
    }
    return worst;
}

inline void write_session_json(const std::string& path, const SessionRecord& r) {
    std::ostringstream out;
    out << std::setprecision(17);
    out << "{"
        << "\"backend\":\"" << r.backend << "\","
        << "\"app\":\"" << r.app << "\","
        << "\"budget\":\"" << r.budget << "\","
        << "\"mode\":\"" << r.mode << "\","
        << "\"block\":" << r.block << ","
        << "\"plan_hash\":\"" << r.plan_hash << "\","
        << "\"slots\":" << r.slots << ","
        << "\"keys\":" << r.keys << ","
        << "\"rotations\":" << r.rotations << ","
        << "\"read_ns\":" << r.read_ns << ","
        << "\"context_ns\":" << r.context_ns << ","
        << "\"keygen_ns\":" << r.keygen_ns << ","
        << "\"mask_ns\":" << r.mask_ns << ","
        << "\"enc_ns\":" << r.enc_ns << ","
        << "\"eval_ns\":" << r.eval_ns << ","
        << "\"dec_ns\":" << r.dec_ns << ","
        << "\"q1_ns\":" << r.q1_ns << ","
        << "\"total_ns\":" << r.total_ns << ","
        << "\"peak_kib\":" << r.peak_kib << ","
        << "\"key_bytes\":" << r.key_bytes << ","
        << "\"max_abs_error\":" << r.max_abs_error << ","
        << "\"queries\":" << r.queries
        << "}\n";

    const std::string tmp_path = path + ".tmp";
    {
        std::ofstream f(tmp_path, std::ios::binary | std::ios::trunc);
        if (!f) throw std::runtime_error("cannot open output file: " + tmp_path);
        f << out.str();
        f.close();
        if (!f) throw std::runtime_error("failed writing output file: " + tmp_path);
    }
    if (std::rename(tmp_path.c_str(), path.c_str()) != 0) {
        throw std::runtime_error("failed renaming output file to: " + path);
    }
}

}
