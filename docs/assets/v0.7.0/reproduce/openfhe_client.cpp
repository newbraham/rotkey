#include "common.hpp"

#include <openfhe.h>
#include <key/key-ser.h>
#include <scheme/ckksrns/ckksrns-ser.h>

#include <rotkey/openfhe.hpp>

using namespace lbcrypto;
using bench::Clock;
using bench::U;

int main(int argc, char** argv) {
    const auto args = bench::parse_cli(argc, argv);
    const auto data = bench::load_workload_bin(args.data);

    rotkey::Workload w{data.slots, data.items, {}, {}};
    w.stages.resize(data.stages);
    for (U j = 0; j < data.stages; ++j) {
        w.stages[j].reserve(data.terms[j].edges.size());
        for (const auto& edge : data.terms[j].edges) {
            w.stages[j].push_back(rotkey::Edge{edge.dst, edge.src});
        }
    }

    const auto t_read0 = Clock::now();
    const std::string raw_plan = bench::read_file_bytes(args.plan);
    const std::string plan_hash = bench::sha256_hex(raw_plan);
    const auto plan = rotkey::parse_plan(raw_plan);
    rotkey::check_workload(plan, w);
    const auto t_read1 = Clock::now();

    if (plan.hoisting != (args.mode == "hoisted")) {
        throw std::runtime_error("plan hoisting flag does not match --mode");
    }

    std::size_t rotations_total = 0;
    for (const auto& st : plan.stages) {
        rotations_total += st.steps.size();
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

    std::vector<std::map<U, Plaintext>> masks(data.stages);
    for (U j = 0; j < data.stages; ++j) {
        std::vector<rotkey::WeightedEdge> weighted;
        weighted.reserve(data.terms[j].edges.size());
        for (std::size_t k = 0; k < data.terms[j].edges.size(); ++k) {
            weighted.push_back(rotkey::WeightedEdge{
                data.terms[j].edges[k].dst,
                data.terms[j].edges[k].src,
                data.terms[j].coeffs[k],
            });
        }
        masks[j] = rotkey::openfhe::encode_stage_masks(cc, plan, j, weighted);
    }
    const auto t_mask1 = Clock::now();

    if (cc->GetRingDimension() != 2 * data.slots ||
        cc->GetEncodingParams()->GetBatchSize() != data.slots) {
        throw std::runtime_error("OpenFHE context dimension mismatch");
    }

    std::int64_t enc_ns = 0;
    std::int64_t eval_ns = 0;
    std::int64_t dec_ns = 0;
    std::int64_t q0_ns = 0;
    double worst_error = 0.0;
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
            ct = rotkey::openfhe::apply_linear_stage(plan, j, ct, masks[j]);
        }
        const auto t2 = Clock::now();

        Plaintext pt;
        cc->Decrypt(kp.secretKey, ct, &pt);
        pt->SetLength(data.slots);
        const auto values = pt->GetRealPackedValue();
        const auto t3 = Clock::now();

        const double err = bench::max_abs_error(values, data.refs[b], plan.layout, data.slots, data.items);
        if (!(err < 1e-5)) {
            throw std::runtime_error("OpenFHE decryption error exceeded 1e-5: " + std::to_string(err));
        }
        worst_error = std::max(worst_error, err);

        const auto e = bench::ns_between(t0, t1);
        const auto v = bench::ns_between(t1, t2);
        const auto d = bench::ns_between(t2, t3);
        enc_ns += e;
        eval_ns += v;
        dec_ns += d;
        if (b == 0) {
            q0_ns = e + v + d;
        }
    }

    const std::int64_t peak_kib = bench::peak_rss_kib();

    std::ostringstream oss(std::ios::binary);
    if (!cc->SerializeEvalAutomorphismKey(oss, SerType::BINARY, kp.secretKey->GetKeyTag())) {
        throw std::runtime_error("OpenFHE automorphism key serialization failed");
    }
    const std::int64_t key_bytes = static_cast<std::int64_t>(oss.str().size());

    const std::int64_t read_ns = bench::ns_between(t_read0, t_read1);
    const std::int64_t context_ns = bench::ns_between(t_ctx0, t_ctx1);
    const std::int64_t keygen_ns = bench::ns_between(t_ctx1, t_kg1);
    const std::int64_t mask_ns = bench::ns_between(t_kg1, t_mask1);
    const std::int64_t setup_ns = read_ns + context_ns + keygen_ns + mask_ns;

    bench::SessionRecord rec;
    rec.backend = "openfhe";
    rec.app = args.app;
    rec.budget = args.budget;
    rec.mode = args.mode;
    rec.block = args.block;
    rec.plan_hash = plan_hash;
    rec.slots = data.slots;
    rec.keys = plan.keys.size();
    rec.rotations = rotations_total;
    rec.read_ns = read_ns;
    rec.context_ns = context_ns;
    rec.keygen_ns = keygen_ns;
    rec.mask_ns = mask_ns;
    rec.enc_ns = enc_ns;
    rec.eval_ns = eval_ns;
    rec.dec_ns = dec_ns;
    rec.q1_ns = setup_ns + q0_ns;
    rec.total_ns = setup_ns + enc_ns + eval_ns + dec_ns;
    rec.peak_kib = peak_kib;
    rec.key_bytes = key_bytes;
    rec.max_abs_error = worst_error;
    rec.queries = static_cast<int>(data.batches);
    bench::write_session_json(args.out, rec);
    return 0;
}
