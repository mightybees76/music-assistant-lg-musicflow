# Releasing and the community catalog

The community catalog (music-assistant/community-catalog) offers a release of this provider
to Music Assistant servers once it passes the catalog's checks on a channel (nightly, beta,
and one per stable version such as stable 2.11). It checks that the release installs and
loads; it does not run this repository's tests or review whether the provider works.

## A release

1. CI is green on `main` (tests on every channel image, lint and format, catalog checks).
2. Set `version` in `pyproject.toml` and add the entry to `CHANGELOG.md`.
3. Publish a **GitHub release** (not a draft, not a pre-release) whose tag is the version,
   such as `v0.6.0`.

After admission nothing else is needed: the registry looks for new releases every night.
When a release fails on a channel, the registry opens an issue on its own repository that
mentions the code owners in `manifest.json`.

## Admission (once)

Once a release has passed CI, and stable 2.11 is out (16 December 2026):

1. Submit the repository with the form **Submit a provider**:
   https://github.com/music-assistant/community-catalog/issues/new?template=submit-provider.yml
   - Repository: `mightybees76/music-assistant-lg-musicflow`
   - Folder: leave empty (the provider is in `lg_musicflow`, named after its domain)
   - Tag prefix: leave empty
   - "Moving from the server": not ticked
2. The checks of the latest release appear as a comment on the issue. A registry
   maintainer then decides once about what the provider does, against the community catalog
   rules (https://github.com/music-assistant/.github/blob/main/COMMUNITY_CATALOG_RULES.md):
   it controls the user's own LG speakers over their local network the way the LG app does.

## After it is installed from the catalog

Disable the provider in any other server (such as the DEV app) that still loads it, so two
servers do not poll and stream to the same speakers.
