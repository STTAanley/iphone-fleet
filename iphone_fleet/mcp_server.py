"""MCP server, so Claude Code, Codex or any other MCP client can use the phones itself.
It talks to a running hub: start `iphone-fleet` first."""

import httpx
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError  # any other exception reaches the client without its text


def main(port):
    server = MCPServer("iphone-fleet")
    hub = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60)

    def call(method, path, **kw):
        try:
            r = hub.request(method, path, **kw)
        except httpx.ConnectError:
            raise ToolError("The hub is not running. Start it with: iphone-fleet") from None
        if r.status_code >= 400:
            raise ToolError(r.json().get("detail", r.text))
        return r

    @server.tool()
    def list_phones() -> list[dict]:
        """List connected iPhones with their id (udid), name, iOS version and status."""
        return call("GET", "/api/state").json()["devices"]

    @server.tool()
    def screenshot(udid: str) -> Image:
        """See a phone's screen. Coordinates for `act` are fractions of this image."""
        return Image(data=call("GET", f"/api/devices/{udid}/screen").content, format="jpeg")

    @server.tool()
    def list_apps(udid: str) -> dict:
        """Installed apps as {name: bundle id}."""
        return call("GET", f"/api/devices/{udid}/apps").json()

    @server.tool()
    def act(udid: str, action: dict) -> str:
        """Do one thing on a phone. x and y are fractions of the screen from 0 to 1, top left is 0,0.

        {"action":"tap","x":0.5,"y":0.5} (also double_tap, long_press)
        {"action":"swipe","x1":0.5,"y1":0.8,"x2":0.5,"y2":0.2}
        {"action":"scroll","direction":"down"} (or up, left, right)
        {"action":"type","text":"hello"} types into the focused field
        {"action":"key","key":"enter"} (or backspace)
        {"action":"button","button":"home"} (or lock, volume-up, volume-down)
        {"action":"open_app","app":"Settings"}
        {"action":"open_url","url":"https://example.com"} opens Safari there
        {"action":"set_location","latitude":52.2297,"longitude":21.0122} simulates the GPS position
        {"action":"reset_location"} returns to the real position
        """
        if action.get("action") == "login":  # nobody would be asked, unlike in a task
            raise ToolError("saved logins only work in tasks and in the panel: use start_task")
        call("POST", f"/api/devices/{udid}/act", json=action)
        return "ok"

    @server.tool()
    def start_task(udids: list[str], task: str, provider: str = "", max_steps: int = 40) -> list[dict]:
        """Give the hub's own AI agent a task on one or more phones at once. Returns the runs to follow.
        Steps that send, buy or delete wait for the owner's approval in the panel."""
        body = {"udids": udids, "task": task, "provider": provider, "max_steps": max_steps}
        return call("POST", "/api/runs", json=body).json()

    @server.tool()
    def get_run(run_id: str) -> dict:
        """Status, steps and result of a run."""
        return call("GET", f"/api/runs/{run_id}").json()

    @server.tool()
    def stop_run(run_id: str) -> str:
        """Stop a run."""
        call("POST", f"/api/runs/{run_id}/stop")
        return "stopped"

    server.run()
