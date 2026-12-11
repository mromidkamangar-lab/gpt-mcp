# GPT MCP Server

[![MCP](https://img.shields.io/badge/MCP-Server-blue.svg)](https://modelcontextprotocol.io/)
[![Python](https://img.shields.io/badge/Python-3.11+-yellow.svg)](https://python.org)
[![Playwright](https://img.shields.io/badge/Playwright-1.40+-orange.svg)](https://playwright.dev/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

**GPT MCP Server** — Generate images through the ChatGPT web UI with pooled accounts, per-account persistent Chrome profiles, automatic account switching on usage limits, and reference-image locking for brand-exact logos.

## 🌟 Features

- **Pooled ChatGPT Accounts**: Manage multiple ChatGPT accounts with automatic rotation
- **Persistent Profiles**: Each account maintains its own Chrome profile for session persistence
- **Auto-Switch Logic**: Automatically switches accounts when usage limits are reached
- **Reference-Locked Generation**: Enforce exact character/flag reproduction for brand consistency
- **MCP Integration**: Exposes tools via Model Context Protocol for seamless integration
- **Headless Operation**: Runs with Xvfb for server environments
- **AtomicMail Integration**: Automated account creation with inbox-based OTP verification

## 🏗️ Architecture

```mermaid
graph TD
    A[MCP Client] --> B[GPT MCP Server]
    B --> C[Account Pool]
    C --> D[Account 1]
    C --> E[Account 2]
    C --> F[Account 3]
    B --> G[Chrome Profiles]
    G --> H[Persistent Profile 1]
    G --> I[Persistent Profile 2]
    G --> J[Persistent Profile 3]
    B --> K[Reference Images]
    B --> L[Output Directory]
    B --> M[AtomicMail Service]
```

## 🚀 Quick Start

### Prerequisites

- Python 3.11+
- Google Chrome (system installation)
- Xvfb for headless operation

### Installation

1. **Clone the repository**
   ```bash
   git clone https://github.com/mromidkamangar-lab/gpt-mcp.git
   cd gpt-mcp
   ```

2. **Set up virtual environment**
   ```bash
   python -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

3. **Install Playwright browsers**
   ```bash
   playwright install chromium
   ```

4. **Set up environment variables**
   ```bash
   export DISPLAY=:99
   export GPT_MCP_HOME=$(pwd)
   export GPT_OUT_DIR=$(pwd)/out
   export GPT_PROFILE_ROOT=$(pwd)/profiles
   export GPT_POOL_JSON=$(pwd)/docs/pool.example.json
   ```

### Basic Usage

1. **Start the MCP server**
   ```bash
   .venv/bin/python server.py
   ```

2. **Test with the client**
   ```bash
   .venv/bin/python test_client.py pool
   .venv/bin/python test_client.py check
   .venv/bin/python test_client.py gen-noref
   ```

## 🛠️ Configuration

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `GPT_MCP_HOME` | `.` | Server home directory |
| `GPT_POOL_JSON` | `docs/pool.example.json` | Account pool registry |
| `GPT_OUT_DIR` | `out` | Image output directory |
| `GPT_PROFILE_ROOT` | `profiles` | Chrome profiles directory |
| `GPT_CHROME_PATH` | `/usr/bin/google-chrome` | Chrome binary path |
| `GPT_IMAGE_TIMEOUT_S` | `420` | Image generation timeout |
| `GPT_LIMIT_COOLDOWN_S` | `3600` | Account cooldown duration |
| `GPT_SEED` | `20261211` | Fixed seed for metadata |
| `DISPLAY` | `:99` | Xvfb display |
| `GPT_VAULT_HANDLE` | `""` | Hermes vault handle |
| `ATOMICMAIL_USER` | `example@atomicmail.io` | AtomicMail username |

### MCP Client Configuration

Add to your MCP client configuration (e.g., Claude Code, Cursor, Hermes):

```json
{
  "mcpServers": {
    "gpt": {
      "command": "python",
      "args": ["path/to/server.py"],
      "env": {
        "DISPLAY": ":99",
        "GPT_MCP_HOME": "/path/to/gpt-mcp",
        "GPT_POOL_JSON": "/path/to/gpt-mcp/docs/pool.example.json",
        "GPT_OUT_DIR": "/path/to/gpt-mcp/out",
        "GPT_PROFILE_ROOT": "/path/to/gpt-mcp/profiles"
      }
    }
  }
}
```

## 🎯 Available Tools

| Tool | Description | Parameters |
|------|-------------|------------|
| `gpt_generate_image` | Generate image with prompt and references | `prompt`, `character_ref`, `flag_refs`, `extra_refs`, `output_name`, `lock_refs`, `allow_approximate_refs` |
| `gpt_pool_status` | Check account pool status | None |
| `gpt_check_login` | Verify account login status | `email` |
| `gpt_generate_seller1_scene` | Generate seller1 reference-locked scene | `slug`, `scene_index`, `prompt`, `output_name` |

### Tool Details

#### `gpt_generate_image`
- **Purpose**: Generate images through ChatGPT web UI
- **Reference Lock**: Enforces exact character/flag reproduction when enabled
- **Auto-Switch**: Retries on next healthy account if limit reached
- **Output**: Returns file path and serving account info

#### `gpt_generate_seller1_scene`
- **Purpose**: Specialized scene generation for seller1 articles
- **Reference-Locked**: Slots 1-3 use character/flag references, slots 4-5 are text infographics
- **Auto-Prompt**: Builds exact queue prompts matching seller1 worker behavior

## 🔐 Reference-Lock Law

The server enforces strict reference locking for brand consistency:

1. **Mandatory Attachment**: Character and flag references must be attached in the same submit
2. **Prompt Integrity**: Scene prompts pass through verbatim with only REF_LOCK_SUFFIX appended
3. **Pixel-Exact Reproduction**: No redesign or approximation - exact identity/artwork required
4. **Error on Failure**: Explicit error if references cannot be attached
5. **Honest Reporting**: `seed_applied=false` since ChatGPT web UI has no seed control

## 🔄 Pool & Auto-Switch

- **Round-Robin Rotation**: Uses healthy accounts in order, preferring warm profiles
- **Cooldown System**: Limited accounts stay out until `cooldown_until` passes
- **Limit Signals**: Triggers on usage-limit banners, 429 errors, "Too many attempts"
- **Max 3 Retries**: Same request retries on next healthy account (up to 3 accounts)

## 📚 Tutorial

See [docs/TUTORIAL-account-factory.md](docs/TUTORIAL-account-factory.md) for comprehensive account setup instructions including:

- AtomicMail account creation
- Bulk ChatGPT account generation
- Persistent profile management
- Pool configuration
- Login verification
- Auto-switch behavior testing

## 🔧 Troubleshooting

### Common Issues

1. **"Just a moment..." / Turnstile**
   - Ensure persistent profiles are properly seeded
   - Check that atomicmail.io inbox is accessible
   - Verify Xvfb is running: `Xvfb :99 -screen 0 1920x1080x24 &`

2. **"composer not found"**
   - Check login status with `gpt_check_login`
   - Verify persistent profile contains valid session
   - Look for composer selectors in DOM

3. **Session rotates between accounts**
   - Each account must have its own persistent profile
   - Never share profile directories between accounts
   - Check pool.json `profile_dir` fields match actual paths

4. **New tools not visible**
   - MCP tools require client reconnection
   - Use test_client.py to verify functionality
   - Check server process matches current code

### Debug Mode

Enable debug logging:
```bash
export GPT_DEBUG=1
.venv/bin/python server.py
```

## 📊 Performance Notes

- **Serial Browser Access**: Only one ChatGPT context at a time (2 CPU / 2 GB budget)
- **Profile Warmth**: Persistent profiles reduce Turnstile friction
- **Cooldown Management**: Automatic account rotation prevents rate limiting
- **Memory Usage**: Chrome profiles consume ~100MB per account

## 🤝 Contributing

1. Fork the repository
2. Create a feature branch
3. Make your changes
4. Add tests if applicable
5. Submit a pull request

## 📄 License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

## 🔗 Links

- [MCP Specification](https://modelcontextprotocol.io/)
- [Playwright Documentation](https://playwright.dev/)
- [ChatGPT Web Interface](https://chatgpt.com)

---

**Note**: This project is for educational and research purposes. Ensure compliance with OpenAI's Terms of Service when using ChatGPT accounts.