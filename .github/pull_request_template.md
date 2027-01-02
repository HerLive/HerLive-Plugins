## Summary

<!-- Describe the plugin submission, update, skill improvement, or registry change. -->

## Checklist

- [ ] Commits are signed off with `git commit -s` ([Developer Certificate of Origin 1.1](https://developercertificate.org/)).
- [ ] Follows Conventional Commits (`feat(...)`, `fix(...)`, `docs(...)`, `chore(...)`).
- [ ] Verified with `python3 skills/herlive-plugin-dev/scripts/verify_plugin.py ... --smoke-test` (if adding/updating a plugin).
- [ ] Verified full registry build (`python3 scripts/build_registry.py`) and plugin tests (`pytest -q plugins`).
- [ ] Contains zero secrets, private paths, or unauthorized third-party assets.
