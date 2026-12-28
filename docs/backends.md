# CKKS backend adapters

All three backend adapters consume the same [rotkey.plan v1](plan-json.md)
document. The planner emits signed logical rotation indices without key
material. Each adapter checks the plan invariants before generating keys or
running rotations.

| Aspect | OpenFHE (`rotkey::openfhe`) | Microsoft SEAL (`rotkey::seal`) | Lattigo v6 (`go/rotkey`) |
| --- | --- | --- | --- |
| Target version | OpenFHE 1.6.1 or newer | Microsoft SEAL 4.7 or newer | `github.com/tuneinsight/lattigo/v6` v6.3.0 (Go 1.26) |
| Rotation sign | Positive key rotates left. | Positive step rotates left. | Positive key rotates left. |
| Slot and ring rules | `plan.slots` fits `uint32_t`. Rotation indices fit `int32_t`. | CKKS context with `poly_modulus_degree() / 2 == plan.slots`. Rotation steps fit `int`. | `plan.slots <= params.MaxSlots()`. Rotation keys fit `int`. |
| Key generation | `rotkey::openfhe::rotation_indices(plan)` passed to `EvalRotateKeyGen`. | `rotkey::seal::rotation_steps(plan)` passed to `create_galois_keys`. | `rotkey.GaloisElements(params, plan)` passed to `GenGaloisKeysNew`. |
| Hoisting | `EvalFastRotationPrecompute` once per multi-child parent, then `EvalFastRotation` per child. | Batched `Evaluator::rotate_vector` overload for multi-child parents. | `eval.RotateHoistedNew(parent, keys)` once per multi-child parent. |
| Mask encoding and scale | `encode_stage_masks(cc, plan, stage_index, terms)` uses the context scale and `EvalMult`. | `encode_stage_masks(context, encoder, plan, stage_index, terms, parms_id, scale)` with `multiply_plain`. Skips zero masks. | `EncodeStageMasks(params, encoder, plan, stage_index, terms, level, scale)` sets `LogDimensions.Cols` to `log2(slots)`. Uses `MulNew` and `MulThenAdd`. |
| Rescaling | Handled by OpenFHE `FLEXIBLEAUTOEXT` policy on subsequent multiplications. | Caller rescales after `apply_linear_stage`. | Caller rescales after `ApplyLinearStage`. |
| Standalone example | [cpp/examples/linear_stage](../cpp/examples/linear_stage) | [cpp/examples/seal_linear_stage](../cpp/examples/seal_linear_stage) | [go/rotkey/examples/linear_stage](../go/rotkey/examples/linear_stage) |

## Hoisting behavior

Each adapter checks `plan.hoisting` and counts the children of each parent in
the stage. A parent with multiple children shares one decomposition across all
of its children, even when those steps are interleaved with other branches.
The adapter releases the parent ciphertext and any cached decomposition as soon
as the last child finishes. A parent with one child uses an ordinary rotation.

## Identity plans

An identity-only plan has `keys: []` and no rotation steps. Each adapter
returns an empty key list so the caller can skip key generation. Offset 0
delivers the input ciphertext directly without a rotation. Callers must treat
delivered ciphertexts as immutable.

## Estimator and calibration limits

The analytical memory model and `--openfhe` calibrator target OpenFHE 1.6.1
with HYBRID key switching and `FLEXIBLEAUTOEXT` scaling. They do not model
Microsoft SEAL or Lattigo key layouts, Galois key sizes, or allocator behavior.
For SEAL and Lattigo, use `rotkey joint --fast` or `--hoisted` to select a
rotation schedule, then measure key memory and runtime directly on the target
backend.
