package rotkey

import (
	"math"
	"os"
	"path/filepath"
	"testing"
)

func TestParseAndLoadValidPlan(t *testing.T) {
	raw := `{
		"stages": [{"steps": [[1, 0, 1], [3, 0, 3]], "offsets": [1, 3]}],
		"hoisting": true,
		"keys": [1, 3],
		"layout": [0, 1, 2, 3],
		"slots": 8,
		"version": 1,
		"format": "rotkey.plan"
	}`
	plan, err := ParsePlan([]byte(raw))
	if err != nil {
		t.Fatalf("ParsePlan failed: %v", err)
	}
	if plan.Slots != 8 || !plan.Hoisting || len(plan.Stages) != 1 {
		t.Fatalf("unexpected plan: %+v", plan)
	}

	path := filepath.Join(t.TempDir(), "plan.json")
	if err := os.WriteFile(path, []byte(raw), 0o600); err != nil {
		t.Fatalf("write temp plan: %v", err)
	}
	loaded, err := Load(path)
	if err != nil {
		t.Fatalf("Load failed: %v", err)
	}
	if loaded.Slots != plan.Slots || len(loaded.Keys) != 2 || len(loaded.Stages[0].Steps) != 2 {
		t.Fatalf("loaded plan mismatch: %+v", loaded)
	}
}

func TestParsePlanRejectsInvalidDocuments(t *testing.T) {
	cases := []struct {
		name string
		raw  string
	}{
		{
			name: "duplicate root key",
			raw:  `{"format":"rotkey.plan","format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":[],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]}`,
		},
		{
			name: "duplicate stage key",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":[],"hoisting":false,"stages":[{"offsets":[0],"offsets":[0],"steps":[]}]}`,
		},
		{
			name: "unknown field",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":[],"hoisting":false,"extra":1,"stages":[{"offsets":[0],"steps":[]}]}`,
		},
		{
			name: "case mismatched field",
			raw:  `{"Format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":[],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]}`,
		},
		{
			name: "missing field",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":[],"stages":[{"offsets":[0],"steps":[]}]}`,
		},
		{
			name: "missing stage field",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":[],"hoisting":false,"stages":[{"offsets":[0]}]}`,
		},
		{
			name: "float version",
			raw:  `{"format":"rotkey.plan","version":1.0,"slots":8,"layout":[0],"keys":[],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]}`,
		},
		{
			name: "exponent slots",
			raw:  `{"format":"rotkey.plan","version":1,"slots":1e1,"layout":[0],"keys":[],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]}`,
		},
		{
			name: "exponent key",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":[1e0],"hoisting":false,"stages":[{"offsets":[1],"steps":[[1,0,1]]}]}`,
		},
		{
			name: "null array",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":null,"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]}`,
		},
		{
			name: "string where int expected",
			raw:  `{"format":"rotkey.plan","version":"1","slots":8,"layout":[0],"keys":[],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]}`,
		},
		{
			name: "step length two",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":[1],"hoisting":false,"stages":[{"offsets":[1],"steps":[[1,0]]}]}`,
		},
		{
			name: "trailing token",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":[],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]} {}`,
		},
		{
			name: "bad format",
			raw:  `{"format":"other","version":1,"slots":8,"layout":[0],"keys":[],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]}`,
		},
		{
			name: "bad version",
			raw:  `{"format":"rotkey.plan","version":2,"slots":8,"layout":[0],"keys":[],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]}`,
		},
		{
			name: "non power of two slots",
			raw:  `{"format":"rotkey.plan","version":1,"slots":6,"layout":[0],"keys":[],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]}`,
		},
		{
			name: "duplicate layout",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[0,0],"keys":[],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]}`,
		},
		{
			name: "layout out of bounds",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[8],"keys":[],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]}`,
		},
		{
			name: "key zero",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":[0],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]}`,
		},
		{
			name: "key negative half",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":[-4],"hoisting":false,"stages":[{"offsets":[4],"steps":[[4,0,-4]]}]}`,
		},
		{
			name: "duplicate key",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":[1,1],"hoisting":false,"stages":[{"offsets":[1],"steps":[[1,0,1]]}]}`,
		},
		{
			name: "empty stages",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":[],"hoisting":false,"stages":[]}`,
		},
		{
			name: "unavailable parent",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":[1],"hoisting":false,"stages":[{"offsets":[2],"steps":[[2,1,1],[1,0,1]]}]}`,
		},
		{
			name: "wrong child",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":[1],"hoisting":false,"stages":[{"offsets":[2],"steps":[[2,0,1]]}]}`,
		},
		{
			name: "unreachable offset",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":[1],"hoisting":false,"stages":[{"offsets":[1,2],"steps":[[1,0,1]]}]}`,
		},
		{
			name: "unused declared key",
			raw:  `{"format":"rotkey.plan","version":1,"slots":8,"layout":[0],"keys":[1,2],"hoisting":false,"stages":[{"offsets":[1],"steps":[[1,0,1]]}]}`,
		},
		{
			name: "nul byte",
			raw:  "{\"format\":\"rotkey.plan\"}\x00",
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if _, err := ParsePlan([]byte(tc.raw)); err == nil {
				t.Fatalf("expected error for %s, got nil", tc.name)
			}
		})
	}
}

func TestParseNegativeKeyAndIdentityPlan(t *testing.T) {
	neg, err := ParsePlan([]byte(`{"format":"rotkey.plan","version":1,"slots":8,"layout":[0,1],"keys":[-1],"hoisting":false,"stages":[{"offsets":[7],"steps":[[7,0,-1]]}]}`))
	if err != nil {
		t.Fatalf("expected valid negative-key plan: %v", err)
	}
	if neg.Stages[0].Steps[0].Child != 7 {
		t.Fatalf("expected child 7, got %d", neg.Stages[0].Steps[0].Child)
	}

	id, err := ParsePlan([]byte(`{"format":"rotkey.plan","version":1,"slots":8,"layout":[0,2],"keys":[],"hoisting":false,"stages":[{"offsets":[0],"steps":[]}]}`))
	if err != nil {
		t.Fatalf("expected valid identity plan: %v", err)
	}
	if len(id.Keys) != 0 {
		t.Fatalf("expected empty keys, got %v", id.Keys)
	}
}

func TestCheckWorkloadPackUnpackAndStageMasks(t *testing.T) {
	plan, err := ParsePlan([]byte(`{
		"format":"rotkey.plan",
		"version":1,
		"slots":8,
		"layout":[0,1,2,3],
		"keys":[1,3],
		"hoisting":true,
		"stages":[{"offsets":[1,3],"steps":[[1,0,1],[3,0,3]]}]
	}`))
	if err != nil {
		t.Fatalf("ParsePlan failed: %v", err)
	}

	wl := Workload{
		Slots:   8,
		Items:   4,
		Stages:  [][]Edge{{{Destination: 0, Source: 1}, {Destination: 0, Source: 3}}},
		Layouts: [][]uint64{{0, 1, 2, 3}},
	}
	if err := CheckWorkload(plan, wl); err != nil {
		t.Fatalf("CheckWorkload failed: %v", err)
	}

	badWL := wl
	badWL.Layouts = [][]uint64{{0, 2, 4, 6}}
	if err := CheckWorkload(plan, badWL); err == nil {
		t.Fatal("expected layout mismatch error")
	}

	packed, err := Pack(plan, []float64{1, 2, -3, 4})
	if err != nil {
		t.Fatalf("Pack failed: %v", err)
	}
	if len(packed) != 8 || packed[0] != 1 || packed[3] != 4 || packed[7] != 0 {
		t.Fatalf("unexpected packed slots: %v", packed)
	}
	unpacked, err := Unpack(plan, packed)
	if err != nil {
		t.Fatalf("Unpack failed: %v", err)
	}
	for i, want := range []float64{1, 2, -3, 4} {
		if unpacked[i] != want {
			t.Fatalf("unpacked[%d] = %g, want %g", i, unpacked[i], want)
		}
	}

	terms := []WeightedEdge{
		{Destination: 0, Source: 1, Weight: 0.5},
		{Destination: 0, Source: 1, Weight: 0.25},
		{Destination: 0, Source: 3, Weight: -0.25},
	}
	masks, err := StageMasks(plan, 0, terms)
	if err != nil {
		t.Fatalf("StageMasks failed: %v", err)
	}
	if masks[1][0] != 0.75 || masks[3][0] != -0.25 {
		t.Fatalf("unexpected masks: %+v", masks)
	}

	invalidMaskCases := []struct {
		name  string
		stage int
		terms []WeightedEdge
	}{
		{"empty terms", 0, nil},
		{"bad stage", 1, terms},
		{"out of range item", 0, []WeightedEdge{{Destination: 4, Source: 1, Weight: 1}}},
		{"nan weight", 0, []WeightedEdge{{Destination: 0, Source: 1, Weight: math.NaN()}}},
		{"inf weight", 0, []WeightedEdge{{Destination: 0, Source: 1, Weight: math.Inf(1)}}},
		{"mismatched offsets", 0, []WeightedEdge{{Destination: 0, Source: 1, Weight: 1}}},
	}
	for _, tc := range invalidMaskCases {
		t.Run(tc.name, func(t *testing.T) {
			if _, err := StageMasks(plan, tc.stage, tc.terms); err == nil {
				t.Fatalf("expected StageMasks error for %s", tc.name)
			}
		})
	}
}
