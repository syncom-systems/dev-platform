import ProofGate.Judge

/-! The judge on hand-written runs: what no suite that compiles can show, and the hash behind the recorded files. -/

open ProofGate

/-! SHA-256: the vectors of FIPS 180-4, and a message that fills its last block's padding -/

#guard Sha256.hex "" == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
#guard Sha256.hex "abc" == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
#guard Sha256.hex "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"
  == "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"

/-! names -/

#guard withoutMatcherNames "(Spec.f.match_1 x) (a.match_2.match_13.splitter y) z.match_q .match_3"
  == "(match x) (match.splitter y) z.match_q .match_3"
#guard asWritten "_private.A.B.0.C.0.d" == "C.0.d"
#guard asWritten "A.d" == "A.d"

/-! verdicts -/

def ran (lines : List String) (status : String := "0\n") : Run := { log := "\n".intercalate lines, status }

def moduleFact := "{\"k\":\"module\",\"name\":\"M\"}"
def theoremFact := "{\"k\":\"decl\",\"name\":\"M.sound\",\"kind\":\"theorem\",\"markers\":[],\"axioms\":[\"propext\"],\"internals\":[],\"auxiliary\":false,\"matcher\":false,\"lemma\":false,\"root\":\"M.sound\",\"shape\":\"aa\",\"statement\":\"True\",\"explicit\":\"True\"}"
def countFact := "{\"k\":\"facts\",\"modules\":1,\"decls\":1}"

def complete : Suite := {
  modules := #["M"]
  theorems := #["M.sound"]
  facts := ran [moduleFact, theoremFact, countFact]
  replays := #[("M", ran ["{\"k\":\"replayed\",\"module\":\"M\"}"])]
  premises := ran ["{\"k\":\"premises\",\"name\":\"M.sound\",\"witness\":\"closed\"}", "{\"k\":\"witnessed\",\"theorems\":1}"] }

def refusedFor (suite : Suite) : Array String := (judge suite).categories

#guard refusedFor complete == #[]
#guard (judge complete).statements.size == 1

-- a run that failed, stopped before its last line, or was not read is a refusal, never an empty finding
#guard refusedFor { complete with facts := ran [moduleFact, theoremFact, countFact] "1\n" } == #["facts"]
#guard refusedFor { complete with facts := ran [moduleFact, theoremFact, countFact] "" } == #["facts"]
#guard refusedFor { complete with facts := ran [moduleFact, theoremFact] } == #["facts"]
#guard refusedFor { complete with facts := ran [moduleFact, theoremFact, "{\"k\":\"facts\",\"modules\":1,\"decls\":2}"] } == #["facts"]
#guard refusedFor { complete with facts := ran [moduleFact, theoremFact, "noise", countFact] } == #["facts"]
#guard refusedFor { complete with facts := ran [] } == #["facts", "register"]
#guard refusedFor { complete with modules := #["M", "N"] } == #["facts", "replay"]
#guard refusedFor { complete with modules := #[] } == #["facts"]
#guard refusedFor { complete with replays := #[] } == #["replay"]
#guard refusedFor { complete with replays := #[("M", ran [])] } == #["replay"]
#guard refusedFor { complete with replays := #[("M", ran ["{\"k\":\"replayed\",\"module\":\"N\"}"])] } == #["replay"]
#guard refusedFor { complete with replays := #[("M", ran ["{\"k\":\"replayed\",\"module\":\"M\"}"] "1\n")] } == #["replay"]
#guard refusedFor { complete with premises := ran [] } == #["vacuity"]
#guard refusedFor { complete with premises := ran ["{\"k\":\"witnessed\",\"theorems\":1}"] } == #["vacuity"]
#guard refusedFor { complete with premises := ran ["{\"k\":\"premises\",\"name\":\"M.sound\",\"witness\":\"odd\"}", "{\"k\":\"witnessed\",\"theorems\":1}"] } == #["vacuity"]
#guard refusedFor { complete with theorems := #[] } == #["register", "vacuity"]

-- declared relations and decisions are judged also when nothing about them was read
#guard refusedFor { complete with relations := #[("M.R", "determinate")] } == #["determinacy", "emptiness"]
#guard refusedFor { complete with relations := #[("M.R", "sometimes")] } == #["determinacy"]
#guard refusedFor { complete with relations := #[("M.R", "total")], obligations := some (ran []) } == #["emptiness", "totality"]
#guard refusedFor { complete with decisions := #["M.d"], obligations := some (ran ["{\"k\":\"obliged\",\"relations\":0,\"decisions\":1}"]) } == #["outcome"]
