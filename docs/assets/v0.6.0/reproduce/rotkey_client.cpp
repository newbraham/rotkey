#include "common.hpp"

#include <rotkey/openfhe.hpp>

#include <unordered_map>

using namespace lbcrypto;
using bench::Clock;
using bench::U;

int main(int argc, char** argv) {
    if (argc != 10) {
        std::cerr << "usage: rotkey_client APP BUDGET MODE BLOCK CAP WORKLOAD_BIN PLAN_JSON PLAN_HASH INPUT_REF_HASH\n";
        return 2;
    }
    const std::string app = argv[1];
    const std::string budget = argv[2];
    const std::string mode = argv[3];
    const int block = std::stoi(argv[4]);
    const U cap = std::stoull(argv[5]);
    const std::string workload_path = argv[6];
    const std::string plan_path = argv[7];
    const std::string plan_hash = argv[8];
    const std::string hashes = argv[9];
    const auto sep = hashes.find(':');
    const std::string input_hash = hashes.substr(0, sep);
    const std::string ref_hash = hashes.substr(sep + 1);

    const double load = bench::current_load();
    const auto data = bench::load_workload_bin(workload_path);

    rotkey::Workload w{data.slots, data.items, {}, {}};
    w.stages.resize(data.stages);
    for (U j = 0; j < data.stages; ++j) {
        w.stages[j].reserve(data.terms[j].edges.size());
        for (const auto& edge : data.terms[j].edges) {
            w.stages[j].push_back(rotkey::Edge{edge.dst, edge.src});
        }
    }

    const auto t_read0 = Clock::now();
    const auto plan = rotkey::load(plan_path);
    rotkey::check_workload(plan, w);
    const auto t_read1 = Clock::now();

    std::size_t rotations_total = 0;
    U ordinary_per_query = 0;
    U shared_per_query = 0;
    U branches_per_query = 0;
    for (const auto& st : plan.stages) {
        rotations_total += st.steps.size();
        std::unordered_map<U, U> uses;
        for (const auto& step : st.steps) {
            uses[step.parent] += 1;
        }
        for (const auto& entry : uses) {
            const auto cnt = entry.second;
            if (plan.hoisting && cnt > 1) {
                branches_per_query += 1;
                shared_per_query += cnt;
            } else {
                ordinary_per_query += cnt;
            }
        }
    }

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

    const auto indices = rotkey::openfhe::rotation_indices(plan);
    if (!indices.empty()) {
        cc->EvalRotateKeyGen(kp.secretKey, indices);
    }
    const auto t_kg1 = Clock::now();

    const auto tables = bench::build_masks(cc, data, plan.layout);
    const auto t_masks1 = Clock::now();

    if (cc->GetRingDimension() != 2 * data.slots || cc->GetEncodingParams()->GetBatchSize() != data.slots) {
        throw std::runtime_error("context mismatch");
    }

    std::vector<bench::QueryRecord> records;
    records.reserve(data.batches);
    std::vector<std::vector<double>> answers(data.batches, std::vector<double>(data.items, 0.0));
    std::vector<double> buf(data.slots, 0.0);

    for (U b = 0; b < data.batches; ++b) {
        const auto t0 = Clock::now();
        std::fill(buf.begin(), buf.end(), 0.0);
        for (U i = 0; i < data.items; ++i) {
            buf[plan.layout[i]] = data.inputs[b][i];
        }
        auto ct = cc->Encrypt(kp.publicKey, cc->MakeCKKSPackedPlaintext(buf));
        const auto t1 = Clock::now();

        for (U j = 0; j < data.stages; ++j) {
            if (j > 0) {
                ct = cc->EvalSquare(ct);
            }
            const auto outputs = rotkey::openfhe::execute_stage(plan, j, ct);
            if (outputs.size() != tables[j].size()) {
                throw std::runtime_error("stage output count mismatch");
            }
            bench::Ciphertext acc;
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
        if (values.size() != data.slots) {
            throw std::runtime_error("short decode");
        }
        for (U i = 0; i < data.items; ++i) {
            answers[b][i] = values[plan.layout[i]];
        }
        const auto t3 = Clock::now();

        std::vector<double> truth(data.slots, 0.0);
        for (U i = 0; i < data.items; ++i) {
            truth[plan.layout[i]] = data.refs[b][i];
        }
        double max_err = 0.0;
        for (U s = 0; s < data.slots; ++s) {
            max_err = std::max(max_err, std::abs(values[s] - truth[s]));
        }
        if (!(max_err < 1e-5)) {
            throw std::runtime_error("decryption error exceeded 1e-5");
        }
        records.push_back(bench::QueryRecord{
            bench::ns_between(t0, t1),
            bench::ns_between(t1, t2),
            bench::ns_between(t2, t3),
            ordinary_per_query,
            shared_per_query,
            branches_per_query,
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
        const auto ref_peaks = bench::moon_peaks(data.refs);
        if (found != ref_peaks) {
            throw std::runtime_error("moon peak map mismatch");
        }
        for (auto v : found) peak_count += v;
        const auto post_ns = bench::ns_between(t_post0, t_post1);
        const long rss_kib = bench::peak_rss_kib();
        std::ostringstream oss(std::ios::binary);
        if (!cc->SerializeEvalAutomorphismKey(oss, SerType::BINARY, kp.secretKey->GetKeyTag())) {
            throw std::runtime_error("key serialization failed");
        }
        const std::size_t key_bytes = oss.str().size();
        bench::print_json_record(
            app, budget, "rotkey-cpp-" + mode, "cpp", mode, block, cap, data, load,
            plan.keys.size(), rotations_total, plan.hoisting, plan_hash, input_hash, ref_hash,
            bench::ns_between(t_read0, t_read1),
            bench::ns_between(t_ctx0, t_ctx1),
            bench::ns_between(t_ctx1, t_kg1),
            bench::ns_between(t_kg1, t_masks1),
            post_ns, records, rss_kib, key_bytes, peak_count, mae_log, mae_wh);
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
    const double ref_mae_log = ref_sum_log / static_cast<double>(n_rows);
    if (std::abs(mae_log - ref_mae_log) >= 1e-8) {
        throw std::runtime_error("energy MAE mismatch");
    }

    const long rss_kib = bench::peak_rss_kib();
    std::ostringstream oss(std::ios::binary);
    if (!cc->SerializeEvalAutomorphismKey(oss, SerType::BINARY, kp.secretKey->GetKeyTag())) {
        throw std::runtime_error("key serialization failed");
    }
    const std::size_t key_bytes = oss.str().size();
    bench::print_json_record(
        app, budget, "rotkey-cpp-" + mode, "cpp", mode, block, cap, data, load,
        plan.keys.size(), rotations_total, plan.hoisting, plan_hash, input_hash, ref_hash,
        bench::ns_between(t_read0, t_read1),
        bench::ns_between(t_ctx0, t_ctx1),
        bench::ns_between(t_ctx1, t_kg1),
        bench::ns_between(t_kg1, t_masks1),
        bench::ns_between(t_post0, t_post1),
        records, rss_kib, key_bytes, peak_count, mae_log, mae_wh);
    return 0;
}
