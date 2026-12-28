package main

import (
	"fmt"
	"math"
	"os"

	"github.com/newbraham/rotkey/go/rotkey"
	"github.com/tuneinsight/lattigo/v6/core/rlwe"
	"github.com/tuneinsight/lattigo/v6/schemes/ckks"
)

func main() {
	planPath := "plan.json"
	if len(os.Args) > 1 {
		planPath = os.Args[1]
	}

	plan, err := rotkey.Load(planPath)
	if err != nil {
		fmt.Fprintf(os.Stderr, "load plan: %v\n", err)
		os.Exit(1)
	}

	workload := rotkey.Workload{
		Slots:   4096,
		Items:   4,
		Stages:  [][]rotkey.Edge{{{Destination: 0, Source: 1}, {Destination: 0, Source: 3}}},
		Layouts: [][]uint64{{0, 1, 2, 3}},
	}
	if err := rotkey.CheckWorkload(plan, workload); err != nil {
		fmt.Fprintf(os.Stderr, "check workload: %v\n", err)
		os.Exit(1)
	}

	params, err := ckks.NewParametersFromLiteral(ckks.ParametersLiteral{
		LogN:            13,
		LogQ:            []int{60, 40, 40, 60},
		LogP:            []int{61},
		LogDefaultScale: 40,
	})
	if err != nil {
		fmt.Fprintf(os.Stderr, "ckks parameters: %v\n", err)
		os.Exit(1)
	}

	galEls, err := rotkey.GaloisElements(params, plan)
	if err != nil {
		fmt.Fprintf(os.Stderr, "galois elements: %v\n", err)
		os.Exit(1)
	}

	kgen := rlwe.NewKeyGenerator(params)
	sk, pk := kgen.GenKeyPairNew()
	var gks []*rlwe.GaloisKey
	if len(galEls) > 0 {
		gks = kgen.GenGaloisKeysNew(galEls, sk)
	}
	evk := rlwe.NewMemEvaluationKeySet(nil, gks...)
	encryptor := rlwe.NewEncryptor(params, pk)
	decryptor := rlwe.NewDecryptor(params, sk)
	encoder := ckks.NewEncoder(params)
	eval := ckks.NewEvaluator(params, evk)

	terms := []rotkey.WeightedEdge{
		{Destination: 0, Source: 1, Weight: 0.75},
		{Destination: 0, Source: 3, Weight: -0.25},
	}
	masks, err := rotkey.EncodeStageMasks(params, encoder, plan, 0, terms, params.MaxLevel(), params.DefaultScale())
	if err != nil {
		fmt.Fprintf(os.Stderr, "encode masks: %v\n", err)
		os.Exit(1)
	}

	packed, err := rotkey.Pack(plan, []float64{1, 2, -3, 4})
	if err != nil {
		fmt.Fprintf(os.Stderr, "pack: %v\n", err)
		os.Exit(1)
	}
	pt := ckks.NewPlaintext(params, params.MaxLevel())
	pt.Scale = params.DefaultScale()
	if err := encoder.Encode(packed, pt); err != nil {
		fmt.Fprintf(os.Stderr, "encode input: %v\n", err)
		os.Exit(1)
	}
	ct, err := encryptor.EncryptNew(pt)
	if err != nil {
		fmt.Fprintf(os.Stderr, "encrypt: %v\n", err)
		os.Exit(1)
	}

	out, err := rotkey.ApplyLinearStage(params, eval, plan, 0, ct, masks)
	if err != nil {
		fmt.Fprintf(os.Stderr, "apply linear stage: %v\n", err)
		os.Exit(1)
	}

	decoded := make([]float64, plan.Slots)
	if err := encoder.Decode(decryptor.DecryptNew(out), decoded); err != nil {
		fmt.Fprintf(os.Stderr, "decode: %v\n", err)
		os.Exit(1)
	}
	result, err := rotkey.Unpack(plan, decoded)
	if err != nil {
		fmt.Fprintf(os.Stderr, "unpack: %v\n", err)
		os.Exit(1)
	}

	expected := []float64{0.5, 0, 0, 0}
	for i := range expected {
		if math.Abs(result[i]-expected[i]) >= 1e-5 {
			fmt.Fprintf(os.Stderr, "linear stage result mismatch at %d: got %g, want %g\n", i, result[i], expected[i])
			os.Exit(1)
		}
	}

	fmt.Printf("Verified output: [%g, %g, %g, %g]\n", result[0], result[1], result[2], result[3])
}
