## Summary

What problem does this change solve, and for whom?

## Verification

- [ ] Offline fixture / deterministic tests
- [ ] Mock-provider contract tests (no live network)
- [ ] Live provider run (if applicable — include model, date, footage provenance,
      request count, usage and observed results; never include keys or private footage)
- [ ] Review UI build/typecheck and responsive check
- [ ] Landing page build/verify (if touched)

Commands run and results:

```text

```

## Privacy and provenance

- [ ] No API keys, tokens, private recordings, personal data or absolute local
      paths are included in the diff, tests, logs or screenshots.
- [ ] Fixture data is clearly separated from live/model output; manual edits are
      kept separate from observations.
- [ ] Excluded/trimmed spans cannot enter requests, clips or query results.
- [ ] New third-party assets/fonts/dependencies have compatible licenses and are
      listed in `THIRD_PARTY_NOTICES.md`.

## Notes for reviewers

- Material decisions or deviations are recorded in `docs/decisions.md`.
- Public claims distinguish verified results from proposed targets and unverified
  platforms (Windows, live accuracy, etc.).
- No AI co-author trailers or bot attribution in commits.
