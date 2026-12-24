# For coding agents

Read [CONTRIBUTING.md](CONTRIBUTING.md) first. Its rules apply to you. What the product must do is in [docs/spec.md](docs/spec.md).

- Check your work with `uv run ruff check` and `uv run pytest`. Report the real result.
- Do not edit `uv.lock` by hand. Do not add services, build steps or a second language.
- Do not push to `main`, merge, tag or release without the owner's word.
- When you change behaviour, update the status in `docs/spec.md` in the same commit.
