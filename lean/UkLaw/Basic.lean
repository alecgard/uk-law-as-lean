/-
  Basic.lean — hand-written foundations for the formalised corpus.
  Provisions and citation rows themselves are generated (see Provisions.lean,
  Citations.lean, Theorems.lean); this file fixes the shapes and the two
  lookup predicates the theorems quantify over.
-/

namespace UkLaw

/-- The three effective statuses a provision can hold in the revised corpus,
    plus the "repealed dot-stub" case stage 1 identified. The number is the
    case index used in the generated tables. -/
inductive Status where
  | inForce      -- stage1 status "in_force"
  | repealed     -- stage1 status "repealed"
  | prospective  -- stage1 status "prospective" (none present)
  | dotStub      -- status "repealed", status_basis "dot_stub"
  deriving DecidableEq, Repr

/-- One provision of the four scope documents (revised, current text).
    `id` is the fragment key `document#id`; `text` may be empty for repeals
    that carry no retained text. -/
structure Provision where
  id      : String
  document : String
  kind    : String
  number  : String
  heading : String
  text    : String
  status  : Status
  deriving Repr

/-- A citation analysis row (data/citation_analysis.jsonl).
    `targets` are in-scope provisions the citing provision references;
    `external` marks plain-text references pointing outside the four documents. -/
structure CiteRow where
  citing  : String   -- fragment key of the citing provision
  viaStub : Option (String × Status)  -- repeal-only route, if any
  targets : List (String × Status)    -- (fragment key, status) of in-scope targets
  external : Bool
  deriving Repr

/-- Lookup: the provision with this fragment key, if any. Linear scan; the
    generated list is ordered so citation-relevant provisions come first. -/
def findProv (l : List Provision) (id : String) : Option Provision :=
  l.findSome? (fun p => if p.id == id then some p else none)

/-- Lookup: the effective status of the provision with this fragment key. -/
def statusOf (l : List Provision) (id : String) : Option Status :=
  (findProv l id).map (·.status)

/-- One-pass status tally: (inForce, repealed, prospective, dotStub).
    Kept as a single recursive fold so the corpus-count theorem costs one
    traversal of the list rather than one per counter. -/
def tally (l : List Provision) : Nat × Nat × Nat × Nat :=
  go l 0 0 0 0
where
  go : List Provision → Nat → Nat → Nat → Nat → Nat × Nat × Nat × Nat
    | [], a, b, c, d => (a, b, c, d)
    | p :: ps, a, b, c, d =>
        match p.status with
        | .inForce => go ps (a + 1) b c d
        | .repealed => go ps a (b + 1) c d
        | .prospective => go ps a b (c + 1) d
        | .dotStub => go ps a b c (d + 1)

end UkLaw