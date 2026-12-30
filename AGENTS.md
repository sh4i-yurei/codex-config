# Codex configuration work

Project note: [[Codex setup]]
Buildlog: [[codex-setup-log]]

Build from the project note's Next list and record each step in the open
buildlog. Run `python3 -m pytest -q -p no:cacheprovider && git diff --check`
from this repository. `.github/workflows/ci.yml` runs CI on every push.
Run `./setup.sh` when a new linked piece is added
or `hooks.json` changes, then check that every installed link resolves to a real source.
`hooks.json` is a copy that setup installs after a yes, so a merged hook change isn't live
until then, and Codex must be installed first. An agent's run stops at the question: send the
printed list to the owner of the machine. Only that answer counts.

Read `ARCHITECTURE.md` before changing anything. This checkout is live: setup links it into the
home folder, so build in the worktree the handoff names, never by switching branches here.
