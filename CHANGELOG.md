# Changelog

What changed for people who write manifests. Each entry says what to check
in an existing manifest. The full reference is the [README](README.md).

## 1.21.1

Nothing to change in a manifest.

- **Last applied manifest** now also shows on Dispatcharr 0.31 – 0.33 (it
  was only shown on 0.34+). There it is kept in Dispatcharr's cache, and the
  page shows a new one after reopening or refreshing it.

## 1.21.0

Nothing to change in a manifest.

- **Last applied manifest** at the top of the plugin settings: the commit
  (short SHA), its date and message, when it was first applied, and a link to
  the file at that commit on GitHub (a read-only view of what was applied).
  For a manifest from the YAML box or a non-GitHub URL it shows the SHA-256.
- A GitHub manifest URL is downloaded at the last commit that changed the
  file (looked up through the GitHub API), so a push is picked up at once
  instead of up to 5 minutes later, and the log's first line names the commit.
  If the lookup fails, the file is downloaded as before.
- Needs Dispatcharr 0.34.1 for the settings section; older versions just do
  not show it (fixed in 1.21.1).

## 1.20.0

### Every regex is searched anywhere in the field

The `regex` **matcher** used to match only at the start of the field (Python
`re.match`), while the `regex` transformer, the `regexMatch` validator and the
database pre-filter searched anywhere. Now all of them search anywhere
(`re.search`), including the `regex` matchers of `epgSchedule`.

- `pattern: "F1"` now matches `DAZN F1`. Use `^F1` for "starts with",
  `F1$` for "ends with", `^F1$` for "is exactly".
- Patterns that start with `^` or `.*` behave exactly as before.
- **To check:** every `type: regex` under `matchers:` (stream matchers and
  `epgSchedule.matchers`) whose pattern does not start with `^` or `.*`. Such a
  matcher now matches more streams (or programmes) than before; add `^` to
  keep the old behaviour. A `drop` matcher like `\b(FHD|UHD)\b` used to drop
  nothing unless the tag was at the start; it now works as written.
- Transformers and validators are unchanged.

### `priorities.names`: points by a tag in the stream's name

A third map in `priorities` (on profile, group or member), next to `m3u` and
`streams`:

```yaml
priorities:
  names:
    FHD: 2
    "1080p": 2
    HD: 1
    "720p": 1
    UHD: -1
    SD: -2
```

- A tag counts only as a whole word: no letter, digit or `_` right before or
  after it. `HD` does not fit `FHD`, `UHD` or `HDR`; `1080` does not fit
  `1080p` (list both if you want both).
- Case and Unicode decoration are ignored (the name is NFKC-normalised):
  `🄵🄷🄳` counts as `FHD`. Two keys differing only in case are an error.
- The tag is looked for in the stream's **original** name, before any
  pre-transformer or transformer, so stripping quality tags to group streams
  does not affect it.
- Per scope, one tag per stream: the first key in the order written that is
  found. `X FHD 1080p` gets 2, not 4.
- Points add up with the stream's `m3u` and `streams` points and with the
  `names` of the other scopes; the stream with the highest total goes first
  (`orderStreamsBy: [priority, ...]`). With account points 10 apart, `names`
  points of ±2 only reorder streams of the same account; give tags points on
  the account scale (e.g. ±20) for them to outweigh the account.
- Quote tags made only of digits (`"1080"`).
- The plan shows them as `+2 name FHD`. A tag that fits no stream is not
  reported.
