// Package rotkey reads rotkey.plan v1 JSON files and executes CKKS rotation
// stages with Lattigo v6.
package rotkey

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"strconv"
	"strings"
)

// Step is one rotation edge [child, parent, key] in a stage.
type Step struct {
	Child  uint64
	Parent uint64
	Key    int64
}

// Stage describes the requested output offsets and rotation steps for one
// input ciphertext.
type Stage struct {
	Offsets []uint64
	Steps   []Step
}

// Plan is a validated rotkey.plan v1 schedule.
type Plan struct {
	Slots    uint64
	Layout   []uint64
	Keys     []int64
	Hoisting bool
	Stages   []Stage
}

// Edge is a (destination, source) logical item pair in a workload stage.
type Edge struct {
	Destination uint64
	Source      uint64
}

// WeightedEdge is a (destination, source) linear term with a finite weight.
type WeightedEdge struct {
	Destination uint64
	Source      uint64
	Weight      float64
}

// Workload defines the application contract checked by CheckWorkload.
type Workload struct {
	Slots   uint64
	Items   uint64
	Stages  [][]Edge
	Layouts [][]uint64
}

// Load reads and validates a rotkey.plan v1 file.
func Load(path string) (Plan, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return Plan{}, fmt.Errorf("cannot read plan %q: %w", path, err)
	}
	return ParsePlan(data)
}

// ParsePlan strictly parses and validates a rotkey.plan v1 JSON document.
func ParsePlan(data []byte) (Plan, error) {
	if bytes.IndexByte(data, 0) >= 0 {
		return Plan{}, errors.New("unexpected NUL byte in plan JSON")
	}

	dec := json.NewDecoder(bytes.NewReader(data))
	dec.UseNumber()

	var (
		format  string
		version uint64
		plan    Plan
	)

	required := []string{"format", "version", "slots", "layout", "keys", "hoisting", "stages"}
	err := readObject(dec, "plan", required, func(field string) error {
		switch field {
		case "format":
			s, err := readString(dec, "format")
			if err != nil {
				return err
			}
			format = s
		case "version":
			v, err := readUint64(dec, "version")
			if err != nil {
				return err
			}
			version = v
		case "slots":
			v, err := readUint64(dec, "slots")
			if err != nil {
				return err
			}
			plan.Slots = v
		case "layout":
			v, err := readUint64Slice(dec, "layout")
			if err != nil {
				return err
			}
			plan.Layout = v
		case "keys":
			v, err := readInt64Slice(dec, "keys")
			if err != nil {
				return err
			}
			plan.Keys = v
		case "hoisting":
			v, err := readBool(dec, "hoisting")
			if err != nil {
				return err
			}
			plan.Hoisting = v
		case "stages":
			v, err := readStages(dec)
			if err != nil {
				return err
			}
			plan.Stages = v
		}
		return nil
	})
	if err != nil {
		return Plan{}, err
	}

	if tok, err := dec.Token(); err != io.EOF {
		if err != nil {
			return Plan{}, fmt.Errorf("invalid trailing data after plan JSON: %w", err)
		}
		return Plan{}, fmt.Errorf("unexpected trailing token %v after plan JSON", tok)
	}

	if format != "rotkey.plan" {
		return Plan{}, fmt.Errorf("expected format rotkey.plan, got %q", format)
	}
	if version != 1 {
		return Plan{}, fmt.Errorf("expected plan version 1, got %d", version)
	}
	if err := validatePlan(plan); err != nil {
		return Plan{}, err
	}
	return plan, nil
}

// CheckWorkload verifies that plan matches the application's slot count,
// item count, allowed layouts, and per-stage required offsets.
func CheckWorkload(plan Plan, workload Workload) error {
	if !isValidSlots(plan.Slots) || plan.Slots != workload.Slots {
		return errors.New("plan slots do not match workload slots")
	}
	if uint64(len(plan.Layout)) != workload.Items {
		return errors.New("plan layout length does not match workload item count")
	}
	if len(plan.Stages) != len(workload.Stages) {
		return errors.New("plan stage count does not match workload stage count")
	}

	allowed := len(workload.Layouts) == 0
	for _, layout := range workload.Layouts {
		if uint64(len(layout)) != workload.Items {
			return errors.New("workload layout length does not match item count")
		}
		if err := validateDistinctIndices(layout, plan.Slots, "workload layout"); err != nil {
			return err
		}
		if slicesEqualUint64(plan.Layout, layout) {
			allowed = true
		}
	}
	if !allowed {
		return errors.New("plan layout is not permitted by the workload")
	}

	mask := plan.Slots - 1
	for i, stage := range plan.Stages {
		required := make(map[uint64]struct{}, len(workload.Stages[i]))
		for _, edge := range workload.Stages[i] {
			if edge.Destination >= workload.Items || edge.Source >= workload.Items {
				return fmt.Errorf("workload stage %d contains an out-of-range item index", i)
			}
			shift := (plan.Layout[edge.Source] + plan.Slots - plan.Layout[edge.Destination]) & mask
			required[shift] = struct{}{}
		}
		if len(required) != len(stage.Offsets) {
			return fmt.Errorf("workload stage %d requires different offsets than the plan", i)
		}
		for _, offset := range stage.Offsets {
			if _, ok := required[offset]; !ok {
				return fmt.Errorf("workload stage %d requires different offsets than the plan", i)
			}
		}
	}
	return nil
}

// Pack places values[i] at slot plan.Layout[i] in a zero-initialized vector of
// length plan.Slots.
func Pack(plan Plan, values []float64) ([]float64, error) {
	if err := validateLayout(plan); err != nil {
		return nil, err
	}
	if len(values) != len(plan.Layout) {
		return nil, errors.New("value count does not match plan layout length")
	}
	out := make([]float64, plan.Slots)
	for i, v := range values {
		out[plan.Layout[i]] = v
	}
	return out, nil
}

// Unpack extracts slots[plan.Layout[i]] for each logical item.
func Unpack(plan Plan, slots []float64) ([]float64, error) {
	if err := validateLayout(plan); err != nil {
		return nil, err
	}
	if uint64(len(slots)) != plan.Slots {
		return nil, errors.New("slot vector length does not match plan slots")
	}
	out := make([]float64, len(plan.Layout))
	for i, slot := range plan.Layout {
		out[i] = slots[slot]
	}
	return out, nil
}

// StageMasks builds one mask vector of length plan.Slots per offset in
// plan.Stages[stageIndex]. Duplicate (Destination, Source) pairs accumulate
// by addition.
func StageMasks(plan Plan, stageIndex int, terms []WeightedEdge) (map[uint64][]float64, error) {
	if stageIndex < 0 || stageIndex >= len(plan.Stages) {
		return nil, fmt.Errorf("stage index %d out of range", stageIndex)
	}
	if err := validateLayout(plan); err != nil {
		return nil, err
	}
	if len(terms) == 0 {
		return nil, errors.New("stage terms must be nonempty")
	}

	stage := plan.Stages[stageIndex]
	expected := make(map[uint64]struct{}, len(stage.Offsets))
	for _, offset := range stage.Offsets {
		if offset >= plan.Slots {
			return nil, fmt.Errorf("stage %d offset %d out of range", stageIndex, offset)
		}
		if _, dup := expected[offset]; dup {
			return nil, fmt.Errorf("stage %d contains duplicate offset %d", stageIndex, offset)
		}
		expected[offset] = struct{}{}
	}

	itemCount := uint64(len(plan.Layout))
	maskBits := plan.Slots - 1
	required := make(map[uint64]struct{}, len(terms))
	for _, edge := range terms {
		if edge.Destination >= itemCount || edge.Source >= itemCount {
			return nil, errors.New("stage term contains an out-of-range item index")
		}
		if math.IsNaN(edge.Weight) || math.IsInf(edge.Weight, 0) {
			return nil, errors.New("stage term weight must be finite")
		}
		shift := (plan.Layout[edge.Source] + plan.Slots - plan.Layout[edge.Destination]) & maskBits
		required[shift] = struct{}{}
	}
	if len(required) != len(expected) {
		return nil, errors.New("stage terms require different offsets than the plan")
	}
	for offset := range expected {
		if _, ok := required[offset]; !ok {
			return nil, errors.New("stage terms require different offsets than the plan")
		}
	}

	masks := make(map[uint64][]float64, len(expected))
	for offset := range expected {
		masks[offset] = make([]float64, plan.Slots)
	}
	for _, edge := range terms {
		shift := (plan.Layout[edge.Source] + plan.Slots - plan.Layout[edge.Destination]) & maskBits
		masks[shift][plan.Layout[edge.Destination]] += edge.Weight
	}
	return masks, nil
}

func isValidSlots(slots uint64) bool {
	return slots >= 2 && (slots&(slots-1)) == 0
}

func validateDistinctIndices(values []uint64, slots uint64, where string) error {
	if len(values) == 0 {
		return fmt.Errorf("%s must be a nonempty array", where)
	}
	seen := make(map[uint64]struct{}, len(values))
	for _, v := range values {
		if v >= slots {
			return fmt.Errorf("%s index %d must be below slots (%d)", where, v, slots)
		}
		if _, dup := seen[v]; dup {
			return fmt.Errorf("%s contains duplicate index %d", where, v)
		}
		seen[v] = struct{}{}
	}
	return nil
}

func validateLayout(plan Plan) error {
	if !isValidSlots(plan.Slots) {
		return errors.New("slots must be a power of two of at least 2")
	}
	return validateDistinctIndices(plan.Layout, plan.Slots, "plan layout")
}

func validateRotationKey(key int64, slots uint64, where string) error {
	half := int64(slots / 2)
	if key == 0 || key <= -half || key > half {
		return fmt.Errorf("%s key %d must be nonzero and in (-%d, %d]", where, key, half, half)
	}
	return nil
}

func validatePlan(plan Plan) error {
	if !isValidSlots(plan.Slots) {
		return errors.New("slots must be a power of two of at least 2")
	}
	if err := validateDistinctIndices(plan.Layout, plan.Slots, "layout"); err != nil {
		return err
	}

	used := make(map[int64]bool, len(plan.Keys))
	for i, key := range plan.Keys {
		where := fmt.Sprintf("keys[%d]", i)
		if err := validateRotationKey(key, plan.Slots, where); err != nil {
			return err
		}
		if _, dup := used[key]; dup {
			return fmt.Errorf("duplicate rotation key %d", key)
		}
		used[key] = false
	}

	if len(plan.Stages) == 0 {
		return errors.New("stages must be a nonempty array")
	}
	for i, stage := range plan.Stages {
		if err := validateStage(plan.Slots, stage, used, i); err != nil {
			return err
		}
	}
	for key, seen := range used {
		if !seen {
			return fmt.Errorf("unused rotation key %d", key)
		}
	}
	return nil
}

func validateStage(slots uint64, stage Stage, used map[int64]bool, stageIndex int) error {
	where := fmt.Sprintf("stages[%d]", stageIndex)
	if err := validateDistinctIndices(stage.Offsets, slots, where+".offsets"); err != nil {
		return err
	}
	if len(stage.Offsets) == 1 && stage.Offsets[0] == 0 && len(stage.Steps) > 0 {
		return fmt.Errorf("%s is an identity stage and must have no steps", where)
	}

	mask := slots - 1
	available := make(map[uint64]struct{}, len(stage.Steps)+1)
	available[0] = struct{}{}
	for i, step := range stage.Steps {
		path := fmt.Sprintf("%s.steps[%d]", where, i)
		if step.Child >= slots {
			return fmt.Errorf("%s child %d must be below slots", path, step.Child)
		}
		if step.Parent >= slots {
			return fmt.Errorf("%s parent %d must be below slots", path, step.Parent)
		}
		if err := validateRotationKey(step.Key, slots, path); err != nil {
			return err
		}
		if _, ok := available[step.Parent]; !ok {
			return fmt.Errorf("%s parent %d is unavailable", path, step.Parent)
		}
		if _, ok := used[step.Key]; !ok {
			return fmt.Errorf("%s uses an undeclared key %d", path, step.Key)
		}
		delta := uint64(step.Key) & mask
		if step.Child != (step.Parent+delta)&mask {
			return fmt.Errorf("%s child %d must equal (parent + key) mod slots", path, step.Child)
		}
		if _, exists := available[step.Child]; exists {
			return fmt.Errorf("%s child %d already exists", path, step.Child)
		}
		available[step.Child] = struct{}{}
		used[step.Key] = true
	}

	for _, offset := range stage.Offsets {
		if _, ok := available[offset]; !ok {
			return fmt.Errorf("%s cannot produce offset %d", where, offset)
		}
	}
	return nil
}

func validateStageForExecution(plan Plan, stageIndex int) error {
	if stageIndex < 0 || stageIndex >= len(plan.Stages) {
		return fmt.Errorf("stage index %d out of range", stageIndex)
	}
	if !isValidSlots(plan.Slots) {
		return errors.New("slots must be a power of two of at least 2")
	}
	declared := make(map[int64]bool, len(plan.Keys))
	for i, key := range plan.Keys {
		where := fmt.Sprintf("keys[%d]", i)
		if err := validateRotationKey(key, plan.Slots, where); err != nil {
			return err
		}
		if _, dup := declared[key]; dup {
			return fmt.Errorf("duplicate rotation key %d", key)
		}
		declared[key] = false
	}
	return validateStage(plan.Slots, plan.Stages[stageIndex], declared, stageIndex)
}

func slicesEqualUint64(a, b []uint64) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

func readObject(dec *json.Decoder, where string, required []string, onField func(string) error) error {
	tok, err := dec.Token()
	if err != nil {
		return fmt.Errorf("invalid plan JSON at %s: %w", where, err)
	}
	if d, ok := tok.(json.Delim); !ok || d != '{' {
		return fmt.Errorf("%s must be an object", where)
	}

	allowed := make(map[string]struct{}, len(required))
	for _, field := range required {
		allowed[field] = struct{}{}
	}
	seen := make(map[string]struct{}, len(required))

	for dec.More() {
		keyTok, err := dec.Token()
		if err != nil {
			return fmt.Errorf("invalid plan JSON in %s: %w", where, err)
		}
		key, ok := keyTok.(string)
		if !ok {
			return fmt.Errorf("%s field name must be a string", where)
		}
		if _, dup := seen[key]; dup {
			return fmt.Errorf("duplicate field %q in %s", key, where)
		}
		if _, ok := allowed[key]; !ok {
			return fmt.Errorf("%s contains an unknown field %q", where, key)
		}
		seen[key] = struct{}{}
		if err := onField(key); err != nil {
			return err
		}
	}

	endTok, err := dec.Token()
	if err != nil {
		return fmt.Errorf("invalid plan JSON closing %s: %w", where, err)
	}
	if d, ok := endTok.(json.Delim); !ok || d != '}' {
		return fmt.Errorf("%s must close with '}'", where)
	}
	for _, field := range required {
		if _, ok := seen[field]; !ok {
			return fmt.Errorf("%s is missing %s", where, field)
		}
	}
	return nil
}

func readString(dec *json.Decoder, where string) (string, error) {
	tok, err := dec.Token()
	if err != nil {
		return "", fmt.Errorf("invalid plan JSON at %s: %w", where, err)
	}
	s, ok := tok.(string)
	if !ok {
		return "", fmt.Errorf("%s must be a string", where)
	}
	return s, nil
}

func readBool(dec *json.Decoder, where string) (bool, error) {
	tok, err := dec.Token()
	if err != nil {
		return false, fmt.Errorf("invalid plan JSON at %s: %w", where, err)
	}
	b, ok := tok.(bool)
	if !ok {
		return false, fmt.Errorf("%s must be a boolean", where)
	}
	return b, nil
}

func readUint64(dec *json.Decoder, where string) (uint64, error) {
	tok, err := dec.Token()
	if err != nil {
		return 0, fmt.Errorf("invalid plan JSON at %s: %w", where, err)
	}
	num, ok := tok.(json.Number)
	if !ok {
		return 0, fmt.Errorf("%s must be a nonnegative integer", where)
	}
	s := num.String()
	if s == "" || strings.ContainsAny(s, ".eE-") {
		return 0, fmt.Errorf("%s must be a nonnegative integer", where)
	}
	v, err := strconv.ParseUint(s, 10, 64)
	if err != nil {
		return 0, fmt.Errorf("%s must be a nonnegative integer: %w", where, err)
	}
	return v, nil
}

func readInt64(dec *json.Decoder, where string) (int64, error) {
	tok, err := dec.Token()
	if err != nil {
		return 0, fmt.Errorf("invalid plan JSON at %s: %w", where, err)
	}
	num, ok := tok.(json.Number)
	if !ok {
		return 0, fmt.Errorf("%s must be an integer", where)
	}
	s := num.String()
	if s == "" || strings.ContainsAny(s, ".eE") {
		return 0, fmt.Errorf("%s must be an integer", where)
	}
	v, err := strconv.ParseInt(s, 10, 64)
	if err != nil {
		return 0, fmt.Errorf("%s must be an integer: %w", where, err)
	}
	return v, nil
}

func readArrayStart(dec *json.Decoder, where string) error {
	tok, err := dec.Token()
	if err != nil {
		return fmt.Errorf("invalid plan JSON at %s: %w", where, err)
	}
	if d, ok := tok.(json.Delim); !ok || d != '[' {
		return fmt.Errorf("%s must be an array", where)
	}
	return nil
}

func readArrayEnd(dec *json.Decoder, where string) error {
	tok, err := dec.Token()
	if err != nil {
		return fmt.Errorf("invalid plan JSON closing %s: %w", where, err)
	}
	if d, ok := tok.(json.Delim); !ok || d != ']' {
		return fmt.Errorf("%s must close with ']'", where)
	}
	return nil
}

func readUint64Slice(dec *json.Decoder, where string) ([]uint64, error) {
	if err := readArrayStart(dec, where); err != nil {
		return nil, err
	}
	out := []uint64{}
	for dec.More() {
		v, err := readUint64(dec, where)
		if err != nil {
			return nil, err
		}
		out = append(out, v)
	}
	if err := readArrayEnd(dec, where); err != nil {
		return nil, err
	}
	return out, nil
}

func readInt64Slice(dec *json.Decoder, where string) ([]int64, error) {
	if err := readArrayStart(dec, where); err != nil {
		return nil, err
	}
	out := []int64{}
	for dec.More() {
		v, err := readInt64(dec, where)
		if err != nil {
			return nil, err
		}
		out = append(out, v)
	}
	if err := readArrayEnd(dec, where); err != nil {
		return nil, err
	}
	return out, nil
}

func readSteps(dec *json.Decoder, where string) ([]Step, error) {
	if err := readArrayStart(dec, where); err != nil {
		return nil, err
	}
	out := []Step{}
	for dec.More() {
		path := fmt.Sprintf("%s[%d]", where, len(out))
		if err := readArrayStart(dec, path); err != nil {
			return nil, err
		}
		if !dec.More() {
			return nil, fmt.Errorf("%s must be [child, parent, key]", path)
		}
		child, err := readUint64(dec, path+" child")
		if err != nil {
			return nil, err
		}
		if !dec.More() {
			return nil, fmt.Errorf("%s must be [child, parent, key]", path)
		}
		parent, err := readUint64(dec, path+" parent")
		if err != nil {
			return nil, err
		}
		if !dec.More() {
			return nil, fmt.Errorf("%s must be [child, parent, key]", path)
		}
		key, err := readInt64(dec, path+" key")
		if err != nil {
			return nil, err
		}
		if dec.More() {
			return nil, fmt.Errorf("%s must be [child, parent, key]", path)
		}
		if err := readArrayEnd(dec, path); err != nil {
			return nil, err
		}
		out = append(out, Step{Child: child, Parent: parent, Key: key})
	}
	if err := readArrayEnd(dec, where); err != nil {
		return nil, err
	}
	return out, nil
}

func readStages(dec *json.Decoder) ([]Stage, error) {
	if err := readArrayStart(dec, "stages"); err != nil {
		return nil, err
	}
	out := []Stage{}
	for dec.More() {
		where := fmt.Sprintf("stages[%d]", len(out))
		var stage Stage
		err := readObject(dec, where, []string{"offsets", "steps"}, func(field string) error {
			switch field {
			case "offsets":
				v, err := readUint64Slice(dec, where+".offsets")
				if err != nil {
					return err
				}
				stage.Offsets = v
			case "steps":
				v, err := readSteps(dec, where+".steps")
				if err != nil {
					return err
				}
				stage.Steps = v
			}
			return nil
		})
		if err != nil {
			return nil, err
		}
		out = append(out, stage)
	}
	if err := readArrayEnd(dec, "stages"); err != nil {
		return nil, err
	}
	return out, nil
}
