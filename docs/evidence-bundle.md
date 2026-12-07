# Evidence Bundle Contract

The Stage 1 evidence bundle is a local directory with required files:

```text
bundle/
  README.md
  bundle.json
  sources.jsonl
  items.jsonl
  chunks.jsonl
  relations.jsonl
  checksums.sha256
```

## Conceptual Model

```text
source -> item -> chunk
```

- A source is an origin record for synthetic text.
- An item is source-native evidence derived from one source.
- A chunk is a self-contained evidence span derived from one item.
- A relation connects existing sources, items, or chunks when the relationship
  is source-observed or synthetic-observed.

Findings, arc findings, and synthesis reports are outputs. They are not
evidence bundle records in this MVP.

## Hardened Stage 1 Records

`bundle.json` is a point-in-time package manifest. It includes schema version,
bundle ID, creation time, generator identity, purpose, trust profile, expected
file names, and row counts.

`sources.jsonl` records source provenance and boundary metadata, including
system, origin reference, retrieval method and scope, adapter identity, trust
boundary, and metadata.

`items.jsonl` records source-native evidence. Each item includes kind, title,
body, source reference, time metadata, actors, content reference, transforms,
sensitivity, and metadata.

`chunks.jsonl` records the primary arc input. Each chunk includes the bundle ID,
source and item IDs, title, text, location, time, chunker identity, token
estimate, chunk hash, sensitivity, and metadata so arc workers can consume
chunks with minimal joins.

Every schema `date-time` field accepts a restricted RFC3339 calendar form with an
explicit `Z` or numeric `±HH:MM` offset. The local validator requires uppercase
`T` and `Z` and seconds from `00` through `59`; it does not accept leap seconds
or lowercase `t`/`z`. Offset hours must be `00`–`23` and minutes `00`–`59`.
Use `Z` for UTC in bundle examples and generated test data.

`relations.jsonl` uses nested endpoints:

```json
{
  "from": {"type": "item", "id": "item-example"},
  "to": {"type": "chunk", "id": "chunk-example-0"},
  "observed_in": {"type": "item", "id": "item-example"}
}
```

Allowed endpoint types are `source`, `item`, and `chunk`. Allowed confidence
values are `source`, `extracted`, and `synthetic`.

## Required Integrity Rules

- Every bundle file must exist.
- The bundle root must be an ordinary directory, not a symbolic link.
- Every required bundle file must be an ordinary file, not a symbolic link.
- The bundle root must not contain files or directories outside the declared
  Stage 1 layout.
- `bundle.json` must be valid JSON and match `schemas/bundle.schema.json`.
- `bundle.json` and every JSONL row must use unique JSON object keys; duplicate
  keys are invalid even when a JSON parser could otherwise accept them.
- Every JSONL row must parse as a JSON object and match its schema.
- Every `source_id`, `item_id`, `chunk_id`, and `relation_id` must be unique
  within its JSONL file.
- `bundle.contents.*_count` must match actual JSONL row counts.
- `bundle.files.*` must point to the expected bundle files.
- Every `item.source_id` must exist in `sources.jsonl`.
- Every `chunk.item_id` must exist in `items.jsonl`.
- Every `chunk.source_id` must exist in `sources.jsonl`.
- Every `chunk.bundle_id` must match `bundle.bundle_id`.
- Every chunk's `source_id` must match its parent item's `source_id`.
- Every item content hash and byte length must match the item body.
- Every chunk hash and item-body character span must match the chunk text.
- Every item and chunk must include sensitivity metadata.
- Every nested relation endpoint must resolve.
- `checksums.sha256` must match the current bytes of every bundle file except
  itself.
- `checksums.sha256` must contain exactly one `<sha256>  <filename>` entry for
  each checksummed bundle file, and duplicate or unexpected filenames are
  invalid.
- Bundle files must not contain internal-looking HTTP(S) URLs or suspicious
  public-safety markers, including URLs hidden by JSON string escapes. URL
  validation rejects private, loopback, link-local, and unspecified addresses,
  local hostnames, and hostnames containing `internal`, `intranet`, or `corp`
  markers. The validator owns exact host parsing and classification details:
  [`_host_ip` and `contains_internal_url`](../src/trusted_ai_environment/bundle_validate.py).

## Supported Item Kinds

- `document`
- `event`
- `issue`
- `change`
- `incident`
- `postmortem`
- `aggregate`
- `other`

## Format Notes

`relations.jsonl` may be empty, but the file and schema must exist. The fake
bundle includes safe synthetic relations so reference checks are exercised.
