# Contributing

Thanks for helping! This project is only useful if it is **correct**, so every value has to
be traceable to how it was found. Please read [docs/map-format.md](docs/map-format.md) first.

## Ground rules

- **Never commit SA-MP binaries** (samp.dll, samp.saa, ...) or code copied out of them.
  `binaries/` is git-ignored; keep it that way.
- Every value needs `confidence` and `method`; values copied from elsewhere need `source`
  (add new sources to `data/sources.yaml`, with licence, and make sure the licence allows it).
- Prefer `status: unknown` over a guess. A wrong offset that looks verified is worse than a
  gap.

## Setup

```sh
git clone https://github.com/immediate365/samp-offset-map && cd samp-offset-map
python -m venv .venv && .venv/Scripts/activate
pip install -e ".[dev]"
sampmap copy      # copies samp.dll builds from the open.mp launcher (read-only) into binaries/
sampmap verify-binaries   # your copies must match the hashes in data/versions.yaml
```

If `sampmap verify-binaries` fails, you have a different build. Don't map against it. Open a
"new version support" issue instead.

## Workflow

`main` is protected: no direct pushes, no force-pushes, changes only via pull request with
passing CI, squash-merged.

1. `git switch main && git pull`
2. `git switch -c <type>/<short-topic>`, e.g. `feat/chat-offsets`, `fix/r3-dialog-struct`,
   `docs/porting-guide`
3. Make small, focused commits using [Conventional Commits](https://www.conventionalcommits.org/):
   `feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `ci:`, `chore:`. Use the scope for the
   area, e.g. `fix(map/CDialog): correct m_pEditbox offset in R3`.
4. Before pushing, run the same checks as CI:
   ```sh
   sampmap fmt && sampmap validate && sampmap build
   pytest -q && ruff check . && ruff format --check .
   ```
5. Push and open a PR. Fill in the template: what changed, which versions, and how you
   verified it.
6. If CI fails, push fixes to the same branch.
7. A maintainer squash-merges; the branch is deleted automatically.

## Adding or correcting an entry

1. Edit (or create) the file under `map/`. Fill in every version; use `status: unknown` for
   versions you haven't checked.
2. Record **how** you found it:
   - `method: signature` + `evidence: "55 8B EC 83 E4 F8 ?? ?? ..."` (unique in that build)
   - `method: string-ref` + `evidence: "references \"[chat] %s\""`
   - `method: xref` + `evidence: "called from CChat::AddChatMessage+0x2A"`
   - `method: struct-access` + `evidence: "mov eax, [ecx+0x132] in CChat::Render"`
   - `method: manual` + `note:` describing the debugger session
3. Pick the confidence honestly:
   - `verified`: you checked it in the actual build and wrote down the evidence.
   - `likely`: strong but indirect support.
   - `unverified`: copied or guessed.
4. Run `sampmap fmt && sampmap validate && sampmap build` and commit the map file **and** the
   regenerated files (`offsets.json`, `docs/reference/`, `include/sampcompat/generated/`).

## Good first contributions

- **Descriptions**: many entries still say "description pending". Writing what a function
  does or a field means (checked in a disassembler or debugger) is very useful.
- **Unverified / likely entries**: find evidence (and note it) to promote them.

## How entries get verified

- `sampmap verify <version> --sampapi <checkout>` checks values against the binary and writes
  `auto:` evidence; rules in [docs/verification.md](docs/verification.md). Run it after changing
  addresses and commit the result.
- `sampmap pipeline --sampapi <checkout>` runs every matching and verification step in
  [data/pipeline.yaml](data/pipeline.yaml); run it after any map change. With `SAMPAPI_DIR` set,
  `pytest` checks that re-running it changes nothing.
- Changing the matcher or the verifier? Run `sampmap selftest` first. It plants wrong values
  in every build (none may come out verified) and re-derives each SAMP-API build from the
  others with `match --evaluate` (none may come out wrong). See "Checking the checks" in
  [docs/verification.md](docs/verification.md).
- Found another error in imported data? Correct it as described in
  [docs/verification.md](docs/verification.md) and add it to
  [data/known-answers.yaml](data/known-answers.yaml), so it can never come back.

- Anyone can raise confidence by adding reproducible evidence; reviewers check it against
  their own copy of the build (hashes in `data/versions.yaml` guarantee everyone has the same
  bytes).
- `method: reference` can never be `verified` (CI enforces this): checking a copied value
  changes its method to the one used to check it.
- A PR that changes an already-`verified` value must explain why the old evidence was
  wrong.
- Automated checks run in CI where the binaries are not available, so they cover format and
  completeness; correctness relies on the recorded evidence and review.

## Adding a new SA-MP version

1. Open a "new version support" issue with the build's SHA-256 and where it comes from.
2. Add an entry to `data/versions.yaml` (`id`, `key` (a C++ identifier), `branch`, `folder`).
3. `sampmap copy && sampmap fingerprint`. This fills in the fingerprint. Make sure the entry
   point is unique (a test checks this).
4. `sampmap validate` now lists every entry missing the new version. Add `status: unknown`
   for all of them in one commit.
5. Add match steps from the closest mapped builds to [data/pipeline.yaml](data/pipeline.yaml)
   and add the version to its `verify` list, then run `sampmap pipeline`. Most entries are
   filled in by code matching; review what stays `unknown` or `unverified`.
6. `sampmap build` regenerates the C++ detection and offset tables automatically (a new
   build adds a slot to every item in `generated/offsets.hpp`).

## C++ code

C++17, header-only, must build as Win32 with MSVC and MinGW. Never edit
`include/sampcompat/generated/`: change the map or the generator in `tools/sampmap/build.py`.
The examples in `examples/` are built by CI too; keep them compiling. Format with the pinned
`clang-format` (`pip install -e ".[dev]"` installs it): `clang-format -i <files>`.
