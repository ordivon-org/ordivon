import Init

namespace ArtifactResume

inductive Kind where | job | attempt | artifact | digest
structure Ref (_ : Kind) where
  value : String
  deriving DecidableEq

structure Binding where
  job : Ref .job
  attempt : Ref .attempt
  artifact : Ref .artifact
  digest : Ref .digest
  retained : Nat
  deriving DecidableEq

abbrev Bytes := List UInt8
structure Checkpoint where
  key : Binding
  saved : Bytes
  nextOffset : Nat

def Reenter (c : Checkpoint) (current : Binding) (authorized : Bool)
    (byteLimit pages : Nat) : Prop :=
  authorized = true ∧ c.key = current ∧ c.nextOffset = c.saved.length ∧
  0 < c.nextOffset ∧ c.nextOffset < current.retained ∧
  current.retained ≤ byteLimit ∧ 0 < pages

def Complete (current : Binding) (hash : Bytes → Ref .digest) (bytes : Bytes) : Prop :=
  bytes.length = current.retained ∧ hash bytes = current.digest

variable {c : Checkpoint} {k : Binding} {auth : Bool} {b p : Nat}
theorem tighter {b' p' : Nat} (hb : b' ≤ b) (hp : p' ≤ p)
    (h : Reenter c k auth b' p') : Reenter c k auth b p := by
  obtain ⟨ha, hk, ho, hl, hr, hcap, hpages⟩ := h
  exact ⟨ha, hk, ho, hl, hr, Nat.le_trans hcap hb, Nat.lt_of_lt_of_le hpages hp⟩

theorem no_offset_only (empty : c.saved = []) : ¬Reenter c k auth b p := by
  rintro ⟨_, _, ho, hpos, _⟩
  simp [empty] at ho
  omega

theorem no_inherited_grant (stale : auth = false ∨ c.key ≠ k) : ¬Reenter c k auth b p := by
  rintro ⟨ha, hk, _⟩
  simp [ha, hk] at stale

theorem restored (h : Reenter c k auth b p) (source : Bytes)
    (actual : c.saved = source.take c.saved.length) :
    c.saved ++ source.drop c.nextOffset = source := by
  have hbytes : c.saved = source.take c.nextOffset := by rw [h.2.2.1]; exact actual
  rw [hbytes, List.take_append_drop]

theorem same_verdict (h : Reenter c k auth b p) (source : Bytes)
    (actual : c.saved = source.take c.saved.length) (hash : Bytes → Ref .digest) :
    Complete k hash (c.saved ++ source.drop c.nextOffset) ↔ Complete k hash source := by
  rw [restored h source actual]

theorem different_digest (hash : Bytes → Ref .digest) (tail : Bytes)
    (bad : hash (c.saved ++ tail) ≠ k.digest) :
    ¬Complete k hash (c.saved ++ tail) := fun h => bad h.2

theorem advance (h : Reenter c k auth b p) (page : Bytes) (n : Nat)
    (cursor : n = c.nextOffset + page.length) (positive : 0 < page.length)
    (bound : n ≤ k.retained) :
    (c.saved ++ page).length = n ∧ k.retained - n < k.retained - c.nextOffset := by
  obtain ⟨_, _, ho, _, _, _, _⟩ := h
  rw [List.length_append]
  omega

private def sample : Binding := ⟨⟨"j"⟩, ⟨"a"⟩, ⟨"r"⟩, ⟨"AB"⟩, 2⟩
private def first : Bytes := [65]
private def changed : Bytes := [88]
private def witness (xs : Bytes) : Ref .digest := if xs == [65, 66] then ⟨"AB"⟩ else ⟨"other"⟩

theorem length_only_counterexample :
    Reenter ⟨sample, changed, 1⟩ sample true 2 1 ∧
    changed.length = first.length ∧
    Complete sample witness (first ++ [66]) ∧
    ¬Complete sample witness (changed ++ [66]) := by
  unfold Reenter Complete
  decide

theorem clip_counterexample :
    let page := "A汉".toUTF8.data.toList
    page.length = 4 ∧ page.length ≠ "A汉".length ∧ page.length ≠ 5 := by decide

-- The inventory groups every attempt. A unique current stdout is possible
-- precisely when the residual stdout rows fit in the historical partition.
theorem proposed_stdout_partition {total selected outputs : Nat}
    (nonempty : 0 < selected) (bounded : selected ≤ total) :
    (1 ≤ outputs ∧ outputs ≤ 1 + total - selected) ↔
      ∃ currentOther priorOut priorOther : Nat,
        selected = 1 + currentOther ∧ outputs = 1 + priorOut ∧
        total = selected + priorOut + priorOther := by
  constructor
  · rintro ⟨_, _⟩
    exact ⟨selected - 1, outputs - 1, total - selected - (outputs - 1), by omega⟩
  · rintro ⟨_, _, _, _, _, _⟩
    constructor <;> omega

end ArtifactResume
