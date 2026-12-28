package rotkey

import (
	"errors"
	"fmt"
	"math"
	"math/bits"

	"github.com/tuneinsight/lattigo/v6/core/rlwe"
	"github.com/tuneinsight/lattigo/v6/schemes/ckks"
)

type childEdge struct {
	child uint64
	key   int
}

// GaloisElements returns the Lattigo Galois elements required for plan.Keys.
// An identity-only plan returns an empty slice.
func GaloisElements(params ckks.Parameters, plan Plan) ([]uint64, error) {
	if err := validateParamsForSlots(params, plan.Slots); err != nil {
		return nil, err
	}
	elements := make([]uint64, 0, len(plan.Keys))
	seen := make(map[int64]struct{}, len(plan.Keys))
	for i, key := range plan.Keys {
		where := fmt.Sprintf("keys[%d]", i)
		if err := validateRotationKey(key, plan.Slots, where); err != nil {
			return nil, err
		}
		if err := validateKeyFitsInt(key, where); err != nil {
			return nil, err
		}
		if _, dup := seen[key]; dup {
			return nil, fmt.Errorf("duplicate rotation key %d", key)
		}
		seen[key] = struct{}{}
		elements = append(elements, params.GaloisElementForRotation(int(key)))
	}
	return elements, nil
}

// ForEachRotation executes one stage of plan and passes each requested offset
// and ciphertext to fn. Offset 0 shares input; callers must treat delivered
// ciphertexts as immutable.
func ForEachRotation(
	params ckks.Parameters,
	eval *ckks.Evaluator,
	plan Plan,
	stageIndex int,
	input *rlwe.Ciphertext,
	fn func(offset uint64, ct *rlwe.Ciphertext) error,
) error {
	if eval == nil {
		return errors.New("evaluator must be non-nil")
	}
	if input == nil {
		return errors.New("input ciphertext must be non-nil")
	}
	if fn == nil {
		return errors.New("callback must be non-nil")
	}
	if err := validateParamsForSlots(params, plan.Slots); err != nil {
		return err
	}
	if err := validateStageForExecution(plan, stageIndex); err != nil {
		return err
	}
	if uint64(input.Slots()) != plan.Slots {
		return fmt.Errorf("input ciphertext has %d slots, expected %d", input.Slots(), plan.Slots)
	}
	if input.Degree() != 1 {
		return fmt.Errorf("input ciphertext degree must be 1, got %d", input.Degree())
	}

	stage := plan.Stages[stageIndex]
	childrenOf := make(map[uint64][]childEdge)
	remainingUses := make(map[uint64]int)
	for i, step := range stage.Steps {
		if err := validateKeyFitsInt(step.Key, fmt.Sprintf("stages[%d].steps[%d]", stageIndex, i)); err != nil {
			return err
		}
		childrenOf[step.Parent] = append(childrenOf[step.Parent], childEdge{
			child: step.Child,
			key:   int(step.Key),
		})
		remainingUses[step.Parent]++
	}

	requested := make(map[uint64]struct{}, len(stage.Offsets))
	for _, offset := range stage.Offsets {
		requested[offset] = struct{}{}
	}

	if _, ok := requested[0]; ok {
		if err := fn(0, input); err != nil {
			return err
		}
	}

	values := make(map[uint64]*rlwe.Ciphertext)
	if remainingUses[0] > 0 {
		values[0] = input
	}
	ready := make(map[uint64]*rlwe.Ciphertext)

	for _, step := range stage.Steps {
		var (
			child *rlwe.Ciphertext
			err   error
		)
		if ct, ok := ready[step.Child]; ok {
			child = ct
			delete(ready, step.Child)
		} else if siblings := childrenOf[step.Parent]; plan.Hoisting && len(siblings) > 1 {
			keys := make([]int, len(siblings))
			for i, sib := range siblings {
				keys[i] = sib.key
			}
			hoisted, err := eval.RotateHoistedNew(values[step.Parent], keys)
			if err != nil {
				return err
			}
			delete(values, step.Parent)
			for _, sib := range siblings {
				if _, ok := hoisted[sib.key]; !ok {
					return fmt.Errorf("hoisted rotation did not produce key %d", sib.key)
				}
			}
			child = hoisted[siblings[0].key]
			for _, sib := range siblings[1:] {
				ready[sib.child] = hoisted[sib.key]
			}
		} else {
			child, err = eval.RotateNew(values[step.Parent], int(step.Key))
			if err != nil {
				return err
			}
			remainingUses[step.Parent]--
			if remainingUses[step.Parent] == 0 {
				delete(values, step.Parent)
			}
		}

		if _, ok := requested[step.Child]; ok {
			if err := fn(step.Child, child); err != nil {
				return err
			}
		}
		if len(childrenOf[step.Child]) > 0 {
			values[step.Child] = child
		}
	}
	return nil
}

// ExecuteStage runs one stage and returns all requested offset ciphertexts.
func ExecuteStage(
	params ckks.Parameters,
	eval *ckks.Evaluator,
	plan Plan,
	stageIndex int,
	input *rlwe.Ciphertext,
) (map[uint64]*rlwe.Ciphertext, error) {
	if stageIndex < 0 || stageIndex >= len(plan.Stages) {
		return nil, fmt.Errorf("stage index %d out of range", stageIndex)
	}
	outputs := make(map[uint64]*rlwe.Ciphertext, len(plan.Stages[stageIndex].Offsets))
	err := ForEachRotation(params, eval, plan, stageIndex, input, func(offset uint64, ct *rlwe.Ciphertext) error {
		outputs[offset] = ct
		return nil
	})
	if err != nil {
		return nil, err
	}
	return outputs, nil
}

// EncodeStageMasks encodes per-offset linear masks at the requested level and
// scale with LogDimensions matching plan.Slots.
func EncodeStageMasks(
	params ckks.Parameters,
	encoder *ckks.Encoder,
	plan Plan,
	stageIndex int,
	terms []WeightedEdge,
	level int,
	scale rlwe.Scale,
) (map[uint64]*rlwe.Plaintext, error) {
	if encoder == nil {
		return nil, errors.New("encoder must be non-nil")
	}
	if err := validateParamsForSlots(params, plan.Slots); err != nil {
		return nil, err
	}
	if level < 0 || level > params.MaxLevel() {
		return nil, fmt.Errorf("level %d out of range [0, %d]", level, params.MaxLevel())
	}
	s := scale.Float64()
	if math.IsNaN(s) || math.IsInf(s, 0) || s <= 0 {
		return nil, errors.New("scale must be finite and positive")
	}

	rawMasks, err := StageMasks(plan, stageIndex, terms)
	if err != nil {
		return nil, err
	}

	logCols := bits.TrailingZeros64(plan.Slots)
	encoded := make(map[uint64]*rlwe.Plaintext, len(rawMasks))
	for offset, mask := range rawMasks {
		pt := ckks.NewPlaintext(params, level)
		pt.Scale = scale
		pt.LogDimensions.Cols = logCols
		pt.LogDimensions.Rows = 0
		if err := encoder.Encode(mask, pt); err != nil {
			return nil, fmt.Errorf("failed to encode mask for offset %d: %w", offset, err)
		}
		encoded[offset] = pt
	}
	return encoded, nil
}

// ApplyLinearStage multiplies each rotated ciphertext in stageIndex by its
// encoded mask and sums the products into one ciphertext.
func ApplyLinearStage(
	params ckks.Parameters,
	eval *ckks.Evaluator,
	plan Plan,
	stageIndex int,
	input *rlwe.Ciphertext,
	masks map[uint64]*rlwe.Plaintext,
) (*rlwe.Ciphertext, error) {
	if eval == nil {
		return nil, errors.New("evaluator must be non-nil")
	}
	if input == nil {
		return nil, errors.New("input ciphertext must be non-nil")
	}
	if err := validateParamsForSlots(params, plan.Slots); err != nil {
		return nil, err
	}
	if err := validateStageForExecution(plan, stageIndex); err != nil {
		return nil, err
	}

	offsets := plan.Stages[stageIndex].Offsets
	if len(masks) != len(offsets) {
		return nil, fmt.Errorf("expected %d stage masks, got %d", len(offsets), len(masks))
	}
	for _, offset := range offsets {
		pt, ok := masks[offset]
		if !ok {
			return nil, fmt.Errorf("missing mask for offset %d", offset)
		}
		if pt == nil {
			return nil, fmt.Errorf("mask for offset %d must be non-nil", offset)
		}
		if pt.Level() < input.Level() {
			return nil, fmt.Errorf("mask for offset %d has level %d below input level %d", offset, pt.Level(), input.Level())
		}
	}

	var acc *rlwe.Ciphertext
	err := ForEachRotation(params, eval, plan, stageIndex, input, func(offset uint64, ct *rlwe.Ciphertext) error {
		if acc == nil {
			prod, err := eval.MulNew(ct, masks[offset])
			if err != nil {
				return err
			}
			acc = prod
			return nil
		}
		return eval.MulThenAdd(ct, masks[offset], acc)
	})
	if err != nil {
		return nil, err
	}
	return acc, nil
}

func validateParamsForSlots(params ckks.Parameters, slots uint64) error {
	if !isValidSlots(slots) {
		return errors.New("slots must be a power of two of at least 2")
	}
	maxSlots := uint64(params.MaxSlots())
	if slots > maxSlots {
		return fmt.Errorf("plan slots %d exceed parameter max slots %d", slots, maxSlots)
	}
	return nil
}

func validateKeyFitsInt(key int64, where string) error {
	if key < math.MinInt || key > math.MaxInt {
		return fmt.Errorf("%s rotation key %d does not fit in int", where, key)
	}
	return nil
}
