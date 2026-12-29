"""OpenCuria's OAuth 2.1 authorization server for its public MCP endpoint.

Apps outside OpenCuria (Claude, Claude Code, Cursor) sign users in here and
get tokens for the MCP endpoint only. Clients identify themselves with a
Client ID Metadata Document or register dynamically; users approve each app
on the web app's consent page and see and revoke it under connected apps.
"""
