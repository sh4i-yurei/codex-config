---
name: estate-access
description: Access Mark's servers or Vaultwarden-backed credentials through the established dev container, shared session, Git helper and SSH jump host. Use for authorized estate work or fact checks; confirm Mark is at the desk before a command that prompts, and stop on an unexpected approval or signing prompt.
---

# Estate access

Say whether a command runs on the host or inside `dev`, and in which folder.
Development tools, Node and `bw` live inside the `dev` Distrobox container.
Load the existing Vaultwarden session from `$XDG_RUNTIME_DIR/bw-session` inside
`dev`; if it is missing or invalid, ask Mark to run `vu`. Keep credential
values out of arguments, output, persistent files and the transcript. GitHub
HTTPS authentication uses the existing `bw` credential helper; use the token
appropriate to the authorized operation.

Use the SSH aliases in `~/.ssh/config`. Reach `web` and `mail` only through the
configured control-plane jump host, never directly by private address. Do not
probe key acceptance through attempted logins.

Confirm Mark is at the desk before any command that can prompt on his desktop:
Bitwarden's SSH agent approving the key, a Tailscale check-mode link, any hop
through the jump host, and a session's first SSH to `hub`, `vaultserv`,
`control` or `engineserv`. Name what will prompt and roughly when, ask him, and
run the command only after he answers that he is there. An unanswered prompt
times out the connection and counts toward the jump host's fail2ban limit.
Then, for a Tailscale SSH command sequence, first run a visible
`ssh keepbreath0@<host> true` so he can approve any check link. If a connection stalls, stop and ask which Tailscale or
Bitwarden prompt is showing; do not retry or infer a ban or outage. Read facts
with a command scoped to the authorized host and question, without a password.
