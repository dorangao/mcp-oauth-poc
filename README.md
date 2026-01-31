# Hosted MCP + Built-in OAuth (PKCE) + Ollama Nemotron

A self-sufficient setup demonstrating:
- A hosted FastAPI app serving an MCP server over Streamable HTTP
- An OAuth 2.1-ish Authorization Server (Authorization Code + PKCE)
- Required discovery documents (Protected Resource Metadata + Authorization Server Metadata)
- JWKS for stateless token verification
- A local "host" script using Ollama + nemotron-3-nano:30b for tool calling

## Prerequisites

### Ollama + nemotron-3-nano:30b (Already Set Up)

This guide assumes Ollama with `nemotron-3-nano:30b` is already running on a **NVIDIA DGX Spark** instance at:

```
http://192.168.86.201:11434/
```

If you need to set up Ollama on your own DGX Spark or local machine, see:
- [Getting Started with NVIDIA DGX Spark + Open WebUI + ComfyUI Setup Guide](https://medium.com/@dorangao/getting-started-with-nvidia-dgx-spark-open-webui-comfyui-setup-guide-ba3eb902f2c3)
- [Ollama Official Documentation](https://ollama.com/)

To pull the model (if not already done):

```bash
# On the DGX Spark instance
ollama pull nemotron-3-nano:30b
```

## Quick Start

### 1) Install dependencies

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

### 2) Start the MCP+OAuth Server

```bash
# Connect to remote Ollama on DGX Spark
OLLAMA_BASE_URL=http://192.168.86.201:11434 uvicorn app.main:app --host 0.0.0.0 --port 8080
```

### 3) Run the Client (Ollama MCP Host)

In another terminal:

```bash
source .venv/bin/activate
python client/ollama_mcp_host.py \
  --server http://localhost:8080/mcp \
  --ollama-url http://192.168.86.201:11434
```

This will:
1. Open a browser to the OAuth consent page
2. Login with any username/password (demo mode accepts all credentials)
3. Approve access, then drop you into a chat loop

## Try these commands

- "Who am I?"
- "List my notes"
- "Add a note: ship the Medium article"
- "Summarize my notes"

## Notes

- Server hosts OAuth endpoints and MCP endpoint in the same FastAPI app.
- OAuth is Authorization Code + PKCE.
- Tokens are JWT (RS256), JWKS served at `/.well-known/jwks.json`.
- Data persisted under `./data/` (keys + sqlite).

## Environment Variables

- `PUBLIC_BASE_URL`: Base URL for the server (default: `http://localhost:8080`)
- `OLLAMA_BASE_URL`: Ollama API URL (default: `http://localhost:11434`)
- `OLLAMA_MODEL`: Model to use (default: `nemotron-3-nano:30b`)

## Using Local Ollama (Alternative)

If you want to run Ollama locally instead of using the DGX Spark instance:

```bash
# Install and start Ollama locally
ollama pull nemotron-3-nano:30b
ollama serve

# Start server (uses localhost by default)
uvicorn app.main:app --host 0.0.0.0 --port 8080

# Run client (uses localhost by default)
python client/ollama_mcp_host.py --server http://localhost:8080/mcp
```

## Docker

```bash
docker-compose up --build
```

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│              Your Machine (localhost)                           │
├─────────────────────────────────────────────────────────────────┤
│  ┌───────────────────────────────────────────────────────────┐  │
│  │              FastAPI Server (:8080)                       │  │
│  ├───────────────────────────────────────────────────────────┤  │
│  │  /.well-known/oauth-authorization-server  (AS Metadata)   │  │
│  │  /.well-known/oauth-protected-resource    (PRM)           │  │
│  │  /.well-known/jwks.json                   (JWKS)          │  │
│  │  /register                                (Dynamic Reg)   │  │
│  │  /authorize                               (Auth Endpoint) │  │
│  │  /token                                   (Token Endpoint)│  │
│  │  /mcp                                     (MCP HTTP)      │  │
│  └───────────────────────────────────────────────────────────┘  │
│                            │                                    │
│                            │ OAuth PKCE + MCP Tools             │
│                            ▼                                    │
│  ┌───────────────────────────────────────────────────────────┐  │
│  │              Ollama MCP Host Client                       │  │
│  │  - Authenticates via OAuth PKCE                           │  │
│  │  - Discovers tools via MCP                                │  │
│  │  - Asks Nemotron whether to call a tool                   │  │
│  │  - Calls MCP tools if needed                              │  │
│  └───────────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────┘
                             │
                             │ HTTP API (LAN)
                             ▼
┌─────────────────────────────────────────────────────────────────┐
│           NVIDIA DGX Spark (192.168.86.201)                     │
├─────────────────────────────────────────────────────────────────┤
│  ┌───────────────────────────────────────────────────────────┐  │
│  │              Ollama (:11434)                               │  │
│  │              nemotron-3-nano:30b                           │  │
│  └───────────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────┘
```
