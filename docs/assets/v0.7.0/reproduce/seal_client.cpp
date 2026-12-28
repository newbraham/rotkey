#include "common.hpp"

#include <rotkey/seal.hpp>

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

    const std::size_t poly_modulus_degree = static_cast<std::size_t>(2 * data.slots);
    const double scale = std::pow(2.0, 50);
    std::vector<int> mod_bits;
    if (args.app == "moon") {
        mod_bits = {60, 50, 50, 60};
    } else {
        mod_bits = {60, 50, 50, 50, 60};
    }

    const auto t_ctx0 = Clock::now();
    ::seal::EncryptionParameters parms(::seal::scheme_type::ckks);
    parms.set_poly_modulus_degree(poly_modulus_degree);
    parms.set_coeff_modulus(::seal::CoeffModulus::Create(poly_modulus_degree, mod_bits));
    const ::seal::SEALContext context(parms);
    ::seal::KeyGenerator keygen(context);
    const auto secret_key = keygen.secret_key();
    ::seal::PublicKey public_key;
    keygen.create_public_key(public_key);
    ::seal::RelinKeys relin_keys;
    if (data.stages > 1) {
        keygen.create_relin_keys(relin_keys);
    }
    ::seal::Encryptor encryptor(context, public_key);
    ::seal::Evaluator evaluator(context);
    ::seal::Decryptor decryptor(context, secret_key);
    ::seal::CKKSEncoder encoder(context);
    const auto t_ctx1 = Clock::now();

    const auto steps = rotkey::seal::rotation_steps(plan);
    ::seal::GaloisKeys galois_keys;
    if (!steps.empty()) {
        keygen.create_galois_keys(steps, galois_keys);
    }
    const auto t_kg1 = Clock::now();

    const auto first_cd = context.first_context_data();
    if (!first_cd) {
        throw std::runtime_error("missing first SEAL context data");
    }
    std::vector<::seal::parms_id_type> stage_parms(data.stages);
    stage_parms[0] = first_cd->parms_id();
    for (U j = 1; j < data.stages; ++j) {
        // Two rescales between stages: one after stage linear multiply_plain,
        // one after square + relinearize.
        auto cd = context.get_context_data(stage_parms[j - 1]);
        if (!cd || !cd->next_context_data() || !cd->next_context_data()->next_context_data()) {
            throw std::runtime_error("insufficient modulus chain depth for multi-stage SEAL workload");
        }
        stage_parms[j] = cd->next_context_data()->next_context_data()->parms_id();
    }

    std::vector<std::map<U, ::seal::Plaintext>> masks(data.stages);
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
        masks[j] = rotkey::seal::encode_stage_masks(
            context, encoder, plan, j, weighted, stage_parms[j], scale);
    }
    const auto t_mask1 = Clock::now();

    if (encoder.slot_count() != data.slots) {
        throw std::runtime_error("SEAL encoder slot count mismatch");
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
        ::seal::Plaintext input_pt;
        encoder.encode(buf, scale, input_pt);
        ::seal::Ciphertext ct;
        encryptor.encrypt(input_pt, ct);
        const auto t1 = Clock::now();

        for (U j = 0; j < data.stages; ++j) {
            if (j > 0) {
                evaluator.rescale_to_next_inplace(ct);
                ct.scale() = scale;
                evaluator.square_inplace(ct);
                evaluator.relinearize_inplace(ct, relin_keys);
                evaluator.rescale_to_next_inplace(ct);
                ct.scale() = scale;
            }
            ct = rotkey::seal::apply_linear_stage(
                context, evaluator, galois_keys, plan, j, ct, masks[j]);
        }
        const auto t2 = Clock::now();

        ::seal::Plaintext out_pt;
        decryptor.decrypt(ct, out_pt);
        std::vector<double> values;
        encoder.decode(out_pt, values);
        const auto t3 = Clock::now();

        const double err = bench::max_abs_error(values, data.refs[b], plan.layout, data.slots, data.items);
        if (!(err < 1e-5)) {
            throw std::runtime_error("SEAL decryption error exceeded 1e-5: " + std::to_string(err));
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

    std::int64_t key_bytes = 0;
    if (!steps.empty()) {
        std::ostringstream oss(std::ios::binary);
        key_bytes = static_cast<std::int64_t>(galois_keys.save(oss));
    }

    const std::int64_t read_ns = bench::ns_between(t_read0, t_read1);
    const std::int64_t context_ns = bench::ns_between(t_ctx0, t_ctx1);
    const std::int64_t keygen_ns = bench::ns_between(t_ctx1, t_kg1);
    const std::int64_t mask_ns = bench::ns_between(t_kg1, t_mask1);
    const std::int64_t setup_ns = read_ns + context_ns + keygen_ns + mask_ns;

    bench::SessionRecord rec;
    rec.backend = "seal";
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
