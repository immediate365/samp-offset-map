# Offset map format

The map lives in `map/` as one YAML file per type (class, struct, enum) or module, e.g.
`map/classes/CChat.yaml`. The folder layout under `map/` is free-form for grouping; the
**file name must equal the `name` field**, and names are unique across the whole map.

The authoritative definition is [`schema/map-file.schema.json`](../schema/map-file.schema.json);
`sampmap validate` additionally enforces the rules marked **(rule)** below.

## Versions

Version ids (`0.3.7-R1`, ..., `0.3.DL`) come from [`data/versions.yaml`](../data/versions.yaml).

- **(rule)** Every versioned entry must list **every** registry version, in registry order.
- A version is either a value, or an explicit marker:
  - `{status: unknown}`: not mapped yet (a TODO; shown as `?` in the docs).
  - `{status: absent}`: does not exist in that build (shown as `—`).

Adding a new SA-MP build therefore means: add it to `data/versions.yaml`, and CI will list
every entry that still needs a value or a marker for it. Nothing in the format changes.

## File structure

```yaml
name: CChat                 # type name; also the file name
kind: class                 # class | struct | enum | module
description: In-game chat window.
aliases: [CChatWindow]      # optional: names used by other projects
sources: [sampapi]          # optional: keys from data/sources.yaml
notes: free text            # optional

size:                       # optional: sizeof(type) per version
  0.3.7-R1: {value: 0x63DA, confidence: likely, method: struct-access, source: analysis}
  ...

globals:                    # addresses of global variables / singletons
- name: RefChat
  description: Pointer to the CChat instance.
  type: CChat*              # type of the object stored at the address
  versions: {...}

functions:
- name: AddEntry
  description: ...
  signature: void __thiscall(CChat* this, int nType, const char* szText, const char* szPrefix)
  versions: {...}

members:                    # struct/class fields
- name: m_nPageSize
  type: unsigned int
  description: ...
  versions: {...}           # values are `offset:` from the start of the object

values:                     # constants that differ per version (enum values, magic numbers)
- name: MAX_MESSAGES
  description: ...
  versions: {...}           # values are `value:`
```

## Per-version entries

```yaml
0.3.7-R1: {rva: 0x64010, confidence: verified, method: signature, source: analysis, evidence: "55 8B EC ..."}
```

| Field | Required | Meaning |
|---|---|---|
| `rva` / `offset` / `value` | yes (one) | `rva` for functions and globals: **relative to samp.dll's base**. `offset` for members. `value` for sizes and constants. |
| `confidence` | yes | `verified` / `likely` / `unverified`, see below. |
| `method` | yes | How it was identified, see below. |
| `source` | for `reference` | Key from `data/sources.yaml`. `analysis` = this project's tooling. |
| `evidence` | for `verified` | What proves it: byte signature, referenced string, caller, etc. |
| `name` | no | The item's name **in this version**, if it was renamed. |
| `signature` / `type` | no | Prototype / type **in this version**, if it changed. |
| `note` | no | Anything a reviewer should know. |

### Confidence

| Level | Meaning |
|---|---|
| `verified` | Checked against the actual binary by a reproducible method; `evidence` says how. |
| `likely` | Strong but indirect support (e.g. same code shape as a verified neighbour). |
| `unverified` | Taken from a source or guessed; not checked yet. |

**(rule)** `method: reference` (copied from a source) can never be `verified`; once checked,
the method changes to the one that did the checking.
**(rule)** `verified` needs `evidence` (except `method: manual`, used for checks a human did
in a debugger; describe them in `note`).

### Methods

| Method | Identified by |
|---|---|
| `signature` | A unique byte pattern (wildcards allowed) found in the binary. |
| `string-ref` | Code that references a unique string (e.g. a format string or log message). |
| `xref` | Being called from / referenced by an already-known item. |
| `vtable` | Position in a known virtual table. |
| `call-pattern` | Same sequence of calls / control flow as the equivalent function in another version. |
| `struct-access` | Member offset read from instructions that access the field. |
| `manual` | Debugger / manual analysis (explain in `note`). |
| `reference` | Copied from an external source, not yet checked. |

## How version differences are recorded

| Situation | How |
|---|---|
| Same item, different address | Different `rva`/`offset` per version. |
| Renamed | Item `name` is the canonical (newest/most common) name; per-version `name:` holds the old/other name. `aliases:` lists names other projects use. |
| Changed signature or layout | Per-version `signature:` / `type:` overrides; members that moved just have different offsets; new members are `absent` in older versions. |
| Added | `status: absent` in the versions before it appears. The build derives `added_in`. |
| Removed | `status: absent` from the version it was dropped in. The build derives `removed_in`. |
| Union alternatives | Members that share storage on purpose list each other in `overlaps:`; otherwise two members at one offset are a validation error. |

`added_in` / `removed_in` are computed per **branch** (0.3.7 and 0.3.DL are separate lines of
development) in registry order, and appear in `offsets.json` and the docs.

The generated [docs/reference/changes.md](reference/changes.md) lists the confirmed
differences between consecutive builds: moved members, size changes, renames, signature changes.

## Formatting

`sampmap fmt` rewrites files canonically: fixed key order, versions in registry order, one
line per version, upper-case hex. CI rejects unformatted files, so diffs in PRs only show
real changes. YAML comments are not preserved; use `notes`/`note` instead.

## Generated output

`sampmap build` produces:

- `offsets.json`: all types and items keyed `Type::name`, with versions, sources and
  derived lifecycle.
- `docs/reference/`: a Markdown page per type with a table of every version side by side.
- `include/sampcompat/generated/`: tables compiled into the C++ library.

They are committed so they can be browsed on GitHub; CI fails if they are stale.
