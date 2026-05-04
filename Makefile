.PHONY: deploy run run-http login configure-cursor configure-claude configure-claude-code configure-vscode

UV := $(shell which uv)
SERVER_DIR := $(CURDIR)/src/gtm_agent

deploy:
	arcade deploy -e src/gtm_agent/server.py

# Local debug loop. Auth-backed tools work over stdio after `make login`.
run:
	uv run src/gtm_agent/server.py stdio

# HTTP transport for clients that want streaming (no auth tools locally).
run-http:
	uv run src/gtm_agent/server.py http

login:
	arcade login

# Wire the local stdio server into your IDE so you can invoke tools end-to-end.
# `arcade configure` requires server.py to live in the cwd, so we cd into src/gtm_agent first.
configure-cursor:
	cd src/gtm_agent && arcade configure cursor

configure-claude:
	cd src/gtm_agent && arcade configure claude

configure-vscode:
	cd src/gtm_agent && arcade configure vscode

# Claude Code (the CLI) uses a separate config from Claude Desktop. Register the
# same stdio command so /mcp shows the gtm_agent server.
configure-claude-code:
	claude mcp add gtm_agent -s user -- $(UV) run --directory $(SERVER_DIR) python server.py
