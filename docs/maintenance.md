# Maintaining the map

Everything needed to keep this project working, for someone who has not touched it in a while.
SA-MP's old builds do not change, so a correct map stays correct: most of the time there is
nothing to do.

## What is where

| Path | What | Edit by hand? |
|---|---|---|
| `map/` | the map, one YAML file per type | yes |
| `offsets.json`, `docs/reference/`, `include/sampcompat/generated/` | generated from `map/` | no: `sampmap build` |
| `data/versions.yaml` | the known builds and how to recognise them | when adding a build |
| `data/pipeline.yaml` | matching steps and verification order | when adding a build |
| `data/known-answers.yaml` | errors found before, so they cannot come back | add to it |
| `data/corrections.yaml` | errors in the SAMP-API data, corrected again after every import | add to it |
| `tools/sampmap/` | the tools | yes |
| `binaries/` | your own copies of `samp.dll`; never committed | no: `sampmap copy` |

An entry whose evidence starts with `auto:` belongs to the tools: the pipeline rewrites it. Any
other evidence (`in-game:`, or your own words) is never rewritten.

## Setting up a new PC

1. Install Python 3.10+, Git and the open.mp launcher (it downloads the `samp.dll` builds).
2. Follow [Setup in CONTRIBUTING](../CONTRIBUTING.md#setup).
3. For the pipeline: `git clone https://github.com/BlastHackNet/SAMP-API` next to the repository.
   The commit that was used is in [data/sources.yaml](../data/sources.yaml).
4. For the C++ library and the in-game test: Visual Studio Build Tools with C++ and CMake.

## Someone reports a wrong entry

1. `sampmap lookup <build> <address>` shows what the map has there.
2. Check it in a disassembler, or in the game with the [in-game test](ingame-test.md).
3. Correct the entry in `map/` with your own evidence (not starting with `auto:`), as in
   [Hand-made entries and corrections](verification.md#hand-made-entries-and-corrections).
4. Add it to `data/known-answers.yaml`, and to `data/corrections.yaml` if SAMP-API has it wrong.
5. Run "after changing the map" below.

If you cannot tell what is right, use `status: unknown`. A gap is better than a wrong address.

## After changing the map

```sh
sampmap pipeline --sampapi ../SAMP-API --jobs 4
sampmap fmt && sampmap validate && sampmap build
python scripts/run_tests.py --sampapi ../SAMP-API
```

A pipeline pass takes about 15 minutes with `--jobs 4` and needs about 4 GB of free memory; use
fewer jobs if the PC has less. One correction can change the evidence of its neighbours, so review
`git diff map/` before committing.

Then follow the [workflow](../CONTRIBUTING.md#workflow): branch, pull request, squash merge.

## After changing the tools

The same, and also `sampmap selftest` when the matcher or the verifier changed. If the planted
wrong values test fails, do not weaken the test: the change lets mistakes through.

## After changing the in-game test, or to test the map again

See [In-game test](ingame-test.md). Close the game first. A full run takes about three minutes.
Add what passed with `sampmap ingame promote <results>`, then run "after changing the map".
Look through the new evidence before committing: it is copied from your running game and goes
into a public repository (no paths, names or addresses of yours).

## Adding a build

See [Adding a new SA-MP version](../CONTRIBUTING.md#adding-a-new-sa-mp-version).

## When something breaks by itself

- **CI fails without a change**: usually a new version of a Python package or of the CI image.
  Pin the package in `pyproject.toml` to the last one that worked.
- **`sampmap verify-binaries` fails**: the launcher ships a different `samp.dll`. The map is still
  right for the builds it lists; the new file is a new build.
- **The reproducibility test is skipped**: it needs `binaries/` and `SAMPAPI_DIR`. `run_tests.py`
  says when a test was skipped.
