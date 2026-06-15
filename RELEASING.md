# Releasing filters

This repo is a shared Regolith filter library consumed by add-on projects (via
`addon-template`'s `config.json`). Consumers pin to a **git ref**, so the only
way to ship changes deliberately, instead of letting projects silently drift, is
to cut versioned releases and have the template pin to a tag.

## Versioning

- Use semver tags: `vMAJOR.MINOR.PATCH` (e.g. `v1.2.0`).
- **PATCH**: bug fix, no behavior change for consumers.
- **MINOR**: new filter, or new backward-compatible filter setting.
- **MAJOR**: a change that requires consumers to edit their `config.json` or
  content (renamed filter, changed/removed setting, namespace change).

The `version` field inside each `filter.json` is informational only, Regolith
resolves by the git ref in the consumer's `filterDefinitions`, not by that field.
The tag is the source of truth.

## Development flow

1. Do filter work on a **feature branch**, never directly on `main`.
2. Open a PR; keep `main` releasable at all times.
3. Merge to `main`.

Branches keep in-flight work off the ref consumers could resolve, but branches
alone are not a release, consumers still need a stable tag (below).

## Cutting a release

After the relevant PRs are merged to `main`:

```bash
git checkout main && git pull
git tag -a v1.2.0 -m "filters v1.2.0"
git push origin v1.2.0
gh release create v1.2.0 --generate-notes
```

## Pointing projects at a release

Consumers pin in `config.json` under `regolith.filterDefinitions`. Pin studio
filters to the **tag**, not a raw commit SHA:

```json
"apply_version": {
  "url": "github.com/5-frame-studios/filters",
  "version": "v1.2.0"
}
```

To roll all projects forward, bump the pinned tag in `addon-template`'s
`config.json` (one place), then re-create downstream repos or update them. New
repos created from the template pick up the new tag automatically.

> Migration note: the template currently pins studio filters to a raw commit SHA
> (`2ba27e5...`). The first release should retag the cleaned-up `main` as
> `v1.0.0` and switch the template's three studio-filter pins
> (`apply_version`, `guidebook-gen`, `name_ninja`) from that SHA to `v1.0.0`.
