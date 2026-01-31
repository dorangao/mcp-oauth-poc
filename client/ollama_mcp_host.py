from __future__ import annotations

import argparse
import asyncio
import json
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import httpx
from pydantic import AnyUrl

from mcp import ClientSession, types
from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken


# Global event loop reference for thread-safe callback
_main_loop: asyncio.AbstractEventLoop | None = None
_callback_future: asyncio.Future | None = None


# ---- Minimal local callback server (captures ?code=...&state=...) ----
class _CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(
            b"<h1>Authorized</h1><p>You can close this window and return to the terminal.</p>"
        )
        
        # Thread-safe callback to the main event loop
        callback_url = f"http://{self.headers.get('Host')}{self.path}"
        if _main_loop and _callback_future and not _callback_future.done():
            _main_loop.call_soon_threadsafe(_callback_future.set_result, callback_url)

    def log_message(self, format, *args):
        return  # quiet


def start_callback_server(host: str, port: int) -> HTTPServer:
    server = HTTPServer((host, port), _CallbackHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server


# ---- Token storage for OAuthClientProvider ----
class InMemoryTokenStorage(TokenStorage):
    def __init__(self):
        self.tokens: OAuthToken | None = None
        self.client_info: OAuthClientInformationFull | None = None

    async def get_tokens(self) -> OAuthToken | None:
        return self.tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.client_info

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.client_info = client_info


async def run_chat(server_url: str, ollama_url: str, ollama_model: str):
    global _main_loop, _callback_future
    
    # Store reference to the main event loop for thread-safe callbacks
    _main_loop = asyncio.get_running_loop()
    
    # We register a localhost redirect URI for PKCE callback.
    cb_host = "127.0.0.1"
    cb_port = 8765
    redirect_uri = f"http://{cb_host}:{cb_port}/callback"

    callback_server = start_callback_server(cb_host, cb_port)

    async def handle_redirect(auth_url: str) -> None:
        global _callback_future
        # Create a future to wait for the callback
        _callback_future = _main_loop.create_future()
        print(f"\n[oauth] Opening browser for authentication...")
        print(f"[oauth] URL: {auth_url}\n")
        print("[oauth] Please login and approve access in your browser.\n")
        webbrowser.open(auth_url)

    async def handle_callback() -> tuple[str, str | None]:
        global _callback_future
        # Wait for the callback server to receive the redirect
        if _callback_future is None:
            raise RuntimeError("handle_redirect was not called before handle_callback")
        
        print("[oauth] Waiting for browser callback...")
        callback_url = await _callback_future
        print("[oauth] Received callback, exchanging code for token...")
        
        params = parse_qs(urlparse(callback_url).query)
        code = params["code"][0]
        state = params.get("state", [None])[0]
        return code, state

    # Extract base server URL (issuer) from MCP endpoint
    base_url = server_url.replace("/mcp", "")

    oauth = OAuthClientProvider(
        server_url=base_url,
        client_metadata=OAuthClientMetadata(
            client_name="Ollama MCP Host (demo)",
            redirect_uris=[AnyUrl(redirect_uri)],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            scope="mcp:tools",
        ),
        storage=InMemoryTokenStorage(),
        redirect_handler=handle_redirect,
        callback_handler=handle_callback,
    )

    print(f"[mcp] Connecting to {server_url}...")
    print(f"[ollama] Using model {ollama_model} at {ollama_url}")
    
    async with httpx.AsyncClient(auth=oauth, follow_redirects=True, timeout=120) as custom_http:
        async with streamable_http_client(server_url, http_client=custom_http) as (
            read,
            write,
            _,
        ):
            async with ClientSession(read, write) as session:
                await session.initialize()

                tools = await session.list_tools()
                tool_specs = []
                for t in tools.tools:
                    tool_specs.append(
                        {
                            "name": t.name,
                            "description": t.description or "",
                            "input_schema": t.inputSchema,
                        }
                    )

                print("\n[mcp] Connected! Available tools:")
                for t in tool_specs:
                    print(f"  - {t['name']}: {t['description']}")
                print("\nType 'exit' to quit.\n")

                while True:
                    try:
                        user = input("You> ").strip()
                    except (EOFError, KeyboardInterrupt):
                        print("\nGoodbye!")
                        break
                    if user.lower() in ("exit", "quit"):
                        print("Goodbye!")
                        break
                    if not user:
                        continue

                    answer = await ollama_step(
                        session, user, tool_specs, ollama_url, ollama_model
                    )
                    print(f"\nAssistant> {answer}\n")

    callback_server.shutdown()


async def ollama_call(
    prompt: str, ollama_url: str, model: str, temperature: float = 0.2
) -> str:
    async with httpx.AsyncClient(timeout=120) as client:
        r = await client.post(
            f"{ollama_url}/api/chat",
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                "options": {"temperature": temperature},
            },
        )
        r.raise_for_status()
        return r.json()["message"]["content"]


def _extract_json_object(s: str) -> dict | None:
    # Try to find a JSON object in the model output (robust to extra text)
    start = s.find("{")
    end = s.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    blob = s[start : end + 1]
    try:
        return json.loads(blob)
    except Exception:
        return None


async def ollama_step(
    session: ClientSession,
    user: str,
    tool_specs: list[dict],
    ollama_url: str,
    model: str,
) -> str:
    system = f"""
You are an assistant that can call MCP tools.

TOOLS (JSON schema):
{json.dumps(tool_specs, indent=2)}

INSTRUCTIONS:
- If you need a tool, respond ONLY with JSON:
  {{"tool_call": {{"name": "tool_name", "arguments": {{...}} }} }}
- If you don't need a tool, respond ONLY with JSON:
  {{"final": "your answer"}}

Do NOT output any other text.
""".strip()

    # Step 1: ask model if it wants a tool
    first = await ollama_call(f"{system}\n\nUSER: {user}", ollama_url, model=model)
    obj = _extract_json_object(first) or {}
    if "final" in obj:
        return str(obj["final"])

    if "tool_call" not in obj:
        # Fallback: return raw model output
        return first

    call = obj["tool_call"]
    name = call.get("name")
    args = call.get("arguments") or {}

    print(f"  [tool] Calling {name}({args})...")

    # Execute tool
    try:
        result = await session.call_tool(name, arguments=args)
        # Prefer structured content if available
        payload = result.model_dump() if hasattr(result, "model_dump") else None
        if payload is None:
            # fallback to text blocks
            texts = []
            for c in result.content:
                if isinstance(c, types.TextContent):
                    texts.append(c.text)
            payload = "\n".join(texts) if texts else str(result.content)
    except Exception as e:
        payload = {"error": str(e)}

    # Step 2: feed tool result back to model for final response
    second_prompt = f"""
You used tool: {name}
Tool arguments: {json.dumps(args)}
Tool result: {json.dumps(payload)}

Now respond ONLY with:
{{"final":"..."}}
""".strip()

    second = await ollama_call(second_prompt, ollama_url, model=model)
    obj2 = _extract_json_object(second) or {}
    return str(obj2.get("final", second))


def main():
    p = argparse.ArgumentParser(
        description="Ollama MCP Host - Chat with MCP tools using Ollama on NVIDIA DGX Spark"
    )
    p.add_argument(
        "--server",
        required=True,
        help="MCP streamable-http endpoint, e.g. http://localhost:8080/mcp",
    )
    p.add_argument(
        "--ollama-url",
        default="http://192.168.86.201:11434",
        help="Ollama API base URL (default: http://192.168.86.201:11434 - DGX Spark)",
    )
    p.add_argument(
        "--model",
        default="nemotron-3-nano:30b",
        help="Ollama model name (default: nemotron-3-nano:30b)",
    )
    args = p.parse_args()
    asyncio.run(run_chat(args.server, args.ollama_url, args.model))


if __name__ == "__main__":
    main()
