#include "common.hpp"

#include <deque>
#include <set>
#include <unordered_map>

using namespace lbcrypto;
using CT = bench::Ciphertext;
using bench::Clock;
using bench::U;

struct ManualStep {
    U child;
    U parent;
    std::int32_t key;
};

struct ManualStage {
    std::vector<U> offsets;
    std::vector<ManualStep> steps;
};

static std::int32_t signed_shift(U shift, U slots) {
    shift %= slots;
    return shift > slots / 2 ? static_cast<std::int32_t>(shift) - static_cast<std::int32_t>(slots)
                             : static_cast<std::int32_t>(shift);
}

static ManualStage build_bfs_stage(U slots, const std::vector<U>& offsets, const std::vector<std::int32_t>& keys) {
    std::set<U> allowed(offsets.begin(), offsets.end());
    allowed.insert(0);
    std::set<U> seen{0};
    std::deque<U> q{0};
    ManualStage stage{offsets, {}};
    while (seen.size() < allowed.size() && !q.empty()) {
        const U parent = q.front();
        q.pop_front();
        for (std::int32_t key : keys) {
            const U child = static_cast<U>((static_cast<std::int64_t>(parent) + key + static_cast<std::int64_t>(slots)) % static_cast<std::int64_t>(slots));
            if (allowed.count(child) && !seen.count(child)) {
                seen.insert(child);
                stage.steps.push_back(ManualStep{child, parent, key});
                q.push_back(child);
            }
        }
    }
    if (seen != allowed) {
        throw std::runtime_error("manual BFS failed to reach all targets");
    }
    return stage;
}

static std::map<U, CT> run_manual_stage(
    const CryptoContext<DCRTPoly>& cc,
    const ManualStage& stage,
    const CT& input,
    U& ordinary,
    U& shared,
    U& branches) {
    std::unordered_map<U, U> uses;
    for (const auto& step : stage.steps) {
        uses[step.parent] += 1;
    }
    std::set<U> wanted(stage.offsets.begin(), stage.offsets.end());
    std::unordered_map<U, CT> live;
    live.emplace(0, input);
    std::unordered_map<U, std::shared_ptr<std::vector<DCRTPoly>>> digits;
    std::map<U, CT> out;
    if (wanted.count(0)) {
        out.emplace(0, input);
    }
    const std::int64_t period = static_cast<std::int64_t>(cc->GetRingDimension() / 2);
    for (const auto& step : stage.steps) {
        auto& remaining = uses.at(step.parent);
        if (remaining > 1 && !digits.count(step.parent)) {
            digits.emplace(step.parent, cc->EvalFastRotationPrecompute(live.at(step.parent)));
            branches += 1;
        }
        CT rotated;
        auto dit = digits.find(step.parent);
        if (dit != digits.end()) {
            const auto idx = static_cast<std::uint32_t>((step.key % period + period) % period);
            rotated = cc->EvalFastRotation(live.at(step.parent), idx, dit->second);
            shared += 1;
        } else {
            rotated = cc->EvalRotate(live.at(step.parent), step.key);
            ordinary += 1;
        }
        remaining -= 1;
        if (remaining == 0) {
            live.erase(step.parent);
            digits.erase(step.parent);
        }
        if (uses.count(step.child) && uses.at(step.child) > 0) {
            live.emplace(step.child, rotated);
        }
        if (wanted.count(step.child)) {
            out.emplace(step.child, std::move(rotated));
        }
    }
    return out;
}

int main(int argc, char** argv) {
    if (argc != 8) {
        std::cerr << "usage: manual_client APP BUDGET BLOCK CAP WORKLOAD_BIN PLAN_HASH INPUT_REF_HASH\n";
        return 2;
    }
    const std::string app = argv[1];
    const std::string budget = argv[2];
    const int block = std::stoi(argv[3]);
    const U cap = std::stoull(argv[4]);
    const std::string workload_path = argv[5];
    const std::string plan_hash = argv[6];
    const std::string hashes = argv[7];
    const auto sep = hashes.find(':');
    const std::string input_hash = hashes.substr(0, sep);
    const std::string ref_hash = hashes.substr(sep + 1);

    const double load = bench::current_load();
    const auto data = bench::load_workload_bin(workload_path);

    std::vector<U> layout(data.items);
    for (U i = 0; i < data.items; ++i) layout[i] = i;

    std::vector<std::vector<U>> stage_offsets(data.stages);
    for (U j = 0; j < data.stages; ++j) {
        std::set<U> uniq;
        for (const auto& edge : data.terms[j].edges) {
            uniq.insert((layout[edge.src] + data.slots - layout[edge.dst]) % data.slots);
        }
        stage_offsets[j].assign(uniq.begin(), uniq.end());
    }

    std::vector<std::int32_t> keys;
    std::vector<ManualStage> stages;
    if (budget == "wide") {
        std::set<std::int32_t> key_set;
        for (U j = 0; j < data.stages; ++j) {
            ManualStage st{stage_offsets[j], {}};
            for (U off : stage_offsets[j]) {
                if (off == 0) continue;
                const auto k = signed_shift(off, data.slots);
                key_set.insert(k);
                st.steps.push_back(ManualStep{off, 0, k});
            }
            stages.push_back(std::move(st));
        }
        keys.assign(key_set.begin(), key_set.end());
    } else if (app == "moon") {
        keys = {-128, -1, 1, 128};
        for (U j = 0; j < data.stages; ++j) {
            stages.push_back(build_bfs_stage(data.slots, stage_offsets[j], keys));
        }
    } else if (app == "energy") {
        keys = {-5, -1, 1, 5, 10};
        for (U j = 0; j < data.stages; ++j) {
            stages.push_back(build_bfs_stage(data.slots, stage_offsets[j], keys));
        }
    } else {
        throw std::runtime_error("unknown application: " + app);
    }

    std::size_t rotations_total = 0;
    for (const auto& st : stages) rotations_total += st.steps.size();

    const auto t_ctx0 = Clock::now();
    CCParams<CryptoContextCKKSRNS> params;
    params.SetSecurityLevel(HEStd_128_classic);
    params.SetKeySwitchTechnique(HYBRID);
    params.SetScalingTechnique(FLEXIBLEAUTOEXT);
    params.SetScalingModSize(50);
    params.SetFirstModSize(60);
    params.SetBatchSize(static_cast<std::uint32_t>(data.slots));
    params.SetMultiplicativeDepth(static_cast<std::uint32_t>(data.depth));
    params.SetRingDim(static_cast<std::uint32_t>(2 * data.slots));
    const auto cc = GenCryptoContext(params);
    cc->Enable(PKE);
    cc->Enable(KEYSWITCH);
    cc->Enable(LEVELEDSHE);
    const auto kp = cc->KeyGen();
    if (data.stages > 1) {
        cc->EvalMultKeyGen(kp.secretKey);
    }
    const auto t_ctx1 = Clock::now();

    if (!keys.empty()) {
        cc->EvalRotateKeyGen(kp.secretKey, keys);
    }
    const auto t_kg1 = Clock::now();

    const auto tables = bench::build_masks(cc, data, layout);
    const auto t_masks1 = Clock::now();

    std::vector<bench::QueryRecord> records;
    records.reserve(data.batches);
    std::vector<std::vector<double>> answers(data.batches, std::vector<double>(data.items, 0.0));
    std::vector<double> buf(data.slots, 0.0);

    for (U b = 0; b < data.batches; ++b) {
        const auto t0 = Clock::now();
        std::fill(buf.begin(), buf.end(), 0.0);
        for (U i = 0; i < data.items; ++i) {
            buf[layout[i]] = data.inputs[b][i];
        }
        auto ct = cc->Encrypt(kp.publicKey, cc->MakeCKKSPackedPlaintext(buf));
        const auto t1 = Clock::now();

        U ordinary = 0;
        U shared = 0;
        U branches = 0;
        for (U j = 0; j < data.stages; ++j) {
            if (j > 0) {
                ct = cc->EvalSquare(ct);
            }
            const auto outputs = run_manual_stage(cc, stages[j], ct, ordinary, shared, branches);
            if (outputs.size() != tables[j].size()) {
                throw std::runtime_error("manual stage output count mismatch");
            }
            CT acc;
            for (const auto& [shift, mask] : tables[j]) {
                auto product = cc->EvalMult(outputs.at(shift), mask);
                acc = acc ? cc->EvalAdd(acc, product) : product;
            }
            ct = acc;
        }
        const auto t2 = Clock::now();

        Plaintext pt;
        cc->Decrypt(kp.secretKey, ct, &pt);
        pt->SetLength(data.slots);
        const auto values = pt->GetRealPackedValue();
        for (U i = 0; i < data.items; ++i) {
            answers[b][i] = values[layout[i]];
        }
        const auto t3 = Clock::now();

        std::vector<double> truth(data.slots, 0.0);
        for (U i = 0; i < data.items; ++i) {
            truth[layout[i]] = data.refs[b][i];
        }
        double max_err = 0.0;
        for (U s = 0; s < data.slots; ++s) {
            max_err = std::max(max_err, std::abs(values[s] - truth[s]));
        }
        if (!(max_err < 1e-5) || ordinary + shared != rotations_total) {
            throw std::runtime_error("manual verification failed");
        }
        records.push_back(bench::QueryRecord{
            bench::ns_between(t0, t1),
            bench::ns_between(t1, t2),
            bench::ns_between(t2, t3),
            ordinary,
            shared,
            branches,
            max_err,
        });
    }

    const auto t_post0 = Clock::now();
    int peak_count = 0;
    double mae_log = 0.0;
    double mae_wh = 0.0;
    if (app == "moon") {
        const auto found = bench::moon_peaks(answers);
        const auto t_post1 = Clock::now();
        if (found != bench::moon_peaks(data.refs)) {
            throw std::runtime_error("manual moon peak mismatch");
        }
        for (auto v : found) peak_count += v;
        const long rss_kib = bench::peak_rss_kib();
        std::ostringstream oss(std::ios::binary);
        if (!cc->SerializeEvalAutomorphismKey(oss, SerType::BINARY, kp.secretKey->GetKeyTag())) {
            throw std::runtime_error("key serialization failed");
        }
        bench::print_json_record(
            app, budget, "manual-cpp", "cpp", "manual", block, cap, data, load,
            keys.size(), rotations_total, true, plan_hash, input_hash, ref_hash,
            0, bench::ns_between(t_ctx0, t_ctx1), bench::ns_between(t_ctx1, t_kg1),
            bench::ns_between(t_kg1, t_masks1), bench::ns_between(t_post0, t_post1),
            records, rss_kib, oss.str().size(), peak_count, mae_log, mae_wh);
        return 0;
    }

    double sum_log = 0.0;
    double sum_wh = 0.0;
    const std::size_t n_rows = data.y_wh.size();
    for (std::size_t r = 0; r < n_rows; ++r) {
        const std::size_t b = r / 512;
        const std::size_t local = r % 512;
        const double pred_log = answers[b][local * 32] * data.y_std + data.y_mean;
        sum_log += std::abs(pred_log - std::log1p(data.y_wh[r]));
        const double clipped = std::clamp(pred_log, 0.0, 10.0);
        sum_wh += std::abs(std::expm1(clipped) - data.y_wh[r]);
    }
    mae_log = sum_log / static_cast<double>(n_rows);
    mae_wh = sum_wh / static_cast<double>(n_rows);
    const auto t_post1 = Clock::now();

    double ref_sum_log = 0.0;
    for (std::size_t r = 0; r < n_rows; ++r) {
        const std::size_t b = r / 512;
        const std::size_t local = r % 512;
        const double ref_log = data.refs[b][local * 32] * data.y_std + data.y_mean;
        ref_sum_log += std::abs(ref_log - std::log1p(data.y_wh[r]));
    }
    if (std::abs(mae_log - ref_sum_log / static_cast<double>(n_rows)) >= 1e-8) {
        throw std::runtime_error("manual energy MAE mismatch");
    }

    const long rss_kib = bench::peak_rss_kib();
    std::ostringstream oss(std::ios::binary);
    if (!cc->SerializeEvalAutomorphismKey(oss, SerType::BINARY, kp.secretKey->GetKeyTag())) {
        throw std::runtime_error("key serialization failed");
    }
    bench::print_json_record(
        app, budget, "manual-cpp", "cpp", "manual", block, cap, data, load,
        keys.size(), rotations_total, true, plan_hash, input_hash, ref_hash,
        0, bench::ns_between(t_ctx0, t_ctx1), bench::ns_between(t_ctx1, t_kg1),
        bench::ns_between(t_kg1, t_masks1), bench::ns_between(t_post0, t_post1),
        records, rss_kib, oss.str().size(), peak_count, mae_log, mae_wh);
    return 0;
}
