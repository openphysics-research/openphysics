---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.amplitudes_toolchain
kind: guide
guide_id: amplitudes_toolchain
display_name: Amplitudes toolchain
skill_summary: "Read before the first call into FeynArts, FeynCalc, the IBP and numerics tools around them, and similar scattering amplitudes tooling."
readers: [calculator, calculator-critic, coder, coder-critic, reviewer]
max_words: 1500
---

# 1. The chain and what crosses

FeynArts (topologies → diagrams → amplitudes, as in-kernel expressions) → FeynCalc (`FCFAConvert` → Dirac, Lorentz, and colour algebra → tensor reduction → Passarino–Veltman functions at one loop, or `GLI` integrals over an `FCTopology` beyond) → IBP reduction (FIRE, Kira, LiteRed; input and output are files) → master integrals (analytic, or pySecDec numerics) → assembly. Each arrow is a `Stage` boundary and a representation change; name the object that crosses it.

# 2. Loading, and the OpenPhysics tools

```mathematica
$FeynCalcStartupMessages = False;
$LoadAddOns = {"FeynArts"};
<< FeynCalc`
$FAVerbose = 0;
FCCheckVersion[10, 1, 0];
```
FeynCalc loads its own copy of FeynArts from `$FeynCalcDirectory/FeynArts`, rewritten by `FAPatch` so the two packages' symbols coexist (its model files open with `(* Patched for use with FeynCalc *)`); a separately installed FeynArts is not used. `$LoadAddOns` must be set before `<< FeynCalc``. `FCCheckVersion` returns `Null` when satisfied; `$FAVerbose = 0` silences the model-loading lines, which are not errors.

- `run_wolfram_script` preloads nothing: the script carries every line above. `evaluate_wolfram` with `libraries = ["FeynCalc`"]` runs `Needs["FeynCalc`"]` before your expression — without FeynArts and without silencing the banner — so FeynArts work goes in a script, or in an `evaluate_wolfram` call that begins with the lines above itself.
- Keep outputs for later stages under the project working trees (`calculations/`, `code/`, and the round directories under `.openphysics/record/`). The private temporary directory is removed when the call ends. Guarded reads also allow the trusted library and Wolfram roots. Use a known filename with `Get`. The default sandbox blocks command filenames and network calls and permits exporters to launch the installed front end. A `Stage`'s object is written to `record_directory` from the kernel and read back from there by the next. Export the graphics returned by `Paint` to a file in the working tree.
- Kinematics is kernel state: `ScalarProduct[p, p] = m^2` sets both the 4- and the D-dimensional product (`SP` and `SPD`); `SetMandelstam` sets a full set; `FCClearScalarProducts[]` resets. Set it before the calculation, clear it before setting a different one.

# 3. Models

- The models FeynArts ships live under `$FeynArtsDirectory/Models` (list the directory with your file tools, not from the kernel): `SM`, `QED`, `MSSM`, `SMQCD`, the background-field variants, and their counterterm versions. Select one with `Model -> "SM"`; the matching generic model is `"Lorentz"` unless the model ships its own `.gen`.
- A model that does not exist yet is a **classes model file** you write, against the shipped generic model `Lorentz.gen`. The whole of scalar $\phi^3$ theory, $\mathcal L = \tfrac12(\partial\phi)^2 - \tfrac12 M_\phi^2\phi^2 - \tfrac{g}{3!}\phi^3$, is:
```mathematica
M$ClassesDescription = {
  S[1] == { SelfConjugate -> True, Indices -> {}, Mass -> Mphi,
            PropagatorLabel -> "\\phi", PropagatorType -> ScalarDash, PropagatorArrow -> None } }
M$CouplingMatrices = { C[ S[1], S[1], S[1] ] == {{ -I g }} }
M$LastModelRules = {}
```
Save it as `<dir>/Phi3/Phi3.mod` under your working directory, prepend `<dir>` to `$ModelPath`, and dispatch with `Model -> FileNameJoin[{"Phi3", "Phi3"}], GenericModel -> "Lorentz"`. The coupling vector has one entry per component of the generic coupling's kinematic vector in `Lorentz.gen` (one for `SSS`); its value is the vertex factor — derive it with `FeynRule[lag, {QuantumField[phi][p1], QuantumField[phi][p2], QuantumField[phi][p3]}]` (momentum-labelled fields; the bare fields return `0`), which gives `-I g` here. The file above yields the tree vertex `-I g` and the one-loop self-energy `g^2 FAD[{q, Mphi}, {q - p, Mphi}]/2`, symmetry factor included. Fields with indices, counterterms, and mixing follow the manual: `$FeynArtsDirectory/manual/FA3Guide.pdf`, "Definition of a New Model — The Classes Model".
- FeynRules (`WriteFeynArtsOutput`) writes a `.mod` and, unless `GenericFile -> False`, a `.gen`, which then need `FAPatch[PatchModelsOnly -> True, FAModelsDirectory -> <dir>]`. Before building on a generated model, open both files: an `IndexSum[,` in the `.gen`, or a `PRIVATE`` symbol inside a coupling in the `.mod`, means the generation failed and the model will abort or give wrong vertices. FeynRules 2.3.49 under Mathematica 15 produces exactly these — the `Examples/FeynRules` models and the `Examples/Phi3`, `Examples/Phi4` calculations that depend on them do not run on it. `WriteFeynArtsOutput` writes into the current directory: `SetDirectory` to a models directory under your working directory first.
- `$FeynArtsDirectory/Models/ModelMaker.m` is FeynArts' own generator (`FeynmanRules`, `CouplingVector`, `WriteModelFile` with a `.mmod` template), documented in the manual's "Model-file Generation".

# 4. Two representations

FeynCalc keeps an internal representation — `Pair[Momentum[p], Momentum[q]]`, `DiracGamma[LorentzIndex[μ]]` — and short input forms — `SP[p, q]`, `GA[μ]`, `FV[p, μ]`, `MT[μ, ν]`, `FAD[…]`. Every FeynCalc function returns the internal form. A pattern written in the short form does not match it: `MatchQ[FCI[SP[p, q]], SP[_, _]]` is `False`. Convert with `FCI` and `FCE` before pattern matching or applying replacement rules, and write rules against the internal heads.

# 5. Dimensions and γ⁵

- 4-dimensional and D-dimensional objects are distinct: `SP, FV, GA, MT` versus `SPD, FVD, GAD, MTD`. A contraction of a 4-dimensional with a D-dimensional object returns the 4-dimensional product with no message. In dimensional regularization keep everything D-dimensional from the start (`FCFAConvert[…, ChangeDimension -> D]`) and use `ChangeDimension` to convert.
- γ⁵ scheme: `FCSetDiracGammaScheme` — `"NDR"` is the default, and under it a trace with one γ⁵ in D dimensions stays unevaluated: deciding it is yours. `"NDR-Discard"` sets such traces to zero; `"BMHV"` is the algebraically consistent scheme; `"Larin"` the QCD shortcut. State the scheme in the prenode that fixes it.
- `$LeviCivitaSign` is `-1` by default; FORM's convention is `-I`. `$LimitTo4` is `False`; use `PaVeLimitTo4` for IR-finite Passarino–Veltman functions.

# 6. Algebra

- `DiracTrace` is a head; it evaluates only under `DiracSimplify` or with `DiracTraceEvaluate -> True`. `Contract` for Lorentz indices, `DiracSimplify` for Dirac chains, `SUNSimplify` for colour.
- `FCFAConvert[CreateFeynAmp[diags, PreFactor -> 1, Truncated -> …], IncomingMomenta -> {…}, OutgoingMomenta -> {…}, LoopMomenta -> {…}, LorentzIndexNames -> {…}, UndoChiralSplittings -> True, ChangeDimension -> D, List -> False, SMP -> True, DropSumOver -> True]` — the options the package's own examples use. Parameters arrive as `SMP["m_e"]`, `SMP["e"]`.
- Non-commuting symbols are declared (`DeclareNonCommutative`, `DataType`); an undeclared symbol commutes.

# 7. Loops

- Propagators are `FAD` / `SFAD`. One loop: `TID` reduces tensors, `ToPaVe` and `PaVeReduce` produce and reduce Passarino–Veltman functions.
- Beyond one loop: `FCLoopFindTopologies[amp, {q1, q2}]` returns `FCTopology` objects and the amplitude in `GLI[id, {powers}]` integrals; `FCLoopCreateRulesToGLI` rewrites numerators; `FCLoopScalelessQ` drops scaleless integrals; `FCFeynmanPrepare` gives the Symanzik polynomials and `FCFeynmanParametrize` the parametrized integrand. Kinematic invariants handed to FIRE, Kira, or Fermat must be lowercase symbols — `FCLoopFindTopologies` warns when they are not.
- Verbosity: `FCVerbose`, `$VeryVerbose`, `FCPrint`.

# 8. Reading the documentation and the examples

- The reference page for a symbol is plain markdown at `$FeynCalcDirectory/Documentation/Markdown/<Symbol>.md`; the worked examples are plain-text scripts at `$FeynCalcDirectory/Examples/<theory>/<level>/Mathematica/*.m`, each rendered beside it under `Markdown/`. Read both with your file tools.
- The examples are the script template. Section cells in this order: Load FeynCalc and add-ons / Generate Feynman diagrams / Obtain the amplitude (`amp[0]`) / Calculate the amplitude (`amp[1]`, `amp[2]`, …) / Fix the kinematics / Square the amplitude / Total cross section / Check the final results. The integer suffix is the stage, not the diagram count, and a text cell before each increment states the physical reason for it.
- Other packages document themselves in notebooks. A `.nb` read as text is mostly formatting; extract its code cells in the kernel — `NotebookImport` needs a front end, this does not:
```mathematica
nb = Get["/absolute/path/file.nb"];
boxes = Cases[nb, Cell[BoxData[b_], "Input" | "Code", ___] :> b, Infinity];
f = Function[Null, ToString[Unevaluated[#], InputForm], HoldAll];
toCode[b_] := StringRiffle[DeleteCases[(f @@ ToExpression[#, StandardForm, HoldComplete]) & /@ Flatten[{b}], "Null"], "\n"];
StringRiffle[Quiet[Check[toCode[#], "(* unparsed cell *)"]] & /@ boxes, "\n\n"]
```
`Export` the result as a scratch `.wl` under your working directory, never beside the notebook.

# 9. The tools around FeynCalc

Function names and file layouts change between releases of every tool below; confirm a name against the installed version's documentation before building on it.

- **Kira**: a job file (`jobs.yaml`) runs named `run_*` sub-tasks, each writing one complete file under `tmp/`; results in `results/[topo]/kira.db`; any later sub-task resumes from those files.
- **FIRE**: the sector — a propagator-presence bitmask — is the unit of work and parallelism; sector databases, `FLAME` processes per sector, highest sectors first.
- **LiteRed**: `js[basis, 1, 0, …]` names a sector; `SolvejSector`; `DiskSave[basis, dir]` persists the reduction.
- **NeatIBP**: a mission is three input files (`config.txt`, `kinematics.txt`, `targetIntegrals.txt`); each stage is its own kernel; `continue.sh` resumes.
- **FiniteFlow**: user-named dataflow graphs; a learn phase fixes shapes, then many finite-field evaluations, then reconstruction; only integers over a finite field cross between nodes.
- **pySecDec**: `generate_*.py` → compile the C++ library → `integrate_*.py`; integrators default to `seed=0`.
- **Package-X**: `LoopIntegrate`, then substitute kinematics, then `LoopRefine` — substituting after expanding produces `0/0` and `0 × ln(0)`.
- **FormCalc / LoopTools**: symbolic work in FORM, numbers in Fortran; **FORM** modules end at a `.sort` line, which forces a global sort, and only globals survive `.store`.
