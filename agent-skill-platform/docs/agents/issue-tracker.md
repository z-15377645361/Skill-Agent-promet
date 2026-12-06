# Issue Tracker

Local markdown issue tracker. Issues live as files under `.scratch/<feature>/`.

## Workflow

1. Create `.scratch/<feature>/<short-name>.md`
2. Track progress by moving between states via frontmatter `status` field
3. No external integration — all local filesystem

## Topic Directories

- `test-runs/` — E2E test run logs and metrics
- Other subdirectories created as needed per feature/feature area

## No `gh` Required

This tracker is filesystem-only. Skills that create issues will write to `.scratch/` directly.