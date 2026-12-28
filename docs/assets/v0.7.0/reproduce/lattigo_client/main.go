package main

import (
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"math"
	"math/bits"
	"os"
	"syscall"
	"time"

	"github.com/newbraham/rotkey/go/rotkey"
	"github.com/tuneinsight/lattigo/v6/core/rlwe"
	"github.com/tuneinsight/lattigo/v6/schemes/ckks"
)

type sparseEdge struct {
	dst uint64
	src uint64
}

type stageTerms struct {
	edges  []sparseEdge
	coeffs []float64
}

type workloadData struct {
	slots   uint64
	items   uint64
	depth   uint64
	batches uint64
	stages  uint64
	terms   []stageTerms
	inputs  [][]float64
	refs    [][]float64
}

type sessionRecord struct {
	Backend     string  `json:"backend"`
	App         string  `json:"app"`
	Budget      string  `json:"budget"`
	Mode        string  `json:"mode"`
	Block       int     `json:"block"`
	PlanHash    string  `json:"plan_hash"`
	Slots       uint64  `json:"slots"`
	Keys        int     `json:"keys"`
	Rotations   int     `json:"rotations"`
	ReadNs      int64   `json:"read_ns"`
	ContextNs   int64   `json:"context_ns"`
	KeygenNs    int64   `json:"keygen_ns"`
	MaskNs      int64   `json:"mask_ns"`
	EncNs       int64   `json:"enc_ns"`
	EvalNs      int64   `json:"eval_ns"`
	DecNs       int64   `json:"dec_ns"`
	Q1Ns        int64   `json:"q1_ns"`
	TotalNs     int64   `json:"total_ns"`
	PeakKiB     int64   `json:"peak_kib"`
	KeyBytes    int64   `json:"key_bytes"`
	MaxAbsError float64 `json:"max_abs_error"`
	Queries     int     `json:"queries"`
}

func loadWorkloadBin(path string) (workloadData, error) {
	f, err := os.Open(path)
	if err != nil {
		return workloadData{}, err
	}
	defer f.Close()

	var header [5]uint64
	if err := binary.Read(f, binary.LittleEndian, &header); err != nil {
		return workloadData{}, err
	}
	data := workloadData{
		slots:   header[0],
		items:   header[1],
		depth:   header[2],
		batches: header[3],
		stages:  header[4],
		terms:   make([]stageTerms, header[4]),
	}
	for j := uint64(0); j < data.stages; j++ {
		var count uint64
		if err := binary.Read(f, binary.LittleEndian, &count); err != nil {
			return workloadData{}, err
		}
		edges := make([]sparseEdge, count)
		for k := uint64(0); k < count; k++ {
			var pair [2]uint64
			if err := binary.Read(f, binary.LittleEndian, &pair); err != nil {
				return workloadData{}, err
			}
			edges[k] = sparseEdge{dst: pair[0], src: pair[1]}
		}
		coeffs := make([]float64, count)
		if err := binary.Read(f, binary.LittleEndian, coeffs); err != nil {
			return workloadData{}, err
		}
		data.terms[j] = stageTerms{edges: edges, coeffs: coeffs}
	}

	data.inputs = make([][]float64, data.batches)
	for b := uint64(0); b < data.batches; b++ {
		row := make([]float64, data.items)
		if err := binary.Read(f, binary.LittleEndian, row); err != nil {
			return workloadData{}, err
		}
		data.inputs[b] = row
	}
	data.refs = make([][]float64, data.batches)
	for b := uint64(0); b < data.batches; b++ {
		row := make([]float64, data.items)
		if err := binary.Read(f, binary.LittleEndian, row); err != nil {
			return workloadData{}, err
		}
		data.refs[b] = row
	}

	var yLen uint64
	if err := binary.Read(f, binary.LittleEndian, &yLen); err != nil {
		return workloadData{}, err
	}
	if _, err := io.CopyN(io.Discard, f, int64(2*8+yLen*8)); err != nil {
		return workloadData{}, err
	}
	return data, nil
}

func peakRSSKiB() (int64, error) {
	var ru syscall.Rusage
	if err := syscall.Getrusage(syscall.RUSAGE_SELF, &ru); err != nil {
		return 0, err
	}
	return int64(ru.Maxrss), nil
}

func maxAbsError(decoded, refItems []float64, layout []uint64, slots, items uint64) (float64, error) {
	if uint64(len(decoded)) != slots {
		return 0, fmt.Errorf("decoded slot count %d != %d", len(decoded), slots)
	}
	truth := make([]float64, slots)
	for i := uint64(0); i < items; i++ {
		truth[layout[i]] = refItems[i]
	}
	worst := 0.0
	for s := uint64(0); s < slots; s++ {
		d := math.Abs(decoded[s] - truth[s])
		if d > worst {
			worst = d
		}
	}
	return worst, nil
}

func writeJSONAtomic(path string, rec sessionRecord) error {
	payload, err := json.Marshal(rec)
	if err != nil {
		return err
	}
	payload = append(payload, '\n')
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, payload, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

func run() error {
	app := flag.String("app", "", "moon or energy")
	planPath := flag.String("plan", "", "path to rotkey.plan v1 JSON")
	dataPath := flag.String("data", "", "path to workload .bin file")
	block := flag.Int("block", -1, "block index")
	budget := flag.String("budget", "", "wide or tight")
	mode := flag.String("mode", "", "hoisted or fast")
	outPath := flag.String("out", "", "output JSON path")
	flag.Parse()

	if (*app != "moon" && *app != "energy") ||
		(*budget != "wide" && *budget != "tight") ||
		(*mode != "hoisted" && *mode != "fast") ||
		*planPath == "" || *dataPath == "" || *outPath == "" || *block < 0 {
		return fmt.Errorf("required: --app <moon|energy> --plan <path> --data <path> --block <int> --budget <wide|tight> --mode <hoisted|fast> --out <json_path>")
	}

	data, err := loadWorkloadBin(*dataPath)
	if err != nil {
		return err
	}

	w := rotkey.Workload{
		Slots:  data.slots,
		Items:  data.items,
		Stages: make([][]rotkey.Edge, data.stages),
	}
	for j := uint64(0); j < data.stages; j++ {
		stage := make([]rotkey.Edge, len(data.terms[j].edges))
		for k, e := range data.terms[j].edges {
			stage[k] = rotkey.Edge{Destination: e.dst, Source: e.src}
		}
		w.Stages[j] = stage
	}

	tRead0 := time.Now()
	rawPlan, err := os.ReadFile(*planPath)
	if err != nil {
		return err
	}
	sum := sha256.Sum256(rawPlan)
	planHash := hex.EncodeToString(sum[:])
	plan, err := rotkey.ParsePlan(rawPlan)
	if err != nil {
		return err
	}
	if err := rotkey.CheckWorkload(plan, w); err != nil {
		return err
	}
	tRead1 := time.Now()

	if plan.Hoisting != (*mode == "hoisted") {
		return fmt.Errorf("plan hoisting flag %v does not match --mode %s", plan.Hoisting, *mode)
	}

	rotationsTotal := 0
	for _, st := range plan.Stages {
		rotationsTotal += len(st.Steps)
	}

	var lit ckks.ParametersLiteral
	if *app == "moon" {
		lit = ckks.ParametersLiteral{
			LogN:            14,
			LogQ:            []int{60, 50, 50},
			LogP:            []int{61},
			LogDefaultScale: 50,
		}
	} else {
		lit = ckks.ParametersLiteral{
			LogN:            15,
			LogQ:            []int{60, 50, 50, 50},
			LogP:            []int{61},
			LogDefaultScale: 50,
		}
	}

	tCtx0 := time.Now()
	params, err := ckks.NewParametersFromLiteral(lit)
	if err != nil {
		return err
	}
	kgen := rlwe.NewKeyGenerator(params)
	sk, pk := kgen.GenKeyPairNew()
	var rlk *rlwe.RelinearizationKey
	if data.stages > 1 {
		rlk = kgen.GenRelinearizationKeyNew(sk)
	}
	encoder := ckks.NewEncoder(params)
	encryptor := rlwe.NewEncryptor(params, pk)
	decryptor := rlwe.NewDecryptor(params, sk)
	tCtx1 := time.Now()

	galEls, err := rotkey.GaloisElements(params, plan)
	if err != nil {
		return err
	}
	var gks []*rlwe.GaloisKey
	if len(galEls) > 0 {
		gks = kgen.GenGaloisKeysNew(galEls, sk)
	}
	evk := rlwe.NewMemEvaluationKeySet(rlk, gks...)
	eval := ckks.NewEvaluator(params, evk)
	tKg1 := time.Now()

	masks := make([]map[uint64]*rlwe.Plaintext, data.stages)
	for j := uint64(0); j < data.stages; j++ {
		weighted := make([]rotkey.WeightedEdge, len(data.terms[j].edges))
		for k, e := range data.terms[j].edges {
			weighted[k] = rotkey.WeightedEdge{
				Destination: e.dst,
				Source:      e.src,
				Weight:      data.terms[j].coeffs[k],
			}
		}
		// Each inter-stage transition rescales after stage linear multiply and after square+relin.
		level := params.MaxLevel() - int(2*j)
		if level < 0 {
			return fmt.Errorf("insufficient modulus chain depth for stage %d", j)
		}
		m, err := rotkey.EncodeStageMasks(params, encoder, plan, int(j), weighted, level, params.DefaultScale())
		if err != nil {
			return err
		}
		masks[j] = m
	}
	tMask1 := time.Now()

	logCols := bits.TrailingZeros64(data.slots)
	buf := make([]float64, data.slots)
	decoded := make([]float64, data.slots)

	var encNs, evalNs, decNs, q0Ns int64
	worstError := 0.0

	for b := uint64(0); b < data.batches; b++ {
		t0 := time.Now()
		for i := range buf {
			buf[i] = 0
		}
		for i := uint64(0); i < data.items; i++ {
			buf[plan.Layout[i]] = data.inputs[b][i]
		}
		pt := ckks.NewPlaintext(params, params.MaxLevel())
		pt.Scale = params.DefaultScale()
		pt.LogDimensions.Cols = logCols
		pt.LogDimensions.Rows = 0
		if err := encoder.Encode(buf, pt); err != nil {
			return err
		}
		ct, err := encryptor.EncryptNew(pt)
		if err != nil {
			return err
		}
		t1 := time.Now()

		for j := uint64(0); j < data.stages; j++ {
			if j > 0 {
				if err := eval.Rescale(ct, ct); err != nil {
					return err
				}
				ct, err = eval.MulRelinNew(ct, ct)
				if err != nil {
					return err
				}
				if err := eval.Rescale(ct, ct); err != nil {
					return err
				}
			}
			ct, err = rotkey.ApplyLinearStage(params, eval, plan, int(j), ct, masks[j])
			if err != nil {
				return err
			}
		}
		t2 := time.Now()

		outPt := decryptor.DecryptNew(ct)
		if err := encoder.Decode(outPt, decoded); err != nil {
			return err
		}
		t3 := time.Now()

		errVal, err := maxAbsError(decoded, data.refs[b], plan.Layout, data.slots, data.items)
		if err != nil {
			return err
		}
		if !(errVal < 1e-5) {
			return fmt.Errorf("Lattigo decryption error exceeded 1e-5: %g", errVal)
		}
		if errVal > worstError {
			worstError = errVal
		}

		e := t1.Sub(t0).Nanoseconds()
		v := t2.Sub(t1).Nanoseconds()
		d := t3.Sub(t2).Nanoseconds()
		encNs += e
		evalNs += v
		decNs += d
		if b == 0 {
			q0Ns = e + v + d
		}
	}

	peakKiB, err := peakRSSKiB()
	if err != nil {
		return err
	}

	var keyBytes int64
	for _, gk := range gks {
		raw, err := gk.MarshalBinary()
		if err != nil {
			return err
		}
		keyBytes += int64(len(raw))
	}

	readNs := tRead1.Sub(tRead0).Nanoseconds()
	contextNs := tCtx1.Sub(tCtx0).Nanoseconds()
	keygenNs := tKg1.Sub(tCtx1).Nanoseconds()
	maskNs := tMask1.Sub(tKg1).Nanoseconds()
	setupNs := readNs + contextNs + keygenNs + maskNs

	rec := sessionRecord{
		Backend:     "lattigo",
		App:         *app,
		Budget:      *budget,
		Mode:        *mode,
		Block:       *block,
		PlanHash:    planHash,
		Slots:       data.slots,
		Keys:        len(plan.Keys),
		Rotations:   rotationsTotal,
		ReadNs:      readNs,
		ContextNs:   contextNs,
		KeygenNs:    keygenNs,
		MaskNs:      maskNs,
		EncNs:       encNs,
		EvalNs:      evalNs,
		DecNs:       decNs,
		Q1Ns:        setupNs + q0Ns,
		TotalNs:     setupNs + encNs + evalNs + decNs,
		PeakKiB:     peakKiB,
		KeyBytes:    keyBytes,
		MaxAbsError: worstError,
		Queries:     int(data.batches),
	}
	return writeJSONAtomic(*outPath, rec)
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintf(os.Stderr, "lattigo_client: %v\n", err)
		os.Exit(1)
	}
}
