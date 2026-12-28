package rotkey

import (
	"math"
	"math/bits"
	"testing"

	"github.com/tuneinsight/lattigo/v6/core/rlwe"
	"github.com/tuneinsight/lattigo/v6/schemes/ckks"
)

func newTestCKKS(t *testing.T, plan Plan) (ckks.Parameters, *ckks.Encoder, *rlwe.Encryptor, *rlwe.Decryptor, *ckks.Evaluator) {
	t.Helper()
	params, err := ckks.NewParametersFromLiteral(ckks.ParametersLiteral{
		LogN:            13,
		LogQ:            []int{60, 40, 40, 60},
		LogP:            []int{61},
		LogDefaultScale: 40,
	})
	if err != nil {
		t.Fatalf("NewParametersFromLiteral: %v", err)
	}
	galEls, err := GaloisElements(params, plan)
	if err != nil {
		t.Fatalf("GaloisElements: %v", err)
	}
	kgen := rlwe.NewKeyGenerator(params)
	sk, pk := kgen.GenKeyPairNew()
	var gks []*rlwe.GaloisKey
	if len(galEls) > 0 {
		gks = kgen.GenGaloisKeysNew(galEls, sk)
	}
	evk := rlwe.NewMemEvaluationKeySet(nil, gks...)
	return params, ckks.NewEncoder(params), rlwe.NewEncryptor(params, pk), rlwe.NewDecryptor(params, sk), ckks.NewEvaluator(params, evk)
}

func encryptTestVector(t *testing.T, params ckks.Parameters, encoder *ckks.Encoder, encryptor *rlwe.Encryptor, values []float64) *rlwe.Ciphertext {
	t.Helper()
	pt := ckks.NewPlaintext(params, params.MaxLevel())
	pt.Scale = params.DefaultScale()
	pt.LogDimensions.Cols = bits.TrailingZeros64(uint64(len(values)))
	pt.LogDimensions.Rows = 0
	if err := encoder.Encode(values, pt); err != nil {
		t.Fatalf("Encode: %v", err)
	}
	ct, err := encryptor.EncryptNew(pt)
	if err != nil {
		t.Fatalf("EncryptNew: %v", err)
	}
	return ct
}

func decryptTestVector(t *testing.T, encoder *ckks.Encoder, decryptor *rlwe.Decryptor, ct *rlwe.Ciphertext, slots uint64) []float64 {
	t.Helper()
	decoded := make([]float64, slots)
	if err := encoder.Decode(decryptor.DecryptNew(ct), decoded); err != nil {
		t.Fatalf("Decode: %v", err)
	}
	return decoded
}

func rotateClear(values []float64, shift uint64) []float64 {
	n := uint64(len(values))
	out := make([]float64, n)
	for i := uint64(0); i < n; i++ {
		out[i] = values[(i+shift)%n]
	}
	return out
}

func assertApproxEqual(t *testing.T, got, want []float64, tol float64, label string) {
	t.Helper()
	if len(got) != len(want) {
		t.Fatalf("%s length mismatch: got %d, want %d", label, len(got), len(want))
	}
	for i := range want {
		if math.Abs(got[i]-want[i]) > tol {
			t.Fatalf("%s[%d] = %g, want %g (tol %g)", label, i, got[i], want[i], tol)
		}
	}
}

func TestIdentityPlan(t *testing.T) {
	plan, err := ParsePlan([]byte(`{
		"format":"rotkey.plan","version":1,"slots":4096,"layout":[0,1,2,3],
		"keys":[],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]
	}`))
	if err != nil {
		t.Fatalf("ParsePlan: %v", err)
	}
	params, encoder, encryptor, decryptor, eval := newTestCKKS(t, plan)
	galEls, err := GaloisElements(params, plan)
	if err != nil {
		t.Fatalf("GaloisElements: %v", err)
	}
	if len(galEls) != 0 {
		t.Fatalf("expected empty GaloisElements for identity plan, got %d", len(galEls))
	}

	packed, err := Pack(plan, []float64{1.25, -2.5, 3.75, 4.0})
	if err != nil {
		t.Fatalf("Pack: %v", err)
	}
	ct := encryptTestVector(t, params, encoder, encryptor, packed)
	outputs, err := ExecuteStage(params, eval, plan, 0, ct)
	if err != nil {
		t.Fatalf("ExecuteStage: %v", err)
	}
	got := decryptTestVector(t, encoder, decryptor, outputs[0], plan.Slots)
	assertApproxEqual(t, got, packed, 1e-5, "identity")
}

func TestMultiStagePositiveAndNegativeKeysSparse(t *testing.T) {
	plan, err := ParsePlan([]byte(`{
		"format":"rotkey.plan","version":1,"slots":4096,"layout":[0,5,17,1023],
		"keys":[1,-2,5],"hoisting":false,
		"stages":[
			{"offsets":[1,4094],"steps":[[1,0,1],[4094,0,-2]]},
			{"offsets":[5,3],"steps":[[5,0,5],[3,5,-2]]}
		]
	}`))
	if err != nil {
		t.Fatalf("ParsePlan: %v", err)
	}

	params, encoder, encryptor, decryptor, eval := newTestCKKS(t, plan)
	packed, err := Pack(plan, []float64{1.5, -2.0, 3.25, -4.5})
	if err != nil {
		t.Fatalf("Pack: %v", err)
	}
	ct := encryptTestVector(t, params, encoder, encryptor, packed)

	for stageIdx, stage := range plan.Stages {
		outputs, err := ExecuteStage(params, eval, plan, stageIdx, ct)
		if err != nil {
			t.Fatalf("ExecuteStage(%d): %v", stageIdx, err)
		}
		for _, offset := range stage.Offsets {
			got := decryptTestVector(t, encoder, decryptor, outputs[offset], plan.Slots)
			want := rotateClear(packed, offset)
			assertApproxEqual(t, got, want, 1e-5, "multi-stage")
		}
	}
}

func TestHoistedMatchesOrdinaryInterleaved(t *testing.T) {
	hoistedPlan, err := ParsePlan([]byte(`{
		"format":"rotkey.plan","version":1,"slots":4096,"layout":[0,1,2,3],
		"keys":[1,3],"hoisting":true,
		"stages":[{"offsets":[1,2,3],"steps":[[1,0,1],[2,1,1],[3,0,3]]}]
	}`))
	if err != nil {
		t.Fatalf("ParsePlan hoisted: %v", err)
	}
	ordinaryPlan := hoistedPlan
	ordinaryPlan.Hoisting = false

	params, encoder, encryptor, decryptor, eval := newTestCKKS(t, hoistedPlan)
	packed := make([]float64, hoistedPlan.Slots)
	for i := 0; i < 16; i++ {
		packed[i] = float64(i+1) * 0.25
	}
	ct := encryptTestVector(t, params, encoder, encryptor, packed)

	hoistedOut, err := ExecuteStage(params, eval, hoistedPlan, 0, ct)
	if err != nil {
		t.Fatalf("ExecuteStage hoisted: %v", err)
	}
	ordinaryOut, err := ExecuteStage(params, eval, ordinaryPlan, 0, ct)
	if err != nil {
		t.Fatalf("ExecuteStage ordinary: %v", err)
	}

	for _, offset := range hoistedPlan.Stages[0].Offsets {
		h := decryptTestVector(t, encoder, decryptor, hoistedOut[offset], hoistedPlan.Slots)
		o := decryptTestVector(t, encoder, decryptor, ordinaryOut[offset], hoistedPlan.Slots)
		assertApproxEqual(t, h, o, 1e-5, "hoisted vs ordinary")
	}
}

func TestForEachRotationOrderAndApplyLinearStage(t *testing.T) {
	plan, err := ParsePlan([]byte(`{
		"format":"rotkey.plan","version":1,"slots":4096,"layout":[0,1,2,3],
		"keys":[1,3],"hoisting":true,
		"stages":[{"offsets":[0,1,3],"steps":[[1,0,1],[3,0,3]]}]
	}`))
	if err != nil {
		t.Fatalf("ParsePlan: %v", err)
	}

	params, encoder, encryptor, decryptor, eval := newTestCKKS(t, plan)
	packed, err := Pack(plan, []float64{1, 2, -3, 4})
	if err != nil {
		t.Fatalf("Pack: %v", err)
	}
	ct := encryptTestVector(t, params, encoder, encryptor, packed)

	var delivered []uint64
	err = ForEachRotation(params, eval, plan, 0, ct, func(offset uint64, _ *rlwe.Ciphertext) error {
		delivered = append(delivered, offset)
		return nil
	})
	if err != nil {
		t.Fatalf("ForEachRotation: %v", err)
	}
	wantOrder := []uint64{0, 1, 3}
	if len(delivered) != len(wantOrder) {
		t.Fatalf("delivered order %v, want %v", delivered, wantOrder)
	}
	for i := range wantOrder {
		if delivered[i] != wantOrder[i] {
			t.Fatalf("delivered[%d] = %d, want %d", i, delivered[i], wantOrder[i])
		}
	}

	terms := []WeightedEdge{
		{Destination: 0, Source: 0, Weight: 1.0},
		{Destination: 0, Source: 1, Weight: 0.5},
		{Destination: 0, Source: 1, Weight: 0.25},
		{Destination: 0, Source: 3, Weight: -0.25},
	}
	masks, err := EncodeStageMasks(params, encoder, plan, 0, terms, params.MaxLevel(), params.DefaultScale())
	if err != nil {
		t.Fatalf("EncodeStageMasks: %v", err)
	}
	out, err := ApplyLinearStage(params, eval, plan, 0, ct, masks)
	if err != nil {
		t.Fatalf("ApplyLinearStage: %v", err)
	}
	got, err := Unpack(plan, decryptTestVector(t, encoder, decryptor, out, plan.Slots))
	if err != nil {
		t.Fatalf("Unpack: %v", err)
	}
	// 1.0*x[0] + (0.5+0.25)*x[1] - 0.25*x[3] = 1 + 1.5 - 1 = 1.5
	assertApproxEqual(t, got, []float64{1.5, 0, 0, 0}, 1e-5, "linear stage")
}

func TestExecutionBoundaryErrors(t *testing.T) {
	plan, err := ParsePlan([]byte(`{
		"format":"rotkey.plan","version":1,"slots":4096,"layout":[0,1,2,3],
		"keys":[1,3],"hoisting":true,
		"stages":[{"offsets":[1,3],"steps":[[1,0,1],[3,0,3]]}]
	}`))
	if err != nil {
		t.Fatalf("ParsePlan: %v", err)
	}
	params, encoder, encryptor, _, eval := newTestCKKS(t, plan)
	packed, err := Pack(plan, []float64{1, 2, -3, 4})
	if err != nil {
		t.Fatalf("Pack: %v", err)
	}
	ct := encryptTestVector(t, params, encoder, encryptor, packed)
	noop := func(uint64, *rlwe.Ciphertext) error { return nil }

	if err := ForEachRotation(params, nil, plan, 0, ct, noop); err == nil {
		t.Fatal("expected error for nil evaluator")
	}
	if err := ForEachRotation(params, eval, plan, 0, nil, noop); err == nil {
		t.Fatal("expected error for nil input")
	}
	if err := ForEachRotation(params, eval, plan, 0, ct, nil); err == nil {
		t.Fatal("expected error for nil callback")
	}
	if err := ForEachRotation(params, eval, plan, 1, ct, noop); err == nil {
		t.Fatal("expected error for out-of-range stageIndex")
	}

	mismatchedCT := encryptTestVector(t, params, encoder, encryptor, packed[:16])
	if err := ForEachRotation(params, eval, plan, 0, mismatchedCT, noop); err == nil {
		t.Fatal("expected error for mismatched slot count")
	}

	deg2, err := eval.MulNew(ct, ct)
	if err != nil {
		t.Fatalf("MulNew for degree-2 ciphertext: %v", err)
	}
	if err := ForEachRotation(params, eval, plan, 0, deg2, noop); err == nil {
		t.Fatal("expected error for input degree != 1")
	}

	terms := []WeightedEdge{
		{Destination: 0, Source: 1, Weight: 0.75},
		{Destination: 0, Source: 3, Weight: -0.25},
	}
	masks, err := EncodeStageMasks(params, encoder, plan, 0, terms, params.MaxLevel(), params.DefaultScale())
	if err != nil {
		t.Fatalf("EncodeStageMasks: %v", err)
	}

	missing := map[uint64]*rlwe.Plaintext{1: masks[1]}
	if _, err := ApplyLinearStage(params, eval, plan, 0, ct, missing); err == nil {
		t.Fatal("expected error for missing mask")
	}
	extra := map[uint64]*rlwe.Plaintext{1: masks[1], 3: masks[3], 5: masks[1]}
	if _, err := ApplyLinearStage(params, eval, plan, 0, ct, extra); err == nil {
		t.Fatal("expected error for extra mask")
	}
	nilMask := map[uint64]*rlwe.Plaintext{1: masks[1], 3: nil}
	if _, err := ApplyLinearStage(params, eval, plan, 0, ct, nilMask); err == nil {
		t.Fatal("expected error for nil mask")
	}
	lowMasks, err := EncodeStageMasks(params, encoder, plan, 0, terms, params.MaxLevel()-1, params.DefaultScale())
	if err != nil {
		t.Fatalf("EncodeStageMasks low level: %v", err)
	}
	if _, err := ApplyLinearStage(params, eval, plan, 0, ct, lowMasks); err == nil {
		t.Fatal("expected error for mask level below input level")
	}
}
